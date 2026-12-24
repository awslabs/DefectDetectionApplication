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
"""Lifecycle parity of the amd64Nvidia LocalServer variant
(llamacpp-engine-support, Stage 2).

The amd64Nvidia recipe has the health-gated lifecycle of the other LocalServer
variants (edge-deploy-reliability, Defects B and E). Startup records
STARTUP_EPOCH, runs the four host scripts, starts the project with
`up -d --no-build --force-recreate --wait --wait-timeout 600` and gates RUNNING
on `compose_lifecycle.sh verify-fresh`. Shutdown runs `down` and then waits,
bounded, until the project reports zero containers. The Compose service
`backend_generic_nvidia` takes the restart policy, stop grace period and
healthcheck of `backend_generic`, and `Dockerfile.x86_64_nvidia` copies the
healthcheck helper to /healthcheck.py.

The existing lifecycle suites list four recipes and expect
`${DOCKER_PROFILE:-<default>}` on the down line. This variant uses the literal
profile `generic_nvidia` in every call, because get_nvidia_libs_versions.sh
writes DOCKER_PROFILE=generic on every x86 host, so it has its own file.

Unlike recipe-amd64.yaml, the up line ends with `|| exit 1`. Greengrass runs
the script with `sh -c` and no `-e`, so the script's status is that of its last
command, verify-fresh, which passes a freshly started container whatever its
health. The behaviour tests run the recipe's own Startup script under `sh -c`,
with a stubbed `docker` first on PATH, no-op host scripts and the real
compose_lifecycle.sh.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4**

The arm64Nvidia recipe (arm64-nvidia-support, Property 6: Recipe lifecycle
parity). `recipe-arm64-nvidia.yaml` is for arm64 hosts with an NVIDIA GPU and
no Jetson Linux. Its Install, Startup and Shutdown blocks are those of
`recipe-amd64-nvidia.yaml` with the component name and the architecture suffix
replaced, so what the tests above show of this lifecycle holds for it. Its
header and configuration are those of `recipe-arm64-jp7.yaml`, whose image it
carries. The tests of the last section compare the three recipes. They are in
this file because the build gate workflow runs it by name.

**Validates (arm64-nvidia-support): Requirements 3.1, 3.2, 3.3, 3.4, 3.5**

Run (finite, non-watch):
    python3 -m pytest test/backend-test/deploy_reliability/test_amd64_nvidia_lifecycle_parity.py \
        -p no:cacheprovider --noconftest -q
"""
import os
import re
import shutil
import stat
import subprocess
import textwrap
import time

import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))

RECIPE_NAME = "recipe-amd64-nvidia.yaml"
RECIPE_PATH = os.path.join(REPO_ROOT, RECIPE_NAME)
COMPOSE_PATH = os.path.join(REPO_ROOT, "src", "docker-compose.yaml")
DOCKERFILE_PATH = os.path.join(
    REPO_ROOT, "src", "backend", "Dockerfile.x86_64_nvidia")
HELPER_PATH = os.path.join(
    REPO_ROOT, "src", "host_scripts", "compose_lifecycle.sh")

COMPONENT = "aws.edgeml.dda.LocalServer.amd64Nvidia"
ARTIFACTS_PLACEHOLDER = "{artifacts:decompressedPath}"
#: The component's directory inside its unpacked artifact.
COMPONENT_SUBDIR = COMPONENT + "-x86_64/custom-build/" + COMPONENT
COMPONENT_DIR = ARTIFACTS_PLACEHOLDER + "/" + COMPONENT_SUBDIR
DDA_ENV_PATH = "/tmp/.dda.env"

#: The host scripts Startup runs, in order, before the compose up.
HOST_SCRIPTS = (
    "setup_dda_users.sh",
    "get_nvidia_libs_versions.sh",
    "setup_paths.sh",
    "configure_usb.sh",
)

#: SetEnv of the Run block that Startup replaced.
EXPECTED_SET_ENV = {
    "COMPONENT_WORK_PATH": "{work:path}",
    "KERNEL_ROOT_PATH": "{kernel:rootPath}",
    "INFERENCE_COMPONENT_DECOMPRESED_PATH":
        "{aws.edgeml.dda.InferenceApp:artifacts:decompressedPath}",
    "LOCAL_SERVER_COMPONENT_DECOMPRESSED_PATH":
        ARTIFACTS_PLACEHOLDER + "/" + COMPONENT + "-x86_64",
}

UP_PATTERN = r"docker\s+compose\b.*\bup\b"
DOWN_PATTERN = r"docker\s+compose\b.*\bdown\b"


def _lifecycle():
    with open(RECIPE_PATH, encoding="utf-8") as f:
        recipe = yaml.safe_load(f)
    manifests = recipe.get("Manifests") or []
    assert len(manifests) == 1, (
        "{}: expected one manifest, found {}".format(
            RECIPE_NAME, len(manifests)))
    return manifests[0].get("Lifecycle") or {}


def _startup():
    lifecycle = _lifecycle()
    assert "Startup" in lifecycle, (
        "{} has no Startup block".format(RECIPE_NAME))
    return lifecycle["Startup"]


def _shutdown():
    lifecycle = _lifecycle()
    assert "Shutdown" in lifecycle, (
        "{} has no Shutdown block".format(RECIPE_NAME))
    return lifecycle["Shutdown"]


def _script_commands(script):
    """Every logical command of a lifecycle script (lines split on ';')."""
    commands = []
    for raw_line in script.splitlines():
        for part in raw_line.split(";"):
            part = part.strip()
            if part:
                commands.append(part)
    return commands


def _first_index(commands, pattern):
    for i, command in enumerate(commands):
        if re.search(pattern, command):
            return i
    return None


# ---------------------------------------------------------------------------
# Recipe structure
# ---------------------------------------------------------------------------

def test_startup_replaces_run():
    """The attached Run block is gone. Startup runs privileged with a 900 s
    timeout (Greengrass's 120 s default is far below a cold device boot) and
    keeps the four SetEnv variables of the old Run block."""
    lifecycle = _lifecycle()
    assert "Run" not in lifecycle, (
        "{} still has a Run block: Greengrass reports RUNNING while it "
        "runs, whatever the backend's health".format(RECIPE_NAME))
    startup = _startup()
    assert startup.get("RequiresPrivilege") is True
    assert startup.get("Timeout") == 900, (
        "Startup Timeout is {!r}, expected 900".format(
            startup.get("Timeout")))
    assert startup.get("SetEnv") == EXPECTED_SET_ENV


def test_startup_runs_host_scripts_then_health_gated_up():
    """STARTUP_EPOCH comes first, then the four host scripts in order, then
    the one compose up with the health gate. The up ends with `|| exit 1`:
    without it the script's status is verify-fresh's, which is 0 for a
    freshly recreated backend that never became healthy."""
    commands = _script_commands(_startup().get("Script") or "")
    assert commands, "Startup has no script"
    assert commands[0] == "STARTUP_EPOCH=$(date +%s)", (
        "the first Startup command is {!r}, expected "
        "STARTUP_EPOCH=$(date +%s)".format(commands[0]))

    script_indexes = [
        _first_index(commands, r"^bash\s+{}/host_scripts/{}$".format(
            re.escape(COMPONENT_DIR), re.escape(name)))
        for name in HOST_SCRIPTS]
    assert script_indexes == [1, 2, 3, 4], (
        "the host scripts {} are not commands 1 to 4 of Startup, in order, "
        "under {}/host_scripts: found at {}".format(
            HOST_SCRIPTS, COMPONENT_DIR, script_indexes))

    up_indexes = [i for i, c in enumerate(commands)
                  if re.search(UP_PATTERN, c)]
    assert len(up_indexes) == 1, (
        "Startup runs {} `docker compose ... up` commands, expected one"
        .format(len(up_indexes)))
    up_index = up_indexes[0]
    assert up_index > script_indexes[-1], (
        "the compose up runs before the host scripts")

    invocation, separator, tail = commands[up_index].partition("||")
    tokens = invocation.split()
    flags = tokens[tokens.index("up") + 1:]
    for flag in ("-d", "--no-build", "--force-recreate", "--wait"):
        assert flag in flags, (
            "the compose up lacks {}: {!r}".format(flag, commands[up_index]))
    assert "--wait-timeout" in flags, (
        "the compose up lacks --wait-timeout: {!r}".format(
            commands[up_index]))
    wait_timeout = flags[flags.index("--wait-timeout") + 1:][:1]
    assert wait_timeout == ["600"], (
        "--wait-timeout is {}, expected 600".format(wait_timeout))
    assert separator and tail.strip() == "exit 1", (
        "the compose up does not end with `|| exit 1`: {!r}. A failed "
        "`--wait` must end Startup; verify-fresh, the last command, passes "
        "a freshly recreated backend whatever its health".format(
            commands[up_index]))


def test_verify_fresh_is_the_last_startup_command():
    """verify-fresh runs after the up, is anchored to $STARTUP_EPOCH, is the
    last command (so its status is the script's) and is not best-effort."""
    commands = _script_commands(_startup().get("Script") or "")
    up_index = _first_index(commands, UP_PATTERN)
    fresh_index = _first_index(
        commands, r"compose_lifecycle\.sh\s+verify-fresh\s+\$STARTUP_EPOCH\s+--\s")
    assert fresh_index is not None, (
        "Startup runs no `compose_lifecycle.sh verify-fresh $STARTUP_EPOCH "
        "-- ...`")
    assert up_index is not None and fresh_index > up_index, (
        "verify-fresh must run after the compose up")
    assert fresh_index == len(commands) - 1, (
        "verify-fresh is not the last Startup command: {!r} follows it"
        .format(commands[fresh_index + 1:]))
    assert "||" not in commands[fresh_index], (
        "verify-fresh is best-effort: {!r}. A stale container must fail "
        "Startup".format(commands[fresh_index]))


def test_shutdown_downs_then_waits_for_zero_containers():
    """Shutdown runs privileged with a 300 s timeout, above the 240 s bound
    of wait-empty, and waits only after the down."""
    shutdown = _shutdown()
    assert shutdown.get("RequiresPrivilege") is True
    assert shutdown.get("Timeout") == 300, (
        "Shutdown Timeout is {!r}, expected 300".format(
            shutdown.get("Timeout")))
    commands = _script_commands(shutdown.get("Script") or "")
    down_index = _first_index(commands, DOWN_PATTERN)
    wait_index = _first_index(
        commands, r"compose_lifecycle\.sh\s+wait-empty\s+240\s+--\s")
    assert down_index is not None, (
        "Shutdown runs no `docker compose ... down`")
    assert wait_index is not None, (
        "Shutdown runs no `compose_lifecycle.sh wait-empty 240 -- ...`")
    assert down_index < wait_index, (
        "wait-empty must follow the compose down")


def test_every_compose_call_uses_the_generic_nvidia_profile():
    """The up, verify-fresh, down and wait-empty calls name the literal
    profile generic_nvidia and this variant's compose file. The host script
    writes DOCKER_PROFILE=generic on x86 hosts, which would select the CPU
    backend service."""
    text = (_startup().get("Script") or "") + (
        _shutdown().get("Script") or "")
    assert re.findall(r"--profile\s+(\S+)", text) == (
        ["generic_nvidia"] * 4)
    assert re.findall(r"\s-f\s+(\S+)", text) == (
        [COMPONENT_DIR + "/docker-compose.yaml"] * 4)


# ---------------------------------------------------------------------------
# Compose service and Dockerfile
# ---------------------------------------------------------------------------

def test_compose_service_takes_the_backend_generic_lifecycle_keys():
    """backend_generic_nvidia has the healthcheck that `up --wait` blocks on,
    the 120 s stop grace and the `always` restart policy of
    backend_generic."""
    with open(COMPOSE_PATH, encoding="utf-8") as f:
        services = yaml.safe_load(f)["services"]
    generic = services["backend_generic"]
    nvidia = services["backend_generic_nvidia"]
    for key in ("healthcheck", "stop_grace_period", "restart"):
        assert key in nvidia, (
            "backend_generic_nvidia has no {}".format(key))
        assert nvidia[key] == generic.get(key), (
            "backend_generic_nvidia {} is {!r}, backend_generic has {!r}"
            .format(key, nvidia[key], generic.get(key)))
    assert nvidia["restart"] == "always"


def test_dockerfile_copies_the_healthcheck_helper_to_root():
    """The compose healthcheck runs `python3 /healthcheck.py`. The image sets
    no WORKDIR, so `COPY healthcheck.py ./` puts the file at /."""
    with open(DOCKERFILE_PATH, encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    assert "COPY healthcheck.py ./" in lines, (
        "Dockerfile.x86_64_nvidia does not copy healthcheck.py")
    workdirs = [line for line in lines
                if re.match(r"WORKDIR\b", line, re.IGNORECASE)]
    assert not workdirs, (
        "Dockerfile.x86_64_nvidia sets {}: healthcheck.py would not land at "
        "/healthcheck.py".format(workdirs))


# ---------------------------------------------------------------------------
# Startup behaviour under `sh -c`, as Greengrass runs it
# ---------------------------------------------------------------------------

#: Container ID the stubbed `compose ps` reports.
CONTAINER_ID = "0123456789ab"

_STUB_DOCKER_TEMPLATE = textwrap.dedent("""\
    #!/usr/bin/env bash
    # Stubbed docker CLI: appends each call's arguments to the log.
    # `compose ... up` exits {up_rc}, `compose ... ps` reports one
    # container, and `inspect` reports its StartedAt.
    printf '%s\\n' "$*" >> "{log_path}"
    if [ "${{1:-}}" = "compose" ]; then
        for arg in "$@"; do
            case "$arg" in
                up) exit {up_rc} ;;
                ps) echo "{container_id}"; exit 0 ;;
            esac
        done
        exit 0
    fi
    if [ "${{1:-}}" = "inspect" ]; then
        echo "{started_at}"
        exit 0
    fi
    exit 0
    """)


def _make_stub_docker(tmp_path, up_rc, started_at):
    """Install a stubbed `docker` in tmp_path/bin and return an env whose
    PATH resolves it first, and the path of its call log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_path = tmp_path / "docker-calls.log"
    stub = bin_dir / "docker"
    stub.write_text(_STUB_DOCKER_TEMPLATE.format(
        log_path=str(log_path),
        up_rc=up_rc,
        container_id=CONTAINER_ID,
        started_at=started_at,
    ))
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP
               | stat.S_IXOTH)
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return env, log_path


def _stage_artifacts(tmp_path):
    """The component's unpacked artifact: no-op host scripts and a copy of
    the real compose_lifecycle.sh."""
    artifacts = tmp_path / "artifacts"
    host_scripts = artifacts / COMPONENT_SUBDIR / "host_scripts"
    host_scripts.mkdir(parents=True)
    for name in HOST_SCRIPTS:
        (host_scripts / name).write_text("#!/usr/bin/env bash\nexit 0\n")
    shutil.copyfile(HELPER_PATH, str(host_scripts / "compose_lifecycle.sh"))
    return artifacts


def _run_startup(tmp_path, up_rc, started_offset_seconds):
    """Run the recipe's Startup script with `sh -c`. The stubbed container's
    StartedAt is now plus started_offset_seconds. Returns the result and the
    logged docker calls, each split into its arguments."""
    script = _startup().get("Script") or ""
    assert ARTIFACTS_PLACEHOLDER in script and DDA_ENV_PATH in script
    artifacts = _stage_artifacts(tmp_path)
    env_file = tmp_path / "dda.env"
    env_file.write_text("DOCKER_PROFILE=generic\n")
    script = script.replace(ARTIFACTS_PLACEHOLDER, str(artifacts))
    script = script.replace(DDA_ENV_PATH, str(env_file))
    started_at = time.strftime(
        "%Y-%m-%dT%H:%M:%S.000000000Z",
        time.gmtime(time.time() + started_offset_seconds))
    env, log_path = _make_stub_docker(tmp_path, up_rc, started_at)
    result = subprocess.run(
        ["sh", "-c", script], env=env, cwd=str(tmp_path),
        capture_output=True, text=True, timeout=120)
    calls = []
    if log_path.exists():
        calls = [line.split() for line in log_path.read_text().splitlines()]
    return result, calls


def _calls_with(calls, argument):
    return [call for call in calls if argument in call]


def test_startup_fails_when_the_backend_never_becomes_healthy(tmp_path):
    """`up --wait` exits non-zero (a service never passed its healthcheck)
    while the recreated container is fresh: Startup exits non-zero and
    verify-fresh never runs."""
    result, calls = _run_startup(tmp_path, up_rc=1, started_offset_seconds=60)
    assert _calls_with(calls, "up"), (
        "the Startup script never ran `docker compose ... up`: {}".format(
            calls))
    assert result.returncode != 0, (
        "Startup exited 0 after `up --wait` failed: Greengrass would report "
        "RUNNING over an unhealthy backend (stderr: {!r})".format(
            result.stderr))
    assert not _calls_with(calls, "ps"), (
        "Startup went on to verify-fresh after `up --wait` failed: {}"
        .format(calls))


def test_startup_succeeds_over_a_healthy_fresh_backend(tmp_path):
    """`up --wait` exits 0 and the container started after STARTUP_EPOCH:
    Startup exits 0 after verify-fresh, and the up names the
    generic_nvidia profile."""
    result, calls = _run_startup(tmp_path, up_rc=0, started_offset_seconds=60)
    assert result.returncode == 0, (
        "Startup exited {} over a healthy fresh backend (stderr: {!r})"
        .format(result.returncode, result.stderr))
    up_calls = _calls_with(calls, "up")
    assert len(up_calls) == 1, up_calls
    up_call = up_calls[0]
    assert up_call[up_call.index("--profile") + 1] == "generic_nvidia", (
        "the compose up does not name the generic_nvidia profile: {}".format(
            up_call))
    assert _calls_with(calls, "ps") and _calls_with(calls, "inspect"), (
        "verify-fresh did not inspect the project's containers: {}".format(
            calls))


def test_startup_fails_over_a_stale_container(tmp_path):
    """`up --wait` exits 0 but the container started an hour before this
    Startup: verify-fresh fails Startup."""
    result, calls = _run_startup(
        tmp_path, up_rc=0, started_offset_seconds=-3600)
    assert _calls_with(calls, "inspect"), (
        "verify-fresh did not inspect the project's containers: {}".format(
            calls))
    assert result.returncode != 0, (
        "Startup exited 0 over a container that started before it")


# ---------------------------------------------------------------------------
# The arm64Nvidia recipe (arm64-nvidia-support, Property 6)
# ---------------------------------------------------------------------------

ARM64_NVIDIA_RECIPE_NAME = "recipe-arm64-nvidia.yaml"
ARM64_NVIDIA_COMPONENT = "aws.edgeml.dda.LocalServer.arm64Nvidia"
JP7_RECIPE_NAME = "recipe-arm64-jp7.yaml"
JP7_COMPONENT = "aws.edgeml.dda.LocalServer.arm64JP7"
LIFECYCLE_BLOCKS = ("Install", "Startup", "Shutdown")


def _recipe(name):
    with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as f:
        return yaml.safe_load(f)


def _only_manifest(name):
    manifests = _recipe(name).get("Manifests") or []
    assert len(manifests) == 1, (
        "{}: expected one manifest, found {}".format(name, len(manifests)))
    return manifests[0]


def _replaced(value, replacements):
    """`value` with each (old, new) pair applied to every string in it,
    mapping keys included (an access-control policy id is a key)."""
    if isinstance(value, str):
        for old, new in replacements:
            value = value.replace(old, new)
        return value
    if isinstance(value, dict):
        return {_replaced(key, replacements): _replaced(item, replacements)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_replaced(item, replacements) for item in value]
    return value


def _arm64_nvidia_scripts():
    lifecycle = _only_manifest(ARM64_NVIDIA_RECIPE_NAME)["Lifecycle"]
    return {block: lifecycle[block].get("Script") or ""
            for block in LIFECYCLE_BLOCKS}


def test_arm64_nvidia_lifecycle_is_the_amd64_nvidia_lifecycle():
    """Property 6: the Install, Startup and Shutdown blocks (privilege,
    timeouts, SetEnv and scripts) equal those of recipe-amd64-nvidia.yaml
    after the component name and the architecture suffix are replaced, and
    the lifecycle has no other block.

    **Validates: Requirements 3.2, 3.3, 3.4** (arm64-nvidia-support)"""
    amd64 = _only_manifest(RECIPE_NAME)["Lifecycle"]
    arm64 = _only_manifest(ARM64_NVIDIA_RECIPE_NAME)["Lifecycle"]
    assert sorted(arm64) == sorted(LIFECYCLE_BLOCKS) == sorted(amd64)
    replacements = ((COMPONENT, ARM64_NVIDIA_COMPONENT), ("-x86_64", "-aarch64"))
    for block in LIFECYCLE_BLOCKS:
        assert arm64[block] == _replaced(amd64[block], replacements), (
            "{}: the {} block is not the one of {} with the component name "
            "and the architecture suffix replaced".format(
                ARM64_NVIDIA_RECIPE_NAME, block, RECIPE_NAME))
        assert COMPONENT not in str(arm64[block])
        assert "x86_64" not in str(arm64[block])


def test_arm64_nvidia_identity_platform_and_artifact():
    """**Validates: Requirements 3.1** (arm64-nvidia-support)"""
    recipe = _recipe(ARM64_NVIDIA_RECIPE_NAME)
    assert recipe["ComponentName"] == ARM64_NVIDIA_COMPONENT
    manifest = _only_manifest(ARM64_NVIDIA_RECIPE_NAME)
    assert manifest["Platform"] == {"os": "linux", "architecture": "aarch64"}
    assert manifest["Artifacts"] == [{
        "URI": "s3://BUCKET_NAME/COMPONENT_NAME/COMPONENT_VERSION/"
               + ARM64_NVIDIA_COMPONENT + "-aarch64.zip",
        "Unarchive": "ZIP",
    }]


def test_arm64_nvidia_runs_no_jetson_step_and_names_its_profile():
    """The device has no Jetson Linux: no CSI camera service is installed or
    stopped. get_nvidia_libs_versions.sh writes DOCKER_PROFILE=tegra on an
    aarch64 host that has a CUDA toolkit and generic on one that has none, so
    no compose call may take the profile from that variable.

    **Validates: Requirements 3.3, 3.4** (arm64-nvidia-support)"""
    scripts = _arm64_nvidia_scripts()
    for block, script in scripts.items():
        assert "install_nvidia_csi_service.sh" not in script, block
        assert "nvidia-csi-capture" not in script, block
        assert "DOCKER_PROFILE" not in script, block
    text = scripts["Startup"] + scripts["Shutdown"]
    assert re.findall(r"--profile\s+(\S+)", text) == ["generic_nvidia"] * 4
    component_dir = "{}/{}-aarch64/custom-build/{}".format(
        ARTIFACTS_PLACEHOLDER, ARM64_NVIDIA_COMPONENT, ARM64_NVIDIA_COMPONENT)
    assert re.findall(r"\s-f\s+(\S+)", text) == (
        [component_dir + "/docker-compose.yaml"] * 4)


def test_arm64_nvidia_configuration_is_the_jp7_configuration():
    """The header and ComponentConfiguration are those of
    recipe-arm64-jp7.yaml, whose image the component carries, with the
    component name and the default station name replaced. So the
    DefaultConfiguration keys are the JP7 recipe's (no TextGenerationGpus:
    that key configures the llama.cpp GPU engine, which this image lacks),
    and every access-control policy id carries this component's name.

    **Validates: Requirements 3.5** (arm64-nvidia-support)"""
    jp7 = _recipe(JP7_RECIPE_NAME)
    arm64 = _recipe(ARM64_NVIDIA_RECIPE_NAME)
    replacements = ((JP7_COMPONENT, ARM64_NVIDIA_COMPONENT),
                    ("DDA_Station_ARM64_JP7", "DDA_Station_ARM64_NVIDIA"))
    assert arm64["ComponentConfiguration"] == _replaced(
        jp7["ComponentConfiguration"], replacements)
    for key in ("RecipeFormatVersion", "ComponentVersion", "ComponentPublisher",
                "ComponentDependencies"):
        assert arm64[key] == jp7[key], key
    default = arm64["ComponentConfiguration"]["DefaultConfiguration"]
    assert list(default) == list(
        jp7["ComponentConfiguration"]["DefaultConfiguration"])
    assert default["StationName"] == "DDA_Station_ARM64_NVIDIA"
    assert default["ComponentName"] == ARM64_NVIDIA_COMPONENT
    assert "TextGenerationGpus" not in default
    policy_ids = [policy_id
                  for policies in default["accessControl"].values()
                  for policy_id in policies]
    assert len(policy_ids) == 6, policy_ids
    for policy_id in policy_ids:
        assert policy_id.startswith(ARM64_NVIDIA_COMPONENT + ":"), policy_id
    assert JP7_COMPONENT not in str(arm64)
    assert "JP7" not in arm64["ComponentDescription"]
