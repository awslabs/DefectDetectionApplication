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
"""Export one published LocalServer build from an AWS account to a folder.

The folder holds what import_localserver_build.py needs to create the same
component version in another account without a rebuild: the recipe as
Greengrass returns it, the S3 artifact, and each container image of the recipe
as an OCI image layout (one file per manifest and blob, named by its sha256).
`export-description.json` lists the size and sha256 of every other file.
See docs/localserver-build-export-import.md.

    export_localserver_build.py --region REGION --component NAME --version N.N.N \\
        --output-dir DIR
    export_localserver_build.py --verify DIR/NAME-N.N.N

The export only reads from AWS: STS GetCallerIdentity, Greengrass GetComponent,
S3 GetObject (asserting that the caller's account owns the bucket), and ECR
DescribeImages, BatchGetImage and GetDownloadUrlForLayer. Reading an image
manifest makes ECR record a pull time on that image. It needs no Docker.

Every manifest and blob is checked against its digest while it is written.
Before the description is written, every file is synced to the disk, dropped
from the page cache and read back, so that the comparison is made with what
the disk holds and not with what is still in memory. A folder with a
description is therefore a complete export. A run that stopped can be started
again: blobs already in the folder are checked and kept. `--verify` repeats
the read-back check on a finished export and makes no AWS call. Both say how
many bytes the kernel fetched from storage for the read-back, where Linux
counts that, and both end with the sha256 of the description, the recipe and
the S3 artifact, which an import of the export prints as well.

Runs on Python 3.9 or later with boto3. Exit status: 0 done, 1 stopped on an
error (or `--verify` found a difference), 2 usage error.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Tuple

from localserver_build_transfer import (
    DESCRIPTION_FILE,
    EXPORT_KIND,
    FORMAT_VERSION,
    MAX_ARTIFACT_BYTES,
    OCI_INDEX,
    READ_CHUNK,
    RECIPE_FILE,
    Blob,
    Clients,
    ImageGraph,
    ImageRef,
    ObjectRef,
    TransferError,
    aws_error_code,
    aws_error_text,
    blob_path,
    caller_identity,
    check_build_arguments,
    checksum_lines,
    component_arn,
    digest_hex,
    error_line,
    format_size,
    log,
    make_clients,
    parse_description,
    parse_recipe,
    read_export,
    registry_host,
    sha256_hex,
    validate_description,
    walk_image,
)

DOWNLOAD_TIMEOUT_SECONDS = 120
IN_TOTO_MEDIA_TYPE = "application/vnd.in-toto+json"
MAX_ATTESTATION_BYTES = 4 * 1024 * 1024

Files = Dict[str, Tuple[int, str]]


def open_https_url(url: str) -> BinaryIO:
    """Open a layer download address. The address is a presigned URL: it is
    never logged, and only https is followed."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise TransferError("ECR returned a layer download address that is not https")
    # nosec B310 below: the scheme was checked to be https just above.
    return urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_SECONDS)  # nosec B310


def _local(export_dir: str, path: str) -> str:
    return os.path.join(export_dir, *path.split("/"))


def _sync_and_drop(descriptor: int) -> None:
    """Have the kernel write a file to the disk and drop it from the page
    cache, so that the next read of it comes from the disk. Without this a
    file that was just written is read back from memory, which shows what
    was written and not what the disk holds.

    Best effort. `posix_fadvise` exists on Linux and most Unix systems, not on
    macOS or Windows, and Windows syncs only a file that is open for writing.
    The kernel drops only pages that are written out, hence the sync first."""
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    advise = getattr(os, "posix_fadvise", None)
    if advise is not None:
        try:
            advise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass


def _sync_folder(folder: str) -> None:
    """Have the kernel write a folder to the disk, so that the names of the
    files in it are there as well as their content. Best effort: Windows does
    not open a folder."""
    try:
        descriptor = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _read_from_disk(filename: str) -> bytes:
    with open(filename, "rb") as handle:
        _sync_and_drop(handle.fileno())
        return handle.read()


def _hash_file(filename: str, from_disk: bool = False) -> Tuple[int, str]:
    hasher = hashlib.sha256()
    size = 0
    with open(filename, "rb") as handle:
        if from_disk:
            _sync_and_drop(handle.fileno())
        while True:
            chunk = handle.read(READ_CHUNK)
            if not chunk:
                return size, hasher.hexdigest()
            hasher.update(chunk)
            size += len(chunk)


def _storage_bytes_read() -> Optional[int]:
    """How many bytes the kernel has fetched from storage for this process,
    where Linux counts them, else None. A read that is served from the page
    cache adds nothing to the count."""
    try:
        with open("/proc/self/io", encoding="ascii") as handle:
            for line in handle:
                name, _, value = line.partition(":")
                if name == "read_bytes":
                    return int(value)
    except (OSError, ValueError):
        pass
    return None


def _read_back_line(size: int, before: Optional[int]) -> str:
    """One line on where the bytes of a read-back came from. `before` is the
    count of _storage_bytes_read when the read-back started."""
    after = _storage_bytes_read()
    if before is None or after is None:
        return (
            f"Read back {format_size(size)}. Whether they came from the disk or from memory "
            "is not known on this platform"
        )
    fetched = after - before
    if fetched >= size:
        return (
            f"Read back {format_size(size)} from the disk: "
            f"the kernel fetched {format_size(fetched)} from storage for it"
        )
    return (
        f"Read back {format_size(size)}, but not all of them from the disk: the kernel fetched "
        f"only {format_size(fetched)} from storage for it. The rest came from memory, or this "
        "file system does not count it"
    )


def _write_file(export_dir: str, path: str, content: bytes, files: Files) -> None:
    """Write one file of the export through a `.partial` name, so that a file
    under its final name is always whole."""
    target = _local(export_dir, path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target + ".partial", "wb") as handle:
        handle.write(content)
    os.replace(target + ".partial", target)
    files[path] = (len(content), hashlib.sha256(content).hexdigest())


def _export_object(
    s3: Any, export_dir: str, account: str, found: ObjectRef, path: str, files: Files
) -> None:
    """Copy one S3 artifact of the recipe. The read asserts that `account`
    owns the bucket, and the content must have the digest Greengrass recorded
    in the recipe when the component version was created."""
    try:
        response = s3.get_object(Bucket=found.bucket, Key=found.key, ExpectedBucketOwner=account)
    except Exception as error:
        if aws_error_code(error) is None:
            raise
        raise TransferError(
            f"cannot read s3://{found.bucket}/{found.key} as an object of account {account}: "
            f"{aws_error_text(error)}"
        ) from None
    if response.get("ContentLength", 0) > MAX_ARTIFACT_BYTES:
        raise TransferError(
            f"s3://{found.bucket}/{found.key} is larger than {format_size(MAX_ARTIFACT_BYTES)}: "
            "this tool "
            "copies LocalServer builds whose S3 artifact holds scripts, with the images in ECR"
        )
    content = response["Body"].read()
    recorded = found.sha256_base64
    if (
        recorded is not None
        and base64.b64encode(hashlib.sha256(content).digest()).decode("ascii") != recorded
    ):
        raise TransferError(
            f"s3://{found.bucket}/{found.key} does not have the digest the recipe records for it"
        )
    _write_file(export_dir, path, content, files)


def _fetch_blob(
    ecr: Any,
    export_dir: str,
    repository: str,
    blob: Blob,
    path: str,
    embedded: Optional[bytes],
    open_url: Callable[[str], BinaryIO],
) -> str:
    """Put one config or layer blob in the folder and say how. A blob is kept
    under its final name only after its size and sha256 were checked."""
    target = _local(export_dir, path)
    expected = (blob.size, digest_hex(blob.digest))
    if os.path.isfile(target) and _hash_file(target) == expected:
        return "already in the folder"
    os.makedirs(os.path.dirname(target), exist_ok=True)
    partial = target + ".partial"
    if embedded is not None:
        with open(partial, "wb") as handle:
            handle.write(embedded)
        os.replace(partial, target)
        return "embedded in its manifest"
    response = ecr.get_download_url_for_layer(repositoryName=repository, layerDigest=blob.digest)
    hasher = hashlib.sha256()
    size = 0
    try:
        with open_url(response["downloadUrl"]) as source, open(partial, "wb") as handle:
            while True:
                chunk = source.read(READ_CHUNK)
                if not chunk:
                    break
                hasher.update(chunk)
                size += len(chunk)
                handle.write(chunk)
    except TransferError:
        raise
    except Exception as error:
        # The text of the error is left out, because it could quote the
        # download address, which is a presigned URL.
        status = getattr(error, "code", None)
        number = getattr(error, "errno", None)
        if isinstance(status, int):
            detail = f"HTTP {status}"
        elif isinstance(error, OSError) and isinstance(number, int):
            detail = os.strerror(number)
        else:
            detail = type(error).__name__
        _remove(partial)
        raise TransferError(
            f"the download of blob {blob.digest} of {repository} failed: {detail}"
        ) from None
    if (size, hasher.hexdigest()) != expected:
        _remove(partial)
        raise TransferError(
            f"blob {blob.digest} of {repository} arrived with another size or sha256 "
            "and was not kept"
        )
    os.replace(partial, target)
    return "downloaded"


def _remove(filename: str) -> None:
    try:
        os.remove(filename)
    except OSError:
        pass


def _find_revision(value: Any) -> Optional[str]:
    if isinstance(value, dict):
        vcs = value.get("vcs")
        revision = vcs.get("revision") if isinstance(vcs, dict) else None
        if isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision):
            return revision
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            found = _find_revision(item)
            if found:
                return found
    return None


def _source_revision(export_dir: str, layout: str, graph: ImageGraph) -> Optional[str]:
    """The source commit BuildKit recorded in the provenance attestation of
    the image, when the image has one. Informative only: no failure here stops
    an export."""
    for manifest in graph.manifests:
        if manifest.role != "attestation":
            continue
        for layer in json.loads(manifest.content.decode("utf-8")).get("layers", []):
            if (
                layer.get("mediaType") != IN_TOTO_MEDIA_TYPE
                or layer.get("size", 0) > MAX_ATTESTATION_BYTES
            ):
                continue
            try:
                with open(_local(export_dir, blob_path(layout, layer["digest"])), "rb") as handle:
                    revision = _find_revision(json.loads(handle.read().decode("utf-8")))
            except (OSError, ValueError):
                continue
            if revision:
                return revision
    return None


def _export_image(
    ecr: Any, export_dir: str, image: ImageRef, files: Files, open_url: Callable[[str], BinaryIO]
) -> Dict[str, Any]:
    """Write one image as an OCI image layout under images/<repository> and
    return its entry of the description. The tag is resolved to a digest once
    and everything is then read by digest, so a tag that moves during the
    export cannot mix two images."""
    name = f"{image.repository}:{image.tag}"
    try:
        detail = ecr.describe_images(
            repositoryName=image.repository, imageIds=[{"imageTag": image.tag}]
        )["imageDetails"][0]
    except Exception as error:
        if aws_error_code(error) not in ("ImageNotFoundException", "RepositoryNotFoundException"):
            raise
        raise TransferError(
            f"image {name} is not in the registry: {aws_error_text(error)}"
        ) from None

    def read_manifest(digest: str) -> Tuple[bytes, Optional[str]]:
        response = ecr.batch_get_image(
            repositoryName=image.repository, imageIds=[{"imageDigest": digest}]
        )
        found = response.get("images") or []
        if len(found) != 1 or not isinstance(found[0].get("imageManifest"), str):
            failures = "; ".join(
                f"{failure.get('failureCode')}: {failure.get('failureReason')}"
                for failure in response.get("failures") or []
            )
            raise TransferError(
                f"ECR returned no manifest {digest} for {name}"
                + (f" ({failures})" if failures else "")
            )
        return found[0]["imageManifest"].encode("utf-8"), found[0].get("imageManifestMediaType")

    graph = walk_image(read_manifest, detail["imageDigest"], detail.get("imageManifestMediaType"))
    top = graph.manifests[-1]
    layout = f"images/{image.repository}"
    log(f"Image {name}: {top.digest}, {len(graph.manifests)} manifests, {len(graph.blobs)} blobs")
    for manifest in graph.manifests:
        _write_file(export_dir, blob_path(layout, manifest.digest), manifest.content, files)
    for number, blob in enumerate(graph.blobs, start=1):
        path = blob_path(layout, blob.digest)
        how = _fetch_blob(
            ecr, export_dir, image.repository, blob, path, graph.embedded.get(blob.digest), open_url
        )
        files[path] = (blob.size, digest_hex(blob.digest))
        log(f"  [{number}/{len(graph.blobs)}] {blob.digest[:19]} {format_size(blob.size)}: {how}")
    index = {
        "schemaVersion": 2,
        "mediaType": OCI_INDEX,
        "manifests": [
            {
                "mediaType": top.media_type,
                "digest": top.digest,
                "size": len(top.content),
                "annotations": {"org.opencontainers.image.ref.name": image.tag},
            }
        ],
    }
    _write_file(export_dir, f"{layout}/oci-layout", b'{"imageLayoutVersion": "1.0.0"}\n', files)
    _write_file(
        export_dir,
        f"{layout}/index.json",
        (json.dumps(index, indent=2) + "\n").encode("utf-8"),
        files,
    )
    entry: Dict[str, Any] = {
        "repository": image.repository,
        "tag": image.tag,
        "digest": top.digest,
        "mediaType": top.media_type,
        "layout": layout,
        "imageSizeInBytes": detail.get("imageSizeInBytes"),
        "manifests": [
            {
                "digest": manifest.digest,
                "mediaType": manifest.media_type,
                "role": manifest.role,
                **({"platform": manifest.platform} if manifest.platform else {}),
            }
            for manifest in graph.manifests
        ],
    }
    pushed = detail.get("imagePushedAt")
    if isinstance(pushed, datetime):
        entry["pushedAt"] = pushed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    revision = _source_revision(export_dir, layout, graph)
    if revision:
        entry["sourceRevision"] = revision
    return entry


def _log_checksums(stored: bytes, description: Dict[str, Any]) -> None:
    """Print the sha256 of the description as it is stored, of the recipe and
    of each S3 artifact. They are what an import is compared with."""
    log(
        "sha256 of the description, the recipe and the S3 artifact. "
        "An import of this export prints the same lines:"
    )
    for line in checksum_lines(sha256_hex(stored), description):
        log(f"  {line}")


def verify_export(export_dir: str, description: Optional[Dict[str, Any]] = None) -> List[str]:
    """Read an export back from disk and return what is wrong with it: a file
    that is missing, a file the description does not list, a file whose size
    or sha256 differs, or a recipe or image that does not fit the description.
    An empty list means the folder is exactly the export it describes. Each
    file is synced and dropped from the page cache before it is read, so that
    the read comes from the disk where the platform allows that."""

    def read(path: str) -> bytes:
        return _read_from_disk(_local(export_dir, path))

    try:
        if description is None:
            description = parse_description(read(DESCRIPTION_FILE))
        else:
            validate_description(description)
    except OSError:
        return [f"{DESCRIPTION_FILE} cannot be read: {export_dir} is not a complete export"]
    except TransferError as error:
        return [str(error)]
    listed = {entry["path"]: (entry["size"], entry["sha256"]) for entry in description["files"]}
    present = set()
    for folder, _, names in os.walk(export_dir):
        for name in names:
            present.add(
                os.path.relpath(os.path.join(folder, name), export_dir).replace(os.sep, "/")
            )
    present.discard(DESCRIPTION_FILE)
    problems = [f"{path} is missing" for path in sorted(set(listed) - present)]
    problems += [f"{path} is not part of the export" for path in sorted(present - set(listed))]
    for path in sorted(set(listed) & present):
        if _hash_file(_local(export_dir, path), from_disk=True) != listed[path]:
            problems.append(f"{path} does not have the recorded size and sha256")
    if not problems:
        try:
            read_export(description, read)
        except TransferError as error:
            problems.append(str(error))
    return problems


def export_build(
    clients: Clients,
    region: str,
    component: str,
    version: str,
    output_dir: str,
    open_url: Optional[Callable[[str], BinaryIO]] = None,
) -> str:
    """Export `component` `version` from the account of the credentials in
    `region` to `<output_dir>/<component>-<version>` and return that path.
    `open_url` opens a layer download address; by default, open_https_url."""
    check_build_arguments(region, component, version)
    account, partition = caller_identity(clients.sts)
    export_dir = os.path.join(output_dir, f"{component}-{version}")
    if os.path.exists(os.path.join(export_dir, DESCRIPTION_FILE)):
        raise TransferError(
            f"{export_dir} already holds a complete export, which is not overwritten. "
            "Check it with --verify, or remove the folder to export again."
        )
    log(f"Exporting {component} {version} from account {account}, Region {region}, to {export_dir}")
    arn = f"{component_arn(partition, region, account, component)}:versions:{version}"
    try:
        recipe_bytes = bytes(
            clients.greengrass.get_component(arn=arn, recipeOutputFormat="JSON")["recipe"]
        )
    except Exception as error:
        if aws_error_code(error) != "ResourceNotFoundException":
            raise
        raise TransferError(
            f"{component} {version} is not a component version of account {account} in {region}"
        ) from None
    _, found = parse_recipe(recipe_bytes)
    if (found.component, found.version) != (component, version):
        raise TransferError(f"Greengrass returned the recipe of {found.component} {found.version}")
    if found.registry != registry_host(account, region, partition):
        raise TransferError(
            f"the images of the recipe are in {found.registry}, not in the private registry of "
            f"account {account} in {region}"
        )

    os.makedirs(export_dir, exist_ok=True)
    files: Files = {}
    _write_file(export_dir, RECIPE_FILE, recipe_bytes, files)
    artifacts = []
    for found_object in found.objects:
        path = "artifacts/" + found_object.key.rsplit("/", 1)[-1]
        if path in files:
            raise TransferError(f"two S3 artifacts of the recipe have the file name of {path}")
        _export_object(clients.s3, export_dir, account, found_object, path, files)
        artifacts.append({"path": path, "key": found_object.key})
        log(
            f"S3 artifact {found_object.key}: {format_size(files[path][0])}, "
            f"sha256 {files[path][1]}"
        )
    images = [
        _export_image(clients.ecr, export_dir, image, files, open_url or open_https_url)
        for image in found.images
    ]

    description = {
        "kind": EXPORT_KIND,
        "formatVersion": FORMAT_VERSION,
        "exportedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "component": {"name": component, "version": version},
        "source": {
            "account": account,
            "region": region,
            "registry": found.registry,
            "bucket": found.bucket,
        },
        "artifacts": artifacts,
        "images": images,
        "files": [
            {"path": path, "size": size, "sha256": sha256}
            for path, (size, sha256) in sorted(files.items())
        ],
    }
    log("Syncing every file to the disk and reading it back")
    for folder, _, _ in os.walk(export_dir):
        _sync_folder(folder)
    total = sum(size for size, _ in files.values())
    before = _storage_bytes_read()
    problems = verify_export(export_dir, description)
    if problems:
        raise TransferError("the exported files do not verify: " + "; ".join(problems))
    log(_read_back_line(total, before))
    target = os.path.join(export_dir, DESCRIPTION_FILE)
    with open(target + ".partial", "w", encoding="utf-8") as handle:
        handle.write(json.dumps(description, indent=2) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(target + ".partial", target)
    _sync_folder(export_dir)
    # The description is the file an import is compared with, so it is read
    # back from the disk too, and its sha256 is the one of the stored file.
    stored = _read_from_disk(target)
    if parse_description(stored) != description:
        raise TransferError(
            f"{DESCRIPTION_FILE} does not read back from the disk as it was written"
        )
    _log_checksums(stored, description)
    log(f"Export complete: {len(files) + 1} files, {format_size(total)}, in {export_dir}")
    return export_dir


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Export one published LocalServer build from an AWS account to a folder, "
        "or check a folder that holds an export.",
        epilog="See docs/localserver-build-export-import.md.",
    )
    parser.add_argument(
        "--region",
        help="the Region that holds the build; always given, never taken from the profile",
    )
    parser.add_argument(
        "--component", help="the component name, for example aws.edgeml.dda.LocalServer.arm64JP7"
    )
    parser.add_argument("--version", help="the component version to export, N.N.N")
    parser.add_argument(
        "--output-dir", help="the export is written to <output-dir>/<component>-<version>"
    )
    parser.add_argument(
        "--verify",
        metavar="EXPORT_DIR",
        help="make no AWS call: read the export in EXPORT_DIR back from disk and compare every "
        "file "
        "with its recorded size and sha256",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    export_arguments = (args.region, args.component, args.version, args.output_dir)
    if args.verify:
        if any(export_arguments):
            parser.error("--verify takes no other argument")
        before = _storage_bytes_read()
        problems = verify_export(args.verify)
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        if problems:
            return 1
        stored = _read_from_disk(os.path.join(args.verify, DESCRIPTION_FILE))
        description = parse_description(stored)
        files = description["files"]
        total = sum(entry["size"] for entry in files)
        log(_read_back_line(total, before))
        _log_checksums(stored, description)
        log(
            f"Verified: {len(files)} files, {format_size(total)}, "
            "each with its recorded size and sha256"
        )
        return 0
    if not all(export_arguments):
        parser.error("--region, --component, --version and --output-dir are all required")
    try:
        export_build(
            make_clients(args.region), args.region, args.component, args.version, args.output_dir
        )
    except Exception as error:
        line = error_line(error)
        if line is None:
            raise
        print(f"ERROR: {line}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
