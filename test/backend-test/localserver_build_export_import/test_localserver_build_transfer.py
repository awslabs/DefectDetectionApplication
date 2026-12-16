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
"""Tests of scripts/localserver-build-transfer/localserver_build_transfer.py,
the code the export and the import tool share: how a recipe names its
artifacts and how the registry and the bucket in it are replaced, how an image
is walked from the manifest its tag points at, and the small helpers that
derive names from an account, a Region and a partition.

Run from the repository root:

    python3 -m pytest --noconftest test/backend-test/localserver_build_export_import
"""
import base64
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, os.pardir))
TOOLS = os.path.join(REPO_ROOT, "scripts", "localserver-build-transfer")
for directory in (TOOLS, HERE):
    if directory not in sys.path:
        sys.path.insert(0, directory)

import localserver_build_transfer as transfer  # noqa: E402
import localserver_transfer_fakes as fakes  # noqa: E402
from localserver_build_transfer import (  # noqa: E402
    DOCKER_MANIFEST,
    OCI_INDEX,
    OCI_MANIFEST,
    TransferError,
)

COMPONENT = "aws.edgeml.dda.LocalServer.arm64JP7"
REGISTRY = "111111111111.dkr.ecr.us-east-1.amazonaws.com"
BUCKET = "dda-component-us-east-1-111111111111"
KEY = f"{COMPONENT}/1.0.60/{COMPONENT}-aarch64.zip"
TAG = "arm64JP7-1.0.60"


def recipe():
    return fakes.localserver_recipe(COMPONENT, "1.0.60", REGISTRY, BUCKET, KEY, TAG)


def encoded(document):
    return json.dumps(document).encode("utf-8")


# --------------------------------------------------------------------------- #
# Recipe
# --------------------------------------------------------------------------- #
def test_parse_recipe_lists_the_images_and_the_s3_artifact():
    document = recipe()
    document["Manifests"][0]["Artifacts"][2].update(Digest="abc=", Algorithm="SHA-256")
    parsed, found = transfer.parse_recipe(encoded(document))
    assert parsed == document
    assert (found.component, found.version) == (COMPONENT, "1.0.60")
    assert (found.registry, found.bucket) == (REGISTRY, BUCKET)
    assert found.images == [(REGISTRY, "dda/flask-app", TAG), (REGISTRY, "dda/react-webapp", TAG)]
    assert found.objects == [(BUCKET, KEY, "abc=")]


def test_parse_recipe_reads_keys_in_any_case_and_lists_an_artifact_once():
    document = recipe()
    artifacts = document["Manifests"][0].pop("Artifacts")
    document["Manifests"][0]["artifacts"] = [{"URI": artifact["Uri"]} for artifact in artifacts]
    document["Manifests"].append({"Platform": {"os": "linux"}, "Artifacts": artifacts})
    _, found = transfer.parse_recipe(encoded(document))
    assert [image.repository for image in found.images] == ["dda/flask-app", "dda/react-webapp"]
    assert found.objects == [(BUCKET, KEY, None)]


@pytest.mark.parametrize(
    "content", [b"\xff\xfe", b"ComponentName: x", b"[]", b'{"ComponentName": 1}']
)
def test_parse_recipe_refuses_what_is_not_a_json_recipe(content):
    with pytest.raises(TransferError, match="the recipe (is not JSON|has no ComponentName)"):
        transfer.parse_recipe(content)


def test_rewrite_replaces_the_registry_four_times_and_the_bucket_once():
    document = recipe()
    rewritten, registries, buckets = transfer.rewrite_recipe(
        document,
        REGISTRY,
        BUCKET,
        "222222222222.dkr.ecr.eu-west-1.amazonaws.com",
        "dda-component-eu-west-1-222222222222",
    )
    assert (registries, buckets) == (4, 1)
    text = json.dumps(rewritten)
    assert "111111111111" not in text and "us-east-1" not in text
    assert text.count("222222222222.dkr.ecr.eu-west-1.amazonaws.com/dda/") == 4
    assert text.count("s3://dda-component-eu-west-1-222222222222/") == 1
    # The recipe given is left as it was, and only strings changed.
    assert document == recipe()
    restored, _, _ = transfer.rewrite_recipe(
        rewritten,
        "222222222222.dkr.ecr.eu-west-1.amazonaws.com",
        "dda-component-eu-west-1-222222222222",
        REGISTRY,
        BUCKET,
    )
    assert restored == document


def test_rewrite_leaves_a_bucket_name_outside_an_s3_uri_alone():
    document = recipe()
    document["ComponentDescription"] = f"published from {BUCKET} and {REGISTRY}"
    rewritten, registries, buckets = transfer.rewrite_recipe(document, REGISTRY, BUCKET, "r", "b")
    assert (registries, buckets) == (4, 1)
    assert rewritten["ComponentDescription"] == document["ComponentDescription"]


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #
def manifest_of(layers, config=b'{"architecture": "arm64"}', media_type=OCI_MANIFEST, **extra):
    document = {
        "schemaVersion": 2,
        "mediaType": media_type,
        "config": {"mediaType": "application/vnd.oci.image.config.v1+json", **describe(config)},
        "layers": [
            {"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip", **describe(layer)}
            for layer in layers
        ],
        **extra,
    }
    return encoded(document)


def describe(content):
    return {"digest": fakes.digest(content), "size": len(content)}


def index_of(*entries, media_type=OCI_INDEX):
    return encoded({"schemaVersion": 2, "mediaType": media_type, "manifests": list(entries)})


def reader(*contents):
    stored = {fakes.digest(content): content for content in contents}
    return lambda digest: (stored[digest], None)


def test_walk_puts_image_manifests_before_attestations_and_the_index_last():
    image = manifest_of([b"layer one", b"layer two", b"layer one"])
    other = manifest_of([b"layer two", b"layer three"], config=b'{"architecture": "amd64"}')
    attestation = manifest_of([b"statement"])
    index = index_of(
        {
            "mediaType": OCI_MANIFEST,
            **describe(attestation),
            "annotations": {"vnd.docker.reference.type": "attestation-manifest"},
            "platform": {"architecture": "unknown", "os": "unknown"},
        },
        {
            "mediaType": OCI_MANIFEST,
            **describe(image),
            "platform": {"architecture": "arm64", "os": "linux"},
        },
        {
            "mediaType": OCI_MANIFEST,
            **describe(other),
            "platform": {"architecture": "amd64", "os": "linux"},
        },
    )
    graph = transfer.walk_image(reader(index, image, other, attestation), fakes.digest(index))
    assert [(manifest.role, manifest.platform) for manifest in graph.manifests] == [
        ("image", "linux/arm64"),
        ("image", "linux/amd64"),
        ("attestation", None),
        ("index", None),
    ]
    assert graph.manifests[-1].digest == fakes.digest(index)
    assert graph.manifests[-1].media_type == OCI_INDEX
    # Each blob once, whichever manifests name it: two configs (the attestation
    # has the config of the first image here), three layers and the statement.
    names = [blob.digest for blob in graph.blobs]
    assert len(names) == len(set(names)) == 6
    assert graph.embedded == {}


def test_walk_of_a_single_manifest_takes_its_type_from_the_manifest():
    image = manifest_of([b"layer"], media_type=DOCKER_MANIFEST)
    graph = transfer.walk_image(reader(image), fakes.digest(image))
    (manifest,) = graph.manifests
    assert (manifest.role, manifest.media_type, manifest.content) == (
        "image",
        DOCKER_MANIFEST,
        image,
    )
    assert sorted(blob.size for blob in graph.blobs) == [5, 25]


def test_walk_takes_embedded_content_only_if_it_matches_its_digest():
    def with_data(data):
        document = json.loads(manifest_of([b"statement"], config=b"{}"))
        document["config"]["data"] = data
        return encoded(document)

    good = with_data(base64.b64encode(b"{}").decode("ascii"))
    assert transfer.walk_image(reader(good), fakes.digest(good)).embedded == {
        fakes.digest(b"{}"): b"{}"
    }
    for data, message in (
        (base64.b64encode(b"[]").decode("ascii"), "does not match its digest"),
        ("not base64!", "is not base64"),
    ):
        bad = with_data(data)
        with pytest.raises(TransferError, match=message):
            transfer.walk_image(reader(bad), fakes.digest(bad))


def test_walk_refuses_a_manifest_that_is_not_what_its_digest_says():
    image = manifest_of([b"layer"])
    with pytest.raises(TransferError, match="does not have that sha256"):
        transfer.walk_image(lambda digest: (image + b" ", None), fakes.digest(image))
    with pytest.raises(TransferError, match="is application/vnd.oci.image.index.v1\\+json, not"):
        transfer.walk_image(lambda digest: (image, OCI_INDEX), fakes.digest(image), OCI_MANIFEST)


@pytest.mark.parametrize(
    "build, message",
    [
        (
            lambda: encoded({"schemaVersion": 1, "name": "x", "fsLayers": []}),
            "unsupported media type None",
        ),
        (
            lambda: manifest_of(
                [b"layer"], media_type="application/vnd.docker.distribution.manifest.v1+json"
            ),
            "unsupported media type",
        ),
        (lambda: index_of(), "lists no manifest"),
        (
            lambda: index_of({"mediaType": OCI_INDEX, **describe(index_of())}),
            "of unsupported type 'application/vnd.oci.image.index.v1\\+json'",
        ),
        (
            lambda: encoded(
                {
                    "schemaVersion": 2,
                    "mediaType": OCI_MANIFEST,
                    "config": {"digest": fakes.digest(b"{}"), "size": 2},
                    "layers": [{"digest": "sha256:" + "0" * 64, "size": 0}],
                }
            ),
            "has no size, or a size of zero",
        ),
        (
            lambda: encoded(
                {
                    "schemaVersion": 2,
                    "mediaType": OCI_MANIFEST,
                    "config": {"digest": fakes.digest(b"{}"), "size": 2},
                    "layers": [{"digest": "md5:abc", "size": 3}],
                }
            ),
            "has no sha256 digest",
        ),
        (
            lambda: encoded(
                {
                    "schemaVersion": 2,
                    "mediaType": OCI_MANIFEST,
                    "config": {"digest": fakes.digest(b"{}"), "size": 2},
                    "layers": [{"digest": fakes.digest(b"{}"), "size": 3}],
                }
            ),
            "is listed with two different sizes",
        ),
        (
            lambda: encoded({"schemaVersion": 2, "mediaType": OCI_MANIFEST, "layers": []}),
            "has no sha256 digest",
        ),
    ],
    ids=[
        "schema 1 without a type",
        "schema 1",
        "empty index",
        "index in an index",
        "empty blob",
        "another digest algorithm",
        "one blob with two sizes",
        "no config",
    ],
)
def test_walk_refuses_what_it_cannot_copy_faithfully(build, message):
    content = build()
    children = [index_of()] if b"manifests" in content else []
    with pytest.raises(TransferError, match=message):
        transfer.walk_image(reader(content, *children), fakes.digest(content))


def test_walk_refuses_a_listed_manifest_of_another_size():
    image = manifest_of([b"layer"])
    index = index_of(
        {"mediaType": OCI_MANIFEST, "digest": fakes.digest(image), "size": len(image) + 1}
    )
    with pytest.raises(TransferError, match="does not have the size image index"):
        transfer.walk_image(reader(index, image), fakes.digest(index))


# --------------------------------------------------------------------------- #
# Names
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "partition, expected",
    [
        ("aws", "123456789012.dkr.ecr.eu-central-1.amazonaws.com"),
        ("aws-us-gov", "123456789012.dkr.ecr.eu-central-1.amazonaws.com"),
        ("aws-cn", "123456789012.dkr.ecr.eu-central-1.amazonaws.com.cn"),
    ],
)
def test_registry_host_of_an_account_region_and_partition(partition, expected):
    host = transfer.registry_host("123456789012", "eu-central-1", partition)
    assert host == expected
    assert transfer.ECR_REGISTRY_RE.fullmatch(host)


def test_names_derived_from_account_and_region():
    assert transfer.component_bucket_name("eu-central-1", "123456789012") == (
        "dda-component-eu-central-1-123456789012"
    )
    assert transfer.component_arn("aws-cn", "cn-north-1", "123456789012", COMPONENT) == (
        f"arn:aws-cn:greengrass:cn-north-1:123456789012:components:{COMPONENT}"
    )
    layer = "sha256:" + "ab" * 32
    assert transfer.blob_path("images/dda/flask-app", layer) == (
        "images/dda/flask-app/blobs/sha256/" + "ab" * 32
    )


def test_caller_identity_gives_the_account_and_the_partition():
    class Sts:
        def __init__(self, arn):
            self.arn = arn

        def get_caller_identity(self):
            return {"Account": "123456789012", "Arn": self.arn}

    assert transfer.caller_identity(
        Sts("arn:aws-cn:sts::123456789012:assumed-role/role/session")
    ) == (
        "123456789012",
        "aws-cn",
    )
    assert transfer.caller_identity(Sts("arn:aws:iam::123456789012:user/someone")) == (
        "123456789012",
        "aws",
    )


@pytest.mark.parametrize(
    "path, safe",
    [
        ("recipe.json", True),
        ("images/dda/flask-app/blobs/sha256/" + "0" * 64, True),
        (f"artifacts/{COMPONENT}-aarch64.zip", True),
        ("", False),
        ("/recipe.json", False),
        ("../recipe.json", False),
        ("images/../../recipe.json", False),
        ("images//recipe.json", False),
        ("images/./recipe.json", False),
        ("images\\recipe.json", False),
        ("images/recipe.json\n", False),
        ("images/re cipe.json", False),
        (None, False),
        (["recipe.json"], False),
    ],
)
def test_only_a_relative_path_inside_its_folder_is_safe(path, safe):
    assert transfer.is_safe_relative_path(path) is safe


@pytest.mark.parametrize(
    "version, key",
    [
        ("1.0.60", (1, 0, 60)),
        ("10.20.300", (10, 20, 300)),
        ("1.0", None),
        ("1.0.60-rc1", None),
        ("1.0.060", None),
        ("v1.0.60", None),
        ("", None),
    ],
)
def test_version_key(version, key):
    assert transfer.version_key(version) == key


@pytest.mark.parametrize(
    "size, text",
    [
        (2, "2 bytes"),
        (26568, "26,568 bytes (26.57 KB)"),
        (31214718, "31,214,718 bytes (31.21 MB)"),
        (15849674797, "15,849,674,797 bytes (15.85 GB)"),
    ],
)
def test_format_size(size, text):
    assert transfer.format_size(size) == text


def test_aws_error_code_reads_only_the_shape_of_a_client_error():
    assert transfer.aws_error_code(fakes.FakeClientError("ThrottlingException", "slow down")) == (
        "ThrottlingException"
    )
    assert transfer.aws_error_text(fakes.FakeClientError("ThrottlingException", "slow down")) == (
        "ThrottlingException: slow down"
    )
    assert transfer.aws_error_text(fakes.FakeClientError("404")) == "404"
    assert transfer.aws_error_code(ValueError("no response")) is None
    assert transfer.aws_error_text(ValueError("no response")) == "ValueError"
    error = ValueError("a response of another shape")
    error.response = "text"
    assert transfer.aws_error_code(error) is None
