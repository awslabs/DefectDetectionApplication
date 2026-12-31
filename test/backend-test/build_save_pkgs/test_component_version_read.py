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
"""The publish scripts' read of the newest registered version of a component.

``portal-build.sh``, ``gdk-component-build-and-publish.sh``,
``publish-ecr-only.sh`` and ``build-inference-uploader.sh`` work out the
version to publish from the newest registered one, which they read with
``aws greengrassv2 list-component-versions --query
'componentVersions[0].componentVersion' --output text``. The AWS CLI fetches
that list page by page, 100 versions to a page, and with ``--output text`` it
runs the query once on each page. So a component with more than 100 versions
gave the scripts one line for each page (``1.0.100``, then ``1.0.0``). The
arithmetic on the two lines failed, bash gave up the block that holds the
whole publish, and ``portal-build.sh`` ended with status 0 and an empty
version: nothing was published. The read needs ``--no-paginate``, which makes
the CLI ask for the first page alone. The service lists the greatest version
first, so the first entry of that page is the newest version.

* Each script runs as it is, in a temporary copy of what it reads before it
  publishes, with ``SKIP_BUILD=1`` where it would build. A stand-in ``aws``
  answers the calls that come before the read, and pages the list as the CLI
  does. It ends any other call with status 97, so a script gets as far as the
  version it has worked out and publishes nothing. That version has to be
  the successor of the newest one: for a component with no version, with one,
  with a full page of 100, with 101 and with 250.
* ``portal-build.sh`` reads the list a second time, for the version that
  ``gdk component publish`` has just registered, when the log of that command
  does not name it. The script gets there only after that command has run,
  so the test runs the lines of that read alone.

Runs under ``--noconftest``.
"""
import os
import shutil
import subprocess
import textwrap

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))

PORTAL_BUILD = "portal-build.sh"
GDK_BUILD = "gdk-component-build-and-publish.sh"
PUBLISH_ECR_ONLY = "publish-ecr-only.sh"
UPLOADER_BUILD = "build-inference-uploader.sh"
GUARD = os.path.join("scripts", "s3-bucket-owner-guard.sh")

LOCAL_SERVER = "aws.edgeml.dda.LocalServer.arm64JP6"
LOCAL_SERVER_RECIPE = "recipe-arm64-jp6.yaml"
UPLOADER = "aws.edgeml.dda.InferenceUploader"
ACCOUNT = "123456789012"
REGION = "us-east-1"

# How many versions the component has: none, one, a full page, the first
# number that takes a second page, and three pages.
COUNTS = [0, 1, 100, 101, 250]

# Variables that must not reach a script from the caller's shell.
_SCRUBBED = (
    "AWS_REGION", "AWS_DEFAULT_REGION", "SKIP_BUILD", "SKIP_PUBLISH", "EVENT_BUS", "BUILD_JOB_ID",
    "ATTEMPT_ID", "BUILD_INFERENCE_UPLOADER", "COMPONENT_VERSION_OVERRIDE",
)

# Answers what the scripts ask before they read the newest version: the
# account, the region and the owner of the component bucket. The registered
# versions stand in $STUB_VERSIONS, one to a line, the greatest first. The
# list is paged as AWS CLI 2 pages it for `--output text` (its user guide,
# "Setting the output format"): the query runs once on each page of 100
# versions and prints one line for each, and `--no-paginate` ends the call
# after the first page. Any other call is a script that went further than
# these tests let it.
_STUB_AWS = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB_AWS_LOG"
case "$1 $2" in
    "sts get-caller-identity")
        case " $* " in
            *" --query Account "*) echo "123456789012" ;;
            *) echo '{"Account": "123456789012"}' ;;
        esac
        exit 0 ;;
    "configure get") echo "us-east-1"; exit 0 ;;
    "configure export-credentials") exit 1 ;;
    "s3api head-bucket") exit 0 ;;
    "greengrassv2 list-component-versions")
        shift 2
        paginate=1; query=""; output=""
        while [ $# -gt 0 ]; do
            case "$1" in
                --arn|--region) shift ;;
                --query) query="$2"; shift ;;
                --output) output="$2"; shift ;;
                --no-paginate) paginate=0 ;;
                *) echo "stub aws: list-component-versions: the stub does not model $1" >&2; exit 97 ;;
            esac
            shift
        done
        if [ "$query" != "componentVersions[0].componentVersion" ] || [ "$output" != "text" ]; then
            echo "stub aws: list-component-versions: the stub models the first version as text only" >&2
            exit 97
        fi
        versions=()
        while IFS= read -r version; do versions+=("$version"); done < "$STUB_VERSIONS"
        first=0
        while :; do
            echo "${versions[first]:-None}"
            first=$((first + 100))
            [ "$paginate" = 1 ] && [ "$first" -lt "${#versions[@]}" ] || break
        done
        exit 0 ;;
esac
echo "stub aws: unexpected call: $*" >&2
exit 97
"""

# publish-ecr-only.sh asks whether the two images exist before it reads the
# version. Nothing else of docker runs.
_STUB_DOCKER = r"""#!/bin/sh
if [ "$1 $2" = "image inspect" ]; then exit 0; fi
echo "stub docker: must not run in this test: $*" >&2
exit 97
"""

_STUB_REFUSE = r"""#!/bin/sh
echo "stub $(basename "$0"): must not run in this test: $*" >&2
exit 97
"""


def _read(rel):
    with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _write_executable(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o700)


def _count_id(count):
    return f"{count} version(s)"


def _versions(count, form):
    """``count`` registered versions as the service lists them, the greatest
    first. ``form`` says which number of the version counts up."""
    return [form.format(number) for number in range(count - 1, -1, -1)]


def _env(checkout, versions, **extra):
    (checkout / "versions").write_text("".join(version + "\n" for version in versions), encoding="utf-8")
    (checkout / "aws-calls.log").write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED}
    env.update({"PATH": f"{checkout / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "STUB_AWS_LOG": str(checkout / "aws-calls.log"),
                "STUB_VERSIONS": str(checkout / "versions")})
    env.update(extra)
    return env


@pytest.fixture
def checkout(tmp_path):
    """What the four scripts read before they publish, without a build."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "bin").mkdir()
    for rel in (PORTAL_BUILD, GDK_BUILD, PUBLISH_ECR_ONLY, UPLOADER_BUILD, GUARD, LOCAL_SERVER_RECIPE):
        shutil.copy(os.path.join(REPO_ROOT, rel), root / rel)
    # publish-ecr-only.sh looks for the staging directory of a build.
    (root / "custom-build" / LOCAL_SERVER).mkdir(parents=True)
    # build-inference-uploader.sh uploads these two first.
    artifacts = root / "inference-uploader" / "artifacts"
    artifacts.mkdir(parents=True)
    (artifacts / "inference_uploader.py").write_text("print('uploader')\n", encoding="utf-8")
    (artifacts / "requirements.txt").write_text("boto3\n", encoding="utf-8")
    _write_executable(root / "bin" / "aws", _STUB_AWS)
    _write_executable(root / "bin" / "docker", _STUB_DOCKER)
    _write_executable(root / "bin" / "gdk", _STUB_REFUSE)
    return root


@pytest.fixture
def built(checkout):
    """The checkout after a build whose zip is over the 2 GB that Greengrass
    takes as one artifact. portal-build.sh and
    gdk-component-build-and-publish.sh then publish the images to ECR, and
    that path is the one that reads the newest version. The zip is a hole of
    that size: it takes no room on the disk."""
    folder = checkout / "greengrass-build" / "artifacts" / LOCAL_SERVER / "NEXT_PATCH"
    folder.mkdir(parents=True)
    artifact = folder / f"{LOCAL_SERVER}-aarch64.zip"
    with open(artifact, "wb") as fh:
        fh.truncate(2 * 1024 ** 3 + 1)
    yield checkout
    artifact.unlink()


class Run:
    def __init__(self, checkout, script, args, versions, **extra):
        proc = subprocess.run(
            ["bash", script] + list(args), cwd=str(checkout), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120, env=_env(checkout, versions, **extra))
        self.rc = proc.returncode
        self.out = proc.stdout + proc.stderr
        self.lines = self.out.splitlines()
        self.aws_calls = (checkout / "aws-calls.log").read_text(encoding="utf-8").splitlines()

    def assert_read_once_then_stopped_at(self, call, rc):
        """The script read the list once, and the stub ended it at ``call``,
        the first call of the publish."""
        reads = [index for index, line in enumerate(self.aws_calls)
                 if line.startswith("greengrassv2 list-component-versions ")]
        assert len(reads) == 1, self.aws_calls
        assert self.aws_calls[reads[0] + 1:] == [call], self.aws_calls
        assert self.rc == rc, self.out


ECR_LOGIN = f"ecr get-login-password --region {REGION}"


@pytest.mark.parametrize("count", COUNTS, ids=_count_id)
@pytest.mark.parametrize("script", [PORTAL_BUILD, GDK_BUILD])
def test_a_build_script_publishes_the_successor_of_the_newest_version(built, script, count):
    """With 101 versions the scripts printed no version at all: the line
    that works it out stopped at "syntax error in expression", and both
    scripts went on to their last line and ended with status 0."""
    run = Run(built, script, ["aarch64", "6"], _versions(count, "1.0.{}"), SKIP_BUILD="1")
    assert f"Publishing version: 1.0.{count}" in run.lines, run.out
    run.assert_read_once_then_stopped_at(ECR_LOGIN, rc=97)


@pytest.mark.parametrize("count", COUNTS, ids=_count_id)
def test_publish_ecr_only_publishes_the_successor_of_the_newest_version(checkout, count):
    versions = _versions(count, "1.0.{}")
    run = Run(checkout, PUBLISH_ECR_ONLY, [LOCAL_SERVER], versions)
    newest = versions[0] if versions else "None"
    assert f"Latest registered: {newest}; publishing version: 1.0.{count}" in run.lines, run.out
    run.assert_read_once_then_stopped_at(ECR_LOGIN, rc=97)


@pytest.mark.parametrize("count", COUNTS, ids=_count_id)
def test_the_uploader_build_publishes_the_next_minor_version(checkout, count):
    """This script counts the minor number up. With 101 versions it went on
    with an empty version, and uploaded its two files under a key without
    one."""
    run = Run(checkout, UPLOADER_BUILD, [], _versions(count, "1.{}.0"))
    assert f"Publishing version: 1.{count}.0" in run.lines, run.out
    bucket = f"dda-component-{REGION}-{ACCOUNT}"
    key = f"{UPLOADER}/1.{count}.0/inference_uploader.py"
    run.assert_read_once_then_stopped_at(
        f"s3api put-object --bucket {bucket} --key {key} --body inference-uploader/artifacts/inference_uploader.py"
        f" --region {REGION} --expected-bucket-owner {ACCOUNT}", rc=1)


def _published_version_fallback():
    """portal-build.sh's second read of the list: the ``if`` that makes the
    read, down to its ``fi``. It takes the answer for the version when the
    answer is one, and leaves the version empty when the answer is ``None``."""
    lines = _read(PORTAL_BUILD).split("\n")
    starts = [index for index, line in enumerate(lines)
              if line.strip().startswith("if LATEST_VERSION=$(aws greengrassv2 list-component-versions")]
    assert len(starts) == 1, starts
    indent = lines[starts[0]][:len(lines[starts[0]]) - len(lines[starts[0]].lstrip())]
    end = lines.index(indent + "fi", starts[0])
    block = lines[starts[0]:end + 1]
    assert 'PUBLISHED_VERSION="$LATEST_VERSION"' in [line.strip() for line in block], block
    return textwrap.dedent("\n".join(block))


@pytest.mark.parametrize("count", COUNTS, ids=_count_id)
def test_portal_build_reports_the_newest_version_when_the_gdk_log_names_none(checkout, count):
    """The value goes into the one line that reports the result of a Build
    Fleet job, as "published_version". With 101 versions it held two lines,
    and so cut that line in two."""
    versions = _versions(count, "1.0.{}")
    script = "\n".join([
        f"PUB_REGION={REGION} PUB_ACCOUNT_ID={ACCOUNT} COMPONENT_NAME={LOCAL_SERVER}",
        _published_version_fallback(),
        'printf "%s" "$PUBLISHED_VERSION"',
    ])
    proc = subprocess.run(["bash", "-c", script], cwd=str(checkout), capture_output=True, text=True,
                          timeout=60, env=_env(checkout, versions))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == (versions[0] if versions else ""), proc.stdout
