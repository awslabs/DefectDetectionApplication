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
"""Owners and modes of the runtime's directory on a device
(llamacpp-engine-support).

The runtime keeps one directory of its own, ``LLAMACPP_ROOT_DIR``, with
the weights store, the state directory and the CUDA cache directory in it.
The backend runs as one user and every engine as another, a user of the
engine's own, which owns the state directory and the CUDA cache directory
with what they hold, and nothing else. Another program can leave the
directory with other owners and modes, under which the engine cannot enter
it: the Startup of an older LocalServer version gives it to the admin user
with mode 770. :func:`repair_runtime_directory` sets the owners and modes
right before a load uses the directory, and refuses what it must not
change.

**The table.** :func:`repair_action` is the rule for one entry. What an
entry has to be depends on its role:

* The root, the store directory, and a directory on the way to a file of
  the model: a directory of the backend's user and group with mode 0755.
  One that differs gets that owner, group and mode.
* A file of the model that is loaded: a regular file that the engine's
  user does not own and can read, by the group bits when the file's group
  is the engine's and by the other bits otherwise. One that differs gets
  the backend's owner and group and mode 0644 when it has one link, and
  is refused when it has more.
* The state directory and the CUDA cache directory: a directory of the
  engine's user and group with mode 0700. One that differs gets that
  owner, group and mode.
* Inside one of those two, a directory: of the engine's user, with owner
  bits that allow reading, writing and searching. One that differs gets
  the engine's owner and group and mode 0700.
* Inside one of those two, a regular file with one link: of the engine's
  user, with owner bits that allow reading and writing. One that differs
  gets the engine's owner and group and mode 0600.
* Inside one of those two, anything else, which is a symbolic link, a
  file with more than one link, a device, a socket or a FIFO: its name
  is removed. Nothing is followed, and nothing but the file is opened.
* A symbolic link, or another kind of entry, where one of the first three
  rows expects a directory or a regular file: it is refused.

The rules behind the table:

* A directory has one right owner and mode. Whoever can write a directory
  of the store can replace the files in it.
* The engine's user owns no model file. The owner of a file can change
  its mode, write to it and set its modification time back, which the
  record of a verified file would not notice (``weights``).
* A model file that the repair changes loses that record, its marker
  ``{file}.dda-verified.json``. With a marker that fits, the weights step
  counts the file as verified without hashing it, for as long as the file
  keeps its size and its modification time. Another user who owned the
  file for a time can have changed its content and set that time back,
  so the marker says nothing about such a file. The repair removes it,
  and the weights step hashes the file again. A file that is left keeps
  its marker, whoever owns it, and so does a file that is refused.
* A file with a second name is never handed over or opened up. A hard
  link shares its owner and mode with every other name of the file, so a
  change through the name in the runtime's directory would change a file
  somewhere else. A pre-seeded model file can be such a link. One that
  the engine's user can read and does not own is left as it is, and one
  that has to change is refused, so that an operator sets it right or
  puts a copy in its place. Inside the state directory and the CUDA
  cache directory such a file is removed, because those two hold nothing
  that has to be kept: the key file is written anew at every engine
  start, and the cache fills again.
* Nothing is changed that is already right. A second repair of the same
  tree makes no change, and an entry that was left keeps its change time.

The two users are the same when they have one user id, which only a test
passes. Every regular model file then counts as readable and as not owned
by the engine's user.

**The walk.** :func:`repair_runtime_directory` looks at the root; at the
store and, below it, at the directories on the way to each file of the
model and at those files; and at the state directory and the CUDA cache
directory with everything in them. Beside a file of the model that it
changes, it reads and removes the name of that file's marker. It looks at
nothing else: the files of other models are examined when those models
load, and the marker of a file that is left or refused is not read. A
root, store, state or CUDA cache directory that is missing is made with
its row's owner and mode. A directory or a file of the model that is
missing is left to the weights step of the load.

No link is followed and nothing is changed by a path. The root's kind is
read with ``lstat``, and the root is opened by its path with ``O_RDONLY |
O_NOFOLLOW | O_DIRECTORY``. Every other entry is first read with
``stat(name, dir_fd=<parent>, follow_symlinks=False)``. Only a directory
and a regular file are opened, each by its name relative to the descriptor
of its parent, a file with ``O_NONBLOCK`` as well. The entry is then read
again with ``fstat`` on that descriptor, the rule decides from that
reading, and ``fchown`` and ``fchmod`` change the entry through the same
descriptor. So the entry that is changed is the entry that was examined.
An entry whose kind differs between the two readings changed meanwhile,
and it is refused. A symbolic link, a device, a socket and a FIFO are
never opened: each is refused, or removed by its name relative to the
parent's descriptor. A directory is listed with ``scandir`` on its
descriptor.

When the table's answer for a file of the model is to set its owner and
mode, the walk first removes the file's marker, and then changes the
file. It reads the marker's name in the file's directory with
``stat(name, dir_fd=<parent>, follow_symlinks=False)`` and removes it with
``unlink(name, dir_fd=<parent>)``. Nothing at that name is opened or
followed: a symbolic link there is removed as a name, and its target is
left. A marker that is not there, or that is gone when it is removed, is
skipped. The removal is one of the changes that the run returns, right
before the change of the file. In that order a run that stops between the
two steps leaves a file without a marker, and never a changed file with
one. Both runs of a load do this. After the first one the weights step of
the same load hashes the file. After the second one the load goes on with
the file that its weights step verified, and the next load hashes it.

The store, the state directory and the CUDA cache directory each have a
configured path. One whose path is the root's path and one more name,
which is every device's case, is opened relative to the root's descriptor.
One that is configured elsewhere is opened by its own path, as the root
is, and nothing above it is examined.

The engines of other models keep running during a load, and they write
and remove files in the state directory and in the CUDA cache directory.
An entry inside one of those two that no longer exists when the walk
examines, opens or removes it is skipped. Every other error of a call is
raised, as an ``OSError`` of its class whose file name is the path of the
entry it concerns, which for a call on a marker is the marker's path.

The module imports the standard library only, and reads no constant of a
device: the directories and the two users are arguments. The suffix of a
marker's name is a constant of its own here, :data:`MARKER_SUFFIX`, with
the value that ``weights`` has for it.
"""
import os
import stat
from typing import (
    Any,
    Callable,
    Dict,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
)

#: The roles of an entry: which row of the table it has to meet.
ROLE_ROOT = "root"
ROLE_STORE = "store"
ROLE_MODEL_DIRECTORY = "model-directory"
ROLE_MODEL_FILE = "model-file"
ROLE_STATE = "state"
ROLE_CUDA_CACHE = "cuda-cache"
#: An entry inside the state directory or the CUDA cache directory.
ROLE_INSIDE = "inside"

#: The kinds of an entry, as a reading that follows no link finds them.
KIND_DIRECTORY = "directory"
KIND_FILE = "regular file"
KIND_LINK = "symbolic link"
KIND_FIFO = "FIFO"
KIND_SOCKET = "socket"
KIND_CHARACTER_DEVICE = "character device"
KIND_BLOCK_DEVICE = "block device"
KIND_OTHER = "file of an unknown kind"

#: The four answers of :func:`repair_action`.
LEAVE = "leave"
SET = "set"
REMOVE = "remove"
REFUSE = "refuse"

#: What the name of a model file's marker adds to the file's name: the
#: value of ``weights.MARKER_SUFFIX``.
MARKER_SUFFIX = ".dda-verified.json"

#: The modes of the table.
DIRECTORY_MODE = 0o755
MODEL_FILE_MODE = 0o644
ENGINE_DIRECTORY_MODE = 0o700
ENGINE_FILE_MODE = 0o600

_KINDS = (
    (stat.S_ISDIR, KIND_DIRECTORY), (stat.S_ISREG, KIND_FILE),
    (stat.S_ISLNK, KIND_LINK), (stat.S_ISFIFO, KIND_FIFO),
    (stat.S_ISSOCK, KIND_SOCKET), (stat.S_ISCHR, KIND_CHARACTER_DEVICE),
    (stat.S_ISBLK, KIND_BLOCK_DEVICE))

#: The roles that expect a directory of the backend's user, and those that
#: expect one of the engine's user.
_BACKEND_DIRECTORIES = (ROLE_ROOT, ROLE_STORE, ROLE_MODEL_DIRECTORY)
_ENGINE_DIRECTORIES = (ROLE_STATE, ROLE_CUDA_CACHE)

#: What a role expects, for the sentence of a refusal.
_EXPECTED = {
    ROLE_ROOT: "the runtime's directory must be a directory",
    ROLE_STORE: "the weights store must be a directory",
    ROLE_MODEL_DIRECTORY: (
        "what is on the way to a file of the model must be a directory"),
    ROLE_MODEL_FILE: "a file of the model must be a regular file",
    ROLE_STATE: "the engine's state directory must be a directory",
    ROLE_CUDA_CACHE: "the engine's CUDA cache directory must be a directory",
}

_MORE_LINKS = (
    "a file with more than one link is not changed, because the change "
    "would reach the file under its other names")

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

#: The functions of ``os`` that the walk calls. A caller can replace each
#: by its name.
_OS_FUNCTIONS: Dict[str, Callable[..., Any]] = {
    "lstat": os.lstat, "stat": os.stat, "open": os.open, "fstat": os.fstat,
    "fchown": os.fchown, "fchmod": os.fchmod, "scandir": os.scandir,
    "unlink": os.unlink, "mkdir": os.mkdir, "close": os.close}


class Action(NamedTuple):
    """An answer of :func:`repair_action`. ``verb`` is ``LEAVE``, ``SET``,
    ``REMOVE`` or ``REFUSE``. ``SET`` carries the ``owner``, the ``group``
    and the ``mode`` the entry gets, and ``REFUSE`` the ``reason``: why
    the entry is not changed."""

    verb: str
    owner: Optional[int] = None
    group: Optional[int] = None
    mode: Optional[int] = None
    reason: Optional[str] = None


class Found(NamedTuple):
    """What an entry is: its kind, its owner and group, its permission
    bits and its link count."""

    kind: str
    owner: int
    group: int
    mode: int
    links: int

    def __str__(self) -> str:
        return "{0}, owner {1}, group {2}, mode {3:04o}, {4} link{5}".format(
            self.kind, self.owner, self.group, self.mode, self.links,
            "" if self.links == 1 else "s")


class Change(NamedTuple):
    """One entry that a repair changed, removed or made: its path, what
    it ``had`` and what it ``has`` now. ``had`` is ``None`` for a
    directory that was missing and was made, and ``has`` is ``None`` for
    an entry that was removed."""

    path: str
    had: Optional[Found]
    has: Optional[Found]

    def __str__(self) -> str:
        if self.had is None:
            return "{0} (missing -> {1})".format(self.path, self.has)
        if self.has is None:
            return "{0} ({1} -> removed)".format(self.path, self.had)
        return "{0} ({1} -> owner {2}, group {3}, mode {4:04o})".format(
            self.path, self.had, self.has.owner, self.has.group,
            self.has.mode)


class RepairRefused(Exception):
    """The repair found an entry that it does not change and that a load
    must not use. ``entry`` is its path, ``found`` what it is, a
    :class:`Found`, and ``reason`` why it was not changed. The text holds
    all three. ``changes`` is what the run had changed, removed and made
    before it stopped."""

    def __init__(self, entry: str, found: Found, reason: str):
        self.entry = entry
        self.found = found
        self.reason = reason
        self.changes: Tuple[Change, ...] = ()
        super().__init__(
            "{0} is a {1} (owner {2}, group {3}, mode {4:04o}, {5} "
            "link{6}): {7}".format(
                entry, found.kind, found.owner, found.group, found.mode,
                found.links, "" if found.links == 1 else "s", reason))


# ---------------------------------------------------------------------------
# The rule for one entry
# ---------------------------------------------------------------------------


def entry_kind(mode: int) -> str:
    """The kind of an entry, from the ``st_mode`` of a reading that
    followed no link."""
    for is_kind, kind in _KINDS:
        if is_kind(mode):
            return kind
    return KIND_OTHER


def repair_action(role: str, kind: str, owner: int, group: int, mode: int,
                  links: int, backend_user: Tuple[int, int],
                  engine_user: Tuple[int, int]) -> Action:
    """What the repair does with one entry, by the table of the module
    docstring. Pure.

    ``role`` is one of the ``ROLE_`` names and ``kind`` one of the
    ``KIND_`` names. ``owner``, ``group``, ``mode``, the permission bits,
    and ``links``, the link count, are what a reading of the entry found.
    ``backend_user`` and ``engine_user`` are ``(uid, gid)``.

    The answer leaves the entry exactly when it meets its row. It sets an
    owner and a mode only for a directory and for a regular file with one
    link, removes only an entry inside the state directory or the CUDA
    cache directory, and refuses, with a sentence, every other entry that
    does not meet its row.
    """
    backend_uid, backend_gid = backend_user
    engine_uid, engine_gid = engine_user
    if role in _BACKEND_DIRECTORIES or role in _ENGINE_DIRECTORIES:
        if kind != KIND_DIRECTORY:
            return _refused(role, kind)
        if role in _BACKEND_DIRECTORIES:
            right = (backend_uid, backend_gid, DIRECTORY_MODE)
        else:
            right = (engine_uid, engine_gid, ENGINE_DIRECTORY_MODE)
        if (owner, group, mode) == right:
            return Action(LEAVE)
        return Action(SET, *right)
    if role == ROLE_MODEL_FILE:
        if kind != KIND_FILE:
            return _refused(role, kind)
        same_user = engine_uid == backend_uid
        owned = owner == engine_uid and not same_user
        readable = same_user or bool(
            mode & (stat.S_IRGRP if group == engine_gid else stat.S_IROTH))
        if readable and not owned:
            return Action(LEAVE)
        if links == 1:
            return Action(SET, backend_uid, backend_gid, MODEL_FILE_MODE)
        if owned:
            problem = "the engine's user, uid {0}, owns it".format(engine_uid)
        else:
            problem = (
                "the engine's user, uid {0} and gid {1}, cannot read "
                "it".format(engine_uid, engine_gid))
        return Action(REFUSE, reason="{0}, and {1}".format(
            problem, _MORE_LINKS))
    if role == ROLE_INSIDE:
        if kind == KIND_DIRECTORY:
            if owner == engine_uid and mode & 0o700 == 0o700:
                return Action(LEAVE)
            return Action(SET, engine_uid, engine_gid, ENGINE_DIRECTORY_MODE)
        if kind == KIND_FILE and links == 1:
            if owner == engine_uid and mode & 0o600 == 0o600:
                return Action(LEAVE)
            return Action(SET, engine_uid, engine_gid, ENGINE_FILE_MODE)
        return Action(REMOVE)
    raise ValueError("{0!r} is not a role of an entry".format(role))


def _refused(role: str, kind: str) -> Action:
    """The refusal of an entry of another kind than its role expects."""
    reason = _EXPECTED[role]
    if kind == KIND_LINK:
        reason += ", and a symbolic link is not followed"
    return Action(REFUSE, reason=reason)


# ---------------------------------------------------------------------------
# The walk
# ---------------------------------------------------------------------------


def repair_runtime_directory(
        root_dir: str,
        weights_dir: str,
        state_dir: str,
        cuda_cache_dir: str,
        model_files: Sequence[str],
        backend_user: Tuple[int, int],
        engine_user: Tuple[int, int],
        model_files_only: bool = False,
        **os_functions: Callable[..., Any],
) -> List[Change]:
    """Set the owners and modes of the runtime's directory right for a
    load (module docstring), and return what was changed, removed and
    made, each entry as a :class:`Change`, in the order of the walk.

    ``root_dir``, ``weights_dir``, ``state_dir`` and ``cuda_cache_dir``
    are the four directories. ``model_files`` are the paths of the files
    of the model that is loaded, each below ``weights_dir``.
    ``backend_user`` and ``engine_user`` are ``(uid, gid)``.

    With ``model_files_only`` the run looks at the root, the store, the
    directories on the way to each file of the model and those files, as
    the full run does, and opens neither the state directory nor the CUDA
    cache directory. It is the run before an engine start, after the
    weights step may have put a file in place.

    Raises :class:`RepairRefused` for the first entry that the table
    refuses, and an ``OSError`` whose file name is the entry's path for a
    call that fails. Either carries ``changes``, what the run had done
    before. Every descriptor the run opened is closed then as well.

    ``os_functions`` replace, by name, the functions of ``os`` that the
    walk calls: ``lstat``, ``stat``, ``open``, ``fstat``, ``fchown``,
    ``fchmod``, ``scandir``, ``unlink``, ``mkdir`` and ``close``. A device
    passes none.
    """
    unknown = sorted(set(os_functions) - set(_OS_FUNCTIONS))
    if unknown:
        raise TypeError(
            "repair_runtime_directory() calls no function of os named "
            "{0}".format(", ".join(unknown)))
    walk = _Walk(backend_user, engine_user,
                 dict(_OS_FUNCTIONS, **os_functions))
    try:
        walk.run(os.path.abspath(root_dir), os.path.abspath(weights_dir),
                 os.path.abspath(state_dir), os.path.abspath(cuda_cache_dir),
                 [os.path.abspath(path) for path in model_files],
                 model_files_only)
    except (RepairRefused, OSError) as error:
        error.changes = tuple(walk.changes)
        raise
    finally:
        walk.close()
    return walk.changes


def _found(status: Any) -> Found:
    """A reading of an entry as a :class:`Found`."""
    return Found(entry_kind(status.st_mode), status.st_uid, status.st_gid,
                 stat.S_IMODE(status.st_mode), status.st_nlink)


def _named(error: OSError, entry: str) -> OSError:
    """The error of a call of the walk, as an error of the same class
    that names the entry it concerns: by its file name, or in its text
    when the error has no error number."""
    if error.errno is None:
        text = str(error)
        return type(error)("{0}: {1}".format(entry, text) if text else entry)
    # The class follows from the error number.
    return OSError(error.errno, error.strerror, entry)


class _Walk:
    """One run of :func:`repair_runtime_directory`."""

    def __init__(self, backend_user: Tuple[int, int],
                 engine_user: Tuple[int, int],
                 functions: Dict[str, Callable[..., Any]]):
        self.backend_user = backend_user
        self.engine_user = engine_user
        self._functions = functions
        self.changes: List[Change] = []
        #: The descriptors of the directories that later entries are
        #: opened from, by path. Each is examined once in a run.
        self._directories: Dict[str, int] = {}

    def run(self, root: str, store: str, state: str, cache: str,
            model_files: Sequence[str], model_files_only: bool) -> None:
        root_descriptor = self._directory(None, root, root, ROLE_ROOT, True)
        store_descriptor = self._configured(
            root_descriptor, root, store, ROLE_STORE)
        for path in model_files:
            self._model_file(store_descriptor, store, path)
        if model_files_only:
            return
        for path, role in ((state, ROLE_STATE), (cache, ROLE_CUDA_CACHE)):
            self._inside(
                self._configured(root_descriptor, root, path, role), path)

    def close(self) -> None:
        """Close every directory the run still holds open."""
        while self._directories:
            _, descriptor = self._directories.popitem()
            self._close(descriptor)

    # --------------------------------------------------------- the calls

    def _call(self, name: str, entry: str, *arguments: Any,
              **options: Any) -> Any:
        """Call the function ``name`` for the entry at the path ``entry``.
        An error it raises names that entry."""
        try:
            return self._functions[name](*arguments, **options)
        except OSError as error:
            raise _named(error, entry) from error

    def _close(self, descriptor: int) -> None:
        try:
            self._functions["close"](descriptor)
        except OSError:
            pass  # nothing more can be done with it

    def _read(self, parent: Optional[int], name: str, path: str) -> Any:
        """The first reading of an entry, which follows no link: by its
        path when it has no parent here, else by its name relative to the
        descriptor of its parent."""
        if parent is None:
            return self._call("lstat", path, path)
        return self._call(
            "stat", path, name, dir_fd=parent, follow_symlinks=False)

    def _open(self, parent: Optional[int], name: str, path: str,
              kind: str) -> int:
        flags = _DIRECTORY_FLAGS if kind == KIND_DIRECTORY else _FILE_FLAGS
        if parent is None:
            return self._call("open", path, path, flags)
        return self._call("open", path, name, flags, dir_fd=parent)

    def _names(self, descriptor: int, path: str) -> List[str]:
        """The names in the directory behind ``descriptor``, in order."""
        try:
            with self._functions["scandir"](descriptor) as entries:
                return sorted(entry.name for entry in entries)
        except OSError as error:
            raise _named(error, path) from error

    # ------------------------------------------------------- the entries

    def _settle(self, parent: Optional[int], name: str, path: str,
                role: str, made: bool = False) -> Optional[int]:
        """Examine the entry ``name`` of the directory behind ``parent``
        and do with it what its row says. Returns the descriptor of a
        directory that stays, which the caller closes, and ``None`` for
        anything else. Raises ``FileNotFoundError`` when nothing has the
        name, or nothing has it any more."""
        first = _found(self._read(parent, name, path))
        kind = first.kind
        if kind not in (KIND_DIRECTORY, KIND_FILE):
            # Never opened. The first reading decides.
            self._apply(None, parent, name, path, role, first, made)
            return None
        descriptor = self._open(parent, name, path, kind)
        stays = False
        try:
            found = _found(self._call("fstat", path, descriptor))
            if found.kind != kind:
                raise RepairRefused(
                    path, found,
                    "it was a {0} when it was first read; an entry that "
                    "changes while it is examined is not changed".format(
                        kind))
            removed = self._apply(
                descriptor, parent, name, path, role, found, made)
            stays = kind == KIND_DIRECTORY and not removed
            return descriptor if stays else None
        finally:
            if not stays:
                self._close(descriptor)

    def _apply(self, descriptor: Optional[int], parent: Optional[int],
               name: str, path: str, role: str, found: Found,
               made: bool) -> bool:
        """Do what the table says for an entry that was found as
        ``found``, and record it. Returns whether the entry was removed."""
        action = repair_action(
            role, found.kind, found.owner, found.group, found.mode,
            found.links, self.backend_user, self.engine_user)
        if action.verb == REFUSE:
            raise RepairRefused(path, found, action.reason)
        if action.verb == REMOVE:
            self._call("unlink", path, name, dir_fd=parent)
            self.changes.append(Change(path, found, None))
            return True
        has = found
        if action.verb == SET:
            if role == ROLE_MODEL_FILE:
                # Before the file changes: a run that stops in between
                # leaves a file without a marker.
                self._remove_marker(parent, name, path)
            # The owner first: a change of the owner can clear mode bits.
            if (found.owner, found.group) != (action.owner, action.group):
                self._call("fchown", path, descriptor, action.owner,
                           action.group)
            if found.mode != action.mode:
                self._call("fchmod", path, descriptor, action.mode)
            has = found._replace(
                owner=action.owner, group=action.group, mode=action.mode)
        if made:
            self.changes.append(Change(path, None, has))
        elif action.verb == SET:
            self.changes.append(Change(path, found, has))
        return False

    def _remove_marker(self, parent: Optional[int], name: str,
                       path: str) -> None:
        """Remove the marker of the model file ``name`` at ``path``, whose
        owner or mode is about to change, and record the removal. What
        has the marker's name in the file's directory is read and removed
        by that name, relative to the directory's descriptor ``parent``:
        nothing is opened and no link is followed. A marker that is not
        there, or that is gone when it is removed, is skipped. Any other
        error of the two calls is raised with the marker's path."""
        marker = name + MARKER_SUFFIX
        marker_path = path + MARKER_SUFFIX
        try:
            had = _found(self._call(
                "stat", marker_path, marker, dir_fd=parent,
                follow_symlinks=False))
            self._call("unlink", marker_path, marker, dir_fd=parent)
        except FileNotFoundError:
            return
        self.changes.append(Change(marker_path, had, None))

    def _directory(self, parent: Optional[int], name: str, path: str,
                   role: str, make: bool) -> Optional[int]:
        """The descriptor of the directory at ``path``, examined and set
        right. A directory that is missing is made when ``make`` is true.
        Otherwise the answer is ``None``: it is left to the weights
        step."""
        if path in self._directories:
            return self._directories[path]
        try:
            descriptor = self._settle(parent, name, path, role)
        except FileNotFoundError:
            if not make:
                return None
            mode = (DIRECTORY_MODE if role in _BACKEND_DIRECTORIES
                    else ENGINE_DIRECTORY_MODE)
            if parent is None:
                self._call("mkdir", path, path, mode)
            else:
                self._call("mkdir", path, name, mode, dir_fd=parent)
            descriptor = self._settle(parent, name, path, role, made=True)
        self._directories[path] = descriptor
        return descriptor

    def _configured(self, root_descriptor: int, root: str, path: str,
                    role: str) -> int:
        """The descriptor of the store, the state directory or the CUDA
        cache directory: opened relative to the root when its path is the
        root's path and one more name, and by its own path otherwise."""
        if os.path.dirname(path) == root:
            return self._directory(
                root_descriptor, os.path.basename(path), path, role, True)
        return self._directory(None, path, path, role, True)

    def _model_file(self, store_descriptor: int, store: str,
                    path: str) -> None:
        """The directories on the way from the store to the file ``path``
        of the model, and the file. What is missing is left to the
        weights step."""
        relative = os.path.relpath(path, store)
        names = relative.split(os.sep)
        if relative == os.curdir or names[0] == os.pardir:
            raise ValueError(
                "the model file {0} is not below the weights store "
                "{1}".format(path, store))
        parent: Optional[int] = store_descriptor
        directory = store
        for name in names[:-1]:
            directory = os.path.join(directory, name)
            parent = self._directory(
                parent, name, directory, ROLE_MODEL_DIRECTORY, False)
            if parent is None:
                return
        try:
            self._settle(parent, names[-1], path, ROLE_MODEL_FILE)
        except FileNotFoundError:
            pass

    def _inside(self, descriptor: int, path: str) -> None:
        """Everything in the state directory or the CUDA cache directory
        behind ``descriptor``. The engine of another model can remove an
        entry while the walk is here: one that is gone is skipped."""
        for name in self._names(descriptor, path):
            entry = os.path.join(path, name)
            try:
                child = self._settle(descriptor, name, entry, ROLE_INSIDE)
            except FileNotFoundError:
                continue
            if child is not None:
                try:
                    self._inside(child, entry)
                finally:
                    self._close(child)
