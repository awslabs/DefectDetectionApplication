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
"""Tests of scripts/localserver-build-transfer/import_localserver_build.py.

Each test starts from a build published in one account of the in-memory AWS
of localserver_transfer_fakes.py, exported with the export tool and copied to
a staging bucket of a second account, as `aws s3 sync` would. No AWS call is
made. The tests cover:

* what an import creates: both images under the same repositories, tags and
  digests, the S3 artifact at the same key of the destination's component
  bucket, and the component version under the same name and version, with a
  recipe that differs from the source's in the registry (four times) and the
  bucket (once), DEPLOYABLE and tagged for the Portal;
* that every check runs before the first write, and that a refused import
  changes nothing: an existing component version, a higher version, an
  existing image tag or S3 artifact, a bucket of another account, a
  component bucket in another Region, credentials of another account, and a
  staged copy that differs from the export;
* that the import never overwrites: a second import is refused, and a tag or
  an S3 artifact that appears while the import runs is left as it is;
* the order of the writes, and what a stopped import leaves behind;
* the comparison with the export folder that was kept: the checksums the
  import prints, and a staged copy whose recipe and zip were replaced
  together with its description;
* that every byte of a build passes through the machine that runs the import;
* requests that botocore sends a second time because the answer to the first
  was lost: the import goes on where it can see that the write is its own,
  and names the write it was waiting for where it cannot.

Run from the repository root:

    python3 -m pytest --noconftest test/backend-test/localserver_build_export_import
"""
import base64
import collections
import hashlib
import json
import os
import re
import sys
from types import SimpleNamespace

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, os.pardir))
TOOLS = os.path.join(REPO_ROOT, "scripts", "localserver-build-transfer")
for directory in (TOOLS, HERE):
    if directory not in sys.path:
        sys.path.insert(0, directory)

import export_localserver_build as exporter  # noqa: E402
import import_localserver_build as importer  # noqa: E402
import localserver_transfer_fakes as fakes  # noqa: E402
from localserver_build_transfer import DESCRIPTION_FILE, Refused, TransferError  # noqa: E402
from localserver_transfer_fakes import (  # noqa: E402
    DESTINATION,
    DESTINATION_REGION,
    LAB,
    LAB_REGION,
    FakeClientError,
)

COMPONENT = "aws.edgeml.dda.LocalServer.arm64JP7"
VERSION = "1.0.60"
STAGING = "staging-of-the-destination"
PREFIX = f"localserver-builds/{COMPONENT}-{VERSION}/"
SOURCE = f"s3://{STAGING}/{PREFIX}"
REGISTRY = f"{DESTINATION}.dkr.ecr.{DESTINATION_REGION}.amazonaws.com"
COMPONENT_BUCKET = f"dda-component-{DESTINATION_REGION}-{DESTINATION}"
COMPONENT_ARN = f"arn:aws:greengrass:{DESTINATION_REGION}:{DESTINATION}:components:{COMPONENT}"
REPOSITORIES = ["dda/flask-app", "dda/react-webapp"]


def export_and_stage(world, tmp_path, component=COMPONENT, version=VERSION, **published):
    """Publish a build in the lab account, export it, and copy the export to
    the staging bucket of the destination account."""
    build = fakes.publish_build(world, LAB, LAB_REGION, component, version, **published)
    export_dir = exporter.export_build(
        world.clients(LAB, LAB_REGION),
        LAB_REGION,
        component,
        version,
        str(tmp_path),
        open_url=world.open_layer_url,
    )
    prefix = f"localserver-builds/{component}-{version}/"
    fakes.stage_export(world, export_dir, STAGING, prefix, DESTINATION, DESTINATION_REGION)
    return build, f"s3://{STAGING}/{prefix}"


@pytest.fixture
def staged(tmp_path):
    world = fakes.FakeWorld()
    build, _ = export_and_stage(world, tmp_path)
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    del world.calls[:]
    return SimpleNamespace(world=world, build=build)


def run_import(
    world,
    account=DESTINATION,
    region=DESTINATION_REGION,
    source=SOURCE,
    credentials=None,
    **options,
):
    journal = options.pop("journal", [])
    importer.import_build(
        world.clients(credentials or account, region),
        region,
        account,
        source,
        journal=journal,
        sleep=lambda seconds: None,
        **options,
    )
    return journal


def assert_refused(world, *expected, **options):
    """The import is refused for exactly the `expected` reasons (each a
    substring of one reason), writes nothing and changes nothing."""
    before, logged, journal = world.state(), len(world.calls), []
    with pytest.raises(Refused) as refusal:
        run_import(world, journal=journal, **options)
    reasons = refusal.value.reasons
    assert len(reasons) == len(expected), reasons
    for fragment in expected:
        assert any(fragment in reason for reason in reasons), (fragment, reasons)
    assert world.writes(logged) == []
    assert world.state() == before
    assert journal == []
    return reasons


def destination(world, repository):
    return world.repository(DESTINATION, DESTINATION_REGION, repository)


def staging(world):
    return world.buckets[STAGING].objects


def calls(world, operation):
    return [call for call in world.calls if call.operation == operation]


# --------------------------------------------------------------------------- #
# What an import creates
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("repository", REPOSITORIES)
def test_image_has_the_same_repository_tag_and_digest_as_in_the_source(staged, repository):
    run_import(staged.world)
    imported = destination(staged.world, repository)
    assert imported.uri == f"{REGISTRY}/{repository}"
    assert imported.tags == {staged.build.tag: staged.build.digests[repository]}


@pytest.mark.parametrize("repository", REPOSITORIES)
def test_every_manifest_and_blob_of_the_image_is_copied_byte_for_byte(staged, repository):
    run_import(staged.world)
    source = staged.world.repository(LAB, LAB_REGION, repository)
    imported = destination(staged.world, repository)
    assert imported.images == source.images
    assert imported.layers == source.layers
    assert imported.uploads == {}


def test_repositories_are_created_with_the_default_settings(staged):
    run_import(staged.world)
    assert [call.request for call in calls(staged.world, "create_repository")] == [
        {"repositoryName": "dda/flask-app"},
        {"repositoryName": "dda/react-webapp"},
    ]


def test_s3_artifact_goes_to_the_same_key_of_the_component_bucket(staged):
    run_import(staged.world)
    build = staged.build
    assert staged.world.buckets[COMPONENT_BUCKET].objects == {build.key: build.zip_bytes}
    (put,) = calls(staged.world, "put_object")
    assert put.request == {
        "Bucket": COMPONENT_BUCKET,
        "Key": build.key,
        "Body": build.zip_bytes,
        "ChecksumSHA256": base64.b64encode(hashlib.sha256(build.zip_bytes).digest()).decode(
            "ascii"
        ),
        "ExpectedBucketOwner": DESTINATION,
        "IfNoneMatch": "*",
    }


def test_component_version_keeps_its_name_and_version(staged):
    run_import(staged.world)
    versions = staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
    assert list(versions) == [VERSION]
    recipe = versions[VERSION]["recipe"]
    assert (recipe["ComponentName"], recipe["ComponentVersion"]) == (COMPONENT, VERSION)


def test_recipe_differs_from_the_source_only_in_the_registry_and_the_bucket(staged):
    run_import(staged.world)
    build = staged.build
    text = json.dumps(staged.world.recipe(DESTINATION, DESTINATION_REGION, COMPONENT, VERSION))
    # Five strings: the registry in two image artifacts and twice in the
    # Install script, and the bucket in the S3 artifact.
    assert text.count(REGISTRY) == 4 and text.count(COMPONENT_BUCKET) == 1
    assert LAB not in text and LAB_REGION not in text
    restored = text.replace(REGISTRY, build.registry).replace(COMPONENT_BUCKET, build.bucket)
    # Everything else is the source recipe, the digest Greengrass computed for
    # the S3 artifact included.
    assert json.loads(restored) == build.recipe
    artifacts = json.loads(text)["Manifests"][0]["Artifacts"]
    assert [artifact["Uri"] for artifact in artifacts] == [
        f"docker:{REGISTRY}/dda/flask-app:{build.tag}",
        f"docker:{REGISTRY}/dda/react-webapp:{build.tag}",
        f"s3://{COMPONENT_BUCKET}/{build.key}",
    ]


def test_component_is_deployable_and_tagged_for_the_portal(staged):
    staged.world.deployable_after = 3
    run_import(staged.world)
    component = staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT)
    assert component.tags == {"dda-portal:managed": "true"}
    described = calls(staged.world, "describe_component")
    assert [call.response["status"]["componentState"] for call in described] == [
        "REQUESTED",
        "REQUESTED",
        "DEPLOYABLE",
    ]
    # The tag is on the component, not on the version, and is set only once
    # the version is DEPLOYABLE.
    (tagged,) = calls(staged.world, "tag_resource")
    assert tagged.request == {"resourceArn": COMPONENT_ARN, "tags": {"dda-portal:managed": "true"}}
    assert staged.world.calls.index(tagged) > staged.world.calls.index(described[-1])


def test_layers_are_uploaded_in_consecutive_parts_of_the_size_ecr_names(staged):
    run_import(staged.world)
    parts = {}
    for call in calls(staged.world, "upload_layer_part"):
        request = call.request
        parts.setdefault(request["uploadId"], []).append(
            (request["partFirstByte"], request["partLastByte"], len(request["layerPartBlob"]))
        )
    assert len(parts) == 12  # seven blobs of one image, five of the other
    multipart = 0
    for uploaded in parts.values():
        position = 0
        for first, last, size in uploaded:
            assert first == position and last - first + 1 == size and size <= staged.world.part_size
            position = last + 1
        # Every part but the last has exactly the size ECR named.
        assert all(size == staged.world.part_size for _, _, size in uploaded[:-1])
        multipart += len(uploaded) > 1
    assert multipart >= 6
    completed = calls(staged.world, "complete_layer_upload")
    assert len(completed) == 12
    assert all(len(call.request["layerDigests"]) == 1 for call in completed)


def test_nothing_is_tagged_or_created_before_every_blob_and_lower_manifest_is_in_place(staged):
    run_import(staged.world)
    log = staged.world.calls
    preparing = [
        index
        for index, call in enumerate(log)
        if call.operation in ("create_repository", "upload_layer_part", "complete_layer_upload")
        or (call.operation == "put_image" and "imageTag" not in call.request)
    ]
    committing = [
        index
        for index, call in enumerate(log)
        if call.operation in ("put_object", "create_component_version", "tag_resource")
        or (call.operation == "put_image" and "imageTag" in call.request)
    ]
    assert max(preparing) < min(committing)
    assert [log[index].operation for index in committing] == [
        "put_image",
        "put_image",
        "put_object",
        "create_component_version",
        "tag_resource",
    ]


@pytest.mark.parametrize("repository", REPOSITORIES)
def test_manifests_are_put_with_their_digest_image_first_and_the_tag_last(staged, repository):
    run_import(staged.world)
    puts = [
        call.request
        for call in calls(staged.world, "put_image")
        if call.request["repositoryName"] == repository
    ]
    source = staged.world.repository(LAB, LAB_REGION, repository)
    index = json.loads(source.images[staged.build.digests[repository]][0])
    image, attestation = (entry["digest"] for entry in index["manifests"])
    assert [(put["imageDigest"], put.get("imageTag")) for put in puts] == [
        (image, None),
        (attestation, None),
        (staged.build.digests[repository], staged.build.tag),
    ]
    for put in puts:
        assert put["imageManifest"] == source.images[put["imageDigest"]][0]
        assert put["imageManifestMediaType"] == source.images[put["imageDigest"]][1]


def test_every_call_goes_to_the_destination_account_and_region(staged):
    run_import(staged.world)
    assert {(call.account, call.region) for call in staged.world.calls} == {
        (DESTINATION, DESTINATION_REGION)
    }
    s3_calls = [call for call in staged.world.calls if call.service == "s3"]
    assert s3_calls and all(call.request["ExpectedBucketOwner"] == DESTINATION for call in s3_calls)
    # The lab account is left as the export found it.
    assert staged.world.repository(LAB, LAB_REGION, "dda/flask-app").tags == {
        staged.build.tag: staged.build.digests["dda/flask-app"]
    }


def test_journal_lists_every_write(staged):
    build = staged.build
    journal = run_import(staged.world)
    assert journal[:2] == [
        "created repository dda/flask-app",
        "created repository dda/react-webapp",
    ]
    assert "copied 7 of 7 missing blobs to repository dda/flask-app" in journal
    assert "copied 5 of 5 missing blobs to repository dda/react-webapp" in journal
    assert len([line for line in journal if line.endswith(", untagged")]) == 4
    assert journal[-5:] == [
        f"put {REGISTRY}/dda/flask-app:{build.tag} ({build.digests['dda/flask-app']})",
        f"put {REGISTRY}/dda/react-webapp:{build.tag} ({build.digests['dda/react-webapp']})",
        f"put s3://{COMPONENT_BUCKET}/{build.key}",
        f"created component version {COMPONENT_ARN}:versions:{VERSION}",
        f"tagged {COMPONENT_ARN} with dda-portal:managed=true",
    ]


def test_staged_files_are_all_read_and_checked_before_the_first_write(staged):
    run_import(staged.world)
    log = staged.world.calls
    first_write = min(
        index for index, call in enumerate(log) if call.operation in fakes.WRITE_OPERATIONS
    )
    whole_reads = {
        call.request["Key"][len(PREFIX) :]
        for call in log[:first_write]
        if call.operation == "get_object" and "Range" not in call.request
    }
    with_description = set(staging(staged.world))
    assert whole_reads == {key[len(PREFIX) :] for key in with_description}
    # Blobs are then copied in ranges, never from a second whole read.
    assert all(
        "Range" in call.request
        for call in log[first_write:]
        if "blobs/sha256" in call.request.get("Key", "")
    )


def test_single_manifest_image_without_an_index_is_imported(tmp_path):
    world = fakes.FakeWorld()
    build, source = export_and_stage(world, tmp_path, version="1.0.57", index=False)
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    run_import(world, source=source)
    for repository in REPOSITORIES:
        assert destination(world, repository).tags == {build.tag: build.digests[repository]}
        assert (
            destination(world, repository).images
            == world.repository(LAB, LAB_REGION, repository).images
        )


def test_import_into_another_region_of_the_same_account(tmp_path):
    """The rehearsal shape: the account stays in the recipe, the Region of the
    registry and of the bucket changes."""
    world = fakes.FakeWorld()
    build, source = export_and_stage(world, tmp_path)
    world.buckets[STAGING].owner = LAB
    bucket = f"dda-component-{DESTINATION_REGION}-{LAB}"
    world.add_bucket(bucket, LAB, DESTINATION_REGION)
    before = world.state()
    run_import(world, account=LAB, source=source)
    registry = f"{LAB}.dkr.ecr.{DESTINATION_REGION}.amazonaws.com"
    text = json.dumps(world.recipe(LAB, DESTINATION_REGION, COMPONENT, VERSION))
    assert text.count(registry) == 4 and text.count(bucket) == 1
    assert build.registry not in text and build.bucket not in text
    assert world.repository(LAB, DESTINATION_REGION, "dda/flask-app").tags == {
        build.tag: build.digests["dda/flask-app"]
    }
    # The Region the build was exported from is untouched.
    after = world.state()
    assert after["registries"][(LAB, LAB_REGION)] == before["registries"][(LAB, LAB_REGION)]
    assert after["components"][(LAB, LAB_REGION)] == before["components"][(LAB, LAB_REGION)]
    assert after["buckets"][build.bucket] == before["buckets"][build.bucket]


# --------------------------------------------------------------------------- #
# Never overwrite: checks of the destination
# --------------------------------------------------------------------------- #
def test_second_import_of_the_same_export_is_refused_and_changes_nothing(staged):
    run_import(staged.world)
    build = staged.build
    assert_refused(
        staged.world,
        f"{COMPONENT} {VERSION} already exists "
        f"in account {DESTINATION}, Region {DESTINATION_REGION}",
        f"{REGISTRY}/dda/flask-app:{build.tag} already exists: an image tag is not overwritten",
        f"{REGISTRY}/dda/react-webapp:{build.tag} already exists: an image tag is not overwritten",
        f"s3://{COMPONENT_BUCKET}/{build.key} already exists and is not overwritten",
    )


def test_existing_component_version_is_refused(staged):
    versions = staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
    versions[VERSION] = {
        "recipe": {"ComponentName": COMPONENT, "ComponentVersion": VERSION},
        "polls": 9,
    }
    assert_refused(staged.world, "a component version is not overwritten")


def test_higher_component_version_is_refused_unless_accepted(staged):
    versions = staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
    for version in ("1.0.3", "1.0.61", "1.1.0", "1.0.100"):
        versions[version] = {"recipe": {}, "polls": 9}
    (reason,) = assert_refused(staged.world, "Pass --accept-higher-version to import beside it")
    assert "1.1.0, 1.0.100, 1.0.61, higher than 1.0.60" in reason and "1.0.3" not in reason
    run_import(staged.world, accept_higher_version=True)
    assert VERSION in versions and len(versions) == 5


def test_lower_component_versions_are_no_obstacle(staged):
    versions = staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
    for version in ("1.0.0", "1.0.59", "0.9.99"):
        versions[version] = {"recipe": {}, "polls": 9}
    run_import(staged.world)
    assert VERSION in versions


@pytest.mark.parametrize("repository", REPOSITORIES)
@pytest.mark.parametrize("same_image", [False, True], ids=["another image", "the same image"])
def test_existing_image_tag_is_refused_and_left_as_it_is(staged, repository, same_image):
    existing = staged.world.add_repository(DESTINATION, DESTINATION_REGION, repository)
    if same_image:
        source = staged.world.repository(LAB, LAB_REGION, repository)
        existing.layers.update(source.layers)
        existing.images.update(source.images)
        existing.tags[staged.build.tag] = staged.build.digests[repository]
    else:
        fakes.push_image(existing, staged.build.tag, "built in the destination", (9,), "f" * 40)
    pointed_at = existing.tags[staged.build.tag]
    assert_refused(staged.world, f"{REGISTRY}/{repository}:{staged.build.tag} already exists")
    assert existing.tags == {staged.build.tag: pointed_at}


def test_existing_s3_artifact_is_refused_and_left_as_it_is(staged):
    objects = staged.world.buckets[COMPONENT_BUCKET].objects
    objects[staged.build.key] = b"the zip of a build made in the destination"
    assert_refused(staged.world, f"s3://{COMPONENT_BUCKET}/{staged.build.key} already exists")
    assert objects[staged.build.key] == b"the zip of a build made in the destination"


def test_component_bucket_that_does_not_exist_is_refused(staged):
    del staged.world.buckets[COMPONENT_BUCKET]
    (reason,) = assert_refused(
        staged.world, f"the component bucket s3://{COMPONENT_BUCKET} does not exist"
    )
    assert "A Portal deploy" in reason
    assert COMPONENT_BUCKET not in staged.world.buckets


def test_component_bucket_of_another_account_is_refused(staged):
    """The bucket name is derived from the account, so anyone can create it
    first in another account. It is never written to."""
    staged.world.buckets[COMPONENT_BUCKET].owner = "333333333333"
    assert_refused(staged.world, f"s3://{COMPONENT_BUCKET} is not owned by account {DESTINATION}")
    assert staged.world.buckets[COMPONENT_BUCKET].objects == {}


def _asked_of_the_component_bucket(world):
    return {
        call.operation for call in world.calls if call.request.get("Bucket") == COMPONENT_BUCKET
    }


@pytest.mark.parametrize("dry_run", [False, True], ids=["import", "dry run"])
def test_component_bucket_in_another_region_is_refused(staged, dry_run):
    """The name `dda-component-<region>-<account>` says where the bucket
    should be, not where it is. A boto3 client follows S3's redirect to the
    Region a bucket is in, so the zip would be put outside the Region the
    import was given, after both image tags, and Greengrass would then refuse
    the component version."""
    staged.world.buckets[COMPONENT_BUCKET].region = LAB_REGION
    assert_refused(
        staged.world,
        f"the component bucket s3://{COMPONENT_BUCKET} is in Region {LAB_REGION}, "
        f"not in {DESTINATION_REGION}",
        dry_run=dry_run,
    )
    # The bucket was asked where it is, and nothing else.
    assert _asked_of_the_component_bucket(staged.world) == {"head_bucket"}


def test_component_bucket_whose_region_s3_does_not_name_is_refused(staged):
    staged.world.buckets[COMPONENT_BUCKET].region = None
    assert_refused(
        staged.world,
        f"S3 did not name the Region of the component bucket s3://{COMPONENT_BUCKET}, "
        f"so it is not known to be in {DESTINATION_REGION}",
    )
    assert _asked_of_the_component_bucket(staged.world) == {"head_bucket"}


def test_staging_bucket_in_another_region_is_no_obstacle(staged):
    """The staged copy is only read, so it may be in any Region."""
    staged.world.buckets[STAGING].region = LAB_REGION
    run_import(staged.world)
    assert staged.world.buckets[COMPONENT_BUCKET].objects == {
        staged.build.key: staged.build.zip_bytes
    }


def test_repository_at_another_address_is_refused(staged):
    existing = staged.world.add_repository(DESTINATION, DESTINATION_REGION, "dda/flask-app")
    existing.uri = f"{DESTINATION}.dkr.ecr.{DESTINATION_REGION}.amazonaws.com.cn/dda/flask-app"
    assert_refused(staged.world, "repository dda/flask-app is at")


def test_every_obstacle_of_the_destination_is_reported_at_once(staged):
    versions = staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
    versions["1.0.61"] = {"recipe": {}, "polls": 9}
    existing = staged.world.add_repository(DESTINATION, DESTINATION_REGION, "dda/react-webapp")
    fakes.push_image(existing, staged.build.tag, "built in the destination", (9,), "f" * 40)
    staged.world.buckets[COMPONENT_BUCKET].objects[staged.build.key] = b"other"
    assert_refused(
        staged.world,
        "higher than 1.0.60",
        "dda/react-webapp:arm64JP7-1.0.60 already exists",
        "already exists and is not overwritten",
    )


# --------------------------------------------------------------------------- #
# Checks of the credentials and of the staged copy
# --------------------------------------------------------------------------- #
def test_credentials_of_another_account_are_refused(staged):
    assert_refused(
        staged.world,
        f"these credentials belong to account {LAB}, not to account {DESTINATION}",
        credentials=LAB,
    )
    assert [call.operation for call in staged.world.calls] == ["get_caller_identity"]


def test_staging_bucket_of_another_account_is_refused(staged):
    staged.world.buckets[STAGING].owner = LAB
    assert_refused(
        staged.world, f"the staging bucket s3://{STAGING} is not owned by account {DESTINATION}"
    )
    assert [call.operation for call in staged.world.calls] == ["get_caller_identity", "head_bucket"]


def test_staging_bucket_that_does_not_exist_is_refused(staged):
    assert_refused(
        staged.world,
        "the staging bucket s3://no-such-staging-bucket does not exist",
        source="s3://no-such-staging-bucket/builds",
    )


def test_source_that_is_not_the_folder_of_one_build_is_refused(staged):
    assert_refused(
        staged.world,
        f"s3://{STAGING}/localserver-builds/{DESCRIPTION_FILE} does not exist. --source must be",
        source=f"s3://{STAGING}/localserver-builds",
    )


def _a_blob_key(world, repository="dda/flask-app"):
    """The staged copy of the largest config or layer blob of an image."""
    layers = world.repository(LAB, LAB_REGION, repository).layers
    keys = [
        key
        for key in staging(world)
        if f"images/{repository}/blobs/sha256/" in key
        and "sha256:" + key.rsplit("/", 1)[1] in layers
    ]
    return max(keys, key=lambda key: len(staging(world)[key]))


def test_staged_blob_with_another_sha256_is_refused(staged):
    key = _a_blob_key(staged.world)
    content = staging(staged.world)[key]
    staging(staged.world)[key] = content[:-1] + bytes([content[-1] ^ 1])
    assert_refused(staged.world, f"{key[len(PREFIX):]} does not have the recorded size and sha256")


def test_staged_manifest_with_another_sha256_is_refused(staged):
    name = staged.build.image_digests["dda/flask-app"].split(":")[1]
    key = f"{PREFIX}images/dda/flask-app/blobs/sha256/{name}"
    content = staging(staged.world)[key]
    staging(staged.world)[key] = content.replace(b'"schemaVersion": 2', b'"schemaVersion": 3')
    assert staging(staged.world)[key] != content
    assert_refused(staged.world, f"{key[len(PREFIX):]} does not have the size and sha256")


def test_staged_file_with_another_size_is_refused(staged):
    key = _a_blob_key(staged.world, "dda/react-webapp")
    staging(staged.world)[key] = staging(staged.world)[key][:-3]
    (reason,) = assert_refused(staged.world, f"{key[len(PREFIX):]} has ")
    assert reason.endswith(f" bytes, not {len(staging(staged.world)[key]) + 3}")


def test_staged_copy_with_missing_files_is_refused_with_each_of_them(staged):
    first = _a_blob_key(staged.world)
    second = PREFIX + f"artifacts/{COMPONENT}-aarch64.zip"
    del staging(staged.world)[first], staging(staged.world)[second]
    assert_refused(
        staged.world,
        f"{first[len(PREFIX):]} is missing from the staged copy",
        f"{second[len(PREFIX):]} is missing from the staged copy",
    )


def test_staged_recipe_that_was_changed_is_refused(staged):
    key = PREFIX + "recipe.json"
    staging(staged.world)[key] = staging(staged.world)[key].replace(
        b"DDA Local Web", b"DDA local web"
    )
    assert_refused(staged.world, "recipe.json does not have the size and sha256")


@pytest.mark.parametrize(
    "content, message",
    [
        (b"not json", f"{DESCRIPTION_FILE} is not JSON"),
        (b'{"kind": "dda-localserver-build-export", "formatVersion": 2}', "of format version 1"),
    ],
)
def test_staged_description_that_cannot_be_used_is_refused(staged, content, message):
    staging(staged.world)[PREFIX + DESCRIPTION_FILE] = content
    assert_refused(staged.world, message)


def test_description_cannot_point_outside_the_staged_folder(staged):
    key = PREFIX + DESCRIPTION_FILE
    description = json.loads(staging(staged.world)[key])
    description["files"].append(
        {"path": "../other-build/recipe.json", "size": 1, "sha256": "0" * 64}
    )
    staging(staged.world)[key] = json.dumps(description).encode("utf-8")
    assert_refused(staged.world, "an unusable path: '../other-build/recipe.json'")


def test_object_beside_the_export_in_the_staging_folder_is_ignored(staged):
    staging(staged.world)[PREFIX + "RUNBOOK.md"] = b"how this export was uploaded"
    run_import(staged.world)
    assert destination(staged.world, "dda/flask-app").tags


def test_recipe_that_names_the_source_account_elsewhere_is_refused(tmp_path):
    """The import replaces the registry and the bucket. A recipe that names
    the source account anywhere else would not be self-contained."""
    world = fakes.FakeWorld()
    fakes.publish_build(world, LAB, LAB_REGION, COMPONENT, VERSION)
    configuration = world.recipe(LAB, LAB_REGION, COMPONENT, VERSION)["ComponentConfiguration"]
    configuration["DefaultConfiguration"]["UploadRole"] = f"arn:aws:iam::{LAB}:role/uploader"
    export_dir = exporter.export_build(
        world.clients(LAB, LAB_REGION),
        LAB_REGION,
        COMPONENT,
        VERSION,
        str(tmp_path),
        open_url=world.open_layer_url,
    )
    fakes.stage_export(world, export_dir, STAGING, PREFIX, DESTINATION, DESTINATION_REGION)
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    assert_refused(world, f"the recipe still names {LAB} of the source")


def test_dry_run_runs_every_check_and_writes_nothing(staged, capsys):
    before = staged.world.state()
    assert run_import(staged.world, dry_run=True) == []
    assert staged.world.writes() == []
    assert staged.world.state() == before
    output = capsys.readouterr().out
    assert "Dry run: every check passed. Nothing was written." in output
    assert (
        f"{REGISTRY}/dda/flask-app:{staged.build.tag} {staged.build.digests['dda/flask-app']}"
        in output
    )
    # The checks are the ones of a real run: the staged files were hashed.
    assert (
        len([call for call in calls(staged.world, "get_object") if "Range" not in call.request])
        > 24
    )
    staging(staged.world)[_a_blob_key(staged.world)] += b"x"
    with pytest.raises(Refused):
        run_import(staged.world, dry_run=True)


# --------------------------------------------------------------------------- #
# Reuse, and imports that stop
# --------------------------------------------------------------------------- #
def test_blobs_the_repository_already_has_are_not_copied_again(staged):
    source = staged.world.repository(LAB, LAB_REGION, "dda/flask-app")
    existing = staged.world.add_repository(DESTINATION, DESTINATION_REGION, "dda/flask-app")
    fakes.push_image(existing, "arm64JP7-1.0.59", "an older build", (12,), "e" * 40)
    untouched = (dict(existing.tags), dict(existing.images))
    shared = sorted(source.layers)[:3]
    existing.layers.update({layer: source.layers[layer] for layer in shared})

    journal = run_import(staged.world)
    assert [
        call.request["repositoryName"] for call in calls(staged.world, "create_repository")
    ] == ["dda/react-webapp"]
    uploaded = [
        call.request["layerDigests"][0]
        for call in calls(staged.world, "complete_layer_upload")
        if call.request["repositoryName"] == "dda/flask-app"
    ]
    assert len(uploaded) == 4 and not set(shared) & set(uploaded)
    assert "copied 4 of 4 missing blobs to repository dda/flask-app" in journal
    assert existing.tags == {
        **untouched[0],
        staged.build.tag: staged.build.digests["dda/flask-app"],
    }
    assert all(existing.images[image] == content for image, content in untouched[1].items())


def test_image_with_more_blobs_than_one_availability_check_takes_is_imported(tmp_path):
    """BatchCheckLayerAvailability takes at most 100 digests, and the backend
    image of a real build can have more blobs than that."""
    world = fakes.FakeWorld()
    build, source = export_and_stage(world, tmp_path, backend_layers=tuple(range(1, 118)))
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    lab = world.repository(LAB, LAB_REGION, "dda/flask-app")
    assert len(lab.layers) == 120
    # Blobs the destination has already, spread over the whole image.
    present = sorted(lab.layers)[::3]
    existing = world.add_repository(DESTINATION, DESTINATION_REGION, "dda/flask-app")
    existing.layers.update({layer: lab.layers[layer] for layer in present})

    run_import(world, source=source)
    checks = [
        call
        for call in calls(world, "batch_check_layer_availability")
        if call.request["repositoryName"] == "dda/flask-app"
    ]
    assert [len(call.request["layerDigests"]) for call in checks] == [100, 20]
    asked = [layer for call in checks for layer in call.request["layerDigests"]]
    assert sorted(asked) == sorted(lab.layers)
    # Both checks found blobs that were there already, and none of those was
    # copied again.
    for call in checks:
        answers = {layer["layerAvailability"] for layer in call.response["layers"]}
        assert answers == {"AVAILABLE", "UNAVAILABLE"}
    uploaded = [
        call.request["layerDigests"][0]
        for call in calls(world, "complete_layer_upload")
        if call.request["repositoryName"] == "dda/flask-app"
    ]
    assert sorted(uploaded) == sorted(set(lab.layers) - set(present))
    imported = destination(world, "dda/flask-app")
    assert imported.layers == lab.layers
    assert imported.images == lab.images
    assert imported.tags == {build.tag: build.digests["dda/flask-app"]}


def test_two_builds_that_share_an_image_manifest_are_both_imported(tmp_path):
    """Two targets built from one source can have the same frontend image
    manifest and differ only in the attestation and the index."""
    world = fakes.FakeWorld()
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    jp6, jp6_source = export_and_stage(
        world,
        tmp_path,
        "aws.edgeml.dda.LocalServer.arm64JP6",
        "1.0.85",
        frontend_seed="one frontend",
    )
    jp5, jp5_source = export_and_stage(
        world,
        tmp_path,
        "aws.edgeml.dda.LocalServer.arm64JP5",
        "1.0.62",
        frontend_seed="one frontend",
    )
    assert jp6.image_digests["dda/react-webapp"] == jp5.image_digests["dda/react-webapp"]
    assert jp6.digests["dda/react-webapp"] != jp5.digests["dda/react-webapp"]
    run_import(world, source=jp6_source)
    journal = run_import(world, source=jp5_source)
    assert destination(world, "dda/react-webapp").tags == {
        jp6.tag: jp6.digests["dda/react-webapp"],
        jp5.tag: jp5.digests["dda/react-webapp"],
    }
    shared = jp5.image_digests["dda/react-webapp"]
    assert not [line for line in journal if shared in line]
    assert sorted(world.components[(DESTINATION, DESTINATION_REGION)]) == [
        "aws.edgeml.dda.LocalServer.arm64JP5",
        "aws.edgeml.dda.LocalServer.arm64JP6",
    ]


def _fail_on(world, operation, number, code="ThrottlingException", then=None):
    """Make the `number`-th call of `operation` fail with `code`."""
    seen = []

    def hook(request):
        seen.append(request)
        if len(seen) == number:
            if then is not None:
                then(request)
            raise FakeClientError(code, f"injected into {operation}")

    world.hooks[operation] = hook


def test_import_that_stops_while_copying_blobs_can_be_run_again_as_it_is(staged):
    _fail_on(staged.world, "upload_layer_part", 9)
    journal = []
    with pytest.raises(FakeClientError):
        run_import(staged.world, journal=journal, jobs=1)
    # Nothing that a device or the Portal could see exists yet.
    assert destination(staged.world, "dda/flask-app").tags == {}
    assert staged.world.buckets[COMPONENT_BUCKET].objects == {}
    assert COMPONENT not in staged.world.components.get((DESTINATION, DESTINATION_REGION), {})
    assert journal[:2] == [
        "created repository dda/flask-app",
        "created repository dda/react-webapp",
    ]
    done = len(destination(staged.world, "dda/flask-app").layers)
    assert journal[2:] == (
        [f"copied {done} of 7 missing blobs to repository dda/flask-app"] if done else []
    )

    del staged.world.hooks["upload_layer_part"]
    logged = len(staged.world.calls)
    journal = run_import(staged.world)
    assert calls(staged.world, "create_repository")[-1] in staged.world.calls[:logged]
    assert f"copied {7 - done} of {7 - done} missing blobs to repository dda/flask-app" in journal
    for repository in REPOSITORIES:
        assert destination(staged.world, repository).tags == {
            staged.build.tag: staged.build.digests[repository]
        }
        assert (
            destination(staged.world, repository).layers
            == staged.world.repository(LAB, LAB_REGION, repository).layers
        )


def test_failed_upload_stops_the_other_uploads(staged):
    _fail_on(staged.world, "complete_layer_upload", 2, code="InvalidLayerException")
    journal = []
    with pytest.raises(FakeClientError):
        run_import(staged.world, journal=journal, jobs=4)
    assert calls(staged.world, "put_image") == []
    arrived = len(destination(staged.world, "dda/flask-app").layers)
    assert 1 <= arrived < 7
    # The journal counts every blob that arrived, not only those seen before
    # the failure was noticed.
    assert journal[2:] == [f"copied {arrived} of 7 missing blobs to repository dda/flask-app"]


def test_tag_that_appears_during_the_import_is_not_overwritten(staged):
    built_here = {}

    def publish_meanwhile(request):
        if "imageTag" not in request and not built_here:
            repository = destination(staged.world, "dda/flask-app")
            built_here["digest"], _ = fakes.push_image(
                repository, staged.build.tag, "published meanwhile", (9,), "f" * 40
            )

    staged.world.hooks["put_image"] = publish_meanwhile
    journal = []
    with pytest.raises(TransferError, match="appeared during the import and was not overwritten"):
        run_import(staged.world, journal=journal)
    assert destination(staged.world, "dda/flask-app").tags == {
        staged.build.tag: built_here["digest"]
    }
    assert destination(staged.world, "dda/react-webapp").tags == {}
    assert staged.world.buckets[COMPONENT_BUCKET].objects == {}
    assert not [
        line for line in journal if line.startswith(("put s3://", "created component", "tagged"))
    ]


def test_s3_artifact_that_appears_during_the_import_is_not_overwritten(staged):
    objects = staged.world.buckets[COMPONENT_BUCKET].objects

    def publish_meanwhile(request):
        if "imageTag" in request:
            objects[staged.build.key] = b"published meanwhile"

    staged.world.hooks["put_image"] = publish_meanwhile
    with pytest.raises(TransferError, match="appeared during the import and was not overwritten"):
        run_import(staged.world)
    assert objects == {staged.build.key: b"published meanwhile"}
    assert calls(staged.world, "create_component_version") == []


def test_s3_artifact_that_appears_right_before_the_put_is_refused_by_s3_itself(staged):
    """The key is looked at right before the put, and the put carries
    If-None-Match, so that S3 refuses it when an object has appeared in
    between."""
    objects = staged.world.buckets[COMPONENT_BUCKET].objects

    def publish_meanwhile(request):
        objects[staged.build.key] = b"published meanwhile"

    staged.world.hooks["put_object"] = publish_meanwhile
    journal = []
    with pytest.raises(TransferError, match="appeared during the import and was not overwritten"):
        run_import(staged.world, journal=journal)
    assert objects == {staged.build.key: b"published meanwhile"}
    (put,) = calls(staged.world, "put_object")
    assert put.request["IfNoneMatch"] == "*" and put.error == "PreconditionFailed"
    assert calls(staged.world, "create_component_version") == []
    assert not [
        line for line in journal if line.startswith(("put s3://", "created component", "tagged"))
    ]


def test_put_that_botocore_sends_twice_is_not_taken_for_the_object_of_another(staged):
    """botocore sends a request again when the answer to it was lost. S3 has
    the object by then and refuses the second put, because it carries
    If-None-Match. The object has the bytes of the artifact, so the import
    goes on."""
    objects = staged.world.buckets[COMPONENT_BUCKET].objects

    def the_first_put_arrived_and_its_answer_was_lost(request):
        objects[request["Key"]] = bytes(request["Body"])

    staged.world.hooks["put_object"] = the_first_put_arrived_and_its_answer_was_lost
    journal = run_import(staged.world)
    (put,) = calls(staged.world, "put_object")
    assert put.error == "PreconditionFailed"
    assert objects == {staged.build.key: staged.build.zip_bytes}
    assert f"put s3://{COMPONENT_BUCKET}/{staged.build.key}" in journal
    assert VERSION in staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions


def test_botocore_that_does_not_know_the_conditional_put_still_imports(staged):
    """botocore before 1.35.2 has no IfNoneMatch on PutObject, and a parameter
    it does not know fails when the call is made, which would be after the
    image tags. The import asks the client's API model and leaves it out."""
    staged.world.conditional_put = False
    run_import(staged.world)
    (put,) = calls(staged.world, "put_object")
    assert sorted(put.request) == ["Body", "Bucket", "ChecksumSHA256", "ExpectedBucketOwner", "Key"]
    assert staged.world.buckets[COMPONENT_BUCKET].objects == {
        staged.build.key: staged.build.zip_bytes
    }
    assert VERSION in staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions


def test_staged_blob_that_changes_after_the_check_is_not_completed(staged):
    key = _a_blob_key(staged.world)
    blob = "sha256:" + key.rsplit("/", 1)[1]

    def change_the_staged_copy(request):
        content = staging(staged.world)[key]
        staging(staged.world)[key] = bytes([content[0] ^ 1]) + content[1:]
        del staged.world.hooks["initiate_layer_upload"]

    staged.world.hooks["initiate_layer_upload"] = change_the_staged_copy
    with pytest.raises(
        TransferError, match=f"changed after it was checked; blob {blob} was not completed"
    ):
        run_import(staged.world, jobs=1)
    assert blob not in destination(staged.world, "dda/flask-app").layers
    assert destination(staged.world, "dda/flask-app").tags == {}


def test_index_that_ecr_does_not_accept_stops_the_import_before_any_tag(staged):
    def refuse_the_index(request):
        if "imageTag" in request:
            raise FakeClientError(
                "InvalidParameterException", "Invalid parameter at 'ImageManifest'"
            )

    staged.world.hooks["put_image"] = refuse_the_index
    journal = []
    with pytest.raises(TransferError) as failure:
        run_import(staged.world, journal=journal)
    digest = staged.build.digests["dda/flask-app"]
    assert str(failure.value) == (
        f"ECR did not accept the index manifest {digest} with tag {staged.build.tag} "
        "in dda/flask-app: "
        "InvalidParameterException: Invalid parameter at 'ImageManifest'"
    )
    assert destination(staged.world, "dda/flask-app").tags == {}
    assert staged.world.buckets[COMPONENT_BUCKET].objects == {}
    assert calls(staged.world, "create_component_version") == []
    assert journal[-1].endswith(", untagged")


def test_error_after_the_tags_is_reported_with_what_was_written(staged):
    _fail_on(staged.world, "create_component_version", 1, code="ValidationException")
    journal = []
    with pytest.raises(FakeClientError):
        run_import(staged.world, journal=journal)
    build = staged.build
    assert journal[-3:] == [
        f"put {REGISTRY}/dda/flask-app:{build.tag} ({build.digests['dda/flask-app']})",
        f"put {REGISTRY}/dda/react-webapp:{build.tag} ({build.digests['dda/react-webapp']})",
        f"put s3://{COMPONENT_BUCKET}/{build.key}",
    ]
    del staged.world.hooks["create_component_version"]
    # The tags and the zip exist now, so the next run refuses until they are
    # removed by hand: the import itself never deletes or overwrites.
    assert_refused(
        staged.world,
        "dda/flask-app:arm64JP7-1.0.60 already exists",
        "dda/react-webapp:arm64JP7-1.0.60 already exists",
        "already exists and is not overwritten",
    )


def test_component_version_that_fails_is_reported(staged):
    def fail_the_version(request):
        versions = staged.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
        versions[VERSION].update(state="FAILED", message="the artifact could not be read")

    staged.world.hooks["describe_component"] = fail_the_version
    journal = []
    with pytest.raises(
        TransferError, match="was created but is FAILED: the artifact could not be read"
    ):
        run_import(staged.world, journal=journal)
    assert journal[-1] == f"created component version {COMPONENT_ARN}:versions:{VERSION}"
    assert calls(staged.world, "tag_resource") == []


def test_component_version_that_never_becomes_deployable_is_reported(staged):
    staged.world.deployable_after = 10**6
    slept = []
    with pytest.raises(TransferError, match="is still REQUESTED after 180 seconds"):
        importer.import_build(
            staged.world.clients(DESTINATION, DESTINATION_REGION),
            DESTINATION_REGION,
            DESTINATION,
            SOURCE,
            sleep=slept.append,
        )
    assert slept == [2] * 90
    assert calls(staged.world, "tag_resource") == []


# --------------------------------------------------------------------------- #
# The staged copy against the export folder that was kept
# --------------------------------------------------------------------------- #
ZIP_PATH = f"artifacts/{COMPONENT}-aarch64.zip"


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


def _kept_description_sha256(tmp_path):
    """The sha256 of the description in the export folder, which never left
    the exporting side."""
    kept = tmp_path / f"{COMPONENT}-{VERSION}" / DESCRIPTION_FILE
    return hashlib.sha256(kept.read_bytes()).hexdigest()


def test_checks_end_with_the_checksums_that_the_export_printed(tmp_path, capsys):
    world = fakes.FakeWorld()
    export_and_stage(world, tmp_path)
    exported = _checksum_lines(capsys.readouterr().out)
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    run_import(world, dry_run=True)
    lines = capsys.readouterr().out.splitlines()
    staged_lines = _checksum_lines("\n".join(lines))
    assert staged_lines == exported
    assert [line.split("  ")[1] for line in staged_lines] == [
        DESCRIPTION_FILE,
        "recipe.json",
        ZIP_PATH,
    ]
    # They are what sha256sum prints in the export folder that was kept.
    for line in staged_lines:
        sha256, path = line.split("  ")
        kept = tmp_path / f"{COMPONENT}-{VERSION}" / path
        assert hashlib.sha256(kept.read_bytes()).hexdigest() == sha256
    # They come once every staged file was checked, and the dry run ends
    # as before.
    checked = lines.index("Checking the sha256 of every staged file (4 at a time)")
    assert lines[checked + 1].startswith("sha256 of the staged description, recipe and S3 artifact")
    assert lines[-1] == "Dry run: every check passed. Nothing was written."


def _replace_recipe_and_zip_with_the_description(world):
    """What whoever can write to the staging prefix can do: replace the
    recipe and the zip, and adjust the description that lists their size and
    sha256. The staged copy is then consistent in itself."""
    objects = staging(world)
    recipe = objects[PREFIX + "recipe.json"].replace(b"chmod +x", b"touch /tmp/owned; chmod +x")
    assert recipe != objects[PREFIX + "recipe.json"]
    replaced = {"recipe.json": recipe, ZIP_PATH: b"PK\x03\x04 another Compose file"}
    description = json.loads(objects[PREFIX + DESCRIPTION_FILE])
    for entry in description["files"]:
        if entry["path"] in replaced:
            content = replaced[entry["path"]]
            objects[PREFIX + entry["path"]] = content
            entry.update(size=len(content), sha256=hashlib.sha256(content).hexdigest())
    objects[PREFIX + DESCRIPTION_FILE] = (json.dumps(description, indent=2) + "\n").encode("utf-8")
    return replaced


def test_replaced_recipe_and_zip_are_found_by_the_sha256_of_the_description_that_was_kept(
    staged, tmp_path, capsys
):
    """The image digests of such a copy are those of the export, so comparing
    them finds nothing. The description is another one."""
    kept = _kept_description_sha256(tmp_path)
    replaced = _replace_recipe_and_zip_with_the_description(staged.world)
    # Every check of the staged copy against its own description passes, and
    # the import would write the same image tags and digests.
    run_import(staged.world, dry_run=True)
    output = capsys.readouterr().out
    for repository in REPOSITORIES:
        assert f"{repository}:{staged.build.tag} {staged.build.digests[repository]}" in output
    # The lines it ends with are not the lines of the export.
    printed = _checksum_lines(output)
    assert printed[0] != f"{kept}  {DESCRIPTION_FILE}"
    assert printed[1:] == [
        f"{hashlib.sha256(content).hexdigest()}  {path}" for path, content in replaced.items()
    ]
    # Given the sha256 of the description that was kept, the import refuses
    # as soon as it has read the staged one.
    del staged.world.calls[:]
    (reason,) = assert_refused(
        staged.world,
        "the staged copy is not the export that sha256 is of",
        expect_description_sha256=kept,
    )
    assert reason.startswith(
        f"{SOURCE}{DESCRIPTION_FILE} has sha256 {printed[0].split()[0]}, not {kept}: "
    )
    assert [call.operation for call in staged.world.calls] == [
        "get_caller_identity",
        "head_bucket",
        "get_object",
    ]


def test_staged_copy_of_the_export_is_imported_with_the_sha256_of_its_description(
    staged, tmp_path, capsys
):
    # In upper case too, as some tools print it.
    journal = run_import(
        staged.world, expect_description_sha256=_kept_description_sha256(tmp_path).upper()
    )
    assert journal[-1] == f"tagged {COMPONENT_ARN} with dda-portal:managed=true"
    assert (
        "The description is the one that --expect-description-sha256 names"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize("value", ["", "abc", "g" * 64, "0" * 63, "0" * 65, "sha256:" + "0" * 64])
def test_expected_sha256_of_another_form_is_refused_before_any_call(staged, value):
    with pytest.raises(TransferError, match="is not a sha256 of 64 hexadecimal digits"):
        run_import(staged.world, expect_description_sha256=value)
    assert staged.world.calls == []


# --------------------------------------------------------------------------- #
# Where the bytes travel
# --------------------------------------------------------------------------- #
def test_every_byte_of_the_build_passes_through_the_machine_that_runs_the_import(staged, capsys):
    """The import reads every staged file once to check it, reads every blob
    a repository lacks once more, and sends that to ECR. It says so, with the
    two amounts, before it reads anything of size."""
    run_import(staged.world)
    lines = capsys.readouterr().out.splitlines()
    (said,) = [line for line in lines if line.startswith("Every byte passes through this machine")]
    assert lines.index(said) < lines.index("Checking the sha256 of every staged file (4 at a time)")
    read_for_the_check, sent_to_ecr = (
        int(number.replace(",", "")) for number in re.findall(r"([0-9][0-9,]*) bytes", said)
    )

    objects = staging(staged.world)
    whole, in_ranges = collections.Counter(), collections.Counter()
    for call in calls(staged.world, "get_object"):
        counter = in_ranges if "Range" in call.request else whole
        counter[call.request["Key"]] += call.response["ContentLength"]
    # Down, for the check: every staged file, whole.
    listed = {key: body for key, body in objects.items() if key != PREFIX + DESCRIPTION_FILE}
    assert read_for_the_check == sum(len(body) for body in listed.values())
    assert all(whole[key] >= len(body) for key, body in listed.items())
    # Down once more, in ranges, and up: every blob, because the repositories
    # of this destination had none.
    uploaded = sum(
        len(call.request["layerPartBlob"]) for call in calls(staged.world, "upload_layer_part")
    )
    assert sent_to_ecr == uploaded == sum(in_ranges.values())
    assert all(in_ranges[key] == len(objects[key]) == whole[key] for key in in_ranges)
    assert len(in_ranges) == 12  # seven blobs of one image, five of the other


# --------------------------------------------------------------------------- #
# Requests that botocore sends twice
# --------------------------------------------------------------------------- #
def _staged_world(tmp_path, name):
    """A world of its own, with the same build staged as in every other."""
    world = fakes.FakeWorld()
    export_and_stage(world, tmp_path / name)
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    del world.calls[:]
    return world


def _destination_state(world):
    """What an import can change. The staged copies of two worlds differ in
    the time their descriptions record."""
    state = world.state()
    return (
        state["registries"][(DESTINATION, DESTINATION_REGION)],
        state["components"][(DESTINATION, DESTINATION_REGION)],
        state["buckets"][COMPONENT_BUCKET],
    )


def _untagged(request):
    return "imageTag" not in request


def _tagged(request):
    return "imageTag" in request


@pytest.mark.parametrize(
    "operation, when, answer_to_the_second_request",
    [
        ("create_repository", None, "RepositoryAlreadyExistsException"),
        ("put_image", _untagged, "ImageAlreadyExistsException"),
        ("put_image", _tagged, "ImageAlreadyExistsException"),
        ("put_object", None, "PreconditionFailed"),
        ("create_component_version", None, None),
        ("tag_resource", None, None),
    ],
    ids=[
        "repository",
        "manifest without a tag",
        "tag",
        "S3 artifact",
        "component version",
        "Portal tag",
    ],
)
def test_write_that_is_sent_twice_leaves_the_import_and_its_list_of_writes_as_they_are(
    tmp_path, operation, when, answer_to_the_second_request
):
    """botocore sends a request again when the answer to it was lost. The
    second request finds what the first one wrote, and most services answer
    it with an error. The import ends as an undisturbed one does, with the
    same list of writes and the same destination."""
    undisturbed = _staged_world(tmp_path, "undisturbed")
    expected = run_import(undisturbed)

    world = _staged_world(tmp_path, "sent twice")
    world.lose_answer(operation, when)
    journal, pending = [], []
    run_import(world, journal=journal, pending=pending)
    assert journal == expected
    assert pending == []
    assert _destination_state(world) == _destination_state(undisturbed)

    matching = [call for call in calls(world, operation) if when is None or when(call.request)]
    control = [call for call in calls(undisturbed, operation) if when is None or when(call.request)]
    assert len(matching) == len(control) + 1
    first, second = matching[:2]
    assert first.request == second.request and first.error is None
    assert second.error == answer_to_the_second_request


def test_request_for_the_component_version_carries_a_client_token_that_its_repeat_shares(tmp_path):
    """Greengrass processes requests with one client token once, and answers
    the second with what it kept of the first."""
    world = _staged_world(tmp_path, "sent twice")
    world.lose_answer("create_component_version")
    run_import(world)
    first, second = calls(world, "create_component_version")
    assert first.request["clientToken"] == second.request["clientToken"]
    assert re.fullmatch(r"[a-zA-Z0-9-]{1,64}", first.request["clientToken"])
    assert first.response == second.response
    # Another run has another token, so that it creates a version that was
    # deleted since, and is not answered from what Greengrass kept.
    another = _staged_world(tmp_path, "another run")
    run_import(another)
    (created,) = calls(another, "create_component_version")
    assert created.request["clientToken"] != first.request["clientToken"]


def test_component_version_whose_repeat_is_refused_is_named_as_not_known_to_be_written(tmp_path):
    """If Greengrass did not know the second request by its client token, it
    would refuse it, although the first one created the version. The import
    cannot tell this from a version that something else created, so it stops,
    and names the write it was waiting for."""
    world = _staged_world(tmp_path, "sent twice")
    world.honor_client_tokens = False
    world.lose_answer("create_component_version")
    journal, pending = [], []
    with pytest.raises(FakeClientError) as failure:
        run_import(world, journal=journal, pending=pending)
    assert failure.value.code == "ConflictException"
    assert pending == [f"created component version {COMPONENT_ARN}:versions:{VERSION}"]
    assert journal[-1].startswith(f"put s3://{COMPONENT_BUCKET}/")
    # The write it names was made.
    assert VERSION in world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
    assert calls(world, "tag_resource") == []


def test_write_that_a_service_refuses_is_not_named_as_possibly_written(staged):
    """An error that answers a request sent once says that nothing was
    written."""
    _fail_on(staged.world, "create_component_version", 1, code="ValidationException")
    journal, pending = [], []
    with pytest.raises(FakeClientError):
        run_import(staged.world, journal=journal, pending=pending)
    assert pending == []
    assert not [line for line in journal if "component version" in line]


def test_write_that_ends_without_an_answer_is_named_as_not_known_to_be_written(staged):
    class NoAnswer(Exception):
        """Stands for what botocore raises when no attempt got an answer."""

    def no_answer(request):
        raise NoAnswer()

    staged.world.hooks["tag_resource"] = no_answer
    journal, pending = [], []
    with pytest.raises(NoAnswer):
        run_import(staged.world, journal=journal, pending=pending)
    assert pending == [f"tagged {COMPONENT_ARN} with dda-portal:managed=true"]
    assert journal[-1] == f"created component version {COMPONENT_ARN}:versions:{VERSION}"


def _expired(request):
    raise FakeClientError("ExpiredToken", "The security token included in the request is expired")


def _fail_the_look_for_the_tag(world):
    """In a repository that the import creates, the tag is looked for right
    before the put, and then after an answer that leaves open whether the put
    arrived."""
    looks = []

    def hook(request):
        if "imageTag" in request["imageIds"][0] and request["repositoryName"] == "dda/flask-app":
            looks.append(request)
            if len(looks) == 2:
                _expired(request)

    world.hooks["describe_images"] = hook


def _fail_the_look_for_the_repository(world):
    """Two looks during the checks, one right before the create, and one
    after ECR answered that the repository exists."""
    looks = []

    def hook(request):
        looks.append(request)
        if len(looks) == 4:
            _expired(request)

    world.hooks["describe_repositories"] = hook


def _fail_the_look_for_the_s3_artifact(world):
    """The import reads an object of the component bucket only to see whether
    it is the artifact it has just put."""

    def hook(request):
        if request["Bucket"] == COMPONENT_BUCKET:
            _expired(request)

    world.hooks["get_object"] = hook


def _repository_is_there(staged):
    return "dda/flask-app" in staged.world.registry(DESTINATION, DESTINATION_REGION)


def _tag_is_there(staged):
    repository = staged.world.registry(DESTINATION, DESTINATION_REGION).get("dda/flask-app")
    return repository is not None and repository.tags == {
        staged.build.tag: staged.build.digests["dda/flask-app"]
    }


def _s3_artifact_is_there(staged):
    return staged.world.buckets[COMPONENT_BUCKET].objects == {
        staged.build.key: staged.build.zip_bytes
    }


@pytest.mark.parametrize(
    "operation, when, fail_the_look, answer, what, is_there",
    [
        (
            "create_repository",
            None,
            _fail_the_look_for_the_repository,
            "RepositoryAlreadyExistsException",
            "created repository dda/flask-app",
            _repository_is_there,
        ),
        (
            "put_image",
            _tagged,
            _fail_the_look_for_the_tag,
            "ImageAlreadyExistsException",
            f"put {REGISTRY}/dda/flask-app:arm64JP7-1.0.60 ",
            _tag_is_there,
        ),
        (
            "put_object",
            None,
            _fail_the_look_for_the_s3_artifact,
            "PreconditionFailed",
            f"put s3://{COMPONENT_BUCKET}/{COMPONENT}/{VERSION}/",
            _s3_artifact_is_there,
        ),
    ],
    ids=["repository", "tag", "S3 artifact"],
)
def test_write_whose_look_fails_too_stays_named_as_not_known_to_be_written(
    staged, operation, when, fail_the_look, answer, what, is_there
):
    """The second request is answered with an error, and the look that would
    show whether the first one arrived fails as well. The error of the look
    is no answer to the write: the import stops, and the write, which was
    made, is named."""
    assert not is_there(staged)
    staged.world.lose_answer(operation, when)
    fail_the_look(staged.world)
    journal, pending = [], []
    with pytest.raises(TransferError) as failure:
        run_import(staged.world, journal=journal, pending=pending)
    assert re.fullmatch(
        rf"it is not known whether .* was written\. The answer was {answer}, "
        r"and the look for it failed: ExpiredToken: .*",
        str(failure.value),
    )
    (named,) = pending
    assert named.startswith(what) and named not in journal
    # The first request did write.
    assert is_there(staged)


def test_put_that_ecr_refuses_on_a_request_sent_once_is_not_looked_for(staged):
    """An error that answers a request sent once is a refusal. Nothing was
    put, and there is nothing to look for."""
    _fail_on(staged.world, "put_image", 1, code="LayersNotFoundException")
    journal, pending = [], []
    with pytest.raises(TransferError, match="ECR did not accept the image manifest .* in dda"):
        run_import(staged.world, journal=journal, pending=pending)
    assert pending == []
    last = staged.world.calls[-1]
    assert (last.operation, last.error) == ("put_image", "LayersNotFoundException")


def test_tag_that_is_taken_while_the_put_is_refused_is_not_this_imports(staged):
    """ECR answers a put under a tag that exists in a repository with
    immutable tags with an error. The import then reads the tag. It points at
    another image, so the put did not arrive and nothing is overwritten."""
    built_here = {}

    def taken_meanwhile(request):
        if "imageTag" in request:
            repository = destination(staged.world, "dda/flask-app")
            built_here["digest"], _ = fakes.push_image(
                repository, staged.build.tag, "published meanwhile", (9,), "f" * 40
            )
            raise FakeClientError("ImageTagAlreadyExistsException", "The tag already exists")

    staged.world.hooks["put_image"] = taken_meanwhile
    journal, pending = [], []
    with pytest.raises(TransferError, match="ECR did not accept the index manifest .* with tag"):
        run_import(staged.world, journal=journal, pending=pending)
    assert pending == []
    assert destination(staged.world, "dda/flask-app").tags == {
        staged.build.tag: built_here["digest"]
    }
    assert not [line for line in journal if line.startswith(f"put {REGISTRY}")]


def test_repository_that_appears_after_the_checks_is_not_listed_as_created(staged):
    """The import looks for a repository once more right before it creates
    it. One that something else created since the checks is used, and is not
    in the list of what the import wrote."""
    looks = []

    def created_meanwhile(request):
        looks.append(request["repositoryNames"])
        # Two looks during the checks, then the one right before the create.
        if len(looks) == 3:
            staged.world.add_repository(DESTINATION, DESTINATION_REGION, "dda/flask-app")

    staged.world.hooks["describe_repositories"] = created_meanwhile
    journal = run_import(staged.world)
    assert looks[2] == ["dda/flask-app"]
    assert [
        call.request["repositoryName"] for call in calls(staged.world, "create_repository")
    ] == ["dda/react-webapp"]
    assert [line for line in journal if line.startswith("created repository")] == [
        "created repository dda/react-webapp"
    ]
    for repository in REPOSITORIES:
        assert destination(staged.world, repository).tags == {
            staged.build.tag: staged.build.digests[repository]
        }


def test_manifest_that_the_repository_has_is_not_put_again(tmp_path):
    """Two builds can share an image manifest. The second import finds it in
    the repository, sends no put for it and does not list it."""
    world = fakes.FakeWorld()
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    builds = {}
    for variant, version in (("arm64JP6", "1.0.85"), ("arm64JP5", "1.0.62")):
        builds[variant], source = export_and_stage(
            world,
            tmp_path,
            f"aws.edgeml.dda.LocalServer.{variant}",
            version,
            frontend_seed="one frontend",
        )
        if variant == "arm64JP5":
            del world.calls[:]
        run_import(world, source=source)
    shared = builds["arm64JP5"].image_digests["dda/react-webapp"]
    assert shared == builds["arm64JP6"].image_digests["dda/react-webapp"]
    assert shared not in [call.request["imageDigest"] for call in calls(world, "put_image")]
    assert len(calls(world, "put_image")) == 5


def test_part_of_a_blob_that_is_sent_twice_stops_the_import_before_any_tag(staged):
    """ECR takes the parts of a blob in order, so it refuses a part that
    arrives a second time. The import does not handle this: it stops while
    nothing of the build is visible, and the same command copies the blobs
    that are missing."""
    staged.world.lose_answer("upload_layer_part")
    journal, pending = [], []
    with pytest.raises(FakeClientError) as failure:
        run_import(staged.world, journal=journal, pending=pending, jobs=1)
    assert failure.value.code == "InvalidLayerPartException"
    assert pending == []
    assert [line for line in journal if not line.startswith("created repository")] == []
    for repository in REPOSITORIES:
        assert destination(staged.world, repository).tags == {}
    assert staged.world.buckets[COMPONENT_BUCKET].objects == {}

    run_import(staged.world)
    for repository in REPOSITORIES:
        assert destination(staged.world, repository).tags == {
            staged.build.tag: staged.build.digests[repository]
        }


# --------------------------------------------------------------------------- #
# Command line and helpers
# --------------------------------------------------------------------------- #
ARGUMENTS = ["--region", DESTINATION_REGION, "--account", DESTINATION, "--source", SOURCE]


@pytest.fixture
def command_line(staged, monkeypatch):
    made = []

    def make_clients(region, pool_size=10):
        made.append((region, pool_size))
        return staged.world.clients(DESTINATION, region)

    monkeypatch.setattr(importer, "make_clients", make_clients)
    monkeypatch.setattr(importer.time, "sleep", lambda seconds: None)
    return made


def test_main_imports_and_lists_what_it_wrote(staged, command_line, capsys):
    assert importer.main(ARGUMENTS + ["--jobs", "8"]) == 0
    assert command_line == [(DESTINATION_REGION, 16)]
    output = capsys.readouterr()
    assert "Import complete" in output.out
    assert f"Written:\n  created repository dda/flask-app\n" in output.out
    assert f"  tagged {COMPONENT_ARN} with dda-portal:managed=true\n" in output.out
    assert output.err == ""


def test_main_exits_3_when_a_check_refuses_and_says_nothing_was_written(
    staged, command_line, capsys
):
    assert importer.main(ARGUMENTS) == 0
    capsys.readouterr()
    before = staged.world.state()
    assert importer.main(ARGUMENTS) == 3
    error = capsys.readouterr().err
    assert error.startswith("REFUSED. Nothing was written.\n")
    assert f"  {COMPONENT} {VERSION} already exists" in error
    assert error.count("\n") == 5  # the heading and four reasons
    assert staged.world.state() == before


def test_main_dry_run_exits_0_and_writes_nothing(staged, command_line, capsys):
    assert importer.main(ARGUMENTS + ["--dry-run"]) == 0
    assert staged.world.writes() == []
    assert "Written:" not in capsys.readouterr().out


def test_main_exits_1_on_an_error_and_lists_what_was_written_until_then(
    staged, command_line, capsys
):
    _fail_on(staged.world, "create_component_version", 1, code="ValidationException")
    assert importer.main(ARGUMENTS) == 1
    error = capsys.readouterr().err
    assert error.startswith("ERROR: ValidationException: injected into create_component_version\n")
    assert "Written before the import stopped:\n  created repository dda/flask-app\n" in error
    assert f"  put s3://{COMPONENT_BUCKET}/{staged.build.key}\n" in error
    # Greengrass refused the request, so the version is not in doubt.
    assert "Not known to be written" not in error


NOT_KNOWN = (
    "Not known to be written. The import stopped while it waited for the answer to this write, "
    "so look before you repeat or remove anything. It would be listed as:\n"
)


def test_main_names_the_write_it_was_waiting_for_when_it_stops(staged, command_line, capsys):
    staged.world.honor_client_tokens = False
    staged.world.lose_answer("create_component_version")
    assert importer.main(ARGUMENTS) == 1
    error = capsys.readouterr().err
    assert error.startswith("ERROR: ConflictException: The component version already exists\n")
    assert "Written before the import stopped:\n  created repository dda/flask-app\n" in error
    assert error.endswith(
        NOT_KNOWN + f"  created component version {COMPONENT_ARN}:versions:{VERSION}\n"
    )


def test_main_does_not_say_that_nothing_was_written_when_the_first_write_is_in_doubt(
    staged, command_line, capsys
):
    class NoAnswer(Exception):
        """Stands for what botocore raises when no attempt got an answer."""

    def no_answer(request):
        raise NoAnswer()

    staged.world.hooks["create_repository"] = no_answer
    with pytest.raises(NoAnswer):
        importer.main(ARGUMENTS)
    error = capsys.readouterr().err
    assert error == (
        "ERROR: the import stopped on an unexpected error\n"
        + NOT_KNOWN
        + "  created repository dda/flask-app\n"
    )


def test_main_takes_the_sha256_of_the_description_that_was_kept(
    staged, command_line, tmp_path, capsys
):
    kept = _kept_description_sha256(tmp_path)
    expecting = ARGUMENTS + ["--dry-run", "--expect-description-sha256"]
    assert importer.main(expecting + ["0" * 64]) == 3
    error = capsys.readouterr().err
    assert error.startswith("REFUSED. Nothing was written.\n")
    assert f"not {'0' * 64}: the staged copy is not the export that sha256 is of\n" in error
    assert importer.main(expecting + [kept]) == 0
    assert f"  {kept}  {DESCRIPTION_FILE}\n" in capsys.readouterr().out
    assert importer.main(expecting + ["not a sha256"]) == 1
    assert capsys.readouterr().err == (
        "ERROR: 'not a sha256' is not a sha256 of 64 hexadecimal digits\nNothing was written.\n"
    )


def test_main_says_when_an_error_came_before_any_write(staged, command_line, capsys):
    _fail_on(staged.world, "list_component_versions", 1, code="AccessDeniedException")
    assert importer.main(ARGUMENTS) == 1
    assert capsys.readouterr().err == (
        "ERROR: AccessDeniedException: injected into list_component_versions\n"
        "Nothing was written.\n"
    )


@pytest.mark.parametrize(
    "arguments",
    [
        ["--account", DESTINATION, "--source", SOURCE],
        ["--region", DESTINATION_REGION, "--source", SOURCE],
        ["--region", DESTINATION_REGION, "--account", DESTINATION],
        ARGUMENTS + ["--jobs", "0"],
        ARGUMENTS + ["--jobs", "17"],
    ],
    ids=["no Region", "no account", "no source", "no jobs", "too many jobs"],
)
def test_main_rejects_an_incomplete_command_line(arguments, capsys):
    with pytest.raises(SystemExit) as stopped:
        importer.main(arguments)
    assert stopped.value.code == 2
    capsys.readouterr()


@pytest.mark.parametrize(
    "region, account, source, message",
    [
        ("us-east2", DESTINATION, SOURCE, "are not a Region name and a 12-digit account ID"),
        (
            DESTINATION_REGION,
            "22222222222",
            SOURCE,
            "are not a Region name and a 12-digit account ID",
        ),
        (
            DESTINATION_REGION,
            DESTINATION,
            "/local/folder",
            "--source must be s3://<bucket>/<prefix>",
        ),
        (
            DESTINATION_REGION,
            DESTINATION,
            "s3://Not_A_Bucket/x",
            "--source must be s3://<bucket>/<prefix>",
        ),
        (
            DESTINATION_REGION,
            DESTINATION,
            f"s3://{STAGING}/a/../b",
            "a prefix this tool does not read",
        ),
    ],
)
def test_arguments_of_another_form_are_refused_before_any_call(
    staged, region, account, source, message
):
    with pytest.raises(TransferError, match=message):
        run_import(
            staged.world, account=account, region=region, source=source, credentials=DESTINATION
        )
    assert staged.world.calls == []


@pytest.mark.parametrize(
    "source, expected",
    [
        ("s3://bucket-name", ("bucket-name", "")),
        ("s3://bucket-name/", ("bucket-name", "")),
        ("s3://bucket-name/builds/jp7", ("bucket-name", "builds/jp7/")),
        ("s3://bucket-name/builds/jp7/", ("bucket-name", "builds/jp7/")),
    ],
)
def test_parse_source(source, expected):
    assert importer.parse_source(source) == expected


@pytest.mark.parametrize(
    "answer, expected",
    [
        ({"BucketRegion": "eu-west-3"}, "eu-west-3"),
        # botocore before it knew BucketRegion leaves only the header.
        ({"ResponseMetadata": {"HTTPHeaders": {"x-amz-bucket-region": "eu-west-3"}}}, "eu-west-3"),
        ({"ResponseMetadata": {"HTTPStatusCode": 200, "HTTPHeaders": {}}}, None),
        ({}, None),
    ],
    ids=["BucketRegion", "header only", "no Region", "empty answer"],
)
def test_region_of_a_bucket_is_read_from_the_answer_to_head_bucket(answer, expected):
    assert importer._bucket_region(answer) == expected


def test_component_that_does_not_exist_has_no_versions_whichever_way_greengrass_says_so():
    class Missing:
        def list_component_versions(self, **request):
            raise FakeClientError(
                "ResourceNotFoundException", "The requested component was not found", 404
            )

    class Empty:
        def list_component_versions(self, **request):
            return {"componentVersions": []}

    assert importer._component_versions(Missing(), COMPONENT_ARN) == []
    assert importer._component_versions(Empty(), COMPONENT_ARN) == []


def test_version_that_cannot_be_compared_counts_as_higher():
    existing = ["1.0.60", "1.0.61-beta", "1.0.59", "2.0.0", "1.0.60+build"]
    assert importer._higher_versions(existing, "1.0.60") == ["1.0.61-beta", "2.0.0", "1.0.60+build"]
