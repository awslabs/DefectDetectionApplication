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
"""The repair of the runtime's directory, case by case
(llamacpp-engine-support).

``ownership.repair_runtime_directory`` over a runtime directory in a
temporary directory: the root, the store with the two files of a model,
the state directory with a key file, and the CUDA cache directory with
what an engine wrote there. Beside it is a directory that is not part of
it, where the second names of files and the targets of links are.

No test runs as root, so none can give an entry to another user. The
owners and modes that the repair reads and sets are kept by
``llamacpp_fakes.TreeOwners``, whose calls the repair gets in place of
those of ``os``. Every other call is the real one, on the real tree: the
links, the FIFO and the socket are real, and so is every open, listing,
removal and new directory. One test at the end uses no stand-in at all,
with the test's own user as both users.

* A tree as an older setup script leaves it, and one as a build leaves it
  whose engine ran as another user.
* Symbolic links: refused at the root, at the store, on the way to a
  model file, at a model file, at the state directory and at the CUDA
  cache directory, and removed inside those two. No target changes.
* Model files with a second name, and model files of the engine's user.
* The marker of a model file: removed before a file that is changed, kept
  beside a file that is left or refused, and never opened or followed.
* What is removed inside the state directory and the CUDA cache
  directory, and what is never opened.
* An entry that changes or disappears while the repair runs, and a call
  that fails.
* Directories that are missing, and directories configured elsewhere.
* The run for the model's files only.
* What the repair returns, raises and closes, and the paths of the
  constants.

Runs under ``--noconftest`` and needs only pytest.

**Validates: Requirements 6.4, 17.2, 17.10**

Run (finite, non-watch):
    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/llamacpp_runtime/test_ownership_walk.py \
        -q -p no:cacheprovider --noconftest
"""
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from llamacpp_fakes import TreeOwners
from llamacpp_runtime import constants, ownership, weights
from llamacpp_runtime.constants import ENGINE_GID, ENGINE_UID
from llamacpp_runtime.ownership import (
    Change,
    Found,
    RepairRefused,
    repair_runtime_directory,
)

#: The backend's user, root in the container, and the engine's.
BACKEND = (0, 0)
ENGINE = (ENGINE_UID, ENGINE_GID)
#: Made-up users of a host: the one an older setup script gives the
#: directory to, the one an engine ran as before it had its own, and an
#: operator who pre-seeds model files.
ADMIN = (2001, 2002)
EARLIER_ENGINE = (2003, 2004)
OPERATOR = (2005, 2006)

BACKEND_DIR = str(Path(constants.__file__).resolve().parent.parent)
PATH_OVERRIDES = ("LLAMACPP_ROOT_DIR", "LLAMACPP_WEIGHTS_DIR",
                  "LLAMACPP_STATE_DIR", "LLAMACPP_CUDA_CACHE_DIR")


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def make_socket(path):
    """A socket at ``path``. Its name is bound through a descriptor of
    its directory, because the path of a socket is limited to about a
    hundred characters."""
    directory = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        with socket.socket(socket.AF_UNIX) as unix:
            unix.bind("/proc/self/fd/{0}/{1}".format(
                directory, os.path.basename(path)))
    finally:
        os.close(directory)


class Tree:
    """A runtime directory as a device has it after a load, with every
    owner and mode right, beside a directory that is not part of it."""

    def __init__(self, base, backend=BACKEND, engine=ENGINE):
        self.base = str(base)
        self.backend, self.engine = backend, engine
        self.owners = TreeOwners()
        self.root = os.path.join(self.base, "llamacpp")
        self.store = os.path.join(self.root, "weights")
        self.state = os.path.join(self.root, "run")
        self.cache = os.path.join(self.root, "cuda_cache")
        self.repository = os.path.join(self.store, "org--model-a")
        self.revision = os.path.join(self.repository, "a" * 40)
        self.quantization = os.path.join(self.revision, "q4")
        self.model = os.path.join(self.quantization, "model-a.gguf")
        self.projector = os.path.join(self.revision, "mmproj-model-a.gguf")
        #: Beside the model's files: the marker of the model file, the
        #: record of its verification, which the repair removes when it
        #: changes that file and does not look at otherwise; and the
        #: files of another model, which are not the repair's to look at.
        self.marker = self.model + ".dda-verified.json"
        self.other_model = os.path.join(
            self.store, "org--model-b", "b" * 40, "model-b.gguf")
        self.key = os.path.join(self.state, "model-a.key")
        self.kernels = os.path.join(self.cache, "kernels")
        self.kernel = os.path.join(self.kernels, "0a1b.bin")
        #: Not part of the runtime's directory.
        self.outside = os.path.join(self.base, "outside")
        self.files = [self.model, self.projector]

        for path in (self.model, self.projector, self.marker,
                     self.other_model, self.key, self.kernel):
            write(path, os.path.basename(path).encode("ascii"))
        os.makedirs(self.outside)
        for path in self.backend_directories:
            self.owners.give(path, backend[0], backend[1], 0o755)
        for path in self.files:
            self.owners.give(path, backend[0], backend[1], 0o644)
        for path in (self.state, self.cache, self.kernels):
            self.owners.give(path, engine[0], engine[1], 0o700)
        for path in (self.key, self.kernel):
            self.owners.give(path, engine[0], engine[1], 0o600)

    @property
    def backend_directories(self):
        """The root, the store and the directories on the way to the
        model's files, in the order of the walk."""
        return [self.root, self.store, self.repository, self.revision,
                self.quantization]

    def repair(self, model_files_only=False, files=None, **options):
        calls = dict(self.owners.calls)
        calls.update(options)
        return repair_runtime_directory(
            self.root, self.store, self.state, self.cache,
            self.files if files is None else files, self.backend,
            self.engine, model_files_only, **calls)

    def give_everything(self, owner, group, directory_mode, file_mode):
        """Give every directory and every file of the runtime's directory
        this owner and group, and these modes."""
        for directory, names, files in os.walk(self.root):
            self.owners.give(directory, owner, group, directory_mode)
            for name in files:
                self.owners.give(
                    os.path.join(directory, name), owner, group, file_mode)

    def has(self):
        """``{path below the base: (owner, group, mode)}`` for every
        entry of the runtime's directory and of the directory beside
        it."""
        found = {}
        for top in (self.root, self.outside):
            if not os.path.lexists(top):
                continue
            found[os.path.relpath(top, self.base)] = self.owners.of(top)
            if os.path.islink(top) or not os.path.isdir(top):
                continue
            for directory, names, files in os.walk(top):
                for name in names + files:
                    path = os.path.join(directory, name)
                    found[os.path.relpath(path, self.base)] = (
                        self.owners.of(path))
        return found

    def relative(self, path):
        return os.path.relpath(path, self.base)


@pytest.fixture
def tree(tmp_path):
    return Tree(tmp_path)


def seen(path, owners):
    """What an entry is, without following a link at its name: its kind
    and real status, the owner, group and mode a reading finds, and its
    bytes, its entries or its target."""
    status = os.lstat(path)
    if stat.S_ISLNK(status.st_mode):
        content = os.readlink(path)
    elif stat.S_ISDIR(status.st_mode):
        content = sorted(
            (name, seen(os.path.join(path, name), owners))
            for name in os.listdir(path))
    elif stat.S_ISREG(status.st_mode):
        content = read(path)
    else:
        content = None
    return (status.st_mode, status.st_uid, status.st_gid, status.st_nlink,
            status.st_ino, status.st_mtime_ns, status.st_ctime_ns,
            owners.of(path), content)


def summary(changes):
    """The changes of a repair as ``(path, had, has)``, each of the two
    as ``(kind, owner, group, mode)``. The link count of a directory
    differs between file systems."""
    return [(change.path,
             change.had and tuple(change.had[:4]),
             change.has and tuple(change.has[:4])) for change in changes]


def directory(owner, group, mode):
    return (ownership.KIND_DIRECTORY, owner, group, mode)


def regular(owner, group, mode):
    return (ownership.KIND_FILE, owner, group, mode)


# ---------------------------------------------------------------------------
# A tree that is right, and trees that another program left
# ---------------------------------------------------------------------------


def test_a_tree_that_is_right_is_left_as_it_is(tree):
    before = seen(tree.base, tree.owners)

    assert tree.repair() == []
    assert tree.repair(model_files_only=True) == []

    assert tree.owners.recorded == []
    assert seen(tree.base, tree.owners) == before


def test_a_tree_as_an_older_setup_script_leaves_it_is_repaired(tree):
    """Everything of the admin user and group, with mode 770. The engine
    could not enter the directory."""
    tree.give_everything(ADMIN[0], ADMIN[1], 0o770, 0o770)
    admin_directory = directory(ADMIN[0], ADMIN[1], 0o770)
    admin_file = regular(ADMIN[0], ADMIN[1], 0o770)

    changes = tree.repair()

    assert tree.has() == {
        "llamacpp": (0, 0, 0o755),
        "llamacpp/weights": (0, 0, 0o755),
        "llamacpp/weights/org--model-a": (0, 0, 0o755),
        "llamacpp/weights/org--model-a/" + "a" * 40: (0, 0, 0o755),
        "llamacpp/weights/org--model-a/" + "a" * 40 + "/q4": (0, 0, 0o755),
        tree.relative(tree.model): (0, 0, 0o644),
        tree.relative(tree.projector): (0, 0, 0o644),
        "llamacpp/run": (ENGINE_UID, ENGINE_GID, 0o700),
        "llamacpp/run/model-a.key": (ENGINE_UID, ENGINE_GID, 0o600),
        "llamacpp/cuda_cache": (ENGINE_UID, ENGINE_GID, 0o700),
        "llamacpp/cuda_cache/kernels": (ENGINE_UID, ENGINE_GID, 0o700),
        "llamacpp/cuda_cache/kernels/0a1b.bin": (
            ENGINE_UID, ENGINE_GID, 0o600),
        # What the repair does not look at: the files of another model,
        # and what is beside the runtime's directory.
        "llamacpp/weights/org--model-b": (ADMIN[0], ADMIN[1], 0o770),
        "llamacpp/weights/org--model-b/" + "b" * 40: (
            ADMIN[0], ADMIN[1], 0o770),
        tree.relative(tree.other_model): (ADMIN[0], ADMIN[1], 0o770),
        "outside": tree.owners.of(tree.outside),
    }
    # The marker of the model file is gone: the file was another user's,
    # so it is hashed again.
    assert not os.path.lexists(tree.marker)
    # In the order of the walk, each entry with what it had and has. The
    # marker goes right before its file is changed.
    assert summary(changes) == [
        (path, admin_directory, directory(0, 0, 0o755))
        for path in tree.backend_directories[:5]
    ] + [
        (tree.marker, admin_file, None),
        (tree.model, admin_file, regular(0, 0, 0o644)),
        (tree.projector, admin_file, regular(0, 0, 0o644)),
        (tree.state, admin_directory,
         directory(ENGINE_UID, ENGINE_GID, 0o700)),
        (tree.key, admin_file, regular(ENGINE_UID, ENGINE_GID, 0o600)),
        (tree.cache, admin_directory,
         directory(ENGINE_UID, ENGINE_GID, 0o700)),
        (tree.kernels, admin_directory,
         directory(ENGINE_UID, ENGINE_GID, 0o700)),
        (tree.kernel, admin_file, regular(ENGINE_UID, ENGINE_GID, 0o600)),
    ]
    # Each entry that is still there got its owner and then its mode,
    # through one descriptor.
    inodes = [os.stat(change.path).st_ino for change in changes
              if change.has is not None]
    assert [(call, inode) for call, inode, _ in tree.owners.recorded] == [
        pair for inode in inodes
        for pair in (("fchown", inode), ("fchmod", inode))]

    # A second repair finds nothing to do.
    recorded = list(tree.owners.recorded)
    assert tree.repair() == []
    assert tree.owners.recorded == recorded


def test_a_tree_as_an_earlier_engine_user_leaves_it_goes_to_the_engines(
        tree):
    """A build whose engine ran as another user leaves the state
    directory, its key file and the CUDA cache directory with that user.
    The first load afterwards hands them to the engine's own user."""
    earlier = EARLIER_ENGINE
    for path, mode in ((tree.state, 0o700), (tree.key, 0o600),
                       (tree.cache, 0o700), (tree.kernels, 0o755),
                       (tree.kernel, 0o644)):
        tree.owners.give(path, earlier[0], earlier[1], mode)

    changes = tree.repair()

    for path, mode in ((tree.state, 0o700), (tree.key, 0o600),
                       (tree.cache, 0o700), (tree.kernels, 0o700),
                       (tree.kernel, 0o600)):
        assert tree.owners.of(path) == (ENGINE_UID, ENGINE_GID, mode), path
    assert [change.path for change in changes] == [
        tree.state, tree.key, tree.cache, tree.kernels, tree.kernel]
    # Where the mode was right, only the owner was set.
    key = os.stat(tree.key).st_ino
    assert [entry for entry in tree.owners.recorded if entry[1] == key] == [
        ("fchown", key, (ENGINE_UID, ENGINE_GID))]
    # The root, the store and the model's files were right and stay.
    for path in tree.backend_directories:
        assert tree.owners.of(path) == (0, 0, 0o755)
    # The run before an engine start finds nothing more.
    assert tree.repair(model_files_only=True) == []


@pytest.mark.parametrize("owner, group, mode, right", [
    # A directory the engine's user owns: its owner bits must allow
    # reading, writing and searching. Its group is not looked at.
    (ENGINE_UID, 0, 0o700, True),
    (ENGINE_UID, ENGINE_GID, 0o755, True),
    (ENGINE_UID, ENGINE_GID, 0o777, True),
    (ENGINE_UID, ENGINE_GID, 0o500, False),
    (ENGINE_UID, ENGINE_GID, 0o600, False),
    (0, ENGINE_GID, 0o700, False),
])
def test_a_directory_inside_the_cache_is_the_engines_with_its_owner_bits(
        tree, owner, group, mode, right):
    tree.owners.give(tree.kernels, owner, group, mode)

    changes = tree.repair()

    if right:
        assert changes == []
        assert tree.owners.of(tree.kernels) == (owner, group, mode)
    else:
        assert [change.path for change in changes] == [tree.kernels]
        assert tree.owners.of(tree.kernels) == (
            ENGINE_UID, ENGINE_GID, 0o700)
    # Whatever the directory had, what is in it was examined.
    assert tree.owners.of(tree.kernel) == (ENGINE_UID, ENGINE_GID, 0o600)


@pytest.mark.parametrize("owner, group, mode, right", [
    (ENGINE_UID, 0, 0o600, True),
    (ENGINE_UID, ENGINE_GID, 0o644, True),
    (ENGINE_UID, ENGINE_GID, 0o400, False),
    (ENGINE_UID, ENGINE_GID, 0o200, False),
    (0, ENGINE_GID, 0o600, False),
])
def test_a_file_inside_the_state_directory_is_the_engines_with_its_owner_bits(
        tree, owner, group, mode, right):
    tree.owners.give(tree.key, owner, group, mode)

    changes = tree.repair()

    if right:
        assert changes == []
        assert tree.owners.of(tree.key) == (owner, group, mode)
    else:
        assert [change.path for change in changes] == [tree.key]
        assert tree.owners.of(tree.key) == (ENGINE_UID, ENGINE_GID, 0o600)


@pytest.mark.parametrize("where, owner, group", [
    # The root, the store and a directory of the model: the backend's
    # user and the backend's group, each of them.
    ("root", 0, ADMIN[1]), ("root", ADMIN[0], 0),
    ("store", 0, ADMIN[1]), ("store", ADMIN[0], 0),
    ("revision", 0, ADMIN[1]), ("revision", ADMIN[0], 0),
    # The state directory and the CUDA cache directory: the engine's.
    ("state", ENGINE_UID, 0), ("state", 0, ENGINE_GID),
    ("cache", ENGINE_UID, ADMIN[1]), ("cache", ADMIN[0], ENGINE_GID),
])
def test_a_directory_with_the_right_mode_gets_its_owner_and_its_group(
        tree, where, owner, group):
    path = getattr(tree, where)
    right = tree.owners.of(path)
    tree.owners.give(path, owner, group, right[2])

    changes = tree.repair()

    assert summary(changes) == [
        (path, directory(owner, group, right[2]), directory(*right))]
    assert tree.owners.of(path) == right
    # The mode was right: only the owner and the group were set.
    assert tree.owners.recorded == [
        ("fchown", os.stat(path).st_ino, right[:2])]


def test_with_one_user_id_and_two_group_ids_the_users_count_as_one(tmp_path):
    """The two users are the same when they have one user id, whatever
    their groups are: a file of that user cannot be taken from the
    engine's user by giving it to the backend's."""
    tree = Tree(tmp_path, backend=(1000, 1000), engine=(1000, 2002))
    pre_seed(tree, 1000, 1000, 0o600)
    tree.owners.give(tree.projector, 1000, 2002, 0o000)

    assert tree.repair() == []
    assert tree.repair(model_files_only=True) == []

    assert tree.owners.recorded == []


@pytest.mark.parametrize("mode", [0o2755, 0o1755, 0o4755, 0o775, 0o700])
def test_a_directory_of_the_store_has_exactly_mode_0755(tree, mode):
    """Whoever can write a directory of the store can replace the files
    in it, and the special bits are not the runtime's."""
    tree.owners.give(tree.revision, 0, 0, mode)

    changes = tree.repair()

    assert summary(changes) == [
        (tree.revision, directory(0, 0, mode), directory(0, 0, 0o755))]
    inode = os.stat(tree.revision).st_ino
    # The owner was right: only the mode was set.
    assert tree.owners.recorded == [("fchmod", inode, (0o755,))]


# ---------------------------------------------------------------------------
# Symbolic links
# ---------------------------------------------------------------------------

EXPECTS = {
    "root": "the runtime's directory must be a directory",
    "store": "the weights store must be a directory",
    "repository": (
        "what is on the way to a file of the model must be a directory"),
    "quantization": (
        "what is on the way to a file of the model must be a directory"),
    "model": "a file of the model must be a regular file",
    "state": "the engine's state directory must be a directory",
    "cache": "the engine's CUDA cache directory must be a directory",
}


@pytest.mark.parametrize("where", sorted(EXPECTS))
def test_a_symbolic_link_where_the_runtime_keeps_an_entry_is_refused(
        tree, where):
    """The link leads to what was at its place, which is right in every
    way: a repair that followed the link would find nothing to refuse.
    Before the entry everything is right, so nothing is changed
    either."""
    path = getattr(tree, where)
    target = os.path.join(tree.outside, "moved-" + where)
    os.rename(path, target)
    os.symlink(target, path)
    tree.owners.give(path, OPERATOR[0], OPERATOR[1], 0o777)
    moved = seen(target, tree.owners)
    before = seen(tree.base, tree.owners)

    with pytest.raises(RepairRefused) as raised:
        tree.repair()

    refusal = raised.value
    assert str(refusal) == (
        "{0} is a symbolic link (owner {1}, group {2}, mode 0777, 1 link): "
        "{3}, and a symbolic link is not followed".format(
            path, OPERATOR[0], OPERATOR[1], EXPECTS[where]))
    assert refusal.entry == path
    assert refusal.found == Found(
        ownership.KIND_LINK, OPERATOR[0], OPERATOR[1], 0o777, 1)
    assert refusal.changes == ()
    # The link is where it was, and its target has its content, its
    # owner and its mode. Nothing else changed either.
    assert os.readlink(path) == target
    assert seen(target, tree.owners) == moved
    assert seen(tree.base, tree.owners) == before
    assert tree.owners.recorded == []


@pytest.mark.parametrize("where", ["state", "cache"])
@pytest.mark.parametrize("target_kind", ["file", "directory", "nothing"])
def test_a_symbolic_link_inside_the_engines_directories_is_removed(
        tree, where, target_kind):
    """Those two hold nothing that has to be kept. The link goes, and
    what it led to stays as it is."""
    target = os.path.join(tree.outside, "target")
    if target_kind == "file":
        write(target, b"keep me")
    elif target_kind == "directory":
        write(os.path.join(target, "inner", "file"), b"keep me")
    link = os.path.join(getattr(tree, where), "link")
    os.symlink(target, link)
    tree.owners.give(link, ENGINE_UID, ENGINE_GID, 0o777)
    outside = seen(tree.outside, tree.owners)

    changes = tree.repair()

    assert summary(changes) == [
        (link, (ownership.KIND_LINK, ENGINE_UID, ENGINE_GID, 0o777), None)]
    assert str(changes[0]) == (
        "{0} (symbolic link, owner {1}, group {2}, mode 0777, 1 link -> "
        "removed)".format(link, ENGINE_UID, ENGINE_GID))
    assert not os.path.lexists(link)
    assert seen(tree.outside, tree.owners) == outside
    assert tree.owners.recorded == []


def test_a_link_to_the_store_inside_the_cache_gives_the_store_to_no_one(
        tree):
    """A link inside the CUDA cache directory to the store: a walk that
    followed it would hand the model's files to the engine's user."""
    link = os.path.join(tree.cache, "weights")
    os.symlink(tree.store, link)

    changes = tree.repair()

    assert [change.path for change in changes] == [link]
    assert not os.path.lexists(link)
    for path in tree.backend_directories:
        assert tree.owners.of(path) == (0, 0, 0o755)
    for path in tree.files:
        assert tree.owners.of(path) == (0, 0, 0o644)
    assert tree.owners.recorded == []


# ---------------------------------------------------------------------------
# Model files
# ---------------------------------------------------------------------------

MORE_LINKS = (
    "a file with more than one link is not changed, because the change "
    "would reach the file under its other names")


def pre_seed(tree, owner, group, mode):
    """Put the model file into the store by a hard link to a file beside
    the runtime's directory, as an operator does who keeps the originals
    elsewhere. Returns the other name."""
    original = os.path.join(tree.outside, "model-a.gguf")
    os.unlink(tree.model)
    write(original, b"the operator's file")
    os.link(original, tree.model)
    tree.owners.give(tree.model, owner, group, mode)
    return original


@pytest.mark.parametrize("group, mode", [
    # By the other bits, because the file's group is not the engine's.
    (OPERATOR[1], 0o664), (OPERATOR[1], 0o604), (OPERATOR[1], 0o004),
    # By the group bits, because the file's group is the engine's.
    (ENGINE_GID, 0o640), (ENGINE_GID, 0o040),
])
def test_a_model_file_with_two_links_that_the_engine_can_read_is_left(
        tree, group, mode):
    original = pre_seed(tree, OPERATOR[0], group, mode)
    before = seen(original, tree.owners)

    assert tree.repair() == []
    assert tree.repair(model_files_only=True) == []

    assert tree.owners.recorded == []
    assert tree.owners.of(tree.model) == (OPERATOR[0], group, mode)
    assert seen(original, tree.owners) == before


@pytest.mark.parametrize("group, mode", [
    (OPERATOR[1], 0o600), (OPERATOR[1], 0o660), (OPERATOR[1], 0o770),
    # The group bits decide for a file of the engine's group, whatever
    # the other bits allow.
    (ENGINE_GID, 0o604), (ENGINE_GID, 0o707),
])
@pytest.mark.parametrize("model_files_only", [False, True])
def test_a_model_file_with_two_links_that_the_engine_cannot_read_is_refused(
        tree, group, mode, model_files_only):
    original = pre_seed(tree, OPERATOR[0], group, mode)
    before = seen(original, tree.owners)

    with pytest.raises(RepairRefused) as raised:
        tree.repair(model_files_only=model_files_only)

    assert str(raised.value) == (
        "{0} is a regular file (owner {1}, group {2}, mode {3:04o}, 2 "
        "links): the engine's user, uid 71000 and gid 71000, cannot read "
        "it, and {4}".format(
            tree.model, OPERATOR[0], group, mode, MORE_LINKS))
    assert raised.value.found == Found(
        ownership.KIND_FILE, OPERATOR[0], group, mode, 2)
    # Neither name of the file changed.
    assert tree.owners.recorded == []
    assert seen(original, tree.owners) == before


def test_a_model_file_with_one_link_that_the_engine_cannot_read_is_opened_up(
        tree):
    tree.owners.give(tree.model, OPERATOR[0], OPERATOR[1], 0o600)
    tree.owners.give(tree.marker, 0, 0, 0o644)

    changes = tree.repair()

    # Two changes: the file's marker is removed, and then the file is
    # opened up.
    assert summary(changes) == [
        (tree.marker, regular(0, 0, 0o644), None),
        (tree.model, regular(OPERATOR[0], OPERATOR[1], 0o600),
         regular(0, 0, 0o644))]
    assert str(changes[0]) == (
        "{0} (regular file, owner 0, group 0, mode 0644, 1 link -> "
        "removed)".format(tree.marker))
    assert str(changes[1]) == (
        "{0} (regular file, owner {1}, group {2}, mode 0600, 1 link -> "
        "owner 0, group 0, mode 0644)".format(
            tree.model, OPERATOR[0], OPERATOR[1]))
    assert tree.owners.of(tree.model) == (0, 0, 0o644)
    assert not os.path.lexists(tree.marker)


@pytest.mark.parametrize("mode", [0o644, 0o600, 0o444])
def test_a_model_file_of_the_engines_user_with_one_link_goes_to_the_backend(
        tree, mode):
    """The engine's user owns no model file: its owner can write to it
    and set its modification time back."""
    tree.owners.give(tree.projector, ENGINE_UID, ENGINE_GID, mode)

    changes = tree.repair()

    assert summary(changes) == [(
        tree.projector, regular(ENGINE_UID, ENGINE_GID, mode),
        regular(0, 0, 0o644))]
    inode = os.stat(tree.projector).st_ino
    assert tree.owners.recorded == [("fchown", inode, (0, 0))] + (
        [] if mode == 0o644 else [("fchmod", inode, (0o644,))])


@pytest.mark.parametrize("model_files_only", [False, True])
def test_a_model_file_of_the_engines_user_with_two_links_is_refused(
        tree, model_files_only):
    original = pre_seed(tree, ENGINE_UID, ENGINE_GID, 0o644)
    before = seen(original, tree.owners)

    with pytest.raises(RepairRefused) as raised:
        tree.repair(model_files_only=model_files_only)

    assert str(raised.value) == (
        "{0} is a regular file (owner 71000, group 71000, mode 0644, 2 "
        "links): the engine's user, uid 71000, owns it, and {1}".format(
            tree.model, MORE_LINKS))
    assert tree.owners.recorded == []
    assert seen(original, tree.owners) == before


@pytest.mark.parametrize("mode", [0o600, 0o000, 0o644])
@pytest.mark.parametrize("links", [1, 2])
def test_with_one_user_for_both_every_regular_model_file_counts_as_readable(
        tmp_path, mode, links):
    """Only a test passes the backend's user as the engine's. A model
    file then counts as readable and as not owned by the engine's user,
    whatever its mode and however many names it has."""
    user = (1000, 1000)
    tree = Tree(tmp_path, backend=user, engine=user)
    if links == 2:
        pre_seed(tree, 1000, 1000, mode)
    else:
        tree.owners.give(tree.model, 1000, 1000, mode)

    assert tree.repair() == []

    assert tree.owners.recorded == []
    assert tree.owners.of(tree.model) == (1000, 1000, mode)


@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_what_is_not_a_regular_file_at_a_model_files_name_is_refused(
        tree, kind):
    os.unlink(tree.model)
    if kind == "directory":
        os.mkdir(tree.model)
    else:
        os.mkfifo(tree.model)
    tree.owners.give(tree.model, 0, 0, 0o644)

    with pytest.raises(RepairRefused) as raised:
        tree.repair()

    assert raised.value.entry == tree.model
    assert raised.value.reason == "a file of the model must be a regular file"
    assert raised.value.found.kind == (
        ownership.KIND_DIRECTORY if kind == "directory"
        else ownership.KIND_FIFO)
    assert os.path.lexists(tree.model)


def test_a_file_where_a_directory_of_the_store_is_expected_is_refused(tree):
    os.unlink(tree.model)
    os.unlink(tree.marker)
    os.rmdir(tree.quantization)
    write(tree.quantization, b"not a directory")
    tree.owners.give(tree.quantization, 0, 0, 0o755)

    with pytest.raises(RepairRefused) as raised:
        tree.repair()

    assert str(raised.value) == (
        "{0} is a regular file (owner 0, group 0, mode 0755, 1 link): what "
        "is on the way to a file of the model must be a directory".format(
            tree.quantization))
    assert read(tree.quantization) == b"not a directory"


def test_a_model_file_and_a_directory_that_are_missing_are_left_alone(tree):
    """They are the weights step's to bring: the repair makes neither,
    and goes on with the model's other file and with the engine's
    directories."""
    os.unlink(tree.model)
    os.unlink(tree.marker)
    os.rmdir(tree.quantization)
    tree.owners.give(tree.projector, ADMIN[0], ADMIN[1], 0o600)
    tree.owners.give(tree.key, ADMIN[0], ADMIN[1], 0o600)

    changes = tree.repair()

    assert [change.path for change in changes] == [tree.projector, tree.key]
    assert not os.path.lexists(tree.quantization)

    # And a file that is missing from a directory that is there.
    os.unlink(tree.projector)
    assert tree.repair() == []
    assert not os.path.lexists(tree.projector)


def test_a_model_file_that_is_not_below_the_store_is_not_examined(tree):
    stray = os.path.join(tree.outside, "stray.gguf")
    write(stray)
    before = seen(tree.base, tree.owners)

    with pytest.raises(ValueError) as raised:
        tree.repair(files=[stray])

    assert str(raised.value) == (
        "the model file {0} is not below the weights store {1}".format(
            stray, tree.store))
    with pytest.raises(ValueError):
        tree.repair(files=[tree.store])
    assert seen(tree.base, tree.owners) == before
    assert tree.owners.recorded == []


# ---------------------------------------------------------------------------
# The marker of a model file
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("owner, group, mode", [
    # The backend's own file, as the weights step leaves it.
    (0, 0, 0o644),
    # An operator's file that the engine reads by the other bits, and one
    # that it reads by the group bits.
    (OPERATOR[0], OPERATOR[1], 0o664), (OPERATOR[0], ENGINE_GID, 0o640),
])
@pytest.mark.parametrize("links", [1, 2])
@pytest.mark.parametrize("model_files_only", [False, True])
def test_a_model_file_that_is_left_keeps_its_marker(
        tree, owner, group, mode, links, model_files_only):
    """The rule is about a file that the repair changes. A file that it
    leaves keeps its marker, whoever owns the file and however many names
    it has, and the marker's name is not even read."""
    if links == 2:
        pre_seed(tree, owner, group, mode)
    else:
        tree.owners.give(tree.model, owner, group, mode)
    before = seen(tree.marker, tree.owners)
    read_names = []

    def stat_call(name, **options):
        read_names.append(name)
        return tree.owners.stat(name, **options)

    assert tree.repair(
        model_files_only=model_files_only, stat=stat_call) == []

    assert seen(tree.marker, tree.owners) == before
    assert "model-a.gguf" in read_names
    assert "model-a.gguf.dda-verified.json" not in read_names
    assert tree.owners.recorded == []


@pytest.mark.parametrize("model_files_only", [False, True])
def test_a_model_file_with_two_links_that_is_refused_keeps_its_marker(
        tree, model_files_only):
    """A file with more than one link is never changed. It is left or it
    is refused, and its marker stays in both cases."""
    pre_seed(tree, OPERATOR[0], OPERATOR[1], 0o600)
    before = seen(tree.marker, tree.owners)

    with pytest.raises(RepairRefused) as raised:
        tree.repair(model_files_only=model_files_only)

    assert raised.value.entry == tree.model
    assert raised.value.changes == ()
    assert seen(tree.marker, tree.owners) == before


def test_a_marker_that_is_missing_is_skipped(tree):
    """A file that was never verified has none, as the projector of this
    tree. Such a file is changed all the same, and nothing is removed."""
    os.unlink(tree.marker)
    for path in tree.files:
        tree.owners.give(path, OPERATOR[0], OPERATOR[1], 0o600)
    unlinked = []

    def unlink_call(name, **options):
        unlinked.append(name)
        return os.unlink(name, **options)

    changes = tree.repair(unlink=unlink_call)

    assert summary(changes) == [
        (path, regular(OPERATOR[0], OPERATOR[1], 0o600),
         regular(0, 0, 0o644)) for path in tree.files]
    assert unlinked == []
    for path in tree.files:
        assert tree.owners.of(path) == (0, 0, 0o644)
        assert not os.path.lexists(path + ".dda-verified.json")


@pytest.mark.parametrize("target_kind", ["file", "directory", "nothing"])
def test_a_symbolic_link_at_the_markers_name_is_removed_and_its_target_left(
        tree, target_kind):
    """Nothing at the marker's name is opened or followed. The link goes
    as a name, and what it led to keeps its content, its owner and its
    mode."""
    target = os.path.join(tree.outside, "target")
    if target_kind == "file":
        write(target, b"keep me")
    elif target_kind == "directory":
        write(os.path.join(target, "inner", "file"), b"keep me")
    if target_kind != "nothing":
        tree.owners.give(target, OPERATOR[0], OPERATOR[1], 0o750)
    os.unlink(tree.marker)
    os.symlink(target, tree.marker)
    tree.owners.give(tree.marker, OPERATOR[0], OPERATOR[1], 0o777)
    tree.owners.give(tree.model, OPERATOR[0], OPERATOR[1], 0o600)
    outside = seen(tree.outside, tree.owners)
    opens = Opens()

    changes = tree.repair(open=opens)

    assert summary(changes) == [
        (tree.marker,
         (ownership.KIND_LINK, OPERATOR[0], OPERATOR[1], 0o777), None),
        (tree.model, regular(OPERATOR[0], OPERATOR[1], 0o600),
         regular(0, 0, 0o644))]
    assert str(changes[0]) == (
        "{0} (symbolic link, owner {1}, group {2}, mode 0777, 1 link -> "
        "removed)".format(tree.marker, OPERATOR[0], OPERATOR[1]))
    assert not os.path.lexists(tree.marker)
    assert seen(tree.outside, tree.owners) == outside
    assert "model-a.gguf.dda-verified.json" not in opens.names
    # The model file is the one entry whose owner and mode were set.
    inode = os.stat(tree.model).st_ino
    assert tree.owners.recorded == [
        ("fchown", inode, (0, 0)), ("fchmod", inode, (0o644,))]


def test_a_marker_that_vanishes_between_its_reading_and_its_removal_is_skipped(
        tree):
    """Another program removes the marker after the repair has read it.
    The repair has removed nothing then and reports no removal, and it
    changes the file all the same."""
    tree.owners.give(tree.model, OPERATOR[0], OPERATOR[1], 0o600)
    met = []

    def unlink_call(name, **options):
        if name == "model-a.gguf.dda-verified.json":
            os.unlink(tree.marker)
            met.append(name)
        return os.unlink(name, **options)

    changes = tree.repair(unlink=unlink_call)

    assert met == ["model-a.gguf.dda-verified.json"]
    assert summary(changes) == [(
        tree.model, regular(OPERATOR[0], OPERATOR[1], 0o600),
        regular(0, 0, 0o644))]
    assert tree.owners.of(tree.model) == (0, 0, 0o644)
    assert not os.path.lexists(tree.marker)


@pytest.mark.parametrize("call", ["unlink", "stat"])
def test_a_call_refused_for_the_marker_ends_the_repair_before_the_file(
        tree, call):
    """Only a marker that is gone is skipped. Here the removal of the
    marker is refused, or its reading: the repair ends with the marker's
    path, and the file is not changed. A directory before the file was
    changed, and the model's other file after it is not looked at."""
    tree.owners.give(tree.quantization, ADMIN[0], ADMIN[1], 0o770)
    for path in tree.files:
        tree.owners.give(path, OPERATOR[0], OPERATOR[1], 0o600)
    before = seen(tree.marker, tree.owners)
    real = dict(stat=tree.owners.stat, unlink=os.unlink)[call]

    def refused(name, **options):
        if name == "model-a.gguf.dda-verified.json":
            raise PermissionError(13, "Permission denied", name)
        return real(name, **options)

    with pytest.raises(PermissionError) as raised:
        tree.repair(**{call: refused})

    # The error names the marker by its path, whatever the call was given.
    assert raised.value.filename == tree.marker
    assert str(raised.value) == (
        "[Errno 13] Permission denied: '{0}'".format(tree.marker))
    # It carries what the run had changed before, which is not the file.
    assert [change.path for change in raised.value.changes] == [
        tree.quantization]
    inode = os.stat(tree.quantization).st_ino
    assert [entry[:2] for entry in tree.owners.recorded] == [
        ("fchown", inode), ("fchmod", inode)]
    assert tree.owners.of(tree.model) == (OPERATOR[0], OPERATOR[1], 0o600)
    assert seen(tree.marker, tree.owners) == before
    # Nothing after the file was looked at.
    assert tree.owners.of(tree.projector) == (
        OPERATOR[0], OPERATOR[1], 0o600)


def test_only_a_model_file_has_a_marker(tree):
    """A name with the marker's suffix beside a directory of the store
    is not the repair's to look at, and one beside a file of the state
    directory is an entry of that directory like any other. Both stay
    when the entry beside them is changed."""
    beside_directory = tree.quantization + ".dda-verified.json"
    beside_key = tree.key + ".dda-verified.json"
    write(beside_directory)
    write(beside_key)
    tree.owners.give(beside_key, ENGINE_UID, ENGINE_GID, 0o600)
    tree.owners.give(tree.quantization, ADMIN[0], ADMIN[1], 0o770)
    tree.owners.give(tree.key, ADMIN[0], ADMIN[1], 0o600)
    before = [seen(path, tree.owners)
              for path in (beside_directory, beside_key)]

    changes = tree.repair()

    assert [change.path for change in changes] == [
        tree.quantization, tree.key]
    assert [seen(path, tree.owners)
            for path in (beside_directory, beside_key)] == before


def test_the_markers_suffix_is_the_one_of_the_weights_step():
    """``ownership`` imports the standard library only, so it holds the
    suffix as a constant of its own."""
    assert ownership.MARKER_SUFFIX == weights.MARKER_SUFFIX
    assert ownership.MARKER_SUFFIX == ".dda-verified.json"


# ---------------------------------------------------------------------------
# Inside the state directory and the CUDA cache directory
# ---------------------------------------------------------------------------


class Opens:
    """Stands in for ``os.open`` in a repair, and records the name of
    each entry that is opened, with its flags."""

    def __init__(self):
        self.calls = []

    def __call__(self, path, flags, *arguments, **options):
        self.calls.append((os.path.basename(path), flags))
        return os.open(path, flags, *arguments, **options)

    @property
    def names(self):
        return [name for name, _ in self.calls]


def test_a_fifo_and_a_socket_inside_the_cache_are_removed_and_never_opened(
        tree):
    """Opening a FIFO for reading waits for a writer, and a socket cannot
    be opened at all. Neither is the engine's cache."""
    fifo = os.path.join(tree.cache, "a-fifo")
    unix = os.path.join(tree.kernels, "a-socket")
    os.mkfifo(fifo)
    make_socket(unix)
    for path in (fifo, unix):
        tree.owners.give(path, ENGINE_UID, ENGINE_GID, 0o600)
    opens = Opens()

    changes = tree.repair(open=opens)

    assert summary(changes) == [
        (fifo, (ownership.KIND_FIFO, ENGINE_UID, ENGINE_GID, 0o600), None),
        (unix, (ownership.KIND_SOCKET, ENGINE_UID, ENGINE_GID, 0o600), None)]
    assert not os.path.lexists(fifo) and not os.path.lexists(unix)
    assert "a-fifo" not in opens.names and "a-socket" not in opens.names
    # What is beside them stays.
    assert os.path.exists(tree.kernel)
    assert tree.owners.recorded == []


def test_a_file_with_a_second_name_inside_the_engines_directories_is_removed(
        tree):
    """Giving it to the engine's user would give that user the file
    under its other name as well. The name goes, and the file stays as
    it is where it has its other name."""
    original = os.path.join(tree.outside, "elsewhere")
    write(original, b"keep me")
    linked = os.path.join(tree.state, "linked")
    os.link(original, linked)
    tree.owners.give(original, OPERATOR[0], OPERATOR[1], 0o640)

    changes = tree.repair()

    assert summary(changes) == [
        (linked, regular(OPERATOR[0], OPERATOR[1], 0o640), None)]
    assert str(changes[0]).endswith(", 2 links -> removed)")
    assert not os.path.lexists(linked)
    assert read(original) == b"keep me"
    assert os.stat(original).st_nlink == 1
    assert tree.owners.of(original) == (OPERATOR[0], OPERATOR[1], 0o640)
    assert tree.owners.recorded == []


def test_every_entry_is_opened_without_following_a_link(tree):
    """A directory with ``O_DIRECTORY``, a regular file with
    ``O_NONBLOCK``, each read-only and with ``O_NOFOLLOW``. The root is
    the one entry opened by its path: every other is opened by its name,
    relative to the descriptor of its directory."""
    opened = []

    def recording_open(path, flags, *arguments, **options):
        opened.append((path, flags, sorted(options)))
        return os.open(path, flags, *arguments, **options)

    tree.repair(open=recording_open)

    directories = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    files = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    assert opened == [
        (tree.root, directories, []),
        ("weights", directories, ["dir_fd"]),
        ("org--model-a", directories, ["dir_fd"]),
        ("a" * 40, directories, ["dir_fd"]),
        ("q4", directories, ["dir_fd"]),
        ("model-a.gguf", files, ["dir_fd"]),
        ("mmproj-model-a.gguf", files, ["dir_fd"]),
        ("run", directories, ["dir_fd"]),
        ("model-a.key", files, ["dir_fd"]),
        ("cuda_cache", directories, ["dir_fd"]),
        ("kernels", directories, ["dir_fd"]),
        ("0a1b.bin", files, ["dir_fd"]),
    ]


# ---------------------------------------------------------------------------
# An entry that changes or disappears while the repair runs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("becomes", ["fifo", "directory"])
@pytest.mark.parametrize("where", ["model", "key"])
def test_an_entry_whose_kind_changes_between_the_two_readings_is_refused(
        tree, becomes, where):
    """The entry is a regular file when the repair first reads it, and
    something else when the repair has opened it."""
    path = getattr(tree, where)

    def stat_then_swap(name, **options):
        status = tree.owners.stat(name, **options)
        if name == os.path.basename(path):
            os.unlink(path)
            if becomes == "fifo":
                os.mkfifo(path)
            else:
                os.mkdir(path)
        return status

    with pytest.raises(RepairRefused) as raised:
        tree.repair(stat=stat_then_swap)

    kind = (ownership.KIND_FIFO if becomes == "fifo"
            else ownership.KIND_DIRECTORY)
    assert raised.value.entry == path
    assert raised.value.found.kind == kind
    assert raised.value.reason == (
        "it was a regular file when it was first read; an entry that "
        "changes while it is examined is not changed")
    assert tree.owners.recorded == []
    assert os.path.lexists(path)


def vanishing(tree, victim, at):
    """The calls of a repair during which the entry ``victim`` of the
    CUDA cache directory disappears, as it does when the engine of
    another model removes it: right before the call ``at`` for it is
    made. Returns the calls and the list of calls that met it."""
    met = []

    def gone(name):
        if name == os.path.basename(victim) and os.path.lexists(victim):
            os.unlink(victim)
            met.append(at)

    def stat_call(name, **options):
        if at == "stat":
            gone(name)
        return tree.owners.stat(name, **options)

    def open_call(path, flags, **options):
        if at == "open":
            gone(path)
        return os.open(path, flags, **options)

    def unlink_call(name, **options):
        if at == "unlink":
            gone(name)
        return os.unlink(name, **options)

    return dict(stat=stat_call, open=open_call, unlink=unlink_call), met


@pytest.mark.parametrize("victim_kind, at", [
    ("file", "stat"), ("file", "open"), ("link", "stat"), ("link", "unlink"),
])
def test_an_entry_of_the_cache_that_disappears_is_skipped(
        tree, victim_kind, at):
    """Between its listing and its examination, between its examination
    and its open, and right before its removal. The repair goes on with
    the entries after it."""
    victim = os.path.join(tree.cache, "a-victim")
    if victim_kind == "file":
        write(victim)
        tree.owners.give(victim, ADMIN[0], ADMIN[1], 0o600)
    else:
        os.symlink(tree.outside, victim)
    # After the victim in the listing, and wrong.
    tree.owners.give(tree.kernels, ADMIN[0], ADMIN[1], 0o770)
    calls, met = vanishing(tree, victim, at)

    changes = tree.repair(**calls)

    assert met == [at]
    assert [change.path for change in changes] == [tree.kernels]
    assert tree.owners.of(tree.kernels) == (ENGINE_UID, ENGINE_GID, 0o700)
    assert not os.path.lexists(victim)


def test_a_directory_of_the_cache_that_disappears_is_skipped_with_its_files(
        tree):
    late = os.path.join(tree.cache, "z-late")
    write(late)
    tree.owners.give(late, ADMIN[0], ADMIN[1], 0o600)

    def stat_call(name, **options):
        if name == "kernels" and os.path.lexists(tree.kernels):
            os.unlink(tree.kernel)
            os.rmdir(tree.kernels)
        return tree.owners.stat(name, **options)

    changes = tree.repair(stat=stat_call)

    assert [change.path for change in changes] == [late]
    assert not os.path.lexists(tree.kernels)


@pytest.mark.parametrize("call", ["stat", "open", "fstat", "fchown",
                                  "fchmod", "scandir", "unlink"])
def test_any_other_error_of_a_call_ends_the_repair_and_names_the_entry(
        tree, call):
    """Only an entry that is gone is skipped. Here the call for one entry
    of the CUDA cache directory is refused, after an entry before it was
    changed."""
    victim = os.path.join(tree.cache, "a-victim")
    if call == "unlink":
        os.symlink(tree.outside, victim)
    elif call == "scandir":
        os.mkdir(victim)
        tree.owners.give(victim, ENGINE_UID, ENGINE_GID, 0o700)
    else:
        write(victim)
    if call in ("fchown", "fchmod"):
        tree.owners.give(victim, ADMIN[0], ADMIN[1], 0o000)
    # Wrong as well: one entry before the victim, and one after it.
    tree.owners.give(tree.key, ADMIN[0], ADMIN[1], 0o600)
    tree.owners.give(tree.kernels, ADMIN[0], ADMIN[1], 0o770)
    real = dict(tree.owners.calls, open=os.open, scandir=os.scandir,
                unlink=os.unlink)[call]

    def refused(*arguments, **options):
        subject = arguments[0]
        if isinstance(subject, int):
            concerned = os.path.samestat(
                os.fstat(subject), os.lstat(victim))
        else:
            concerned = os.path.basename(subject) == "a-victim"
        if concerned:
            raise PermissionError(13, "Permission denied", "a-victim")
        return real(*arguments, **options)

    with pytest.raises(PermissionError) as raised:
        tree.repair(**{call: refused})

    # The error names the entry by its path, whatever the call was given.
    assert raised.value.filename == victim
    assert str(raised.value) == (
        "[Errno 13] Permission denied: '{0}'".format(victim))
    # It carries what the run had changed before.
    assert [change.path for change in raised.value.changes] == [tree.key]
    assert os.path.lexists(victim)
    # Nothing after the entry was looked at.
    assert tree.owners.of(tree.kernels) == (ADMIN[0], ADMIN[1], 0o770)


def test_an_error_without_an_error_number_names_the_entry_in_its_text(tree):
    def stat_call(name, **options):
        if name == "model-a.key":
            raise PermissionError("no access")
        return tree.owners.stat(name, **options)

    with pytest.raises(PermissionError) as raised:
        tree.repair(stat=stat_call)

    assert str(raised.value) == tree.key + ": no access"
    assert raised.value.changes == ()


def test_a_refusal_carries_what_the_run_had_changed_before(tree):
    tree.owners.give(tree.root, ADMIN[0], ADMIN[1], 0o770)
    tree.owners.give(tree.store, ADMIN[0], ADMIN[1], 0o770)
    os.unlink(tree.projector)
    os.symlink(tree.model, tree.projector)

    with pytest.raises(RepairRefused) as raised:
        tree.repair()

    assert raised.value.entry == tree.projector
    assert [change.path for change in raised.value.changes] == [
        tree.root, tree.store]
    # What was changed stays changed.
    assert tree.owners.of(tree.root) == (0, 0, 0o755)


# ---------------------------------------------------------------------------
# Directories that are missing, and directories configured elsewhere
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mask", [0o022, 0o077, 0o002])
def test_missing_directories_are_made_with_their_rows_owner_and_mode(
        tmp_path, mask):
    """On a device that never loaded a model there is no runtime
    directory. The repair makes it with the store, the state directory
    and the CUDA cache directory, whatever the backend's file mode mask
    is, and makes nothing of the model: that is the weights step's."""
    owners = TreeOwners()
    root = str(tmp_path / "llamacpp")
    model = os.path.join(root, "weights", "org--model-a", "a" * 40, "m.gguf")
    made = []

    def mkdir(path, mode, **options):
        made.append((os.path.basename(path), mode, sorted(options)))
        owners.mkdir(path, mode, **options)

    previous = os.umask(mask)
    try:
        changes = repair_runtime_directory(
            root, os.path.join(root, "weights"), os.path.join(root, "run"),
            os.path.join(root, "cuda_cache"), [model], BACKEND, ENGINE,
            **dict(owners.calls, mkdir=mkdir))
    finally:
        os.umask(previous)

    # The root by its path, the three in it by their names. An engine's
    # directory is never there with a mode that lets another user in.
    assert made == [
        ("llamacpp", 0o755, []), ("weights", 0o755, ["dir_fd"]),
        ("run", 0o700, ["dir_fd"]), ("cuda_cache", 0o700, ["dir_fd"])]
    expected = [
        (root, None, directory(0, 0, 0o755)),
        (os.path.join(root, "weights"), None, directory(0, 0, 0o755)),
        (os.path.join(root, "run"), None,
         directory(ENGINE_UID, ENGINE_GID, 0o700)),
        (os.path.join(root, "cuda_cache"), None,
         directory(ENGINE_UID, ENGINE_GID, 0o700)),
    ]
    assert summary(changes) == expected
    for path, _, (_, owner, group, mode) in expected:
        assert stat.S_ISDIR(os.lstat(path).st_mode)
        assert owners.of(path) == (owner, group, mode)
    assert str(changes[2]).startswith(
        "{0} (missing -> directory, owner 71000, group 71000, mode "
        "0700, ".format(os.path.join(root, "run")))
    assert sorted(os.listdir(root)) == ["cuda_cache", "run", "weights"]
    assert os.listdir(os.path.join(root, "weights")) == []

    # The next repair makes and changes nothing.
    recorded = list(owners.recorded)
    assert repair_runtime_directory(
        root, os.path.join(root, "weights"), os.path.join(root, "run"),
        os.path.join(root, "cuda_cache"), [model], BACKEND, ENGINE,
        **owners.calls) == []
    assert owners.recorded == recorded


def test_a_root_whose_parent_is_missing_is_not_made(tmp_path):
    """Nothing above the root is the repair's to make or to change."""
    root = str(tmp_path / "absent" / "llamacpp")

    with pytest.raises(FileNotFoundError) as raised:
        repair_runtime_directory(
            root, os.path.join(root, "weights"), os.path.join(root, "run"),
            os.path.join(root, "cuda_cache"), [], BACKEND, ENGINE,
            **TreeOwners().calls)

    assert raised.value.filename == root
    assert not (tmp_path / "absent").exists()


def test_a_directory_configured_elsewhere_is_opened_by_its_own_path(
        tmp_path):
    """Each of the three has a path of its own. One that is not the
    root's path and one more name is opened by its path, as the root is,
    and nothing above it is examined or changed."""
    tree = Tree(tmp_path)
    elsewhere = os.path.join(tree.base, "elsewhere")
    state = os.path.join(elsewhere, "deep", "run")
    cache = os.path.join(elsewhere, "cuda_cache")
    write(os.path.join(state, "model-a.key"))
    for path in (elsewhere, os.path.join(elsewhere, "deep"), state,
                 os.path.join(state, "model-a.key"), tree.state):
        tree.owners.give(path, ADMIN[0], ADMIN[1], 0o770)
    opens = Opens()
    calls = dict(tree.owners.calls, open=opens)

    changes = repair_runtime_directory(
        tree.root, tree.store, state, cache, tree.files, BACKEND, ENGINE,
        **calls)

    assert summary(changes) == [
        (state, directory(ADMIN[0], ADMIN[1], 0o770),
         directory(ENGINE_UID, ENGINE_GID, 0o700)),
        (os.path.join(state, "model-a.key"),
         regular(ADMIN[0], ADMIN[1], 0o770),
         regular(ENGINE_UID, ENGINE_GID, 0o600)),
        (cache, None, directory(ENGINE_UID, ENGINE_GID, 0o700)),
    ]
    # The directories above them were neither opened nor changed.
    assert "elsewhere" not in opens.names and "deep" not in opens.names
    assert tree.owners.of(elsewhere) == (ADMIN[0], ADMIN[1], 0o770)
    assert tree.owners.of(os.path.join(elsewhere, "deep")) == (
        ADMIN[0], ADMIN[1], 0o770)
    # The directory named run in the root, which is not the configured
    # state directory, was not looked at.
    assert opens.names.count("run") == 1
    assert tree.owners.of(tree.state) == (ADMIN[0], ADMIN[1], 0o770)


def test_a_link_at_a_directory_configured_elsewhere_is_refused(tmp_path):
    tree = Tree(tmp_path)
    target = os.path.join(tree.outside, "target")
    os.mkdir(target)
    state = os.path.join(tree.base, "elsewhere-run")
    os.symlink(target, state)
    before = seen(target, tree.owners)

    with pytest.raises(RepairRefused) as raised:
        repair_runtime_directory(
            tree.root, tree.store, state, tree.cache, tree.files, BACKEND,
            ENGINE, **tree.owners.calls)

    assert raised.value.entry == state
    assert raised.value.reason == (
        "the engine's state directory must be a directory, and a symbolic "
        "link is not followed")
    assert seen(target, tree.owners) == before


# ---------------------------------------------------------------------------
# The run for the model's files only
# ---------------------------------------------------------------------------


def test_the_run_for_the_models_files_opens_neither_engine_directory(tree):
    """The run before an engine start. It looks at the root, the store
    and the model's directories and files, as the full run does, and at
    nothing of the state directory and the CUDA cache directory, which
    are both wrong here."""
    tree.give_everything(ADMIN[0], ADMIN[1], 0o770, 0o770)
    read_names = []

    def stat_call(name, **options):
        read_names.append(name)
        return tree.owners.stat(name, **options)

    opens = Opens()

    changes = tree.repair(model_files_only=True, open=opens, stat=stat_call)

    # This run removes the marker of a file that it changes as well.
    assert [change.path for change in changes] == (
        tree.backend_directories
        + [tree.marker, tree.model, tree.projector])
    assert not os.path.lexists(tree.marker)
    assert opens.names == [
        "llamacpp", "weights", "org--model-a", "a" * 40, "q4",
        "model-a.gguf", "mmproj-model-a.gguf"]
    # Every entry but the root is read by its name before it is opened.
    # The marker of each file that is changed is read as well and never
    # opened: the model file's, and the projector's, which is not there.
    assert read_names == [
        "weights", "org--model-a", "a" * 40, "q4",
        "model-a.gguf", "model-a.gguf.dda-verified.json",
        "mmproj-model-a.gguf", "mmproj-model-a.gguf.dda-verified.json"]
    for path in (tree.state, tree.key, tree.cache, tree.kernels,
                 tree.kernel):
        assert tree.owners.of(path)[:2] == ADMIN, path

    # The full run gives the root, the store and the model's directories
    # and files the same calls.
    other = Tree(os.path.join(tree.base, "other"))
    other.give_everything(ADMIN[0], ADMIN[1], 0o770, 0o770)
    full = other.repair()
    assert [(other.relative(path), had, has)
            for path, had, has in summary(full)][:8] == [
        (tree.relative(path), had, has)
        for path, had, has in summary(changes)]


def test_the_run_for_the_models_files_does_not_see_a_link_at_the_state_dir(
        tree):
    target = os.path.join(tree.outside, "target")
    os.rename(tree.state, target)
    os.symlink(target, tree.state)

    assert tree.repair(model_files_only=True) == []
    with pytest.raises(RepairRefused):
        tree.repair()


# ---------------------------------------------------------------------------
# What the repair returns, raises and closes
# ---------------------------------------------------------------------------


class Descriptors:
    """Stands in for ``os.open`` and ``os.close`` in a repair, and holds
    the descriptors that are open."""

    def __init__(self):
        self.open_now = set()
        self.opened = 0

    def open(self, path, flags, **options):
        descriptor = os.open(path, flags, **options)
        self.open_now.add(descriptor)
        self.opened += 1
        return descriptor

    def close(self, descriptor):
        self.open_now.remove(descriptor)
        os.close(descriptor)

    @property
    def calls(self):
        return dict(open=self.open, close=self.close)


@pytest.mark.parametrize("ending", [
    "done", "a file refused", "a directory refused",
    "a file's change failed", "a directory's change failed"])
@pytest.mark.parametrize("model_files_only", [False, True])
def test_every_descriptor_is_closed_however_the_repair_ends(
        tree, ending, model_files_only):
    descriptors = Descriptors()
    calls = descriptors.calls
    if ending == "a file refused":
        pre_seed(tree, OPERATOR[0], OPERATOR[1], 0o600)
    elif ending == "a directory refused":
        # A directory where a model file is expected: it is opened, and
        # refused then.
        os.unlink(tree.projector)
        os.mkdir(tree.projector)
    elif ending.endswith("failed"):
        path = (tree.projector if ending.startswith("a file")
                else tree.quantization)
        tree.owners.give(path, ADMIN[0], ADMIN[1], 0o600)

        def fchown(descriptor, owner, group):
            raise PermissionError(1, "Operation not permitted")

        calls["fchown"] = fchown

    try:
        tree.repair(model_files_only=model_files_only, **calls)
    except (RepairRefused, PermissionError):
        assert ending != "done"
    else:
        assert ending == "done"

    assert descriptors.opened >= 5
    assert descriptors.open_now == set()


def test_the_paths_of_the_directories_are_taken_without_their_detours(tree):
    """A path as a setting can hold it, with a slash at its end or a
    step back: the store is still the root's path and one more name, and
    is opened relative to the root."""
    opened = []

    def recording_open(path, flags, **options):
        opened.append((path, "dir_fd" in options))
        return os.open(path, flags, **options)

    calls = dict(tree.owners.calls, open=recording_open)
    tree.owners.give(tree.kernel, ADMIN[0], ADMIN[1], 0o600)

    changes = repair_runtime_directory(
        tree.root + os.sep, os.path.join(tree.root, ".", "weights"),
        os.path.join(tree.root, "weights", "..", "run") + os.sep,
        os.path.join(tree.base, "outside", "..", "llamacpp", "cuda_cache"),
        [os.path.join(tree.quantization, "..", "q4", "model-a.gguf")],
        BACKEND, ENGINE, **calls)

    # The root by its path, and every other entry by its name.
    assert opened == [(tree.root, False)] + [(name, True) for name in (
        "weights", "org--model-a", "a" * 40, "q4", "model-a.gguf", "run",
        "model-a.key", "cuda_cache", "kernels", "0a1b.bin")]
    # A change names its entry by the path without the detour.
    assert [change.path for change in changes] == [tree.kernel]


def test_an_owner_that_cannot_be_set_ends_the_repair_and_names_the_entry(
        tree):
    """As on a file system that cannot hold the owner, or for a backend
    that may not give a file away."""
    tree.owners.give(tree.state, ADMIN[0], ADMIN[1], 0o700)

    def fchown(descriptor, owner, group):
        raise PermissionError(1, "Operation not permitted")

    with pytest.raises(PermissionError) as raised:
        tree.repair(fchown=fchown)

    assert raised.value.filename == tree.state
    assert str(raised.value) == (
        "[Errno 1] Operation not permitted: '{0}'".format(tree.state))


def test_only_functions_the_walk_calls_can_be_replaced(tree):
    with pytest.raises(TypeError) as raised:
        tree.repair(chown=os.chown, rename=os.rename)

    assert str(raised.value) == (
        "repair_runtime_directory() calls no function of os named chown, "
        "rename")
    assert sorted(ownership._OS_FUNCTIONS) == [
        "close", "fchmod", "fchown", "fstat", "lstat", "mkdir", "open",
        "scandir", "stat", "unlink"]
    assert all(ownership._OS_FUNCTIONS[name] is getattr(os, name)
               for name in ownership._OS_FUNCTIONS)


def test_a_change_and_a_refusal_say_what_was_found():
    had = Found(ownership.KIND_DIRECTORY, 2001, 2002, 0o770, 3)
    has = Found(ownership.KIND_DIRECTORY, 0, 0, 0o755, 3)

    assert str(had) == "directory, owner 2001, group 2002, mode 0770, 3 links"
    assert str(Change("/d", had, has)) == (
        "/d (directory, owner 2001, group 2002, mode 0770, 3 links -> "
        "owner 0, group 0, mode 0755)")
    assert str(Change("/d", None, has)) == (
        "/d (missing -> directory, owner 0, group 0, mode 0755, 3 links)")
    assert str(Change("/d", had, None)) == (
        "/d (directory, owner 2001, group 2002, mode 0770, 3 links -> "
        "removed)")
    refusal = RepairRefused(
        "/f", Found(ownership.KIND_FIFO, 5, 6, 0o4640, 1), "it is a FIFO")
    assert str(refusal) == (
        "/f is a FIFO (owner 5, group 6, mode 4640, 1 link): it is a FIFO")
    assert (refusal.entry, refusal.reason, refusal.changes) == (
        "/f", "it is a FIFO", ())


@pytest.mark.parametrize("mode, kind", [
    (stat.S_IFDIR | 0o755, ownership.KIND_DIRECTORY),
    (stat.S_IFREG | 0o644, ownership.KIND_FILE),
    (stat.S_IFLNK | 0o777, ownership.KIND_LINK),
    (stat.S_IFIFO | 0o600, ownership.KIND_FIFO),
    (stat.S_IFSOCK | 0o600, ownership.KIND_SOCKET),
    (stat.S_IFCHR | 0o600, ownership.KIND_CHARACTER_DEVICE),
    (stat.S_IFBLK | 0o600, ownership.KIND_BLOCK_DEVICE),
    (0o600, ownership.KIND_OTHER),
])
def test_the_kind_of_an_entry_is_read_from_its_mode(mode, kind):
    assert ownership.entry_kind(mode) == kind


# ---------------------------------------------------------------------------
# With the calls of os, and one user for both
# ---------------------------------------------------------------------------


def test_with_the_real_calls_a_tree_is_repaired_and_then_left_untouched(
        tmp_path):
    """No stand-in: the backend's user and the engine's are the user the
    test runs as, who may set the modes of its own entries and give them
    to itself. The second repair changes nothing, which the change time
    of every entry shows: that is how a device shows that an entry was
    left alone."""
    user = (os.geteuid(), os.getegid())
    root = str(tmp_path / "llamacpp")
    store = os.path.join(root, "weights")
    state = os.path.join(root, "run")
    cache = os.path.join(root, "cuda_cache")
    model = os.path.join(store, "org--model-a", "a" * 40, "model-a.gguf")
    key = os.path.join(state, "model-a.key")
    kernel = os.path.join(cache, "kernels", "0a1b.bin")
    for path in (model, key, kernel):
        write(path)
    link = os.path.join(cache, "a-link")
    os.symlink(store, link)
    for directory_path, _, files in os.walk(root):
        os.chmod(directory_path, 0o770)
        for name in files:
            os.chmod(os.path.join(directory_path, name), 0o660)

    def repair(model_files_only=False):
        return repair_runtime_directory(
            root, store, state, cache, [model], user, user, model_files_only)

    changes = repair()

    def mode(path):
        status = os.lstat(path)
        assert (status.st_uid, status.st_gid) == user
        return stat.S_IMODE(status.st_mode)

    assert [mode(path) for path in (
        root, store, os.path.dirname(os.path.dirname(model)),
        os.path.dirname(model))] == [0o755] * 4
    # With one user for both, a model file is left as it is.
    assert mode(model) == 0o660
    assert mode(state) == 0o700 and mode(cache) == 0o700
    # What is inside those two was the engine's user's, with owner bits
    # that allow what the engine needs: it is left.
    assert mode(os.path.dirname(kernel)) == 0o770
    assert mode(key) == 0o660 and mode(kernel) == 0o660
    assert not os.path.lexists(link)
    assert [change.path for change in changes] == [
        root, store, os.path.dirname(os.path.dirname(model)),
        os.path.dirname(model), state, cache, link]

    def change_times():
        return {os.path.join(directory_path, name):
                os.lstat(os.path.join(directory_path, name)).st_ctime_ns
                for directory_path, names, files in os.walk(root)
                for name in names + files}

    before = (os.lstat(root).st_ctime_ns, change_times())
    assert repair() == []
    assert repair(model_files_only=True) == []
    assert (os.lstat(root).st_ctime_ns, change_times()) == before


# ---------------------------------------------------------------------------
# The paths of the constants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("overrides, expected", [
    # A device: the values of before.
    ({}, ("/aws_dda/llamacpp", "/aws_dda/llamacpp/weights",
          "/aws_dda/llamacpp/run", "/aws_dda/llamacpp/cuda_cache")),
    ({"LLAMACPP_ROOT_DIR": ""},
     ("/aws_dda/llamacpp", "/aws_dda/llamacpp/weights",
      "/aws_dda/llamacpp/run", "/aws_dda/llamacpp/cuda_cache")),
    # The three are built from the root.
    ({"LLAMACPP_ROOT_DIR": "/srv/runtime"},
     ("/srv/runtime", "/srv/runtime/weights", "/srv/runtime/run",
      "/srv/runtime/cuda_cache")),
    # Each of the three keeps its own override.
    ({"LLAMACPP_ROOT_DIR": "/srv/runtime",
      "LLAMACPP_STATE_DIR": "/var/run/engine"},
     ("/srv/runtime", "/srv/runtime/weights", "/var/run/engine",
      "/srv/runtime/cuda_cache")),
    ({"LLAMACPP_WEIGHTS_DIR": "/data/weights",
      "LLAMACPP_CUDA_CACHE_DIR": "/data/cache"},
     ("/aws_dda/llamacpp", "/data/weights", "/aws_dda/llamacpp/run",
      "/data/cache")),
])
def test_the_runtimes_directory_and_the_three_in_it_are_read_at_import(
        overrides, expected):
    environment = {name: value for name, value in os.environ.items()
                   if name not in PATH_OVERRIDES}
    environment.update(overrides)
    program = (
        "from llamacpp_runtime import constants\n"
        "print(constants.LLAMACPP_ROOT_DIR)\n"
        "print(constants.LLAMACPP_WEIGHTS_DIR)\n"
        "print(constants.LLAMACPP_STATE_DIR)\n"
        "print(constants.LLAMACPP_CUDA_CACHE_DIR)\n")

    result = subprocess.run(
        [sys.executable, "-B", "-c", program], cwd=BACKEND_DIR,
        env=environment, capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert tuple(result.stdout.split()) == expected
