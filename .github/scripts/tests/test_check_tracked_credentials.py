# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Tests of .github/scripts/check_tracked_credentials.py.

The check fails on a literal in the place of a password, in each of its five
forms, and passes on what may stand there: a placeholder, a variable, a read
from a file or from the environment.

This file is tracked, and the check reads it like any other. So no line here
holds a literal in one of the forms. Each line of FAILS is written with the
placeholder <made-up> and passes as it stands. A test puts a made-up password
in the placeholder's place, and the line then has to fail. No value of a
real device stands in this file.

Where a test needs a line break inside a form, most lines hold the line break
itself, in a string with three quotes, and not the escape of a string. The
check then reads the line in this file as the test reads it. Behind the
password option of sshpass, for one, it would take the escape for the first
letters of a password.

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

# A no-break space, as a note holds it where it was copied from a rendered
# page. It is written as an escape and joined to the line of a test, so that
# every blank in this file is one that an editor shows.
NBSP = "\u00a0"

# Another blank of Unicode, a narrow no-break space.
NARROW = "\u202f"

# Passwords that no device has: one word, as a name in program code is
# one, a word with hyphens, one with signs, and one with a part that reads
# as a variable.
MADE_UP = ("madeup0000", "made-up-0000", "Made.Up_0000!", "made$up#0000")

# Made-up passwords that begin with a sign behind which a string of program
# code can end, and one that begins with a blank. Such a password is quoted.
BEGINS_WITH_A_SIGN = (
    "+made-up0000",
    ",made-up0000",
    ")made-up0000",
    "]made-up0000",
    "}made-up0000",
    ";made-up0000",
    " made-up0000",
)

# Made-up passwords that do not have the form of a name of program code.
NO_NAME = ("made-up-0000", "Made.Up_0000!", "made$up#0000", "0000madeup", "12345678")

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
    ("sshpass.exe -p <made-up> ssh <user>@<host>", check.SSHPASS_OPTION, "option-of-sshpass-exe"),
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
    (
        'spawn("sshpass", ["-p", "<made-up>", "ssh", target]);',
        check.SSHPASS_OPTION,
        "option-in-a-list-of-the-options-alone",
    ),
    (
        "execFile('sshpass.exe', ['-v', '-p', '<made-up>', 'ssh', target]);",
        check.SSHPASS_OPTION,
        "option-of-sshpass-exe-in-a-list-of-the-options-alone",
    ),
    (
        'command = ["sshpass"] + ["-p", "<made-up>"] + ssh_command',
        check.SSHPASS_OPTION,
        "option-in-a-second-list",
    ),
    (
        'command = ["sshpass", "-v"] + ["-p", "<made-up>"]',
        check.SSHPASS_OPTION,
        "option-in-a-second-list-behind-a-flag",
    ),
    (
        'spawn("sshpass", ["-p", `<made-up>`, "ssh", target]);',
        check.SSHPASS_OPTION,
        "option-in-backquotes-in-an-argument-list",
    ),
    (
        'sshpass -p "${DEVICE_PASSWORD:-<made-up>${SUFFIX}}" ssh <user>@<host>',
        check.SSHPASS_OPTION,
        "option-default-with-a-variable-behind-it",
    ),
    (
        r"""sshpass -v \
    -p <made-up> \
    ssh <user>@<host>""",
        check.SSHPASS_OPTION,
        "option-on-a-continued-line",
    ),
    # 1, in a note whose lines are wrapped: one line break between two words.
    (
        """- SSH: `sshpass -p
  <made-up> ssh -p <port> <user>@<host>`""",
        check.SSHPASS_OPTION,
        "option-on-the-line-behind-its-letter",
    ),
    (
        """- SSH: `sshpass
  -p <made-up> ssh -p <port> <user>@<host>`""",
        check.SSHPASS_OPTION,
        "option-on-the-line-behind-sshpass",
    ),
    (
        "Log in with sshpass -v\r\n-p <made-up> ssh <user>@<host>, then wait.",
        check.SSHPASS_OPTION,
        "option-behind-a-line-break-without-indentation",
    ),
    (
        """- Access: sshpass -p
  `<made-up>` ssh -p `<port>` `<user>`@`<host>`""",
        check.SSHPASS_OPTION,
        "option-in-a-code-span-on-the-next-line",
    ),
    (
        """> SSH: `sshpass -p
> <made-up> ssh <user>@<host>`""",
        check.SSHPASS_OPTION,
        "option-on-the-next-line-of-a-quoted-block",
    ),
    (
        # A blank at the end of the first line, as an editor may leave it.
        "Log in with sshpass -p" + " \n" + "  <made-up> ssh <user>@<host>, then wait.",
        check.SSHPASS_OPTION,
        "option-behind-a-blank-and-a-line-break",
    ),
    # 1, where a configuration names the command and its options as two
    # entries: the options are a list, the value of the next key.
    (
        '{"command": "sshpass", "args": ["-p", "<made-up>", "ssh", "<user>@<host>"]}',
        check.SSHPASS_OPTION,
        "option-in-the-list-of-the-next-key",
    ),
    (
        """      "command": "sshpass",
      "args": [
        "-v",
        "-p",
        "<made-up>",
        "ssh"
      ],""",
        check.SSHPASS_OPTION,
        "option-in-the-list-of-the-next-key-over-lines",
    ),
    (
        """command: sshpass
args: ["-p", "<made-up>", "ssh"]""",
        check.SSHPASS_OPTION,
        "option-in-the-list-of-the-next-key-of-yaml",
    ),
    (
        """        command: ["sshpass"]
        args: ['-p<made-up>', 'ssh', '<user>@<host>']""",
        check.SSHPASS_OPTION,
        "option-in-the-list-behind-a-list-of-the-command",
    ),
    (
        """command = "sshpass"
args = ["-p", "<made-up>"]""",
        check.SSHPASS_OPTION,
        "option-in-the-list-of-the-next-key-of-toml",
    ),
    (
        'run_tool(command="sshpass", args=("-p", "<made-up>", "ssh", target))',
        check.SSHPASS_OPTION,
        "option-in-the-tuple-of-the-next-keyword",
    ),
    (
        "    'command' => 'sshpass', 'args' => ['-p', '<made-up>'],",
        check.SSHPASS_OPTION,
        "option-in-the-list-of-the-next-key-with-an-arrow",
    ),
    (
        """ENTRYPOINT ["sshpass"]
CMD ["-p", "<made-up>", "ssh", "<user>@<host>"]""",
        check.SSHPASS_OPTION,
        "option-in-the-list-of-the-next-instruction-of-a-dockerfile",
    ),
    # 1, where the word sshpass stands in backquotes, as a template literal of
    # TypeScript and a raw string of Go.
    (
        "spawn(`sshpass`, [`-p`, `<made-up>`, `ssh`]);",
        check.SSHPASS_OPTION,
        "option-behind-sshpass-in-backquotes",
    ),
    (
        "exec.Command(`sshpass`, `-p`, `<made-up>`, `ssh`, target)",
        check.SSHPASS_OPTION,
        "option-in-an-argument-list-of-raw-strings",
    ),
    # 1, with a no-break space in the place of a blank.
    (
        "sshpass -p" + NBSP + "<made-up> ssh <user>@<host>",
        check.SSHPASS_OPTION,
        "option-behind-a-no-break-space",
    ),
    (
        "Log in with sshpass" + NBSP + "-p <made-up> ssh <user>@<host>",
        check.SSHPASS_OPTION,
        "option-behind-sshpass-and-a-no-break-space",
    ),
    (
        "sshpass -p" + NARROW + "<made-up> ssh <user>@<host>",
        check.SSHPASS_OPTION,
        "option-behind-another-blank-of-unicode",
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
    ("ENV SSHPASS <made-up>", check.SSHPASS_VALUE, "value-dockerfile-older-form"),
    ("Environment=SSHPASS=<made-up>", check.SSHPASS_VALUE, "value-systemd-unit"),
    ("Set SSHPASS=`<made-up>` first.", check.SSHPASS_VALUE, "value-in-a-code-span-of-its-own"),
    ("Set SSHPASS=<made-up>, then run it.", check.SSHPASS_VALUE, "value-in-a-sentence"),
    ("The variable (SSHPASS=<made-up>) is set.", check.SSHPASS_VALUE, "value-in-brackets"),
    (
        "Set the variables FOO=1, SSHPASS=<made-up>, BAR=2 first.",
        check.SSHPASS_VALUE,
        "value-between-commas",
    ),
    ("    env: [FOO=1, SSHPASS=<made-up>]", check.SSHPASS_VALUE, "value-in-a-yaml-list"),
    (
        "The list variables[FOO=1, SSHPASS=<made-up>, BAR=2] is set.",
        check.SSHPASS_VALUE,
        "value-in-square-brackets-behind-a-name",
    ),
    ("SSHPASS:=<made-up>", check.SSHPASS_VALUE, "value-makefile"),
    ("SSHPASS ?= <made-up>", check.SSHPASS_VALUE, "value-makefile-if-not-set"),
    ("SSHPASS?=<made-up>", check.SSHPASS_VALUE, "value-makefile-if-not-set-no-blanks"),
    ("export SSHPASS := <made-up>", check.SSHPASS_VALUE, "value-makefile-export"),
    ("export SSHPASS = <made-up>", check.SSHPASS_VALUE, "value-makefile-export-recursive"),
    ("override SSHPASS = <made-up>", check.SSHPASS_VALUE, "value-makefile-override"),
    ("    SSHPASS: <made-up>", check.SSHPASS_VALUE, "value-yaml"),
    ("    SSHPASS: <made-up>  # for the device", check.SSHPASS_VALUE, "value-yaml-with-comment"),
    ('    SSHPASS: "<made-up>"', check.SSHPASS_VALUE, "value-yaml-quoted"),
    ('{"SSHPASS": "<made-up>"}', check.SSHPASS_VALUE, "value-json"),
    ('os.environ["SSHPASS"] = "<made-up>"', check.SSHPASS_VALUE, "value-python-environ"),
    ('env = dict(os.environ, SSHPASS="<made-up>")', check.SSHPASS_VALUE, "value-python-keyword"),
    ('SSHPASS = "<made-up>"', check.SSHPASS_VALUE, "value-program-constant"),
    ('SSHPASS = b"<made-up>"', check.SSHPASS_VALUE, "value-program-constant-with-a-prefix"),
    ('SSHPASS: str = "<made-up>"', check.SSHPASS_VALUE, "value-declared-with-a-type"),
    ('$env:SSHPASS = "<made-up>"', check.SSHPASS_VALUE, "value-powershell"),
    ("    'SSHPASS' => '<made-up>',", check.SSHPASS_VALUE, "value-of-a-key-with-an-arrow"),
    ('os.putenv("SSHPASS", "<made-up>")', check.SSHPASS_VALUE, "value-call-putenv"),
    ("monkeypatch.setenv('SSHPASS', '<made-up>')", check.SSHPASS_VALUE, "value-call-setenv"),
    (
        'os.environ.setdefault("SSHPASS", "<made-up>")',
        check.SSHPASS_VALUE,
        "value-call-setdefault",
    ),
    ('os.Setenv("SSHPASS", "<made-up>")', check.SSHPASS_VALUE, "value-call-of-go"),
    (
        'monkeypatch.setenv(\n    "SSHPASS",\n    "<made-up>",\n)',
        check.SSHPASS_VALUE,
        "value-call-over-lines",
    ),
    (
        'password = os.environ.get("SSHPASS", "<made-up>")',
        check.SSHPASS_VALUE,
        "value-default-of-a-read",
    ),
    ('password = os.getenv("SSHPASS", "<made-up>")', check.SSHPASS_VALUE, "value-default-getenv"),
    ("process.env.SSHPASS = `<made-up>`;", check.SSHPASS_VALUE, "value-template-literal"),
    ('    "SSHPASS": `<made-up>`,', check.SSHPASS_VALUE, "value-of-a-key-in-backquotes"),
    ('os.Setenv("SSHPASS", `<made-up>`)', check.SSHPASS_VALUE, "value-call-with-a-raw-string"),
    ("Set SSHPASS = `<made-up>` first.", check.SSHPASS_VALUE, "value-in-a-code-span-behind-blanks"),
    ("- SSHPASS: `<made-up>`", check.SSHPASS_VALUE, "value-yaml-in-a-code-span"),
    ("- `SSHPASS: <made-up>`", check.SSHPASS_VALUE, "value-yaml-inside-a-code-span"),
    (
        "(Set `SSHPASS: <made-up>`.)",
        check.SSHPASS_VALUE,
        "value-yaml-inside-a-code-span-in-brackets",
    ),
    ("Set SSHPASS: <made-up>.", check.SSHPASS_VALUE, "value-yaml-at-the-end-of-a-sentence"),
    (
        ': "${SSHPASS:=<made-up>}"',
        check.SSHPASS_VALUE,
        "value-default-where-the-variable-is-used",
    ),
    (
        'PASSWORD="${SSHPASS:-<made-up>}"',
        check.SSHPASS_VALUE,
        "value-default-given-to-another-name",
    ),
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
    ("echo <made-up> |\n    sudo -S true", check.SUDO_INPUT, "sudo-on-the-line-behind-the-pipe"),
    (
        "echo <made-up> | \\\n    sudo -S true",
        check.SUDO_INPUT,
        "sudo-on-a-continued-line-behind-the-pipe",
    ),
    (
        "echo <made-up> \\\n    | sudo -S true",
        check.SUDO_INPUT,
        "sudo-and-the-pipe-on-a-continued-line",
    ),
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
    (
        "echo" + NBSP + "<made-up> | sudo -S true",
        check.SUDO_INPUT,
        "sudo-behind-echo-and-a-no-break-space",
    ),
    (
        "sudo -S true <<<" + NBSP + "<made-up>",
        check.SUDO_INPUT,
        "sudo-here-string-behind-a-no-break-space",
    ),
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
        "echo '<user>:<made-up>' |\n    sudo chpasswd",
        check.PAIR_INPUT,
        "chpasswd-on-the-line-behind-the-pipe",
    ),
    (
        "ssh <user>@<host> \"echo '<user>:<made-up>' | sudo chpasswd\"",
        check.PAIR_INPUT,
        "chpasswd-inside-an-ssh-command",
    ),
    ("sudo chpasswd <<< '<user>:<made-up>'", check.PAIR_INPUT, "chpasswd-here-string"),
    ("chpasswd <<< <user>:<made-up>", check.PAIR_INPUT, "chpasswd-here-string-bare"),
    # 5. The password of sudo as a note names it.
    ("  sudo password `<made-up>`.", check.SUDO_NOTE, "note-sudo-password"),
    (
        "- SSH: `ssh -p <port> <user>@<host>` (sudo `<made-up>`) is stale.",
        check.SUDO_NOTE,
        "note-sudo-in-brackets",
    ),
    ("Login as `<user>`, sudo passwd `<made-up>`", check.SUDO_NOTE, "note-sudo-passwd"),
    ("The sudo pw `<made-up>` is the login's.", check.SUDO_NOTE, "note-sudo-pw"),
    ("- sudo password: `<made-up>`", check.SUDO_NOTE, "note-sudo-password-with-a-colon"),
    ("- sudo pw=`<made-up>`", check.SUDO_NOTE, "note-sudo-pw-with-a-sign"),
    ("Sudo password is `<made-up>`.", check.SUDO_NOTE, "note-sudo-password-is"),
    ("| device | SUDO PASSWORD `<made-up>` |", check.SUDO_NOTE, "note-sudo-in-capitals"),
    # 5, in a note whose lines are wrapped: one line break between two words.
    (
        """  `ssh -p <port> <user>@<host>`, sudo
  password `<made-up>`.""",
        check.SUDO_NOTE,
        "note-password-on-the-line-behind-sudo",
    ),
    (
        """  `ssh -p <port> <user>@<host>`, sudo password
  `<made-up>`.""",
        check.SUDO_NOTE,
        "note-code-span-on-the-line-behind-password",
    ),
    (
        """- SSH: `ssh -p <port> <user>@<host>` (sudo
  `<made-up>`) is stale.""",
        check.SUDO_NOTE,
        "note-code-span-on-the-line-behind-sudo",
    ),
    ("Sudo password\r\nis `<made-up>`.", check.SUDO_NOTE, "note-is-on-the-next-line"),
    (
        """> sudo password:
> `<made-up>`""",
        check.SUDO_NOTE,
        "note-on-the-next-line-of-a-quoted-block",
    ),
    (
        # A blank at the end of the first line, as an editor may leave it.
        "Login as `<user>`, sudo" + " \n" + "`<made-up>`",
        check.SUDO_NOTE,
        "note-behind-a-blank-and-a-line-break",
    ),
    (
        "sudo" + NBSP + "password" + NBSP + "`<made-up>`",
        check.SUDO_NOTE,
        "note-with-no-break-spaces",
    ),
]

# Lines in which the password stands in quotes. Each has to fail with every
# password of BEGINS_WITH_A_SIGN as well: the quote before the password
# opens a string, and does not end one of program code. (line, form, id)
QUOTED = [
    ("sshpass -p '<made-up>' ssh <user>@<host>", check.SSHPASS_OPTION, "option-single-quotes"),
    ('sshpass -p "<made-up>" scp f <user>@<host>:', check.SSHPASS_OPTION, "option-double-quotes"),
    (
        "- The device's login: `sshpass -p '<made-up>' ssh <user>@<host>`",
        check.SSHPASS_OPTION,
        "option-in-a-code-span-behind-an-apostrophe",
    ),
    (
        'sshpass -p "\'<made-up>" ssh <user>@<host>',
        check.SSHPASS_OPTION,
        "option-that-begins-with-the-other-quote",
    ),
    (
        "ssh <user>@<host> \"sshpass -p '<made-up>' ssh <user>@<host>\"",
        check.SSHPASS_OPTION,
        "option-in-quotes-inside-a-string",
    ),
    (
        'ssh <user>@<host> "sshpass -p "\'<made-up>\'" ssh <user>@<host>"',
        check.SSHPASS_OPTION,
        "option-in-quotes-behind-the-end-of-a-string",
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
        '{"command": "sshpass", "args": ["-p", "<made-up>", "ssh"]}',
        check.SSHPASS_OPTION,
        "option-in-the-list-of-the-next-key",
    ),
    (
        """- The device's login: `sshpass -p
  '<made-up>' ssh <user>@<host>`""",
        check.SSHPASS_OPTION,
        "option-in-quotes-on-the-next-line",
    ),
    ("export SSHPASS='<made-up>'", check.SSHPASS_VALUE, "value-single-quotes"),
    ('SSHPASS="<made-up>" sshpass -e ssh <user>@<host>', check.SSHPASS_VALUE, "value-of-a-command"),
    ('    SSHPASS: "<made-up>"', check.SSHPASS_VALUE, "value-yaml-quoted"),
    ('{"SSHPASS": "<made-up>"}', check.SSHPASS_VALUE, "value-json"),
    ('os.environ["SSHPASS"] = "<made-up>"', check.SSHPASS_VALUE, "value-python-environ"),
    ('env = dict(os.environ, SSHPASS="<made-up>")', check.SSHPASS_VALUE, "value-python-keyword"),
    ('SSHPASS = "<made-up>"', check.SSHPASS_VALUE, "value-program-constant"),
    ('os.putenv("SSHPASS", "<made-up>")', check.SSHPASS_VALUE, "value-call-putenv"),
    ("echo '<made-up>' | sudo -S true", check.SUDO_INPUT, "sudo-single-quotes"),
    ("sudo -S true <<< '<made-up>'", check.SUDO_INPUT, "sudo-here-string-quoted"),
    ('sudo -S true <<< "<made-up>"', check.SUDO_INPUT, "sudo-here-string-double-quotes"),
    ("echo '<user>:<made-up>' | sudo chpasswd", check.PAIR_INPUT, "chpasswd"),
    ("sudo chpasswd <<< '<user>:<made-up>'", check.PAIR_INPUT, "chpasswd-here-string"),
]

# Lines in which a bare word is the value of SSHPASS and can be a name of
# program code. Each has to fail with every password of NO_NAME: a word that
# does not have the form of a name is a literal there. (line, form, id)
BARE = [
    ("SSHPASS = <made-up>", check.SSHPASS_VALUE, "blanks-around-the-sign"),
    ("SSHPASS := <made-up>", check.SSHPASS_VALUE, "blanks-around-the-sign-of-a-makefile"),
    ("SSHPASS= <made-up>", check.SSHPASS_VALUE, "a-blank-behind-the-sign"),
    ("SSHPASS =<made-up>", check.SSHPASS_VALUE, "a-blank-before-the-sign"),
    ("SSHPASS=" + NBSP + "<made-up>", check.SSHPASS_VALUE, "a-no-break-space-behind-the-sign"),
    ('"SSHPASS": <made-up>', check.SSHPASS_VALUE, "quoted-key-of-a-yaml-mapping"),
    ('env = {"SSHPASS": <made-up>}', check.SSHPASS_VALUE, "quoted-key-in-braces"),
    ('os.environ["SSHPASS"] = <made-up>', check.SSHPASS_VALUE, "quoted-key-of-an-index"),
    ('    "SSHPASS" => <made-up>,', check.SSHPASS_VALUE, "quoted-key-with-an-arrow"),
    ("env = dict(os.environ, SSHPASS=<made-up>)", check.SSHPASS_VALUE, "keyword-argument"),
    ("SSHPASS: str = <made-up>", check.SSHPASS_VALUE, "declared-with-a-type"),
]

# Lines that fail although no password stands in the place. The check reads
# them more strictly than a reader would, and the top of the script says how
# to write each: those spellings are in PASSES. (line, word, form, id)
STRICT = [
    ("Use sshpass -p <made-up> a placeholder only.", "with", check.SSHPASS_OPTION, "sentence"),
    ("SSHPASS: <made-up>", "required", check.SSHPASS_VALUE, "one-word-behind-the-colon"),
    (
        "- `SSHPASS: <made-up>`",
        "required",
        check.SSHPASS_VALUE,
        "one-word-behind-the-colon-inside-a-code-span",
    ),
    (
        "sshpass -p <made-up> ssh <user>@<host>",
        "$PASSWORDS[0]",
        check.SSHPASS_OPTION,
        "variable-in-a-spelling-that-is-not-listed",
    ),
    (
        "The words `sshpass`, `-p`, `<made-up>` follow one another.",
        "ssh",
        check.SSHPASS_OPTION,
        "code-spans-that-read-as-an-argument-list",
    ),
    (
        "echo <made-up> | sudo -S tee /proc/sys/vm/drop_caches",
        "3",
        check.SUDO_INPUT,
        "text-for-the-command-that-sudo-runs",
    ),
    ("Then sudo `<made-up>` the device.", "reboot", check.SUDO_NOTE, "command-behind-sudo"),
    ("Run it with sudo `<made-up>` first.", "-n", check.SUDO_NOTE, "option-behind-sudo"),
    (
        'password = os.environ.get("SSHPASS", "<made-up>")',
        "unset",
        check.SSHPASS_VALUE,
        "default-of-a-read",
    ),
    ("SSHPASS = <made-up>", "first+second", check.SSHPASS_VALUE, "expression-without-blanks"),
    ("SSHPASS = <made-up>;", "process.env.DEVICE_PASSWORD!", check.SSHPASS_VALUE, "assertion"),
    # What reading over a line break takes in with it.
    (
        """# Log in with sshpass -p
<made-up> <user>@<host>""",
        "ssh",
        check.SSHPASS_OPTION,
        "command-on-the-line-behind-the-option",
    ),
    (
        """# The password option is sshpass -p
<made-up> It takes a placeholder only.""",
        "#",
        check.SSHPASS_OPTION,
        "comment-mark-on-the-line-behind-the-option",
    ),
    (
        """- Do not log in with sshpass -p
<made-up> Take a key instead.""",
        "-",
        check.SSHPASS_OPTION,
        "list-item-on-the-line-behind-the-option",
    ),
    (
        """ RUN apt-get install -y sshpass
-p<made-up> -m pip install pytest""",
        "ython3",
        check.SSHPASS_OPTION,
        "removed-line-of-a-patch-behind-sshpass",
    ),
    (
        """It runs with sudo
`<made-up>` restarts the device then.""",
        "reboot",
        check.SUDO_NOTE,
        "code-span-on-the-line-behind-sudo",
    ),
]

# What the check has to let pass. (line, number of places it sees, id)
PASSES = [
    # A placeholder, as the notes on main have it.
    ("sshpass -p <password> ssh -p <port> <user>@<host>", 1, "placeholder"),
    ("sshpass -p '<password>' ssh <user>@<host>", 1, "placeholder-quoted"),
    (
        r"""command = 'sshpass -p "\'<password>\'" ssh <user>@<host>'""",
        1,
        "placeholder-in-escaped-quotes-inside-quotes",
    ),
    ("sshpass -p \\<password\\> ssh <user>@<host>", 1, "placeholder-escaped-for-markdown"),
    ("sshpass -p <the password of the device> ssh <user>@<host>", 1, "placeholder-of-words"),
    ("SSHPASS=<password> sshpass -e ssh -p <port> <user>@<host>", 1, "placeholder-value"),
    ("    SSHPASS: <password>", 1, "placeholder-yaml"),
    ("- SSHPASS: `<the password of the device>`", 1, "placeholder-of-words-in-a-code-span"),
    ("SSHPASS = <password>", 1, "placeholder-with-blanks-around-the-sign"),
    ("SSHPASS = <the password of the device>", 1, "placeholder-of-words-behind-blanks"),
    ("SSHPASS = ...", 1, "points-with-blanks-around-the-sign"),
    ("SSHPASS: str = ...", 1, "points-behind-a-type"),
    ("SSHPASS ?= <password>", 1, "placeholder-makefile"),
    ("ENV SSHPASS <password>", 1, "placeholder-dockerfile-older-form"),
    ('os.putenv("SSHPASS", "<password>")', 1, "placeholder-call"),
    ("echo <password> | sudo -S true", 1, "placeholder-sudo"),
    ("echo '<user>:<password>' | sudo chpasswd", 1, "placeholder-chpasswd"),
    ("  sudo password `<password>`.", 1, "placeholder-note-sudo-password"),
    (
        "`ssh -p <port> <user>@<host>` (sudo `<password>`) now lands on another device",
        1,
        "placeholder-note-sudo-in-brackets",
    ),
    ("Set SSHPASS: <password>.", 1, "placeholder-yaml-at-the-end-of-a-sentence"),
    ("(SSHPASS: `<password>`)", 1, "placeholder-yaml-in-a-code-span-in-brackets"),
    ("(Set SSHPASS: <password>).", 1, "placeholder-yaml-before-a-bracket-and-a-point"),
    ('The note says "(Set SSHPASS: <password>.)".', 1, "placeholder-yaml-in-a-quoted-sentence"),
    (
        "The note says '(Set SSHPASS: <password>.)'.",
        1,
        "placeholder-yaml-in-a-sentence-in-single-quotes",
    ),
    ("    SSHPASS: <password>;", 1, "placeholder-yaml-before-a-semicolon"),
    ("    SSHPASS: <password>,", 0, "placeholder-in-a-line-of-code-that-ends-in-a-comma"),
    ("The entry is SSHPASS: <password>:", 1, "placeholder-yaml-before-a-colon"),
    ("- `SSHPASS: <password>;`", 1, "placeholder-yaml-and-a-semicolon-inside-a-code-span"),
    ("- `SSHPASS: <password>`", 1, "placeholder-yaml-inside-a-code-span"),
    ("(Set `SSHPASS: <password>`.)", 1, "placeholder-yaml-inside-a-code-span-in-brackets"),
    ("``SSHPASS: <password>``", 1, "placeholder-yaml-inside-a-code-span-of-two-backquotes"),
    (
        "sshpass -p" + NBSP + "<password> ssh <user>@<host>",
        1,
        "placeholder-behind-a-no-break-space",
    ),
    ("sshpass -p '***' ssh <user>@<host>", 1, "masked-as-a-log-writes-it"),
    ("sudo password `***`", 1, "masked-in-a-note"),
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
    ("export SSHPASS := $(DEVICE_PASSWORD)", 1, "variable-value-makefile-export"),
    ("SSHPASS ?= $(shell cat $(PASSWORD_FILE))", 1, "read-value-makefile"),
    ("SSHPASS ?=", 1, "variable-emptied-makefile"),
    ("ENV SSHPASS $DEVICE_PASSWORD", 1, "variable-dockerfile-older-form"),
    ("    SSHPASS: ${{ secrets.DEVICE_PASSWORD }}", 1, "secret-of-a-workflow"),
    ('echo "$DEVICE_PASSWORD" | sudo -S true', 1, "variable-sudo"),
    ('echo "$DEVICE_PASSWORD" |\n    sudo -S true', 1, "variable-sudo-on-the-next-line"),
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
    ("sudo password `$DEVICE_PASSWORD`", 1, "variable-note-sudo-password"),
    (
        """- SSH: `sshpass -p
  "$DEVICE_PASSWORD" ssh <user>@<host>`""",
        1,
        "variable-on-the-line-behind-the-option",
    ),
    (
        """  sudo password
  `$DEVICE_PASSWORD`""",
        1,
        "variable-note-over-two-lines",
    ),
    ("sshpass.exe -p $env:DEVICE_PASSWORD ssh <user>@<host>", 1, "variable-of-powershell"),
    (
        'sshpass.exe -p "$Env:DEVICE_PASSWORD" ssh <user>@<host>',
        1,
        "variable-of-powershell-with-a-capital",
    ),
    ("$env:SSHPASS=$env:DEVICE_PASSWORD", 1, "variable-value-of-powershell-without-blanks"),
    ("echo $env:DEVICE_PASSWORD | sudo -S true", 1, "variable-sudo-of-powershell"),
    ('echo "$env:LOGIN:$env:NEW_PASSWORD" | sudo chpasswd', 1, "variable-chpasswd-of-powershell"),
    (
        'echo "${LOGIN:-made-up-login}:$NEW_PASSWORD" | sudo chpasswd',
        1,
        "variable-chpasswd-behind-a-login-with-a-default",
    ),
    (
        'sudo chpasswd <<< "${LOGIN:-made-up-login}:$NEW_PASSWORD"',
        1,
        "variable-chpasswd-here-string-behind-a-login-with-a-default",
    ),
    ("sudo password `$env:DEVICE_PASSWORD`", 1, "variable-note-of-powershell"),
    ("SSHPASS = %(device_password)s", 1, "variable-of-an-ini-file"),
    ("- `SSHPASS: ${{ secrets.DEVICE_PASSWORD }}`", 1, "secret-of-a-workflow-inside-a-code-span"),
    (': "${SSHPASS:=}"', 1, "variable-with-an-empty-default-of-its-own"),
    ('PASSWORD="${SSHPASS:-$DEVICE_PASSWORD}"', 1, "variable-as-the-default-of-the-variable"),
    ('PASSWORD="${SSHPASS:-${DEVICE_PASSWORD}}"', 1, "variable-in-braces-as-the-default"),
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
    ('spawn("sshpass", ["-p", password, "ssh", target]);', 1, "code-list-of-the-options-alone"),
    ('command = ["sshpass"] + ["-p", password] + ssh_command', 1, "code-second-list"),
    ('spawn("sshpass", options);', 0, "code-options-in-a-name"),
    (
        '{"command": "sshpass", "args": ["-p", "${DEVICE_PASSWORD}", "ssh", "<user>@<host>"]}',
        1,
        "code-list-of-the-next-key",
    ),
    (
        'run_tool(command="sshpass", args=["-p", password, "ssh", target])',
        1,
        "code-list-of-a-keyword",
    ),
    (
        '{"command": "sshpass", "args": ["-e", "ssh", "-p", "99999"]}',
        0,
        "code-list-without-the-option",
    ),
    ('{"command": "sshpass", "args": options}', 0, "code-options-in-a-name-under-a-key"),
    ("spawn(`sshpass`, [`-p`, `${password}`, `ssh`]);", 1, "code-sshpass-in-backquotes"),
    (
        'spawn("sshpass", ["-p", `${password}`, "ssh", target]);',
        1,
        "code-template-literal-in-a-list",
    ),
    (
        'system("sshpass", "-p", `cat #{password_file}`.chomp, "ssh", target)',
        1,
        "code-command-in-backquotes-in-a-list",
    ),
    ("process.env.SSHPASS = `${password}`;", 1, "code-template-literal"),
    ('ENV["SSHPASS"] = `cat #{password_file}`.chomp', 1, "code-command-in-backquotes"),
    ('command = f"sshpass -p {shlex.quote(password)} ssh {target}"', 1, "code-f-string"),
    ('command = "sshpass -p {} ssh {}".format(password, target)', 1, "code-format"),
    ('command = "sshpass -p %s ssh %s" % (password, target)', 1, "code-percent"),
    ('command = "sshpass -p %(password)s ssh %(target)s" % values', 1, "code-percent-with-a-name"),
    ('line = "SSHPASS=%(password)s sshpass -e ssh" % values', 1, "code-percent-with-a-name-value"),
    ('command = "echo %(password)s | sudo -S true" % values', 1, "code-percent-with-a-name-sudo"),
    ('system("sshpass -p #{password} ssh #{target}")', 1, "code-interpolation-of-ruby"),
    ('ENV["SSHPASS"] = "#{password}"', 1, "code-interpolation-of-ruby-as-the-value"),
    ('command = "sshpass -p " + shlex.quote(password) + " ssh"', 1, "code-concatenation"),
    ("command = 'sshpass -p \"' + password + '\" ssh'", 1, "code-concatenation-in-quotes"),
    (
        'command = "sshpass -p \\"" + password + "\\" ssh"',
        1,
        "code-concatenation-in-escaped-quotes",
    ),
    (
        'command = "sshpass -p \'" + password + "\' ssh"',
        1,
        "code-concatenation-in-single-quotes",
    ),
    (
        'python3 -c \'import os; os.system("sshpass -p " + pw + " ssh <user>@<host>")\'',
        1,
        "code-concatenation-inside-a-string-of-a-shell",
    ),
    ('Do not write "sshpass -p " and a literal behind it.', 1, "code-string-named-in-a-sentence"),
    (
        'command = "result=`sshpass -p {} ssh <user>@<host>`".format(password)',
        1,
        "code-format-in-a-string-with-a-backquote",
    ),
    ('os.environ["SSHPASS"] = password', 1, "code-environ"),
    ('Use `os.environ["SSHPASS"] = password` in the test.', 1, "code-environ-in-a-code-span"),
    ('exec("SSHPASS = password")', 1, "code-name-at-the-end-of-a-string"),
    ('env = {**os.environ, "SSHPASS": os.environ["DEVICE_PASSWORD"]}', 1, "code-mapping"),
    ('env = {"SSHPASS": password}', 1, "code-mapping-name"),
    ('    "SSHPASS": password,', 1, "code-mapping-over-lines"),
    ("    \"SSHPASS\" => ENV['DEVICE_PASSWORD'],", 1, "code-mapping-with-an-arrow"),
    ('SSHPASS = os.environ["DEVICE_PASSWORD"]', 1, "code-constant-from-the-environment"),
    ('SSHPASS = os.environ.get("DEVICE_PASSWORD", "")', 1, "code-constant-from-a-call"),
    ("SSHPASS = password", 1, "code-constant-from-a-name"),
    ("SSHPASS = password;", 1, "code-constant-with-a-semicolon"),
    ("SSHPASS = None", 1, "code-constant-none"),
    ("SSHPASS =  # filled in by the caller", 1, "code-constant-with-a-comment-alone"),
    ('SSHPASS = f"{password}"', 1, "code-constant-from-an-f-string"),
    ("SSHPASS = (", 1, "code-constant-over-lines"),
    ("SSHPASS = first + second", 1, "code-expression-with-blanks"),
    ("SSHPASS = (first+second)", 1, "code-expression-in-brackets"),
    ("$env:SSHPASS = $env:DEVICE_PASSWORD", 1, "code-powershell"),
    ("SSHPASS := *password", 1, "code-go-pointer"),
    ('SSHPASS: str = os.environ["DEVICE_PASSWORD"]', 1, "code-declared-with-a-type"),
    ('SSHPASS: str = ""', 1, "code-declared-with-a-type-and-emptied"),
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
    (
        """env = dict(
    os.environ,
    SSHPASS=password
)""",
        1,
        "code-keyword-argument-at-the-end-of-its-line",
    ),
    (
        """env = dict(
    os.environ,
    SSHPASS=os.environ.get(
        "DEVICE_PASSWORD"
    ),
)""",
        1,
        "code-keyword-argument-with-a-call-over-lines",
    ),
    ("def run(command, SSHPASS=None):", 1, "code-keyword-argument-declared"),
    ('os.putenv("SSHPASS", password)', 1, "code-call-putenv"),
    ('monkeypatch.setenv("SSHPASS", f"{password}")', 1, "code-call-setenv-f-string"),
    ('os.environ.setdefault("SSHPASS", read_password(store))', 1, "code-call-setdefault"),
    ('os.Setenv("SSHPASS", *password)', 1, "code-call-of-go"),
    ('password = os.environ.get("SSHPASS", None)', 1, "code-read-with-none"),
    ('password = os.environ.get("SSHPASS", "")', 1, "code-read-with-an-empty-default"),
    ('password = os.environ.get("SSHPASS")', 0, "code-read-without-a-default"),
    ('os.unsetenv("SSHPASS")', 0, "code-call-that-unsets"),
    ('NAMES = ["SSHPASS", "PASSWORD", "TOKEN"]', 0, "code-list-of-names"),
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
    ("    SSHPASS: $(read_password)", 1, "read-value-yaml"),
    ('PASSWORD="${SSHPASS:-$(cat "$PASSWORD_FILE")}"', 1, "read-as-the-default-of-the-variable"),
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
    ("The words `sshpass`, `-p` and `SSHPASS=` are read.", 1, "three-words-named-in-code-spans"),
    ("The key `SSHPASS: ` takes the secret.", 0, "the-key-named-in-a-code-span"),
    ("The forms `SSHPASS: `/`SSHPASS=` are read.", 1, "two-keys-named-in-code-spans"),
    ("It is written as `SSHPASS: `.", 1, "the-key-named-in-a-code-span-at-the-end-of-a-line"),
    ("SSHPASS: the variable that `sshpass -e` reads", 0, "a-sentence-with-a-code-span"),
    ("SSHPASS: see `README.md`", 0, "a-word-and-a-code-span-behind-a-colon"),
    (
        "`" + "true && " * 60 + "sshpass -p`/`SSHPASS=` are the forms of it.",
        2,
        "the-option-at-the-end-of-a-long-code-span",
    ),
    (
        """The forms `sshpass
-p`/`SSHPASS=` are read.""",
        2,
        "two-forms-named-in-code-spans-over-two-lines",
    ),
    (
        """# Log in with `sshpass -p`
ssh <user>@<host>""",
        1,
        "the-option-in-a-code-span-at-the-end-of-a-line",
    ),
    (
        """Log in with sshpass -p

The next paragraph.""",
        1,
        "the-option-at-the-end-of-a-paragraph",
    ),
    (
        """    - sshpass
    - python3""",
        0,
        "the-package-in-a-list",
    ),
    (
        """command:
  - sshpass
  - -p
  - $(DEVICE_PASSWORD)""",
        0,
        "a-yaml-list-of-arguments",
    ),
    (
        """ RUN apt-get install -y sshpass curl
-python3 -m pip install pytest""",
        0,
        "a-removed-line-of-a-patch-behind-another-word",
    ),
    ("- `SSHPASS`: the variable that `sshpass -e` reads", 0, "the-variable-named-in-a-note"),
    ("- `SSHPASS`: required", 0, "the-variable-in-a-code-span-and-one-word"),
    ("SSHPASS: the variable that sshpass -e reads", 0, "a-sentence-behind-a-colon"),
    ("SSHPASS: required for the login", 0, "more-than-one-word-behind-a-colon"),
    ("    SSHPASS: null", 1, "the-null-of-yaml"),
    ("    SSHPASS: ~", 1, "the-null-of-yaml-as-a-tilde"),
    ("    SSHPASS: str", 1, "a-field-declared-with-a-type"),
    ("    SSHPASS: string;", 1, "a-field-declared-in-an-interface"),
    ("    SSHPASS: Optional[str]", 1, "a-field-declared-as-optional"),
    ('[ -n "$SSHPASS" ] || exit 1', 0, "the-variable-tested"),
    ('if [ "$SSHPASS" = "expected" ]; then', 0, "the-variable-compared"),
    ('if os.environ["SSHPASS"] == "expected":', 0, "the-variable-compared-in-code"),
    ('if ENV["SSHPASS"] =~ /expected/', 0, "the-variable-matched-in-code"),
    ('if SSHPASS != "expected":', 0, "the-variable-compared-for-a-difference"),
    ('SSHPASS="${SSHPASS:?set SSHPASS first}"', 1, "the-variable-that-must-be-set"),
    ("export SSHPASS=", 1, "the-variable-emptied"),
    ("echo 3 | sudo tee /proc/sys/vm/drop_caches", 0, "text-piped-to-sudo-without-S"),
    ("echo ready; sudo -S true", 0, "echo-that-is-not-piped"),
    ("echo ready || sudo -S true", 0, "echo-before-an-or"),
    ("echo ready | sudo -s", 0, "sudo-with-a-small-s"),
    ("echo ready |\n    cat", 0, "echo-piped-to-another-command-on-the-next-line"),
    ("Then `sudo reboot` the device.", 0, "sudo-inside-the-code-span-of-its-command"),
    ("Run `sudo` `reboot` then.", 0, "sudo-in-a-code-span-of-its-own"),
    (
        """It needs `sudo`
`reboot` restarts the device then.""",
        0,
        "sudo-in-a-code-span-at-the-end-of-a-line",
    ),
    (
        """It runs with sudo.
`reboot` restarts the device then.""",
        0,
        "a-sentence-that-ends-in-sudo",
    ),
    (
        """It runs with sudo

`reboot` restarts the device then.""",
        0,
        "a-code-span-in-the-paragraph-behind-sudo",
    ),
    ("Run it with sudo\n```\nreboot\n```", 0, "a-code-block-behind-sudo"),
    ("Passwordless sudo: `yes` on this device.", 0, "a-word-behind-sudo-and-a-colon"),
    ("sudo `pwd`/install.sh", 0, "a-command-in-backquotes-behind-sudo"),
    ("The pseudo `value` and the non-sudo `value` are no sudo.", 0, "a-word-that-ends-in-sudo"),
    ("sudo `which docker` ps", 0, "a-command-with-an-argument-in-backquotes-behind-sudo"),
]

# What the check leaves unread on purpose, as the limits at the top of the
# script say. Each line holds a made-up password, or a made-up route and
# login name, and the check names none. A change that starts to read one of
# them has to move its line to FAILS.
# (line, number of places it sees, id)
UNREAD = [
    ("The password of the device is madeup0000.", 0, "a-sentence"),
    ("The sudo password of the device is `madeup0000`.", 0, "a-sentence-with-a-code-span"),
    ("Login `made-up-login` / `madeup0000` on the device.", 0, "two-code-spans"),
    ("ssh://made-up-login:madeup0000@device.example.invalid", 0, "a-url"),
    ("mysql --user=made-up-login --password=madeup0000", 0, "the-option-of-another-program"),
    ("DEVICE_PASSWORD=madeup0000", 0, "a-variable-of-another-name"),
    ("ssh -p 99999 made-up-login@device.example.invalid", 0, "a-route-and-a-login-name"),
    ("sshpass -p $madeup0000 ssh <user>@<host>", 1, "the-form-of-a-variable"),
    ("sshpass -p <madeup0000> ssh <user>@<host>", 1, "the-form-of-a-placeholder"),
    ("SSHPASS = madeup0000", 1, "a-bare-word-behind-blanks-around-the-sign"),
    ("SSHPASS := madeup0000", 1, "a-bare-word-behind-the-sign-of-a-makefile-and-of-go"),
    ('"SSHPASS": madeup0000', 1, "a-bare-word-behind-a-quoted-key"),
    ("env = dict(os.environ, SSHPASS=madeup0000)", 1, "a-bare-word-as-a-keyword-argument"),
    ("SSHPASS = (madeup0000)", 1, "a-bare-word-in-brackets"),
    ("    env: {SSHPASS: madeup0000, OTHER: value}", 0, "a-mapping-in-braces"),
    (
        "The users' login: sshpass -p ')made-up0000' ssh <user>@<host>",
        1,
        "a-quoted-sign-behind-an-unpaired-quote",
    ),
    ("echo madeup0000 | tr -d '\\r' | sudo -S true", 0, "a-further-command-in-the-pipe"),
    ("echo madeup0000 2>/dev/null | sudo -S true", 0, "a-redirection-before-the-pipe"),
    ("sudo -S true <<EOF\nmadeup0000\nEOF", 0, "a-here-document-of-sudo"),
    (
        "sudo chpasswd <<EOF\nmade-up-login:madeup0000\nEOF",
        0,
        "a-here-document-of-chpasswd",
    ),
    (
        'command = ["sshpass"]\ncommand += ["-p", "madeup0000"]',
        0,
        "options-added-in-a-later-statement",
    ),
    (
        """command:
  - sshpass
  - -p
  - madeup0000""",
        0,
        "an-argument-list-of-yaml-with-one-element-on-each-line",
    ),
    (
        '{"command": "sshpass", "type": "stdio", "args": ["-p", "madeup0000"]}',
        0,
        "a-further-entry-between-the-command-and-its-options",
    ),
    (
        '{"args": ["-p", "madeup0000", "ssh"], "command": "sshpass"}',
        0,
        "the-options-in-the-entry-before-the-command",
    ),
    (
        """command: sshpass
args: [-p, madeup0000, ssh]""",
        0,
        "an-argument-list-of-yaml-without-quotes",
    ),
    (
        "SSHPASS: `madeup0000` is the one for the login.",
        0,
        "a-code-span-behind-the-colon-and-further-words",
    ),
    (
        "Set `SSHPASS: madeup0000` under `env` first.",
        0,
        "a-code-span-that-ends-behind-the-value-and-further-words",
    ),
    (
        r'"source": ["subprocess.run([\"sshpass\", \"-p\", \"madeup0000\", \"ssh\", target])\n"]',
        0,
        "an-argument-list-in-a-string-with-escaped-quotes",
    ),
    (
        r'"source": ["os.environ[\"SSHPASS\"] = \"madeup0000\"\n"]',
        0,
        "a-quoted-key-in-a-string-with-escaped-quotes",
    ),
    (
        r'"source": ["os.putenv(\"SSHPASS\", \"madeup0000\")\n"]',
        0,
        "a-call-in-a-string-with-escaped-quotes",
    ),
    ('environment.put("SSHPASS", "madeup0000")', 0, "a-call-of-another-name"),
    ('reset_env("SSHPASS", "madeup0000")', 0, "a-call-whose-name-ends-like-a-known-one"),
    ("- name: SSHPASS\n  value: madeup0000", 0, "a-name-and-its-value-on-two-lines"),
    ('SSHPASS: str | None = "madeup0000"', 0, "a-declaration-whose-type-has-blanks"),
    ("process.env.SSHPASS = `made-up 0000`;", 1, "several-words-in-backquotes"),
    ('password = os.environ.get("SSHPASS") or "madeup0000"', 0, "a-default-behind-or"),
    ('const password = process.env.SSHPASS || "madeup0000";', 0, "a-default-behind-two-bars"),
    (
        'const password = process.env.SSHPASS ?? "madeup0000";',
        0,
        "a-default-behind-two-question-marks",
    ),
    (
        'password = os.environ.get("SSHPASS", "").strip() or "madeup0000"',
        1,
        "a-default-behind-a-further-call",
    ),
    # A line break inside a form that "Lines" at the top of the script does
    # not list.
    (
        """echo
madeup0000 | sudo -S true""",
        0,
        "echo-and-its-word-on-two-lines",
    ),
    (
        """echo madeup0000
| sudo -S true""",
        0,
        "a-pipe-that-begins-a-line-without-a-backslash",
    ),
    (
        """echo madeup0000 | sudo
-S true""",
        0,
        "sudo-and-its-option-on-two-lines",
    ),
    (
        """sudo -S true <<<
madeup0000""",
        1,
        "a-here-string-on-the-line-behind-its-sign",
    ),
    (
        """process.env.SSHPASS =
  "madeup0000";""",
        1,
        "the-value-on-the-line-behind-its-sign",
    ),
    (
        """sshpass -p

madeup0000 ssh <user>@<host>""",
        1,
        "an-empty-line-behind-the-option",
    ),
    (
        """sudo password

`madeup0000`""",
        0,
        "an-empty-line-inside-the-note",
    ),
    (
        """ * Log in with sshpass -p
 * madeup0000 ssh <user>@<host>""",
        1,
        "the-mark-of-a-comment-behind-the-option",
    ),
    (
        """# sudo password
# `madeup0000`""",
        0,
        "the-mark-of-a-comment-inside-the-note",
    ),
]


def cases(lines):
    return [pytest.param(*case[:-1], id=case[-1]) for case in lines]


def literals(text):
    return sorted((site.line, site.form) for site in check.sites(text) if site.literal)


def fails_with(line, form, made_up):
    before = "A line before.\n"
    text = before + line.replace(PLACE, made_up) + "\nA line after.\n"
    # The finding names the line on which the password stands.
    lines_before = (before + line[: line.index(PLACE)]).count("\n")
    return literals(text) == [(lines_before + 1, form)]


@pytest.mark.parametrize("made_up", MADE_UP)
@pytest.mark.parametrize("line, form", cases(FAILS))
def test_a_made_up_password_fails_in_each_form(line, form, made_up):
    assert fails_with(line, form, made_up)


@pytest.mark.parametrize("made_up", BEGINS_WITH_A_SIGN)
@pytest.mark.parametrize("line, form", cases(QUOTED))
def test_a_quoted_password_that_begins_with_a_sign_fails(line, form, made_up):
    assert fails_with(line, form, made_up)


@pytest.mark.parametrize("made_up", NO_NAME)
@pytest.mark.parametrize("line, form", cases(BARE))
def test_a_bare_word_that_is_no_name_fails_as_the_value_of_sshpass(line, form, made_up):
    assert fails_with(line, form, made_up)


@pytest.mark.parametrize("line, word, form", cases(STRICT))
def test_a_word_in_the_place_fails_although_it_is_no_password(line, word, form):
    assert fails_with(line, form, word)


@pytest.mark.parametrize("line, form", cases(FAILS + QUOTED + BARE))
def test_the_same_line_passes_with_a_placeholder(line, form):
    assert PLACE in line
    assert [(site.form, site.literal) for site in check.sites(line)] == [(form, False)]


@pytest.mark.parametrize("line, _word, form", cases(STRICT))
def test_a_strict_line_passes_with_a_placeholder(line, _word, form):
    assert PLACE in line
    assert [(site.form, site.literal) for site in check.sites(line)] == [(form, False)]


def test_each_form_has_a_failing_line():
    assert len(check.FORMS) == 5
    assert {form for _line, form, _id in FAILS} == set(check.FORMS)


@pytest.mark.parametrize("line, places", cases(PASSES))
def test_what_may_stand_in_the_place_passes(line, places):
    found = list(check.sites(line))
    assert [site for site in found if site.literal] == []
    assert len(found) == places


@pytest.mark.parametrize("line, places", cases(UNREAD))
def test_what_the_limits_name_is_not_read(line, places):
    assert "madeup0000" in line or "made-up" in line
    found = list(check.sites(line))
    assert [site for site in found if site.literal] == []
    assert len(found) == places


@pytest.mark.parametrize("word", ["PASSWORD", "password", "changeme", "xxxxxxxx", "REDACTED"])
def test_a_word_that_looks_like_a_stand_in_fails(word):
    assert literals("sshpass -p %s ssh <user>@<host>" % word) == [(1, check.SSHPASS_OPTION)]
    assert literals("sudo password `%s`" % word) == [(1, check.SUDO_NOTE)]
    assert literals("SSHPASS ?= %s" % word) == [(1, check.SSHPASS_VALUE)]


@pytest.mark.parametrize("made_up", ["made=up0000", "bWFkZS11cA==", "str=madeup0000"])
def test_a_yaml_value_that_holds_a_sign_is_no_declaration_with_a_type(made_up):
    # The line is put together here, because it fails as it stands.
    assert literals("    SSHPASS: %s" % made_up) == [(1, check.SSHPASS_VALUE)]


def test_a_string_that_ends_behind_a_backquote_is_read_as_a_quoted_value():
    # Strict, as the top of the script says: the quotes of a line are read
    # from the last backquote on, so that an apostrophe before a code span
    # does not turn the quote of a password into the end of a string.
    line = 'command = "result=%ssshpass -p " + password + " ssh <user>@<host>%s"'
    assert literals(line % ("", "")) == []
    assert literals(line % ("`", "`")) == [(1, check.SSHPASS_OPTION)]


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
        """Run git and return what it prints."""
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        settings = ["-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main"]
        done = subprocess.run(
            ["git", *identity, *settings, *arguments],
            cwd=self.directory,
            env=self.environment,
            stdout=subprocess.PIPE,
            universal_newlines=True,
            check=True,
        )
        return done.stdout.strip()

    def write(self, files):
        for name, content in files.items():
            path = self.directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
        self.git("add", "--all")

    def commit(self, files):
        self.write(files)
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


def test_a_failure_says_what_to_do_beyond_the_named_place(repository):
    # The note repeats the password in a sentence, which the check does not
    # see. Only the place in the command is named.
    note = (
        "- SSH: `sshpass -p <made-up> ssh <user>@<host>`.\n"
        "  The same word is the one for sudo: <made-up>\n"
    )
    repository.commit({"notes.md": note.replace(PLACE, MADE_UP[1])})
    result = repository.check()
    assert result.returncode == 1
    assert "1 place, in 1 of 1 tracked file of 'HEAD'" in result.stdout
    assert "search each of these files for the same value" in result.stdout
    # What to do differs with whether the commit is pushed. Before a push
    # the commit itself is made anew. A pushed commit stays as it is.
    assert "is not pushed yet, take it out of that commit, not in a later commit" in result.stdout
    assert "If the commit is pushed, as the commits of a pull request are" in result.stdout
    assert "Take it out of the files with a new commit" in result.stdout
    assert "do not rewrite a pushed commit unless the owner of the repository" in result.stdout
    assert "says how to write the line so that it passes" in result.stdout
    assert MADE_UP[1] not in result.stdout + result.stderr


def test_a_commit_of_placeholders_variables_and_reads_passes(repository):
    repository.commit({"notes.md": "".join(line + "\n" for line, _places, _id in PASSES)})
    result = repository.check()
    assert result.returncode == 0, result.stdout
    places = sum(places for _line, places, _id in PASSES)
    assert "No password is written out in the 1 tracked file of 'HEAD'" in result.stdout
    assert "%d places of the five forms, none with a literal" % places in result.stdout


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
    # One run judges one tree: the later commit passes, and nothing names
    # the literal that the commit before it holds.
    assert repository.check().returncode == 0
    assert repository.check("HEAD").returncode == 0
    earlier = repository.check("HEAD~1")
    assert earlier.returncode == 1
    assert "'notes.md':1: a literal after `sshpass -p`" in earlier.stdout
    assert "tracked file of 'HEAD~1'" in earlier.stdout


def test_the_staged_files_are_judged_before_a_commit_holds_them(repository):
    repository.commit({"notes.md": "Nothing of the kind.\n"})
    repository.write(
        {"notes.md": "sshpass -p <made-up> ssh <user>@<host>\n".replace(PLACE, MADE_UP[0])}
    )
    assert repository.check().returncode == 0
    tree = repository.git("write-tree")
    staged = repository.check(tree)
    assert staged.returncode == 1
    assert "'notes.md':1: a literal after `sshpass -p`" in staged.stdout
    assert "1 place, in 1 of 1 tracked file of '%s'" % tree in staged.stdout


def test_a_file_that_git_takes_for_binary_is_read(repository):
    line = "export SSHPASS=<made-up>\n".replace(PLACE, MADE_UP[0]).encode()
    repository.commit({"dump.bin": b"\x00\x01\xff\xfe\n" + line, "empty": b""})
    result = repository.check()
    assert result.returncode == 1
    assert "'dump.bin':2: a literal as the value of `SSHPASS`" in result.stdout


def test_a_file_in_utf_16_is_not_read(repository):
    # A limit: the words of the forms are looked for in ASCII letters.
    line = "sshpass -p <made-up> ssh <user>@<host>\n".replace(PLACE, MADE_UP[0])
    repository.commit({"notes.txt": line.encode("utf-16")})
    result = repository.check()
    assert result.returncode == 0
    assert "0 places of the five forms" in result.stdout


def test_a_file_at_two_paths_is_reported_at_both(repository):
    content = "echo <made-up> | sudo -S true\n".replace(PLACE, MADE_UP[0])
    repository.commit({"a/run.sh": content, "b/run.sh": content})
    result = repository.check()
    assert result.returncode == 1
    assert "'a/run.sh':1: " in result.stdout and "'b/run.sh':1: " in result.stdout
    assert "2 places, in 2 of 2 tracked files" in result.stdout


def test_list_also_prints_the_places_that_pass(repository):
    repository.commit(
        {"notes.md": "\nsshpass -p <password> ssh <user>@<host>\n(sudo `<password>`)\n"}
    )
    assert "notes.md" not in repository.check().stdout
    result = repository.check("--list")
    assert result.returncode == 0
    assert "'notes.md':2: passes, no literal after `sshpass -p`" in result.stdout
    assert "'notes.md':3: passes, no literal in a code span after `sudo`" in result.stdout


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


def test_an_object_that_cannot_be_read_ends_with_status_2(repository):
    repository.commit({"notes.md": "Nothing of the kind.\n"})
    blob = repository.git("rev-parse", "HEAD:notes.md")
    (repository.directory / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    result = repository.check()
    assert result.returncode == 2
    assert "cannot read the object %s" % blob in result.stderr
    assert "No password is written out" not in result.stdout
