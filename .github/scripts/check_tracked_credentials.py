#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Fail when a tracked file holds a login's password written out in a command,
in an assignment or in a note behind `sudo`.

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

One run judges one tree. The workflow gives it the merge of a pull request
with its base branch, and not the commits of the pull request one by one.
So a literal that one commit adds and a later commit takes out again is on
GitHub from the push on, and no run names it. The staged files can be
judged before a commit holds them:

    python3 .github/scripts/check_tracked_credentials.py "$(git write-tree)"

The five forms. <password> marks the place that is judged:

  1. The password option of sshpass: `sshpass -p <password> ssh ...`, also
     `-p<password>`, also behind other options of sshpass, also of
     sshpass.exe, and as the elements "sshpass", "-p", "<password>" of an
     argument list in program code. The options may stand in a list of
     their own, as in spawn("sshpass", ["-p", "<password>"]) and
     ["sshpass"] + ["-p", "<password>"]. A string of such a list may stand
     in backquotes, the word sshpass too. The list may also be the value of
     the next key, as a configuration names a command and its arguments:
     {"command": "sshpass", "args": ["-p", "<password>"]}. The key follows
     a comma or stands on the next line, and `:`, `=`, `=>` or a blank
     gives it the list, as CMD has its list behind ENTRYPOINT in a
     Dockerfile. Only the options of sshpass itself are read: in
     `sshpass -e ssh -p <port>` the -p belongs to ssh and names a port.
  2. The value of SSHPASS, the variable that `sshpass -e` reads:
     - `SSHPASS=<password>` in a shell command, an environment file, a
       systemd unit or a Dockerfile, and `ENV SSHPASS <password>`;
     - `SSHPASS ?= <password>` and `export SSHPASS := <password>` in a
       Makefile;
     - `SSHPASS: <password>` in a YAML or JSON mapping, where one word
       stands behind the colon. What ends a sentence behind that word is
       not read with it: a point, a bracket, a quote, and the end of a
       code span in which the line stands;
     - a string in program code: `os.environ["SSHPASS"] = "<password>"`,
       `"SSHPASS" => "<password>"`, `SSHPASS = "<password>"`,
       `SSHPASS: str = "<password>"` and
       dict(os.environ, SSHPASS="<password>");
     - the argument behind the name in a call that sets the variable, or
       that reads it and takes a default as its next argument:
       os.putenv("SSHPASS", "<password>"), and so with setenv, setdefault,
       set_var, SetEnvironmentVariable, getenv and get, in any letter case;
     - the default that a shell gives the variable where it uses it:
       `${SSHPASS:-<password>}` and `${SSHPASS:=<password>}`.
  3. What echo or printf writes into a pipe whose next command runs sudo
     with -S or --stdin, also through ssh, and also where the pipe ends its
     line: `echo <password> | sudo -S true`. And a here-string of such a
     sudo: `sudo -S true <<< <password>`.
  4. The same for chpasswd, which sets the password of a login:
     `echo '<user>:<password>' | sudo chpasswd` and
     `sudo chpasswd <<< '<user>:<password>'`. The text behind the first
     colon is judged. A colon inside a variable is not that colon, as in
     "${LOGIN:-<user>}:<password>".
  5. The password of sudo as a note names it: the word sudo, also with
     `password`, `passwd` or `pw` behind it, and then one word in a code
     span of its own, as in "sudo password `<password>`" and
     "(sudo `<password>`)".

Forms 1 to 4 are the ways to hand a login's password to ssh and to sudo
without a prompt, and to set one. In each of them the position alone says
that the text is a password, so a literal there is a credential, whatever it
is. Form 5 is how a note names the password of sudo next to the command
that logs in. Its position says less: a command or an option can stand
there as well, and is then taken for a password (see below).

Lines. A form is read on one line, with these exceptions. A backslash at
the end of a line continues the command of sshpass, the words of echo or
printf, and the line at the pipe. The elements of an argument list and the
arguments of a call may stand on lines of their own. The command behind a
pipe may stand on the next line. And in forms 1 and 5 one line break may
stand between two words, with the indentation or the `>` of a quoted block
of Markdown behind it: a note whose lines are wrapped breaks a command at
any blank. So a line may end behind `sshpass`, behind one of its options
and behind its -p, and in a note behind `sudo` and behind the word
`password`. A finding names the line on which the password stands.

Blanks. A no-break space, and any other blank of Unicode, is read as a
blank: a note that was copied from a rendered page holds one where the
command has a blank.

What may stand in the place, and passes:

  - A placeholder in angle brackets: <password>.
  - A variable or a field that a shell, a template or a program fills in:
    "$DEVICE_PASSWORD", ${DEVICE_PASSWORD}, $env:DEVICE_PASSWORD,
    {password}, {{ password }}, ${{ secrets.DEVICE_PASSWORD }},
    #{password}, %s, %(password)s, %DEVICE_PASSWORD%.
  - In program code an expression that is not a quoted string: as an
    element of an argument list, as the argument of a call, as the value of
    a quoted key or of a name with blanks around the sign, and as a keyword
    argument of a call: ["sshpass", "-p", password],
    os.putenv("SSHPASS", password), env["SSHPASS"] = password,
    SSHPASS = os.environ["DEVICE_PASSWORD"] and
    dict(os.environ, SSHPASS=password). A string that ends at the place is
    no value either: "sshpass -p " + password.
  - A read from a file or from a command: "$(cat "$PASSWORD_FILE")", and
    a command in backquotes. One word in backquotes is no command: it is
    the code span of a note around the value alone, or a string of program
    code, as a template literal of TypeScript and a raw string of Go, and
    is judged as the value. `sshpass -f <file>` and `sshpass -e` have no
    password option at all.
  - Nothing, or asterisks, as a log writes a masked secret. Behind
    `SSHPASS:` also the null of YAML and the type of a string, as in
    `SSHPASS: str`, with which program code declares a field.

Anything else is a literal and fails, also a word that looks like a stand-in,
such as PASSWORD or changeme: a word can be a password. A default inside a
variable that stands in the place, as in ${DEVICE_PASSWORD:-<password>}, is
judged like the value.

A bare word as the value of SSHPASS. `SSHPASS = <word>` is an assignment of
program code, where the word is a name, and also a line of a Makefile or an
INI file, where it is the value. The same holds behind a quoted key and
inside the brackets of a call. There the word passes when it has the form of
an expression: it begins with a name of letters, digits, underscores and
dots, which a call, an index, a blank or the end of the expression follows,
or with a bracket, `$`, `*`, `&` or `@`. Any other word is a literal, as a
number is, a word with a hyphen and a word with `!` behind it. `?=` and the
words `export` and `override` before the name mark a Makefile: there every
bare word is a literal.

Limits. The check does not know what a text means, so it does not see:

  - a password in a sentence, in a URL (scheme://<user>:<password>@<host>),
    in the option of any other program, or in a code span that none of the
    words of form 5 stands before, as a login name and its password in two
    code spans;
  - a literal that has the form of a variable or of a placeholder;
  - a bare word in the form of an expression as the value of SSHPASS, where
    the paragraph above lets it pass: `SSHPASS = <word>` in an INI file
    reads like an assignment of program code;
  - the value of SSHPASS in a mapping that is written in braces with a
    further entry behind it, `{SSHPASS: <password>, ...}`, and a value
    behind `SSHPASS:` that further words follow on its line, also where a
    code span stands around the value alone or ends behind it: several
    words behind a colon read as a sentence;
  - a quoted value that begins with one of `+ , ) ] } ;` or with a blank,
    where a quote of the same kind stands unpaired before it, on its line
    and behind the last backquote, as an apostrophe does: it reads as the
    end of a string of program code;
  - a value of several words in backquotes: it reads as a command, also
    where it is a string of program code;
  - an argument list, a call or a quoted key of program code inside a
    string in which a backslash stands before each quote, as a notebook
    holds its code in strings of JSON. A command line in such a string is
    read, with its quotes;
  - a default that program code gives SSHPASS in another way than as the
    argument of one of the calls listed above: behind an operator, as in
    os.environ.get("SSHPASS") or "<password>" and
    process.env.SSHPASS || "<password>", and behind a further call;
  - a form that reaches over the end of a line in another way than "Lines"
    above says: echo or printf and its words on two lines, the pipe at the
    beginning of the next line where no backslash ends the line before,
    `sudo` and its -S on two lines, a here-string or the value of SSHPASS
    on the line behind its sign, and, in forms 1 and 5, an empty line
    between two words;
  - forms 1 and 5 in a comment whose mark begins the second line: form 5
    is not read there, and form 1 takes the mark for the word, so that
    the `*` of a block comment passes and a `#` fails;
  - the spellings of the forms that are not listed above, among them a pipe
    with a further command or a redirection between echo and sudo, a
    here-document, options that are added to an argument list in a later
    statement, the options in the list of a key that is not the next one
    behind the command, or that stands before it, an argument list of YAML
    with one element on each line or with elements that have no quotes, a
    call of another name, a declaration whose type has blanks, and a name
    and its value on two lines, as `name: SSHPASS` and `value: <password>`;
  - the value of a variable of any other name than SSHPASS;
  - a host name, an address, a port or a login name;
  - a file that does not write the words of the forms in ASCII letters, as
    one in UTF-16;
  - a literal in a commit that is not the one judged, as said above.

The rule in .kiro/steering/builds.md ("Device access in tracked files")
covers those. A finding names one place. A note often repeats the password
near the command, in a sentence that the check does not see, so the whole
file has to be searched for the same value.

What the check reads more strictly than a reader would, and how to write it.
No line and no file can be exempted from the check:

  - A word behind `sshpass -p` in a sentence is taken for a password. So
    is the first word of the next line where the option ends its line,
    also the `#` of a comment or the `-` of a list that begins that line.
    Put the option into a code span of its own: `sshpass -p`.
  - Quoted words or code spans with commas between them, of which the
    first ends in sshpass and the next is -p, are taken for an argument
    list, and the one behind them for the password. Name the option in one
    code span, as above.
  - A variable in a spelling that "What may stand in the place" does not
    list is taken for a literal, as `$PASSWORDS[0]` and `!DEVICE_PASSWORD!`
    are. Write it in a listed spelling, as `${PASSWORDS[0]}`, or give its
    value to a variable of that kind first.
  - A line that begins with -p, behind a line that ends in the word
    sshpass, is taken for the password option, as the removed line of a
    patch can be. Put another word at the end of the line before.
  - One word behind `SSHPASS:` is taken for the value, also inside a code
    span that holds both. In a list of variables, put the name alone into
    a code span, or write more than one word behind the colon.
  - What echo or printf pipes into `sudo -S` is taken for the password,
    also when it is meant for the command that sudo runs. `sudo -S` reads
    its password from that input. Leave out the -S, as in
    `echo 3 | sudo tee <file>`.
  - One word in a code span behind `sudo` is taken for the password, also a
    command or an option, and also at the beginning of the next line where
    `sudo` ends its line. Put `sudo` into the code span with it, as in
    `sudo reboot`, or into a code span of its own.
  - A quoted word as the default of a call that reads SSHPASS is taken for
    a password. Give None or the empty string as the default.
  - An expression as the value of SSHPASS that does not have the form
    described above is taken for a literal, as `a+b` is. Put blanks around
    the operator or brackets around the expression.
  - A string of program code that ends at the place is taken for the
    beginning of a quoted value where a backquote stands before the place
    in that string. Fill the value into the string with a format instead
    of joining strings there.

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
WORDS = (b"sshpass", b"SSHPASS", b"sudo", b"Sudo", b"SUDO", b"chpasswd")

# The five forms, as a finding names them.
SSHPASS_OPTION = "a literal after `sshpass -p`"
SSHPASS_VALUE = "a literal as the value of `SSHPASS`"
SUDO_INPUT = "a literal on the standard input of `sudo -S`"
PAIR_INPUT = "a literal on the standard input of `chpasswd`"
SUDO_NOTE = "a literal in a code span after `sudo`"
FORMS = (SSHPASS_OPTION, SSHPASS_VALUE, SUDO_INPUT, PAIR_INPUT, SUDO_NOTE)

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
    | \$(?i:env):[A-Za-z_][A-Za-z0-9_]*  # $env:NAME in PowerShell
    | \$+[A-Za-z_][A-Za-z0-9_]*     # $NAME
    | \$[0-9@*#?!$-]                # $1
    | \#\{[^{}\n]*\}                # #{password} in Ruby
    | \{[^{}\n]*\}                  # {password}, {}
    | %\([^()\n]*\)[sr]             # %(password)s
    | %[sqvrd]                      # %s
    | %[A-Za-z_][A-Za-z0-9_]*%      # %NAME%
    | \*+                           # ***
    | \\+[nrt]                      # the line end that echo -e and printf write
    """,
    re.VERBOSE,
)

# A default inside a variable: ${NAME:-default}, ${NAME:=default}. The
# default may hold a variable in braces of its own. %s is the name.
DEFAULT_OF = r"\$\{%s:?[-=](?P<default>(?:[^{}\n]|\{[^{}\n]*\})*)\}"
DEFAULT = re.compile(DEFAULT_OF % "[A-Za-z_][A-Za-z0-9_]*")

# One line break between two words, with the indentation or the `>` of a
# quoted block of Markdown behind it. A note whose lines are wrapped breaks a
# command at any blank.
LINE_BREAK = r"\r?\n[ \t>]*"

# Blanks between the words of a command: a line continued with a backslash
# included, and one line break of a wrapped note.
BLANKS = re.compile(r"(?:[ \t]|\\\r?\n)+(?:%s)?|%s" % (LINE_BREAK, LINE_BREAK))

# A blank of another kind than the blank and the tab, as the no-break space
# that a note has where it was copied from a rendered page. It ends a word
# like any blank, so it is read as one. Line breaks stay as they are.
OTHER_BLANK = re.compile(r"[^\S \t\r\n]")

# The quote that may open a word. Backslashes stand before it where the
# command is itself inside a string: "sshpass -p \"$DEVICE_PASSWORD\" ssh".
OPENING = re.compile(r"\\*(?P<quote>[\"']?)")

# Behind the quote that closes a string of program code: the code that
# supplies the value, as in "sshpass -p " + password, or the end of the line.
CODE_FOLLOWS = re.compile(r"[ \t]*[+,)\]};]|[ \t]+|\r?$", re.MULTILINE)

# A quote of a line, and what a backslash takes from being one.
QUOTE = re.compile(r"\\.|[\"']", re.DOTALL)

# The parts of a word that are taken whole, with the blanks and brackets
# inside them: a placeholder, a command, a variable or a field in braces, and
# a field with a name in brackets, as in %(password)s.
WHOLE = r"\\?<[^<>\n|]+>|\$\([^()\n]*\)|\$?\{\{[^{}\n]*\}\}|\$?\{[^{}\n]*\}|%\([^()\n]*\)[sr]"

# A word of a shell command that has no quotes.
WORD = re.compile(r"(?:%s|[^\s\"'`|;&()<>])*" % WHOLE)

SSHPASS_COMMAND = re.compile(r"(?<![\w-])sshpass(?:\.exe)?(?![\w-])")
SSHPASS_FLAGS = "ehvV"  # options of sshpass without an argument
SSHPASS_ARGUMENTS = "dfP"  # -d number, -f file, -P prompt

# Behind the word sshpass: it is an element of an argument list in program
# code, as in ["sshpass", "-p", password, "ssh"]. The word may stand in
# backquotes, as a template literal of TypeScript and a raw string of Go.
LIST_FOLLOWS = re.compile(r"[\"'`]\s*(?:,|\]\s*\+)")

# An element of such a list: a quoted string, or an expression up to the
# next comma or closing bracket. One word in backquotes is a string as well.
# Several words in backquotes are a command, and so an expression.
AN_ELEMENT = r"""
    (?: [A-Za-z]{0,2}(?P<quote>["'`])
        (?P<string>(?<=`)[^`\s]{1,%(reach)d}|(?<!`)[^\n]{0,%(reach)d}?)(?P=quote)
      | (?P<expression>[^\s,"'\])][^,\n\])]{0,%(reach)d})
    )
    """

# The next element of the list. Before it stands a comma, also with the
# bracket that opens a list of the options alone, as in
# spawn("sshpass", ["-p", password]), or the `] + [` between two lists.
ELEMENT = re.compile(
    r"\s*(?:,|\]\s*\+)\s*(?:[\[(]\s*)?" + AN_ELEMENT % {"reach": REACH}, re.VERBOSE
)

# Behind the word sshpass: its entry of a configuration ends, with a comma or
# with its line, and the next entry holds the options in a list of its own,
# as in {"command": "sshpass", "args": ["-p", "<password>"]}. The key of that
# entry may have quotes, and `:`, `=`, `=>` or a blank gives it its value,
# the last as CMD follows ENTRYPOINT in a Dockerfile. The match ends where
# that value begins.
ARGUMENTS_FOLLOW = re.compile(
    r"""
    ["'`]?[ \t]*(?:\][ \t]*)?           # the value of the command ends,
    (?:,\s*|\r?\n\s*)                   # and its entry
    ["'`]?[A-Za-z_][\w.-]*["'`]?        # the key of the next entry
    (?:[ \t]*[:=]>?[ \t]*|[ \t]+)       # is given its value
    """,
    re.VERBOSE,
)

# The value of that key where it is a list or a tuple of the options: its
# bracket and its first element.
FIRST_ELEMENT = re.compile(r"[\[(]\s*" + AN_ELEMENT % {"reach": REACH}, re.VERBOSE)

# SSHPASS as the name that is given a value. Not $SSHPASS and ${SSHPASS},
# which use the value, and not `==` and `=~`, which compare it. `=>` gives a
# quoted key its value in Ruby and PHP.
SSHPASS_ASSIGNED = re.compile(
    r"""
    (?<![\w$])(?<!\$\{)SSHPASS
    (?P<key>["']?)\]?               # the name as a quoted key: "SSHPASS", ["SSHPASS"]
    (?P<before>[ \t]*)
    (?: (?P<colon>:)(?=[ \t"']) | (?P<sign>[:?+]?=>?)(?!=|~[ \t]) )
    (?P<after>[ \t]*)
    """,
    re.VERBOSE,
)

# Before the name, where blanks stand around the sign: the line is one of a
# Makefile, as in `export SSHPASS := <value>`. A shell has no blanks there,
# and program code has no such word directly before a name.
MAKEFILE_BEFORE = re.compile(r"(?<![\w-])(?:export|override)[ \t]+$")

# Behind the value of `SSHPASS:`, what ends the sentence or the brackets in
# which a note names the line.
SENTENCE_ENDS = ".;:)\"'"

# Behind `SSHPASS:`, a type and a sign: the name is declared with a type and
# given a value, as in `SSHPASS: str = ...`. A blank stands before the sign:
# without one the word is a value of YAML that holds a sign.
DECLARED_WITH = re.compile(r"[^\s=]+[ \t]+=(?!=)[ \t]*")

# Behind `SSHPASS:`, one word that is no value: the null of YAML, and the
# type of a string with which program code declares a field of that name.
NO_VALUE = re.compile(
    r"~|null|Null|NULL"
    r"|(?:(?:str|string|String|bytes|SecretStr)|Optional\[(?:str|bytes|SecretStr)\])[;,]?"
)

# The letters before the quote of a string of program code, as in f"...".
STRING_PREFIX = re.compile(r"[A-Za-z]{1,2}(?=[\"'])")

# A value of program code that is no string. It begins with a name, also one
# with dots, which a call, an index, a blank, or the end of the expression
# or of the line follows; or with a bracket, a `$` or a comment. The
# expression also ends where the string or the code span ends in which the
# code stands.
EXPRESSION = re.compile(
    r"[$(\[{#]|[*&@]*[A-Za-z_][\w.]*(?:[(\[]|(?=[\s,;)\]}\"'`])|$)", re.MULTILINE
)

# The word that stands as such a value, up to the end of the expression.
BARE_WORD = re.compile(r"(?:%s|[^\s\"'`,;)\]}])*" % WHOLE)

# SSHPASS as a keyword argument of program code, as in
# dict(os.environ, SSHPASS=password): the name follows a bracket or a comma
# inside the brackets of a call, and the value begins with a name.
ARGUMENT_BEGINS = re.compile(r"[(,]\s*$")
ARGUMENT = re.compile(r"[*&]*[A-Za-z_][\w.]*(?:[(\[]|[ \t]*(?:[,)]|\r?$))", re.MULTILINE)
BRACKET = re.compile(r"[()\[\]{}]")
CALL_REACH = 10 * REACH

# A call that is given the name SSHPASS and then its value: one that sets a
# variable of the environment, as os.putenv("SSHPASS", ...),
# monkeypatch.setenv("SSHPASS", ...), os.environ.setdefault("SSHPASS", ...)
# and os.Setenv("SSHPASS", ...) of Go, and one that reads it with a default,
# as os.environ.get("SSHPASS", ...). The value is the next argument.
SSHPASS_SET = re.compile(
    r"(?<![A-Za-z])(?i:(?:get|put|set)_?env|get|setdefault|set_var|setenvironmentvariable)"
    r"\(\s*[\"']SSHPASS[\"']"
)

# The older form of ENV in a Dockerfile: the name, a blank, and the value.
SSHPASS_ENV = re.compile(r"^[ \t]*ENV[ \t]+SSHPASS[ \t]+(?=\S)", re.MULTILINE)

# The default that a shell gives SSHPASS where it uses the variable, also
# outside an assignment, as in : "${SSHPASS:=<password>}".
SSHPASS_DEFAULT = re.compile(DEFAULT_OF % "SSHPASS")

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

# The command that a pipe leads into, up to the next operator. It may stand
# on the next line, where the pipe ends its line.
PIPE_ENDS = re.compile(r"[ \t]*(?:\\?\r?\n[ \t]*)?")
PIPED_INTO = re.compile(r"[^|;&\n]{0,%d}" % REACH)

SUDO = re.compile(r"(?<![\w-])sudo(?![\w-])")
SUDO_ARGUMENTS = "CDghpRrTtUu"  # options of sudo that take an argument
SUDO_LONG_ARGUMENTS = frozenset(
    "--chdir --chroot --close-from --command-timeout --group --host "
    "--other-user --prompt --role --type --user".split()
)
# chpasswd, which reads pairs of a login and its new password.
PAIR_COMMAND = re.compile(r"(?<![\w-])chpasswd(?![\w-])")

# A variable that holds a colon of its own, where it stands in such a pair.
WITH_A_COLON = re.compile(r"\$\{[^{}\n]*\}|\$(?i:env):")

# A here-string, up to the word behind it, and the operators that end the
# command before it.
HERE_STRING = re.compile(r"<<<[ \t]*")
OPERATOR = re.compile(r"[|;&\n]")

# The password of sudo as a note names it: the word sudo, also with the word
# password, passwd or pw behind it, and then one word in a code span of its
# own. A path or a word directly behind the span makes it a command in
# backquotes, as in sudo `pwd`/install.sh. Between two of the words one line
# break may stand in the place of the blanks, or behind them.
NOTE_BLANKS = r"(?:[ \t]+(?:%s)?|%s)" % (LINE_BREAK, LINE_BREAK)
SUDO_NAMED = re.compile(
    r"(?<![\w-])(?i:sudo)%(blanks)s"
    r"(?:(?i:password|passwd|pw)(?:[ \t]*[:=]|%(blanks)sis)?(?:%(blanks)s)?)?"
    r"`(?P<value>[^`\s]{1,%(reach)d})`(?![\w/])" % {"blanks": NOTE_BLANKS, "reach": REACH}
)


def is_literal(value):
    """Say whether `value`, the text in the place of a password, is a literal."""
    if any(is_literal(match.group("default")) for match in DEFAULT.finditer(value)):
        return True
    rest = None
    while rest != value:
        # Again, until nothing more goes: ${NAME:-${OTHER}} goes in two steps.
        rest, value = value, FILLED_IN.sub("", value)
    # A bracket that closes a list behind the value is not the value, as in
    # [FOO=1, SSHPASS=<password>], and neither is the backslash before a
    # quote.
    return bool(rest.strip(" \t\r\"'\\]}"))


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


def line_start(text, position):
    """Return where the line of `position` begins, at most LINE_REACH before it."""
    back = max(0, position - LINE_REACH)
    return max(text.rfind("\n", back, position) + 1, back)


def open_quotes(text, position):
    """Return the quotes of the strings that are open at `position`.

    The line is read from its beginning, or from the last backquote before
    `position`: a code span of a note and a command in backquotes begin
    anew. A quote opens a string, and the same quote closes it together
    with every string that was opened inside it.
    """
    start = line_start(text, position)
    start = max(start, text.rfind("`", start, position) + 1)
    opened = ""
    for quote in QUOTE.finditer(text, start, position):
        if quote.group() in "\"'":
            at = opened.find(quote.group())
            opened = opened + quote.group() if at == -1 else opened[:at]
    return opened


def ends_a_string(text, opening):
    """Say whether a string of program code ends where `opening` matched.

    `opening` is the match of OPENING at a place, with a quote. That quote
    ends a string when it closes one that was opened before it on the line,
    as in "sshpass -p " + password. It also ends one when it stands inside
    such a string and the quote behind it closes the string, as in
    'sshpass -p "' + password + '" ssh'. Code that supplies the value has
    to follow. A quote that opens a string begins a value, whatever the
    value begins with.
    """
    end = opening.end()
    behind = text[end : end + 1]
    follows = CODE_FOLLOWS.match(text, end)
    follows_behind = behind in ("'", '"') and CODE_FOLLOWS.match(text, end + 1)
    if not follows and not follows_behind:
        return False
    opened = open_quotes(text, opening.start())
    if end - opening.start() == 1 and opening.group("quote") in opened:
        return bool(follows)
    # The quote is escaped, or no string of its kind is open: it stands
    # inside a string, and only the quote behind it can close that one.
    return bool(follows_behind) and behind in opened


def value_at(text, position, command=None):
    """Return the text that stands as a value at `position`.

    The empty string is returned where no value stands, and where a command
    or program code supplies it when it runs. `command` is where the
    command of the value begins, when that may be on the line before.
    """
    opening = OPENING.match(text, position)
    start = opening.end()
    if text.startswith("$(", start):
        return ""
    if text.startswith("`", start):
        # A backquote here ends the code span of a note in which the command
        # stands, or it begins a command, which has blanks in it, or it
        # begins a code span around the value alone. The code span of the
        # command opens on the line on which the command begins.
        end = text.find("`", start + 1, start + REACH)
        value = text[start + 1 : end] if end != -1 else " "
        opens = line_start(text, start if command is None else command)
        in_code_span = text.count("`", opens, start) % 2
        return "" if in_code_span or re.search(r"\s", value) else value.rstrip(".,;:")
    if opening.group("quote") and ends_a_string(text, opening):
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
        if not text[position : position + 1].strip():
            # A dash by itself is no option. It is the mark of a list item
            # where the next line begins with it.
            return None
        while text[position : position + 1] and text[position] in SSHPASS_FLAGS:
            position += 1
        letter = text[position : position + 1]
        if letter == "p":
            blanks = BLANKS.match(text, position + 1)
            return blanks.end() if blanks else position + 1
        if letter and letter in SSHPASS_ARGUMENTS:
            blanks = BLANKS.match(text, position + 1)
            position = word_at(text, blanks.end() if blanks else position + 1)[1]


def argument_of_p_in_list(text, position, first=ELEMENT):
    """Judge the password in an argument list such as "sshpass", "-p", ...

    `position` is behind the quote that closes "sshpass". With FIRST_ELEMENT
    as `first` it is the bracket of a list that holds the options alone.
    Return where the value stands and whether it is a literal, or None when
    the list has no -p before the command that sshpass runs.
    """
    element = first.match(text, position)
    while True:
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
        element = ELEMENT.match(text, position)


def in_a_call(text, position):
    """Say whether `position` stands directly inside the brackets of a call.

    The text is read backwards for the bracket that is still open at
    `position`. It is the bracket of a call when a name or a closing bracket
    stands directly before it, as in dict(, run( and handlers[0](.
    """
    depth = 0
    brackets = list(BRACKET.finditer(text, max(0, position - CALL_REACH), position))
    for bracket in reversed(brackets):
        if bracket.group() in ")]}":
            depth += 1
        elif depth:
            depth -= 1
        else:
            before = text[max(0, bracket.start() - 1) : bracket.start()]
            return bracket.group() == "(" and (before.isalnum() or before in ("_", ")", "]"))
    return False


def value_in_code(text, position):
    """Judge the value that program code gives SSHPASS at `position`.

    A quoted string is judged like any value, and so is one word in
    backquotes. Anything else is an expression when it has the form of one,
    and a literal when it has not, as the word behind the sign in a
    Makefile or an INI file.
    """
    prefix = STRING_PREFIX.match(text, position)
    if prefix:
        position = prefix.end()
    if OPENING.match(text, position).group("quote") or text.startswith("`", position):
        return is_literal(value_at(text, position))
    word = BARE_WORD.match(text, position, position + REACH).group()
    return is_literal(word.rstrip(".:\\")) and not EXPRESSION.match(text, position)


def value_of_sshpass(text, assignment):
    """Judge the value behind `SSHPASS=` or `SSHPASS:`.

    Return whether it is a literal, or None where the text assigns nothing.
    """
    name, position = assignment.start(), assignment.end()
    colon = assignment.group("colon")
    quoted = bool(OPENING.match(text, position).group("quote"))
    spaced = assignment.group("before") or (assignment.group("after") and not colon)
    makefile = assignment.group("sign") == "?=" or (
        spaced and MAKEFILE_BEFORE.search(text, max(0, name - REACH), name)
    )
    if (assignment.group("key") or spaced) and not makefile:
        # os.environ["SSHPASS"] = ..., {"SSHPASS": ...}, SSHPASS = ...
        return value_in_code(text, position)
    if colon and not quoted:
        declared = DECLARED_WITH.match(text, position)
        if declared:
            # SSHPASS: str = ...
            return value_in_code(text, declared.end())
        # A line of a YAML mapping. Its value is one word; several words
        # behind a colon are a sentence, and a comma ends a line of code.
        line_end = text.find("\n", position, position + REACH)
        rest = text[position : line_end if line_end != -1 else position + REACH]
        rest = re.split(r"\s#", rest)[0].strip()
        # The point, the bracket or the quote of a sentence behind the value
        # is not the value, as in "(Set SSHPASS: <password>.)".
        value = rest.rstrip(SENTENCE_ENDS)
        if "`" not in value.rstrip("`"):
            # Neither is the end of a code span in which the line stands, as
            # in "- `SSHPASS: <password>`".
            value = value.rstrip("`").rstrip(SENTENCE_ENDS)
        elif re.fullmatch(r"`[^`]+`", value):
            # The code span of a note around the value alone.
            rest = value = value[1:-1]
        if not is_literal(rest) or NO_VALUE.fullmatch(value):
            return False
        if value != rest and not is_literal(value):
            return False
        return None if re.search(r"\s", rest) or rest.endswith(",") else True
    if (
        not makefile
        and ARGUMENT_BEGINS.search(text, max(0, name - REACH), name)
        and ARGUMENT.match(text, position)
        and in_a_call(text, name)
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
    """Return the password of `login:password`, as chpasswd reads a line.

    The colon inside a variable does not end the login, as in
    ${LOGIN:-<user>} and $env:LOGIN.
    """
    colon = WITH_A_COLON.sub(lambda variable: "$" * len(variable.group()), word).find(":")
    return word[colon + 1 :] if colon != -1 else word


def places(text):
    """Yield where one of the five forms stands in `text`.

    For each: the position in the text, the form, and whether a literal
    stands there.
    """
    for command in SSHPASS_COMMAND.finditer(text):
        under_a_key = ARGUMENTS_FOLLOW.match(text, command.end())
        if under_a_key:
            # The options stand in the list of the next entry.
            found = argument_of_p_in_list(text, under_a_key.end(), FIRST_ELEMENT)
            if found:
                yield found[0], SSHPASS_OPTION, found[1]
        elif LIST_FOLLOWS.match(text, command.end()):
            found = argument_of_p_in_list(text, command.end() + 1)
            if found:
                yield found[0], SSHPASS_OPTION, found[1]
        else:
            position = argument_of_p(text, command.end())
            if position is not None:
                value = value_at(text, position, command.start())
                yield position, SSHPASS_OPTION, is_literal(value)

    for assignment in SSHPASS_ASSIGNED.finditer(text):
        literal = value_of_sshpass(text, assignment)
        if literal is not None:
            yield assignment.end(), SSHPASS_VALUE, bool(literal)

    for variable in SSHPASS_DEFAULT.finditer(text):
        default = variable.group("default")
        yield variable.start("default"), SSHPASS_VALUE, is_literal(default)

    for call in SSHPASS_SET.finditer(text):
        # In a call only a string is a literal.
        value = ELEMENT.match(text, call.end())
        if value and value.group("string") is not None:
            yield value.start("string"), SSHPASS_VALUE, is_literal(value.group("string"))
        elif value:
            yield value.start("expression"), SSHPASS_VALUE, False

    for line in SSHPASS_ENV.finditer(text):
        yield line.end(), SSHPASS_VALUE, is_literal(value_at(text, line.end()))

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
        target = PIPED_INTO.match(text, PIPE_ENDS.match(text, end + 1).end()).group()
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

    for note in SUDO_NAMED.finditer(text):
        yield note.start("value"), SUDO_NOTE, is_literal(note.group("value"))


def sites(text):
    """Return a Site for each line and form of `text` that has one of the forms."""
    text = OTHER_BLANK.sub(" ", text)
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
        "in a command, in an assignment or in a note behind `sudo`."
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
            f"A password is written out at {count(failed, 'place')}, in "
            f"{len(failed_files)} of {count(files, 'tracked file')} of {ascii(args.rev)}.\n"
            "- Write <password> in its place, or let the command take the value from a "
            "variable, a file or the environment.\n"
            "- Then search each of these files for the same value and take it out everywhere. "
            "A finding names one place, and a note often repeats the password near the "
            "command, in a sentence that the check does not see.\n"
            "- If the commit that holds it is not pushed yet, take it out of that commit, "
            "not in a later commit: what is pushed stays in the history.\n"
            "- If the commit is pushed, as the commits of a pull request are, the password "
            "counts as known and has to be changed where it is used. Tell the person who "
            "is responsible for it, without repeating the value. Take it out of the files "
            "with a new commit, and do not rewrite a pushed commit unless the owner of the "
            "repository says so.\n"
            "- If no password stands at a named place, the top of "
            ".github/scripts/check_tracked_credentials.py says how to write the line so "
            "that it passes. It lists the forms and what passes, and the rule is in "
            ".kiro/steering/builds.md."
        )
        return 1
    print(
        f"No password is written out in the {count(files, 'tracked file')} of "
        f"{ascii(args.rev)}: {count(judged, 'place')} of the five forms, none with a literal."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
