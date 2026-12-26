# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Tests of .github/scripts/check_tracked_credentials.py.

The check fails on a literal in the place of a password, in each of its four
forms, and passes on what may stand there: a placeholder, a variable, a read
from a file or from the environment.

This file is tracked, and the check reads it like any other. So no line here
holds a literal in one of the forms. Each line of FAILS is written with the
placeholder <made-up> and passes as it stands. A test puts a made-up password
in the placeholder's place, and the line then has to fail. No value of a
real device stands in this file.

Run from the repository root. The tests need pytest and git:

    python3 -m pytest -p no:cacheprovider \
        .github/scripts/tests/test_check_tracked_credentials.py
"""

import importlib.util
import os
import pathlib
import subprocess
import sys

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "check_tracked_credentials.py"
_spec = importlib.util.spec_from_file_location("check_tracked_credentials", SCRIPT)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

# Where a line of FAILS takes the made-up password.
PLACE = "<made-up>"

# Passwords that no device has: one word, as a name in program code is
# one, a word with hyphens, one with signs, and one with a part that reads
# as a variable.
MADE_UP = ("madeup0000", "made-up-0000", "Made.Up_0000!", "made$up#0000")

# One line for each way of writing each form. (line, form, id)
FAILS = [
    # 1. The password option of sshpass.
    ("sshpass -p <made-up> ssh -p <port> <user>@<host>", check.SSHPASS_OPTION, "option"),
    ("sshpass -p '<made-up>' ssh <user>@<host>", check.SSHPASS_OPTION, "option-single-quotes"),
    ('sshpass -p "<made-up>" scp f <user>@<host>:', check.SSHPASS_OPTION, "option-double-quotes"),
    ("sshpass -p<made-up> ssh <user>@<host>", check.SSHPASS_OPTION, "option-attached"),
    ("sshpass -v -p <made-up> ssh <user>@<host>", check.SSHPASS_OPTION, "option-behind-a-flag"),
    (
        "sshpass -P assphrase -p <made-up> ssh <user>@<host>",
        check.SSHPASS_OPTION,
        "option-behind-an-option-with-an-argument",
    ),
    ("/usr/bin/sshpass -p <made-up> ssh <user>@<host>", check.SSHPASS_OPTION, "option-of-a-path"),
    (
        "- SSH: `sshpass -p <made-up> ssh -p <port> <user>@<host>`, sudo as well.",
        check.SSHPASS_OPTION,
        "option-in-a-code-span-of-a-note",
    ),
    (
        "- Access: sshpass -p `<made-up>` ssh -p `<port>` `<user>`@`<host>`",
        check.SSHPASS_OPTION,
        "option-with-a-code-span-around-the-value-alone",
    ),
    (
        'rsync -e "sshpass -p <made-up> ssh" src <user>@<host>:dst',
        check.SSHPASS_OPTION,
        "option-inside-the-string-of-another-command",
    ),
    (
        'sshpass -p "${DEVICE_PASSWORD:-<made-up>}" ssh <user>@<host>',
        check.SSHPASS_OPTION,
        "option-default-of-a-variable",
    ),
    (
        'os.system("sshpass -p <made-up> ssh " + target)',
        check.SSHPASS_OPTION,
        "option-in-a-string-of-program-code",
    ),
    (
        r'{"command": "sshpass -p \"<made-up>\" ssh <user>@<host>"}',
        check.SSHPASS_OPTION,
        "option-in-a-string-of-json",
    ),
    (
        'subprocess.run(["sshpass", "-p", "<made-up>", "ssh", target])',
        check.SSHPASS_OPTION,
        "option-in-an-argument-list",
    ),
    (
        "subprocess.run(['sshpass', '-v', '-p<made-up>', 'ssh', target])",
        check.SSHPASS_OPTION,
        "option-attached-in-an-argument-list",
    ),
    (
        'command = [\n    "sshpass",\n    "-p",\n    "<made-up>",\n    "ssh",\n]',
        check.SSHPASS_OPTION,
        "option-in-an-argument-list-over-lines",
    ),
    # 2. The value of SSHPASS.
    ("SSHPASS=<made-up> sshpass -e ssh -p <port> <user>@<host>", check.SSHPASS_VALUE, "value"),
    ("export SSHPASS='<made-up>'", check.SSHPASS_VALUE, "value-single-quotes"),
    ('export SSHPASS="<made-up>"', check.SSHPASS_VALUE, "value-double-quotes"),
    (
        'export SSHPASS="${SSHPASS:-<made-up>}"',
        check.SSHPASS_VALUE,
        "value-default-of-a-variable",
    ),
    ("env SSHPASS=<made-up> sshpass -e scp f <user>@<host>:", check.SSHPASS_VALUE, "value-env"),
    ("docker run -e SSHPASS=<made-up> image", check.SSHPASS_VALUE, "value-docker-run"),
    ("ENV SSHPASS=<made-up>", check.SSHPASS_VALUE, "value-dockerfile"),
    ("Environment=SSHPASS=<made-up>", check.SSHPASS_VALUE, "value-systemd-unit"),
    ("Set SSHPASS=`<made-up>` first.", check.SSHPASS_VALUE, "value-in-a-code-span-of-its-own"),
    ("Set SSHPASS=<made-up>, then run it.", check.SSHPASS_VALUE, "value-in-a-sentence"),
    ("SSHPASS:=<made-up>", check.SSHPASS_VALUE, "value-makefile"),
    ("    SSHPASS: <made-up>", check.SSHPASS_VALUE, "value-yaml"),
    ("    SSHPASS: <made-up>  # for the device", check.SSHPASS_VALUE, "value-yaml-with-comment"),
    ('    SSHPASS: "<made-up>"', check.SSHPASS_VALUE, "value-yaml-quoted"),
    ('{"SSHPASS": "<made-up>"}', check.SSHPASS_VALUE, "value-json"),
    ('os.environ["SSHPASS"] = "<made-up>"', check.SSHPASS_VALUE, "value-python-environ"),
    ('env = dict(os.environ, SSHPASS="<made-up>")', check.SSHPASS_VALUE, "value-python-keyword"),
    ('SSHPASS = "<made-up>"', check.SSHPASS_VALUE, "value-program-constant"),
    ('$env:SSHPASS = "<made-up>"', check.SSHPASS_VALUE, "value-powershell"),
    # 3. The standard input of sudo -S.
    ("echo <made-up> | sudo -S systemctl restart greengrass", check.SUDO_INPUT, "sudo"),
    ("echo '<made-up>' | sudo -S -p '' true", check.SUDO_INPUT, "sudo-single-quotes"),
    ('echo "<made-up>" | sudo -kS true', check.SUDO_INPUT, "sudo-letters-together"),
    ('echo -e "<made-up>\\n" | sudo -S true', check.SUDO_INPUT, "sudo-echo-with-line-end"),
    ("echo <made-up>|sudo -S true", check.SUDO_INPUT, "sudo-no-blanks-at-the-pipe"),
    ("echo <made-up> | sudo --stdin true", check.SUDO_INPUT, "sudo-long-option"),
    ("echo <made-up> | sudo -u <user> -S true", check.SUDO_INPUT, "sudo-behind-another-option"),
    ("echo <made-up> | sudo -p '' -S true", check.SUDO_INPUT, "sudo-behind-a-prompt"),
    ("printf '%s\\n' '<made-up>' | sudo -S true", check.SUDO_INPUT, "sudo-printf-argument"),
    ("printf '<made-up>\\n' | sudo -S true", check.SUDO_INPUT, "sudo-printf-format"),
    (
        'ssh <user>@<host> "echo <made-up> | sudo -S docker ps"',
        check.SUDO_INPUT,
        "sudo-inside-an-ssh-command",
    ),
    (
        "echo <made-up> | ssh <user>@<host> sudo -S docker ps",
        check.SUDO_INPUT,
        "sudo-through-ssh",
    ),
    (
        r"| restart | `echo <made-up> \| sudo -S reboot` |",
        check.SUDO_INPUT,
        "sudo-in-a-table-of-a-note",
    ),
    (
        r'subprocess.run("echo \"<made-up>\" | sudo -S true", shell=True)',
        check.SUDO_INPUT,
        "sudo-in-a-string-of-program-code",
    ),
    (
        r"""subprocess.run("printf '%s\\n' '<made-up>' | sudo -S true", shell=True)""",
        check.SUDO_INPUT,
        "sudo-printf-in-a-string-of-program-code",
    ),
    ("sudo -S true <<< <made-up>", check.SUDO_INPUT, "sudo-here-string"),
    ("sudo -S true <<< '<made-up>'", check.SUDO_INPUT, "sudo-here-string-quoted"),
    # 4. The standard input of chpasswd.
    ("echo '<user>:<made-up>' | sudo chpasswd", check.PAIR_INPUT, "chpasswd"),
    ('echo "<user>:<made-up>" | chpasswd', check.PAIR_INPUT, "chpasswd-without-sudo"),
    ('echo "$LOGIN:<made-up>" | sudo chpasswd', check.PAIR_INPUT, "chpasswd-login-variable"),
    (
        "printf '%s:%s\\n' \"$LOGIN\" '<made-up>' | sudo chpasswd",
        check.PAIR_INPUT,
        "chpasswd-printf-argument",
    ),
    (
        "ssh <user>@<host> \"echo '<user>:<made-up>' | sudo chpasswd\"",
        check.PAIR_INPUT,
        "chpasswd-inside-an-ssh-command",
    ),
    ("sudo chpasswd <<< '<user>:<made-up>'", check.PAIR_INPUT, "chpasswd-here-string"),
    ("chpasswd <<< <user>:<made-up>", check.PAIR_INPUT, "chpasswd-here-string-bare"),
]

# What the check has to let pass. (line, number of places it sees, id)
PASSES = [
    # A placeholder, as the notes on main have it.
    ("sshpass -p <password> ssh -p <port> <user>@<host>", 1, "placeholder"),
    ("sshpass -p '<password>' ssh <user>@<host>", 1, "placeholder-quoted"),
    ("sshpass -p \\<password\\> ssh <user>@<host>", 1, "placeholder-escaped-for-markdown"),
    ("sshpass -p <the password of the device> ssh <user>@<host>", 1, "placeholder-of-words"),
    ("SSHPASS=<password> sshpass -e ssh -p <port> <user>@<host>", 1, "placeholder-value"),
    ("    SSHPASS: <password>", 1, "placeholder-yaml"),
    ("echo <password> | sudo -S true", 1, "placeholder-sudo"),
    ("echo '<user>:<password>' | sudo chpasswd", 1, "placeholder-chpasswd"),
    ("sshpass -p '***' ssh <user>@<host>", 1, "masked-as-a-log-writes-it"),
    # A variable.
    ('sshpass -p "$DEVICE_PASSWORD" ssh <user>@<host>', 1, "variable"),
    ("sshpass -p $DEVICE_PASSWORD ssh <user>@<host>", 1, "variable-bare"),
    ('sshpass -p "${DEVICE_PASSWORD}" ssh <user>@<host>', 1, "variable-in-braces"),
    (
        'sshpass -p "${DEVICE_PASSWORD:?set DEVICE_PASSWORD first}" ssh <user>@<host>',
        1,
        "variable-that-must-be-set",
    ),
    ('sshpass -p "${DEVICE_PASSWORD:-}" ssh <user>@<host>', 1, "variable-with-empty-default"),
    ('sshpass -p "${DEVICE_PASSWORD:-${OTHER}}" ssh', 1, "variable-with-a-variable-as-default"),
    ("Run `sshpass -p $DEVICE_PASSWORD ssh <user>@<host>`, then wait.", 1, "variable-in-a-note"),
    ('\tsshpass -p "$$DEVICE_PASSWORD" ssh <user>@<host>', 1, "variable-of-a-makefile-recipe"),
    ("\tsshpass -p $(DEVICE_PASSWORD) ssh <user>@<host>", 1, "variable-of-a-makefile"),
    ('export SSHPASS="$DEVICE_PASSWORD"', 1, "variable-value"),
    ("    SSHPASS: ${{ secrets.DEVICE_PASSWORD }}", 1, "secret-of-a-workflow"),
    ('echo "$DEVICE_PASSWORD" | sudo -S true', 1, "variable-sudo"),
    ("printf '%s\\n' \"$DEVICE_PASSWORD\" | sudo -S true", 1, "variable-sudo-printf"),
    ('sudo -S true <<< "$DEVICE_PASSWORD"', 1, "variable-sudo-here-string"),
    ('echo "$LOGIN:$NEW_PASSWORD" | sudo chpasswd', 1, "variable-chpasswd"),
    (
        'echo "made-up-login:$NEW_PASSWORD" | sudo chpasswd',
        1,
        "variable-chpasswd-login-written-out",
    ),
    ('printf \'%s:%s\\n\' "$LOGIN" "$NEW_PASSWORD" | sudo chpasswd', 1, "variable-printf"),
    ('sudo chpasswd <<< "$LOGIN:$NEW_PASSWORD"', 1, "variable-chpasswd-here-string"),
    # A variable of program code.
    ('subprocess.run(["sshpass", "-p", password, "ssh", target])', 1, "code-argument-list"),
    (
        'subprocess.run(["sshpass", "-p", os.environ["DEVICE_PASSWORD"], "ssh", target])',
        1,
        "code-argument-list-from-the-environment",
    ),
    (
        'command = [\n    "sshpass",\n    "-p",\n    password,\n]',
        1,
        "code-argument-list-over-lines",
    ),
    ('command = f"sshpass -p {shlex.quote(password)} ssh {target}"', 1, "code-f-string"),
    ('command = "sshpass -p {} ssh {}".format(password, target)', 1, "code-format"),
    ('command = "sshpass -p %s ssh %s" % (password, target)', 1, "code-percent"),
    ('command = "sshpass -p " + shlex.quote(password) + " ssh"', 1, "code-concatenation"),
    ("command = 'sshpass -p \"' + password + '\" ssh'", 1, "code-concatenation-in-quotes"),
    ('os.environ["SSHPASS"] = password', 1, "code-environ"),
    ('env = {**os.environ, "SSHPASS": os.environ["DEVICE_PASSWORD"]}', 1, "code-mapping"),
    ('SSHPASS = os.environ["DEVICE_PASSWORD"]', 1, "code-constant-from-the-environment"),
    ("env = dict(os.environ, SSHPASS=password)", 1, "code-keyword-argument"),
    ("env.update(SSHPASS=read_password(store))", 1, "code-keyword-argument-of-a-call"),
    (
        """env = dict(
    os.environ,
    SSHPASS=os.environ["DEVICE_PASSWORD"],
)""",
        1,
        "code-keyword-argument-over-lines",
    ),
    ('print("export SSHPASS=", value)', 1, "code-string-that-ends-at-the-place"),
    (
        r"""subprocess.run("printf '%s\\n' \"$DEVICE_PASSWORD\" | sudo -S true", shell=True)""",
        1,
        "code-string-with-a-variable-of-the-shell",
    ),
    # A read from a file or from a command.
    ('sshpass -p "$(cat "$PASSWORD_FILE")" ssh <user>@<host>', 1, "read-of-a-file"),
    ('sshpass -p "$(< "$PASSWORD_FILE")" ssh <user>@<host>', 1, "read-with-redirect"),
    ('sshpass -p `cat "$PASSWORD_FILE"` ssh <user>@<host>', 1, "read-in-backquotes"),
    ('export SSHPASS="$(cat "$PASSWORD_FILE")"', 1, "read-value"),
    ('SSHPASS=$(pass show "$ENTRY") sshpass -e ssh <user>@<host>', 1, "read-of-a-store"),
    # No place at all: the password comes from a file or from the environment.
    # 99999 is no port. It shows that the word behind the -p of ssh is not read.
    (
        'sshpass -f "$PASSWORD_FILE" ssh -p 99999 <user>@<host>',
        0,
        "file-option-and-the-port-of-ssh",
    ),
    ("sshpass -e ssh -p 99999 <user>@<host>", 0, "environment-and-the-port-of-ssh"),
    ("sshpass -d 3 ssh -p 99999 <user>@<host>", 0, "file-descriptor-and-the-port-of-ssh"),
    ("export SSHPASS", 0, "export-without-a-value"),
    ("read -rs SSHPASS", 0, "read-into-the-variable"),
    ('cat "$PASSWORD_FILE" | sudo -S true', 0, "file-piped-to-sudo"),
    ('sudo -S true < "$PASSWORD_FILE"', 0, "file-as-the-input-of-sudo"),
    ('sudo chpasswd < "$PAIRS_FILE"', 0, "file-as-the-input-of-chpasswd"),
    # The words of the forms where no password stands.
    ("sudo apt-get install -y sshpass", 0, "the-package"),
    ("Use `sshpass -p` with a placeholder only.", 1, "the-option-named-in-a-code-span"),
    ("The forms `sshpass -p`/`SSHPASS=` are read.", 2, "two-forms-named-in-code-spans"),
    (
        "`" + "true && " * 60 + "sshpass -p`/`SSHPASS=` are the forms of it.",
        2,
        "the-option-at-the-end-of-a-long-code-span",
    ),
    ("- `SSHPASS`: the variable that `sshpass -e` reads", 0, "the-variable-named-in-a-note"),
    ("SSHPASS: the variable that sshpass -e reads", 0, "a-sentence-behind-a-colon"),
    ('[ -n "$SSHPASS" ] || exit 1', 0, "the-variable-tested"),
    ('if [ "$SSHPASS" = "expected" ]; then', 0, "the-variable-compared"),
    ('if os.environ["SSHPASS"] == "expected":', 0, "the-variable-compared-in-code"),
    ('SSHPASS="${SSHPASS:?set SSHPASS first}"', 1, "the-variable-that-must-be-set"),
    ("export SSHPASS=", 1, "the-variable-emptied"),
    ("echo 3 | sudo tee /proc/sys/vm/drop_caches", 0, "text-piped-to-sudo-without-S"),
    ("echo ready; sudo -S true", 0, "echo-that-is-not-piped"),
    ("echo ready || sudo -S true", 0, "echo-before-an-or"),
    ("echo ready | sudo -s", 0, "sudo-with-a-small-s"),
]


def literals(text):
    return sorted((site.line, site.form) for site in check.sites(text) if site.literal)


@pytest.mark.parametrize("made_up", MADE_UP)
@pytest.mark.parametrize("line, form", [pytest.param(*case[:2], id=case[2]) for case in FAILS])
def test_a_made_up_password_fails_in_each_form(line, form, made_up):
    before = "A line before.\n"
    text = before + line.replace(PLACE, made_up) + "\nA line after.\n"
    # The finding names the line on which the password stands.
    lines_before = (before + line[: line.index(PLACE)]).count("\n")
    assert literals(text) == [(lines_before + 1, form)]


@pytest.mark.parametrize("line, form", [pytest.param(*case[:2], id=case[2]) for case in FAILS])
def test_the_same_line_passes_with_a_placeholder(line, form):
    assert PLACE in line
    assert [(site.form, site.literal) for site in check.sites(line)] == [(form, False)]


def test_each_form_has_a_failing_line():
    forms = {
        check.SSHPASS_OPTION,
        check.SSHPASS_VALUE,
        check.SUDO_INPUT,
        check.PAIR_INPUT,
    }
    assert {form for _line, form, _id in FAILS} == forms


@pytest.mark.parametrize("line, places", [pytest.param(*case[:2], id=case[2]) for case in PASSES])
def test_what_may_stand_in_the_place_passes(line, places):
    found = list(check.sites(line))
    assert [site for site in found if site.literal] == []
    assert len(found) == places


@pytest.mark.parametrize("word", ["PASSWORD", "password", "changeme", "xxxxxxxx", "REDACTED"])
def test_a_word_that_looks_like_a_stand_in_fails(word):
    assert literals("sshpass -p %s ssh <user>@<host>" % word) == [(1, check.SSHPASS_OPTION)]


def test_every_place_of_a_text_is_found():
    lines = [line.replace(PLACE, MADE_UP[0]) for line, _form, _id in FAILS if "\n" not in line]
    forms = [form for line, form, _id in FAILS if "\n" not in line]
    text = "".join(line + "\n" for line in lines)
    assert literals(text) == sorted((number, form) for number, form in enumerate(forms, 1))


# ---------------------------------------------------------------------------
# The check as the workflow runs it: on the files of a commit.
# ---------------------------------------------------------------------------

# Git reads no configuration of the machine or of the user in these tests,
# and the check prints as it does outside Actions unless a test says so.
ENVIRONMENT = {
    name: value
    for name, value in os.environ.items()
    if not name.startswith("GIT_") and name != "GITHUB_ACTIONS"
}
ENVIRONMENT.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)


class Repository:
    """A Git repository in a directory of its own."""

    def __init__(self, directory):
        self.directory = directory
        self.environment = dict(ENVIRONMENT, HOME=str(directory), XDG_CONFIG_HOME=str(directory))
        self.git("init", "-q")

    def git(self, *arguments):
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        settings = ["-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main"]
        command = ["git", *identity, *settings, *arguments]
        subprocess.run(command, cwd=self.directory, env=self.environment, check=True)

    def commit(self, files):
        for name, content in files.items():
            path = self.directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
        self.git("add", "--all")
        self.git("commit", "-q", "-m", "files")

    def check(self, *arguments, actions=False):
        environment = dict(self.environment, GITHUB_ACTIONS="true") if actions else self.environment
        return subprocess.run(
            [sys.executable, str(SCRIPT), *arguments],
            cwd=self.directory,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            check=False,
        )


@pytest.fixture
def repository(tmp_path):
    return Repository(tmp_path)


def test_a_commit_with_a_made_up_password_fails_and_the_password_is_not_printed(repository):
    made_up = MADE_UP[0]
    note = "# Notes\n\n- SSH: `sshpass -p <made-up> ssh -p <port> <user>@<host>`\n"
    repository.commit(
        {
            "specs/device/tasks.md": note.replace(PLACE, made_up),
            "scripts/login.sh": 'echo "$DEVICE_PASSWORD" | sudo -S true\n',
            "README.md": "Nothing of the kind.\n",
        }
    )
    result = repository.check()
    assert result.returncode == 1
    assert "'specs/device/tasks.md':3: a literal after `sshpass -p`" in result.stdout
    assert "1 place, in 1 of 3 tracked files of 'HEAD'" in result.stdout
    assert "login.sh" not in result.stdout
    assert made_up not in result.stdout + result.stderr


def test_a_commit_of_placeholders_variables_and_reads_passes(repository):
    repository.commit({"notes.md": "".join(line + "\n" for line, _places, _id in PASSES)})
    result = repository.check()
    assert result.returncode == 0, result.stdout
    places = sum(places for _line, places, _id in PASSES)
    assert "No password is written out in the 1 tracked file of 'HEAD'" in result.stdout
    assert "%d places of the four forms, none with a literal" % places in result.stdout


def test_each_form_fails_a_commit(repository):
    made_up = MADE_UP[2]
    files = {
        "form-%d.txt" % number: line.replace(PLACE, made_up) + "\n"
        for number, (line, _form, _id) in enumerate(FAILS)
    }
    repository.commit(files)
    result = repository.check()
    assert result.returncode == 1
    for number, (line, form, _id) in enumerate(FAILS):
        number_of_line = line[: line.index(PLACE)].count("\n") + 1
        assert "'form-%d.txt':%d: %s\n" % (number, number_of_line, form) in result.stdout
    assert "%d places, in %d of %d tracked files" % ((len(FAILS),) * 3) in result.stdout
    assert made_up not in result.stdout + result.stderr


def test_the_commit_is_read_and_not_the_working_tree(repository):
    repository.commit(
        {"notes.md": "sshpass -p <made-up> ssh <user>@<host>\n".replace(PLACE, MADE_UP[0])}
    )
    repository.commit({"notes.md": "sshpass -p <password> ssh <user>@<host>\n"})
    (repository.directory / "notes.md").write_text("Rewritten, and not committed.\n")
    assert repository.check().returncode == 0
    assert repository.check("HEAD").returncode == 0
    earlier = repository.check("HEAD~1")
    assert earlier.returncode == 1
    assert "'notes.md':1: a literal after `sshpass -p`" in earlier.stdout
    assert "tracked file of 'HEAD~1'" in earlier.stdout


def test_a_file_that_git_takes_for_binary_is_read(repository):
    line = "export SSHPASS=<made-up>\n".replace(PLACE, MADE_UP[0]).encode()
    repository.commit({"dump.bin": b"\x00\x01\xff\xfe\n" + line, "empty": b""})
    result = repository.check()
    assert result.returncode == 1
    assert "'dump.bin':2: a literal as the value of `SSHPASS`" in result.stdout


def test_a_file_at_two_paths_is_reported_at_both(repository):
    content = "echo <made-up> | sudo -S true\n".replace(PLACE, MADE_UP[0])
    repository.commit({"a/run.sh": content, "b/run.sh": content})
    result = repository.check()
    assert result.returncode == 1
    assert "'a/run.sh':1: " in result.stdout and "'b/run.sh':1: " in result.stdout
    assert "2 places, in 2 of 2 tracked files" in result.stdout


def test_list_also_prints_the_places_that_pass(repository):
    repository.commit({"notes.md": "\nsshpass -p <password> ssh <user>@<host>\n"})
    assert "notes.md" not in repository.check().stdout
    result = repository.check("--list")
    assert result.returncode == 0
    assert "'notes.md':2: passes, no literal after `sshpass -p`" in result.stdout


def test_a_finding_is_an_error_annotation_in_actions(repository):
    line = "sshpass -p <made-up> ssh <user>@<host>\n".replace(PLACE, MADE_UP[0])
    repository.commit({"docs/50%, a note.md": "\n\n" + line})
    result = repository.check(actions=True)
    assert result.returncode == 1
    assert (
        "::error file=docs/50%25%2C a note.md,line=3,title=Tracked credentials check::"
        "'docs/50%25, a note.md':3: a literal after `sshpass -p`\n"
    ) in result.stdout
    assert MADE_UP[0] not in result.stdout + result.stderr


def test_a_tree_that_cannot_be_read_ends_with_status_2(repository):
    repository.commit({"notes.md": "Nothing of the kind.\n"})
    result = repository.check("no-such-revision")
    assert result.returncode == 2
    assert "cannot list the tree of 'no-such-revision'" in result.stderr
