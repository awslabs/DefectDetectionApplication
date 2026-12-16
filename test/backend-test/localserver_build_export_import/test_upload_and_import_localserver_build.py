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
"""Tests of scripts/localserver-build-transfer/upload_and_import_localserver_build.py.

The script runs the upload, the dry run, the import and the checks of the
result as one command. Each test starts from a build published in one account
of the in-memory AWS of localserver_transfer_fakes.py and exported with the
export tool. The script then runs with clients of a second account, with the
import tool as it is. No AWS call is made. The tests cover:

* the whole run: what is staged, what is imported, what is compared, and the
  log of the import;
* that it asks for no device name, and what `--profile` does to exported
  access keys;
* credentials of another account, a sign-in that has run out before the run
  or during it, and a run that is started again;
* the staging bucket: its owner, its Region, Block Public Access, its policy;
* the upload: every request asserts the bucket owner, files that are staged
  already are not sent again, and a second run changes nothing;
* a staged copy that is not a copy of the export folder;
* each check of the result, against a destination that differs in one point;
* `--check-only`, which only reads.

Run from the repository root:

    python3 -m pytest --noconftest test/backend-test/localserver_build_export_import
"""
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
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
import upload_and_import_localserver_build as script  # noqa: E402
from localserver_build_transfer import DESCRIPTION_FILE  # noqa: E402
from localserver_transfer_fakes import (  # noqa: E402
    DESTINATION,
    DESTINATION_REGION,
    LAB,
    LAB_REGION,
    FakeClientError,
)

COMPONENT = "aws.edgeml.dda.LocalServer.arm64JP7"
VERSION = "1.0.60"
BUILD = f"{COMPONENT}-{VERSION}"
STAGING = "staging-of-the-destination"
KEY_PREFIX = f"localserver-builds/{BUILD}/"
SOURCE = f"s3://{STAGING}/localserver-builds/{BUILD}"
REGISTRY = f"{DESTINATION}.dkr.ecr.{DESTINATION_REGION}.amazonaws.com"
COMPONENT_BUCKET = f"dda-component-{DESTINATION_REGION}-{DESTINATION}"
COMPONENT_ARN = f"arn:aws:greengrass:{DESTINATION_REGION}:{DESTINATION}:components:{COMPONENT}"
REPOSITORIES = ["dda/flask-app", "dda/react-webapp"]
ZIP_PATH = f"artifacts/{COMPONENT}-aarch64.zip"
KEY_VARIABLES = ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"]


@pytest.fixture
def ready(tmp_path, monkeypatch):
    """A build exported to a folder, and a destination account that has a
    staging bucket and a component bucket. The script and the import get the
    clients of `credentials`, and what the environment held when they asked
    for them is kept."""
    world = fakes.FakeWorld()
    # The import waits two seconds between two looks at a new version.
    world.deployable_after = 1
    build = fakes.publish_build(world, LAB, LAB_REGION, COMPONENT, VERSION)
    export_dir = exporter.export_build(
        world.clients(LAB, LAB_REGION),
        LAB_REGION,
        COMPONENT,
        VERSION,
        str(tmp_path / "exports"),
        open_url=world.open_layer_url,
    )
    world.add_bucket(STAGING, DESTINATION, DESTINATION_REGION)
    world.add_bucket(COMPONENT_BUCKET, DESTINATION, DESTINATION_REGION)
    del world.calls[:]
    state = SimpleNamespace(
        world=world,
        build=build,
        export_dir=export_dir,
        credentials=DESTINATION,
        environ={},
        environments=[],
        work=tmp_path / "work",
    )

    def make_clients(region, pool_size=10):
        state.environments.append(dict(state.environ))
        return world.clients(state.credentials, region)

    monkeypatch.setattr(script, "make_clients", make_clients)
    monkeypatch.setattr(importer, "make_clients", make_clients)
    state.work.mkdir()
    monkeypatch.chdir(state.work)
    return state


def run(ready, *extra, check_only=False):
    arguments = ["--export-dir", ready.export_dir, "--region", DESTINATION_REGION]
    arguments += ["--account", DESTINATION]
    arguments += ["--check-only"] if check_only else ["--staging-bucket", STAGING]
    return script.main(arguments + list(extra), environ=ready.environ)


def exported_files(ready):
    found = {}
    for folder, _, names in os.walk(ready.export_dir):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as handle:
                found[os.path.relpath(path, ready.export_dir).replace(os.sep, "/")] = handle.read()
    return found


def staged(ready):
    return ready.world.buckets[STAGING].objects


def destination(ready, repository):
    return ready.world.repository(DESTINATION, DESTINATION_REGION, repository)


def calls(ready, operation):
    return [call for call in ready.world.calls if call.operation == operation]


def logs(ready):
    return sorted(ready.work.glob("import-*.log"))


def fail_on(ready, operation, number, code, message="injected"):
    """Make the `number`-th call of `operation` fail with `code`."""
    seen = []

    def hook(request):
        seen.append(request)
        if len(seen) == number:
            raise FakeClientError(code, message)

    ready.world.hooks[operation] = hook


# --------------------------------------------------------------------------- #
# The whole run
# --------------------------------------------------------------------------- #
def test_one_command_uploads_imports_and_checks(ready, capsys):
    assert run(ready) == 0
    output = capsys.readouterr()
    assert output.err == ""
    headings = [line for line in output.out.splitlines() if line.startswith("=== ")]
    assert headings == [
        "=== 1. Credentials",
        f"=== 2. Staging bucket {STAGING}",
        f"=== 3. Upload {BUILD} to {SOURCE}",
        "=== 4. Dry run of the import. It writes nothing.",
        "=== 5. Import",
        "=== 6. Check the result",
    ]
    assert f"\nDONE. {COMPONENT} {VERSION} is in account {DESTINATION}, " in output.out

    # The staged copy is the export folder, file by file.
    assert staged(ready) == {
        KEY_PREFIX + path: body for path, body in exported_files(ready).items()
    }
    # The destination holds the build.
    for repository in REPOSITORIES:
        assert destination(ready, repository).tags == {
            ready.build.tag: ready.build.digests[repository]
        }
    assert ready.world.buckets[COMPONENT_BUCKET].objects == {ready.build.key: ready.build.zip_bytes}
    component = ready.world.component(DESTINATION, DESTINATION_REGION, COMPONENT)
    assert list(component.versions) == [VERSION]
    assert component.tags == {"dda-portal:managed": "true"}


def test_result_is_compared_with_the_export_folder_point_by_point(ready, capsys):
    assert run(ready) == 0
    lines = capsys.readouterr().out.splitlines()
    checks = lines[lines.index("=== 6. Check the result") + 1 :]
    checks = checks[: checks.index("")]
    build = ready.build
    zip_sha256 = hashlib.sha256(build.zip_bytes).hexdigest()
    sizes = {
        image["repository"]: image["imageSizeInBytes"]
        for image in json.loads(exported_files(ready)[DESCRIPTION_FILE])["images"]
    }
    assert checks == [
        f"OK         dda/flask-app:{build.tag} digest: {build.digests['dda/flask-app']}",
        f"OK         dda/flask-app:{build.tag} bytes: {sizes['dda/flask-app']}",
        f"OK         dda/react-webapp:{build.tag} digest: {build.digests['dda/react-webapp']}",
        f"OK         dda/react-webapp:{build.tag} bytes: {sizes['dda/react-webapp']}",
        f"OK         state of {COMPONENT} {VERSION}: DEPLOYABLE",
        "OK         tag dda-portal:managed on the component: true",
        f"OK         sha256 of s3://{COMPONENT_BUCKET}/{build.key}: {zip_sha256}",
        "OK         recipe: the exported recipe with the registry and the bucket of the "
        "destination, and nothing else",
    ]


def test_output_of_the_import_also_goes_to_a_log_that_lists_what_was_written(ready, capsys):
    assert run(ready) == 0
    output = capsys.readouterr().out
    (log,) = logs(ready)
    assert log.name.startswith(f"import-{BUILD}-") and f"log: {log}\n" in output
    text = log.read_text(encoding="utf-8")
    assert "Written:\n  created repository dda/flask-app\n" in text
    assert text.endswith(f"  tagged {COMPONENT_ARN} with dda-portal:managed=true\n")
    # The log is the output of the import step, as the terminal showed it.
    start = output.index("=== 5. Import\n") + len("=== 5. Import\n")
    assert output[start : output.index("exit status: 0\nlog: ")] == text
    # The dry run is not in it.
    assert "Dry run: every check passed" not in text


def test_import_is_given_the_sha256_of_the_description_in_the_export_folder(
    ready, monkeypatch, capsys
):
    given = []
    real_main = importer.main

    def main(arguments):
        given.append(list(arguments))
        return real_main(arguments)

    monkeypatch.setattr(importer, "main", main)
    assert run(ready, "--jobs", "2", "--accept-higher-version") == 0
    kept = hashlib.sha256(exported_files(ready)[DESCRIPTION_FILE]).hexdigest()
    arguments = ["--region", DESTINATION_REGION, "--account", DESTINATION, "--source", SOURCE]
    arguments += ["--expect-description-sha256", kept, "--jobs", "2", "--accept-higher-version"]
    assert given == [arguments + ["--dry-run"], arguments]
    assert "The description is the one that --expect-description-sha256 names" in (
        capsys.readouterr().out
    )


# --------------------------------------------------------------------------- #
# No device name, and the profile
# --------------------------------------------------------------------------- #
def test_it_asks_for_no_device_name(ready, capsys):
    """A build is imported into an account and a Region. Which device then
    deploys it is not the import's business."""
    options = sorted(
        option for action in script.build_parser()._actions for option in action.option_strings
    )
    assert options == [
        "--accept-higher-version",
        "--account",
        "--check-only",
        "--export-dir",
        "--help",
        "--jobs",
        "--profile",
        "--region",
        "--staging-bucket",
        "--staging-prefix",
        "--staging-region",
        "-h",
    ]
    assert run(ready) == 0
    assert {call.service for call in ready.world.calls} == {"sts", "s3", "ecr", "greengrassv2"}
    assert (
        "Any device of this build's target that is registered in that account and Region "
        "can deploy it" in capsys.readouterr().out
    )
    with pytest.raises(SystemExit) as stopped:
        run(ready, "--thing-name", "a-device")
    assert stopped.value.code == 2
    capsys.readouterr()


def test_profile_is_used_and_exported_access_keys_are_left_aside(ready, capsys):
    """Exported access keys take precedence over a profile named in
    AWS_PROFILE, and they do not refresh."""
    ready.environ.update({name: "exported" for name in KEY_VARIABLES})
    ready.environ.update(AWS_DEFAULT_PROFILE="another", AWS_CREDENTIAL_EXPIRATION="soon", LANG="C")
    assert run(ready, "--profile", "destination") == 0
    # The script, the dry run and the import each made their clients.
    assert ready.environments == [{"AWS_PROFILE": "destination", "LANG": "C"}] * 3
    output = capsys.readouterr().out
    assert "Profile: destination\n" in output
    assert "This run uses the profile and leaves the keys aside" in output


def test_profile_changes_the_environment_of_the_process_that_boto3_reads(ready, monkeypatch):
    """Without a stand-in for it, the environment is the one of the process.
    The shell that started the script keeps its own."""
    names = KEY_VARIABLES + ["AWS_CREDENTIAL_EXPIRATION", "AWS_DEFAULT_PROFILE", "AWS_PROFILE"]
    for name in names:
        # Also puts the variable back as it was when the test ends.
        monkeypatch.setenv(name, "exported")
    seen = []
    make_fake_clients = script.make_clients

    def make_clients(region, pool_size=10):
        seen.append({name: os.environ.get(name) for name in names})
        return make_fake_clients(region, pool_size)

    monkeypatch.setattr(script, "make_clients", make_clients)
    arguments = ["--export-dir", ready.export_dir, "--region", DESTINATION_REGION]
    arguments += ["--account", DESTINATION, "--check-only", "--profile", "destination"]
    assert script.main(arguments) == 1  # nothing is imported yet
    expected = dict.fromkeys(names)
    expected["AWS_PROFILE"] = "destination"
    assert seen == [expected]


def test_without_a_profile_the_environment_is_left_as_it_is(ready, capsys):
    ready.environ.update({name: "exported" for name in KEY_VARIABLES}, AWS_PROFILE="named")
    before = dict(ready.environ)
    assert run(ready) == 0
    assert ready.environments == [before] * 3
    output = capsys.readouterr().out
    assert "Profile: named\n" in output
    assert "They are used instead of that profile, and they do not refresh" in output
    assert "Pass --profile NAME to use the profile." in output


def test_without_a_profile_and_without_keys_nothing_is_said_about_keys(ready, capsys):
    assert run(ready) == 0
    output = capsys.readouterr().out
    assert "Profile: none, the credentials of this shell are used\n" in output
    assert "exported access keys" not in output


# --------------------------------------------------------------------------- #
# Credentials
# --------------------------------------------------------------------------- #
def test_credentials_of_another_account_stop_the_run_before_anything_else(ready, capsys):
    ready.credentials = LAB
    assert run(ready) == 1
    output = capsys.readouterr()
    assert (
        f"DIFFERENT  account of these credentials: found '{LAB}', expected '{DESTINATION}'"
        in output.out
    )
    assert f"STOPPED: these credentials belong to account {LAB}, not to {DESTINATION}" in output.err
    assert [call.operation for call in ready.world.calls] == ["get_caller_identity"]
    assert "=== 2." not in output.out


EXPIRED = "The security token included in the request is expired"


def test_sign_in_of_a_profile_that_has_run_out_says_how_to_sign_in_again(ready, capsys):
    fail_on(ready, "get_caller_identity", 1, "ExpiredToken", EXPIRED)
    assert run(ready, "--profile", "destination") == 1
    error = capsys.readouterr().err
    assert (
        f"STOPPED: the profile destination gives no working credentials. ExpiredToken: {EXPIRED}\n"
        in error
    )
    assert "the sign-in of the profile has run out" in error
    assert "aws login --profile destination" in error
    assert "aws sso login --profile destination" in error
    assert 'eval "$(aws configure export-credentials --profile destination --format env)"' in error
    assert ready.world.writes() == []


def test_credentials_of_the_shell_that_have_run_out_point_at_a_profile(ready, capsys):
    fail_on(ready, "get_caller_identity", 1, "ExpiredToken", EXPIRED)
    assert run(ready) == 1
    error = capsys.readouterr().err
    assert f"STOPPED: this shell has no working credentials. ExpiredToken: {EXPIRED}\n" in error
    assert "Exported access keys do not refresh" in error
    assert "pass --profile NAME to use a profile" in error


def test_sign_in_that_runs_out_during_the_upload_stops_a_run_that_can_be_started_again(
    ready, capsys
):
    fail_on(ready, "upload_file", 5, "ExpiredToken", EXPIRED)
    assert run(ready, "--profile", "destination") == 1
    output = capsys.readouterr()
    assert f"STOPPED: ExpiredToken: {EXPIRED}\n" in output.err
    assert "This script can be started again as it is" in output.err
    assert "aws login --profile destination" in output.err
    assert len(staged(ready)) == 4 and "=== 4." not in output.out
    assert DESCRIPTION_FILE not in [key[len(KEY_PREFIX) :] for key in staged(ready)]

    del ready.world.hooks["upload_file"]
    assert run(ready, "--profile", "destination") == 0
    assert "21 of 25 files to send" in capsys.readouterr().out
    assert len(calls(ready, "upload_file")) == 5 + 21


def test_sign_in_that_runs_out_during_the_import_leaves_the_log_and_says_what_to_do(ready, capsys):
    fail_on(ready, "initiate_layer_upload", 1, "ExpiredToken", EXPIRED)
    assert run(ready) == 1
    output = capsys.readouterr()
    assert f"ERROR: ExpiredToken: {EXPIRED}\n" in output.err
    assert "STOPPED: the import ended with exit status 1. Keep the log" in output.err
    assert "If the dry run passes, the import goes on" in output.err
    assert "=== 6." not in output.out
    (log,) = logs(ready)
    text = log.read_text(encoding="utf-8")
    assert f"ERROR: ExpiredToken: {EXPIRED}\n" in text
    assert "Written before the import stopped:\n  created repository dda/flask-app\n" in text

    # No tag exists yet, so the same command goes on. It writes a log of its
    # own, also within the same second.
    del ready.world.hooks["initiate_layer_upload"]
    assert run(ready) == 0
    output = capsys.readouterr().out
    assert "0 of 25 files to send" in output and "DONE." in output
    assert len(logs(ready)) == 2
    assert log.read_text(encoding="utf-8") == text


# --------------------------------------------------------------------------- #
# The staging bucket
# --------------------------------------------------------------------------- #
def test_staging_bucket_that_does_not_exist_stops_the_run(ready, capsys):
    del ready.world.buckets[STAGING]
    assert run(ready) == 1
    assert f"STOPPED: the staging bucket s3://{STAGING} does not exist" in capsys.readouterr().err
    assert ready.world.writes() == []


def test_staging_bucket_of_another_account_gets_no_upload(ready, capsys):
    """Bucket names are global. One that another account owns is never
    written to."""
    ready.world.buckets[STAGING].owner = "333333333333"
    assert run(ready) == 1
    assert (
        f"STOPPED: the staging bucket s3://{STAGING} is not owned by account {DESTINATION}"
        in capsys.readouterr().err
    )
    assert ready.world.writes() == [] and staged(ready) == {}


def test_staging_bucket_in_another_region_gets_no_upload_unless_that_region_is_named(ready, capsys):
    """A client of boto3 follows a bucket to the Region it is in. The upload
    writes only in a Region that the command names."""
    ready.world.buckets[STAGING].region = LAB_REGION
    assert run(ready) == 1
    output = capsys.readouterr()
    assert (
        f"DIFFERENT  Region of the staging bucket: found '{LAB_REGION}', "
        f"expected '{DESTINATION_REGION}'" in output.out
    )
    assert (
        f"STOPPED: the staging bucket s3://{STAGING} is not known to be in Region "
        f"{DESTINATION_REGION}, so nothing was uploaded" in output.err
    )
    assert f"pass --staging-region {LAB_REGION}" in output.err
    assert ready.world.writes() == [] and staged(ready) == {}
    assert [call.operation for call in ready.world.calls] == ["get_caller_identity", "head_bucket"]

    assert run(ready, "--staging-region", LAB_REGION) == 0
    assert f"OK         Region of the staging bucket: {LAB_REGION}\n" in capsys.readouterr().out
    assert len(staged(ready)) == 25


def test_staging_bucket_whose_region_s3_does_not_name_gets_no_upload(ready, capsys):
    ready.world.buckets[STAGING].region = None
    assert run(ready) == 1
    error = capsys.readouterr().err
    assert f"is not known to be in Region {DESTINATION_REGION}, so nothing was uploaded" in error
    assert "--staging-region" not in error
    assert ready.world.writes() == []


@pytest.mark.parametrize(
    "settings, found",
    [
        ({"RestrictPublicBuckets": False}, "True True True False"),
        ({"BlockPublicAcls": False, "BlockPublicPolicy": False}, "False True False True"),
        (None, "False False False False"),
    ],
    ids=["one setting off", "two settings off", "no configuration"],
)
def test_staging_bucket_whose_public_access_is_not_blocked_gets_no_upload(
    ready, capsys, settings, found
):
    bucket = ready.world.buckets[STAGING]
    if settings is None:
        bucket.public_access_block = None
    else:
        bucket.public_access_block.update(settings)
    assert run(ready) == 1
    output = capsys.readouterr()
    assert (
        "DIFFERENT  Block Public Access of the staging bucket, four settings: "
        f"found '{found}', expected 'True True True True'" in output.out
    )
    assert f"STOPPED: public access to s3://{STAGING} is not blocked in all four settings" in (
        output.err
    )
    assert ready.world.writes() == [] and staged(ready) == {}


def test_policy_of_the_staging_bucket_is_shown(ready, capsys):
    """Block Public Access does not stop what a policy grants to another
    account."""
    policy = '{"Statement": [{"Principal": {"AWS": "arn:aws:iam::333333333333:root"}}]}'
    ready.world.buckets[STAGING].policy = policy
    assert run(ready) == 0
    output = capsys.readouterr().out
    assert "Whoever it lets read the bucket can read the staged copy:\n" + policy + "\n" in output


def test_policy_that_the_credentials_may_not_read_does_not_stop_the_run(ready, capsys):
    fail_on(ready, "get_bucket_policy", 1, "AccessDenied")
    assert run(ready) == 0
    assert "Bucket policy of the staging bucket: these credentials may not read it" in (
        capsys.readouterr().out
    )


def test_staging_bucket_without_a_policy_says_so(ready, capsys):
    assert run(ready) == 0
    assert "Bucket policy of the staging bucket: none\n" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# The upload
# --------------------------------------------------------------------------- #
def test_every_upload_asserts_the_bucket_owner_and_the_description_goes_last(ready):
    assert run(ready) == 0
    uploads = [call.request for call in calls(ready, "upload_file")]
    assert len(uploads) == 25
    assert all(upload["ExtraArgs"] == {"ExpectedBucketOwner": DESTINATION} for upload in uploads)
    assert all(upload["Bucket"] == STAGING for upload in uploads)
    keys = [upload["Key"] for upload in uploads]
    assert keys[-1] == KEY_PREFIX + DESCRIPTION_FILE
    assert sorted(keys) == sorted(KEY_PREFIX + path for path in exported_files(ready))
    for upload in uploads:
        path = upload["Key"][len(KEY_PREFIX) :]
        assert upload["Filename"] == os.path.join(ready.export_dir, *path.split("/"))
    # Every other S3 request of the run asserts it too.
    others = [call for call in ready.world.calls if call.service == "s3" and call not in uploads]
    assert all(
        call.request["ExpectedBucketOwner"] == DESTINATION
        for call in others
        if call.operation != "upload_file"
    )


def test_second_run_sends_nothing_is_refused_and_changes_nothing(ready, capsys):
    assert run(ready) == 0
    capsys.readouterr()
    before, logged = ready.world.state(), len(ready.world.calls)
    modified = dict(ready.world.buckets[STAGING].modified)
    assert run(ready) == 3
    output = capsys.readouterr()
    assert "0 of 25 files to send, 0 bytes" in output.out
    assert "REFUSED. Nothing was written.\n" in output.err
    assert f"  {COMPONENT} {VERSION} already exists in account {DESTINATION}" in output.err
    assert "STOPPED: the dry run did not pass, so nothing was imported" in output.err
    assert "Check it with the same command and --check-only" in output.err
    assert ready.world.writes(logged) == []
    assert ready.world.state() == before
    assert ready.world.buckets[STAGING].modified == modified
    # The import did not start, so it wrote no second log.
    assert len(logs(ready)) == 1 and "=== 5." not in output.out


def test_file_that_is_staged_with_another_size_or_is_older_there_is_sent_again(ready, capsys):
    assert run(ready) == 0
    capsys.readouterr()
    bucket = ready.world.buckets[STAGING]
    truncated = KEY_PREFIX + "recipe.json"
    older = KEY_PREFIX + ZIP_PATH
    gone = KEY_PREFIX + "images/dda/flask-app/index.json"
    bucket.objects[truncated] = bucket.objects[truncated][:-1]
    bucket.modified[older] = datetime(2020, 1, 1, tzinfo=timezone.utc)
    del bucket.objects[gone]
    logged = len(ready.world.calls)
    assert run(ready) == 3  # the build is imported already
    assert "3 of 25 files to send" in capsys.readouterr().out
    sent = [
        call.request["Key"]
        for call in ready.world.calls[logged:]
        if call.operation == "upload_file"
    ]
    assert sorted(sent) == sorted([truncated, older, gone])
    assert staged(ready) == {
        KEY_PREFIX + path: body for path, body in exported_files(ready).items()
    }


def test_only_the_files_of_the_export_are_uploaded(ready):
    with open(os.path.join(ready.export_dir, "notes.txt"), "w", encoding="utf-8") as handle:
        handle.write("left in the folder by hand")
    assert run(ready) == 0
    assert KEY_PREFIX + "notes.txt" not in staged(ready)
    assert len(staged(ready)) == 25


@pytest.mark.parametrize(
    "prefix, folder",
    [("/imports/2026/", f"imports/2026/{BUILD}"), ("", BUILD)],
    ids=["another folder", "no folder"],
)
def test_staging_prefix_can_be_another_folder_or_none(ready, capsys, prefix, folder):
    assert run(ready, "--staging-prefix", prefix) == 0
    assert f"=== 3. Upload {BUILD} to s3://{STAGING}/{folder}\n" in capsys.readouterr().out
    assert len(staged(ready)) == 25
    assert all(key.startswith(f"{folder}/") for key in staged(ready))


def _a_blob(ready):
    folder = os.path.join(ready.export_dir, "images", "dda", "flask-app", "blobs", "sha256")
    return os.path.join(folder, sorted(os.listdir(folder))[0])


@pytest.mark.parametrize("damage", ["missing", "shorter"])
def test_export_folder_that_is_not_complete_stops_the_run_before_any_call(ready, capsys, damage):
    blob = _a_blob(ready)
    relative = os.path.relpath(blob, ready.export_dir).replace(os.sep, "/")
    if damage == "missing":
        os.remove(blob)
        problem = f"{relative} is missing"
    else:
        size = os.path.getsize(blob)
        with open(blob, "r+b") as handle:
            handle.truncate(size - 1)
        problem = f"{relative} has {size - 1} bytes, not {size}"
    assert run(ready) == 1
    assert (
        f"STOPPED: {ready.export_dir} is not a complete export: {problem}. "
        "Check it with export_localserver_build.py --verify\n" in capsys.readouterr().err
    )
    assert ready.world.calls == [] and ready.environments == []


def test_folder_that_holds_no_export_stops_the_run(ready, tmp_path, capsys):
    ready.export_dir = str(tmp_path)
    assert run(ready) == 1
    assert (
        f"STOPPED: {tmp_path} has no {DESCRIPTION_FILE}. "
        "--export-dir must be the folder of one exported build\n" in capsys.readouterr().err
    )
    assert ready.world.calls == []


def test_run_from_inside_the_export_folder_is_stopped_because_of_the_log(
    ready, monkeypatch, capsys
):
    """A file that is added to the export folder makes it differ from the
    export."""
    monkeypatch.chdir(os.path.join(ready.export_dir, "images"))
    assert run(ready) == 1
    assert "STOPPED: the current directory is inside the export folder" in capsys.readouterr().err
    assert ready.world.calls == []
    # A check writes no log, so it may run from there.
    assert run(ready, check_only=True) == 1
    assert "=== 6. Check the result" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# A staged copy that is not a copy of the export folder
# --------------------------------------------------------------------------- #
def test_staged_copy_whose_recipe_and_zip_were_replaced_is_refused_before_the_import(ready, capsys):
    """Whoever can write to the staging prefix can replace the recipe and the
    zip and adjust the description that lists their sha256. Such a copy is
    consistent in itself, and its files have the sizes of the export, so the
    upload sends nothing. The import is given the sha256 of the description
    in the export folder and refuses."""
    files = exported_files(ready)
    recipe = files["recipe.json"].replace(b"chmod +x", b"chmod -x")
    zip_bytes = files[ZIP_PATH][:-1] + bytes([files[ZIP_PATH][-1] ^ 1])
    assert recipe != files["recipe.json"] and len(recipe) == len(files["recipe.json"])
    replaced = {"recipe.json": recipe, ZIP_PATH: zip_bytes}
    description = json.loads(files[DESCRIPTION_FILE])
    for entry in description["files"]:
        if entry["path"] in replaced:
            entry["sha256"] = hashlib.sha256(replaced[entry["path"]]).hexdigest()
    replaced[DESCRIPTION_FILE] = (json.dumps(description, indent=2) + "\n").encode("utf-8")
    assert len(replaced[DESCRIPTION_FILE]) == len(files[DESCRIPTION_FILE])
    staged(ready).update(
        {KEY_PREFIX + path: replaced.get(path, body) for path, body in files.items()}
    )

    assert run(ready) == 3
    output = capsys.readouterr()
    assert "0 of 25 files to send" in output.out
    kept = hashlib.sha256(files[DESCRIPTION_FILE]).hexdigest()
    found = hashlib.sha256(replaced[DESCRIPTION_FILE]).hexdigest()
    assert (
        f"  {SOURCE}/{DESCRIPTION_FILE} has sha256 {found}, not {kept}: "
        "the staged copy is not the export that sha256 is of\n" in output.err
    )
    assert "STOPPED: the dry run did not pass, so nothing was imported" in output.err
    assert ready.world.writes() == []
    assert logs(ready) == []


# --------------------------------------------------------------------------- #
# The import does not go through
# --------------------------------------------------------------------------- #
def test_import_that_stops_is_not_followed_by_the_checks(ready, capsys):
    fail_on(ready, "create_component_version", 1, "ValidationException")
    assert run(ready) == 1
    output = capsys.readouterr()
    assert "exit status: 1\n" in output.out and "=== 6." not in output.out
    assert "STOPPED: the import ended with exit status 1. Keep the log" in output.err
    assert 'see "If an import stops" in docs/localserver-build-export-import.md' in output.err
    (log,) = logs(ready)
    assert f"  put s3://{COMPONENT_BUCKET}/{ready.build.key}\n" in log.read_text(encoding="utf-8")


def test_dry_run_that_stops_on_an_error_ends_the_run_before_the_import(ready, capsys):
    fail_on(ready, "list_component_versions", 1, "AccessDeniedException")
    assert run(ready) == 1
    output = capsys.readouterr()
    assert "ERROR: AccessDeniedException: injected\nNothing was written.\n" in output.err
    assert "STOPPED: the dry run stopped on the error above, so nothing was imported" in output.err
    assert "=== 5." not in output.out and logs(ready) == []
    assert [call.operation for call in ready.world.writes()] == ["upload_file"] * 25


def test_import_that_refuses_after_the_dry_run_passed_wrote_nothing(ready, capsys):
    """The import makes its checks again. Here the component version comes
    into being between the dry run and the import."""
    looks = []

    def published_meanwhile(request):
        looks.append(request)
        if len(looks) == 2:
            versions = ready.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
            versions[VERSION] = {"recipe": {}, "polls": 9}

    ready.world.hooks["list_component_versions"] = published_meanwhile
    assert run(ready) == 3
    output = capsys.readouterr()
    assert "STOPPED: the import refused, for the reasons above, and wrote nothing" in output.err
    assert "=== 6." not in output.out
    (log,) = logs(ready)
    assert "REFUSED. Nothing was written.\n" in log.read_text(encoding="utf-8")
    assert [call.operation for call in ready.world.writes()] == ["upload_file"] * 25


def test_higher_version_in_the_destination_is_refused_unless_accepted(ready, capsys):
    versions = ready.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
    versions["1.0.61"] = {"recipe": {}, "polls": 9}
    assert run(ready) == 3
    assert "Pass --accept-higher-version to import beside it" in capsys.readouterr().err
    assert run(ready, "--accept-higher-version") == 0
    assert sorted(versions) == [VERSION, "1.0.61"]


# --------------------------------------------------------------------------- #
# The checks of the result
# --------------------------------------------------------------------------- #
@pytest.fixture
def imported(ready, capsys):
    assert run(ready) == 0
    capsys.readouterr()
    del ready.world.calls[:]
    return ready


def _different(output):
    return [line for line in output.splitlines() if line.startswith("DIFFERENT  ")]


def _state(world):
    """The state of the in-memory AWS without its count of how often a
    component version was looked at, which is no state of AWS."""
    state = world.state()
    for components in state["components"].values():
        for versions, _ in components.values():
            for version in versions.values():
                del version["polls"]
    return state


def test_check_only_reads_and_needs_no_staged_copy(imported, capsys):
    del imported.world.buckets[STAGING]
    before = _state(imported.world)
    assert run(imported, check_only=True) == 0
    output = capsys.readouterr().out
    headings = [line for line in output.splitlines() if line.startswith("=== ")]
    assert headings == ["=== 1. Credentials", "=== 6. Check the result"]
    assert len([line for line in output.splitlines() if line.startswith("OK         ")]) == 9
    assert "DONE." in output and "staged copy" not in output
    assert imported.world.writes() == [] and _state(imported.world) == before
    assert sorted({call.operation for call in imported.world.calls}) == [
        "describe_component",
        "describe_images",
        "get_caller_identity",
        "get_component",
        "get_object",
        "list_tags_for_resource",
    ]
    # The one log is that of the import. A check writes none.
    assert len(logs(imported)) == 1


def test_tag_that_points_at_another_image_is_found(imported, capsys):
    repository = destination(imported, "dda/flask-app")
    other, _ = fakes.push_image(repository, imported.build.tag, "another image", (9,), "f" * 40)
    assert run(imported, check_only=True) == 1
    output = capsys.readouterr()
    digest = imported.build.digests["dda/flask-app"]
    different = _different(output.out)
    assert different[0] == (
        f"DIFFERENT  dda/flask-app:{imported.build.tag} digest: "
        f"found '{other}', expected '{digest}'"
    )
    assert len(different) == 2 and different[1].startswith(
        f"DIFFERENT  dda/flask-app:{imported.build.tag} bytes: "
    )
    assert (
        f"STOPPED: the build in account {DESTINATION}, Region {DESTINATION_REGION} is not the "
        "exported one in every point" in output.err
    )
    assert "DONE." not in output.out


def test_tag_that_is_missing_is_found(imported, capsys):
    del destination(imported, "dda/react-webapp").tags[imported.build.tag]
    assert run(imported, check_only=True) == 1
    different = _different(capsys.readouterr().out)
    assert len(different) == 2
    assert different[0].startswith(
        f"DIFFERENT  dda/react-webapp:{imported.build.tag} digest: found 'missing', expected "
    )


def test_component_version_that_is_not_deployable_is_found(imported, capsys):
    versions = imported.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).versions
    versions[VERSION]["state"] = "FAILED"
    assert run(imported, check_only=True) == 1
    assert _different(capsys.readouterr().out) == [
        f"DIFFERENT  state of {COMPONENT} {VERSION}: found 'FAILED', expected 'DEPLOYABLE'"
    ]


def test_missing_portal_tag_is_found(imported, capsys):
    imported.world.component(DESTINATION, DESTINATION_REGION, COMPONENT).tags.clear()
    assert run(imported, check_only=True) == 1
    assert _different(capsys.readouterr().out) == [
        "DIFFERENT  tag dda-portal:managed on the component: found 'missing', expected 'true'"
    ]


def test_zip_of_another_content_is_found(imported, capsys):
    objects = imported.world.buckets[COMPONENT_BUCKET].objects
    objects[imported.build.key] = b"PK\x03\x04 another zip"
    assert run(imported, check_only=True) == 1
    (different,) = _different(capsys.readouterr().out)
    assert different == (
        f"DIFFERENT  sha256 of s3://{COMPONENT_BUCKET}/{imported.build.key}: "
        f"found '{hashlib.sha256(b'PK' + bytes([3, 4]) + b' another zip').hexdigest()}', "
        f"expected '{hashlib.sha256(imported.build.zip_bytes).hexdigest()}'"
    )


def test_zip_that_is_missing_is_found(imported, capsys):
    del imported.world.buckets[COMPONENT_BUCKET].objects[imported.build.key]
    assert run(imported, check_only=True) == 1
    (different,) = _different(capsys.readouterr().out)
    assert f"s3://{COMPONENT_BUCKET}/{imported.build.key}: found 'missing', expected '" in different


def test_recipe_that_differs_from_the_exported_one_is_found_with_the_place(imported, capsys):
    """The digest of an image covers neither the recipe nor the zip. The
    recipe is compared as a whole: the exported one with the registry host
    and the bucket name of the destination, and nothing else."""
    recipe = imported.world.recipe(DESTINATION, DESTINATION_REGION, COMPONENT, VERSION)
    install = recipe["Manifests"][0]["Lifecycle"]["Install"]
    install["Script"] = install["Script"].replace("chmod +x", "chmod -x")
    recipe["ComponentConfiguration"]["DefaultConfiguration"]["Added"] = "here"
    assert run(imported, check_only=True) == 1
    assert _different(capsys.readouterr().out) == [
        "DIFFERENT  recipe: it is not the exported one with the registry and the bucket of the "
        "destination. It differs in ComponentConfiguration.DefaultConfiguration.Added, "
        "Manifests[0].Lifecycle.Install.Script"
    ]


def test_recipe_that_still_names_the_source_registry_is_found(imported, capsys):
    recipe = imported.world.recipe(DESTINATION, DESTINATION_REGION, COMPONENT, VERSION)
    artifact = recipe["Manifests"][0]["Artifacts"][0]
    artifact["Uri"] = artifact["Uri"].replace(REGISTRY, imported.build.registry)
    assert run(imported, check_only=True) == 1
    (different,) = _different(capsys.readouterr().out)
    assert different.endswith("It differs in Manifests[0].Artifacts[0].Uri")


def test_build_that_is_not_imported_fails_every_check(ready, capsys):
    assert run(ready, check_only=True) == 1
    output = capsys.readouterr()
    different = _different(output.out)
    assert len(different) == 8 and all(
        "found 'missing'" in line or line == "DIFFERENT  recipe: missing" for line in different
    )
    assert "OK         account of these credentials" in output.out
    assert ready.world.writes() == []


@pytest.mark.parametrize(
    "expected, found, differences",
    [
        ({"a": 1}, {"a": 1}, []),
        ({"a": 1, "b": [1, {"c": 2}]}, {"a": 2, "b": [1, {"c": 3}]}, ["a", "b[1].c"]),
        ({"a": [1, 2]}, {"a": [1]}, ["a"]),
        ({"a": 1}, {"b": 1}, ["a", "b"]),
        ({"a": {"b": 1}}, {"a": "text"}, ["a"]),
        ([1], {"a": 1}, ["the whole recipe"]),
    ],
    ids=["same", "values", "length of a list", "keys", "kind of a value", "kind of the whole"],
)
def test_differences_are_named_by_their_place_in_the_recipe(expected, found, differences):
    assert script._differences(expected, found) == differences


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "arguments, message",
    [
        (
            ["--region", "us-east-2", "--account", DESTINATION],
            "--staging-bucket must name a bucket",
        ),
        (
            ["--region", "us-east-2", "--account", DESTINATION, "--staging-bucket", "Not_A_Bucket"],
            "--staging-bucket must name a bucket",
        ),
        (
            ["--region", "us-east2", "--account", DESTINATION, "--staging-bucket", STAGING],
            "must be a Region name and a 12-digit account ID",
        ),
        (
            ["--region", "us-east-2", "--account", "22222222222", "--staging-bucket", STAGING],
            "must be a Region name and a 12-digit account ID",
        ),
        (
            ["--region", "us-east-2", "--account", DESTINATION, "--staging-bucket", STAGING]
            + ["--staging-prefix", "a/../b"],
            "--staging-prefix is not a folder this script writes to",
        ),
        (
            ["--region", "us-east-2", "--account", DESTINATION, "--staging-bucket", STAGING]
            + ["--staging-region", "elsewhere"],
            "--staging-region must be a Region name",
        ),
        (
            ["--region", "us-east-2", "--account", DESTINATION, "--staging-bucket", STAGING]
            + ["--jobs", "0"],
            "argument --jobs",
        ),
    ],
    ids=["no bucket", "no bucket name", "no Region", "no account", "prefix", "Region", "jobs"],
)
def test_main_rejects_a_command_line_it_cannot_use(ready, capsys, arguments, message):
    with pytest.raises(SystemExit) as stopped:
        script.main(["--export-dir", ready.export_dir] + arguments, environ={})
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err
    assert ready.world.calls == []


def test_error_of_the_tools_ends_the_run_in_one_line(ready, monkeypatch, capsys):
    def no_boto3(region, pool_size=10):
        raise script.TransferError("boto3 is not installed for this interpreter")

    monkeypatch.setattr(script, "make_clients", no_boto3)
    assert run(ready) == 1
    assert capsys.readouterr().err == "\nSTOPPED: boto3 is not installed for this interpreter\n"


def test_unexpected_error_is_let_through(ready):
    def defect(request):
        raise ValueError("a defect")

    ready.world.hooks["get_public_access_block"] = defect
    with pytest.raises(ValueError, match="a defect"):
        run(ready)
