# Copyright 2027 Amazon Web Services, Inc.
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
"""The Railgate_Unit of a JetPack 6 station: its script, its installer and
its unit file (``src/host_scripts/dda_gpu_railgate.sh``,
``install_gpu_railgate_service.sh`` and ``dda-gpu-railgate.service``;
rainier-vl-engine-support).

On a JetPack 6 station the GPU's driver starts with Railgating on. The unit
switches it off at every boot, before Docker starts, and the installer puts
the unit on the station, for the Install step of the JetPack 6 LocalServer
recipe. Root runs the unit's script, so the installer puts it where root
alone writes.

What is held here:

* the script, run against a sysfs of the test's own. It finds the GPU's
  device directory by the names of the Load_Watchdog, writes ``0`` to
  ``railgate_enable``, reads the switch and ``power/autosuspend_delay_ms``
  back and says what it read. Its exit code is 0 when it wrote and read back
  ``0``, 2 when the GPU's directory or the switch did not appear, 3 when the
  write did not end, 4 when the read back is not ``0``, and 5 when the
  LocalServer's artifacts are gone, after which it has disabled the unit and
  written nothing;
* the installer, run with stand-ins of ``install`` and ``systemctl`` first on
  the ``PATH``. Each call of ``install`` names the owner and the group
  ``root``, the mode 0755 for ``/usr/local/lib/dda`` and for the script, and
  the mode 0644 for the env file and the unit. The env file names the
  directory of the component's unarchived artifacts without its version. A
  unit that runs and fails leaves the installer at exit code 0 with the
  unit's status in its output, and a copy, a reload or an enable that fails
  makes it exit non-zero;
* the unit file: its ``ExecStart=`` is the script where the installer puts
  it, and its ``[Unit]`` section orders it before Docker and the two camera
  units.

Nothing here reaches the host. The script gets its sysfs, its env file and a
shorter wait through the three variables that it reads for this, and the two
programs that would change the host, ``install`` and ``systemctl``, are the
stand-ins. Needs bash and the coreutils, no image, no device and no network.
Two cases wait for the limit of the write, five and six seconds. Runs under
``--noconftest``.

**Validates: Requirements 19.1, 19.2, 19.12**

Run (finite, non-watch):

    python3 -m pytest test/backend-test/host_scripts/test_gpu_railgate_service.py \
        -q -p no:cacheprovider
"""
import ast
import configparser
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import namedtuple

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
HOST_SCRIPTS = os.path.join(REPO_ROOT, "src", "host_scripts")
SCRIPT = os.path.join(HOST_SCRIPTS, "dda_gpu_railgate.sh")
INSTALLER = os.path.join(HOST_SCRIPTS, "install_gpu_railgate_service.sh")
UNIT_FILE = os.path.join(HOST_SCRIPTS, "dda-gpu-railgate.service")
LOAD_WATCHDOG = os.path.join(REPO_ROOT, "src", "backend", "dda_triton", "load_watchdog.py")

UNIT = "dda-gpu-railgate.service"
#: Where the design puts what root runs for the unit, and the unit.
LIB_DIR = "/usr/local/lib/dda"
INSTALLED_SCRIPT = LIB_DIR + "/dda_gpu_railgate.sh"
INSTALLED_ENV_FILE = LIB_DIR + "/dda-gpu-railgate.env"
INSTALLED_UNIT = "/etc/systemd/system/" + UNIT
#: The one line of the env file that the script reads.
ENV_KEY = "DDA_LOCALSERVER_ARTIFACTS_DIR"

#: The script's exit codes.
WROTE, NO_SWITCH, WRITE_DID_NOT_END, NOT_OFF, COMPONENT_GONE = 0, 2, 3, 4, 5

Result = namedtuple("Result", "returncode stdout stderr seconds")


def read_text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def write_program(path, text):
    write_text(path, text)
    os.chmod(path, 0o755)


def run_program(argv, env, out_dir, limit_s=120):
    """Run a program to its end and give its exit code, what it wrote, and
    how long it took. Its output goes to files and not to pipes, and it runs
    in a process group of its own that is ended afterwards: a writer that
    the script leaves behind then holds nothing open and does not outlive
    the test."""
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "stdout")
    err_path = os.path.join(out_dir, "stderr")
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        started = time.monotonic()
        process = subprocess.Popen(
            argv, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
            start_new_session=True)
        # The program's end is awaited without taking its status, so that
        # its process id still names its group when the group is ended.
        ended = None
        while ended is None and time.monotonic() - started < limit_s:
            ended = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if ended is None:
                time.sleep(0.02)
        seconds = time.monotonic() - started
        os.killpg(process.pid, signal.SIGKILL)
        returncode = process.wait()
    assert ended is not None, "%r did not end within %d s" % (argv, limit_s)
    return Result(returncode, read_text(out_path), read_text(err_path), seconds)


# ---------------------------------------------------------------------------
# The stand-ins. Each writes its call as one line into the file that
# STANDIN_CALLS names: its own name and its arguments, with a tab between
# them. So the order of the calls of both programs is on record. The files of
# the directory that STANDIN_ANSWERS names say what a call answers.
# ---------------------------------------------------------------------------

#: systemctl(1). ``systemctl-<verb>.output`` is printed, and the call ends
#: with the status in ``systemctl-<verb>.status``, else with 0.
STANDIN_SYSTEMCTL = """\
#!/usr/bin/env bash
{ printf 'systemctl'; printf '\\t%s' "$@"; printf '\\n'; } >> "$STANDIN_CALLS"
verb="${1:-}"
if [ -f "$STANDIN_ANSWERS/systemctl-$verb.output" ]; then
    cat "$STANDIN_ANSWERS/systemctl-$verb.output"
fi
if [ -f "$STANDIN_ANSWERS/systemctl-$verb.status" ]; then
    exit "$(cat "$STANDIN_ANSWERS/systemctl-$verb.status")"
fi
exit 0
"""

#: install(1), for the options that the installer uses: ``-d``, ``-o``,
#: ``-g`` and ``-m``. What a call installs goes below the directory that
#: STANDIN_ROOT names and not below ``/``, with the mode of the call. A call
#: whose last argument is the line of ``install-fails`` fails and installs
#: nothing, as install(1) does when it cannot write there.
STANDIN_INSTALL = """\
#!/usr/bin/env bash
{ printf 'install'; printf '\\t%s' "$@"; printf '\\n'; } >> "$STANDIN_CALLS"
directory=0
mode=""
operands=()
while [ "$#" -gt 0 ]; do
    case "$1" in
        -d) directory=1; shift ;;
        -o|-g) shift 2 ;;
        -m) mode="$2"; shift 2 ;;
        *) operands+=("$1"); shift ;;
    esac
done
last="${operands[${#operands[@]}-1]}"
if [ -f "$STANDIN_ANSWERS/install-fails" ] \\
        && [ "$(cat "$STANDIN_ANSWERS/install-fails")" = "$last" ]; then
    echo "install: cannot create '$last': Permission denied" >&2
    exit 1
fi
if [ "$directory" -eq 1 ]; then
    mkdir -p "$STANDIN_ROOT$last" || exit 1
else
    mkdir -p "$(dirname "$STANDIN_ROOT$last")" || exit 1
    cp "${operands[0]}" "$STANDIN_ROOT$last" || exit 1
fi
if [ -n "$mode" ]; then
    chmod "$mode" "$STANDIN_ROOT$last" || exit 1
fi
exit 0
"""


class StandIns:
    """A directory of stand-ins that stands first on the ``PATH``, with the
    record of their calls and with their answers."""

    def __init__(self, directory):
        self.bin = os.path.join(directory, "bin")
        self.answers = os.path.join(directory, "answers")
        self.root = os.path.join(directory, "root")
        self.calls_file = os.path.join(directory, "calls")
        for path in (self.bin, self.answers, self.root):
            os.makedirs(path)
        self.add("systemctl", STANDIN_SYSTEMCTL)

    def add(self, name, text):
        write_program(os.path.join(self.bin, name), text)

    def answer(self, name, text):
        write_text(os.path.join(self.answers, name), text)

    def env(self, needed=("systemctl",)):
        """The environment of a run. It is given only when each program that
        would change the host is one of the stand-ins."""
        env = {name: value for name, value in os.environ.items()
               if not name.startswith("DDA_GPU_RAILGATE_")}
        env["PATH"] = self.bin + os.pathsep + env.get("PATH", "")
        env["STANDIN_CALLS"] = self.calls_file
        env["STANDIN_ANSWERS"] = self.answers
        env["STANDIN_ROOT"] = self.root
        for name in needed:
            assert shutil.which(name, path=env["PATH"]) == os.path.join(self.bin, name), (
                "%s is not the stand-in: the run would reach the host" % name)
        return env

    def calls(self, program=None):
        """The calls in their order, each as the list of its words behind the
        program's name: of one program, or of both with the name in front."""
        if not os.path.exists(self.calls_file):
            return []
        calls = [line.split("\t") for line in read_text(self.calls_file).splitlines()]
        if program is None:
            return calls
        return [call[1:] for call in calls if call[0] == program]


# ---------------------------------------------------------------------------
# The script
# ---------------------------------------------------------------------------

class Station:
    """What the script reads on a station, below one directory of the test's
    own: a sysfs, the unit's env file, and the directory of the LocalServer's
    unarchived artifacts with one version in it."""

    def __init__(self, directory):
        self.directory = str(directory)
        self.sysfs = os.path.join(self.directory, "sys")
        os.makedirs(os.path.join(self.sysfs, "class", "devfreq"))
        self.artifacts = os.path.join(self.directory, "artifacts-unarchived", "component")
        self.version = os.path.join(self.artifacts, "1.0.0")
        os.makedirs(self.version)
        self.env_file = os.path.join(self.directory, "dda-gpu-railgate.env")
        write_text(self.env_file, "%s=%s\n" % (ENV_KEY, self.artifacts))
        self.standins = StandIns(os.path.join(self.directory, "standins"))
        self.runs = 0

    def add_device(self, of_name, entry, railgate="1", delay="500", name_end="\x00"):
        """An entry of ``/sys/class/devfreq`` whose ``device`` is a link to a
        platform device, as the kernel has it, with the name of its
        device-tree node, and with the switch and the autosuspend delay where
        a content is given. Returns the device directory."""
        device = os.path.join(self.sysfs, "devices", "platform", entry)
        write_text(os.path.join(device, "of_node", "name"), of_name + name_end)
        if railgate is not None:
            write_text(os.path.join(device, "railgate_enable"), railgate + "\n")
        if delay is not None:
            write_text(os.path.join(device, "power", "autosuspend_delay_ms"), delay + "\n")
        devfreq = os.path.join(self.sysfs, "class", "devfreq", entry)
        os.makedirs(devfreq)
        os.symlink(device, os.path.join(devfreq, "device"))
        return device

    def add_gpu(self, of_name="gpu", **how):
        return self.add_device(of_name, "17000000." + of_name, **how)

    def run(self, wait_s=1, script=SCRIPT):
        """Run the script as the unit runs it, but for the three variables."""
        env = self.standins.env()
        env["DDA_GPU_RAILGATE_SYSFS"] = self.sysfs
        env["DDA_GPU_RAILGATE_ENV_FILE"] = self.env_file
        env["DDA_GPU_RAILGATE_WAIT_S"] = str(wait_s)
        self.runs += 1
        return run_program([script], env, os.path.join(self.directory, "run-%d" % self.runs))


def switch_of(device):
    return os.path.join(device, "railgate_enable")


def watchdog_gpu_node_names():
    """``GPU_NODE_NAMES`` of the Load_Watchdog, read from its source: the
    module imports the backend, which this test does not need."""
    for node in ast.parse(read_text(LOAD_WATCHDOG)).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "GPU_NODE_NAMES"
                for target in node.targets):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError("load_watchdog.py assigns no GPU_NODE_NAMES at its top level")


WATCHDOG_NAMES = watchdog_gpu_node_names()


@pytest.fixture
def station(tmp_path):
    return Station(tmp_path)


class TestTheScriptWritesAndReadsBack:

    def test_it_writes_0_reads_it_back_and_says_what_it_read(self, station):
        device = station.add_gpu(railgate="1", delay="2000")

        result = station.run()

        assert result.returncode == WROTE, result
        assert read_text(switch_of(device)) == "0\n"
        assert "railgate_enable reads 0" in result.stdout, result
        assert "power/autosuspend_delay_ms reads '2000'" in result.stdout, result
        assert os.path.realpath(device) in result.stdout, result
        assert station.standins.calls() == [], (
            "the script called systemctl although the component is there")

    def test_a_delay_that_cannot_be_read_does_not_change_the_result(self, station):
        """The kernel answers a read of the delay with an error where the
        device uses no autosuspend. Here the file is not there. The exit code
        rests on the switch."""
        device = station.add_gpu(delay=None)

        result = station.run()

        assert result.returncode == WROTE, result
        assert read_text(switch_of(device)) == "0\n"
        assert "power/autosuspend_delay_ms reads ''" in result.stdout, result

    @pytest.mark.parametrize("name", WATCHDOG_NAMES)
    def test_it_finds_the_gpu_by_each_name_of_the_load_watchdog(self, station, name):
        device = station.add_gpu(of_name=name)

        result = station.run()

        assert result.returncode == WROTE, result
        assert read_text(switch_of(device)) == "0\n"

    def test_its_names_are_the_names_of_the_load_watchdog(self):
        found = re.findall(r'^GPU_NODE_NAMES="([^"]*)"$', read_text(SCRIPT), re.MULTILINE)
        assert len(found) == 1, found
        assert tuple(found[0].split()) == WATCHDOG_NAMES, (
            "the script and the Load_Watchdog look for the GPU under other names: %r and %r"
            % (found[0].split(), WATCHDOG_NAMES))

    def test_a_name_with_a_line_end_in_the_place_of_the_nul_is_read_as_well(self, station):
        device = station.add_gpu(name_end="\n")

        result = station.run()

        assert result.returncode == WROTE, result
        assert read_text(switch_of(device)) == "0\n"

    def test_a_device_of_another_name_is_left_as_it_is(self, station):
        """Other devices have an entry under devfreq as well. One of them
        stands before the GPU in the sorted order here, and has a file of the
        switch's name."""
        other = station.add_device("mc", "13e00000.mc", railgate="1")
        device = station.add_gpu()

        result = station.run()

        assert result.returncode == WROTE, result
        assert read_text(switch_of(device)) == "0\n"
        assert read_text(switch_of(other)) == "1\n"


class TestASwitchThatDoesNotAppear:

    @pytest.mark.parametrize("case", ["no entry", "no entry of a GPU", "a GPU without the switch"])
    def test_it_gives_2_after_the_wait_and_writes_nothing(self, station, case):
        device = None
        if case == "no entry of a GPU":
            device = station.add_device("mc", "13e00000.mc", railgate="1")
        elif case == "a GPU without the switch":
            device = station.add_gpu(railgate=None)

        result = station.run(wait_s=1)

        assert result.returncode == NO_SWITCH, result
        assert result.seconds >= 0.9, "the script did not wait: %r" % (result,)
        assert "after 1 s" in result.stderr and "nothing is written" in result.stderr, result
        if case == "no entry of a GPU":
            assert read_text(switch_of(device)) == "1\n"
        elif case == "a GPU without the switch":
            assert not os.path.lexists(switch_of(device))
            assert os.path.realpath(device) in result.stderr, result
        assert station.standins.calls() == []

    def test_a_switch_that_appears_during_the_wait_is_written(self, station):
        device = station.add_gpu(railgate=None)

        def the_driver_comes_up():
            time.sleep(1.2)
            # Under another name first, so that the script never sees the
            # switch without its content.
            write_text(switch_of(device) + ".new", "1\n")
            os.rename(switch_of(device) + ".new", switch_of(device))

        driver = threading.Thread(target=the_driver_comes_up)
        driver.start()
        try:
            result = station.run(wait_s=30)
        finally:
            driver.join()

        assert result.returncode == WROTE, result
        assert read_text(switch_of(device)) == "0\n"
        assert 1.0 <= result.seconds < 20, result

    def test_the_wait_is_60_s_where_no_test_sets_it(self):
        """The cases above set a shorter wait. The unit sets none."""
        waits = re.findall(r'\bWAIT_S=(?:"\$\{DDA_GPU_RAILGATE_WAIT_S:-)?(\d+)',
                           read_text(SCRIPT))
        assert waits == ["60", "60"], (
            "the wait for the switch, and the wait where the variable holds no number: %r"
            % (waits,))


class TestAWriteThatDoesNotEnd:

    def test_a_write_that_does_not_end_gives_3_after_5_s(self, station):
        """A write to a named pipe that nothing reads waits as the write of
        the switch waits while a power transition of the GPU stands still.
        ``timeout`` ends this one."""
        device = station.add_gpu(railgate=None)
        os.mkfifo(switch_of(device))

        result = station.run()

        assert result.returncode == WRITE_DID_NOT_END, result
        assert "did not end within 5 s" in result.stderr, result
        assert 4.5 <= result.seconds < 20, result

    def test_a_writer_that_no_signal_ends_gives_3_as_well(self, station):
        """A writer that waits inside the kernel is out of a signal's reach,
        and ``timeout`` waits for it without an end. The script does not."""
        device = station.add_gpu()
        station.standins.add("timeout", "#!/usr/bin/env bash\nexec sleep 600\n")

        result = station.run()

        assert result.returncode == WRITE_DID_NOT_END, result
        assert "no signal ended it" in result.stderr, result
        assert 5.5 <= result.seconds < 30, result
        assert read_text(switch_of(device)) == "1\n"

    def test_the_write_runs_under_timeout_5(self):
        limits = re.findall(r"^\s*timeout (\S+) ", read_text(SCRIPT), re.MULTILINE)
        assert limits == ["5"], limits


class TestAReadBackThatIsNot0:

    def test_a_switch_that_still_reads_1_gives_4(self, station):
        """Another writer of the switch, or a driver that does not take the
        value: the write ends and the switch reads as before."""
        device = station.add_gpu(railgate="1")
        station.standins.add("timeout", "#!/usr/bin/env bash\nexit 0\n")

        result = station.run()

        assert result.returncode == NOT_OFF, result
        assert "railgate_enable reads '1' after the write" in result.stderr, result
        assert read_text(switch_of(device)) == "1\n"

    def test_a_write_that_fails_gives_4_and_its_status_is_said(self, station):
        """A directory in the place of the switch takes no write and gives no
        content."""
        device = station.add_gpu(railgate=None)
        os.mkdir(switch_of(device))

        result = station.run()

        assert result.returncode == NOT_OFF, result
        assert "ended with status" in result.stderr, result
        assert "railgate_enable reads '' after the write" in result.stderr, result


def _a_file_in_the_place_of_the_version(station):
    os.rmdir(station.version)
    write_text(station.version, "no directory\n")


#: The ways in which the script finds no version of the component, each by
#: what it does to a station.
GONE = {
    "no env file": lambda station: os.remove(station.env_file),
    "an env file that names no directory":
        lambda station: write_text(station.env_file, "# nothing here\n"),
    "an env file with an empty name of the directory":
        lambda station: write_text(station.env_file, ENV_KEY + "=\n"),
    "a directory that is not there": lambda station: shutil.rmtree(station.artifacts),
    "a directory without a version": lambda station: os.rmdir(station.version),
    "a directory with a file and no version": _a_file_in_the_place_of_the_version,
}


class TestAComponentThatIsGone:

    @pytest.mark.parametrize("case", sorted(GONE))
    def test_it_gives_5_disables_the_unit_and_writes_nothing(self, station, case):
        device = station.add_gpu(railgate="1")
        GONE[case](station)

        result = station.run()

        assert result.returncode == COMPONENT_GONE, result
        assert station.standins.calls() == [["systemctl", "disable", "--no-reload", UNIT]]
        assert read_text(switch_of(device)) == "1\n", "the script wrote the switch"
        assert "the component is gone" in result.stderr, result

    def test_it_does_not_wait_for_a_switch_first(self, station):
        os.rmdir(station.version)

        result = station.run(wait_s=30)

        assert result.returncode == COMPONENT_GONE, result
        assert result.seconds < 10, result

    def test_a_disable_that_fails_still_gives_5(self, station):
        device = station.add_gpu(railgate="1")
        os.rmdir(station.version)
        station.standins.answer("systemctl-disable.status", "1\n")

        result = station.run()

        assert result.returncode == COMPONENT_GONE, result
        assert read_text(switch_of(device)) == "1\n"

    def test_another_version_in_the_place_of_the_first_is_the_component_as_well(self, station):
        """A deployment of a new version removes the old one in the end. The
        directory of the env file names no version."""
        device = station.add_gpu()
        os.mkdir(os.path.join(station.artifacts, "1.0.1"))
        os.rmdir(station.version)

        result = station.run()

        assert result.returncode == WROTE, result
        assert read_text(switch_of(device)) == "0\n"
        assert station.standins.calls() == []


# ---------------------------------------------------------------------------
# The installer
# ---------------------------------------------------------------------------

InstallCall = namedtuple("InstallCall", "directory owner group mode operands")


def install_call(words):
    """One call of ``install``, by its options and its operands."""
    directory, options, operands = False, {}, []
    words = list(words)
    while words:
        word = words.pop(0)
        if word == "-d":
            directory = True
        elif word in ("-o", "-g", "-m"):
            options[word] = words.pop(0)
        else:
            assert not word.startswith("-"), "an option that the stand-in does not know: %r" % word
            operands.append(word)
    return InstallCall(directory, options.get("-o"), options.get("-g"), options.get("-m"),
                       operands)


class Deployment:
    """What a deployment puts before the installer: the three files of the
    unit in the directory of a component's unarchived artifacts, laid out as
    Greengrass unpacks the archive that ``build-custom.sh`` makes, and the
    stand-ins of ``install`` and ``systemctl`` first on the ``PATH``."""

    COMPONENT = "aws.edgeml.dda.LocalServer.arm64JP6"
    VERSION = "1.0.0"

    def __init__(self, directory):
        self.directory = str(directory)
        #: The directory of the component's unarchived artifacts without its
        #: version, which the env file has to name.
        self.artifacts = os.path.join(
            self.directory, "greengrass", "packages", "artifacts-unarchived", self.COMPONENT)
        self.version = os.path.join(self.artifacts, self.VERSION)
        self.host_scripts = os.path.join(
            self.version, self.COMPONENT + "-aarch64", "custom-build", self.COMPONENT,
            "host_scripts")
        os.makedirs(self.host_scripts)
        for source in (SCRIPT, INSTALLER, UNIT_FILE):
            shutil.copy(source, self.host_scripts)
        self.installer = os.path.join(self.host_scripts, os.path.basename(INSTALLER))
        self.standins = StandIns(os.path.join(self.directory, "standins"))
        self.standins.add("install", STANDIN_INSTALL)

    def source(self, path):
        return os.path.join(self.host_scripts, os.path.basename(path))

    def installed(self, path):
        """A path of the host, below the root of the stand-in of ``install``."""
        return self.standins.root + path

    def env(self):
        return self.standins.env(needed=("install", "systemctl"))

    def run(self):
        return run_program(["bash", self.installer], self.env(),
                           os.path.join(self.directory, "run"))

    def install_calls(self):
        return [install_call(words) for words in self.standins.calls("install")]

    def systemctl_calls(self):
        return self.standins.calls("systemctl")


#: What systemd is told, in this order, behind the copies.
SYSTEMCTL_CALLS = [
    ["daemon-reload"],
    ["enable", UNIT],
    ["start", UNIT],
    ["status", "--no-pager", UNIT],
]

#: What ``systemctl status`` prints for a unit whose script ended with 2.
FAILED_STATUS = """\
* dda-gpu-railgate.service - DDA: switch the GPU's Railgating off
     Loaded: loaded (/etc/systemd/system/dda-gpu-railgate.service; enabled)
     Active: failed (Result: exit-code)
    Process: 4242 ExecStart=/usr/local/lib/dda/dda_gpu_railgate.sh (code=exited, status=2)
"""


@pytest.fixture
def deployment(tmp_path):
    return Deployment(tmp_path)


class TestTheInstaller:

    def test_each_call_of_install_names_root_and_the_mode_of_what_it_writes(self, deployment):
        result = deployment.run()

        assert result.returncode == 0, result
        calls = deployment.install_calls()
        assert [call.operands[-1] for call in calls] == [
            LIB_DIR, INSTALLED_SCRIPT, INSTALLED_ENV_FILE, INSTALLED_UNIT], calls
        for call in calls:
            assert (call.owner, call.group) == ("root", "root"), call
        directory, script, env_file, unit = calls
        assert directory.directory and directory.operands == [LIB_DIR], directory
        assert directory.mode == "0755", directory
        assert not script.directory and script.mode == "0755", script
        assert script.operands == [deployment.source(SCRIPT), INSTALLED_SCRIPT], script
        assert not env_file.directory and env_file.mode == "0644", env_file
        assert not unit.directory and unit.mode == "0644", unit
        assert unit.operands == [deployment.source(UNIT_FILE), INSTALLED_UNIT], unit

    def test_what_it_installs_is_the_script_and_the_unit_of_the_component(self, deployment):
        deployment.run()

        assert read_text(deployment.installed(INSTALLED_SCRIPT)) == read_text(SCRIPT)
        assert read_text(deployment.installed(INSTALLED_UNIT)) == read_text(UNIT_FILE)

    def test_the_env_file_names_the_components_directory_without_its_version(self, deployment):
        deployment.run()

        lines = [line for line in read_text(deployment.installed(INSTALLED_ENV_FILE)).splitlines()
                 if not line.startswith("#")]
        assert lines == ["%s=%s" % (ENV_KEY, deployment.artifacts)], lines
        assert os.path.isdir(os.path.join(deployment.artifacts, Deployment.VERSION))

    def test_it_leaves_no_temporary_file_behind(self, deployment, tmp_path):
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        env = deployment.env()
        env["TMPDIR"] = str(scratch)

        result = run_program(["bash", deployment.installer], env, str(tmp_path / "run-scratch"))

        assert result.returncode == 0, result
        assert os.listdir(str(scratch)) == []

    def test_systemd_is_told_behind_the_copies_and_in_the_designs_order(self, deployment):
        result = deployment.run()

        assert result.returncode == 0, result
        assert deployment.systemctl_calls() == SYSTEMCTL_CALLS
        programs = [call[0] for call in deployment.standins.calls()]
        assert programs == ["install"] * 4 + ["systemctl"] * 4, programs

    def test_a_unit_that_exits_2_leaves_it_at_0_with_the_status_in_its_output(self, deployment):
        """systemd answers the start of a oneshot unit whose script failed
        with a status other than 0, and so does ``systemctl status``."""
        deployment.standins.answer("systemctl-start.status", "1\n")
        deployment.standins.answer("systemctl-status.status", "3\n")
        deployment.standins.answer("systemctl-status.output", FAILED_STATUS)

        result = deployment.run()

        assert result.returncode == 0, result
        assert FAILED_STATUS in result.stdout, result
        assert deployment.systemctl_calls() == SYSTEMCTL_CALLS

    @pytest.mark.parametrize(
        "destination", [LIB_DIR, INSTALLED_SCRIPT, INSTALLED_ENV_FILE, INSTALLED_UNIT])
    def test_a_copy_that_fails_ends_it_there_with_a_status_other_than_0(
            self, deployment, destination):
        deployment.standins.answer("install-fails", destination)

        result = deployment.run()

        assert result.returncode != 0, result
        assert "FAILED" in result.stderr, result
        assert os.path.basename(destination) in result.stderr.split("FAILED", 1)[1], result
        assert deployment.install_calls()[-1].operands[-1] == destination
        assert deployment.systemctl_calls() == [], (
            "the installer went on behind a copy that failed")

    @pytest.mark.parametrize("verb", ["daemon-reload", "enable"])
    def test_a_reload_or_an_enable_that_fails_ends_it_there_with_a_status_other_than_0(
            self, deployment, verb):
        deployment.standins.answer("systemctl-%s.status" % verb, "1\n")

        result = deployment.run()

        assert result.returncode != 0, result
        assert "FAILED" in result.stderr and verb in result.stderr, result
        assert deployment.systemctl_calls()[-1][0] == verb
        assert ["start", UNIT] not in deployment.systemctl_calls()

    def test_the_installed_script_finds_the_component_by_the_installed_env_file(
            self, deployment, tmp_path):
        """The installer writes the line that the script reads."""
        deployment.run()
        station = Station(tmp_path / "station")
        device = station.add_gpu()
        station.env_file = deployment.installed(INSTALLED_ENV_FILE)
        installed = deployment.installed(INSTALLED_SCRIPT)

        there = station.run(script=installed)
        assert there.returncode == WROTE, there
        assert read_text(switch_of(device)) == "0\n"

        write_text(switch_of(device), "1\n")
        shutil.rmtree(deployment.version)
        gone = station.run(script=installed)
        assert gone.returncode == COMPONENT_GONE, gone
        assert read_text(switch_of(device)) == "1\n"
        assert deployment.artifacts in gone.stderr, gone


# ---------------------------------------------------------------------------
# The unit file
# ---------------------------------------------------------------------------

def unit_file():
    parser = configparser.ConfigParser(
        interpolation=None, delimiters=("=",), comment_prefixes=("#", ";"))
    parser.optionxform = str
    parser.read_string(read_text(UNIT_FILE))
    return parser


class TestTheUnitFile:

    def test_exec_start_is_the_script_where_the_installer_puts_it(self):
        assert unit_file()["Service"]["ExecStart"] == INSTALLED_SCRIPT

    def test_the_unit_section_orders_it_before_docker_and_the_two_camera_units(self):
        assert unit_file()["Unit"]["Before"] == (
            "docker.service nvidia-csi-capture.service nvargus-daemon.service")

    def test_it_is_a_oneshot_that_stays_active_and_that_multi_user_wants(self):
        unit = unit_file()
        assert unit["Service"]["Type"] == "oneshot"
        assert unit["Service"]["RemainAfterExit"] == "yes"
        assert unit["Install"]["WantedBy"] == "multi-user.target"
        assert sorted(unit.sections()) == ["Install", "Service", "Unit"]
