# Copyright 2025 Amazon Web Services, Inc.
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
"""The record of the Local_Session_Tokens that a sign-out ended.

A Local_Session_Token is valid for 12 hours from its issuance
(``session_tokens.issue_token``). ``POST /local-auth/logout`` ends one
session before that: it records the id (``jti``) of the session's token
here, and ``session_tokens.validate_token`` refuses a token whose id is
recorded. An id is kept until the expiry of its token, after which the
token is refused for its age and the entry is no longer needed.

``SessionRevocations`` keeps the record in memory and in a file, so that a
session that was ended stays ended when the backend restarts (the signing
secret is a file too, so a token outlives a restart):

.. code-block:: json

    {"version": 1, "revoked": {"<jti>": 1700043200}}

Design points:

- **Read once, at first use**: the file is read at the first call of
  ``revoke`` or ``is_revoked``, never at import. A station on which nobody
  signs in with local login never calls either, so it reads no file and
  makes none.
- **Missing or unusable file**: a missing file is an empty record (the
  state before the first sign-out) and is not logged. A file that does not
  open or does not parse is an empty record too, with one WARNING. The next
  ``revoke`` writes a usable file in its place.
- **Atomic write, mode 0600**: ``revoke`` writes the whole record to a
  temporary file in the same directory, fsyncs it and moves it over the
  path with ``os.replace``, as the user-accounts sync agent writes the
  Local_Credential_Cache. It makes no directory. A write that fails is
  logged at WARNING and the id stays recorded in memory, so the session is
  ended until the backend restarts.
- **Bounded by the token lifetime**: an entry whose expiry is not after the
  current time is dropped at the read and before each write, so the record
  holds at most the sessions that were ended in the last 12 hours.
- **Injected clock**: the record takes a ``clock`` callable (defaults to
  ``time.time``), and ``is_revoked`` also accepts an explicit ``now``, so
  tests are deterministic.

Only the Python standard library is used. One lock guards the record: the
backend is one process, and its route functions run on several threads.
"""
import json
import logging
import os
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

DEFAULT_REVOCATIONS_PATH = "/aws_dda/local_session_revocations.json"

#: The version of the record file's layout.
RECORD_VERSION = 1

#: Mode of the record file: readable and writable by the backend's user
#: alone, as the signing secret and the Local_Credential_Cache are.
RECORD_FILE_MODE = 0o600


def _is_expiry(value: Any) -> bool:
    """Whether ``value`` is an expiry as the token payload carries it: an
    integer number of epoch seconds (``True`` and ``False`` are not)."""
    return isinstance(value, int) and not isinstance(value, bool)


class SessionRevocations:
    """The ids of the Local_Session_Tokens that a sign-out ended, each kept
    until the expiry of its token, in memory and in the file at ``path``.

    The path is injectable so tests point at a tmp file; the on-device
    default is ``/aws_dda/local_session_revocations.json``.
    """

    def __init__(
        self,
        path: str = DEFAULT_REVOCATIONS_PATH,
        clock: Callable[[], float] = time.time,
    ):
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        # None until the file has been read (at the first call of revoke or
        # is_revoked), then ``{token id: expiry in epoch seconds}``.
        self._revoked: Optional[Dict[str, int]] = None

    @property
    def path(self) -> str:
        return self._path

    def revoke(self, token_id: str, expires_at: int) -> None:
        """Record ``token_id`` until ``expires_at`` (epoch seconds, the
        ``exp`` of its token) and write the record to the file.

        A write that fails is logged at WARNING; the id stays recorded in
        memory, and the next write that succeeds holds it.
        """
        with self._lock:
            revoked = self._loaded_locked()
            revoked[token_id] = expires_at
            self._drop_expired_locked(revoked)
            try:
                self._write_locked(revoked)
            except OSError as error:
                logger.warning(
                    "Local session revocation record %s could not be written "
                    "(%s); the ended session is kept in memory until the "
                    "backend restarts",
                    self._path,
                    error,
                )

    def is_revoked(self, token_id: str, now: Optional[float] = None) -> bool:
        """Whether ``token_id`` is recorded with an expiry after ``now``
        (epoch seconds; the record's clock when not given)."""
        current = self._clock() if now is None else now
        with self._lock:
            expires_at = self._loaded_locked().get(token_id)
        return expires_at is not None and expires_at > current

    def _loaded_locked(self) -> Dict[str, int]:
        """Lock-held: the record, read from the file at the first call."""
        if self._revoked is None:
            revoked = self._read_file()
            self._drop_expired_locked(revoked)
            self._revoked = revoked
        return self._revoked

    def _drop_expired_locked(self, revoked: Dict[str, int]) -> None:
        """Lock-held: drop each entry whose expiry is not after the record's
        clock. Its token is refused for its age from then on."""
        current = self._clock()
        for token_id in [
            token_id
            for token_id, expires_at in revoked.items()
            if expires_at <= current
        ]:
            del revoked[token_id]

    def _read_file(self) -> Dict[str, int]:
        """The entries of the record file. A missing file is an empty
        record; a file that does not open or does not parse is an empty
        record and one WARNING. An entry that is not
        ``"<id>": <integer expiry>`` is left out."""
        try:
            with open(self._path, "r", encoding="utf-8") as record_file:
                raw = json.load(record_file)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, RecursionError):
            logger.warning(
                "Local session revocation record %s could not be loaded; "
                "treating it as empty",
                self._path,
            )
            return {}

        entries = raw.get("revoked") if isinstance(raw, dict) else None
        if not isinstance(entries, dict):
            logger.warning(
                "Local session revocation record %s has an unexpected shape; "
                "treating it as empty",
                self._path,
            )
            return {}
        return {
            token_id: expires_at
            for token_id, expires_at in entries.items()
            if isinstance(token_id, str) and token_id and _is_expiry(expires_at)
        }

    def _write_locked(self, revoked: Dict[str, int]) -> None:
        """Lock-held: atomically replace the record file.

        The record is written to a temp file in the target directory with
        mode ``0600``, fsynced, then moved over the path with ``os.replace``:
        a reader sees either the old complete file or the new complete file.
        The directory is not created. Any failure leaves the existing file
        untouched and removes the temp file.
        """
        directory = os.path.dirname(self._path) or "."
        fd, temp_path = tempfile.mkstemp(
            dir=directory,
            prefix=".{}.".format(os.path.basename(self._path)),
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), RECORD_FILE_MODE)
                json.dump(
                    {"version": RECORD_VERSION, "revoked": revoked},
                    handle,
                    separators=(",", ":"),
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self._path)
        except Exception:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise


# Module-level default instance: the logout endpoint and the authorization
# dependency share one record over the on-device path.
_default_revocations = SessionRevocations()


def get_default_revocations() -> SessionRevocations:
    return _default_revocations
