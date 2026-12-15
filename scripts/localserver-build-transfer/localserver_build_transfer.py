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
"""Shared code of the LocalServer build export and import tools.

export_localserver_build.py copies one published LocalServer build out of an
AWS account into a folder, and import_localserver_build.py creates the same
build in another account from a copy of that folder in S3. Both are described
in docs/localserver-build-export-import.md.

A build is what a device needs to run one version of a LocalServer component:
the Greengrass recipe, the S3 artifact (a zip with the Compose file and the
host scripts) and the container images the recipe names in the account's
private ECR registry. This module holds what both tools need to agree on:

* the layout of an export and its description file (`export-description.json`),
  which lists the size and sha256 of every other file;
* how a recipe names its artifacts, and how the registry host and the bucket
  name in it are replaced with those of another account or Region;
* how an image is walked from its tag: an image index with its image and
  attestation manifests, or a single image manifest, and the config and layer
  blobs they refer to.

Nothing here imports boto3 at module level, so the tests run without it. AWS
errors are told apart by their error code (`aws_error_code`), not by exception
class.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

DESCRIPTION_FILE = "export-description.json"
RECIPE_FILE = "recipe.json"
EXPORT_KIND = "dda-localserver-build-export"
FORMAT_VERSION = 1

# The tag the Portal's component screen lists private components by. The
# publish scripts set it on the component (not on the version).
PORTAL_TAG_KEY = "dda-portal:managed"
PORTAL_TAG_VALUE = "true"

# The component artifact bucket of an account and Region, as the publish
# scripts derive it (scripts/s3-bucket-owner-guard.sh).
COMPONENT_BUCKET_PREFIX = "dda-component"

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
DOCKER_MANIFEST_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
INDEX_MEDIA_TYPES = (OCI_INDEX, DOCKER_MANIFEST_LIST)
MANIFEST_MEDIA_TYPES = (OCI_MANIFEST, DOCKER_MANIFEST)

# How BuildKit marks the attestation manifest of an image in an image index.
ATTESTATION_ANNOTATION = "vnd.docker.reference.type"
ATTESTATION_VALUE = "attestation-manifest"

READ_CHUNK = 1024 * 1024

# The S3 artifact of a LocalServer published with its images in ECR is a zip
# of the Compose file and host scripts, a few tens of KB. Both tools hold it in
# memory, so anything far larger is refused as a build of another shape.
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024

COMPONENT_NAME_RE = re.compile(r"aws\.edgeml\.dda\.LocalServer(?:\.[A-Za-z0-9_-]+)*")
VERSION_RE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
REGION_RE = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+")
ACCOUNT_RE = re.compile(r"[0-9]{12}")
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
BUCKET_RE = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
# The repository name pattern of the ECR API.
_REPOSITORY = r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*)*"
REPOSITORY_RE = re.compile(_REPOSITORY)
# The host of a private ECR registry.
ECR_REGISTRY_RE = re.compile(
    r"(?P<account>[0-9]{12})\.dkr\.ecr\.(?P<region>[a-z0-9-]+)\.amazonaws\.com(?:\.cn)?"
)
DOCKER_URI_RE = re.compile(
    r"docker:(?P<registry>[^/\s]+)/(?P<repository>" + _REPOSITORY + r"):(?P<tag>[^:/@\s]+)"
)
S3_URI_RE = re.compile(r"s3://(?P<bucket>[^/\s]+)/(?P<key>\S+)")
_PATH_CHARS_RE = re.compile(r"[A-Za-z0-9._/+=@-]+")


class TransferError(Exception):
    """A problem the tools report in one line, without a traceback."""


class Refused(TransferError):
    """One or more checks failed before anything was written."""

    def __init__(self, reasons: List[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = list(reasons)


class Clients(NamedTuple):
    """The four AWS clients a tool uses, all for one Region."""

    sts: Any
    ecr: Any
    s3: Any
    greengrass: Any


def make_clients(region: str, pool_size: int = 10) -> Clients:
    """boto3 clients for `region`. The Region is passed to every client, so
    no call falls back to the default Region of the profile or environment.
    An S3 client still follows S3's redirect to the Region a bucket is in, so
    the import asks S3 where the component bucket is before it writes to it."""
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise TransferError(
            "boto3 is not installed for this interpreter (python3 -m pip install boto3)"
        ) from None
    config = Config(
        region_name=region,
        retries={"max_attempts": 10, "mode": "standard"},
        max_pool_connections=pool_size,
    )
    session = boto3.session.Session(region_name=region)
    return Clients(
        *(
            session.client(service, region_name=region, config=config)
            for service in ("sts", "ecr", "s3", "greengrassv2")
        )
    )


_LOG_LOCK = threading.Lock()


def log(message: str) -> None:
    """Print one line. Worker threads report progress through this too."""
    with _LOG_LOCK:
        print(message, flush=True)


def aws_error_code(error: BaseException) -> Optional[str]:
    """The error code of a botocore ClientError, or None for anything else."""
    response = getattr(error, "response", None)
    if isinstance(response, dict) and isinstance(response.get("Error"), dict):
        code = response["Error"].get("Code")
        return None if code is None else str(code)
    return None


def aws_error_text(error: BaseException) -> str:
    """`<code>: <message>` of a botocore ClientError, else the exception's type."""
    code = aws_error_code(error)
    if code is None:
        return type(error).__name__
    message = getattr(error, "response")["Error"].get("Message") or ""
    return f"{code}: {message}".rstrip(": ")


def error_line(error: BaseException) -> Optional[str]:
    """One line for an error a tool expects: its own, an AWS error response,
    or a botocore error such as missing credentials. None for anything else,
    which the tools let through with its traceback."""
    if isinstance(error, TransferError):
        return str(error)
    if aws_error_code(error) is not None:
        return aws_error_text(error)
    if type(error).__module__.split(".")[0] == "botocore":
        return f"{type(error).__name__}: {error}"
    return None


def caller_identity(sts: Any) -> Tuple[str, str]:
    """The account and the partition (`aws`, `aws-cn`, ...) of the credentials."""
    identity = sts.get_caller_identity()
    account = str(identity["Account"])
    parts = str(identity.get("Arn", "")).split(":")
    partition = parts[1] if len(parts) > 1 and parts[1] else "aws"
    return account, partition


def registry_host(account: str, region: str, partition: str = "aws") -> str:
    """The host of the private ECR registry of an account in a Region."""
    suffix = "amazonaws.com.cn" if partition == "aws-cn" else "amazonaws.com"
    return f"{account}.dkr.ecr.{region}.{suffix}"


def component_bucket_name(region: str, account: str) -> str:
    return f"{COMPONENT_BUCKET_PREFIX}-{region}-{account}"


def component_arn(partition: str, region: str, account: str, name: str) -> str:
    return f"arn:{partition}:greengrass:{region}:{account}:components:{name}"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_hex(digest: str) -> str:
    """The hex part of a `sha256:<hex>` digest."""
    return digest.split(":", 1)[1]


def blob_path(layout: str, digest: str) -> str:
    """Where an OCI image layout keeps the blob or manifest with this digest."""
    return f"{layout}/blobs/sha256/{digest_hex(digest)}"


def format_size(size: int) -> str:
    for unit, factor in (("GB", 10**9), ("MB", 10**6), ("KB", 10**3)):
        if size >= factor:
            return f"{size:,} bytes ({size / factor:.2f} {unit})"
    return f"{size:,} bytes"


def is_safe_relative_path(path: Any) -> bool:
    """True for a relative path with `/` separators that stays inside its root."""
    if not isinstance(path, str) or not _PATH_CHARS_RE.fullmatch(path):
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def version_key(version: str) -> Optional[Tuple[int, int, int]]:
    """`(major, minor, patch)` of an `N.N.N` version, else None."""
    match = VERSION_RE.fullmatch(version)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None


def check_build_arguments(region: str, component: str, version: str) -> None:
    """Refuse a Region, component name or version this tool was not made for."""
    if not REGION_RE.fullmatch(region):
        raise TransferError(f"'{region}' is not an AWS Region name")
    if not COMPONENT_NAME_RE.fullmatch(component):
        raise TransferError(
            f"'{component}' is not a LocalServer component (aws.edgeml.dda.LocalServer[.<variant>])"
        )
    if version_key(version) is None:
        raise TransferError(f"'{version}' is not a component version of the form N.N.N")


# --------------------------------------------------------------------------- #
# Recipe
# --------------------------------------------------------------------------- #
class ImageRef(NamedTuple):
    """A `docker:<registry>/<repository>:<tag>` artifact of a recipe."""

    registry: str
    repository: str
    tag: str


class ObjectRef(NamedTuple):
    """An `s3://<bucket>/<key>` artifact of a recipe. `sha256_base64` is the
    `Digest` Greengrass computed when the component version was created."""

    bucket: str
    key: str
    sha256_base64: Optional[str]


class RecipeArtifacts(NamedTuple):
    component: str
    version: str
    registry: str
    bucket: str
    images: List[ImageRef]
    objects: List[ObjectRef]


def _field(mapping: Any, name: str) -> Any:
    """A recipe field, whatever the case of its key: Greengrass returns `Uri`
    for the `URI` that its guide and the publish scripts write."""
    if isinstance(mapping, dict):
        for key, value in mapping.items():
            if isinstance(key, str) and key.lower() == name.lower():
                return value
    return None


def parse_recipe(recipe_bytes: bytes) -> Tuple[Any, RecipeArtifacts]:
    """Parse a recipe in JSON, as `GetComponent` returns it, and list its
    artifacts. Only the shape of a LocalServer published with its images in
    ECR is accepted: every artifact is an image in one private ECR registry or
    an object in one S3 bucket, and there is at least one of each."""
    try:
        recipe = json.loads(recipe_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TransferError("the recipe is not JSON") from None
    component = _field(recipe, "ComponentName")
    version = _field(recipe, "ComponentVersion")
    if not isinstance(component, str) or not isinstance(version, str):
        raise TransferError("the recipe has no ComponentName or ComponentVersion")
    images: List[ImageRef] = []
    objects: List[ObjectRef] = []
    manifests = _field(recipe, "Manifests")
    for manifest in manifests if isinstance(manifests, list) else []:
        artifacts = _field(manifest, "Artifacts")
        for artifact in artifacts if isinstance(artifacts, list) else []:
            uri = _field(artifact, "Uri")
            docker = DOCKER_URI_RE.fullmatch(uri) if isinstance(uri, str) else None
            s3 = S3_URI_RE.fullmatch(uri) if isinstance(uri, str) else None
            if docker and TAG_RE.fullmatch(docker.group("tag")):
                image = ImageRef(
                    docker.group("registry"), docker.group("repository"), docker.group("tag")
                )
                if image not in images:
                    images.append(image)
            elif (
                s3
                and BUCKET_RE.fullmatch(s3.group("bucket"))
                and is_safe_relative_path(s3.group("key"))
            ):
                algorithm = _field(artifact, "Algorithm")
                digest = _field(artifact, "Digest")
                known = isinstance(digest, str) and str(algorithm).upper() in ("SHA-256", "SHA256")
                found = ObjectRef(s3.group("bucket"), s3.group("key"), digest if known else None)
                if (found.bucket, found.key) not in [(o.bucket, o.key) for o in objects]:
                    objects.append(found)
            else:
                raise TransferError(f"the recipe has an artifact this tool cannot copy: {uri!r}")
    if not images or not objects:
        raise TransferError(
            "the recipe does not name at least one container image and one S3 artifact: "
            "this tool copies LocalServer builds published with their images in ECR"
        )
    repositories = [image.repository for image in images]
    if len(set(repositories)) != len(repositories):
        raise TransferError(
            "the recipe names two images in one repository, which this tool does not copy"
        )
    registries = sorted({image.registry for image in images})
    buckets = sorted({found.bucket for found in objects})
    if len(registries) != 1 or not ECR_REGISTRY_RE.fullmatch(registries[0]):
        raise TransferError(
            f"the images of the recipe are not in one private ECR registry: {', '.join(registries)}"
        )
    if len(buckets) != 1:
        raise TransferError(
            f"the S3 artifacts of the recipe are in several buckets: {', '.join(buckets)}"
        )
    return recipe, RecipeArtifacts(component, version, registries[0], buckets[0], images, objects)


def rewrite_recipe(
    recipe: Any, source_registry: str, source_bucket: str, target_registry: str, target_bucket: str
) -> Tuple[Any, int, int]:
    """A copy of `recipe` in which every image reference points at
    `target_registry` and every S3 artifact at `target_bucket`. Returns the
    copy and how often the registry and the bucket were replaced: in a
    LocalServer recipe, four times and once. The import checks afterwards that
    nothing else in the recipe names the source account."""
    old_registry, new_registry = f"{source_registry}/", f"{target_registry}/"
    old_bucket, new_bucket = f"s3://{source_bucket}/", f"s3://{target_bucket}/"
    counts = [0, 0]

    def visit(value: Any) -> Any:
        if isinstance(value, str):
            counts[0] += value.count(old_registry)
            counts[1] += value.count(old_bucket)
            return value.replace(old_registry, new_registry).replace(old_bucket, new_bucket)
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, dict):
            return {key: visit(item) for key, item in value.items()}
        return value

    return visit(recipe), counts[0], counts[1]


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #
class Blob(NamedTuple):
    """A config or layer blob: what the ECR API calls a layer."""

    digest: str
    size: int


class Manifest(NamedTuple):
    digest: str
    media_type: str
    content: bytes
    role: str  # "index", "image" or "attestation"
    platform: Optional[str]


class ImageGraph(NamedTuple):
    """Everything one tag refers to. `manifests` is in the order a registry
    accepts them: image manifests, then attestation manifests, then the index
    that lists them. The last one is the manifest the tag points at. `blobs`
    has each config and layer blob once. `embedded` holds the content of the
    blobs a manifest carries inline (the `data` field of a descriptor)."""

    manifests: List[Manifest]
    blobs: List[Blob]
    embedded: Dict[str, bytes]


# Reads the manifest with a digest. Returns its bytes and, when the reader
# knows it, the media type the registry reports for it.
ManifestReader = Callable[[str], Tuple[bytes, Optional[str]]]


def _descriptor(descriptor: Any, what: str) -> Tuple[str, int]:
    digest = descriptor.get("digest") if isinstance(descriptor, dict) else None
    size = descriptor.get("size") if isinstance(descriptor, dict) else None
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise TransferError(f"{what} has no sha256 digest")
    if not isinstance(size, int) or isinstance(size, bool) or size < 1:
        raise TransferError(f"{what} {digest} has no size, or a size of zero")
    return digest, size


def _parse_manifest(content: bytes, digest: str) -> Dict[str, Any]:
    if "sha256:" + sha256_hex(content) != digest:
        raise TransferError(f"manifest {digest} does not have that sha256")
    try:
        document = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TransferError(f"manifest {digest} is not JSON") from None
    if not isinstance(document, dict):
        raise TransferError(f"manifest {digest} is not a JSON object")
    return document


def _collect_blobs(
    document: Dict[str, Any], digest: str, blobs: Dict[str, int], embedded: Dict[str, bytes]
) -> None:
    layers = document.get("layers")
    descriptors: List[Any] = [document.get("config")]
    descriptors += layers if isinstance(layers, list) else []
    for descriptor in descriptors:
        blob, size = _descriptor(descriptor, f"a config or layer of manifest {digest}")
        if blobs.setdefault(blob, size) != size:
            raise TransferError(f"blob {blob} is listed with two different sizes")
        data = descriptor.get("data")
        if isinstance(data, str):
            try:
                content = base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError):
                raise TransferError(f"the embedded content of blob {blob} is not base64") from None
            if len(content) != size or "sha256:" + sha256_hex(content) != blob:
                raise TransferError(
                    f"the embedded content of blob {blob} does not match its digest"
                )
            embedded[blob] = content


def walk_image(
    read_manifest: ManifestReader, digest: str, media_type: Optional[str] = None
) -> ImageGraph:
    """Read the manifest `digest` and everything it refers to. Every manifest
    is checked against its digest. An image index may list image manifests and
    attestation manifests; an index inside an index and the schema 1 manifest
    format are refused."""
    content, reported = read_manifest(digest)
    document = _parse_manifest(content, digest)
    media_type = media_type or reported or document.get("mediaType")
    if reported and reported != media_type:
        raise TransferError(f"manifest {digest} is {reported}, not {media_type}")
    blobs: Dict[str, int] = {}
    embedded: Dict[str, bytes] = {}
    if media_type in MANIFEST_MEDIA_TYPES:
        _collect_blobs(document, digest, blobs, embedded)
        manifests = [Manifest(digest, media_type, content, "image", None)]
    elif media_type in INDEX_MEDIA_TYPES:
        children: Dict[str, Manifest] = {}
        entries = document.get("manifests")
        for entry in entries if isinstance(entries, list) else []:
            child, size = _descriptor(entry, f"an entry of image index {digest}")
            child_type = entry.get("mediaType")
            if child_type not in MANIFEST_MEDIA_TYPES:
                raise TransferError(
                    f"image index {digest} lists {child} of unsupported type {child_type!r}"
                )
            child_content, child_reported = read_manifest(child)
            child_document = _parse_manifest(child_content, child)
            if child_reported and child_reported != child_type:
                raise TransferError(f"manifest {child} is {child_reported}, not {child_type}")
            if len(child_content) != size:
                raise TransferError(
                    f"manifest {child} does not have the size image index {digest} lists"
                )
            _collect_blobs(child_document, child, blobs, embedded)
            annotations = entry.get("annotations")
            attestation = (
                isinstance(annotations, dict)
                and annotations.get(ATTESTATION_ANNOTATION) == ATTESTATION_VALUE
            )
            platform = entry.get("platform")
            name = None
            if isinstance(platform, dict) and not attestation:
                name = f"{platform.get('os')}/{platform.get('architecture')}"
            children[child] = Manifest(
                child, child_type, child_content, "attestation" if attestation else "image", name
            )
        if not children:
            raise TransferError(f"image index {digest} lists no manifest")
        ordered = sorted(children.values(), key=lambda manifest: manifest.role != "image")
        manifests = ordered + [Manifest(digest, media_type, content, "index", None)]
    else:
        raise TransferError(f"manifest {digest} has unsupported media type {media_type!r}")
    return ImageGraph(manifests, [Blob(blob, size) for blob, size in blobs.items()], embedded)


# --------------------------------------------------------------------------- #
# Export description
# --------------------------------------------------------------------------- #
class ImageExport(NamedTuple):
    repository: str
    tag: str
    digest: str
    media_type: str
    layout: str
    graph: ImageGraph


class ArtifactExport(NamedTuple):
    path: str
    key: str


class ExportContent(NamedTuple):
    """An export whose description, recipe and images were found consistent."""

    component: str
    version: str
    source_account: str
    source_region: str
    source_registry: str
    source_bucket: str
    recipe: Any
    images: List[ImageExport]
    artifacts: List[ArtifactExport]
    files: Dict[str, Tuple[int, str]]


def _description_problems(description: Any) -> Iterator[str]:
    if not isinstance(description, dict):
        yield "it is not a JSON object"
        return
    if description.get("kind") != EXPORT_KIND or description.get("formatVersion") != FORMAT_VERSION:
        yield f"it is not a {EXPORT_KIND} of format version {FORMAT_VERSION}"
        return
    component = description.get("component")
    source = description.get("source")
    files = description.get("files")
    images = description.get("images")
    artifacts = description.get("artifacts")
    if not (isinstance(component, dict) and isinstance(source, dict)):
        yield "component or source is missing"
        return
    if not (isinstance(files, list) and isinstance(images, list) and isinstance(artifacts, list)):
        yield "files, images or artifacts is not a list"
        return
    checks = (
        ("component.name", component.get("name"), COMPONENT_NAME_RE),
        ("component.version", component.get("version"), VERSION_RE),
        ("source.account", source.get("account"), ACCOUNT_RE),
        ("source.region", source.get("region"), REGION_RE),
        ("source.registry", source.get("registry"), ECR_REGISTRY_RE),
        ("source.bucket", source.get("bucket"), BUCKET_RE),
    )
    for name, value, pattern in checks:
        if not isinstance(value, str) or not pattern.fullmatch(value):
            yield f"{name} is missing or malformed"
    registry = ECR_REGISTRY_RE.fullmatch(str(source.get("registry")))
    if registry and registry.groups() != (source.get("account"), source.get("region")):
        yield "source.registry is not the registry of source.account in source.region"
    paths: Set[str] = set()
    for entry in files:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or not is_safe_relative_path(path) or path == DESCRIPTION_FILE:
            yield f"files has an entry with an unusable path: {path!r}"
            continue
        size, sha256 = entry.get("size"), entry.get("sha256")
        if path in paths:
            yield f"files lists {path} twice"
        elif not isinstance(size, int) or isinstance(size, bool) or size < 0:
            yield f"files has no size for {path}"
        elif not isinstance(sha256, str) or not SHA256_RE.fullmatch(sha256):
            yield f"files has no sha256 for {path}"
        elif "/blobs/sha256/" in path and path.rsplit("/", 1)[1] != sha256:
            yield f"{path} is not named after its sha256"
        paths.add(path)
    if RECIPE_FILE not in paths:
        yield f"files does not list {RECIPE_FILE}"
    if not images or not artifacts:
        yield "images or artifacts is empty"
    for image in images:
        if not isinstance(image, dict):
            yield "images has an entry that is not an object"
            continue
        for name, pattern in (
            ("repository", REPOSITORY_RE),
            ("tag", TAG_RE),
            ("digest", DIGEST_RE),
        ):
            value = image.get(name)
            if not isinstance(value, str) or not pattern.fullmatch(value):
                yield f"an image has no usable {name}: {value!r}"
        if image.get("mediaType") not in INDEX_MEDIA_TYPES + MANIFEST_MEDIA_TYPES:
            yield f"an image has unsupported media type {image.get('mediaType')!r}"
        if not is_safe_relative_path(image.get("layout")):
            yield f"an image has an unusable layout path: {image.get('layout')!r}"
    layouts = [image.get("layout") for image in images if isinstance(image, dict)]
    if len(set(map(str, layouts))) != len(layouts):
        yield "two images share one layout"
    for artifact in artifacts:
        path = artifact.get("path") if isinstance(artifact, dict) else None
        key = artifact.get("key") if isinstance(artifact, dict) else None
        if not isinstance(path, str) or path not in paths or not is_safe_relative_path(key):
            yield f"artifacts has an entry that names no listed file or no usable key: {path!r}"


def validate_description(description: Any) -> None:
    problems = list(_description_problems(description))
    if problems:
        raise TransferError(f"{DESCRIPTION_FILE} is not usable: " + "; ".join(problems))


def parse_description(content: bytes) -> Dict[str, Any]:
    try:
        description = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TransferError(f"{DESCRIPTION_FILE} is not JSON") from None
    validate_description(description)
    return description


def checksum_lines(description_sha256: str, description: Dict[str, Any]) -> List[str]:
    """`<sha256>  <path>` for the description itself, the recipe and each S3
    artifact, as `sha256sum` prints them in the folder of an export. The
    export and the import both print these lines. The description lists the
    sha256 of every other file, so when its line is the same on both sides,
    the import read the files of that export."""
    recorded = {entry["path"]: entry["sha256"] for entry in description["files"]}
    paths = [RECIPE_FILE] + [artifact["path"] for artifact in description["artifacts"]]
    return [f"{description_sha256}  {DESCRIPTION_FILE}"] + [
        f"{recorded[path]}  {path}" for path in paths
    ]


def read_export(description: Dict[str, Any], read_file: Callable[[str], bytes]) -> ExportContent:
    """Check that the description, the recipe and the image layouts of an
    export agree, and return what an import needs. `read_file(path)` returns
    the content of one file of the export; every file read here is checked
    against the size and sha256 the description lists for it, and every blob
    an image refers to must be listed with the size its manifest gives."""
    validate_description(description)
    files = {entry["path"]: (entry["size"], entry["sha256"]) for entry in description["files"]}

    def read_listed(path: str) -> bytes:
        if path not in files:
            raise TransferError(f"{path} is not listed in {DESCRIPTION_FILE}")
        content = read_file(path)
        if (len(content), sha256_hex(content)) != files[path]:
            raise TransferError(
                f"{path} does not have the size and sha256 that {DESCRIPTION_FILE} lists"
            )
        return content

    component = description["component"]
    source = description["source"]
    recipe, found = parse_recipe(read_listed(RECIPE_FILE))
    if (found.component, found.version) != (component["name"], component["version"]):
        raise TransferError(
            f"{RECIPE_FILE} is the recipe of {found.component} {found.version}, "
            f"not of {component['name']} {component['version']}"
        )
    images = [
        (source["registry"], image["repository"], image["tag"]) for image in description["images"]
    ]
    artifacts = [
        ArtifactExport(artifact["path"], artifact["key"]) for artifact in description["artifacts"]
    ]
    if sorted(images) != sorted(tuple(image) for image in found.images):
        raise TransferError(
            f"the images of {RECIPE_FILE} are not the images {DESCRIPTION_FILE} lists"
        )
    if sorted((source["bucket"], artifact.key) for artifact in artifacts) != sorted(
        (found_object.bucket, found_object.key) for found_object in found.objects
    ):
        raise TransferError(
            f"the S3 artifacts of {RECIPE_FILE} are not those {DESCRIPTION_FILE} lists"
        )
    for artifact in artifacts:
        if files[artifact.path][0] > MAX_ARTIFACT_BYTES:
            raise TransferError(f"{artifact.path} is larger than {format_size(MAX_ARTIFACT_BYTES)}")
    exports = []
    for image in description["images"]:
        layout = image["layout"]

        def read_manifest(digest: str, layout: str = layout) -> Tuple[bytes, Optional[str]]:
            return read_listed(blob_path(layout, digest)), None

        graph = walk_image(read_manifest, image["digest"], image["mediaType"])
        for blob in graph.blobs:
            if files.get(blob_path(layout, blob.digest), (None,))[0] != blob.size:
                raise TransferError(
                    f"blob {blob.digest} of {image['repository']}:{image['tag']} "
                    "is not in the export with the size its manifest gives"
                )
        exports.append(
            ImageExport(
                image["repository"],
                image["tag"],
                image["digest"],
                image["mediaType"],
                layout,
                graph,
            )
        )
    return ExportContent(
        component["name"],
        component["version"],
        source["account"],
        source["region"],
        source["registry"],
        source["bucket"],
        recipe,
        exports,
        artifacts,
        files,
    )
