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
"""The LocalServer build export and import tools against the AWS API models.

The other tests of this folder run the tools against the in-memory AWS of
localserver_transfer_fakes.py. A fake accepts what its author wrote, so these
tests compare both sides with the service models that botocore ships, which
are the definition of the real APIs:

* every request the tools made during an export, an import and a refused
  second import, and every request of the one-command script around them,
  names an operation of the service and passes botocore's own parameter
  validation (names, types, required members);
* every response the fakes gave has only members the operation returns, of
  the right type, so the tools read nothing the real service does not send;
* every error code the tools tell apart is an error of ECR or Greengrass, and
  every one the fakes raise is too;
* the clients the tools create are all for the Region given;
* the helpers that tell "not there" from "not yours" read the errors and
  the streamed bodies of a real botocore client correctly;
* the Region of a bucket is the one S3 names, also after a real botocore
  client followed S3's redirect to a bucket in another Region;
* the put of the S3 artifact is conditional exactly when the installed
  botocore knows the parameter;
* a real botocore client sends a write again when the connection closes
  before the answer, with the same body and the same client token, counts
  that retry in the answer it then gets, and the import reads the documented
  answer to such a second request as its own write;
* the upload of the one-command script asserts the bucket owner in every
  request boto3 makes of it, for a file sent whole and for one sent in parts.

No AWS call is made: the models are read from the installed botocore,
creating a client needs neither credentials nor network, and the responses of
the real clients are canned, with botocore's Stubber or as HTTP answers at
its `before-send` event. The tests skip when botocore is not installed.

What these tests cannot show is what ECR and Greengrass answer to a request
that arrives twice. The canned answers are the ones their API references
give: ImageAlreadyExistsException, RepositoryAlreadyExistsException, and for
a client token that Greengrass has seen, the result of the first request.

Run from the repository root:

    python3 -m pytest --noconftest test/backend-test/localserver_build_export_import
"""
import hashlib
import io
import json
import os
import re
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, os.pardir))
TOOLS = os.path.join(REPO_ROOT, "scripts", "localserver-build-transfer")
for directory in (TOOLS, HERE):
    if directory not in sys.path:
        sys.path.insert(0, directory)

botocore = pytest.importorskip("botocore")

import botocore.session  # noqa: E402
import export_localserver_build as exporter  # noqa: E402
import import_localserver_build as importer  # noqa: E402
import localserver_build_transfer as transfer  # noqa: E402
import localserver_transfer_fakes as fakes  # noqa: E402
import upload_and_import_localserver_build as script  # noqa: E402
from botocore import xform_name  # noqa: E402
from botocore.validate import ParamValidator  # noqa: E402
from localserver_transfer_fakes import (  # noqa: E402
    DESTINATION,
    DESTINATION_REGION,
    LAB,
    LAB_REGION,
)

COMPONENT = "aws.edgeml.dda.LocalServer.arm64JP7"
VERSION = "1.0.60"
STAGING = "staging-of-the-destination"
SERVICES = ("sts", "s3", "ecr", "greengrassv2")
# What S3 answers to HeadBucket, HeadObject and GetObject without an error
# shape in its model: the HTTP status, or one of its documented error codes.
S3_ERROR_CODES = {
    "403",
    "404",
    "AccessDenied",
    "NoSuchBucket",
    "NoSuchKey",
    "InvalidRange",
    "BadDigest",
    "NoSuchBucketPolicy",
    "NoSuchPublicAccessBlockConfiguration",
}


@pytest.fixture(scope="module")
def models():
    session = botocore.session.get_session()
    return {service: session.get_service_model(service) for service in SERVICES}


@pytest.fixture(scope="module")
def calls(tmp_path_factory, models):
    """Every call of an export, an import and a second, refused import. The
    S3 client of the in-memory AWS knows the conditional put if the installed
    botocore does, so the import makes the requests it would make with it."""
    world = fakes.FakeWorld()
    world.conditional_put = (
        "IfNoneMatch" in models["s3"].operation_model("PutObject").input_shape.members
    )
    fakes.publish_build(world, LAB, LAB_REGION, COMPONENT, VERSION)
    export_dir = exporter.export_build(
        world.clients(LAB, LAB_REGION),
        LAB_REGION,
        COMPONENT,
        VERSION,
        str(tmp_path_factory.mktemp("export")),
        open_url=world.open_layer_url,
    )
    prefix = f"builds/{COMPONENT}-{VERSION}/"
    fakes.stage_export(world, export_dir, STAGING, prefix, DESTINATION, DESTINATION_REGION)
    world.add_bucket(
        f"dda-component-{DESTINATION_REGION}-{DESTINATION}", DESTINATION, DESTINATION_REGION
    )
    clients = world.clients(DESTINATION, DESTINATION_REGION)
    arguments = (clients, DESTINATION_REGION, DESTINATION, f"s3://{STAGING}/{prefix}")
    importer.import_build(*arguments, sleep=lambda seconds: None)
    with pytest.raises(transfer.Refused):
        importer.import_build(*arguments, sleep=lambda seconds: None)
    # What the one-command script asks beyond that: of the staging bucket
    # before it uploads, and of the destination when it checks the result.
    export = script.load_export(export_dir)
    script.check_staging_bucket(clients.s3, STAGING, DESTINATION, DESTINATION_REGION)
    script.upload(clients.s3, export, STAGING, prefix, DESTINATION)
    assert script.check_result(clients, export, DESTINATION_REGION, DESTINATION, "aws")
    # The upload is `upload_file` of boto3, which is no operation of S3. The
    # copy is staged already, so the script sent nothing.
    assert "upload_file" not in {call.operation for call in world.calls}
    return world.calls


def operation_model(models, call):
    model = models[call.service]
    names = {xform_name(name): name for name in model.operation_names}
    assert call.operation in names, f"{call.service} has no operation {call.operation}"
    return model.operation_model(names[call.operation])


def test_the_run_covers_every_operation_the_tools_call(calls):
    assert {(call.service, call.operation) for call in calls} == {
        ("sts", "get_caller_identity"),
        ("greengrassv2", "get_component"),
        ("greengrassv2", "list_component_versions"),
        ("greengrassv2", "create_component_version"),
        ("greengrassv2", "describe_component"),
        ("greengrassv2", "tag_resource"),
        ("greengrassv2", "list_tags_for_resource"),
        ("s3", "head_bucket"),
        ("s3", "head_object"),
        ("s3", "get_object"),
        ("s3", "list_objects_v2"),
        ("s3", "put_object"),
        ("s3", "get_public_access_block"),
        ("s3", "get_bucket_policy"),
        ("ecr", "describe_images"),
        ("ecr", "batch_get_image"),
        ("ecr", "get_download_url_for_layer"),
        ("ecr", "describe_repositories"),
        ("ecr", "create_repository"),
        ("ecr", "batch_check_layer_availability"),
        ("ecr", "initiate_layer_upload"),
        ("ecr", "upload_layer_part"),
        ("ecr", "complete_layer_upload"),
        ("ecr", "put_image"),
    }


def test_every_request_is_valid_for_the_operation_it_calls(models, calls):
    problems = []
    for call in calls:
        shape = operation_model(models, call).input_shape
        if shape is None:
            assert call.request == {}
            continue
        report = ParamValidator().validate(call.request, shape)
        if report.has_errors():
            problems.append(f"{call.service}.{call.operation}: {report.generate_report()}")
    assert not problems, "\n".join(sorted(set(problems)))


def test_every_response_of_the_fakes_is_one_the_operation_can_give(models, calls):
    problems = []
    for call in calls:
        if call.response is None:
            continue
        shape = operation_model(models, call).output_shape
        if shape is None:
            assert call.response == {}, f"{call.service}.{call.operation} returns nothing"
            continue
        report = ParamValidator().validate(call.response, shape)
        if report.has_errors():
            problems.append(f"{call.service}.{call.operation}: {report.generate_report()}")
    assert not problems, "\n".join(sorted(set(problems)))


def test_every_error_code_the_tools_tell_apart_is_an_error_of_the_services(models):
    modelled = set()
    for service in ("ecr", "greengrassv2"):
        for name in models[service].operation_names:
            modelled.update(
                error.name for error in models[service].operation_model(name).error_shapes
            )
    used = set()
    for tool in (
        "localserver_build_transfer.py",
        "export_localserver_build.py",
        "import_localserver_build.py",
        "upload_and_import_localserver_build.py",
    ):
        with open(os.path.join(TOOLS, tool), encoding="utf-8") as handle:
            used.update(re.findall(r'"([A-Za-z]+Exception)"', handle.read()))
    assert used >= {
        "ImageAlreadyExistsException",
        "ImageNotFoundException",
        "LayerAlreadyExistsException",
        "RepositoryAlreadyExistsException",
        "ResourceNotFoundException",
    }
    assert used <= modelled, sorted(used - modelled)


def test_every_error_the_fakes_raise_is_an_error_of_that_operation(models, calls):
    raised = {(call.service, call.operation, call.error) for call in calls if call.error}
    assert raised, "the run met no error, so the refused import did not run"
    for service, operation, code in sorted(raised):
        call = next(
            call for call in calls if (call.service, call.operation) == (service, operation)
        )
        modelled = {error.name for error in operation_model(models, call).error_shapes}
        if service == "s3":
            modelled |= S3_ERROR_CODES
        assert code in modelled, f"{service}.{operation} does not raise {code}"


def test_layer_parts_fit_the_blob_size_of_the_model(models):
    """A part is at most 20,971,520 bytes in the API model. ECR names a
    smaller part size when an upload starts, and the import uses that one."""
    shape = models["ecr"].operation_model("UploadLayerPart").input_shape.members["layerPartBlob"]
    assert shape.metadata.get("max", 0) >= 10 * 1024 * 1024
    output = models["ecr"].operation_model("InitiateLayerUpload").output_shape
    assert {"uploadId", "partSize"} <= set(output.members)


def test_clients_are_created_for_the_region_given_and_make_no_call():
    pytest.importorskip("boto3")
    clients = transfer.make_clients("eu-west-3", pool_size=12)
    services = [client.meta.service_model.service_name for client in clients]
    assert services == ["sts", "ecr", "s3", "greengrassv2"]
    for client in clients:
        assert client.meta.region_name == "eu-west-3"
        assert client.meta.config.retries["mode"] == "standard"
        assert client.meta.config.max_pool_connections == 12
    assert clients.ecr.meta.endpoint_url == "https://api.ecr.eu-west-3.amazonaws.com"
    assert clients.greengrass.meta.endpoint_url == "https://greengrass.eu-west-3.amazonaws.com"


@pytest.fixture
def real_clients(monkeypatch):
    """Clients of boto3 itself. Stubber answers before a request is signed or
    sent; the placeholder credentials only keep botocore from looking for
    real ones."""
    pytest.importorskip("boto3")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    return transfer.make_clients(DESTINATION_REGION)


def test_staged_copy_is_read_through_a_real_s3_client(real_clients):
    from botocore.response import StreamingBody
    from botocore.stub import Stubber

    content = bytes(range(256)) * 9000  # more than two read chunks
    owned = {"Bucket": STAGING, "ExpectedBucketOwner": DESTINATION}
    staged = importer.StagedExport(real_clients.s3, STAGING, "builds/", DESTINATION)
    with Stubber(real_clients.s3) as stub:
        stub.add_response(
            "get_object",
            {
                "Body": StreamingBody(io.BytesIO(content), len(content)),
                "ContentLength": len(content),
            },
            {**owned, "Key": "builds/blob"},
        )
        stub.add_response(
            "get_object",
            {"Body": StreamingBody(io.BytesIO(content[16:32]), 16), "ContentLength": 16},
            {**owned, "Key": "builds/blob", "Range": "bytes=16-31"},
        )
        stub.add_response(
            "list_objects_v2",
            {
                "IsTruncated": True,
                "NextContinuationToken": "more",
                "Contents": [{"Key": "builds/recipe.json", "Size": 7}],
            },
            {**owned, "Prefix": "builds/"},
        )
        stub.add_response(
            "list_objects_v2",
            {"IsTruncated": False, "Contents": [{"Key": "builds/images/a/index.json", "Size": 9}]},
            {**owned, "Prefix": "builds/", "ContinuationToken": "more"},
        )
        assert staged.size_and_sha256("blob") == (len(content), hashlib.sha256(content).hexdigest())
        assert staged.read_range("blob", 16, 31) == content[16:32]
        assert staged.sizes() == {"recipe.json": 7, "images/a/index.json": 9}
        stub.assert_no_pending_responses()


def test_missing_and_foreign_are_told_apart_from_the_errors_of_real_clients(real_clients):
    from botocore.exceptions import ClientError
    from botocore.stub import Stubber

    arn = transfer.component_arn("aws", DESTINATION_REGION, DESTINATION, COMPONENT)
    with Stubber(real_clients.s3) as s3:
        s3.add_client_error("head_bucket", "404", "Not Found", http_status_code=404)
        s3.add_client_error("head_bucket", "403", "Forbidden", http_status_code=403)
        s3.add_response("head_bucket", {})
        s3.add_client_error("head_object", "404", "Not Found", http_status_code=404)
        s3.add_response("head_object", {"ContentLength": 3})
        s3.add_client_error("head_object", "403", "Forbidden", http_status_code=403)
        heads = [
            importer._head_bucket(real_clients.s3, STAGING, DESTINATION, "the staging bucket")
            for _ in range(3)
        ]
        assert heads[0] == (f"the staging bucket s3://{STAGING} does not exist", None)
        assert "is not owned by account" in heads[1][0] and heads[1][1] is None
        assert heads[2] == (None, None)
        assert importer._object_exists(real_clients.s3, STAGING, "key", DESTINATION) is False
        assert importer._object_exists(real_clients.s3, STAGING, "key", DESTINATION) is True
        with pytest.raises(ClientError):
            importer._object_exists(real_clients.s3, STAGING, "key", DESTINATION)
    with Stubber(real_clients.ecr) as ecr:
        ecr.add_client_error("describe_repositories", "RepositoryNotFoundException")
        ecr.add_client_error("describe_images", "ImageNotFoundException")
        ecr.add_client_error("describe_images", "RepositoryNotFoundException")
        ecr.add_response(
            "describe_images", {"imageDetails": [{"imageDigest": "sha256:" + "a" * 64}]}
        )
        ecr.add_client_error("describe_images", "AccessDeniedException")
        assert importer._repository_uri(real_clients.ecr, "dda/flask-app") is None
        assert importer._tag_digest(real_clients.ecr, "dda/flask-app", "tag") is None
        assert importer._tag_digest(real_clients.ecr, "dda/flask-app", "tag") is None
        assert (
            importer._tag_digest(real_clients.ecr, "dda/flask-app", "tag") == "sha256:" + "a" * 64
        )
        with pytest.raises(ClientError):
            importer._tag_digest(real_clients.ecr, "dda/flask-app", "tag")
    with Stubber(real_clients.greengrass) as greengrass:
        greengrass.add_client_error(
            "list_component_versions", "ResourceNotFoundException", http_status_code=404
        )
        for version, token in (("1.0.61", {"nextToken": "more"}), ("1.0.60", {})):
            greengrass.add_response(
                "list_component_versions",
                {
                    "componentVersions": [
                        {"componentName": COMPONENT, "componentVersion": version, "arn": arn}
                    ],
                    **token,
                },
            )
        assert importer._component_versions(real_clients.greengrass, arn) == []
        assert importer._component_versions(real_clients.greengrass, arn) == ["1.0.61", "1.0.60"]


def test_region_of_a_bucket_is_the_one_s3_names_after_botocore_followed_its_redirect(
    real_clients,
):
    """An S3 client made for one Region reaches a bucket in another: S3
    answers with a redirect that names the Region, and botocore sends the
    request there. So the Region of its client says nothing about where the
    import would write, and the import reads it from S3's answer. The answers
    are canned at the `before-send` event: botocore signs, redirects and
    parses as it does against S3, and nothing is sent."""
    from botocore.awsrequest import AWSResponse

    elsewhere = "eu-west-3"
    answers = {
        "bucket-elsewhere": [(301, elsewhere), (200, elsewhere)],
        "bucket-here": [(200, DESTINATION_REGION)],
    }
    sent = []

    def answer(request, **_):
        host = urlsplit(request.url).hostname
        owner = request.headers["x-amz-expected-bucket-owner"]
        sent.append((host, owner.decode("ascii") if isinstance(owner, bytes) else owner))
        status, region = answers[host.split(".")[0]].pop(0)
        return AWSResponse(
            request.url, status, {"x-amz-bucket-region": region}, SimpleNamespace(stream=lambda: [])
        )

    real_clients.s3.meta.events.register("before-send.s3.HeadBucket", answer)
    for bucket, region in (("bucket-elsewhere", elsewhere), ("bucket-here", DESTINATION_REGION)):
        found = importer._head_bucket(real_clients.s3, bucket, DESTINATION, "the bucket")
        assert found == (None, region)
    assert sent == [
        (f"bucket-elsewhere.s3.{DESTINATION_REGION}.amazonaws.com", DESTINATION),
        (f"bucket-elsewhere.s3.{elsewhere}.amazonaws.com", DESTINATION),
        (f"bucket-here.s3.{DESTINATION_REGION}.amazonaws.com", DESTINATION),
    ]


def test_put_of_the_s3_artifact_is_conditional_exactly_when_botocore_knows_the_parameter(
    models, real_clients
):
    """A parameter botocore does not know fails when the call is made, which
    for the S3 artifact is after the image tags."""
    request = {"Bucket": STAGING, "Key": "key", "Body": b"zip", "IfNoneMatch": "*"}
    shape = models["s3"].operation_model("PutObject").input_shape
    accepted = not ParamValidator().validate(request, shape).has_errors()
    assert importer._takes_if_none_match(real_clients.s3) is accepted


# --------------------------------------------------------------------------- #
# Requests that botocore sends twice
# --------------------------------------------------------------------------- #
ECR_JSON = {"content-type": "application/x-amz-json-1.1"}
LOST = None


def ecr_error(code):
    return 400, ECR_JSON, {"__type": code, "message": f"canned {code}"}


@pytest.fixture
def canned(monkeypatch):
    """Give a real client canned answers, per operation, at its `before-send`
    event. botocore builds, signs and retries as it does against AWS, and
    nothing is sent. LOST stands for a request that arrived and whose answer
    did not: botocore finds the connection closed, which is one of the ways
    it sees a lost answer. Returns the function that registers the answers,
    and the list of what the client sent."""
    from botocore.awsrequest import AWSResponse
    from botocore.exceptions import ConnectionClosedError

    # botocore waits between two attempts.
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    sent = []

    def register(client, answers):
        service = client.meta.service_model.service_id.hyphenize()

        def answer_for(operation):
            def answer(request, **_):
                body = request.body
                sent.append((operation, body.decode("utf-8") if isinstance(body, bytes) else body))
                reply = answers[operation].pop(0)
                if reply is LOST:
                    raise ConnectionClosedError(endpoint_url=request.url)
                status, headers, document = reply
                content = json.dumps(document).encode("utf-8")
                return AWSResponse(
                    request.url, status, headers, SimpleNamespace(stream=lambda: [content])
                )

            return answer

        for operation in answers:
            client.meta.events.register(f"before-send.{service}.{operation}", answer_for(operation))

    return register, sent


def _index_manifest():
    content = b'{"schemaVersion": 2, "manifests": []}'
    return transfer.Manifest(fakes.digest(content), transfer.OCI_INDEX, content, "index", None)


def test_tagged_put_that_botocore_sends_again_is_found_by_reading_the_tag(real_clients, canned):
    """The first put arrives and its answer is lost. botocore sends it again,
    and ECR answers the second one with ImageAlreadyExistsException. The
    import reads the tag, finds the digest of the manifest, and goes on."""
    register, sent = canned
    manifest = _index_manifest()
    register(
        real_clients.ecr,
        {
            "PutImage": [LOST, ecr_error("ImageAlreadyExistsException")],
            "DescribeImages": [
                (200, ECR_JSON, {"imageDetails": [{"imageDigest": manifest.digest}]})
            ],
        },
    )
    importer._put_manifest(real_clients.ecr, "dda/flask-app", manifest, "arm64JP7-1.0.60")
    assert [operation for operation, _ in sent] == ["PutImage", "PutImage", "DescribeImages"]
    # The second request is the first one, byte for byte.
    assert sent[0] == sent[1]
    assert json.loads(sent[0][1])["imageTag"] == "arm64JP7-1.0.60"
    assert json.loads(sent[2][1]) == {
        "repositoryName": "dda/flask-app",
        "imageIds": [{"imageTag": "arm64JP7-1.0.60"}],
    }


def test_tagged_put_is_not_taken_for_written_when_the_tag_points_elsewhere(real_clients, canned):
    register, _ = canned
    manifest = _index_manifest()
    register(
        real_clients.ecr,
        {
            "PutImage": [LOST, ecr_error("ImageAlreadyExistsException")],
            "DescribeImages": [
                (200, ECR_JSON, {"imageDetails": [{"imageDigest": "sha256:" + "b" * 64}]})
            ],
        },
    )
    with pytest.raises(transfer.TransferError, match="ECR did not accept the index manifest"):
        importer._put_manifest(real_clients.ecr, "dda/flask-app", manifest, "arm64JP7-1.0.60")


def test_untagged_put_that_botocore_sends_again_is_found_in_the_repository(real_clients, canned):
    register, sent = canned
    manifest = _index_manifest()
    register(
        real_clients.ecr,
        {
            "PutImage": [LOST, ecr_error("ImageAlreadyExistsException")],
            "DescribeImages": [
                (200, ECR_JSON, {"imageDetails": [{"imageDigest": manifest.digest}]})
            ],
        },
    )
    importer._put_manifest(real_clients.ecr, "dda/flask-app", manifest, None)
    assert sent[0] == sent[1] and "imageTag" not in json.loads(sent[0][1])
    assert json.loads(sent[2][1])["imageIds"] == [{"imageDigest": manifest.digest}]


def test_repository_that_botocore_asks_for_twice_counts_as_created(real_clients, canned):
    """The import has just seen that the repository does not exist. The
    first request creates it and its answer is lost, and ECR answers the
    second with RepositoryAlreadyExistsException. The import reads the
    address of the repository and takes it for its own."""
    register, sent = canned
    uri = f"{transfer.registry_host(DESTINATION, DESTINATION_REGION)}/dda/flask-app"
    register(
        real_clients.ecr,
        {
            "CreateRepository": [LOST, ecr_error("RepositoryAlreadyExistsException")],
            "DescribeRepositories": [(200, ECR_JSON, {"repositories": [{"repositoryUri": uri}]})],
        },
    )
    assert importer._create_repository(real_clients.ecr, "dda/flask-app") == uri
    assert [operation for operation, _ in sent] == [
        "CreateRepository",
        "CreateRepository",
        "DescribeRepositories",
    ]
    assert sent[0] == sent[1]


def test_botocore_counts_in_an_answer_how_often_it_sent_the_request_again(real_clients, canned):
    """An error that answers a request sent once says that nothing was
    written. After a retry it says nothing about the first request, and
    neither does an error that is no answer at all."""
    from botocore.exceptions import ClientError, ConnectionClosedError

    register, sent = canned
    # A code that botocore does not take for throttling, which it retries.
    refused = ecr_error("InvalidParameterException")
    attempts = real_clients.ecr.meta.config.retries["total_max_attempts"]
    register(real_clients.ecr, {"CreateRepository": [refused, LOST, refused] + [LOST] * attempts})
    with pytest.raises(ClientError) as once:
        real_clients.ecr.create_repository(repositoryName="dda/flask-app")
    assert once.value.response["ResponseMetadata"]["RetryAttempts"] == 0
    assert importer._was_refused(once.value) is True
    with pytest.raises(ClientError) as twice:
        real_clients.ecr.create_repository(repositoryName="dda/flask-app")
    assert twice.value.response["ResponseMetadata"]["RetryAttempts"] == 1
    assert importer._was_refused(twice.value) is False
    with pytest.raises(ConnectionClosedError) as never:
        real_clients.ecr.create_repository(repositoryName="dda/flask-app")
    assert importer._was_refused(never.value) is False
    # One request, then two, then as many as the tools let botocore send.
    assert len(sent) == 1 + 2 + attempts


def test_component_version_request_that_botocore_sends_again_has_the_same_client_token(
    tmp_path, real_clients, canned
):
    """A whole import with a Greengrass client of boto3. The answer to
    CreateComponentVersion is lost, and botocore sends the request again with
    the client token of the first. Greengrass answers a token it has seen
    with the result of the first request, which is the canned second answer,
    so the import goes on and lists the version."""
    world = fakes.FakeWorld()
    fakes.publish_build(world, LAB, LAB_REGION, COMPONENT, VERSION)
    export_dir = exporter.export_build(
        world.clients(LAB, LAB_REGION),
        LAB_REGION,
        COMPONENT,
        VERSION,
        str(tmp_path),
        open_url=world.open_layer_url,
    )
    prefix = f"builds/{COMPONENT}-{VERSION}/"
    fakes.stage_export(world, export_dir, STAGING, prefix, DESTINATION, DESTINATION_REGION)
    world.add_bucket(
        f"dda-component-{DESTINATION_REGION}-{DESTINATION}", DESTINATION, DESTINATION_REGION
    )
    arn = transfer.component_arn("aws", DESTINATION_REGION, DESTINATION, COMPONENT)
    created = {
        "arn": f"{arn}:versions:{VERSION}",
        "componentName": COMPONENT,
        "componentVersion": VERSION,
        "status": {"componentState": "DEPLOYABLE"},
    }
    register, sent = canned
    register(
        real_clients.greengrass,
        {
            "ListComponentVersions": [(200, {}, {"componentVersions": []})],
            "CreateComponentVersion": [LOST, (201, {}, created)],
            "DescribeComponent": [(200, {}, created)],
            "TagResource": [(200, {}, {})],
        },
    )
    fake = world.clients(DESTINATION, DESTINATION_REGION)
    clients = transfer.Clients(fake.sts, fake.ecr, fake.s3, real_clients.greengrass)
    journal, pending = [], []
    importer.import_build(
        clients,
        DESTINATION_REGION,
        DESTINATION,
        f"s3://{STAGING}/{prefix}",
        journal=journal,
        pending=pending,
        sleep=lambda seconds: None,
    )
    requests = [
        json.loads(body) for operation, body in sent if operation == "CreateComponentVersion"
    ]
    assert len(requests) == 2 and requests[0] == requests[1]
    assert re.fullmatch(r"[a-zA-Z0-9-]{1,64}", requests[0]["clientToken"])
    assert journal[-2:] == [
        f"created component version {arn}:versions:{VERSION}",
        f"tagged {arn} with dda-portal:managed=true",
    ]
    assert pending == []


# --------------------------------------------------------------------------- #
# The upload of the one-command script
# --------------------------------------------------------------------------- #
def test_upload_of_boto3_asserts_the_bucket_owner_in_every_request(
    tmp_path, real_clients, monkeypatch
):
    """The script uploads with `upload_file`, which boto3 adds to its S3
    clients and which the in-memory AWS only stands in for. boto3 sends a
    small file in one request and a large one in parts. Every request of
    both must assert the bucket owner: bucket names are global, and a bucket
    of another account must never receive an export. The answers are canned
    at the `before-send` event, and nothing is sent."""
    from botocore.awsrequest import AWSResponse

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    folder = tmp_path / "export"
    folder.mkdir()
    # boto3 sends a file of more than 8 MiB in parts.
    contents = {"recipe.json": b"{}", "images/blob": b"\0" * (9 * 1024 * 1024)}
    contents[transfer.DESCRIPTION_FILE] = b'{"kind": "stands in for a description"}'
    for path, content in contents.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_bytes(content)
    sizes = {path: len(content) for path, content in contents.items()}
    export = script.Export(str(folder), {}, "0" * 64, sizes, None)
    prefix = "localserver-builds/a-build/"
    staged = {}
    sent = []

    def xml(text):
        return text.encode("utf-8")

    def answer(request, **_):
        url = urlsplit(request.url)
        key = url.path.lstrip("/")
        owner = request.headers.get("x-amz-expected-bucket-owner")
        owner = owner.decode("ascii") if isinstance(owner, bytes) else owner
        headers, body = {"ETag": '"etag"'}, b""
        if request.method == "GET" and "list-type=2" in url.query:
            operation = "ListObjectsV2"
            entries = "".join(
                f"<Contents><Key>{name}</Key><Size>{size}</Size>"
                "<LastModified>2999-01-01T00:00:00.000Z</LastModified></Contents>"
                for name, size in staged.items()
            )
            body = xml(
                f"<ListBucketResult><IsTruncated>false</IsTruncated>{entries}</ListBucketResult>"
            )
        elif request.method == "POST" and url.query == "uploads":
            operation = "CreateMultipartUpload"
            body = xml(
                "<InitiateMultipartUploadResult><UploadId>an-upload</UploadId>"
                "</InitiateMultipartUploadResult>"
            )
        elif request.method == "PUT" and "partNumber=" in url.query:
            operation = "UploadPart"
        elif request.method == "POST" and "uploadId=" in url.query:
            operation = "CompleteMultipartUpload"
            staged[key] = sizes[key[len(prefix) :]]
            body = xml(
                "<CompleteMultipartUploadResult><ETag>&quot;etag&quot;</ETag>"
                "</CompleteMultipartUploadResult>"
            )
        else:
            assert request.method == "PUT" and not url.query, request.url
            operation = "PutObject"
            staged[key] = sizes[key[len(prefix) :]]
        sent.append((operation, url.hostname, owner))
        return AWSResponse(request.url, 200, headers, SimpleNamespace(stream=lambda: [body]))

    real_clients.s3.meta.events.register("before-send.s3", answer)
    script.upload(real_clients.s3, export, STAGING, prefix, DESTINATION)

    assert staged == {prefix + path: size for path, size in sizes.items()}
    operations = [operation for operation, _, _ in sent]
    assert operations.count("PutObject") == 2
    assert operations.count("CreateMultipartUpload") == 1
    assert operations.count("UploadPart") == 2
    assert operations.count("CompleteMultipartUpload") == 1
    assert operations[0] == operations[-1] == "ListObjectsV2"
    assert len(sent) == 8
    host = f"{STAGING}.s3.{DESTINATION_REGION}.amazonaws.com"
    assert {(bucket, owner) for _, bucket, owner in sent} == {(host, DESTINATION)}


def test_error_of_botocore_is_reported_in_one_line():
    from botocore.exceptions import ClientError, NoCredentialsError

    denied = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "not allowed"}}, "PutImage"
    )
    assert transfer.aws_error_code(denied) == "AccessDeniedException"
    assert transfer.error_line(denied) == "AccessDeniedException: not allowed"
    assert (
        transfer.error_line(NoCredentialsError())
        == "NoCredentialsError: Unable to locate credentials"
    )
    assert transfer.error_line(transfer.TransferError("stopped")) == "stopped"
    assert transfer.error_line(ValueError("a defect")) is None
