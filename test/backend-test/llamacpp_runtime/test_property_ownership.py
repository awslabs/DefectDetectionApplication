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
"""Property test for the repair of the owners and modes of the runtime's
directory.

**Feature: llamacpp-engine-support, Property 26: Owner and mode repair**

**Validates: Requirements 6.4, 17.2, 17.10**

Two halves.

* The rule for one entry. For any role, kind, owner, group, mode and link
  count, and any backend's and engine's user, ``repair_action`` gives the
  answer of the table that this file states itself, in ``meets_its_row``
  and ``otherwise``. Beside the generated entries, every entry of a grid
  is checked in every run.
* The walk. For any runtime directory under a temporary directory, with
  directories, regular files, files with a second name outside the
  directory, FIFOs and symbolic links that lead inside and outside it,
  with any owners and modes, ``repair_runtime_directory`` does what
  ``Expected`` below works out from the tree's description and the table:
  it sets right what the table says, removes what the table says, makes
  the directories that are missing, and stops at the first entry the
  table refuses. It changes nothing else, inside the directory or outside
  it. Beside a model file a tree can have the file's marker, the record
  of its verification, as a regular file or as a symbolic link that leads
  out of the directory. The repair removes it exactly when it sets the
  file's owner or mode, before it changes the file, and removes no other
  marker.

The trees are real: every directory, file, link and FIFO is made on the
file system, and the repair opens, lists and removes them there. Only the
owners and modes are stood in for (``llamacpp_fakes.TreeOwners``), because
no test runs as root: what an entry has is kept by its inode, and
``fchown`` and ``fchmod`` are recorded.

Runs under ``--noconftest`` and needs pytest and Hypothesis.

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_property_ownership.py \
        -q -p no:cacheprovider --noconftest
"""
import copy
import os
import shutil
import stat
import tempfile

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from llamacpp_fakes import TreeOwners
from llamacpp_runtime.constants import ENGINE_GID, ENGINE_UID
from llamacpp_runtime.ownership import (
    KIND_BLOCK_DEVICE,
    KIND_CHARACTER_DEVICE,
    KIND_DIRECTORY,
    KIND_FIFO,
    KIND_FILE,
    KIND_LINK,
    KIND_OTHER,
    KIND_SOCKET,
    LEAVE,
    REFUSE,
    REMOVE,
    ROLE_CUDA_CACHE,
    ROLE_INSIDE,
    ROLE_MODEL_DIRECTORY,
    ROLE_MODEL_FILE,
    ROLE_ROOT,
    ROLE_STATE,
    ROLE_STORE,
    SET,
    RepairRefused,
    repair_action,
    repair_runtime_directory,
)

ROLES = (ROLE_ROOT, ROLE_STORE, ROLE_MODEL_DIRECTORY, ROLE_MODEL_FILE,
         ROLE_STATE, ROLE_CUDA_CACHE, ROLE_INSIDE)
KINDS = (KIND_DIRECTORY, KIND_FILE, KIND_LINK, KIND_FIFO, KIND_SOCKET,
         KIND_CHARACTER_DEVICE, KIND_BLOCK_DEVICE, KIND_OTHER)

#: The roles that expect a directory of the backend's user, and of the
#: engine's.
OF_THE_BACKEND = (ROLE_ROOT, ROLE_STORE, ROLE_MODEL_DIRECTORY)
OF_THE_ENGINE = (ROLE_STATE, ROLE_CUDA_CACHE)

UIDS = (0, 1000, 2001, ENGINE_UID)
GIDS = (0, 1000, 2002, ENGINE_GID)

users = st.tuples(st.sampled_from(UIDS), st.sampled_from(GIDS))
modes = st.one_of(
    st.sampled_from([0o755, 0o700, 0o644, 0o600, 0o770, 0o664, 0o640,
                     0o604, 0o000, 0o777, 0o2755, 0o1777]),
    st.integers(0, 0o7777))


# ---------------------------------------------------------------------------
# The table
# ---------------------------------------------------------------------------


def meets_its_row(role, kind, owner, group, mode, links, backend, engine):
    """The table's column "left as it is when"."""
    if role in OF_THE_BACKEND:
        return kind == KIND_DIRECTORY and (owner, group, mode) == (
            backend[0], backend[1], 0o755)
    if role in OF_THE_ENGINE:
        return kind == KIND_DIRECTORY and (owner, group, mode) == (
            engine[0], engine[1], 0o700)
    if role == ROLE_MODEL_FILE:
        if kind != KIND_FILE:
            return False
        if backend[0] == engine[0]:
            # One user for both, which only a test passes.
            return True
        can_read = mode & (0o040 if group == engine[1] else 0o004)
        return owner != engine[0] and bool(can_read)
    # Inside the state directory or the CUDA cache directory.
    if kind == KIND_DIRECTORY:
        return owner == engine[0] and mode & 0o700 == 0o700
    if kind == KIND_FILE and links == 1:
        return owner == engine[0] and mode & 0o600 == 0o600
    return False


def otherwise(role, kind, links, backend, engine):
    """The table's column "otherwise", for an entry that does not meet
    its row: ``(SET, owner, group, mode)``, ``(REMOVE,)`` or
    ``(REFUSE,)``."""
    if role in OF_THE_BACKEND:
        if kind == KIND_DIRECTORY:
            return (SET, backend[0], backend[1], 0o755)
        return (REFUSE,)
    if role in OF_THE_ENGINE:
        if kind == KIND_DIRECTORY:
            return (SET, engine[0], engine[1], 0o700)
        return (REFUSE,)
    if role == ROLE_MODEL_FILE:
        if kind == KIND_FILE and links == 1:
            return (SET, backend[0], backend[1], 0o644)
        return (REFUSE,)
    if kind == KIND_DIRECTORY:
        return (SET, engine[0], engine[1], 0o700)
    if kind == KIND_FILE and links == 1:
        return (SET, engine[0], engine[1], 0o600)
    return (REMOVE,)


def row(role, kind, owner, group, mode, links, backend, engine):
    """What the table says for an entry."""
    if meets_its_row(role, kind, owner, group, mode, links, backend,
                     engine):
        return (LEAVE,)
    return otherwise(role, kind, links, backend, engine)


def answered(action):
    """An answer of ``repair_action`` in the form of :func:`row`."""
    if action.verb == SET:
        return (SET, action.owner, action.group, action.mode)
    return (action.verb,)


@settings(deadline=None)
@given(role=st.sampled_from(ROLES), kind=st.sampled_from(KINDS),
       owner=st.sampled_from(UIDS), group=st.sampled_from(GIDS), mode=modes,
       links=st.sampled_from([1, 1, 2, 3]), backend=users, engine=users)
def test_the_answer_for_an_entry_is_the_one_of_the_table(
        role, kind, owner, group, mode, links, backend, engine):
    """**Feature: llamacpp-engine-support, Property 26: Owner and mode repair**

    **Validates: Requirements 6.4, 17.2, 17.10**

    For any entry of the runtime's directory, given by its role, kind,
    owner, group, mode and link count, and any backend's and engine's
    user, ``repair_action`` returns the answer of the table. It leaves an
    entry exactly when the entry meets its row. It returns an owner and a
    mode only for a directory or for a regular file with one link, and an
    entry that got them meets its row. It returns "remove" only for an
    entry inside the state directory or the CUDA cache directory. It
    refuses, with a sentence, every symbolic link and every other kind of
    entry where a directory or a model file is expected, and every model
    file with more than one link that the engine's user cannot read or
    that it owns. When the two users differ, it never leaves a root, a
    store directory or a model file that the engine's user owns.
    """
    check_answer(role, kind, owner, group, mode, links, backend, engine)


def check_answer(role, kind, owner, group, mode, links, backend, engine):
    """The answer of ``repair_action`` for one entry against the table,
    and against each sentence of the property."""
    entry = (role, kind, owner, group, mode, links, backend, engine)

    action = repair_action(*entry)

    assert answered(action) == row(*entry), entry
    assert (action.verb == LEAVE) == meets_its_row(*entry)
    assert bool(action.reason) == (action.verb == REFUSE)
    if action.verb == SET:
        assert kind == KIND_DIRECTORY or (kind == KIND_FILE and links == 1)
        # What it gets is right: a second repair leaves it.
        assert repair_action(
            role, kind, action.owner, action.group, action.mode, links,
            backend, engine).verb == LEAVE
    else:
        assert (action.owner, action.group, action.mode) == (
            None, None, None)
    if action.verb == REMOVE:
        assert role == ROLE_INSIDE
    expects_a_file = role == ROLE_MODEL_FILE
    if role != ROLE_INSIDE and kind != (
            KIND_FILE if expects_a_file else KIND_DIRECTORY):
        assert action.verb == REFUSE
        if kind == KIND_LINK:
            assert "symbolic link is not followed" in action.reason
    one_user = backend[0] == engine[0]
    if expects_a_file and kind == KIND_FILE and not one_user:
        can_read = mode & (stat.S_IRGRP if group == engine[1]
                           else stat.S_IROTH)
        if owner == engine[0] or not can_read:
            assert action.verb == (SET if links == 1 else REFUSE)
            if links > 1:
                assert "more than one link" in action.reason
    if not one_user and action.verb == LEAVE and role in (
            ROLE_ROOT, ROLE_STORE, ROLE_MODEL_DIRECTORY, ROLE_MODEL_FILE):
        assert owner != engine[0]


#: The modes and the pairs of users of the grid: what a row of the table
#: tells apart, and what an older setup script and an operator leave.
GRID_MODES = (0o755, 0o700, 0o644, 0o600, 0o640, 0o604, 0o660, 0o770, 0o500,
              0o400, 0o200, 0o004, 0o040, 0o000, 0o777, 0o2755)
GRID_USERS = (
    ((0, 0), (ENGINE_UID, ENGINE_GID)),
    ((1000, 1000), (2001, 2002)),
    # One group for both, one user id with two groups, and one user.
    ((0, 0), (ENGINE_UID, 0)),
    ((1000, 1000), (1000, 2002)),
    ((0, 0), (0, 0)),
)


def test_the_answer_is_the_one_of_the_table_for_every_entry_of_a_grid():
    """The first half of the property, for every entry of a grid: each
    role with each kind, with each owner and group that one of the two
    users has or that neither has, with each mode of ``GRID_MODES`` and
    with one link and two. So every row of the table is met in every
    run, whatever the examples of that run are."""
    checked = 0
    for backend, engine in GRID_USERS:
        owners = sorted({0, backend[0], engine[0], 2005})
        groups = sorted({0, backend[1], engine[1], 2006})
        for role in ROLES:
            for kind in KINDS:
                for owner in owners:
                    for group in groups:
                        for mode in GRID_MODES:
                            for links in (1, 2):
                                check_answer(role, kind, owner, group, mode,
                                             links, backend, engine)
                                checked += 1
    assert checked > 80000


@pytest.mark.parametrize("role", ["", "weights", None])
def test_a_role_that_the_table_does_not_have_is_an_error(role):
    with pytest.raises(ValueError):
        repair_action(role, KIND_DIRECTORY, 0, 0, 0o755, 2, (0, 0),
                      (ENGINE_UID, ENGINE_GID))


# ---------------------------------------------------------------------------
# Trees
# ---------------------------------------------------------------------------

#: The kinds of an entry of a described tree, and what a reading of each
#: finds: its kind and its link count. ``linked`` is a regular file with
#: a second name outside the runtime's directory.
FOUND = {"dir": (KIND_DIRECTORY, 2), "file": (KIND_FILE, 1),
         "linked": (KIND_FILE, 2), "link": (KIND_LINK, 1),
         "fifo": (KIND_FIFO, 1)}

#: Where the files of a model can be, below the store. Several share a
#: directory.
MODEL_PATHS = (("org--m", "r1", "m.gguf"), ("org--m", "r1", "p.gguf"),
               ("org--m", "r1", "q4", "s.gguf"), ("org--n", "r2", "n.gguf"))

#: Where a symbolic link leads: outside the runtime's directory, to the
#: directory itself and to its store, and nowhere.
TARGETS = ("outside-directory", "outside-file", "the-root", "the-store",
           "nowhere")

#: What the name of a model file's marker adds to the file's name, as the
#: weights step writes it.
MARKER_SUFFIX = ".dda-verified.json"

PAIRS = (
    ((0, 0), (ENGINE_UID, ENGINE_GID)),
    ((0, 0), (ENGINE_UID, ENGINE_GID)),
    ((1000, 1000), (2001, 2002)),
    # One group for both, and one user for both.
    ((0, 0), (ENGINE_UID, 0)),
    ((1000, 1000), (1000, 2002)),
    ((0, 0), (0, 0)),
)


def right_for(role, kind, backend, engine):
    """The owner, group and mode that the table asks of an entry."""
    if role in OF_THE_BACKEND:
        return backend + (0o755,)
    if role == ROLE_MODEL_FILE:
        return backend + (0o644,)
    if role in OF_THE_ENGINE or kind == "dir":
        return engine + (0o700,)
    return engine + (0o600,)


@st.composite
def entries(draw, role, kinds, backend, engine, depth=0):
    """An entry of one of ``kinds``. Half of the entries have what the
    table asks of them, so that a walk gets past them."""
    kind = draw(st.sampled_from(kinds))
    if kind is None:
        return None
    if draw(st.booleans()):
        has = right_for(role, kind, backend, engine)
    else:
        has = (draw(st.sampled_from(UIDS)), draw(st.sampled_from(GIDS)),
               draw(modes))
    entry = {"kind": kind, "has": has}
    if kind == "link":
        entry["has"] = has[:2] + (0o777,)
        entry["target"] = draw(st.sampled_from(TARGETS))
    if kind == "dir":
        entry["children"] = {}
        # What the engine's two directories hold, two levels deep.
        if (role == ROLE_INSIDE or role in OF_THE_ENGINE) and depth < 2:
            names = ("d", "e") if depth else ("a", "b", "c")
            for name in draw(st.lists(
                    st.sampled_from(names), max_size=3, unique=True)):
                entry["children"][name] = draw(entries(
                    ROLE_INSIDE,
                    ("file", "file", "dir", "linked", "link", "fifo"),
                    backend, engine, depth + 1))
    return entry


@st.composite
def markers(draw):
    """What is at the name of a model file's marker: a regular file, a
    symbolic link that leads out of the runtime's directory, or nothing.
    It has any owner and mode: they are not the repair's to read."""
    kind = draw(st.sampled_from(("file", "link", None)))
    if kind is None:
        return None
    has = (draw(st.sampled_from(UIDS)), draw(st.sampled_from(GIDS)),
           draw(modes))
    if kind == "file":
        return {"kind": "file", "has": has}
    return {"kind": "link", "has": has[:2] + (0o777,),
            "target": draw(st.sampled_from(
                ("outside-file", "outside-directory")))}


def inside_paths(entry, path):
    """The paths of the entries inside a state or cache directory, each
    with its kind."""
    for name, child in sorted((entry or {}).get("children", {}).items()):
        yield path + (name,), child["kind"]
        yield from inside_paths(child, path + (name,))


@st.composite
def trees(draw):
    """The description of a runtime directory: the two users, the root
    with what is in it, the model's files, and an entry of the state or
    cache directory that disappears while the repair runs."""
    backend, engine = draw(st.sampled_from(PAIRS))
    files = draw(st.lists(
        st.sampled_from(MODEL_PATHS), min_size=1, max_size=3, unique=True))
    # Mostly directories and regular files, so that most walks get past
    # the model's files and into the engine's two directories.
    top = ("dir",) * 14 + (None, "link", "file")
    usual = ("dir",) * 10 + (None, "link", "file")
    root = draw(entries(ROLE_ROOT, top, backend, engine))
    tree = {"backend": backend, "engine": engine, "files": files,
            "root": root, "vanish": None}
    if root is None or root["kind"] != "dir":
        return tree

    store = draw(entries(ROLE_STORE, usual, backend, engine))
    if store is not None:
        root["children"]["weights"] = store
    if store is not None and store["kind"] == "dir":
        for names in files:
            directory = store
            for name in names[:-1]:
                if name not in directory["children"]:
                    made = draw(entries(
                        ROLE_MODEL_DIRECTORY, usual, backend, engine))
                    if made is None:
                        break
                    directory["children"][name] = made
                directory = directory["children"][name]
                if directory["kind"] != "dir":
                    break
            else:
                found = draw(entries(
                    ROLE_MODEL_FILE,
                    ("file",) * 10 + ("linked", "linked", "link", "fifo",
                                      "dir", None), backend, engine))
                if found is not None:
                    directory["children"][names[-1]] = found
                # The file's marker. It can be there without its file.
                marker = draw(markers())
                if marker is not None:
                    directory["children"][names[-1] + MARKER_SUFFIX] = marker
                # Beside the file, and not the repair's to look at.
                directory["children"].setdefault("unrelated", draw(entries(
                    ROLE_INSIDE, ("file", "link", "linked"), backend,
                    engine, depth=2)))
    for name, role in (("run", ROLE_STATE), ("cuda_cache", ROLE_CUDA_CACHE)):
        found = draw(entries(role, usual, backend, engine))
        if found is not None:
            root["children"][name] = found
    # Not the runtime's: no walk goes there.
    root["children"]["elsewhere"] = draw(entries(
        ROLE_INSIDE, ("dir",), backend, engine, depth=1))

    victims = [
        (path, kind) for name in ("run", "cuda_cache")
        for path, kind in inside_paths(root["children"].get(name), (name,))]
    if victims and draw(st.booleans()):
        path, kind = draw(st.sampled_from(victims))
        # The call right before which the entry is gone: one that the
        # walk makes for an entry of that kind.
        at = draw(st.sampled_from({
            "dir": ("stat", "open"), "file": ("stat", "open"),
            "linked": ("stat", "open", "unlink"),
            "link": ("stat", "unlink"), "fifo": ("stat", "unlink")}[kind]))
        tree["vanish"] = (path, at)
    return tree


def marked(marker, kind, has, pair=PAIRS[0]):
    """The description of a runtime directory in which every entry is
    right but the model file ``m.gguf``, an entry of ``kind`` that has
    ``has``, with ``marker`` at the name of its marker. ``kind`` is
    ``None`` for a file that is missing. These are the trees that every
    run of the property has, beside the drawn ones."""
    backend, engine = pair

    def right(role, children):
        return {"kind": "dir", "children": children,
                "has": right_for(role, "dir", backend, engine)}

    revision = right(ROLE_MODEL_DIRECTORY, {})
    if kind is not None:
        found = {"kind": kind, "has": has}
        if kind == "link":
            found["target"] = "outside-file"
        elif kind == "dir":
            found["children"] = {}
        revision["children"]["m.gguf"] = found
    if marker is not None:
        revision["children"]["m.gguf" + MARKER_SUFFIX] = marker
    return {
        "backend": backend, "engine": engine, "files": [MODEL_PATHS[0]],
        "root": right(ROLE_ROOT, {
            "weights": right(ROLE_STORE, {
                "org--m": right(ROLE_MODEL_DIRECTORY, {"r1": revision})}),
            "run": right(ROLE_STATE, {}),
            "cuda_cache": right(ROLE_CUDA_CACHE, {})}),
        "vanish": None}


#: Markers of the trees that every run has: a regular file of the
#: backend's, as the weights step writes it, and links of another user's
#: that lead to a file and to a directory outside the runtime's directory.
A_MARKER = {"kind": "file", "has": (0, 0, 0o644)}
A_LINK = {"kind": "link", "has": (2001, 2002, 0o777),
          "target": "outside-file"}
A_LINK_TO_A_DIRECTORY = dict(A_LINK, target="outside-directory")


class Refused(Exception):
    """The table refuses the entry at ``path``."""

    def __init__(self, path):
        super().__init__(path)
        self.path = path


class Expected:
    """What the repair has to do with a described tree, worked out from
    the description and the table alone.

    ``changes`` are ``(path, had, has)`` in the order of the walk, each of
    the two as ``(kind, owner, group, mode)``, ``None`` for an entry that
    was missing or is removed. ``refused`` is the path of the first entry
    the table refuses, or ``None``. ``tree`` is the description of the
    tree afterwards.
    """

    def __init__(self, tree, model_files_only):
        self.tree = copy.deepcopy(tree)
        self.backend, self.engine = tree["backend"], tree["engine"]
        self.model_files_only = model_files_only
        self.changes = []
        self.refused = None
        try:
            self._walk()
        except Refused as refusal:
            self.refused = refusal.path

    def _walk(self):
        tree = self.tree
        if tree["root"] is None:
            tree["root"] = self._made((), ROLE_ROOT)
        else:
            self._settle(tree["root"], (), ROLE_ROOT)
        root = tree["root"]
        store = self._configured(root, "weights", ROLE_STORE)
        examined = set()
        for names in tree["files"]:
            directory, path = store, ("weights",)
            for name in names[:-1]:
                path += (name,)
                directory = directory["children"].get(name)
                if directory is None:
                    break
                if path not in examined:
                    examined.add(path)
                    self._settle(directory, path, ROLE_MODEL_DIRECTORY)
            else:
                found = directory["children"].get(names[-1])
                if found is not None:
                    self._settle(found, path + (names[-1],), ROLE_MODEL_FILE,
                                 directory)
        if self.model_files_only:
            return
        for name, role in (("run", ROLE_STATE),
                           ("cuda_cache", ROLE_CUDA_CACHE)):
            self._inside(self._configured(root, name, role), (name,))

    def _made(self, path, role):
        """A directory that was missing and is made, with what its row
        asks for."""
        has = right_for(role, "dir", self.backend, self.engine)
        self.changes.append((path, None, (KIND_DIRECTORY,) + has))
        return {"kind": "dir", "has": has, "children": {}}

    def _configured(self, root, name, role):
        if name not in root["children"]:
            root["children"][name] = self._made((name,), role)
        else:
            self._settle(root["children"][name], (name,), role)
        return root["children"][name]

    def _settle(self, entry, path, role, directory=None):
        """Do what the table says for one entry. Returns whether the
        entry is removed. ``directory`` is the description of the
        directory that holds a model file."""
        kind, links = FOUND[entry["kind"]]
        owner, group, mode = entry["has"]
        answer = row(role, kind, owner, group, mode, links, self.backend,
                     self.engine)
        had = (kind, owner, group, mode)
        if answer[0] == REFUSE:
            raise Refused(path)
        if answer[0] == REMOVE:
            self.changes.append((path, had, None))
            return True
        if answer[0] == SET:
            if role == ROLE_MODEL_FILE:
                self._marker_removed(directory, path)
            entry["has"] = answer[1:]
            self.changes.append((path, had, (kind,) + answer[1:]))
        return False

    def _marker_removed(self, directory, path):
        """The marker of the model file at ``path``, whose owner and mode
        the table sets, is removed before the file is changed, whatever
        is at its name. A file without a marker has none to lose."""
        name = path[-1] + MARKER_SUFFIX
        marker = directory["children"].pop(name, None)
        if marker is not None:
            self.changes.append((
                path[:-1] + (name,),
                (FOUND[marker["kind"]][0],) + tuple(marker["has"]), None))

    def _inside(self, directory, path):
        vanish = self.tree["vanish"]
        for name in sorted(directory["children"]):
            entry = directory["children"][name]
            if vanish is not None and vanish[0] == path + (name,):
                # Gone when the walk gets to it: skipped.
                del directory["children"][name]
            elif self._settle(entry, path + (name,), ROLE_INSIDE):
                del directory["children"][name]
            elif entry["kind"] == "dir":
                self._inside(entry, path + (name,))


def flat(entry, path=()):
    """``{path: (kind, owner, group, mode)}`` for a described entry and
    everything in it."""
    if entry is None:
        return {}
    found = {path: (entry["kind"],) + tuple(entry["has"])}
    for name, child in entry.get("children", {}).items():
        found.update(flat(child, path + (name,)))
    return found


class Built:
    """A described tree on the file system, in the directory ``base``:
    the runtime's directory at ``rt``, and beside it ``out``, where the
    second names of files and the targets of links are."""

    def __init__(self, base, tree):
        self.tree = tree
        self.owners = TreeOwners()
        self.out = os.path.join(base, "out")
        self.root = os.path.join(base, "rt")
        os.makedirs(os.path.join(self.out, "directory"))
        self._write(os.path.join(self.out, "directory", "inner"))
        self._write(os.path.join(self.out, "file"))
        self._seconds = 0
        self.open_now = set()
        self.touched = []
        #: For each name the last run removed: the name, and how many
        #: calls that set an owner or a mode the run had made before.
        self.unlinked = []
        if tree["root"] is not None:
            self._make(self.root, tree["root"])
        self.files = [os.path.join(self.root, "weights", *names)
                      for names in tree["files"]]
        self.outside = self._outside()

    @staticmethod
    def _write(path):
        with open(path, "wb") as handle:
            handle.write(path.encode("utf-8"))

    def _make(self, path, entry):
        kind = entry["kind"]
        if kind == "dir":
            os.mkdir(path)
            for name, child in entry["children"].items():
                self._make(os.path.join(path, name), child)
        elif kind == "file":
            self._write(path)
        elif kind == "linked":
            self._seconds += 1
            second = os.path.join(
                self.out, "second-{0}".format(self._seconds))
            self._write(second)
            os.link(second, path)
        elif kind == "link":
            os.symlink({
                "outside-directory": os.path.join(self.out, "directory"),
                "outside-file": os.path.join(self.out, "file"),
                "the-root": self.root,
                "the-store": os.path.join(self.root, "weights"),
                "nowhere": os.path.join(self.out, "nothing"),
            }[entry["target"]], path)
        else:
            os.mkfifo(path)
        self.owners.give(path, *entry["has"])

    def path(self, names):
        return os.path.join(self.root, *names)

    # ----------------------------------------------------------- the run

    def repair(self, model_files_only, vanish=None):
        """Run the repair. Returns ``(changes, refused)``: what it
        returned or carried, as :class:`Expected` gives it, and the path
        of the entry it refused, or ``None``."""
        calls = dict(self.owners.calls, open=self._open, close=self._close)
        if vanish is not None:
            calls.update(self._vanishing(*vanish))
        calls["stat"] = self._recording(calls["stat"])
        calls["unlink"] = self._counting(calls.get("unlink", os.unlink))
        self.unlinked = []
        refused = None
        try:
            changes = repair_runtime_directory(
                self.root, os.path.join(self.root, "weights"),
                os.path.join(self.root, "run"),
                os.path.join(self.root, "cuda_cache"), self.files,
                self.tree["backend"], self.tree["engine"],
                model_files_only, **calls)
        except RepairRefused as refusal:
            changes = refusal.changes
            refused = self.names(refusal.entry)
        return [(self.names(change.path),
                 change.had and tuple(change.had[:4]),
                 change.has and tuple(change.has[:4]))
                for change in changes], refused

    def names(self, path):
        relative = os.path.relpath(path, self.root)
        return () if relative == os.curdir else tuple(
            relative.split(os.sep))

    def _open(self, path, flags, **options):
        descriptor = os.open(path, flags, **options)
        self.open_now.add(descriptor)
        self.touched.append(os.path.basename(path))
        return descriptor

    def _close(self, descriptor):
        self.open_now.remove(descriptor)
        os.close(descriptor)

    def _recording(self, stat_call):
        def call(name, **options):
            self.touched.append(name)
            return stat_call(name, **options)
        return call

    def _counting(self, unlink_call):
        def call(name, **options):
            self.unlinked.append((name, len(self.owners.recorded)))
            return unlink_call(name, **options)
        return call

    def _vanishing(self, names, at):
        """The calls of a run during which the entry at ``names`` goes
        right before the call ``at`` is made for it, as it does when the
        engine of another model removes it. Each directory of a described
        tree has its own names, and the walk passes a name with the
        descriptor of its directory, so the entry is known by its
        inode."""
        victim = self.path(names)

        def gone(name, options):
            try:
                found = os.stat(name, follow_symlinks=False, **options)
                if not os.path.samestat(found, os.lstat(victim)):
                    return
            except FileNotFoundError:
                return
            if stat.S_ISDIR(found.st_mode):
                shutil.rmtree(victim)
            else:
                os.unlink(victim)

        def stat_call(name, **options):
            if at == "stat":
                gone(name, {"dir_fd": options.get("dir_fd")})
            return self.owners.stat(name, **options)

        def open_call(name, flags, **options):
            if at == "open" and "dir_fd" in options:
                gone(name, options)
            return self._open(name, flags, **options)

        def unlink_call(name, **options):
            if at == "unlink":
                gone(name, options)
            return os.unlink(name, **options)

        return dict(stat=stat_call, open=open_call, unlink=unlink_call)

    # -------------------------------------------------- what the tree is

    def _entries(self, top):
        """Every entry at and below ``top``, without following a link."""
        if not os.path.lexists(top):
            return
        yield top
        if os.path.islink(top) or not os.path.isdir(top):
            return
        for directory, names, files in os.walk(top):
            for name in names + files:
                yield os.path.join(directory, name)

    def actual(self):
        """``{path: (kind, owner, group, mode)}`` for every entry of the
        runtime's directory as it is now."""
        found = {}
        for path in self._entries(self.root):
            status = os.lstat(path)
            if stat.S_ISDIR(status.st_mode):
                kind = "dir"
            elif stat.S_ISLNK(status.st_mode):
                kind = "link"
            elif stat.S_ISFIFO(status.st_mode):
                kind = "fifo"
            else:
                kind = "file" if status.st_nlink == 1 else "linked"
            found[self.names(path)] = (kind,) + self.owners.of(path)
        return found

    def _outside(self):
        """What is beside the runtime's directory: every entry with its
        kind, what a reading finds, and its bytes or its target. A name
        of a file that the repair removes inside the runtime's directory
        changes the link count and the change time of the file, and
        nothing else of it."""
        found = {}
        for path in self._entries(self.out):
            status = os.lstat(path)
            content = None
            if stat.S_ISREG(status.st_mode):
                with open(path, "rb") as handle:
                    content = handle.read()
            elif stat.S_ISDIR(status.st_mode):
                content = sorted(os.listdir(path))
            found[path] = (stat.S_IFMT(status.st_mode), status.st_ino,
                           status.st_mtime_ns, self.owners.of(path), content)
        return found

    def called(self):
        """The recorded calls as ``(call, path, arguments)``, the path
        being that of the entry in the runtime's directory that has the
        inode now."""
        inodes = {os.lstat(path).st_ino: path
                  for path in self._entries(self.root)}
        return [(call, self.names(inodes[inode]), arguments)
                for call, inode, arguments in self.owners.recorded]

    def check_calls(self):
        """Every recorded call was on an entry of the runtime's
        directory that is a directory or a regular file with one name."""
        for call, inode, arguments in self.owners.recorded:
            paths = [path for path in self._entries(self.root)
                     if os.lstat(path).st_ino == inode]
            assert len(paths) == 1, (call, arguments, paths)
            status = os.lstat(paths[0])
            assert stat.S_ISDIR(status.st_mode) or (
                stat.S_ISREG(status.st_mode) and status.st_nlink == 1), (
                    call, paths[0])


def under(names, tops=("run", "cuda_cache")):
    return bool(names) and names[0] in tops


def check_entries_meet_their_rows(built, model_files_only):
    """After a repair that did not refuse: every entry it looked at that
    is still there meets its row, and with two users the engine's owns
    no root, no directory of the store and no model file."""
    tree = built.tree
    backend, engine = tree["backend"], tree["engine"]
    looked_at = [((), ROLE_ROOT), (("weights",), ROLE_STORE)]
    for names in tree["files"]:
        for depth in range(1, len(names)):
            looked_at.append(
                (("weights",) + tuple(names[:depth]), ROLE_MODEL_DIRECTORY))
        looked_at.append((("weights",) + tuple(names), ROLE_MODEL_FILE))
    if not model_files_only:
        for name, role in (("run", ROLE_STATE),
                           ("cuda_cache", ROLE_CUDA_CACHE)):
            looked_at.append(((name,), role))
            looked_at.extend(
                (built.names(path), ROLE_INSIDE)
                for path in built._entries(built.path((name,)))
                if path != built.path((name,)))
    for names, role in looked_at:
        path = built.path(names)
        try:
            status = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        owner, group, mode = built.owners.of(path)
        kind = {stat.S_IFDIR: KIND_DIRECTORY, stat.S_IFREG: KIND_FILE,
                stat.S_IFLNK: KIND_LINK, stat.S_IFIFO: KIND_FIFO}[
                    stat.S_IFMT(status.st_mode)]
        assert meets_its_row(role, kind, owner, group, mode,
                             status.st_nlink, backend, engine), (names, role)
        if backend[0] != engine[0] and role != ROLE_INSIDE and role not in (
                ROLE_STATE, ROLE_CUDA_CACHE):
            assert owner != engine[0], names


def described(tree, path):
    """The description of the entry at ``path`` of a described tree, or
    ``None`` when the tree has none there."""
    entry = tree["root"]
    for name in path:
        if entry is None or entry["kind"] != "dir":
            return None
        entry = entry["children"].get(name)
    return entry


def check_markers(built, changes):
    """The marker's half of the property, after the first repair of a
    built tree, from what that repair returned and from the tree as it is
    now. A marker is removed exactly when the repair set the owner or the
    mode of its file: it is gone then, its removal is the change right
    before the file's, and its name was removed before the first call
    that changed the file. Every other marker is there with what it had,
    whatever the answer for its file was, a refusal included."""
    actual = built.actual()
    removed_names = []
    for names in built.tree["files"]:
        file_path = ("weights",) + tuple(names)
        marker_path = file_path[:-1] + (file_path[-1] + MARKER_SUFFIX,)
        marker = described(built.tree, marker_path)
        set_at = [index for index, (path, had, has) in enumerate(changes)
                  if path == file_path and had is not None
                  and has is not None]
        removed_at = [index for index, (path, _, _) in enumerate(changes)
                      if path == marker_path]
        if marker is None:
            assert removed_at == []
            assert marker_path not in actual
        elif not set_at:
            assert removed_at == []
            assert actual[marker_path] == (
                (marker["kind"],) + tuple(marker["has"]))
        else:
            assert removed_at == [set_at[0] - 1]
            assert changes[removed_at[0]][1:] == (
                (FOUND[marker["kind"]][0],) + tuple(marker["has"]), None)
            assert marker_path not in actual
            removed_names.append(marker_path[-1])
            # The name went before the file's owner or mode was set.
            inode = os.lstat(built.path(file_path)).st_ino
            before = dict(built.unlinked)[marker_path[-1]]
            calls = [index for index, (_, changed, _)
                     in enumerate(built.owners.recorded) if changed == inode]
            assert calls and calls[0] >= before
    # No other marker was removed.
    assert [name for name, _ in built.unlinked
            if name.endswith(MARKER_SUFFIX)] == removed_names


@settings(deadline=None)
@given(tree=trees())
# A marker, as a file and as a link, beside a file that the engine's user
# owns and beside one that it cannot read: each is set, and with two
# users only.
@example(tree=marked(A_MARKER, "file", (ENGINE_UID, ENGINE_GID, 0o644)))
@example(tree=marked(A_LINK, "file", (2001, 2002, 0o600)))
@example(tree=marked(A_LINK_TO_A_DIRECTORY, "file", (0, 0, 0o600)))
@example(tree=marked(A_MARKER, "file", (2001, 2002, 0o600), PAIRS[2]))
# Beside a file that is left: the backend's, and another user's that the
# engine's user can read. And beside any file when the two users are one.
@example(tree=marked(A_MARKER, "file", (0, 0, 0o644)))
@example(tree=marked(A_LINK, "file", (2001, 2002, 0o664)))
@example(tree=marked(A_MARKER, "file", (0, 0, 0o600), PAIRS[5]))
# Beside what is refused: a file with a second name that the engine's
# user cannot read, a symbolic link and a directory.
@example(tree=marked(A_MARKER, "linked", (2001, 2002, 0o600)))
@example(tree=marked(A_LINK, "link", (0, 0, 0o777)))
@example(tree=marked(A_MARKER, "dir", (0, 0, 0o755)))
# Without its file, and a file that is set without a marker.
@example(tree=marked(A_MARKER, None, None))
@example(tree=marked(None, "file", (ENGINE_UID, ENGINE_GID, 0o600)))
def test_the_repair_sets_a_tree_right_or_refuses_its_first_bad_entry(tree):
    """**Feature: llamacpp-engine-support, Property 26: Owner and mode repair**

    **Validates: Requirements 6.4, 17.2, 17.10**

    For any tree under a temporary directory that holds directories,
    regular files, files with a second name outside the tree, FIFOs and
    symbolic links that lead inside and outside the tree, with any owners
    and modes, the repair either ends with every entry that it looked at
    and that still exists meeting its row, or refuses and names the first
    entry it could not repair. What it changes, removes and makes is what
    the table gives, in the order of the walk, and it reports just that.
    It calls ``fchown`` and ``fchmod`` only on descriptors of entries
    inside the tree, changes the owner or the mode of no entry outside
    the tree and of no file with more than one link, and follows no
    symbolic link. It removes the marker of a model file exactly when it
    sets that file's owner or mode, before it changes the file, and it
    removes no other marker: a marker beside a file that is left or
    refused is there afterwards with its owner and mode, and the target
    of a link at a marker's name keeps its content, its owner and its
    mode. A second repair of the same tree changes nothing. An
    entry inside the state directory or the CUDA cache directory that is
    removed while the repair runs is skipped and does not fail it. The
    run for the model's files only looks at no entry of those two
    directories, and gives the root, the store and the model's
    directories and files the answers of the full run. When the two
    users differ, a repair that did not refuse leaves no root, no store
    directory and no model file with the engine's user as its owner.
    Every descriptor is closed, also when the repair refuses.
    """
    previous = os.umask(0o022)
    try:
        with tempfile.TemporaryDirectory() as base:
            # The full run, and on a second copy of the tree the run for
            # the model's files only.
            runs = []
            for name, model_files_only in (("full", False), ("files", True)):
                built = Built(os.path.join(base, name), tree)
                expected = Expected(tree, model_files_only)
                changes, refused = built.repair(
                    model_files_only, tree["vanish"])

                assert refused == expected.refused
                assert changes == expected.changes
                # The tree is what the table makes of it, and nothing
                # else in it or beside it changed: what a link at a
                # marker's name led to is beside it.
                assert built.actual() == flat(expected.tree["root"])
                assert built._outside() == built.outside
                built.check_calls()
                check_markers(built, changes)
                assert built.open_now == set()
                if refused is None:
                    check_entries_meet_their_rows(built, model_files_only)
                    # A second repair makes no call and removes nothing.
                    recorded = list(built.owners.recorded)
                    assert built.repair(model_files_only) == ([], None)
                    assert built.owners.recorded == recorded
                    assert built.unlinked == []
                    assert built.actual() == flat(expected.tree["root"])
                    assert built.open_now == set()
                runs.append((built, refused))

            (full, full_refused), (files, files_refused) = runs
            # The run for the model's files looked at nothing of the
            # state directory and the CUDA cache directory.
            assert not {"run", "cuda_cache"} & set(files.touched)
            assert not [call for call in files.called() if under(call[1])]
            # And it gave the root, the store and the model's directories
            # and files the calls of the full run.
            assert files.called() == [
                call for call in full.called() if not under(call[1])]
            if full_refused is None or under(full_refused):
                assert files_refused is None
            else:
                assert files_refused == full_refused
    finally:
        os.umask(previous)
