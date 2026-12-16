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
"""In-memory AWS for the LocalServer build export and import tool tests.

`FakeWorld` holds S3 buckets (one global namespace, each bucket with an owner
account), and per account and Region an ECR registry and the Greengrass
components. `world.clients(account, region)` returns STS, ECR, S3 and
Greengrass clients with the method names, request parameters, response fields
and error codes of boto3, for the operations the tools call. No AWS call is
made, and the module imports neither boto3 nor the tools.

The fakes are strict where a mistake of the tools would matter:

* every S3 request must carry `ExpectedBucketOwner`, and a bucket owned by
  another account answers 403;
* S3 serves a bucket to a client made for any Region, which is what a boto3
  client sees because it follows the redirect S3 answers with, and names the
  Region the bucket is in when asked with HeadBucket;
* `upload_file`, which boto3 adds to its S3 clients, stores a file only if
  its `ExtraArgs` assert the bucket owner;
* `PutObject` with `IfNoneMatch="*"` answers 412 when the key is taken, and
  is a parameter the client does not know when `world.conditional_put` is
  False, as it is to botocore before 1.35.2;
* ECR takes a layer only in consecutive parts of at most `world.part_size`
  bytes and completes it only if its sha256 is the digest, a manifest only
  if its config and layers are in the repository, and an image index only if
  the manifests it lists are;
* Greengrass creates a component version only if its S3 artifacts are in a
  bucket of the same account and Region, records their `Digest` itself, and
  reports the version DEPLOYABLE only after `world.deployable_after` polls;
* Greengrass answers a `CreateComponentVersion` request whose client token
  an earlier request carried with the result of that request, as its API
  reference says, and with ConflictException when
  `world.honor_client_tokens` is False.

`world.lose_answer(operation)` makes the next call of an operation one whose
answer is lost: the request is carried out and then arrives a second time,
which is what botocore does when no answer comes. The caller gets the answer
to the second request, with one retry counted in it.

Every request and its response is appended to `world.calls`, which is how the
tests tell reads from writes and how test_aws_api_conformance.py compares the
requests and responses with the botocore service models.

`publish_build` puts a LocalServer build into an account the way the publish
scripts leave it: two images under `dda/flask-app` and `dda/react-webapp`,
each an OCI image index with an image manifest and a BuildKit attestation
manifest (or, with `index=False`, a single Docker manifest), the zip in the
component bucket, and the component version with its recipe.
"""
import base64
import copy
import functools
import hashlib
import io
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
EMPTY_CONFIG = b"{}"

# Placeholder accounts and Regions of the tests: where a build was published,
# and where it is imported.
LAB = "111111111111"
LAB_REGION = "us-east-1"
DESTINATION = "222222222222"
DESTINATION_REGION = "us-east-2"

WRITE_OPERATIONS = frozenset(
    {
        "create_repository",
        "initiate_layer_upload",
        "upload_layer_part",
        "complete_layer_upload",
        "put_image",
        "put_object",
        "upload_file",
        "create_component_version",
        "tag_resource",
    }
)


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def digest(content: bytes) -> str:
    return "sha256:" + sha256_hex(content)


class FakeClientError(Exception):
    """Shaped like botocore.exceptions.ClientError."""

    def __init__(self, code: str, message: str = "", status: int = 400) -> None:
        super().__init__(f"An error occurred ({code}): {message}")
        self.code = code
        self.response = {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        }


class FakeParamValidationError(Exception):
    """What botocore raises, before it sends anything, for a parameter the
    operation does not have. It is no ClientError and carries no error code."""


class Call(NamedTuple):
    service: str
    operation: str
    account: str
    region: str
    request: Dict[str, Any]
    response: Optional[Dict[str, Any]]
    error: Optional[str]


PUBLIC_ACCESS_BLOCK_SETTINGS = (
    "BlockPublicAcls",
    "IgnorePublicAcls",
    "BlockPublicPolicy",
    "RestrictPublicBuckets",
)


class FakeBucket:
    def __init__(self, owner: str, region: str) -> None:
        self.owner = owner
        self.region = region
        self.objects: Dict[str, bytes] = {}
        # key -> when the object was put, for the objects put through a
        # client. An object a test puts in place directly counts as new.
        self.modified: Dict[str, datetime] = {}
        # Block Public Access is on for a new bucket. None stands for a
        # bucket that has no such configuration.
        self.public_access_block: Optional[Dict[str, bool]] = dict.fromkeys(
            PUBLIC_ACCESS_BLOCK_SETTINGS, True
        )
        self.policy: Optional[str] = None


class FakeRepository:
    def __init__(self, uri: str) -> None:
        self.uri = uri
        self.layers: Dict[str, bytes] = {}
        # digest -> (manifest text, media type)
        self.images: Dict[str, Tuple[str, str]] = {}
        self.tags: Dict[str, str] = {}
        self.uploads: Dict[str, bytearray] = {}
        self.settings: Dict[str, Any] = {}


class FakeComponent:
    def __init__(self) -> None:
        # version -> {"recipe": dict, "polls": int}
        self.versions: Dict[str, Dict[str, Any]] = {}
        self.tags: Dict[str, str] = {}


class FakeWorld:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.buckets: Dict[str, FakeBucket] = {}
        self.registries: Dict[Tuple[str, str], Dict[str, FakeRepository]] = {}
        self.components: Dict[Tuple[str, str], Dict[str, FakeComponent]] = {}
        self.calls: List[Call] = []
        # operation -> callable(request), run before the operation; it may
        # raise FakeClientError or change the world.
        self.hooks: Dict[str, Callable[[Dict[str, Any]], None]] = {}
        # operation -> callable(request) -> bool: the next call of the
        # operation for which it holds loses its answer (see lose_answer).
        self.lost_answers: Dict[str, Callable[[Dict[str, Any]], bool]] = {}
        # (account, Region, client token) -> the response Greengrass keeps of
        # a CreateComponentVersion request that carried the token.
        self.client_tokens: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        # Whether Greengrass answers a request with a client token it has
        # seen from what it kept, as its API reference says it does.
        self.honor_client_tokens = True
        self.part_size = 16
        self.list_page_size = 3
        self.deployable_after = 2
        # Whether the S3 clients know `IfNoneMatch` of PutObject.
        self.conditional_put = True
        self.downloads: List[str] = []

    # -- access ---------------------------------------------------------- #
    def clients(self, account: str, region: str) -> SimpleNamespace:
        return SimpleNamespace(
            sts=FakeSts(self, account, region),
            ecr=FakeEcr(self, account, region),
            s3=FakeS3(self, account, region),
            greengrass=FakeGreengrass(self, account, region),
        )

    def registry(self, account: str, region: str) -> Dict[str, FakeRepository]:
        return self.registries.setdefault((account, region), {})

    def repository(self, account: str, region: str, name: str) -> FakeRepository:
        return self.registry(account, region)[name]

    def add_repository(self, account: str, region: str, name: str) -> FakeRepository:
        uri = f"{account}.dkr.ecr.{region}.amazonaws.com/{name}"
        return self.registry(account, region).setdefault(name, FakeRepository(uri))

    def add_bucket(self, name: str, owner: str, region: str) -> FakeBucket:
        return self.buckets.setdefault(name, FakeBucket(owner, region))

    def component(self, account: str, region: str, name: str) -> FakeComponent:
        return self.components.setdefault((account, region), {}).setdefault(name, FakeComponent())

    def recipe(self, account: str, region: str, name: str, version: str) -> Dict[str, Any]:
        return self.components[(account, region)][name].versions[version]["recipe"]

    def writes(self, start: int = 0) -> List[Call]:
        return [call for call in self.calls[start:] if call.operation in WRITE_OPERATIONS]

    def lose_answer(
        self, operation: str, when: Optional[Callable[[Dict[str, Any]], bool]] = None
    ) -> None:
        """Lose the answer to the next call of `operation`, or to the next
        one for whose request `when` holds. The request is carried out, and
        then it arrives a second time, because botocore sends a request again
        when no answer comes. The caller gets the answer to the second
        request, in which botocore counts one retry."""
        self.lost_answers[operation] = when or (lambda request: True)

    def state(self) -> Dict[str, Any]:
        """Everything a write could change, for before/after comparisons."""
        return {
            "buckets": {
                name: (
                    bucket.owner,
                    {key: sha256_hex(body) for key, body in bucket.objects.items()},
                )
                for name, bucket in self.buckets.items()
            },
            "registries": {
                key: {
                    name: (sorted(repo.layers), sorted(repo.images), dict(repo.tags))
                    for name, repo in repos.items()
                }
                for key, repos in self.registries.items()
            },
            "components": {
                key: {
                    name: (copy.deepcopy(component.versions), dict(component.tags))
                    for name, component in components.items()
                }
                for key, components in self.components.items()
            },
        }

    def open_layer_url(self, url: str) -> io.BytesIO:
        """What the export uses in place of an https download."""
        location = url.split("?", 1)[0].split("/")
        account, region, layer = location[3], location[4], location[-1]
        repository = "/".join(location[5:-1])
        self.downloads.append("sha256:" + layer)
        return io.BytesIO(self.repository(account, region, repository).layers["sha256:" + layer])


class _FakeClient:
    service = ""

    def __init__(self, world: FakeWorld, account: str, region: str) -> None:
        self.world = world
        self.account = account
        self.region = region

    def __getattr__(self, operation: str) -> Callable[..., Dict[str, Any]]:
        handler = getattr(type(self), "_" + operation, None)
        if operation.startswith("_") or handler is None:
            raise AttributeError(operation)
        return functools.partial(self._run, operation, handler)

    def _run(
        self, operation: str, handler: Callable[..., Dict[str, Any]], **request: Any
    ) -> Dict[str, Any]:
        with self.world.lock:
            lost = self.world.lost_answers.get(operation)
            if lost is None or not lost(request):
                return self._attempt(operation, handler, request, retries=0)
            del self.world.lost_answers[operation]
            # The request arrives and is carried out, and its answer is lost,
            # whatever it was. botocore then sends the same request again.
            try:
                self._attempt(operation, handler, request, retries=0)
            except FakeClientError:
                pass
            return self._attempt(operation, handler, request, retries=1)

    def _attempt(
        self,
        operation: str,
        handler: Callable[..., Dict[str, Any]],
        request: Dict[str, Any],
        retries: int,
    ) -> Dict[str, Any]:
        try:
            hook = self.world.hooks.get(operation)
            if hook is not None:
                hook(request)
            response = handler(self, **request)
        except FakeClientError as error:
            # botocore notes in every answer how often it sent the request again.
            error.response["ResponseMetadata"]["RetryAttempts"] = retries
            self.world.calls.append(
                Call(
                    self.service,
                    operation,
                    self.account,
                    self.region,
                    request,
                    None,
                    error.code,
                )
            )
            raise
        self.world.calls.append(
            Call(self.service, operation, self.account, self.region, request, response, None)
        )
        return response


class FakeSts(_FakeClient):
    service = "sts"

    def _get_caller_identity(self) -> Dict[str, Any]:
        return {
            "UserId": "AROAEXAMPLEID:session",
            "Account": self.account,
            "Arn": f"arn:aws:sts::{self.account}:assumed-role/example-role/session",
        }


class FakeS3(_FakeClient):
    service = "s3"

    @property
    def meta(self) -> SimpleNamespace:
        """The one thing the import asks a client about its API model: the
        parameters its PutObject takes."""

        def operation_model(name: str) -> SimpleNamespace:
            assert name == "PutObject", "the fake models the parameters of PutObject only"
            members = ["Bucket", "Key", "Body", "ExpectedBucketOwner", "ChecksumSHA256"]
            if self.world.conditional_put:
                members.append("IfNoneMatch")
            return SimpleNamespace(input_shape=SimpleNamespace(members=dict.fromkeys(members)))

        return SimpleNamespace(service_model=SimpleNamespace(operation_model=operation_model))

    def _bucket(self, name: str, owner: str, missing: str = "NoSuchBucket") -> FakeBucket:
        bucket = self.world.buckets.get(name)
        if bucket is None:
            raise FakeClientError(missing, "The specified bucket does not exist", 404)
        if bucket.owner != owner:
            raise FakeClientError("AccessDenied", "Access Denied", 403)
        return bucket

    def _head_bucket(self, Bucket: str, ExpectedBucketOwner: str) -> Dict[str, Any]:
        bucket = self.world.buckets.get(Bucket)
        if bucket is None:
            raise FakeClientError("404", "Not Found", 404)
        if bucket.owner != ExpectedBucketOwner:
            raise FakeClientError("403", "Forbidden", 403)
        # A bucket without a Region stands for an answer that names none.
        return {"BucketRegion": bucket.region} if bucket.region else {}

    def _get_object(
        self, Bucket: str, Key: str, ExpectedBucketOwner: str, Range: Optional[str] = None
    ) -> Dict[str, Any]:
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        if Key not in bucket.objects:
            raise FakeClientError("NoSuchKey", "The specified key does not exist.", 404)
        body = bucket.objects[Key]
        response: Dict[str, Any] = {}
        if Range is not None:
            first, last = (int(number) for number in Range[len("bytes=") :].split("-"))
            if not Range.startswith("bytes=") or first > last or last >= len(body):
                raise FakeClientError("InvalidRange", "The requested range is not satisfiable", 416)
            response["ContentRange"] = f"bytes {first}-{last}/{len(body)}"
            body = body[first : last + 1]
        response.update({"Body": io.BytesIO(body), "ContentLength": len(body), "ETag": '"etag"'})
        return response

    def _head_object(self, Bucket: str, Key: str, ExpectedBucketOwner: str) -> Dict[str, Any]:
        bucket = self._bucket(Bucket, ExpectedBucketOwner, missing="404")
        if Key not in bucket.objects:
            raise FakeClientError("404", "Not Found", 404)
        return {"ContentLength": len(bucket.objects[Key]), "ETag": '"etag"'}

    def _list_objects_v2(
        self,
        Bucket: str,
        ExpectedBucketOwner: str,
        Prefix: str = "",
        ContinuationToken: Optional[str] = None,
    ) -> Dict[str, Any]:
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        keys = sorted(key for key in bucket.objects if key.startswith(Prefix))
        start = int(ContinuationToken) if ContinuationToken else 0
        page = keys[start : start + self.world.list_page_size]
        now = datetime.now(timezone.utc)
        response: Dict[str, Any] = {
            "Name": Bucket,
            "Prefix": Prefix,
            "KeyCount": len(page),
            "Contents": [
                {
                    "Key": key,
                    "Size": len(bucket.objects[key]),
                    "LastModified": bucket.modified.get(key, now),
                }
                for key in page
            ],
            "IsTruncated": start + len(page) < len(keys),
        }
        if response["IsTruncated"]:
            response["NextContinuationToken"] = str(start + len(page))
        return response

    def _get_public_access_block(self, Bucket: str, ExpectedBucketOwner: str) -> Dict[str, Any]:
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        if bucket.public_access_block is None:
            raise FakeClientError(
                "NoSuchPublicAccessBlockConfiguration",
                "The public access block configuration was not found",
                404,
            )
        return {"PublicAccessBlockConfiguration": dict(bucket.public_access_block)}

    def _get_bucket_policy(self, Bucket: str, ExpectedBucketOwner: str) -> Dict[str, Any]:
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        if bucket.policy is None:
            raise FakeClientError("NoSuchBucketPolicy", "The bucket policy does not exist", 404)
        return {"Policy": bucket.policy}

    def _upload_file(
        self, Filename: str, Bucket: str, Key: str, ExtraArgs: Dict[str, Any]
    ) -> Dict[str, Any]:
        """What boto3 adds to its S3 clients: it sends a file in one request
        or in parts, and passes the entries of ExtraArgs on with each of
        them. The fake takes the bucket owner from there, so an upload that
        does not assert it fails."""
        bucket = self._bucket(Bucket, ExtraArgs["ExpectedBucketOwner"])
        with open(Filename, "rb") as handle:
            bucket.objects[Key] = handle.read()
        bucket.modified[Key] = datetime.now(timezone.utc)
        return {}

    def _put_object(
        self,
        Bucket: str,
        Key: str,
        Body: bytes,
        ExpectedBucketOwner: str,
        ChecksumSHA256: Optional[str] = None,
        IfNoneMatch: Optional[str] = None,
    ) -> Dict[str, Any]:
        if IfNoneMatch is not None and not self.world.conditional_put:
            raise FakeParamValidationError('Unknown parameter in input: "IfNoneMatch"')
        bucket = self._bucket(Bucket, ExpectedBucketOwner)
        if IfNoneMatch is not None and IfNoneMatch != "*":
            raise FakeClientError("NotImplemented", "If-None-Match takes only *", 501)
        if IfNoneMatch == "*" and Key in bucket.objects:
            raise FakeClientError(
                "PreconditionFailed",
                "At least one of the pre-conditions you specified did not hold",
                412,
            )
        stored = base64.b64encode(hashlib.sha256(Body).digest()).decode("ascii")
        if ChecksumSHA256 is not None and ChecksumSHA256 != stored:
            raise FakeClientError("BadDigest", "The SHA256 you specified did not match")
        bucket.objects[Key] = bytes(Body)
        return {"ETag": '"etag"', "ChecksumSHA256": stored}


class FakeEcr(_FakeClient):
    service = "ecr"

    def _repository(self, name: str) -> FakeRepository:
        repository = self.world.registries.get((self.account, self.region), {}).get(name)
        if repository is None:
            raise FakeClientError(
                "RepositoryNotFoundException",
                f"The repository with name '{name}' does not exist in the registry "
                f"with id '{self.account}'",
            )
        return repository

    def _describe(self, name: str, repository: FakeRepository) -> Dict[str, Any]:
        return {
            "repositoryArn": f"arn:aws:ecr:{self.region}:{self.account}:repository/{name}",
            "registryId": self.account,
            "repositoryName": name,
            "repositoryUri": repository.uri,
            "imageTagMutability": "MUTABLE",
        }

    def _describe_repositories(self, repositoryNames: List[str]) -> Dict[str, Any]:
        return {
            "repositories": [
                self._describe(name, self._repository(name)) for name in repositoryNames
            ]
        }

    def _create_repository(self, repositoryName: str, **settings: Any) -> Dict[str, Any]:
        if repositoryName in self.world.registries.get((self.account, self.region), {}):
            raise FakeClientError(
                "RepositoryAlreadyExistsException", "The repository already exists"
            )
        repository = self.world.add_repository(self.account, self.region, repositoryName)
        repository.settings = settings
        return {"repository": self._describe(repositoryName, repository)}

    def _size(self, repository: FakeRepository, image: str) -> int:
        text, _ = repository.images[image]
        document = json.loads(text)
        if "manifests" in document:
            return self._size(repository, document["manifests"][0]["digest"])
        blobs = {document["config"]["digest"]: document["config"]["size"]}
        blobs.update({layer["digest"]: layer["size"] for layer in document["layers"]})
        return sum(blobs.values())

    def _describe_images(
        self, repositoryName: str, imageIds: List[Dict[str, str]]
    ) -> Dict[str, Any]:
        repository = self._repository(repositoryName)
        details = []
        for identifier in imageIds:
            image = repository.tags.get(
                identifier.get("imageTag", ""), identifier.get("imageDigest")
            )
            if image not in repository.images:
                raise FakeClientError(
                    "ImageNotFoundException", "The image requested does not exist"
                )
            details.append(
                {
                    "registryId": self.account,
                    "repositoryName": repositoryName,
                    "imageDigest": image,
                    "imageTags": sorted(
                        tag for tag, found in repository.tags.items() if found == image
                    ),
                    "imageSizeInBytes": self._size(repository, image),
                    "imagePushedAt": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                    "imageManifestMediaType": repository.images[image][1],
                }
            )
        return {"imageDetails": details}

    def _batch_get_image(
        self, repositoryName: str, imageIds: List[Dict[str, str]]
    ) -> Dict[str, Any]:
        repository = self._repository(repositoryName)
        images, failures = [], []
        for identifier in imageIds:
            image = repository.tags.get(
                identifier.get("imageTag", ""), identifier.get("imageDigest")
            )
            if image not in repository.images:
                failures.append(
                    {
                        "imageId": identifier,
                        "failureCode": "ImageNotFound",
                        "failureReason": "Requested image not found",
                    }
                )
                continue
            text, media_type = repository.images[image]
            images.append(
                {
                    "registryId": self.account,
                    "repositoryName": repositoryName,
                    "imageId": {"imageDigest": image},
                    "imageManifest": text,
                    "imageManifestMediaType": media_type,
                }
            )
        return {"images": images, "failures": failures}

    def _get_download_url_for_layer(self, repositoryName: str, layerDigest: str) -> Dict[str, Any]:
        if layerDigest not in self._repository(repositoryName).layers:
            raise FakeClientError("LayersNotFoundException", "The layer does not exist")
        url = (
            f"https://layers.invalid/{self.account}/{self.region}/{repositoryName}/"
            f"{layerDigest.split(':')[1]}?X-Amz-Signature=PRESIGNED-{uuid.uuid4().hex}"
        )
        return {"downloadUrl": url, "layerDigest": layerDigest}

    def _batch_check_layer_availability(
        self, repositoryName: str, layerDigests: List[str]
    ) -> Dict[str, Any]:
        repository = self._repository(repositoryName)
        if not 1 <= len(layerDigests) <= 100:
            raise FakeClientError("InvalidParameterException", "between 1 and 100 layer digests")
        layers = []
        for layer in layerDigests:
            found = layer in repository.layers
            layers.append(
                {
                    "layerDigest": layer,
                    "layerAvailability": "AVAILABLE" if found else "UNAVAILABLE",
                    **({"layerSize": len(repository.layers[layer])} if found else {}),
                }
            )
        return {"layers": layers, "failures": []}

    def _initiate_layer_upload(self, repositoryName: str) -> Dict[str, Any]:
        upload = str(uuid.uuid4())
        self._repository(repositoryName).uploads[upload] = bytearray()
        return {"uploadId": upload, "partSize": self.world.part_size}

    def _upload_layer_part(
        self,
        repositoryName: str,
        uploadId: str,
        partFirstByte: int,
        partLastByte: int,
        layerPartBlob: bytes,
    ) -> Dict[str, Any]:
        uploads = self._repository(repositoryName).uploads
        if uploadId not in uploads:
            raise FakeClientError("UploadNotFoundException", "The upload could not be found")
        received = uploads[uploadId]
        consecutive = partFirstByte == len(received) and len(received) % self.world.part_size == 0
        sized = 0 < len(layerPartBlob) <= self.world.part_size
        if not consecutive or not sized or partLastByte - partFirstByte + 1 != len(layerPartBlob):
            raise FakeClientError(
                "InvalidLayerPartException",
                "The layer part size is not valid, or the first byte specified is not consecutive "
                "to the last byte of a previous layer part upload",
            )
        received.extend(layerPartBlob)
        return {
            "registryId": self.account,
            "repositoryName": repositoryName,
            "uploadId": uploadId,
            "lastByteReceived": len(received) - 1,
        }

    def _complete_layer_upload(
        self, repositoryName: str, uploadId: str, layerDigests: List[str]
    ) -> Dict[str, Any]:
        repository = self._repository(repositoryName)
        if uploadId not in repository.uploads:
            raise FakeClientError("UploadNotFoundException", "The upload could not be found")
        received = bytes(repository.uploads.pop(uploadId))
        if not received:
            raise FakeClientError("EmptyUploadException", "The specified layer upload is empty")
        if layerDigests != [digest(received)]:
            raise FakeClientError(
                "InvalidLayerException", "The layer digest does not match the digest specified"
            )
        if layerDigests[0] in repository.layers:
            raise FakeClientError("LayerAlreadyExistsException", "The image layer already exists")
        repository.layers[layerDigests[0]] = received
        return {
            "registryId": self.account,
            "repositoryName": repositoryName,
            "uploadId": uploadId,
            "layerDigest": layerDigests[0],
        }

    def _put_image(
        self,
        repositoryName: str,
        imageManifest: str,
        imageManifestMediaType: Optional[str] = None,
        imageTag: Optional[str] = None,
        imageDigest: Optional[str] = None,
    ) -> Dict[str, Any]:
        repository = self._repository(repositoryName)
        stored = digest(imageManifest.encode("utf-8"))
        if imageDigest is not None and imageDigest != stored:
            raise FakeClientError(
                "ImageDigestDoesNotMatchException", "The specified image digest does not match"
            )
        document = json.loads(imageManifest)
        media_type = imageManifestMediaType or document.get("mediaType")
        if "manifests" in document:
            missing = [
                entry["digest"]
                for entry in document["manifests"]
                if entry["digest"] not in repository.images
            ]
            if missing:
                raise FakeClientError("ReferencedImagesNotFoundException", f"not found: {missing}")
        else:
            needed = [document["config"]["digest"]] + [
                layer["digest"] for layer in document["layers"]
            ]
            missing = [layer for layer in needed if layer not in repository.layers]
            if missing:
                raise FakeClientError("LayersNotFoundException", f"not found: {missing}")
        if stored in repository.images and (
            imageTag is None or repository.tags.get(imageTag) == stored
        ):
            raise FakeClientError(
                "ImageAlreadyExistsException",
                "The specified image has already been pushed, and there were no changes to the "
                "manifest or image tag after the last push",
            )
        repository.images[stored] = (imageManifest, media_type)
        identifier = {"imageDigest": stored}
        if imageTag is not None:
            # A repository with mutable tags moves an existing tag without a word.
            repository.tags[imageTag] = stored
            identifier["imageTag"] = imageTag
        return {
            "image": {
                "registryId": self.account,
                "repositoryName": repositoryName,
                "imageId": identifier,
                "imageManifest": imageManifest,
                "imageManifestMediaType": media_type,
            }
        }


class FakeGreengrass(_FakeClient):
    service = "greengrassv2"

    def _parse(self, arn: str) -> Tuple[str, Optional[str]]:
        parts = arn.split(":")
        if parts[:6] != ["arn", "aws", "greengrass", self.region, self.account, "components"]:
            raise FakeClientError(
                "AccessDeniedException", f"not a component of this account and Region: {arn}", 403
            )
        return parts[6], parts[8] if len(parts) > 8 else None

    def _version(self, arn: str) -> Tuple[str, str, Dict[str, Any]]:
        name, version = self._parse(arn)
        component = self.world.components.get((self.account, self.region), {}).get(name)
        if component is None or version not in component.versions:
            raise FakeClientError(
                "ResourceNotFoundException", "The requested component version was not found", 404
            )
        return name, str(version), component.versions[str(version)]

    def _status(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        state = entry.get("state") or (
            "DEPLOYABLE" if entry["polls"] >= self.world.deployable_after else "REQUESTED"
        )
        return {"componentState": state, "message": entry.get("message", "NONE"), "errors": {}}

    def _get_component(self, arn: str, recipeOutputFormat: str) -> Dict[str, Any]:
        assert recipeOutputFormat == "JSON", "the fake returns recipes in JSON only"
        _, _, entry = self._version(arn)
        return {
            "recipeOutputFormat": "JSON",
            "recipe": json.dumps(entry["recipe"]).encode("utf-8"),
            "tags": {},
        }

    def _list_component_versions(self, arn: str, nextToken: Optional[str] = None) -> Dict[str, Any]:
        name, _ = self._parse(arn)
        component = self.world.components.get((self.account, self.region), {}).get(name)
        versions = sorted(
            component.versions if component else [],
            key=lambda version: [int(number) for number in version.split(".")],
            reverse=True,
        )
        start = int(nextToken) if nextToken else 0
        page = versions[start : start + 2]
        response: Dict[str, Any] = {
            "componentVersions": [
                {
                    "componentName": name,
                    "componentVersion": version,
                    "arn": f"{arn}:versions:{version}",
                }
                for version in page
            ]
        }
        if start + len(page) < len(versions):
            response["nextToken"] = str(start + len(page))
        return response

    def _create_component_version(
        self, inlineRecipe: bytes, clientToken: Optional[str] = None
    ) -> Dict[str, Any]:
        # A request with a client token that an earlier, successful request
        # carried is answered with what was kept of that one.
        kept = self.world.client_tokens.get((self.account, self.region, str(clientToken)))
        if kept is not None and self.world.honor_client_tokens:
            return copy.deepcopy(kept)
        recipe = json.loads(bytes(inlineRecipe).decode("utf-8"))
        name, version = recipe["ComponentName"], recipe["ComponentVersion"]
        component = self.world.component(self.account, self.region, name)
        if version in component.versions:
            raise FakeClientError("ConflictException", "The component version already exists", 409)
        for manifest in recipe["Manifests"]:
            for artifact in manifest["Artifacts"]:
                if not artifact["Uri"].startswith("s3://"):
                    continue
                name_of_bucket, _, key = artifact["Uri"][len("s3://") :].partition("/")
                bucket = self.world.buckets.get(name_of_bucket)
                usable = bucket is not None and (bucket.owner, bucket.region) == (
                    self.account,
                    self.region,
                )
                if not usable or key not in bucket.objects:
                    if not component.versions:
                        del self.world.components[(self.account, self.region)][name]
                    raise FakeClientError(
                        "ValidationException",
                        "Invalid Input: Encountered following errors in Artifacts: "
                        f"{{{artifact['Uri']} = Specified artifact resource cannot be accessed}}",
                    )
                # Greengrass replaces whatever digest the recipe carries.
                artifact["Digest"] = base64.b64encode(
                    hashlib.sha256(bucket.objects[key]).digest()
                ).decode("ascii")
                artifact["Algorithm"] = "SHA-256"
        component.versions[version] = {"recipe": recipe, "polls": 0}
        arn = (
            f"arn:aws:greengrass:{self.region}:{self.account}:components:{name}:versions:{version}"
        )
        response = {
            "arn": arn,
            "componentName": name,
            "componentVersion": version,
            "creationTimestamp": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
            "status": self._status(component.versions[version]),
        }
        if clientToken is not None:
            self.world.client_tokens[(self.account, self.region, clientToken)] = copy.deepcopy(
                response
            )
        return response

    def _describe_component(self, arn: str) -> Dict[str, Any]:
        name, version, entry = self._version(arn)
        entry["polls"] += 1
        return {
            "arn": arn,
            "componentName": name,
            "componentVersion": version,
            "status": self._status(entry),
        }

    def _tag_resource(self, resourceArn: str, tags: Dict[str, str]) -> Dict[str, Any]:
        name, _ = self._parse(resourceArn)
        component = self.world.components.get((self.account, self.region), {}).get(name)
        if component is None or not component.versions:
            raise FakeClientError(
                "ResourceNotFoundException", "The requested resource was not found", 404
            )
        component.tags.update(tags)
        return {}

    def _list_tags_for_resource(self, resourceArn: str) -> Dict[str, Any]:
        name, _ = self._parse(resourceArn)
        component = self.world.components.get((self.account, self.region), {}).get(name)
        if component is None or not component.versions:
            raise FakeClientError(
                "ResourceNotFoundException", "The requested resource was not found", 404
            )
        return {"tags": dict(component.tags)}


# --------------------------------------------------------------------------- #
# A published LocalServer build
# --------------------------------------------------------------------------- #
class PublishedBuild(NamedTuple):
    account: str
    region: str
    component: str
    version: str
    tag: str
    registry: str
    bucket: str
    key: str
    zip_bytes: bytes
    recipe: Dict[str, Any]
    # repository -> digest of the tagged manifest
    digests: Dict[str, str]
    # repository -> digest of the linux/arm64 image manifest
    image_digests: Dict[str, str]
    revision: str


def _layer(seed: str, size: int) -> bytes:
    block = hashlib.sha256(seed.encode("utf-8")).digest()
    return (block * (size // len(block) + 1))[:size]


def _descriptor(media_type: str, content: bytes, **extra: Any) -> Dict[str, Any]:
    return {"mediaType": media_type, "digest": digest(content), "size": len(content), **extra}


def push_image(
    repository: FakeRepository,
    tag: str,
    seed: str,
    layer_sizes: Tuple[int, ...],
    revision: str,
    index: bool = True,
    attestation_seed: str = "",
) -> Tuple[str, str]:
    """Put an image into a fake repository the way a BuildKit push leaves it
    and return the digests of the tagged manifest and of the image manifest.
    The first layer is listed twice, as empty layers are in real images."""
    layers = [_layer(f"{seed}-layer-{number}", size) for number, size in enumerate(layer_sizes)]
    layers.append(layers[0])
    config = json.dumps({"architecture": "arm64", "os": "linux", "seed": seed}).encode("utf-8")
    for blob in layers + [config]:
        repository.layers[digest(blob)] = blob
    if not index:
        manifest = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": DOCKER_MANIFEST,
                "config": _descriptor("application/vnd.docker.container.image.v1+json", config),
                "layers": [
                    _descriptor("application/vnd.docker.image.rootfs.diff.tar.gzip", layer)
                    for layer in layers
                ],
            },
            indent=2,
        )
        repository.images[digest(manifest.encode("utf-8"))] = (manifest, DOCKER_MANIFEST)
        repository.tags[tag] = digest(manifest.encode("utf-8"))
        return repository.tags[tag], repository.tags[tag]
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": OCI_MANIFEST,
            "config": _descriptor("application/vnd.oci.image.config.v1+json", config),
            "layers": [
                _descriptor("application/vnd.oci.image.layer.v1.tar+gzip", layer)
                for layer in layers
            ],
        },
        indent=2,
    ).encode("utf-8")
    statement = json.dumps(
        {
            "_type": "https://in-toto.io/Statement/v1",
            "predicateType": "https://slsa.dev/provenance/v1",
            "subject": [
                {"name": f"pkg:docker/{seed}@latest", "digest": {"sha256": sha256_hex(manifest)}}
            ],
            "predicate": {
                "runDetails": {
                    "metadata": {
                        "invocationId": attestation_seed or seed,
                        "buildkit_metadata": {
                            "vcs": {
                                "revision": revision,
                                "source": "https://example.invalid/source",
                            }
                        },
                    }
                }
            },
        }
    ).encode("utf-8")
    attestation = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": OCI_MANIFEST,
            "artifactType": "application/vnd.docker.attestation.manifest.v1+json",
            "config": _descriptor(
                "application/vnd.oci.empty.v1+json",
                EMPTY_CONFIG,
                data=base64.b64encode(EMPTY_CONFIG).decode("ascii"),
            ),
            "layers": [
                _descriptor(
                    "application/vnd.in-toto+json",
                    statement,
                    annotations={"in-toto.io/predicate-type": "https://slsa.dev/provenance/v1"},
                )
            ],
            "subject": _descriptor(OCI_MANIFEST, manifest),
        },
        indent=2,
    ).encode("utf-8")
    for blob in (statement, EMPTY_CONFIG):
        repository.layers[digest(blob)] = blob
    top = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": OCI_INDEX,
            "manifests": [
                _descriptor(
                    OCI_MANIFEST, manifest, platform={"architecture": "arm64", "os": "linux"}
                ),
                _descriptor(
                    OCI_MANIFEST,
                    attestation,
                    annotations={
                        "vnd.docker.reference.digest": digest(manifest),
                        "vnd.docker.reference.type": "attestation-manifest",
                    },
                    platform={"architecture": "unknown", "os": "unknown"},
                ),
            ],
        },
        indent=2,
    ).encode("utf-8")
    for content, media_type in (
        (manifest, OCI_MANIFEST),
        (attestation, OCI_MANIFEST),
        (top, OCI_INDEX),
    ):
        repository.images[digest(content)] = (content.decode("utf-8"), media_type)
    repository.tags[tag] = digest(top)
    return digest(top), digest(manifest)


def localserver_recipe(
    component: str, version: str, registry: str, bucket: str, key: str, tag: str
) -> Dict[str, Any]:
    """A recipe with the fields of a published LocalServer recipe that matter
    here, as `GetComponent` returns them: the registry twice in the Install
    script and once in each image artifact, and the bucket in the S3 artifact."""
    unpacked = "{artifacts:decompressedPath}/" + f"{component}-aarch64/custom-build/{component}"
    return {
        "RecipeFormatVersion": "2020-01-25",
        "ComponentName": component,
        "ComponentVersion": version,
        "ComponentType": "aws.greengrass.generic",
        "ComponentDescription": "DDA Local Web Server App",
        "ComponentPublisher": "Amazon",
        "ComponentConfiguration": {
            "DefaultConfiguration": {
                "StationName": "DDA_Station",
                "ComponentName": component,
                "WorkflowDisabled": {},
                "accessControl": {
                    "aws.greengrass.ShadowManager": {
                        f"{component}:shadow:1": {
                            "policyDescription": "Allows access to shadows",
                            "operations": ["aws.greengrass#GetThingShadow"],
                            "resources": ["$aws/things/*/shadow"],
                        }
                    }
                },
            }
        },
        "ComponentDependencies": {
            "aws.greengrass.Nucleus": {"VersionRequirement": ">=2.4.0", "DependencyType": "HARD"},
            "aws.greengrass.DockerApplicationManager": {
                "VersionRequirement": ">=2.0.0 <2.1.0",
                "DependencyType": "HARD",
            },
        },
        "Manifests": [
            {
                "Platform": {"os": "linux", "architecture": "aarch64"},
                "Lifecycle": {
                    "Install": {
                        "RequiresPrivilege": True,
                        "Script": "docker images --quiet --filter=dangling=true "
                        "| xargs --no-run-if-empty docker rmi -f || true; "
                        f"docker tag {registry}/dda/flask-app:{tag} flask-app:latest "
                        f"&& docker tag {registry}/dda/react-webapp:{tag} react-webapp:latest\n"
                        f"chmod +x {unpacked}/host_scripts/*.sh\n",
                    },
                    "Startup": {
                        "RequiresPrivilege": True,
                        "Timeout": 900,
                        "Script": f"docker compose -f {unpacked}/docker-compose.yaml "
                        "up -d --no-build --wait\n",
                    },
                },
                "Artifacts": [
                    {
                        "Uri": f"docker:{registry}/dda/flask-app:{tag}",
                        "Unarchive": "NONE",
                        "Permission": {"Read": "OWNER", "Execute": "NONE"},
                    },
                    {
                        "Uri": f"docker:{registry}/dda/react-webapp:{tag}",
                        "Unarchive": "NONE",
                        "Permission": {"Read": "OWNER", "Execute": "NONE"},
                    },
                    {
                        "Uri": f"s3://{bucket}/{key}",
                        "Unarchive": "ZIP",
                        "Permission": {"Read": "OWNER", "Execute": "NONE"},
                    },
                ],
            }
        ],
        "Lifecycle": {},
    }


def publish_build(
    world: FakeWorld,
    account: str,
    region: str,
    component: str = "aws.edgeml.dda.LocalServer.arm64JP7",
    version: str = "1.0.60",
    index: bool = True,
    frontend_seed: Optional[str] = None,
    revision: str = "0123456789abcdef0123456789abcdef01234567",
    backend_layers: Tuple[int, ...] = (40, 7, 33, 1),
) -> PublishedBuild:
    variant = component.rsplit(".", 1)[1]
    tag = f"{variant}-{version}"
    registry = f"{account}.dkr.ecr.{region}.amazonaws.com"
    bucket = f"dda-component-{region}-{account}"
    key = f"{component}/{version}/{component}-aarch64.zip"
    seeds = {
        "dda/flask-app": (f"backend-{tag}", backend_layers),
        "dda/react-webapp": (frontend_seed or f"frontend-{tag}", (5, 21)),
    }
    digests, image_digests = {}, {}
    for name, (seed, sizes) in seeds.items():
        repository = world.add_repository(account, region, name)
        digests[name], image_digests[name] = push_image(
            repository, tag, seed, sizes, revision, index=index, attestation_seed=f"{name}-{tag}"
        )
    zip_bytes = b"PK\x03\x04" + _layer(f"zip-{tag}", 300)
    world.add_bucket(bucket, account, region).objects[key] = zip_bytes
    recipe = localserver_recipe(component, version, registry, bucket, key, tag)
    logged = len(world.calls)
    world.clients(account, region).greengrass.create_component_version(
        inlineRecipe=json.dumps(recipe).encode("utf-8")
    )
    del world.calls[logged:]
    world.component(account, region, component).versions[version]["polls"] = world.deployable_after
    world.component(account, region, component).tags["dda-portal:managed"] = "true"
    return PublishedBuild(
        account,
        region,
        component,
        version,
        tag,
        registry,
        bucket,
        key,
        zip_bytes,
        world.recipe(account, region, component, version),
        digests,
        image_digests,
        revision,
    )


def stage_export(
    world: FakeWorld, export_dir: str, bucket: str, prefix: str, owner: str, region: str
) -> None:
    """Copy an export folder into a fake bucket, as `aws s3 sync` would."""
    staging = world.add_bucket(bucket, owner, region)
    for folder, _, names in os.walk(export_dir):
        for name in names:
            path = os.path.join(folder, name)
            key = prefix + os.path.relpath(path, export_dir).replace(os.sep, "/")
            with open(path, "rb") as handle:
                staging.objects[key] = handle.read()
