#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Fail when a tracked file holds a login's password written out in a command
or an assignment.

The repository is public. A value that has been pushed stays readable in its
history, its pull requests and its forks, also after a later commit takes it
out of the file. A password gets into a file most easily as part of a
command: someone logs in to a device and writes down what was run. So this
check reads every file of a commit and fails on a literal in a place where
the form of the text alone says that a password stands there. It knows forms
and no value: it compares nothing with a known password, and it prints the
place of a finding and never the text that stands there.

Usage, from the repository root (REV is any tree-ish, default HEAD):

    python3 .github/scripts/check_tracked_credentials.py [--list] [REV]

The files are read from Git's objects, so the check sees what a commit holds
and not what the working tree holds. Every file is read as bytes, also one
that Git takes for binary. --list also prints the places that pass.

The four forms. <password> marks the place that is judged:

  1. The password option of sshpass: `sshpass -p <password> ssh ...`, also
     `-p<password>`, also behind other options of sshpass, and as the
     elements "sshpass", "-p", "<password>" of an argument list in program
     code. Only the options of sshpass itself are read: in
     `sshpass -e ssh -p <port>` the -p belongs to ssh and names a port.
  2. The value of SSHPASS, the variable that `sshpass -e` reads:
     `SSHPASS=<password>` in a shell command, an environment file or a
     Dockerfile, `SSHPASS: <password>` in a YAML or JSON mapping, and
     `os.environ["SSHPASS"] = "<password>"` and the like in program code.
  3. What echo or printf writes into a pipe whose next command runs sudo
     with -S or --stdin, also through ssh: `echo <password> | sudo -S true`.
     And a here-string of such a sudo: `sudo -S true <<< <password>`.
  4. The same for chpasswd, which sets the password of a login:
     `echo '<user>:<password>' | sudo chpasswd` and
     `sudo chpasswd <<< '<user>:<password>'`. The text behind the first
     colon is judged.

These are the ways to hand a login's password to ssh and to sudo without a
prompt, and to set one. In each of them the position alone says that the
text is a password, so a literal there is a credential, whatever it is.

What may stand in the place, and passes:

  - A placeholder in angle brackets: <password>.
  - A variable or a field that a shell, a template or a program fills in:
    "$DEVICE_PASSWORD", ${DEVICE_PASSWORD}, {password}, {{ password }},
    ${{ secrets.DEVICE_PASSWORD }}, %s, %DEVICE_PASSWORD%. In program code
    also an expression that is not a quoted string, as an element of an
    argument list, as the value of a quoted key and as a keyword argument:
    ["sshpass", "-p", password], env["SSHPASS"] = password and
    dict(os.environ, SSHPASS=password).
  - A read from a file or from a command: "$(cat "$PASSWORD_FILE")", and
    a command in backquotes. One word in backquotes is no command: it is
    the code span of a note around the value, and is judged as the value.
    `sshpass -f <file>` and `sshpass -e` have no password option at all.
  - Nothing, or asterisks, as a log writes a masked secret.

Anything else is a literal and fails, also a word that looks like a stand-in,
such as PASSWORD or changeme: a word can be a password. A default inside a
variable, as in ${DEVICE_PASSWORD:-<password>}, is judged like the value.

Limits. The check does not know what a text means, so it does not see:

  - a password in a sentence, in a URL (scheme://<user>:<password>@<host>)
    or in the option of any other program;
  - a literal that has the form of a variable or of a placeholder;
  - the value of a variable of any other name than SSHPASS;
  - a host name, an address, a port or a login name;
  - a file that does not write the words of the forms in ASCII letters, as
    one in UTF-16.

The rule in .kiro/steering/builds.md ("Device access in tracked files")
covers those. One thing the check reads more strictly than a reader would:
a word behind `sshpass -p` in a sentence is taken for a password, so there
the option goes in a code span. No line and no file can be exempted from
the check.

Exit status: 0 when no place holds a literal, 1 when one does, 2 when the
tree cannot be read.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from collections import namedtuple

# Every form holds one of these words. A file without them is not decoded.
WORDS = (b"sshpass", b"SSHPASS", b"sudo", b"chpasswd")

# The four forms, as a finding names them.
SSHPASS_OPTION = "a literal after `sshpass -p`"
SSHPASS_VALUE = "a literal as the value of `SSHPASS`"
SUDO_INPUT = "a literal on the standard input of `sudo -S`"
PAIR_INPUT = "a literal on the standard input of `chpasswd`"

# A place that has one of the forms: its line, the form, and whether a
# literal stands there.
Site = namedtuple("Site", ["line", "form", "literal"])

# How far a command is read from one of its words on, and how far back the
# beginning of its line is looked for. A real command and a real line are
# shorter, and the bounds keep the time for a file in proportion to its size,
# whatever it holds.
REACH = 400
LINE_REACH = 40000

# Text that stands in the place of a value and is not one.
FILLED_IN = re.compile(
    r"""
      \\?<[^<>\n]+>                 # <password>, and \<password\> in Markdown
    | \$?\{\{[^{}\n]*\}\}           # {{ password }}, ${{ secrets.NAME }}
    | \$+\{[^{}\n]*\}               # ${NAME}, and $${NAME} in a Makefile
    | \$+\([^()\n]*\)               # $(command)
    | \$+[A-Za-z_][A-Za-z0-9_]*     # $NAME
    | \$[0-9@*#?!$-]                # $1
    | \{[^{}\n]*\}                  # {password}, {}
    | %\([^()\n]*\)[sr]             # %(password)s
    | %[sqvrd]                      # %s
    | %[A-Za-z_][A-Za-z0-9_]*%      # %NAME%
    | \*+                           # ***
    | \\+[nrt]                      # the line end that echo -e and printf write
    """,
    re.VERBOSE,
)

# A default inside a variable: ${NAME:-default}, ${NAME:=default}.
DEFAULT = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?[-=](?P<default>[^{}\n]*)\}")

# Blanks between the words of a command, a line continued with a backslash
# included.
BLANKS = re.compile(r"(?:[ \t]|\\\r?\n)+")

# The quote that may open a word. Backslashes stand before it where the
# command is itself inside a string: "sshpass -p \"$DEVICE_PASSWORD\" ssh".
OPENING = re.compile(r"\\*(?P<quote>[\"']?)")

# Behind a quote: here a string of program code ends, and what follows is
# code that supplies the value, as in "sshpass -p " + password.
CODE_FOLLOWS = re.compile(r"[\"']?(?:[ \t]*[+,)\]};]|[ \t]+|\r?$)", re.MULTILINE)

# The parts of a word that are taken whole, with the blanks and brackets
# inside them: a placeholder, a command, and a variable or a field in braces.
WHOLE = r"\\?<[^<>\n|]+>|\$\([^()\n]*\)|\$?\{\{[^{}\n]*\}\}|\$?\{[^{}\n]*\}"

# A word of a shell command that has no quotes.
WORD = re.compile(r"(?:%s|[^\s\"'`|;&()<>])*" % WHOLE)

SSHPASS_COMMAND = re.compile(r"(?<![\w-])sshpass(?![\w-])")
SSHPASS_FLAGS = "ehvV"  # options of sshpass without an argument
SSHPASS_ARGUMENTS = "dfP"  # -d number, -f file, -P prompt

# Behind the word sshpass: it is an element of an argument list in program
# code, as in ["sshpass", "-p", password, "ssh"].
LIST_FOLLOWS = re.compile(r"[\"']\s*,")

# The next element of such a list: a quoted string, or an expression up to
# the next comma or closing bracket.
ELEMENT = re.compile(
    r"""
    \s*,\s*
    (?: [A-Za-z]{0,2}(?P<quote>["'])(?P<string>[^\n]{0,%d}?)(?P=quote)
      | (?P<expression>[^\s,"'\])][^,\n\])]{0,%d})
    )
    """
    % (REACH, REACH),
    re.VERBOSE,
)

# SSHPASS as the name that is given a value. Not $SSHPASS and ${SSHPASS},
# which use the value, and not `==`, which compares it.
SSHPASS_ASSIGNED = re.compile(
    r"""
    (?<![\w$])(?<!\$\{)SSHPASS
    (?P<key>["']?)\]?               # the name as a quoted key: "SSHPASS", ["SSHPASS"]
    (?P<before>[ \t]*)
    (?: (?P<colon>:)(?=[ \t"']) | [:?+]?=(?!=) )
    (?P<after>[ \t]*)
    """,
    re.VERBOSE,
)

# SSHPASS as a keyword argument of program code, as in
# dict(os.environ, SSHPASS=password): the name follows a bracket or a comma,
# and the value is an expression that a comma or a bracket follows.
ARGUMENT_BEGINS = re.compile(r"[(,]\s*$")
EXPRESSION_ENDS = re.compile(r"(?:[\w.]|\([^()\n]*\)|\[[^\[\]\n]*\])+[ \t]*[,)]")

# The commands whose words go into a pipe.
WRITER = re.compile(r"(?<![\w-])(?P<command>echo|printf)(?=[ \t])")

# A part of the words that such a command is given. Parts without a blank
# between them are one word.
PART = re.compile(
    r"""
      (?P<blanks>(?:[ \t]|\\\r?\n)+)
    | \\*(?P<quote>["'])(?P<quoted>[^\n]{0,%d}?)\\*(?P=quote)
    | (?P<bare>(?:%s|[^\s"'`|;&()<>])+)
    """
    % (REACH, WHOLE),
    re.VERBOSE,
)

# The command that a pipe leads into, up to the next operator.
PIPED_INTO = re.compile(r"[^|;&\n]{0,%d}" % REACH)

SUDO = re.compile(r"(?<![\w-])sudo(?![\w-])")
SUDO_ARGUMENTS = "CDghpRrTtUu"  # options of sudo that take an argument
SUDO_LONG_ARGUMENTS = frozenset(
    "--chdir --chroot --close-from --command-timeout --group --host "
    "--other-user --prompt --role --type --user".split()
)
# chpasswd, which reads pairs of a login and its new password.
PAIR_COMMAND = re.compile(r"(?<![\w-])chpasswd(?![\w-])")

# A here-string, up to the word behind it, and the operators that end the
# command before it.
HERE_STRING = re.compile(r"<<<[ \t]*")
OPERATOR = re.compile(r"[|;&\n]")


def is_literal(value):
    """Say whether `value`, the text in the place of a password, is a literal."""
    if any(is_literal(match.group("default")) for match in DEFAULT.finditer(value)):
        return True
    rest = None
    while rest != value:
        # Again, until nothing more goes: ${NAME:-${OTHER}} goes in two steps.
        rest, value = value, FILLED_IN.sub("", value)
    return bool(rest.strip(" \t\r\"'"))


def word_at(text, position):
    """Return the word that begins at `position`, without its quotes, and its end."""
    opening = OPENING.match(text, position)
    quote, start = opening.group("quote"), opening.end()
    if quote:
        end = text.find(quote, start, start + REACH)
        if end != -1 and "\n" not in text[start:end]:
            return text[start:end].rstrip("\\"), end + 1
    word = WORD.match(text, start, start + REACH)
    return word.group(), word.end()


def value_at(text, position):
    """Return the text that stands as a value at `position`.

    The empty string is returned where no value stands, and where a command
    or program code supplies it when it runs.
    """
    opening = OPENING.match(text, position)
    start = opening.end()
    if text.startswith("$(", start):
        return ""
    if text.startswith("`", start):
        # A backquote here ends the code span of a note in which the command
        # stands, or it begins a command, which has blanks in it, or it
        # begins a code span around the value alone.
        end = text.find("`", start + 1, start + REACH)
        value = text[start + 1 : end] if end != -1 else " "
        back = max(0, start - LINE_REACH)
        line_start = max(text.rfind("\n", back, start) + 1, back)
        in_code_span = text.count("`", line_start, start) % 2
        return "" if in_code_span or re.search(r"\s", value) else value.rstrip(".,;:")
    if opening.group("quote") and CODE_FOLLOWS.match(text, start):
        return ""
    # The points and commas of a sentence that follow a word are not the word.
    return word_at(text, position)[0].rstrip(".,;:")


def argument_of_p(text, position):
    """Return where the argument of sshpass's -p begins, or None.

    `position` is the end of the word sshpass. Its options are read as
    getopt reads them, up to the first word that is no option: that word is
    the command that sshpass runs, and the options behind it are its own.
    """
    while True:
        blanks = BLANKS.match(text, position)
        if not blanks or not text.startswith("-", blanks.end()):
            return None
        position = blanks.end() + 1
        while text[position : position + 1] and text[position] in SSHPASS_FLAGS:
            position += 1
        letter = text[position : position + 1]
        if letter == "p":
            blanks = BLANKS.match(text, position + 1)
            return blanks.end() if blanks else position + 1
        if letter and letter in SSHPASS_ARGUMENTS:
            blanks = BLANKS.match(text, position + 1)
            position = word_at(text, blanks.end() if blanks else position + 1)[1]


def argument_of_p_in_list(text, position):
    """Judge the password in an argument list such as "sshpass", "-p", ...

    `position` is behind the quote that closes "sshpass". Return where the
    value stands and whether it is a literal, or None when the list has no
    -p before the command that sshpass runs.
    """
    while True:
        element = ELEMENT.match(text, position)
        if not element or not (element.group("string") or "").startswith("-"):
            return None
        letters = element.group("string")[1:].lstrip(SSHPASS_FLAGS)
        position = element.end()
        if letters[:1] == "p":
            if letters[1:]:
                return element.start("string"), is_literal(letters[1:])
            value = ELEMENT.match(text, position)
            if not value:
                return None
            if value.group("string") is None:
                return value.start("expression"), False
            return value.start("string"), is_literal(value.group("string"))
        if letters and letters[0] not in SSHPASS_ARGUMENTS:
            return None
        if len(letters) == 1:
            argument = ELEMENT.match(text, position)
            if not argument:
                return None
            position = argument.end()


def value_of_sshpass(text, assignment):
    """Judge the value behind `SSHPASS=` or `SSHPASS:`.

    Return whether it is a literal, or None where the text assigns nothing.
    """
    position = assignment.end()
    quoted = bool(OPENING.match(text, position).group("quote"))
    program_code = (
        assignment.group("key")
        or assignment.group("before")
        or (assignment.group("after") and not assignment.group("colon"))
    )
    if program_code:
        # os.environ["SSHPASS"] = ..., {"SSHPASS": ...}, SSHPASS = ...
        # A string is quoted there, and anything else is an expression.
        return quoted and is_literal(value_at(text, position))
    if assignment.group("colon") and not quoted:
        # A line of a YAML mapping. Its value is one word; several words
        # behind a colon are a sentence, and a comma ends a line of code.
        line_end = text.find("\n", position, position + REACH)
        rest = text[position : line_end if line_end != -1 else position + REACH]
        rest = re.split(r"\s#", rest)[0].strip()
        if not is_literal(rest):
            return False
        return None if re.search(r"\s", rest) or rest.endswith(",") else True
    name = assignment.start()
    if ARGUMENT_BEGINS.search(text, max(0, name - REACH), name) and EXPRESSION_ENDS.match(
        text, position, position + REACH
    ):
        return False
    return is_literal(value_at(text, position))


def written_words(text, position, limit):
    """Return the words that echo or printf is given, and where they end."""
    words, word = [], None
    while len(words) < 32:
        part = PART.match(text, position, limit)
        if not part:
            break
        position = part.end()
        if part.group("blanks"):
            if word is not None:
                words.append(word)
            word = None
        else:
            word = (word or "") + (part.group("quoted") or part.group("bare") or "")
    if word is not None:
        words.append(word)
    return words, position


def reads_standard_input(text, position):
    """Say whether the sudo whose word ends at `position` has -S or --stdin."""
    skip = False
    for _ in range(16):
        blanks = BLANKS.match(text, position)
        if not blanks:
            break
        word, position = word_at(text, blanks.end())
        if skip:
            skip = False
        elif word == "--stdin":
            return True
        elif not word.startswith("-") or word in ("-", "--"):
            break
        elif word.startswith("--"):
            skip = word in SUDO_LONG_ARGUMENTS
        else:
            for index, letter in enumerate(word[1:], 1):
                if letter == "S":
                    return True
                if letter in SUDO_ARGUMENTS:
                    skip = index == len(word) - 1
                    break
    return False


def behind_colon(word):
    """Return the password of `login:password`, as chpasswd reads a line."""
    return word.partition(":")[2] if ":" in word else word


def places(text):
    """Yield where one of the four forms stands in `text`.

    For each: the position in the text, the form, and whether a literal
    stands there.
    """
    for command in SSHPASS_COMMAND.finditer(text):
        if LIST_FOLLOWS.match(text, command.end()):
            found = argument_of_p_in_list(text, command.end() + 1)
            if found:
                yield found[0], SSHPASS_OPTION, found[1]
        else:
            position = argument_of_p(text, command.end())
            if position is not None:
                yield position, SSHPASS_OPTION, is_literal(value_at(text, position))

    for assignment in SSHPASS_ASSIGNED.finditer(text):
        literal = value_of_sshpass(text, assignment)
        if literal is not None:
            yield assignment.end(), SSHPASS_VALUE, bool(literal)

    for writer in WRITER.finditer(text):
        limit = writer.end() + REACH
        if text.find("|", writer.end(), limit) == -1:
            continue
        words, end = written_words(text, writer.end(), limit)
        if text[end : end + 1] != "|" or text[end + 1 : end + 2] == "|":
            continue
        # A table of a Markdown file writes the pipe as \|.
        words = [word for word in words if word.strip("\\")]
        # The options of echo, and the `--` that ends those of printf.
        options = r"-[neE]+" if writer.group("command") == "echo" else r"--"
        while words and re.fullmatch(options, words[0]):
            del words[0]
        target = PIPED_INTO.match(text, end + 1).group()
        if PAIR_COMMAND.search(target):
            literal = any(is_literal(behind_colon(word)) for word in words)
            yield writer.start(), PAIR_INPUT, literal
        elif any(reads_standard_input(target, sudo.end()) for sudo in SUDO.finditer(target)):
            yield writer.start(), SUDO_INPUT, any(is_literal(word) for word in words)

    for here in HERE_STRING.finditer(text):
        # The command that the here-string belongs to: the text before it,
        # back to the operator before that.
        command = OPERATOR.split(text[max(0, here.start() - REACH) : here.start()])[-1]
        value = value_at(text, here.end())
        if PAIR_COMMAND.search(command):
            yield here.end(), PAIR_INPUT, is_literal(behind_colon(value))
        elif any(reads_standard_input(command, sudo.end()) for sudo in SUDO.finditer(command)):
            yield here.end(), SUDO_INPUT, is_literal(value)


def sites(text):
    """Return a Site for each line and form of `text` that has one of the forms."""
    found, line, counted = {}, 1, 0
    for position, form, literal in sorted(set(places(text))):
        line += text.count("\n", counted, position)
        counted = position
        found[Site(line, form, literal)] = None
    return list(found)


class Unreadable(Exception):
    """The tree, or a file of it, cannot be read."""


def tree(rev):
    """Return the paths of each file in the tree of `rev`, by object name."""
    # -z: NUL-terminated names, never quoted or escaped by git.
    # --full-tree: list the whole tree even when run from a subdirectory.
    command = ["git", "ls-tree", "-r", "-z", "--full-tree", rev]
    listing = subprocess.run(command, stdout=subprocess.PIPE, check=False)
    if listing.returncode != 0:
        raise Unreadable(f"cannot list the tree of {ascii(rev)}")
    paths = {}
    for entry in listing.stdout.split(b"\0"):
        description, _, name = entry.partition(b"\t")
        # A submodule is a commit and has no file in this repository.
        if name and description.split()[1] == b"blob":
            oid = description.split()[2]
            paths.setdefault(oid, []).append(name.decode("utf-8", "surrogateescape"))
    return paths


def contents(oids):
    """Yield the bytes of each of the objects `oids`, in their order."""
    if not oids:
        return
    # The names go in through a file: a pipe would have to be written while
    # the answers are read.
    with tempfile.TemporaryFile() as names:
        names.write(b"\n".join(oids) + b"\n")
        names.seek(0)
        command = ["git", "cat-file", "--batch"]
        with subprocess.Popen(command, stdin=names, stdout=subprocess.PIPE) as batch:
            for oid in oids:
                header = batch.stdout.readline().split()
                if len(header) != 3 or header[1] != b"blob":
                    raise Unreadable(f"cannot read the object {oid.decode('ascii', 'replace')}")
                data = batch.stdout.read(int(header[2]))
                batch.stdout.read(1)
                yield data


def report(path, site):
    """Print one finding, as an error annotation when running in Actions."""
    message = f"{ascii(path)}:{site.line}: {site.form}"
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # Escape the command data and its properties the way @actions/core
        # does (escapeData and escapeProperty in
        # https://github.com/actions/toolkit/blob/main/packages/core/src/command.ts).
        file = path.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
        for character, escape in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A")):
            file = file.replace(character, escape)
            message = message.replace(character, escape)
        file = file.replace(":", "%3A").replace(",", "%2C")
        print(f"::error file={file},line={site.line},title=Tracked credentials check::{message}")
    else:
        print(message)


def count(number, noun):
    """Return `number` with `noun`, in the plural unless it is one."""
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Fail when a tracked file holds a login's password written out "
        "in a command or an assignment."
    )
    parser.add_argument("rev", nargs="?", default="HEAD", help="tree-ish to check (default: HEAD)")
    parser.add_argument("--list", action="store_true", help="also print the places that pass")
    args = parser.parse_args(argv)
    if args.rev.startswith("-"):
        parser.error(f"not a tree-ish: {ascii(args.rev)}")

    found = {}
    try:
        paths = tree(args.rev)
        for oid, data in zip(paths, contents(list(paths))):
            if any(word in data for word in WORDS):
                in_file = sites(data.decode("utf-8", "replace"))
                for path in paths[oid] if in_file else ():
                    found[path] = in_file
    except (OSError, Unreadable) as error:
        print(f"check_tracked_credentials: {error}", file=sys.stderr)
        return 2

    # Every path is printed with ascii(), which escapes control and non-ASCII
    # characters, so a file name cannot start a workflow command or garble
    # the log. The text of a place is never printed.
    files = sum(len(names) for names in paths.values())
    judged = failed = 0
    failed_files = set()
    for path in sorted(found):
        for site in found[path]:
            judged += 1
            if site.literal:
                failed += 1
                failed_files.add(path)
                report(path, site)
            elif args.list:
                print(f"{ascii(path)}:{site.line}: passes, no{site.form[1:]}")

    if failed:
        print(
            "A password is written out in a command or an assignment at "
            f"{count(failed, 'place')}, in {len(failed_files)} of "
            f"{count(files, 'tracked file')} of {ascii(args.rev)}. "
            "Write <password> in its place, or let the command take the value from a "
            "variable, a file or the environment. The forms and what passes are listed at "
            "the top of .github/scripts/check_tracked_credentials.py, and the rule is in "
            ".kiro/steering/builds.md. A password that has been pushed counts as known: "
            "change it where it is used."
        )
        return 1
    print(
        f"No password is written out in the {count(files, 'tracked file')} of "
        f"{ascii(args.rev)}: {count(judged, 'place')} of the four forms, none with a literal."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
