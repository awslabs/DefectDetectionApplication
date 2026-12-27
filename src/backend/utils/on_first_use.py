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
import threading


class OnFirstUse:
    """Stands where an object stood that is now made at its first use.

    ``factory`` is called once, at the first read of a public attribute,
    and every read of a public attribute is handed on to the object it
    returned. A name that starts with an underscore is never handed on.
    """

    def __init__(self, factory):
        self._factory = factory
        self._lock = threading.Lock()
        self._made = False
        self._object = None

    def _get(self):
        if not self._made:
            with self._lock:
                if not self._made:
                    self._object = self._factory()
                    self._made = True
        return self._object

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._get(), name)
