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
"""The setup script leaves the llama.cpp runtime's directory alone
(llamacpp-engine-support).

``src/host_scripts/setup_dda_users.sh`` ends with a loop over the
directories at the top of the DDA root directory. It gives each of them,
with everything in it, to the admin user and group with mode 770. Two
directories are not the loop's: ``greengrass``, and ``llamacpp``, the
llama.cpp runtime's own directory, whose owners and modes the runtime sets
itself (``llamacpp_runtime.ownership``). A loop that took the second would
leave the engine, which runs as a user of its own with no supplementary
group, outside its own directory until the next load had repaired it.

The test reads the script when it runs and takes its last block as text,
from the block's first line to the end of the file. It runs that text
under ``bash -u`` over a temporary tree, with ``chown`` and ``chmod``
replaced by shell functions that record their arguments. So it changes
nothing on the host and needs no root. Of the script it holds the block's
first line alone, by which it finds the block, and it keeps no line that
comes before it.

The test is in this directory because the required check runs the
directory as a whole.

Runs under ``--noconftest`` and needs pytest and ``bash``.

**Validates: Requirements 17.10**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/\
test_setup_script_runtime_directory.py \
        -q -p no:cacheprovider --noconftest
"""
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "src" / "host_scripts" / "setup_dda_users.sh"

#: The first line of the script's last block.
FIRST_LINE = "# Manage permissions for DDA directories"

ADMIN_USER = "dda_admin_user"
ADMIN_GROUP = "dda_admin_group"
#: The directories the loop must not take, and three that are its own.
NOT_THE_LOOPS = ("greengrass", "llamacpp")
THE_LOOPS = ("dda_triton", "image-capture", "inference-results")

#: In place of the two commands: each call is one line of the record.
RECORDING = (
    'chown() { printf "chown %s\\n" "$*" >> "$RECORD"; }\n'
    'chmod() { printf "chmod %s\\n" "$*" >> "$RECORD"; }\n')


def last_block():
    """The script's last block as text: its first line and every line
    after it. A line before the block is compared with that first line
    and not kept."""
    block = None
    with open(SCRIPT, encoding="utf-8") as script:
        for line in script:
            if block is not None:
                block.append(line)
            elif line.rstrip("\n") == FIRST_LINE:
                block = [line]
    assert block is not None, (
        "{0} has no line {1!r}: the test no longer finds the loop".format(
            SCRIPT, FIRST_LINE))
    return "".join(block)


def run_block(root, record):
    """Run the block over the tree at ``root``. Returns the recorded
    calls, each as the list of its words."""
    result = subprocess.run(
        ["bash", "-u", "-c", RECORDING + last_block()],
        env={"PATH": os.environ["PATH"], "DDA_ROOT_DIR": str(root),
             "DDA_ADMIN_USER": ADMIN_USER, "DDA_ADMIN_GROUP": ADMIN_GROUP,
             "RECORD": str(record)},
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if not record.exists():
        return []
    return [line.split(" ") for line in record.read_text(
        encoding="utf-8").splitlines()]


def make_tree(root):
    """A DDA root directory: the two directories that are not the loop's,
    three that are, each with something in it, and a file."""
    for name in NOT_THE_LOOPS + THE_LOOPS:
        (root / name / "inner").mkdir(parents=True)
        (root / name / "inner" / "file").write_text("x")
    (root / "llamacpp" / "weights").mkdir()
    (root / "llamacpp" / "run").mkdir()
    (root / "a-file").write_text("x")


def test_the_loop_takes_every_directory_but_greengrass_and_the_runtimes(
        tmp_path):
    root = tmp_path / "root"
    make_tree(root)
    modes = {path: path.lstat().st_mode for path in root.rglob("*")}

    calls = run_block(root, tmp_path / "record")

    # Each call is for one directory at the top of the root, by its path.
    directories = [Path(call[-1]) for call in calls]
    assert all(directory.parent == root for directory in directories)
    names = [directory.name for directory in directories]
    # No call names the runtime's directory, greengrass, or the file.
    assert not set(names) & set(NOT_THE_LOOPS)
    assert sorted(set(names)) == sorted(THE_LOOPS)
    # Each other directory gets one owner and one mode, with what it
    # holds: the admin user and group, and 770.
    for name in THE_LOOPS:
        assert sorted(call[:-1] for call in calls
                      if Path(call[-1]).name == name) == [
            ["chmod", "-R", "770"],
            ["chown", "-R", "{0}:{1}".format(ADMIN_USER, ADMIN_GROUP)]]
    assert len(calls) == 2 * len(THE_LOOPS)
    # Nothing of the tree was changed: the two commands only recorded.
    assert {path: path.lstat().st_mode for path in root.rglob("*")} == modes


def test_the_loop_has_nothing_to_do_in_a_root_with_those_two_alone(tmp_path):
    """A device that holds nothing but the runtime's directory and
    greengrass: the loop makes no call."""
    root = tmp_path / "root"
    for name in NOT_THE_LOOPS:
        (root / name / "inner").mkdir(parents=True)

    assert run_block(root, tmp_path / "record") == []


def test_the_block_is_the_end_of_the_script_and_is_found_once():
    """A rename of the block's first line fails this test, and with it
    the two above: they would otherwise run nothing and pass."""
    with open(SCRIPT, encoding="utf-8") as script:
        firsts = sum(line.rstrip("\n") == FIRST_LINE for line in script)

    assert firsts == 1
    block = last_block()
    assert block.startswith(FIRST_LINE + "\n")
    # The loop is in it: the two commands, and the runtime's directory.
    for word in ("chown -R", "chmod -R 770", "llamacpp", "greengrass"):
        assert word in block, word
