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
"""Import a LocalServer build that export_localserver_build.py exported.

The export is read from a copy in an S3 bucket of the destination account.
The import creates the same component version, under the same name and
version, in the account of the credentials and the Region given: the images
go to the account's private ECR registry under the same repositories and tags
and keep their digests, the S3 artifact goes to the account's component
bucket, and the recipe is created with the registry and the bucket of the
destination in place of those of the source. No rebuild and no Docker.
See docs/localserver-build-export-import.md.

    import_localserver_build.py --region REGION --account ACCOUNT_ID \\
        --source s3://BUCKET/PREFIX/NAME-N.N.N [--dry-run] \\
        [--expect-description-sha256 SHA256]

Nothing is written until every check has passed:

* the credentials belong to ACCOUNT_ID, and that account owns the staging
  bucket and the component bucket (every S3 call asserts the bucket owner);
* the staged `export-description.json` has the sha256 given with
  `--expect-description-sha256`, when that is given;
* the component bucket is in REGION, going by what S3 answers and not by
  the name of the bucket;
* the component version does not exist, and no higher version exists unless
  `--accept-higher-version` is given;
* neither image tag and no S3 artifact of the build exists;
* every staged file has the size and the sha256 the export recorded.

A failed check ends the run with exit status 3 and a list of what failed.
The import never overwrites or deletes anything. `--dry-run` stops after the
checks.

The checks end with the sha256 of the staged description, recipe and S3
artifact. The export printed the same lines. The staged files are checked
against the staged description, so they are the exported ones only if that
description is the exported one: compare its sha256 with the export folder,
or pass it with `--expect-description-sha256`.

Then, in this order: missing repositories are created, the blobs are copied
from S3 to ECR (blobs a repository already has are skipped) and the manifests
below the tagged one are put, and only then the two tags, the S3 artifact, the
component version and the Portal tag on the component. A run that stops before
the tags can be started again as it is.

Every byte of the build passes through the machine that runs the import: the
whole staged copy is read for the sha256 check, and each blob a repository
lacks is read once more and sent to ECR. Run it close to the destination
Region.

botocore sends a request again when the answer to it was lost. The second
request then finds what the first one wrote. Where the import can see that
what is there is its own write, it goes on and lists the write. Where it
cannot, it stops and names the write it was waiting for.

Runs on Python 3.9 or later with boto3. Exit status: 0 imported (or, with
`--dry-run`, every check passed), 1 stopped on an error (what was written
until then is listed), 2 usage error, 3 refused by a check, nothing written.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import sys
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple

from localserver_build_transfer import (
    ACCOUNT_RE,
    BUCKET_RE,
    DESCRIPTION_FILE,
    PORTAL_TAG_KEY,
    PORTAL_TAG_VALUE,
    READ_CHUNK,
    REGION_RE,
    SHA256_RE,
    Blob,
    Clients,
    ExportContent,
    ImageExport,
    Manifest,
    Refused,
    TransferError,
    aws_error_code,
    aws_error_text,
    blob_path,
    caller_identity,
    checksum_lines,
    component_arn,
    component_bucket_name,
    digest_hex,
    error_line,
    format_size,
    is_safe_relative_path,
    log,
    make_clients,
    parse_description,
    parse_recipe,
    read_export,
    registry_host,
    rewrite_recipe,
    sha256_hex,
    version_key,
)

DEFAULT_JOBS = 4
MAX_JOBS = 16
# How long a new component version may take to become DEPLOYABLE.
DEPLOYABLE_POLL_SECONDS = 2
DEPLOYABLE_POLLS = 90
# BatchCheckLayerAvailability takes at most this many digests.
LAYER_CHECK_BATCH = 100

_NOT_FOUND = ("404", "NoSuchBucket", "NoSuchKey", "NotFound")
_FORBIDDEN = ("403", "AccessDenied", "Forbidden")
_PRECONDITION_FAILED = ("412", "PreconditionFailed")
# What ECR answers a put with when the image, or the image under that tag,
# is in the repository already.
_IMAGE_EXISTS = ("ImageAlreadyExistsException", "ImageTagAlreadyExistsException")


class _NotWritten(TransferError):
    """A write was not made: the import looked, and it is not there."""


def _was_refused(error: BaseException) -> bool:
    """True when `error` is the answer of a service to a request that was
    sent once. That request was refused and wrote nothing. botocore sends a
    request again when the answer to it was lost, and counts that in the
    answer it then gets: such an answer says nothing about the first request,
    which may have arrived and written."""
    if aws_error_code(error) is None:
        return False
    metadata = getattr(error, "response").get("ResponseMetadata") or {}
    return not metadata.get("RetryAttempts")


@contextlib.contextmanager
def _in_flight(pending: List[str], line: str) -> Iterator[None]:
    """Name a write for as long as its request is under way. The name is
    taken back when the write was made, and when it is known not to be made.
    When the request ends in any other way, the write may have been made,
    and the name stays for the report of the stopped import."""
    pending.append(line)
    try:
        yield
    except BaseException as error:
        if isinstance(error, _NotWritten) or _was_refused(error):
            pending.remove(line)
        raise
    pending.remove(line)


def _size_and_sha256(s3: Any, bucket: str, key: str, account: str) -> Tuple[int, str]:
    """The size and the sha256 of an object in a bucket `account` owns."""
    response = s3.get_object(Bucket=bucket, Key=key, ExpectedBucketOwner=account)
    hasher = hashlib.sha256()
    size = 0
    while True:
        chunk = response["Body"].read(READ_CHUNK)
        if not chunk:
            return size, hasher.hexdigest()
        hasher.update(chunk)
        size += len(chunk)


class StagedExport:
    """The copy of an export under `s3://<bucket>/<prefix>`. Every call
    asserts that `account` owns the bucket."""

    def __init__(self, s3: Any, bucket: str, prefix: str, account: str) -> None:
        self.s3 = s3
        self.bucket = bucket
        self.prefix = prefix
        self.account = account

    def uri(self, path: str = "") -> str:
        return f"s3://{self.bucket}/{self.prefix}{path}"

    def read(self, path: str) -> bytes:
        response = self.s3.get_object(
            Bucket=self.bucket, Key=self.prefix + path, ExpectedBucketOwner=self.account
        )
        return response["Body"].read()

    def read_range(self, path: str, first: int, last: int) -> bytes:
        response = self.s3.get_object(
            Bucket=self.bucket,
            Key=self.prefix + path,
            Range=f"bytes={first}-{last}",
            ExpectedBucketOwner=self.account,
        )
        content = response["Body"].read()
        if len(content) != last - first + 1:
            raise TransferError(f"{self.uri(path)} returned a short read")
        return content

    def size_and_sha256(self, path: str) -> Tuple[int, str]:
        return _size_and_sha256(self.s3, self.bucket, self.prefix + path, self.account)

    def sizes(self) -> Dict[str, int]:
        """The size of every object under the prefix, by path below it."""
        found: Dict[str, int] = {}
        request = {
            "Bucket": self.bucket,
            "Prefix": self.prefix,
            "ExpectedBucketOwner": self.account,
        }
        while True:
            page = self.s3.list_objects_v2(**request)
            for entry in page.get("Contents", []):
                found[entry["Key"][len(self.prefix) :]] = entry["Size"]
            if not page.get("IsTruncated"):
                return found
            request["ContinuationToken"] = page["NextContinuationToken"]


class Plan(NamedTuple):
    """What an import will write, settled before the first write."""

    content: ExportContent
    staged: StagedExport
    account: str
    registry: str
    bucket: str
    recipe: bytes
    component_arn: str
    # repository name -> whether it exists already
    repositories: Dict[str, bool]


def parse_source(source: str) -> Tuple[str, str]:
    """`s3://bucket/prefix` -> the bucket and the key prefix, which ends in
    `/` unless it is empty."""
    bucket, _, prefix = source[len("s3://") :].partition("/")
    prefix = prefix.strip("/")
    if not source.startswith("s3://") or not BUCKET_RE.fullmatch(bucket):
        raise TransferError(f"--source must be s3://<bucket>/<prefix>, not {source!r}")
    if prefix and not is_safe_relative_path(prefix):
        raise TransferError(f"--source has a prefix this tool does not read: {prefix!r}")
    return bucket, f"{prefix}/" if prefix else ""


def _bucket_region(answer: Dict[str, Any]) -> Optional[str]:
    """The Region S3 names in its answer to HeadBucket, or None when it names
    none: the `BucketRegion` member or, with a botocore that does not know
    that member yet, the `x-amz-bucket-region` header it comes from."""
    region = answer.get("BucketRegion")
    if not region:
        headers = answer.get("ResponseMetadata", {}).get("HTTPHeaders", {})
        region = headers.get("x-amz-bucket-region")
    return str(region) if region else None


def _head_bucket(
    s3: Any, bucket: str, account: str, what: str
) -> Tuple[Optional[str], Optional[str]]:
    """Ask S3 for a bucket, with `account` asserted as its owner. Returns the
    reason to refuse the bucket, which is None when `account` owns it, and
    the Region S3 names for it. HeadBucket with ExpectedBucketOwner answers
    403 for a bucket of that name in any other account, which is never taken
    for the account's own.

    The Region of the bucket is not the Region of the client: botocore
    follows the redirect S3 answers with and sends every request, a put
    included, to the Region the bucket is in. Its name does not say where it
    is either."""
    try:
        answer = s3.head_bucket(Bucket=bucket, ExpectedBucketOwner=account)
    except Exception as error:
        code = aws_error_code(error)
        if code in _NOT_FOUND:
            return f"{what} s3://{bucket} does not exist", None
        if code in _FORBIDDEN:
            return (
                f"{what} s3://{bucket} is not owned by account {account}, "
                "or these credentials cannot read it"
            ), None
        raise
    return None, _bucket_region(answer)


def _object_exists(s3: Any, bucket: str, key: str, account: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=account)
    except Exception as error:
        if aws_error_code(error) in _NOT_FOUND:
            return False
        raise
    return True


def _takes_if_none_match(s3: Any) -> bool:
    """Whether the PutObject of this client takes `IfNoneMatch`, with which
    S3 itself refuses to replace an object. botocore knows the parameter
    from 1.35.2, and one it does not know fails when the call is made."""
    members = s3.meta.service_model.operation_model("PutObject").input_shape.members
    return "IfNoneMatch" in members


def _repository_uri(ecr: Any, repository: str) -> Optional[str]:
    try:
        found = ecr.describe_repositories(repositoryNames=[repository])["repositories"]
    except Exception as error:
        if aws_error_code(error) == "RepositoryNotFoundException":
            return None
        raise
    return str(found[0]["repositoryUri"])


def _tag_digest(ecr: Any, repository: str, tag: str) -> Optional[str]:
    """The digest a tag points at, or None when the tag does not exist."""
    try:
        details = ecr.describe_images(repositoryName=repository, imageIds=[{"imageTag": tag}])
    except Exception as error:
        if aws_error_code(error) in ("ImageNotFoundException", "RepositoryNotFoundException"):
            return None
        raise
    return str(details["imageDetails"][0]["imageDigest"])


def _component_versions(greengrass: Any, arn: str) -> List[str]:
    versions: List[str] = []
    request = {"arn": arn}
    while True:
        try:
            page = greengrass.list_component_versions(**request)
        except Exception as error:
            if aws_error_code(error) == "ResourceNotFoundException":
                return versions
            raise
        versions += [entry["componentVersion"] for entry in page.get("componentVersions", [])]
        if not page.get("nextToken"):
            return versions
        request["nextToken"] = page["nextToken"]


def _higher_versions(existing: List[str], version: str) -> List[str]:
    """The existing versions above `version`. One that is not N.N.N cannot be
    compared and is counted as higher."""
    wanted = version_key(version)
    higher = []
    for found in existing:
        key = version_key(found)
        if found != version and (key is None or wanted is None or key > wanted):
            higher.append(found)
    return higher


def _target_recipe(content: ExportContent, registry: str, bucket: str, account: str) -> bytes:
    """The recipe to create in the destination: the exported recipe with the
    registry and the bucket replaced, and nothing else changed."""
    recipe, registries, buckets = rewrite_recipe(
        content.recipe, content.source_registry, content.source_bucket, registry, bucket
    )
    encoded = json.dumps(recipe, indent=2).encode("utf-8")
    _, found = parse_recipe(encoded)
    images = sorted((registry, image.repository, image.tag) for image in content.images)
    objects = sorted((bucket, artifact.key) for artifact in content.artifacts)
    if sorted(tuple(image) for image in found.images) != images or objects != sorted(
        (found_object.bucket, found_object.key) for found_object in found.objects
    ):
        raise TransferError(
            "the recipe does not name the destination's images and bucket after the rewrite"
        )
    text = encoded.decode("utf-8")
    leftovers = [
        name
        for name, replaced in (
            (content.source_registry, registry),
            (content.source_bucket, bucket),
            (content.source_account, account),
        )
        if name != replaced and name in text
    ]
    if leftovers:
        raise TransferError(
            f"the recipe still names {' and '.join(leftovers)} of the source after its registry "
            "and bucket were replaced, so it would not be self-contained in the destination"
        )
    log(f"Recipe: {registries} references to the registry and {buckets} to the bucket replaced")
    return encoded


def _prepare(
    clients: Clients,
    region: str,
    account: str,
    source: str,
    accept_higher_version: bool,
    jobs: int,
    expected_sha256: Optional[str],
) -> Plan:
    """Run every check, the cheap ones first. Raises Refused with every
    reason the failing step found: the credentials, the staged copy against
    its description, the destination, then the sha256 of every staged file."""
    bucket, prefix = parse_source(source)
    caller, partition = caller_identity(clients.sts)
    if caller != account:
        raise Refused([f"these credentials belong to account {caller}, not to account {account}"])
    staged = StagedExport(clients.s3, bucket, prefix, account)
    problem, _ = _head_bucket(clients.s3, bucket, account, "the staging bucket")
    if problem:
        raise Refused([problem])
    try:
        stored = staged.read(DESCRIPTION_FILE)
    except Exception as error:
        if aws_error_code(error) not in _NOT_FOUND:
            raise
        raise Refused(
            [
                f"{staged.uri(DESCRIPTION_FILE)} does not exist. "
                "--source must be the folder of one exported build"
            ]
        ) from None
    # Every other staged file is checked against this description, so the
    # staged copy is the export it is meant to be only if the description is.
    description_sha256 = sha256_hex(stored)
    if expected_sha256 is not None and description_sha256 != expected_sha256:
        raise Refused(
            [
                f"{staged.uri(DESCRIPTION_FILE)} has sha256 {description_sha256}, "
                f"not {expected_sha256}: the staged copy is not the export that sha256 is of"
            ]
        )
    description = parse_description(stored)
    sizes = staged.sizes()
    problems = []
    for entry in description["files"]:
        if entry["path"] not in sizes:
            problems.append(f"{entry['path']} is missing from the staged copy")
        elif sizes[entry["path"]] != entry["size"]:
            problems.append(
                f"{entry['path']} has {sizes[entry['path']]} bytes, not {entry['size']}"
            )
    if problems:
        raise Refused(problems)
    content = read_export(description, staged.read)
    log(
        f"Staged export of {content.component} {content.version} "
        f"from account {content.source_account}, Region {content.source_region}: "
        f"{len(content.files)} files, "
        f"{format_size(sum(size for size, _ in content.files.values()))}"
    )

    registry = registry_host(account, region, partition)
    target_bucket = component_bucket_name(region, account)
    target_arn = component_arn(partition, region, account, content.component)
    recipe = _target_recipe(content, registry, target_bucket, account)
    where = f"account {account}, Region {region}"
    reasons = []
    problem, located = _head_bucket(clients.s3, target_bucket, account, "the component bucket")
    if problem:
        reasons.append(f"{problem}. A Portal deploy in {where} creates it")
    elif located is None:
        reasons.append(
            f"S3 did not name the Region of the component bucket s3://{target_bucket}, "
            f"so it is not known to be in {region}"
        )
    elif located != region:
        reasons.append(
            f"the component bucket s3://{target_bucket} is in Region {located}, not in {region}. "
            f"The import writes nothing outside {region}, and Greengrass takes the S3 artifact "
            "of a component version only from its own Region"
        )
    else:
        for artifact in content.artifacts:
            if _object_exists(clients.s3, target_bucket, artifact.key, account):
                reasons.append(
                    f"s3://{target_bucket}/{artifact.key} already exists and is not overwritten"
                )
    existing = _component_versions(clients.greengrass, target_arn)
    higher = _higher_versions(existing, content.version)
    if content.version in existing:
        reasons.append(
            f"{content.component} {content.version} already exists in {where}: "
            "a component version is not overwritten"
        )
    elif higher and not accept_higher_version:
        reasons.append(
            f"{where} already has {content.component} {', '.join(higher[:5])}, higher than "
            f"{content.version}, and the Portal offers the highest version as the latest. "
            "Pass --accept-higher-version to import beside it"
        )
    repositories = {}
    for image in content.images:
        uri = _repository_uri(clients.ecr, image.repository)
        repositories[image.repository] = uri is not None
        if uri is None:
            continue
        if uri != f"{registry}/{image.repository}":
            reasons.append(
                f"repository {image.repository} is at {uri}, not at {registry}/{image.repository}"
            )
        elif _tag_digest(clients.ecr, image.repository, image.tag) is not None:
            reasons.append(
                f"{registry}/{image.repository}:{image.tag} already exists: "
                "an image tag is not overwritten"
            )
    if reasons:
        raise Refused(reasons)

    log(f"Checks of {where} passed. The import writes:")
    for image in content.images:
        state = "exists" if repositories[image.repository] else "is created"
        log(f"  {registry}/{image.repository}:{image.tag} {image.digest} (the repository {state})")
    for artifact in content.artifacts:
        log(f"  s3://{target_bucket}/{artifact.key}")
    log(f"  {target_arn}:versions:{content.version}, tagged {PORTAL_TAG_KEY}={PORTAL_TAG_VALUE}")

    staged_bytes = sum(size for size, _ in content.files.values())
    blob_bytes = sum(blob.size for image in content.images for blob in image.graph.blobs)
    log(
        f"Every byte passes through this machine. The check reads {format_size(staged_bytes)} "
        "from S3. The import then reads each blob a repository lacks once more and sends it "
        f"to ECR: at most {format_size(blob_bytes)}"
    )
    log(f"Checking the sha256 of every staged file ({jobs} at a time)")
    paths = sorted(content.files, key=lambda path: -content.files[path][0])
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for path, found in zip(paths, pool.map(staged.size_and_sha256, paths)):
            if found != content.files[path]:
                problems.append(f"{path} does not have the recorded size and sha256")
    if problems:
        raise Refused(problems)
    log(
        "sha256 of the staged description, recipe and S3 artifact. "
        "The export printed the same lines if this is a copy of it:"
    )
    for line in checksum_lines(description_sha256, description):
        log(f"  {line}")
    if expected_sha256 is not None:
        log("The description is the one that --expect-description-sha256 names")
    return Plan(content, staged, account, registry, target_bucket, recipe, target_arn, repositories)


def _log_sent_twice(what: str, code: str) -> None:
    """Say why a write is counted as made although the answer to it was an
    error."""
    log(
        f"{what} was not there a moment before and is there now, although the answer was "
        f"{code}. botocore sends a request again when the answer to it was lost, so this "
        "counts as a write of this import"
    )


def _look(read: Callable[[], Any], what: str, answer: str) -> Any:
    """Look for what a write left behind, after an answer that leaves open
    whether the write arrived. If the look fails as well, it stays open: the
    error that is raised says so, and cannot pass for an answer to the write
    itself."""
    try:
        return read()
    except Exception as error:
        line = error_line(error)
        if line is None:
            raise
        raise TransferError(
            f"it is not known whether {what} was written. The answer was {answer}, "
            f"and the look for it failed: {line}"
        ) from None


def _create_repository(ecr: Any, repository: str) -> str:
    """Create a repository with the default settings, as the publish scripts
    do, and return its address. The caller has just seen that the repository
    does not exist.

    If ECR answers that it exists already, it came into being in between,
    which is what the second of two identical requests finds. botocore sends
    a request again when the answer to it was lost, so that repository is
    counted as created by this import."""
    try:
        created = ecr.create_repository(repositoryName=repository)
    except Exception as error:
        code = aws_error_code(error)
        if code != "RepositoryAlreadyExistsException":
            raise
        uri = _look(lambda: _repository_uri(ecr, repository), f"repository {repository}", code)
        _log_sent_twice(f"Repository {repository}", code)
        return str(uri)
    return str(created["repository"]["repositoryUri"])


def _missing_blobs(ecr: Any, image: ImageExport) -> List[Blob]:
    """The blobs of the image that its repository does not have yet."""
    available = set()
    digests = [blob.digest for blob in image.graph.blobs]
    for start in range(0, len(digests), LAYER_CHECK_BATCH):
        response = ecr.batch_check_layer_availability(
            repositoryName=image.repository, layerDigests=digests[start : start + LAYER_CHECK_BATCH]
        )
        for layer in response.get("layers", []):
            if layer.get("layerAvailability") == "AVAILABLE":
                available.add(layer.get("layerDigest"))
    return [blob for blob in image.graph.blobs if blob.digest not in available]


def _upload_blob(
    ecr: Any, staged: StagedExport, image: ImageExport, blob: Blob, stop: threading.Event
) -> None:
    """Copy one blob from the staged copy to ECR. ECR takes a layer in parts
    of the size it names, in order, and checks the sha256 of the whole when
    the upload is completed. The sha256 is also computed here, and an upload
    whose bytes do not hash to the digest is not completed."""
    path = blob_path(image.layout, blob.digest)
    upload = ecr.initiate_layer_upload(repositoryName=image.repository)
    part_size = upload.get("partSize")
    if not isinstance(part_size, int) or part_size < 1:
        raise TransferError(f"ECR named no part size for an upload to {image.repository}")
    hasher = hashlib.sha256()
    first = 0
    while first < blob.size:
        if stop.is_set():
            raise TransferError(
                f"the upload of blob {blob.digest} was abandoned after another upload failed"
            )
        last = min(first + part_size, blob.size) - 1
        part = staged.read_range(path, first, last)
        hasher.update(part)
        ecr.upload_layer_part(
            repositoryName=image.repository,
            uploadId=upload["uploadId"],
            partFirstByte=first,
            partLastByte=last,
            layerPartBlob=part,
        )
        first = last + 1
    if hasher.hexdigest() != digest_hex(blob.digest):
        raise TransferError(
            f"{staged.uri(path)} changed after it was checked; blob {blob.digest} was not completed"
        )
    try:
        ecr.complete_layer_upload(
            repositoryName=image.repository, uploadId=upload["uploadId"], layerDigests=[blob.digest]
        )
    except Exception as error:
        if aws_error_code(error) != "LayerAlreadyExistsException":
            raise


def _upload_blobs(
    ecr: Any, staged: StagedExport, image: ImageExport, jobs: int, journal: List[str]
) -> None:
    missing = sorted(_missing_blobs(ecr, image), key=lambda blob: -blob.size)
    total = sum(blob.size for blob in missing)
    present = len(image.graph.blobs) - len(missing)
    log(
        f"Repository {image.repository}: {len(missing)} blobs to copy, {format_size(total)}"
        + (f" ({present} are there already)" if present else "")
    )
    stop = threading.Event()
    uploads: Dict[Future, Blob] = {}
    try:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for blob in missing:
                uploads[pool.submit(_upload_blob, ecr, staged, image, blob, stop)] = blob
            try:
                for number, upload in enumerate(as_completed(uploads), start=1):
                    upload.result()
                    blob = uploads[upload]
                    log(f"  [{number}/{len(missing)}] {blob.digest[:19]} {format_size(blob.size)}")
            except BaseException:
                stop.set()
                for upload in uploads:
                    upload.cancel()
                raise
    finally:
        # The pool has shut down here, so every upload has ended or was never
        # started. Count the ones that arrived, whatever stopped the others.
        copied = [
            upload
            for upload in uploads
            if upload.done() and not upload.cancelled() and upload.exception() is None
        ]
        if copied:
            journal.append(
                f"copied {len(copied)} of {len(missing)} missing blobs "
                f"to repository {image.repository}"
            )


def _manifest_exists(ecr: Any, repository: str, digest: str) -> bool:
    """Whether the repository holds the manifest with this digest, with or
    without a tag."""
    try:
        ecr.describe_images(repositoryName=repository, imageIds=[{"imageDigest": digest}])
    except Exception as error:
        if aws_error_code(error) == "ImageNotFoundException":
            return False
        raise
    return True


def _put_manifest(ecr: Any, repository: str, manifest: Manifest, tag: Optional[str]) -> None:
    """Put one manifest, with its digest so that ECR checks it. The caller
    has just seen that the manifest, or for a tagged put the tag, is not in
    the repository.

    An error that answers a request sent once is a refusal, and nothing was
    put. That is different when botocore sent the request more than once, or
    when ECR says that the image exists already: botocore sends a request
    again when the answer to it was lost, and ECR answers the second of two
    identical puts with ImageAlreadyExistsException. The import then looks
    whether the put arrived: the manifest is in the repository, or the tag
    points at it. If so, the put is this import's, and the import goes on.
    If not, nothing was put, and the import stops."""
    request = {
        "repositoryName": repository,
        "imageManifest": manifest.content.decode("utf-8"),
        "imageManifestMediaType": manifest.media_type,
        "imageDigest": manifest.digest,
    }
    if tag is not None:
        request["imageTag"] = tag
    name = f"{manifest.role} manifest {manifest.digest}" + (f" with tag {tag}" if tag else "")
    try:
        response = ecr.put_image(**request)
    except Exception as error:
        code = aws_error_code(error)
        if code is None:
            raise
        refusal = f"ECR did not accept the {name} in {repository}: {aws_error_text(error)}"
        if _was_refused(error) and code not in _IMAGE_EXISTS:
            raise _NotWritten(refusal) from None
        what = f"the {name} in {repository}"
        if tag is None:
            arrived = _look(lambda: _manifest_exists(ecr, repository, manifest.digest), what, code)
        else:
            arrived = _look(
                lambda: _tag_digest(ecr, repository, tag) == manifest.digest, what, code
            )
        if not arrived:
            raise _NotWritten(refusal) from None
        _log_sent_twice(f"The {name} in {repository}", code)
        return
    stored = response.get("image", {}).get("imageId", {}).get("imageDigest")
    if stored != manifest.digest:
        raise TransferError(f"ECR stored the {name} in {repository} as {stored}")


def _wait_until_deployable(greengrass: Any, arn: str, sleep: Callable[[float], None]) -> None:
    state = None
    for _ in range(DEPLOYABLE_POLLS):
        status = greengrass.describe_component(arn=arn).get("status", {})
        state = status.get("componentState")
        if state == "DEPLOYABLE":
            return
        if state == "FAILED":
            raise TransferError(
                f"{arn} was created but is FAILED: {status.get('message')} "
                f"{status.get('errors') or ''}".rstrip()
            )
        sleep(DEPLOYABLE_POLL_SECONDS)
    raise TransferError(
        f"{arn} was created but is still {state} "
        f"after {DEPLOYABLE_POLLS * DEPLOYABLE_POLL_SECONDS} seconds"
    )


def _write(
    clients: Clients,
    plan: Plan,
    jobs: int,
    journal: List[str],
    pending: List[str],
    sleep: Callable[[float], None],
) -> None:
    """Everything the import writes, in an order that keeps a stopped run
    harmless: no tag and no component version exists before every blob and
    every manifest below the tagged one is in place. Each write is noted in
    `journal` when it is made, under the line that `pending` holds while its
    request is under way."""
    ecr, content = clients.ecr, plan.content
    # Asked before the first write, not when the S3 artifact is put.
    if_none_match = _takes_if_none_match(clients.s3)
    for image in content.images:
        if plan.repositories[image.repository]:
            continue
        # Looked for once more, right before it is created. A repository that
        # is there by now was created by something else since the checks: it
        # is used, and it is not this import's write.
        uri = _repository_uri(ecr, image.repository)
        if uri is None:
            line = f"created repository {image.repository}"
            with _in_flight(pending, line):
                uri = _create_repository(ecr, image.repository)
            journal.append(line)
        if uri != f"{plan.registry}/{image.repository}":
            raise TransferError(
                f"repository {image.repository} is at {uri}, "
                f"not at {plan.registry}/{image.repository}"
            )
    for image in content.images:
        _upload_blobs(ecr, plan.staged, image, jobs, journal)
        for manifest in image.graph.manifests[:-1]:
            # Two builds can share an image manifest. One that is there is
            # the same content, and it is not this import's write.
            if _manifest_exists(ecr, image.repository, manifest.digest):
                continue
            line = (
                f"put {manifest.role} manifest {manifest.digest} "
                f"in repository {image.repository}, untagged"
            )
            with _in_flight(pending, line):
                _put_manifest(ecr, image.repository, manifest, None)
            journal.append(line)
    for image in content.images:
        name = f"{plan.registry}/{image.repository}:{image.tag}"
        if _tag_digest(ecr, image.repository, image.tag) is not None:
            raise TransferError(f"{name} appeared during the import and was not overwritten")
        line = f"put {name} ({image.digest})"
        with _in_flight(pending, line):
            _put_manifest(ecr, image.repository, image.graph.manifests[-1], image.tag)
        journal.append(line)
    for artifact in content.artifacts:
        uri = f"s3://{plan.bucket}/{artifact.key}"
        appeared = f"{uri} appeared during the import and was not overwritten"
        if _object_exists(clients.s3, plan.bucket, artifact.key, plan.account):
            raise TransferError(appeared)
        body = plan.staged.read(artifact.path)
        sha256 = hashlib.sha256(body)
        if (len(body), sha256.hexdigest()) != content.files[artifact.path]:
            raise TransferError(f"{plan.staged.uri(artifact.path)} changed after it was checked")
        request: Dict[str, Any] = {
            "Bucket": plan.bucket,
            "Key": artifact.key,
            "Body": body,
            "ChecksumSHA256": base64.b64encode(sha256.digest()).decode("ascii"),
            "ExpectedBucketOwner": plan.account,
        }
        if if_none_match:
            # S3 then refuses the put if an object has appeared since the look above.
            request["IfNoneMatch"] = "*"
        line = f"put {uri}"
        with _in_flight(pending, line):
            try:
                clients.s3.put_object(**request)
            except Exception as error:
                code = aws_error_code(error)
                if code not in _PRECONDITION_FAILED:
                    raise
                # The key was free a moment ago and is taken now. botocore sends
                # a put again when the answer to it was lost, and S3 refuses that
                # second one: then the object has the bytes of this artifact.
                key = artifact.key
                found = _look(
                    lambda: _size_and_sha256(clients.s3, plan.bucket, key, plan.account),
                    uri,
                    str(code),
                )
                if found != content.files[artifact.path]:
                    raise _NotWritten(appeared) from None
                _log_sent_twice(uri, str(code))
        journal.append(line)
    line = f"created component version {plan.component_arn}:versions:{content.version}"
    with _in_flight(pending, line):
        # Greengrass processes requests that carry the same client token
        # once, and answers a later one with the result it kept of the first.
        # So the request that botocore sends again after a lost answer is not
        # refused as a second version. botocore adds a token of its own when
        # none is given. This one is new for every run of the import, so that
        # a version that was deleted meanwhile is created again.
        arn = clients.greengrass.create_component_version(
            inlineRecipe=plan.recipe, clientToken=str(uuid.uuid4())
        )["arn"]
    journal.append(f"created component version {arn}")
    _wait_until_deployable(clients.greengrass, arn, sleep)
    line = f"tagged {plan.component_arn} with {PORTAL_TAG_KEY}={PORTAL_TAG_VALUE}"
    with _in_flight(pending, line):
        clients.greengrass.tag_resource(
            resourceArn=plan.component_arn, tags={PORTAL_TAG_KEY: PORTAL_TAG_VALUE}
        )
    journal.append(line)
    for image in content.images:
        name = f"{plan.registry}/{image.repository}:{image.tag}"
        if _tag_digest(ecr, image.repository, image.tag) != image.digest:
            raise TransferError(f"{name} does not point at {image.digest} after the import")
    log(f"Import complete: {arn} is DEPLOYABLE, and every image tag has the digest of the export")


def import_build(
    clients: Clients,
    region: str,
    account: str,
    source: str,
    accept_higher_version: bool = False,
    dry_run: bool = False,
    jobs: int = DEFAULT_JOBS,
    journal: Optional[List[str]] = None,
    sleep: Callable[[float], None] = time.sleep,
    expect_description_sha256: Optional[str] = None,
    pending: Optional[List[str]] = None,
) -> None:
    """Import the export staged at `source` into `account` in `region`.
    Raises Refused when a check fails; nothing has been written then. Every
    write is noted in `journal` as it is made. While the request of a write
    is under way, `pending` holds the line it will be noted under: if the
    import stops there, the write may have been made.

    `expect_description_sha256` is the sha256 of `export-description.json` in
    the export folder. With it, a staged copy whose description is another
    one is refused."""
    if not REGION_RE.fullmatch(region) or not ACCOUNT_RE.fullmatch(account):
        raise TransferError(
            f"'{region}' and '{account}' are not a Region name and a 12-digit account ID"
        )
    expected = expect_description_sha256
    if expected is not None:
        expected = expected.lower()
        if not SHA256_RE.fullmatch(expected):
            raise TransferError(
                f"'{expect_description_sha256}' is not a sha256 of 64 hexadecimal digits"
            )
    try:
        plan = _prepare(clients, region, account, source, accept_higher_version, jobs, expected)
    except Refused:
        raise
    except TransferError as error:
        raise Refused([str(error)]) from None
    if dry_run:
        log("Dry run: every check passed. Nothing was written.")
        return
    _write(
        clients,
        plan,
        jobs,
        journal if journal is not None else [],
        pending if pending is not None else [],
        sleep,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Import an exported LocalServer build from S3 into the account of the "
        "credentials, under the same component name and version, without a rebuild.",
        epilog="See docs/localserver-build-export-import.md.",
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
        help="the 12-digit ID of the destination account; the import stops if the credentials "
        "belong to another account",
    )
    parser.add_argument(
        "--source",
        required=True,
        metavar="S3_URI",
        help="where the folder of one exported build was uploaded, s3://<bucket>/<prefix>, "
        "in a bucket the destination account owns",
    )
    parser.add_argument(
        "--accept-higher-version",
        action="store_true",
        help="import although the destination has a higher version of the component, "
        "which the Portal keeps offering as the latest",
    )
    parser.add_argument("--dry-run", action="store_true", help="run every check and write nothing")
    parser.add_argument(
        "--expect-description-sha256",
        metavar="SHA256",
        help="the sha256 of export-description.json in the export folder you kept, which the "
        "export printed; the import is refused if the staged description has another one",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        choices=range(1, MAX_JOBS + 1),
        default=DEFAULT_JOBS,
        metavar="N",
        help="how many files are checked or copied at a time, "
        f"1 to {MAX_JOBS} (default {DEFAULT_JOBS})",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    journal: List[str] = []
    pending: List[str] = []

    def report_writes() -> None:
        if not journal and not pending:
            print("Nothing was written.", file=sys.stderr)
            return
        if journal:
            print("Written before the import stopped:", file=sys.stderr)
            for line in journal:
                print(f"  {line}", file=sys.stderr)
        if pending:
            print(
                "Not known to be written. The import stopped while it waited for the answer "
                "to this write, so look before you repeat or remove anything. It would be "
                "listed as:",
                file=sys.stderr,
            )
            for line in pending:
                print(f"  {line}", file=sys.stderr)

    try:
        import_build(
            make_clients(args.region, pool_size=max(10, 2 * args.jobs)),
            args.region,
            args.account,
            args.source,
            accept_higher_version=args.accept_higher_version,
            dry_run=args.dry_run,
            jobs=args.jobs,
            journal=journal,
            expect_description_sha256=args.expect_description_sha256,
            pending=pending,
        )
    except Refused as refusal:
        print("REFUSED. Nothing was written.", file=sys.stderr)
        for reason in refusal.reasons:
            print(f"  {reason}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        report_writes()
        return 130
    except Exception as error:
        line = error_line(error)
        print(f"ERROR: {line or 'the import stopped on an unexpected error'}", file=sys.stderr)
        report_writes()
        if line is None:
            raise
        return 1
    if journal:
        log("Written:")
        for line in journal:
            log(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
