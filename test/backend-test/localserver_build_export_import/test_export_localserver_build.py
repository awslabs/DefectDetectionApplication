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
"""Tests of scripts/localserver-build-transfer/export_localserver_build.py.

The export runs against the in-memory AWS of localserver_transfer_fakes.py,
which holds a LocalServer build published the way the publish scripts leave
it. No AWS call is made. The tests cover:

* what the export writes: the recipe as Greengrass returns it, the S3
  artifact, one OCI image layout per image, and a description that lists the
  size and sha256 of every other file;
* that it only reads from AWS, asserts the bucket owner, and never logs or
  stores a layer download address (a presigned URL);
* what it refuses: a manifest, blob or S3 artifact that does not match its
  digest, a bucket of another account, a recipe of another shape, and a folder
  that already holds a complete export;
* that a run that stopped can be started again and keeps the checked blobs;
* `--verify`, which re-reads an export from disk.

Run from the repository root:

    python3 -m pytest --noconftest test/backend-test/localserver_build_export_import
"""
import hashlib
import io
import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, os.pardir))
TOOLS = os.path.join(REPO_ROOT, "scripts", "localserver-build-transfer")
for directory in (TOOLS, HERE):
    if directory not in sys.path:
        sys.path.insert(0, directory)

import export_localserver_build as exporter  # noqa: E402
import localserver_transfer_fakes as fakes  # noqa: E402
from localserver_build_transfer import (  # noqa: E402
    DESCRIPTION_FILE,
    DOCKER_MANIFEST,
    OCI_INDEX,
    TransferError,
)
from localserver_transfer_fakes import DESTINATION, LAB, LAB_REGION  # noqa: E402

COMPONENT = "aws.edgeml.dda.LocalServer.arm64JP7"
VERSION = "1.0.60"
READ_OPERATIONS = {
    "get_caller_identity",
    "get_component",
    "get_object",
    "describe_images",
    "batch_get_image",
    "get_download_url_for_layer",
}


@pytest.fixture
def world():
    return fakes.FakeWorld()


@pytest.fixture
def build(world):
    return fakes.publish_build(world, LAB, LAB_REGION, COMPONENT, VERSION)


def run_export(world, output_dir, version=VERSION, open_url=None, component=COMPONENT):
    return exporter.export_build(
        world.clients(LAB, LAB_REGION),
        LAB_REGION,
        component,
        version,
        str(output_dir),
        open_url=open_url or world.open_layer_url,
    )


def files_below(folder):
    found = {}
    for directory, _, names in os.walk(folder):
        for name in names:
            path = os.path.join(directory, name)
            with open(path, "rb") as handle:
                found[os.path.relpath(path, folder).replace(os.sep, "/")] = handle.read()
    return found


def read_description(export_dir):
    with open(os.path.join(export_dir, DESCRIPTION_FILE), encoding="utf-8") as handle:
        return json.load(handle)


# --------------------------------------------------------------------------- #
# What an export holds
# --------------------------------------------------------------------------- #
def test_export_goes_to_a_folder_named_after_the_build(world, build, tmp_path):
    export_dir = run_export(world, tmp_path / "exports")
    assert export_dir == str(tmp_path / "exports" / f"{COMPONENT}-{VERSION}")
    assert os.path.isfile(os.path.join(export_dir, DESCRIPTION_FILE))


def test_export_holds_the_recipe_as_greengrass_returns_it(world, build, tmp_path):
    export_dir = run_export(world, tmp_path)
    recipe = json.loads(files_below(export_dir)["recipe.json"])
    assert recipe == build.recipe
    assert recipe["ComponentName"] == COMPONENT and recipe["ComponentVersion"] == VERSION
    # The registry and the bucket of the source stay in the exported recipe:
    # the import replaces them.
    assert json.dumps(recipe).count(build.registry) == 4
    assert json.dumps(recipe).count(build.bucket) == 1


def test_export_holds_the_s3_artifact_under_its_own_file_name(world, build, tmp_path):
    export_dir = run_export(world, tmp_path)
    assert files_below(export_dir)[f"artifacts/{COMPONENT}-aarch64.zip"] == build.zip_bytes
    assert read_description(export_dir)["artifacts"] == [
        {"path": f"artifacts/{COMPONENT}-aarch64.zip", "key": build.key}
    ]


@pytest.mark.parametrize("repository", ["dda/flask-app", "dda/react-webapp"])
def test_each_image_is_an_oci_image_layout_with_every_manifest_and_blob(
    world, build, tmp_path, repository
):
    export_dir = run_export(world, tmp_path)
    files = files_below(export_dir)
    layout = f"images/{repository}"
    assert json.loads(files[f"{layout}/oci-layout"]) == {"imageLayoutVersion": "1.0.0"}
    index = json.loads(files[f"{layout}/index.json"])
    assert index["mediaType"] == OCI_INDEX
    (entry,) = index["manifests"]
    assert entry["digest"] == build.digests[repository]
    assert entry["mediaType"] == OCI_INDEX
    assert entry["annotations"] == {"org.opencontainers.image.ref.name": build.tag}

    source = world.repository(LAB, LAB_REGION, repository)
    blobs = {
        path.rsplit("/", 1)[1]: content
        for path, content in files.items()
        if path.startswith(f"{layout}/blobs/sha256/")
    }
    # Every file is named after the sha256 of its content.
    assert all(hashlib.sha256(content).hexdigest() == name for name, content in blobs.items())
    # The tagged index, the image manifest and the attestation manifest are
    # there byte for byte, and so is every config and layer blob they name.
    top = blobs[build.digests[repository].split(":")[1]]
    assert top.decode("utf-8") == source.images[build.digests[repository]][0]
    assert len(entry) and entry["size"] == len(top)
    expected = set()
    for listed in json.loads(top)["manifests"]:
        manifest = json.loads(blobs[listed["digest"].split(":")[1]])
        expected.add(listed["digest"])
        expected.add(manifest["config"]["digest"])
        expected.update(layer["digest"] for layer in manifest["layers"])
    expected.add(build.digests[repository])
    assert {f"sha256:{name}" for name in blobs} == expected
    for name, content in blobs.items():
        if f"sha256:{name}" in source.layers:
            assert content == source.layers[f"sha256:{name}"]


def test_description_names_the_build_its_source_and_the_images(world, build, tmp_path):
    description = read_description(run_export(world, tmp_path))
    assert description["kind"] == "dda-localserver-build-export"
    assert description["formatVersion"] == 1
    assert description["component"] == {"name": COMPONENT, "version": VERSION}
    assert description["source"] == {
        "account": LAB,
        "region": LAB_REGION,
        "registry": build.registry,
        "bucket": build.bucket,
    }
    images = {image["repository"]: image for image in description["images"]}
    assert sorted(images) == ["dda/flask-app", "dda/react-webapp"]
    for repository, image in images.items():
        assert image["tag"] == build.tag
        assert image["digest"] == build.digests[repository]
        assert image["mediaType"] == OCI_INDEX
        assert image["layout"] == f"images/{repository}"
        assert image["sourceRevision"] == build.revision
        assert image["pushedAt"] == "2026-01-02T03:04:05Z"
        # The size ECR reports for the tag, as DescribeImages returned it.
        details = world.clients(LAB, LAB_REGION).ecr.describe_images(
            repositoryName=repository, imageIds=[{"imageTag": build.tag}]
        )
        assert image["imageSizeInBytes"] == details["imageDetails"][0]["imageSizeInBytes"]
        assert [
            (manifest["role"], manifest.get("platform")) for manifest in image["manifests"]
        ] == [
            ("image", "linux/arm64"),
            ("attestation", None),
            ("index", None),
        ]
        assert image["manifests"][0]["digest"] == build.image_digests[repository]
        assert image["manifests"][2]["digest"] == build.digests[repository]


def test_description_lists_the_size_and_sha256_of_every_other_file(world, build, tmp_path):
    export_dir = run_export(world, tmp_path)
    files = files_below(export_dir)
    listed = {entry["path"]: entry for entry in read_description(export_dir)["files"]}
    assert set(listed) == set(files) - {DESCRIPTION_FILE}
    for path, entry in listed.items():
        assert entry["size"] == len(files[path]), path
        assert entry["sha256"] == hashlib.sha256(files[path]).hexdigest(), path
    assert not [path for path in files if path.endswith(".partial")]


def test_single_manifest_image_without_an_index_is_exported(world, tmp_path):
    build = fakes.publish_build(world, LAB, LAB_REGION, COMPONENT, "1.0.57", index=False)
    export_dir = run_export(world, tmp_path, version="1.0.57")
    for image in read_description(export_dir)["images"]:
        assert image["mediaType"] == DOCKER_MANIFEST
        assert image["digest"] == build.digests[image["repository"]]
        assert [manifest["role"] for manifest in image["manifests"]] == ["image"]
        assert "sourceRevision" not in image
    assert exporter.verify_export(export_dir) == []


# --------------------------------------------------------------------------- #
# How it treats the source account
# --------------------------------------------------------------------------- #
def test_export_only_reads_from_aws(world, build, tmp_path):
    before = world.state()
    run_export(world, tmp_path)
    assert {call.operation for call in world.calls} == READ_OPERATIONS
    assert world.writes() == []
    assert world.state() == before
    assert {(call.account, call.region) for call in world.calls} == {(LAB, LAB_REGION)}


def test_s3_artifact_is_read_as_a_bucket_of_the_callers_account(world, build, tmp_path):
    run_export(world, tmp_path)
    (read,) = [call for call in world.calls if call.operation == "get_object"]
    assert read.request == {"Bucket": build.bucket, "Key": build.key, "ExpectedBucketOwner": LAB}


def test_bucket_of_another_account_is_refused(world, build, tmp_path):
    world.buckets[build.bucket].owner = DESTINATION
    with pytest.raises(
        TransferError, match="cannot read s3://.* as an object of account 111111111111"
    ):
        run_export(world, tmp_path)
    assert DESCRIPTION_FILE not in files_below(tmp_path / f"{COMPONENT}-{VERSION}")


def test_a_tag_is_resolved_once_and_everything_is_read_by_digest(world, build, tmp_path):
    run_export(world, tmp_path)
    by_tag = [call for call in world.calls if call.operation == "describe_images"]
    assert sorted(call.request["imageIds"][0]["imageTag"] for call in by_tag) == [build.tag] * 2
    manifests = [call for call in world.calls if call.operation == "batch_get_image"]
    assert len(manifests) == 6
    assert all(list(call.request["imageIds"][0]) == ["imageDigest"] for call in manifests)


def test_embedded_blob_is_taken_from_its_manifest(world, build, tmp_path):
    export_dir = run_export(world, tmp_path)
    empty = fakes.digest(fakes.EMPTY_CONFIG)
    assert empty not in world.downloads
    name = empty.split(":")[1]
    assert (
        files_below(export_dir)[f"images/dda/flask-app/blobs/sha256/{name}"] == fakes.EMPTY_CONFIG
    )


def test_layer_download_addresses_are_neither_logged_nor_stored(world, build, tmp_path, capsys):
    export_dir = run_export(world, tmp_path)
    assert world.downloads, "the export downloaded no layer"
    output = capsys.readouterr()
    assert "X-Amz-Signature" not in output.out + output.err
    assert "layers.invalid" not in output.out + output.err
    for path, content in files_below(export_dir).items():
        assert b"X-Amz-Signature" not in content and b"layers.invalid" not in content, path


def test_failed_download_reports_no_address(world, build, tmp_path, capsys):
    def failing(url):
        raise ValueError(f"could not open {url}")

    with pytest.raises(TransferError) as failure:
        run_export(world, tmp_path, open_url=failing)
    output = capsys.readouterr()
    for text in (str(failure.value), output.out, output.err):
        assert "X-Amz-Signature" not in text and "layers.invalid" not in text
    assert "the download of blob sha256:" in str(failure.value)
    assert failure.value.__cause__ is None and failure.value.__suppress_context__


def test_download_address_must_be_https():
    with pytest.raises(TransferError, match="not https"):
        exporter.open_https_url("file:///etc/hostname")
    with pytest.raises(TransferError, match="not https"):
        exporter.open_https_url("http://layers.invalid/blob")


# --------------------------------------------------------------------------- #
# What it refuses
# --------------------------------------------------------------------------- #
def test_blob_that_arrives_with_another_sha256_is_not_kept(world, build, tmp_path):
    def corrupting(url):
        content = world.open_layer_url(url).read()
        return io.BytesIO(bytes([content[0] ^ 0xFF]) + content[1:])

    with pytest.raises(TransferError, match="arrived with another size or sha256"):
        run_export(world, tmp_path, open_url=corrupting)
    files = files_below(tmp_path)
    assert DESCRIPTION_FILE not in {os.path.basename(path) for path in files}
    for path, content in files.items():
        if "/blobs/sha256/" in path:
            assert hashlib.sha256(content).hexdigest() == path.rsplit("/", 1)[1], path


def test_manifest_that_does_not_match_its_digest_is_refused(world, build, tmp_path):
    repository = world.repository(LAB, LAB_REGION, "dda/flask-app")
    image = build.image_digests["dda/flask-app"]
    text, media_type = repository.images[image]
    repository.images[image] = (text + "\n", media_type)
    with pytest.raises(TransferError, match=f"manifest {image} does not have that sha256"):
        run_export(world, tmp_path)


def test_s3_artifact_must_have_the_digest_of_the_recipe(world, build, tmp_path):
    world.buckets[build.bucket].objects[build.key] = build.zip_bytes + b"changed after publish"
    with pytest.raises(TransferError, match="does not have the digest the recipe records"):
        run_export(world, tmp_path)


def test_version_that_does_not_exist_is_reported(world, build, tmp_path):
    with pytest.raises(
        TransferError, match="1.0.61 is not a component version of account 111111111111"
    ):
        run_export(world, tmp_path, version="1.0.61")
    assert not os.path.exists(tmp_path / f"{COMPONENT}-1.0.61")


def test_image_tag_that_does_not_exist_is_reported(world, build, tmp_path):
    del world.repository(LAB, LAB_REGION, "dda/react-webapp").tags[build.tag]
    with pytest.raises(
        TransferError, match="image dda/react-webapp:arm64JP7-1.0.60 is not in the registry"
    ):
        run_export(world, tmp_path)


@pytest.mark.parametrize(
    "argument, value, message",
    [
        ("component", "com.example.Other", "is not a LocalServer component"),
        ("component", "aws.edgeml.dda.LocalServer/../x", "is not a LocalServer component"),
        ("version", "latest", "is not a component version of the form N.N.N"),
        ("version", "1.0", "is not a component version of the form N.N.N"),
        ("region", "us-east1", "is not an AWS Region name"),
    ],
)
def test_arguments_of_another_form_are_refused_before_any_call(
    world, tmp_path, argument, value, message
):
    arguments = {"region": LAB_REGION, "component": COMPONENT, "version": VERSION}
    arguments[argument] = value
    with pytest.raises(TransferError, match=message):
        exporter.export_build(
            world.clients(LAB, LAB_REGION),
            arguments["region"],
            arguments["component"],
            arguments["version"],
            str(tmp_path),
        )
    assert world.calls == [] and os.listdir(tmp_path) == []


def _change_recipe(world, build, change):
    recipe = world.recipe(LAB, LAB_REGION, COMPONENT, VERSION)
    change(recipe["Manifests"][0]["Artifacts"], recipe)


@pytest.mark.parametrize(
    "change, message",
    [
        (
            lambda artifacts, recipe: artifacts.__setitem__(
                0, {"Uri": "docker:public.ecr.aws/nginx/nginx:stable"}
            ),
            "not in one private ECR registry",
        ),
        (
            lambda artifacts, recipe: [
                artifact.__setitem__("Uri", artifact["Uri"].replace("111111111111", "333333333333"))
                for artifact in artifacts[:2]
            ],
            "not in the private registry of account 111111111111 in us-east-1",
        ),
        (
            lambda artifacts, recipe: [
                artifact.__setitem__("Uri", artifact["Uri"].replace("us-east-1", "eu-west-1"))
                for artifact in artifacts[:2]
            ],
            "not in the private registry of account 111111111111 in us-east-1",
        ),
        (
            lambda artifacts, recipe: artifacts.__setitem__(
                0, {"Uri": artifacts[0]["Uri"].rsplit(":", 1)[0] + "@sha256:" + "0" * 64}
            ),
            "an artifact this tool cannot copy",
        ),
        (
            lambda artifacts, recipe: artifacts.append({"Uri": "greengrass:example-lambda"}),
            "an artifact this tool cannot copy",
        ),
        (
            lambda artifacts, recipe: artifacts.__delitem__(slice(0, 2)),
            "does not name at least one container image and one S3 artifact",
        ),
        (
            lambda artifacts, recipe: artifacts.append(
                {"Uri": artifacts[0]["Uri"].replace("arm64JP7-1.0.60", "arm64JP7-1.0.59")}
            ),
            "two images in one repository",
        ),
        (
            lambda artifacts, recipe: artifacts.append({"Uri": "s3://another-bucket/some/key.zip"}),
            "in several buckets",
        ),
    ],
    ids=[
        "public image",
        "registry of another account",
        "registry of another Region",
        "image by digest",
        "lambda artifact",
        "no image",
        "two tags of one repository",
        "second bucket",
    ],
)
def test_recipe_of_another_shape_is_refused(world, build, tmp_path, change, message):
    _change_recipe(world, build, change)
    with pytest.raises(TransferError, match=message):
        run_export(world, tmp_path)
    assert not os.path.exists(tmp_path / f"{COMPONENT}-{VERSION}" / DESCRIPTION_FILE)


def test_s3_artifact_far_larger_than_a_scripts_zip_is_refused(world, build, tmp_path, monkeypatch):
    monkeypatch.setattr(exporter, "MAX_ARTIFACT_BYTES", len(build.zip_bytes) - 1)
    with pytest.raises(TransferError, match="is larger than"):
        run_export(world, tmp_path)


# --------------------------------------------------------------------------- #
# Running it again
# --------------------------------------------------------------------------- #
def test_complete_export_is_not_overwritten(world, build, tmp_path):
    export_dir = run_export(world, tmp_path)
    before = files_below(export_dir)
    del world.calls[:]
    with pytest.raises(
        TransferError, match="already holds a complete export, which is not overwritten"
    ):
        run_export(world, tmp_path)
    assert files_below(export_dir) == before
    # Nothing was read from the registry or the bucket for the refused run.
    assert [call.operation for call in world.calls] == ["get_caller_identity"]


def test_stopped_export_is_resumed_and_keeps_the_blobs_already_checked(world, build, tmp_path):
    opened = []

    def failing_on_the_fourth(url):
        opened.append(url)
        if len(opened) == 4:
            raise OSError(28, "No space left on device")
        return world.open_layer_url(url)

    with pytest.raises(TransferError, match="failed: No space left on device"):
        run_export(world, tmp_path, open_url=failing_on_the_fourth)
    export_dir = str(tmp_path / f"{COMPONENT}-{VERSION}")
    assert not os.path.exists(os.path.join(export_dir, DESCRIPTION_FILE))
    assert exporter.verify_export(export_dir) == [
        f"{DESCRIPTION_FILE} cannot be read: {export_dir} is not a complete export"
    ]
    first_run = list(world.downloads)
    assert len(first_run) == 3

    assert run_export(world, tmp_path) == export_dir
    assert exporter.verify_export(export_dir) == []
    # The three blobs of the first run were checked on disk, not fetched again.
    assert not set(first_run) & set(world.downloads[len(first_run) :])


def test_blob_left_damaged_by_an_earlier_run_is_replaced(world, build, tmp_path):
    export_dir = run_export(world, tmp_path)
    os.remove(os.path.join(export_dir, DESCRIPTION_FILE))
    blob = next(iter(world.repository(LAB, LAB_REGION, "dda/flask-app").layers))
    damaged = os.path.join(
        export_dir, "images", "dda", "flask-app", "blobs", "sha256", blob.split(":")[1]
    )
    with open(damaged, "wb") as handle:
        handle.write(b"not the blob")
    del world.downloads[:]
    run_export(world, tmp_path)
    assert world.downloads == [blob]
    assert exporter.verify_export(export_dir) == []


# --------------------------------------------------------------------------- #
# --verify
# --------------------------------------------------------------------------- #
def _blob_file(export_dir, repository="dda/flask-app"):
    folder = os.path.join(export_dir, "images", *repository.split("/"), "blobs", "sha256")
    return os.path.join(folder, sorted(os.listdir(folder))[0])


def test_verify_accepts_a_fresh_export_and_makes_no_aws_call(world, build, tmp_path, capsys):
    export_dir = run_export(world, tmp_path)
    del world.calls[:]
    assert exporter.verify_export(export_dir) == []
    assert exporter.main(["--verify", export_dir]) == 0
    assert "Verified: 24 files" in capsys.readouterr().out
    assert world.calls == []


def test_verify_finds_a_changed_file(world, build, tmp_path, capsys):
    export_dir = run_export(world, tmp_path)
    target = _blob_file(export_dir)
    with open(target, "rb") as handle:
        content = handle.read()
    with open(target, "wb") as handle:
        handle.write(content[:-1] + bytes([content[-1] ^ 1]))
    relative = os.path.relpath(target, export_dir).replace(os.sep, "/")
    assert exporter.verify_export(export_dir) == [
        f"{relative} does not have the recorded size and sha256"
    ]
    assert exporter.main(["--verify", export_dir]) == 1
    assert (
        f"ERROR: {relative} does not have the recorded size and sha256" in capsys.readouterr().err
    )


def test_verify_finds_a_missing_and_an_unlisted_file(world, build, tmp_path):
    export_dir = run_export(world, tmp_path)
    target = _blob_file(export_dir, "dda/react-webapp")
    os.remove(target)
    with open(os.path.join(export_dir, "notes.txt"), "w", encoding="utf-8") as handle:
        handle.write("left here by hand")
    relative = os.path.relpath(target, export_dir).replace(os.sep, "/")
    assert exporter.verify_export(export_dir) == [
        f"{relative} is missing",
        "notes.txt is not part of the export",
    ]


@pytest.mark.parametrize(
    "change, message",
    [
        (
            lambda description: description.__setitem__("kind", "something-else"),
            "is not a dda-localserver-build-export",
        ),
        (lambda description: description.__setitem__("formatVersion", 2), "of format version 1"),
        (
            lambda description: description["files"].append(
                {"path": "../outside", "size": 1, "sha256": "0" * 64}
            ),
            "an unusable path: '../outside'",
        ),
        (
            lambda description: description["files"].append(
                {"path": "/etc/hostname", "size": 1, "sha256": "0" * 64}
            ),
            "an unusable path: '/etc/hostname'",
        ),
        (
            lambda description: description["images"][0].__setitem__("digest", "sha256:short"),
            "no usable digest",
        ),
        (
            lambda description: description["images"][0].__setitem__("layout", "../images"),
            "unusable layout path",
        ),
        (
            lambda description: description["images"][0].__setitem__("mediaType", "text/plain"),
            "unsupported media type",
        ),
        (
            lambda description: description["source"].__setitem__("account", "1234"),
            "source.account is missing or malformed",
        ),
        (
            lambda description: description["source"].__setitem__("account", "999999999999"),
            "source.registry is not the registry of source.account in source.region",
        ),
        (
            lambda description: description["source"].__setitem__("region", "eu-west-1"),
            "source.registry is not the registry of source.account in source.region",
        ),
        (
            lambda description: description["artifacts"][0].__setitem__("key", "a/../../b"),
            "no usable key",
        ),
        (
            lambda description: description.__setitem__("files", "none"),
            "files, images or artifacts is not a list",
        ),
    ],
    ids=[
        "kind",
        "format version",
        "path above the folder",
        "absolute path",
        "digest",
        "layout",
        "media type",
        "account",
        "account of another registry",
        "Region of another registry",
        "artifact key",
        "files",
    ],
)
def test_verify_refuses_a_description_it_cannot_trust(world, build, tmp_path, change, message):
    export_dir = run_export(world, tmp_path)
    description = read_description(export_dir)
    change(description)
    with open(os.path.join(export_dir, DESCRIPTION_FILE), "w", encoding="utf-8") as handle:
        json.dump(description, handle)
    (problem,) = exporter.verify_export(export_dir)
    assert problem.startswith(f"{DESCRIPTION_FILE} is not usable: ") and message in problem


def test_verify_finds_a_recipe_that_is_not_the_one_described(world, build, tmp_path):
    export_dir = run_export(world, tmp_path)
    description = read_description(export_dir)
    recipe = json.dumps(dict(build.recipe, ComponentVersion="1.0.61")).encode("utf-8")
    with open(os.path.join(export_dir, "recipe.json"), "wb") as handle:
        handle.write(recipe)
    for entry in description["files"]:
        if entry["path"] == "recipe.json":
            entry.update(size=len(recipe), sha256=hashlib.sha256(recipe).hexdigest())
    with open(os.path.join(export_dir, DESCRIPTION_FILE), "w", encoding="utf-8") as handle:
        json.dump(description, handle)
    assert exporter.verify_export(export_dir) == [
        f"recipe.json is the recipe of {COMPONENT} 1.0.61, not of {COMPONENT} {VERSION}"
    ]


def test_verify_of_a_folder_without_an_export_fails(tmp_path, capsys):
    assert exporter.main(["--verify", str(tmp_path)]) == 1
    assert "is not a complete export" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# The read-back comes from the disk, not from the page cache
# --------------------------------------------------------------------------- #
def _inode(path):
    return os.stat(path).st_ino


def _record_syncs_and_drops(monkeypatch, export_dir):
    """Record every fsync and every page cache drop the export tool asks for,
    by inode, each with whether the description was in the folder by then."""
    synced, dropped = {}, {}
    description = os.path.join(export_dir, DESCRIPTION_FILE)
    real_fsync = os.fsync

    def fsync(descriptor):
        synced.setdefault(os.fstat(descriptor).st_ino, os.path.exists(description))
        real_fsync(descriptor)

    def posix_fadvise(descriptor, offset, length, advice):
        assert (offset, length, advice) == (0, 0, os.POSIX_FADV_DONTNEED)
        dropped.setdefault(os.fstat(descriptor).st_ino, os.path.exists(description))

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "posix_fadvise", posix_fadvise, raising=False)
    monkeypatch.setattr(os, "POSIX_FADV_DONTNEED", 4, raising=False)
    return synced, dropped


def test_every_file_is_synced_and_dropped_from_the_page_cache_before_the_description_is_written(
    world, build, tmp_path, monkeypatch
):
    """A file that was just written is read back from memory unless it is
    written out and dropped from the page cache first. The export does both
    for every file, and syncs every folder, before it reads the files back
    and writes the description that says the export is complete."""
    export_dir = str(tmp_path / f"{COMPONENT}-{VERSION}")
    synced, dropped = _record_syncs_and_drops(monkeypatch, export_dir)
    assert run_export(world, tmp_path) == export_dir
    files = set(files_below(export_dir)) - {DESCRIPTION_FILE}
    assert len(files) == 24
    for path in files:
        inode = _inode(os.path.join(export_dir, path))
        assert synced[inode] is False and dropped[inode] is False, path
    for folder, _, _ in os.walk(export_dir):
        assert synced[_inode(folder)] is False, folder
    # The description is synced before it gets its name, and is then read
    # back from the disk as well.
    assert _inode(os.path.join(export_dir, DESCRIPTION_FILE)) in dropped


def test_verify_syncs_and_drops_every_file_before_it_reads_it(world, build, tmp_path, monkeypatch):
    export_dir = run_export(world, tmp_path)
    synced, dropped = _record_syncs_and_drops(monkeypatch, export_dir)
    assert exporter.verify_export(export_dir) == []
    inodes = {_inode(os.path.join(export_dir, path)) for path in files_below(export_dir)}
    assert len(inodes) == 25
    assert inodes <= set(synced) and inodes <= set(dropped)


def _fetched_from_storage(folder):
    """Whether a file in `folder` that is synced and dropped from the page
    cache is then fetched from storage, going by the kernel's own count. It
    is not on a file system that the kernel keeps in memory, and the count
    exists on Linux only."""
    probe = os.path.join(folder, "probe")
    with open(probe, "wb") as handle:
        handle.write(os.urandom(1024 * 1024))
    before = exporter._storage_bytes_read()
    content = exporter._read_from_disk(probe)
    after = exporter._storage_bytes_read()
    os.remove(probe)
    return before is not None and after is not None and after - before >= len(content)


def test_read_back_is_fetched_from_storage_going_by_the_count_of_the_kernel(
    world, tmp_path, monkeypatch, capsys
):
    """The export and `--verify` say how many bytes the kernel fetched from
    storage for the read-back. Without the sync and the drop the same files
    are served from the page cache, which is what the tool did before."""
    if not _fetched_from_storage(str(tmp_path)):
        pytest.skip("this file system or platform does not show a read from the disk")
    # Large enough that nothing else the process reads from the disk meanwhile
    # could be taken for it.
    fakes.publish_build(world, LAB, LAB_REGION, COMPONENT, VERSION, backend_layers=(600_000, 9))
    export_dir = run_export(world, tmp_path)
    total = sum(entry["size"] for entry in read_description(export_dir)["files"])
    assert total > 600_000
    read_back = f"Read back {total:,} bytes "

    def fetched(output):
        (line,) = [line for line in output.splitlines() if line.startswith(read_back)]
        return line

    assert "from the disk: the kernel fetched " in fetched(capsys.readouterr().out)
    assert exporter.main(["--verify", export_dir]) == 0
    assert "from the disk: the kernel fetched " in fetched(capsys.readouterr().out)

    monkeypatch.setattr(exporter, "_sync_and_drop", lambda descriptor: None)
    assert exporter.main(["--verify", export_dir]) == 0
    assert "but not all of them from the disk: " in fetched(capsys.readouterr().out)


@pytest.mark.parametrize(
    "before, after, expected",
    [
        (1000, 6000, "Read back 4,096 bytes (4.10 KB) from the disk: the kernel fetched 5,000"),
        (1000, 5096, "Read back 4,096 bytes (4.10 KB) from the disk: the kernel fetched 4,096"),
        (1000, 1000, "but not all of them from the disk: the kernel fetched only 0 bytes"),
        (1000, 5095, "but not all of them from the disk: the kernel fetched only 4,095 bytes"),
        (None, 5096, "Whether they came from the disk or from memory is not known"),
        (1000, None, "Whether they came from the disk or from memory is not known"),
    ],
    ids=["more", "all", "none", "one byte less", "no count before", "no count after"],
)
def test_read_back_line_goes_by_what_the_kernel_fetched_from_storage(
    monkeypatch, before, after, expected
):
    monkeypatch.setattr(exporter, "_storage_bytes_read", lambda: after)
    assert expected in exporter._read_back_line(4096, before)


def test_export_on_a_platform_that_cannot_drop_the_page_cache_still_completes(
    world, build, tmp_path, monkeypatch, capsys
):
    """macOS and Windows have no posix_fadvise, and they do not count what a
    process reads from storage."""
    monkeypatch.delattr(os, "posix_fadvise", raising=False)
    monkeypatch.setattr(exporter, "_storage_bytes_read", lambda: None)
    export_dir = run_export(world, tmp_path)
    assert exporter.verify_export(export_dir) == []
    assert "is not known on this platform" in capsys.readouterr().out


def test_sync_that_the_platform_refuses_does_not_stop_a_read_back(
    world, build, tmp_path, monkeypatch
):
    """Windows syncs only a file that is open for writing, and does not open a
    folder."""

    def refuse(*arguments):
        raise OSError(9, "Bad file descriptor")

    export_dir = run_export(world, tmp_path)
    monkeypatch.setattr(os, "fsync", refuse)
    monkeypatch.setattr(os, "posix_fadvise", refuse, raising=False)
    assert exporter.verify_export(export_dir) == []
    exporter._sync_folder(export_dir)
    exporter._sync_folder(os.path.join(export_dir, "no such folder"))


# --------------------------------------------------------------------------- #
# The checksums an import is compared with
# --------------------------------------------------------------------------- #
def _checksum_lines(output):
    """The lines `<sha256>  <path>` that follow the line that announces them."""
    lines = output.splitlines()
    (start,) = [number for number, line in enumerate(lines) if line.startswith("sha256 of the ")]
    found = []
    for line in lines[start + 1 :]:
        if not line.startswith("  "):
            break
        found.append(line.strip())
    return found


def _sha256sum(export_dir, *paths):
    """What `sha256sum <paths>` prints in the folder of an export."""
    files = files_below(export_dir)
    return [f"{hashlib.sha256(files[path]).hexdigest()}  {path}" for path in paths]


def test_export_ends_with_the_sha256_of_the_description_the_recipe_and_the_zip(
    world, build, tmp_path, capsys
):
    export_dir = run_export(world, tmp_path)
    output = capsys.readouterr().out
    assert _checksum_lines(output) == _sha256sum(
        export_dir, DESCRIPTION_FILE, "recipe.json", f"artifacts/{COMPONENT}-aarch64.zip"
    )
    assert output.splitlines()[-1].startswith("Export complete: 25 files")


def test_verify_prints_the_same_checksums_and_still_ends_with_what_it_verified(
    world, build, tmp_path, capsys
):
    export_dir = run_export(world, tmp_path)
    exported = _checksum_lines(capsys.readouterr().out)
    assert exporter.main(["--verify", export_dir]) == 0
    output = capsys.readouterr().out
    assert _checksum_lines(output) == exported
    assert output.splitlines()[-1].startswith("Verified: 24 files, ")
    assert output.splitlines()[-1].endswith("each with its recorded size and sha256")


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
def test_main_exports_with_the_clients_of_the_given_region(
    world, build, tmp_path, monkeypatch, capsys
):
    regions = []

    def make_clients(region):
        regions.append(region)
        return world.clients(LAB, region)

    monkeypatch.setattr(exporter, "make_clients", make_clients)
    monkeypatch.setattr(exporter, "open_https_url", world.open_layer_url)
    arguments = ["--region", LAB_REGION, "--component", COMPONENT, "--version", VERSION]
    assert exporter.main(arguments + ["--output-dir", str(tmp_path)]) == 0
    assert regions == [LAB_REGION]
    assert "Export complete: 25 files" in capsys.readouterr().out
    # A second run stops with one line and exit status 1.
    assert exporter.main(arguments + ["--output-dir", str(tmp_path)]) == 1
    assert capsys.readouterr().err.startswith("ERROR: ")


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--region", LAB_REGION, "--component", COMPONENT, "--version", VERSION],
        ["--verify", "folder", "--region", LAB_REGION],
    ],
    ids=["nothing", "no output folder", "verify with another argument"],
)
def test_main_rejects_an_incomplete_command_line(arguments, capsys):
    with pytest.raises(SystemExit) as stopped:
        exporter.main(arguments)
    assert stopped.value.code == 2
    capsys.readouterr()


TOOL_SCRIPTS = [
    "export_localserver_build.py",
    "import_localserver_build.py",
    "upload_and_import_localserver_build.py",
]


def _run_python(*arguments):
    return subprocess.run(
        [sys.executable, *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        cwd=str(REPO_ROOT),
    )


@pytest.mark.parametrize("tool", TOOL_SCRIPTS)
def test_tool_starts_as_a_script_from_another_folder(tool):
    result = _run_python(os.path.join(TOOLS, tool), "--help")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert b"docs/localserver-build-export-import.md" in result.stdout


@pytest.mark.parametrize("tool", TOOL_SCRIPTS)
def test_tool_loads_without_boto3(tool):
    """boto3 is imported only when a tool creates its clients, so the usage
    text, `--verify` and these tests need none."""
    script = (
        "import os, runpy, sys\n"
        "sys.modules['boto3'] = None\n"
        "sys.path.insert(0, os.path.dirname(sys.argv[1]))\n"
        "module = runpy.run_path(sys.argv[1])\n"
        "sys.exit(0 if callable(module['main']) else 1)\n"
    )
    result = _run_python("-c", script, os.path.join(TOOLS, tool))
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
