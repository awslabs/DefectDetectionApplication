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
"""How the publish scripts end when their publish did not happen.

``portal-build.sh``, ``gdk-component-build-and-publish.sh`` and
``build-inference-uploader.sh`` each publish a Greengrass component. A Build
Fleet job runs ``portal-build.sh`` and is recorded as succeeded when that
script ends with status 0. Three faults let a script end that way, or go on
to write, although its publish had gone wrong:

* **bash gave up the publish, and the script reported success.** bash does
  not stop at an error in an expansion, with or without ``set -e``: it gives
  up the command it is in and goes on with the next one. The arithmetic on
  the newest version was such an expansion, inside the block that holds the
  whole publish of the two build scripts. With a value that is no number
  they skipped the publish, tagged the component, printed "All components
  built and published successfully!" and ended with status 0.
  ``build-inference-uploader.sh`` went on with an empty version and uploaded
  its artifacts under a key without one.
* **A read of the newest version that failed counted as "no version".** The
  scripts then worked out ``1.0.0``, and pushed the images and uploaded the
  artifacts under it before the service could refuse a version that exists.
  ``build-inference-uploader.sh`` answers such a refusal with the next
  version, so it uploaded under every version that exists.
* **The tag step of ``build-inference-uploader.sh`` looked the component up
  in a paged list.** With ``--output text`` the AWS CLI runs ``--query`` once
  on each page of 100 components, so in an account with more than 100
  private components the lookup gave one line for each page. ``tag-resource``
  failed on that value and the component stayed untagged.

Each script runs as it is, with ``SKIP_BUILD=1`` where it would build, in a
temporary copy of what it reads. Stand-ins on the ``PATH`` take the place of
``aws``, ``docker``, ``gdk``, ``zip`` and ``pip3``. They record each call, so
a test can say what a script would have pushed, uploaded, published or
tagged, and nothing reaches AWS, a registry or a build. A script's
``python3`` is the interpreter that runs the test. The stand-in for ``date``
gives each test a number of its own, so that the publish log, which the
scripts name after the time and write under ``/tmp``, is no log of a real
build. The tests remove it.

Runs under ``--noconftest``.
"""
import os
import secrets
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))

PORTAL_BUILD = "portal-build.sh"
GDK_BUILD = "gdk-component-build-and-publish.sh"
UPLOADER_BUILD = "build-inference-uploader.sh"
GUARD = os.path.join("scripts", "s3-bucket-owner-guard.sh")
UPLOADER_RECIPE = os.path.join("inference-uploader", "recipe.yaml")

LOCAL_SERVER = "aws.edgeml.dda.LocalServer.arm64JP6"
LOCAL_SERVER_RECIPE = "recipe-arm64-jp6.yaml"
UPLOADER = "aws.edgeml.dda.InferenceUploader"
ACCOUNT = "123456789012"
REGION = "us-east-1"
REGISTRY = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com"
UPLOADER_ARN = f"arn:aws:greengrass:{REGION}:{ACCOUNT}:components:{UPLOADER}"

ALL_PUBLISHED = "✅ All components built and published successfully!"
RESULT_LINE = "PORTAL_BUILD_RESULT "

# Variables that must not reach a script from the caller's shell.
_SCRUBBED = (
    "AWS_REGION", "AWS_DEFAULT_REGION", "SKIP_BUILD", "SKIP_PUBLISH", "EVENT_BUS", "BUILD_JOB_ID",
    "ATTEMPT_ID", "BUILD_INFERENCE_UPLOADER", "COMPONENT_VERSION_OVERRIDE", "DDA_COMPONENT_BUCKET_PREFIX",
)

# The calls of the stand-ins that would push, upload, publish or tag.
_WRITES = (
    "docker tag ", "docker push ", "gdk component publish", "aws s3api put-object ",
    "aws greengrassv2 create-component-version ", "aws greengrassv2 tag-resource ",
)

# Answers every call that the three scripts make, and writes one line for
# each call to $STUB_LOG, with a line end inside an argument as <newline>.
#
# * The read of the newest version prints the content of $STUB_READ, or
#   fails with the status $STUB_READ_STATUS when that is not 0. A failing
#   AWS CLI prints its error on the standard error and nothing else.
# * `list-components` is paged as AWS CLI 2 pages it for `--output text`
#   (its user guide, "Setting the output format"): the query runs once on
#   each page of 100 components and prints one line for each, `None` for a
#   page without the component. The account holds $STUB_COMPONENTS private
#   components, and the uploader's is the last of them.
# * `tag-resource` takes the ARN of one component and fails for any other
#   value. That is a model of the service: its read of a resource's tags
#   refuses the several lines of a paged lookup, as "Invalid input resource
#   arn", and the call that writes them was not tried.
_STUB_AWS = r"""#!/bin/bash
call="aws $*"
printf '%s\n' "${call//$'\n'/<newline>}" >> "$STUB_LOG"
case "$1 $2" in
    "sts get-caller-identity")
        case " $* " in
            *" --query Account "*) echo "123456789012" ;;
            *) echo '{"Account": "123456789012"}' ;;
        esac
        exit 0 ;;
    "configure get") echo "us-east-1"; exit 0 ;;
    "configure export-credentials") exit 1 ;;
    "ecr get-login-password") echo "made-up-token"; exit 0 ;;
    "s3api head-bucket"|"s3api put-object"|"ecr describe-repositories") exit 0 ;;
    "greengrassv2 list-component-versions")
        if [ "$STUB_READ_STATUS" != "0" ]; then
            echo "" >&2
            echo "aws: [ERROR]: An error occurred (AccessDeniedException) when calling the" \
                "ListComponentVersions operation: made-up refusal" >&2
            exit "$STUB_READ_STATUS"
        fi
        cat "$STUB_READ"
        exit 0 ;;
    "greengrassv2 create-component-version")
        echo '{"status": {"componentState": "REQUESTED"}}'
        exit 0 ;;
    "greengrassv2 list-components")
        shift 2
        query=""; output=""
        while [ $# -gt 0 ]; do
            case "$1" in
                --scope|--region) shift ;;
                --query) query="$2"; shift ;;
                --output) output="$2"; shift ;;
                *) echo "stub aws: list-components: the stub does not model $1" >&2; exit 97 ;;
            esac
            shift
        done
        name="aws.edgeml.dda.InferenceUploader"
        if [ "$query" != "components[?componentName=='$name'].arn | [0]" ] || [ "$output" != "text" ]; then
            echo "stub aws: list-components: the stub models the lookup of $name as text only" >&2
            exit 97
        fi
        first=0
        while [ "$first" -lt "$STUB_COMPONENTS" ]; do
            next=$((first + 100))
            if [ "$next" -ge "$STUB_COMPONENTS" ]; then
                echo "arn:aws:greengrass:us-east-1:123456789012:components:$name"
            else
                echo "None"
            fi
            first="$next"
        done
        exit 0 ;;
    "greengrassv2 tag-resource")
        arn=""
        while [ $# -gt 1 ]; do
            [ "$1" = "--resource-arn" ] && arn="$2"
            shift
        done
        one_component='^arn:aws:greengrass:us-east-1:123456789012:components:[A-Za-z0-9._-]+$'
        if [[ "$arn" =~ $one_component ]]; then exit 0; fi
        echo "" >&2
        echo "aws: [ERROR]: An error occurred (BadRequestException) when calling the" \
            "TagResource operation: made-up refusal of the resource ARN" >&2
        exit 254 ;;
esac
echo "stub aws: unexpected call: $*" >&2
exit 97
"""

_STUB_DOCKER = r"""#!/bin/sh
printf 'docker %s\n' "$*" >> "$STUB_LOG"
if [ "$1" = "login" ]; then cat > /dev/null; fi
exit 0
"""

# `gdk component publish` ends well and names the version, as its log does.
_STUB_GDK = r"""#!/bin/sh
printf 'gdk %s\n' "$*" >> "$STUB_LOG"
if [ "$1 $2" = "component publish" ]; then
    echo "stub gdk: created private version: 1.0.7 of the component"
    exit 0
fi
echo "stub gdk: must not run in this test: $*" >&2
exit 97
"""

# zip -r -X <archive> <directory> -x <pattern>
_STUB_ZIP = r"""#!/bin/sh
printf 'made-up archive\n' > "$3"
"""

_STUB_DATE = r"""#!/bin/sh
if [ "$*" = "+%s" ]; then echo "$STUB_EPOCH"; exit 0; fi
echo "stub date: must not run in this test: $*" >&2
exit 97
"""

_STUB_REFUSE = r"""#!/bin/sh
echo "stub $(basename "$0"): must not run in this test: $*" >&2
exit 97
"""

# Splits nothing: whatever it is given, it prints a value that bash cannot
# count up. No answer of the read gets as far as the arithmetic with such a
# value any more, so this stands for any error in an expansion that makes
# bash give up the command it is in.
_STUB_CUT_NO_NUMBER = r"""#!/bin/sh
cat > /dev/null
echo "1x"
"""


def _write_executable(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o700)


@pytest.fixture
def checkout(tmp_path):
    """What the three scripts read before and while they publish, without a
    build."""
    root = tmp_path / "checkout"
    (root / "bin").mkdir(parents=True)
    for rel in (PORTAL_BUILD, GDK_BUILD, UPLOADER_BUILD, GUARD, LOCAL_SERVER_RECIPE, UPLOADER_RECIPE):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(os.path.join(REPO_ROOT, rel), root / rel)
    # The staging directory of a build, which the ECR + S3 path packs anew.
    staging = root / "custom-build" / LOCAL_SERVER
    staging.mkdir(parents=True)
    (staging / "docker-compose.yaml").write_text("services: {}\n", encoding="utf-8")
    artifacts = root / "inference-uploader" / "artifacts"
    artifacts.mkdir()
    (artifacts / "inference_uploader.py").write_text("print('uploader')\n", encoding="utf-8")
    (artifacts / "requirements.txt").write_text("boto3\n", encoding="utf-8")
    for name, text in (("aws", _STUB_AWS), ("docker", _STUB_DOCKER), ("gdk", _STUB_GDK), ("zip", _STUB_ZIP),
                       ("date", _STUB_DATE), ("pip3", _STUB_REFUSE),
                       ("python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')):
        _write_executable(root / "bin" / name, text)
    # 18 digits: no time of this era, and still a number that bash counts with.
    epoch = str(9 * 10 ** 17 + secrets.randbelow(10 ** 17))
    (root / "epoch").write_text(epoch, encoding="utf-8")
    yield root
    for name in ("gdk-publish", "inference-uploader-build"):
        log = f"/tmp/{name}-{epoch}.log"
        if os.path.exists(log):
            os.remove(log)


def _artifact(checkout, size):
    """The zip of a build, as a hole of ``size`` bytes: it takes no room on
    the disk."""
    folder = checkout / "greengrass-build" / "artifacts" / LOCAL_SERVER / "NEXT_PATCH"
    folder.mkdir(parents=True)
    artifact = folder / f"{LOCAL_SERVER}-aarch64.zip"
    with open(artifact, "wb") as fh:
        fh.truncate(size)
    return artifact


@pytest.fixture
def built(checkout):
    """The checkout after a build whose zip is over the 2 GB that Greengrass
    takes as one artifact: the two build scripts then push the images to ECR
    and upload the scripts to S3, under the version that they work out."""
    artifact = _artifact(checkout, 2 * 1024 ** 3 + 1)
    yield checkout
    artifact.unlink()


@pytest.fixture
def built_small(checkout):
    """The checkout after a build whose zip Greengrass takes as it is: the
    two build scripts then publish with ``gdk component publish``."""
    _artifact(checkout, 1024)
    return checkout


class Run:
    """One run of a script. ``read`` is what the read of the newest version
    prints and ``read_status`` the status it ends with. ``components`` is
    the number of private components of the account."""

    def __init__(self, checkout, script, args=(), read="None", read_status=0, components=1, **extra):
        (checkout / "read").write_text(read + "\n" if read else "", encoding="utf-8")
        log = checkout / "calls.log"
        log.write_text("", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED}
        env.update({"PATH": f"{checkout / 'bin'}{os.pathsep}{os.environ['PATH']}",
                    "STUB_LOG": str(log), "STUB_READ": str(checkout / "read"),
                    "STUB_READ_STATUS": str(read_status), "STUB_COMPONENTS": str(components),
                    "STUB_EPOCH": (checkout / "epoch").read_text(encoding="utf-8")})
        env.update(extra)
        proc = subprocess.run(
            ["bash", script] + list(args), cwd=str(checkout), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120, env=env)
        self.rc = proc.returncode
        self.out = proc.stdout + proc.stderr
        self.lines = self.out.splitlines()
        self.calls = log.read_text(encoding="utf-8").splitlines()
        self.writes = [call for call in self.calls if call.startswith(_WRITES)]

    def assert_stopped_before_any_write(self, message):
        """The script ended with status 1 and ``message``, and neither named
        a version to publish nor made a call that would push, upload,
        publish or tag."""
        assert self.rc == 1, self.out
        assert message in self.out, self.out
        assert self.writes == [], self.calls
        assert not [line for line in self.lines if line.startswith("Publishing version:")], self.out
        assert not [line for line in self.lines if line == ALL_PUBLISHED or line.startswith(RESULT_LINE)
                    or "Published Successfully" in line], self.out


def _build(checkout, script, **kwargs):
    return Run(checkout, script, ["aarch64", "6"], SKIP_BUILD="1", **kwargs)


# --- A read of the newest version that fails ------------------------------

@pytest.mark.parametrize("script", [PORTAL_BUILD, GDK_BUILD])
def test_a_build_script_stops_when_the_read_of_the_newest_version_fails(built, script):
    """The scripts took the failed read for "no version": they printed
    "Publishing version: 1.0.0", and pushed both images and uploaded the
    scripts under 1.0.0."""
    run = _build(built, script, read_status=254)
    run.assert_stopped_before_any_write(f"✗ Could not read the latest registered version of {LOCAL_SERVER}")
    # The error of the CLI is in the output: it says why the read failed.
    assert "AccessDeniedException" in run.out, run.out


def test_the_uploader_build_stops_when_the_read_of_the_newest_version_fails(checkout):
    """This script started at 1.0.0 as well, and uploaded its two files
    under it."""
    run = Run(checkout, UPLOADER_BUILD, read_status=254)
    run.assert_stopped_before_any_write(f"❌ ERROR: Could not read the latest version of {UPLOADER}")
    assert "AccessDeniedException" in run.out, run.out


def test_gdk_build_publishes_a_given_version_where_the_read_would_fail(built):
    """With COMPONENT_VERSION_OVERRIDE the script does not need the newest
    version, so a read that would fail does not stop it."""
    pytest.importorskip("yaml")
    run = _build(built, GDK_BUILD, read_status=254, COMPONENT_VERSION_OVERRIDE="2.0.0")
    assert run.rc == 0, run.out
    assert "Publishing version: 2.0.0" in run.lines, run.out
    assert f"✓ Component published successfully (ECR + S3): {LOCAL_SERVER} v2.0.0" in run.lines, run.out


# --- An answer of the read that is no version -----------------------------

# The first is what the read gave for a component with 101 versions before
# it asked for the first page alone. bash cannot count the first two up. It
# can count up the others, to a version that is not the successor of one.
_NOT_A_VERSION = [
    pytest.param("1.0.100\n1.0.0", id="two lines"),
    pytest.param("1.08.08", id="leading zeros"),
    pytest.param("1.0", id="two numbers"),
    pytest.param("1.0.0-rc1", id="a suffix"),
    pytest.param("", id="nothing"),
]


@pytest.mark.parametrize("answer", _NOT_A_VERSION)
@pytest.mark.parametrize("script", [PORTAL_BUILD, GDK_BUILD])
def test_a_build_script_stops_at_an_answer_that_is_no_version(built, script, answer):
    """On two lines the scripts ended with status 0 and had published
    nothing: the arithmetic stopped at "syntax error in expression" and bash
    gave up the block that holds the publish."""
    run = _build(built, script, read=answer)
    run.assert_stopped_before_any_write(
        f"✗ Could not parse the latest registered version of {LOCAL_SERVER} as MAJOR.MINOR.PATCH: '{answer}'")


@pytest.mark.parametrize("answer", _NOT_A_VERSION)
def test_the_uploader_build_stops_at_an_answer_that_is_no_version(checkout, answer):
    """On two lines the script went on with an empty version, and uploaded
    its two files under a key without one."""
    run = Run(checkout, UPLOADER_BUILD, read=answer)
    run.assert_stopped_before_any_write(
        f"❌ ERROR: Could not parse the latest version of {UPLOADER} as MAJOR.MINOR.PATCH: '{answer}'")


# --- bash gives up the publish ---------------------------------------------

@pytest.mark.parametrize("script", [PORTAL_BUILD, GDK_BUILD])
def test_a_build_script_does_not_report_success_when_bash_gives_up_its_publish(built, script):
    """The scripts went on behind the block: they tagged the component,
    printed that all components were published and ended with status 0, and
    portal-build.sh printed a result line with an empty version."""
    _write_executable(built / "bin" / "cut", _STUB_CUT_NO_NUMBER)
    run = _build(built, script, read="1.0.100")
    run.assert_stopped_before_any_write(f"✗ The publish step ended before {LOCAL_SERVER} was published")


def test_the_uploader_build_does_not_go_on_without_a_version(checkout):
    _write_executable(checkout / "bin" / "cut", _STUB_CUT_NO_NUMBER)
    run = Run(checkout, UPLOADER_BUILD, read="1.7.0")
    run.assert_stopped_before_any_write("❌ ERROR: Could not work out the version to publish")


# --- A publish that happens ------------------------------------------------

@pytest.mark.parametrize("script", [PORTAL_BUILD, GDK_BUILD])
def test_a_build_script_that_publishes_to_ecr_and_s3_ends_with_status_0(built, script):
    pytest.importorskip("yaml")
    run = _build(built, script, read="1.0.100")
    assert run.rc == 0, run.out
    assert "Publishing version: 1.0.101" in run.lines, run.out
    assert f"✓ Component published successfully (ECR + S3): {LOCAL_SERVER} v1.0.101" in run.lines, run.out
    assert ALL_PUBLISHED in run.lines, run.out
    images = [f"{REGISTRY}/dda/flask-app:arm64JP6-1.0.101", f"{REGISTRY}/dda/react-webapp:arm64JP6-1.0.101"]
    assert [call for call in run.writes if call.startswith("docker push ")] == [
        f"docker push {image}" for image in images], run.calls
    assert len([call for call in run.writes if "create-component-version" in call]) == 1, run.calls
    if script == PORTAL_BUILD:
        assert run.lines[-1] == (
            RESULT_LINE + '{"component_name":"%s","published_version":"1.0.101","pushed_image_refs":["%s","%s"]}'
            % (LOCAL_SERVER, images[0], images[1])), run.out


@pytest.mark.parametrize("script", [PORTAL_BUILD, GDK_BUILD])
def test_a_build_script_that_publishes_with_gdk_ends_with_status_0(built_small, script):
    run = _build(built_small, script)
    assert run.rc == 0, run.out
    assert "✓ Component published successfully" in run.lines, run.out
    assert ALL_PUBLISHED in run.lines, run.out
    assert "gdk component publish" in run.writes, run.calls
    if script == PORTAL_BUILD:
        assert run.lines[-1] == (
            RESULT_LINE + '{"component_name":"%s","published_version":"1.0.7","pushed_image_refs":[]}'
            % LOCAL_SERVER), run.out


# --- The tag step of the uploader's build ----------------------------------

@pytest.mark.parametrize("components", [1, 100, 101, 239], ids=lambda count: f"{count} private component(s)")
def test_the_uploader_build_tags_its_component_in_an_account_of_any_size(checkout, components):
    """With 101 components the lookup gave "None" and the ARN on two lines,
    and with 239 three lines. The script handed them to tag-resource as one
    resource ARN, printed that it could not tag the component, and reported
    success."""
    run = Run(checkout, UPLOADER_BUILD, read="1.7.0", components=components)
    assert run.rc == 0, run.out
    assert "Publishing version: 1.8.0" in run.lines, run.out
    assert [call for call in run.calls if call.startswith("aws greengrassv2 tag-resource ")] == [
        f"aws greengrassv2 tag-resource --resource-arn {UPLOADER_ARN} --tags dda-portal:managed=true"
        f" --region {REGION}"], run.calls
    assert "✓ Component tagged successfully" in run.lines, run.out
    assert "✅ Component Published Successfully!" in run.lines, run.out
