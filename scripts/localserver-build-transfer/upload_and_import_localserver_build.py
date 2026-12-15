#!/usr/bin/env python3
# Copyright 2026 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Upload an exported LocalServer build, import it and check the result.

One command for what docs/localserver-build-export-import.md describes step
by step: the upload of the folder of one build to a bucket of the destination
account, the dry run of the import, the import, and the checks of the result.

    upload_and_import_localserver_build.py --export-dir DIR --region REGION \\
        --account ACCOUNT_ID --staging-bucket BUCKET [--profile NAME]
    upload_and_import_localserver_build.py --export-dir DIR --region REGION \\
        --account ACCOUNT_ID --check-only [--profile NAME]

DIR is the folder of one build as export_localserver_build.py wrote it and
as you kept it, for example
~/localserver-build-exports/aws.edgeml.dda.LocalServer.arm64JP7-1.0.60. It
names the build, and it is what the result is compared with. The script takes
no expected value from anywhere else, and none from the staged copy.

The steps, in this order. The first one that does not pass ends the run:

1. Credentials: they belong to ACCOUNT_ID.
2. Staging bucket: ACCOUNT_ID owns it, it is in REGION (or in the Region
   given with `--staging-region`), and public access to it is blocked.
3. Upload: the files of the export go to
   s3://BUCKET/PREFIX/<component>-<version>, the description last. A file
   that is staged with its size, and is not older there than in DIR, is not
   sent again. Every request asserts that ACCOUNT_ID owns the bucket.
4. Dry run of the import, which writes nothing. The import is given the
   sha256 of the description in DIR, so it refuses a staged copy that is not
   a copy of DIR.
5. Import. Its output also goes to a log in the current directory, which
   lists what the import wrote.
6. Checks of the result: both image tags have the digest and the size the
   export recorded, the component version is DEPLOYABLE, the component has
   the Portal tag, the S3 artifact has its sha256, and the recipe is the
   exported one with the registry and the bucket of the destination.

`--check-only` runs steps 1 and 6, for a build that is imported already.

A build is imported into an account and a Region, not for a device. The
script takes no device name, and any device of the build's target that is
registered in that account and Region can deploy the imported version.

`--profile NAME` takes the credentials from a profile of the AWS
configuration. Access keys that are exported in the shell would be used
instead of a profile named in AWS_PROFILE, and they do not refresh, so with
`--profile` the script leaves them aside. The shell itself is not changed.

The script never deletes. It overwrites nothing but files of the staged copy
that are older than those in DIR, or of another size. It can be started again
at any point: the upload sends what is missing, the dry run shows where the
destination stands, and the import skips the blobs that have arrived.

Runs on Python 3.9 or later with boto3. Exit status: 0 done and every check
passed, 1 stopped, 2 usage error, 3 the import refused and wrote nothing.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from typing import IO, Any, Dict, List, MutableMapping, NamedTuple, Optional, Tuple, cast

import import_localserver_build as importer
from localserver_build_transfer import (
    ACCOUNT_RE,
    BUCKET_RE,
    DESCRIPTION_FILE,
    PORTAL_TAG_KEY,
    PORTAL_TAG_VALUE,
    READ_CHUNK,
    REGION_RE,
    Clients,
    ExportContent,
    TransferError,
    aws_error_code,
    caller_identity,
    component_arn,
    component_bucket_name,
    error_line,
    format_size,
    is_safe_relative_path,
    log,
    make_clients,
    parse_description,
    read_export,
    registry_host,
    rewrite_recipe,
    sha256_hex,
)

DEFAULT_STAGING_PREFIX = "localserver-builds"
DOCUMENTATION = "docs/localserver-build-export-import.md"

# Exported access keys take precedence over a profile named in AWS_PROFILE.
_KEY_VARIABLES = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_CREDENTIAL_EXPIRATION",
)
_PUBLIC_ACCESS_SETTINGS = (
    "BlockPublicAcls",
    "IgnorePublicAcls",
    "BlockPublicPolicy",
    "RestrictPublicBuckets",
)
_NOT_FOUND = ("404", "NoSuchBucket", "NoSuchKey", "NotFound")
_FORBIDDEN = ("403", "AccessDenied", "Forbidden")
_MISSING = "missing"


class Stop(Exception):
    """A step did not pass. The run ends there, with this as its last word."""

    def __init__(self, message: str, status: int = 1) -> None:
        super().__init__(message)
        self.status = status


class Export(NamedTuple):
    """The folder of one exported build: what is uploaded, and what the
    result is compared with."""

    folder: str
    description: Dict[str, Any]
    # The sha256 of export-description.json in the folder.
    sha256: str
    # The size of every file of the export, the description included.
    sizes: Dict[str, int]
    content: ExportContent

    def local(self, path: str) -> str:
        return os.path.join(self.folder, *path.split("/"))


def check(what: str, found: Any, expected: Any) -> bool:
    """Print one line of a comparison and say whether it holds."""
    if found == expected:
        log(f"OK         {what}: {found}")
        return True
    log(f"DIFFERENT  {what}: found '{found}', expected '{expected}'")
    return False


def _error_line(error: BaseException) -> Optional[str]:
    """One line for an error of AWS, botocore or boto3, else None."""
    line = error_line(error)
    if line is None and type(error).__module__.split(".")[0] in ("boto3", "s3transfer"):
        line = f"{type(error).__name__}: {error}"
    return line


def load_export(folder: str) -> Export:
    """Read the description of the export in `folder` and see that the
    folder holds every file it lists, with its size, and that the recipe and
    the image manifests fit it. The content of the large files is not read
    here: the import checks the sha256 of every staged file."""

    def read(path: str) -> bytes:
        with open(os.path.join(folder, *path.split("/")), "rb") as handle:
            return handle.read()

    try:
        stored = read(DESCRIPTION_FILE)
    except OSError:
        raise Stop(
            f"{folder} has no {DESCRIPTION_FILE}. "
            "--export-dir must be the folder of one exported build"
        ) from None
    try:
        description = parse_description(stored)
        sizes = {entry["path"]: entry["size"] for entry in description["files"]}
        problems = []
        for path, size in sizes.items():
            local = os.path.join(folder, *path.split("/"))
            if not os.path.isfile(local):
                problems.append(f"{path} is missing")
            elif os.path.getsize(local) != size:
                problems.append(f"{path} has {os.path.getsize(local)} bytes, not {size}")
        if problems:
            more = f"; and {len(problems) - 5} more" if len(problems) > 5 else ""
            raise TransferError("; ".join(problems[:5]) + more)
        content = read_export(description, read)
    except TransferError as error:
        raise Stop(
            f"{folder} is not a complete export: {error}. "
            "Check it with export_localserver_build.py --verify"
        ) from None
    sizes[DESCRIPTION_FILE] = len(stored)
    return Export(folder, description, sha256_hex(stored), sizes, content)


def use_profile(profile: Optional[str], environ: MutableMapping[str, str]) -> None:
    """Make `profile` the source of the credentials of this process, and say
    which credentials are used. `environ` is the environment of this process
    and of nothing else: the shell that started it keeps its own."""
    exported = bool(environ.get("AWS_ACCESS_KEY_ID"))
    if profile:
        environ["AWS_PROFILE"] = profile
        # botocore reads this older name first.
        environ.pop("AWS_DEFAULT_PROFILE", None)
        log(f"Profile: {profile}")
        if exported:
            for name in _KEY_VARIABLES:
                environ.pop(name, None)
            log(
                "This shell also has exported access keys. They would be used instead of the "
                "profile, and they do not refresh. This run uses the profile and leaves the "
                "keys aside. The shell itself is not changed."
            )
        return
    named = environ.get("AWS_DEFAULT_PROFILE") or environ.get("AWS_PROFILE")
    log(f"Profile: {named or 'none, the credentials of this shell are used'}")
    if named and exported:
        log(
            "This shell has exported access keys. They are used instead of that profile, and "
            "they do not refresh. Pass --profile NAME to use the profile."
        )


def _credentials_advice(profile: Optional[str]) -> str:
    """What to do when the credentials do not work, or stop working."""
    if profile:
        return (
            "If the error says that a token or a session is expired, the sign-in of the "
            "profile has run out. Sign in again, with\n"
            f"  aws login --profile {profile}    or    aws sso login --profile {profile}\n"
            "whichever the profile uses, and start this script again.\n"
            "If the AWS CLI can use the profile and this script cannot, the installed boto3 "
            "is older than that kind of sign-in. Then give the shell the keys of the profile "
            "and start the script without --profile:\n"
            f'  eval "$(aws configure export-credentials --profile {profile} --format env)"\n'
            "Those keys do not refresh."
        )
    return (
        "If the error says that a token is expired, the credentials of this shell have run "
        "out. Exported access keys do not refresh. Sign in again, or pass --profile NAME to "
        "use a profile, and start this script again."
    )


def _stopped_on_an_error(line: str, profile: Optional[str]) -> str:
    """The last word of a run that an error of AWS ended."""
    return (
        f"{line}\n"
        "This script can be started again as it is. The upload sends only the files that are "
        "missing, and the dry run writes nothing and shows where the destination stands.\n"
        + _credentials_advice(profile)
    )


def connect(region: str, account: str, profile: Optional[str], jobs: int) -> Tuple[Clients, str]:
    """Clients for `region`, with credentials that work and belong to
    `account`. Returns them with the partition of the account."""
    try:
        clients = make_clients(region, pool_size=max(10, 2 * jobs))
        caller, partition = caller_identity(clients.sts)
    except TransferError:
        raise
    except Exception as error:
        line = _error_line(error)
        if line is None:
            raise
        where = f"the profile {profile} gives" if profile else "this shell has"
        raise Stop(
            f"{where} no working credentials. {line}\n{_credentials_advice(profile)}"
        ) from None
    if not check("account of these credentials", caller, account):
        raise Stop(
            f"these credentials belong to account {caller}, not to {account}. "
            "Use the credentials of the destination account, for example with --profile NAME"
        )
    return clients, partition


def check_staging_bucket(s3: Any, bucket: str, account: str, region: str) -> None:
    """`account` owns the staging bucket, the bucket is in `region`, and
    public access to it is blocked in all four settings. The bucket policy is
    shown, because Block Public Access does not stop what a policy grants to
    other accounts.

    The Region is asked of S3, as the import asks it of the component bucket:
    a client of boto3 follows a bucket to the Region it is in, so the upload
    would write there, whatever Region the script was given."""
    problem, found = importer._head_bucket(s3, bucket, account, "the staging bucket")
    if problem:
        raise Stop(f"{problem}. Nothing was uploaded")
    if not check("Region of the staging bucket", found, region):
        meant = (
            f" If the bucket is the one you mean, pass --staging-region {found}" if found else ""
        )
        raise Stop(
            f"the staging bucket s3://{bucket} is not known to be in Region {region}, so "
            f"nothing was uploaded. The upload writes only in the Region it is given.{meant}"
        )
    try:
        answer = s3.get_public_access_block(Bucket=bucket, ExpectedBucketOwner=account)
        block = answer["PublicAccessBlockConfiguration"]
    except Exception as error:
        if aws_error_code(error) != "NoSuchPublicAccessBlockConfiguration":
            raise
        block = {}
    found = " ".join(str(bool(block.get(name))) for name in _PUBLIC_ACCESS_SETTINGS)
    what = "Block Public Access of the staging bucket, four settings"
    if not check(what, found, "True True True True"):
        raise Stop(
            f"public access to s3://{bucket} is not blocked in all four settings, so nothing "
            "was uploaded. An export holds the application and third-party software and is "
            f"not meant for publication. {DOCUMENTATION} has the command that blocks it"
        )
    try:
        policy = s3.get_bucket_policy(Bucket=bucket, ExpectedBucketOwner=account)["Policy"]
    except Exception as error:
        code = aws_error_code(error)
        if code == "NoSuchBucketPolicy":
            log("Bucket policy of the staging bucket: none")
        elif code in _FORBIDDEN:
            log("Bucket policy of the staging bucket: these credentials may not read it")
        else:
            raise
    else:
        log(
            "Bucket policy of the staging bucket. "
            "Whoever it lets read the bucket can read the staged copy:"
        )
        log(str(policy))


def _staged_objects(
    s3: Any, bucket: str, prefix: str, account: str
) -> Dict[str, Tuple[int, datetime]]:
    """The size and the time of the last change of every object under the
    prefix, by path below it."""
    found: Dict[str, Tuple[int, datetime]] = {}
    request = {"Bucket": bucket, "Prefix": prefix, "ExpectedBucketOwner": account}
    while True:
        page = s3.list_objects_v2(**request)
        for entry in page.get("Contents", []):
            found[entry["Key"][len(prefix) :]] = (entry["Size"], entry["LastModified"])
        if not page.get("IsTruncated"):
            return found
        request["ContinuationToken"] = page["NextContinuationToken"]


def upload(s3: Any, export: Export, bucket: str, prefix: str, account: str) -> None:
    """Send the files of the export to `s3://<bucket>/<prefix>`, the
    description last, so that a staged copy with a description is a whole
    one. A file is not sent again when it is staged with its size and is not
    older there than in the folder, which is the rule of `aws s3 sync`. Every
    request asserts that `account` owns the bucket."""
    paths = sorted(path for path in export.sizes if path != DESCRIPTION_FILE)
    paths.append(DESCRIPTION_FILE)
    staged = _staged_objects(s3, bucket, prefix, account)
    missing = []
    for path in paths:
        size, changed = staged.get(path, (None, None))
        if (
            size != export.sizes[path]
            or changed is None
            or changed.timestamp() < os.path.getmtime(export.local(path))
        ):
            missing.append(path)
    log(
        f"{len(missing)} of {len(paths)} files to send, "
        f"{format_size(sum(export.sizes[path] for path in missing))}"
    )
    for number, path in enumerate(missing, start=1):
        log(f"  [{number}/{len(missing)}] {path} {format_size(export.sizes[path])}")
        s3.upload_file(
            Filename=export.local(path),
            Bucket=bucket,
            Key=prefix + path,
            ExtraArgs={"ExpectedBucketOwner": account},
        )
    staged = _staged_objects(s3, bucket, prefix, account)
    whole = [path for path in paths if staged.get(path, (None,))[0] == export.sizes[path]]
    if not check(
        "files and bytes of the staged copy",
        f"{len(whole)} {sum(export.sizes[path] for path in whole)}",
        f"{len(paths)} {sum(export.sizes.values())}",
    ):
        raise Stop(
            "the staged copy is not complete. Start this script again: "
            "it sends only the files that are missing"
        )


class _Tee:
    """A stream that also writes to the log of the import."""

    def __init__(self, stream: IO[str], copy: IO[str]) -> None:
        self.stream = stream
        self.copy = copy

    def write(self, text: str) -> int:
        self.copy.write(text)
        return self.stream.write(text)

    def flush(self) -> None:
        self.copy.flush()
        self.stream.flush()


def _new_log(build: str) -> str:
    """A name in the current directory for the log of one import. A log
    lists what an import wrote, so none is ever written over."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = os.path.abspath(f"import-{build}-{stamp}.log")
    number = 1
    while os.path.exists(path):
        number += 1
        path = os.path.abspath(f"import-{build}-{stamp}-{number}.log")
    return path


def _import_with_log(arguments: List[str], log_path: str) -> int:
    """Run the import with its output also written to `log_path`."""
    with open(log_path, "x", encoding="utf-8") as copy:
        out = cast(IO[str], _Tee(sys.stdout, copy))
        err = cast(IO[str], _Tee(sys.stderr, copy))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return importer.main(arguments)


def _differences(expected: Any, found: Any, where: str = "") -> List[str]:
    """Where two JSON documents differ, as paths into them."""
    if isinstance(expected, dict) and isinstance(found, dict):
        return [
            difference
            for key in sorted(set(expected) | set(found))
            for difference in _differences(
                expected.get(key, _MISSING), found.get(key, _MISSING), f"{where}.{key}"
            )
        ]
    if isinstance(expected, list) and isinstance(found, list) and len(expected) == len(found):
        return [
            difference
            for number, pair in enumerate(zip(expected, found))
            for difference in _differences(pair[0], pair[1], f"{where}[{number}]")
        ]
    return [] if expected == found else [where.lstrip(".") or "the whole recipe"]


def _object_sha256(s3: Any, bucket: str, key: str, account: str) -> str:
    try:
        body = s3.get_object(Bucket=bucket, Key=key, ExpectedBucketOwner=account)["Body"]
    except Exception as error:
        if aws_error_code(error) in _NOT_FOUND:
            return _MISSING
        raise
    hasher = hashlib.sha256()
    while True:
        chunk = body.read(READ_CHUNK)
        if not chunk:
            return hasher.hexdigest()
        hasher.update(chunk)


def check_result(
    clients: Clients, export: Export, region: str, account: str, partition: str
) -> bool:
    """Compare the build in the destination with the export folder, point by
    point, and say whether every point holds. Nothing is taken from the
    staged copy."""
    content = export.content
    registry = registry_host(account, region, partition)
    bucket = component_bucket_name(region, account)
    arn = component_arn(partition, region, account, content.component)
    version_arn = f"{arn}:versions:{content.version}"
    recorded = {image["repository"]: image for image in export.description["images"]}
    results = []

    for image in content.images:
        name = f"{image.repository}:{image.tag}"
        try:
            detail = clients.ecr.describe_images(
                repositoryName=image.repository, imageIds=[{"imageTag": image.tag}]
            )["imageDetails"][0]
        except Exception as error:
            if aws_error_code(error) not in (
                "ImageNotFoundException",
                "RepositoryNotFoundException",
            ):
                raise
            detail = {}
        results.append(check(f"{name} digest", detail.get("imageDigest", _MISSING), image.digest))
        size = recorded[image.repository].get("imageSizeInBytes")
        if size is not None:
            results.append(check(f"{name} bytes", detail.get("imageSizeInBytes", _MISSING), size))

    try:
        status = clients.greengrass.describe_component(arn=version_arn).get("status", {})
        state = status.get("componentState", _MISSING)
        tags = clients.greengrass.list_tags_for_resource(resourceArn=arn).get("tags", {})
        recipe = json.loads(
            bytes(
                clients.greengrass.get_component(arn=version_arn, recipeOutputFormat="JSON")[
                    "recipe"
                ]
            ).decode("utf-8")
        )
    except Exception as error:
        if aws_error_code(error) != "ResourceNotFoundException":
            raise
        state, tags, recipe = _MISSING, {}, None
    results.append(check(f"state of {content.component} {content.version}", state, "DEPLOYABLE"))
    results.append(
        check(
            f"tag {PORTAL_TAG_KEY} on the component",
            tags.get(PORTAL_TAG_KEY, _MISSING),
            PORTAL_TAG_VALUE,
        )
    )

    for artifact in content.artifacts:
        results.append(
            check(
                f"sha256 of s3://{bucket}/{artifact.key}",
                _object_sha256(clients.s3, bucket, artifact.key, account),
                content.files[artifact.path][1],
            )
        )

    expected, _, _ = rewrite_recipe(
        content.recipe, content.source_registry, content.source_bucket, registry, bucket
    )
    if recipe == expected:
        log(
            "OK         recipe: the exported recipe with the registry and the bucket of the "
            "destination, and nothing else"
        )
    elif recipe is None:
        log("DIFFERENT  recipe: missing")
    else:
        differences = _differences(expected, recipe)
        more = f", and {len(differences) - 5} more" if len(differences) > 5 else ""
        log(
            "DIFFERENT  recipe: it is not the exported one with the registry and the bucket "
            f"of the destination. It differs in {', '.join(differences[:5])}{more}"
        )
    results.append(recipe == expected)
    return all(results)


def _is_inside(path: str, folder: str) -> bool:
    folder = os.path.realpath(folder)
    try:
        return os.path.commonpath([folder, os.path.realpath(path)]) == folder
    except ValueError:
        # Two drives on Windows.
        return False


def run(args: argparse.Namespace, environ: MutableMapping[str, str]) -> None:
    """The steps, in order. Raises Stop at the first that does not pass."""
    export = load_export(os.path.abspath(args.export_dir))
    content = export.content
    build = f"{content.component}-{content.version}"
    where = f"account {args.account}, Region {args.region}"
    if not args.check_only and _is_inside(os.getcwd(), export.folder):
        # The log of the import goes to the current directory, and a file
        # that is added to the export folder makes it differ from the export.
        raise Stop(
            "the current directory is inside the export folder. Start this script from "
            "another directory: it writes the log of the import there"
        )
    log(f"{content.component} {content.version} from {export.folder} into {where}")

    log("\n=== 1. Credentials")
    use_profile(args.profile, environ)
    clients, partition = connect(args.region, args.account, args.profile, args.jobs)

    if not args.check_only:
        prefix = args.staging_prefix.strip("/")
        key_prefix = f"{prefix}/{build}/" if prefix else f"{build}/"
        source = f"s3://{args.staging_bucket}/{key_prefix}".rstrip("/")

        log(f"\n=== 2. Staging bucket {args.staging_bucket}")
        check_staging_bucket(
            clients.s3, args.staging_bucket, args.account, args.staging_region or args.region
        )

        log(f"\n=== 3. Upload {build} to {source}")
        upload(clients.s3, export, args.staging_bucket, key_prefix, args.account)

        arguments = ["--region", args.region, "--account", args.account, "--source", source]
        arguments += ["--expect-description-sha256", export.sha256, "--jobs", str(args.jobs)]
        if args.accept_higher_version:
            arguments.append("--accept-higher-version")

        log("\n=== 4. Dry run of the import. It writes nothing.")
        status = importer.main(arguments + ["--dry-run"])
        log(f"exit status: {status}")
        if status == 3:
            raise Stop(
                "the dry run did not pass, so nothing was imported. The reasons are above.\n"
                "If they say 'already exists', the build may be imported already. Check it "
                "with the same command and --check-only.",
                status=3,
            )
        if status != 0:
            raise Stop(
                "the dry run stopped on the error above, so nothing was imported.\n"
                + _credentials_advice(args.profile)
            )

        log("\n=== 5. Import")
        log_path = _new_log(build)
        status = _import_with_log(arguments, log_path)
        log(f"exit status: {status}")
        log(f"log: {log_path}")
        if status == 3:
            raise Stop(
                "the import refused, for the reasons above, and wrote nothing. Something in "
                "the destination has changed since the dry run.",
                status=3,
            )
        if status != 0:
            raise Stop(
                f"the import ended with exit status {status}. Keep the log: it lists what "
                "was written.\n"
                "Start this script again. Its dry run writes nothing and shows where the "
                "destination stands. If the dry run passes, the import goes on and skips the "
                "blobs that have arrived. If it refuses with 'already exists', see \"If an "
                f'import stops" in {DOCUMENTATION}.\n' + _credentials_advice(args.profile)
            )

    log("\n=== 6. Check the result")
    if not check_result(clients, export, args.region, args.account, partition):
        raise Stop(
            f"the build in {where} is not the exported one in every point. "
            "See the lines above that say DIFFERENT"
        )
    log(f"\nDONE. {content.component} {content.version} is in {where}, as it was exported.")
    log(
        "Any device of this build's target that is registered in that account and Region "
        "can deploy it. An import is not made for one device."
    )
    if not args.check_only:
        log(
            f"The staged copy {source} is not needed any more. This script does not remove "
            "it. Keep it private for as long as it exists."
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Upload the folder of one exported LocalServer build to a bucket of the "
        "destination account, import it, and check the result against the folder.",
        epilog=f"See {DOCUMENTATION}.",
    )
    parser.add_argument(
        "--export-dir",
        required=True,
        metavar="DIR",
        help="the folder of one build as export_localserver_build.py wrote it; it names the "
        "build and is what the result is compared with",
    )
    parser.add_argument(
        "--region",
        required=True,
        help="the Region to import into, which must be the Region of the devices; "
        "always given, never taken from the profile",
    )
    parser.add_argument(
        "--account",
        required=True,
        help="the 12-digit ID of the destination account; the run stops if the credentials "
        "belong to another account",
    )
    parser.add_argument(
        "--staging-bucket",
        metavar="BUCKET",
        help="a bucket the destination account owns, with public access blocked; the export "
        "is uploaded to s3://BUCKET/PREFIX/<component>-<version>",
    )
    parser.add_argument(
        "--staging-prefix",
        default=DEFAULT_STAGING_PREFIX,
        metavar="PREFIX",
        help=f"the folder in the staging bucket (default {DEFAULT_STAGING_PREFIX})",
    )
    parser.add_argument(
        "--staging-region",
        metavar="REGION",
        help="the Region the staging bucket is in, if it is not --region; "
        "the upload stops if the bucket is in any other Region",
    )
    parser.add_argument(
        "--profile",
        metavar="NAME",
        help="a profile of the AWS configuration to take the credentials from; exported "
        "access keys are then left aside",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="only check the credentials and the result, for a build that is imported already",
    )
    parser.add_argument(
        "--accept-higher-version",
        action="store_true",
        help="import although the destination has a higher version of the component, "
        "which the Portal keeps offering as the latest",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        choices=range(1, importer.MAX_JOBS + 1),
        default=importer.DEFAULT_JOBS,
        metavar="N",
        help="how many files the import checks or copies at a time, "
        f"1 to {importer.MAX_JOBS} (default {importer.DEFAULT_JOBS})",
    )
    return parser


def main(
    argv: Optional[List[str]] = None, environ: Optional[MutableMapping[str, str]] = None
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not REGION_RE.fullmatch(args.region) or not ACCOUNT_RE.fullmatch(args.account):
        parser.error("--region and --account must be a Region name and a 12-digit account ID")
    if not args.check_only:
        if not args.staging_bucket or not BUCKET_RE.fullmatch(args.staging_bucket):
            parser.error("--staging-bucket must name a bucket, except with --check-only")
        prefix = args.staging_prefix.strip("/")
        if prefix and not is_safe_relative_path(prefix):
            parser.error(f"--staging-prefix is not a folder this script writes to: {prefix!r}")
        if args.staging_region and not REGION_RE.fullmatch(args.staging_region):
            parser.error("--staging-region must be a Region name")
    try:
        run(args, os.environ if environ is None else environ)
    except Stop as stop:
        print(f"\nSTOPPED: {stop}", file=sys.stderr)
        return stop.status
    except TransferError as error:
        print(f"\nSTOPPED: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        line = _error_line(error)
        if line is None:
            raise
        print(f"\nSTOPPED: {_stopped_on_an_error(line, args.profile)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
