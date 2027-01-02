# Copyright 2027 Amazon Web Services, Inc.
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

"""The route of the GPU's power status (rainier-vl-engine-support, design
DD19).

``GET /system/gpu-power`` answers the last reading of the GPU_Power_Watch,
``{"runtime_status", "standstill_since", "railgating"}``:

``runtime_status``
    What the GPU's ``power/runtime_status`` read last, or ``unknown``.

``standstill_since``
    Null outside a Standstill. During one, the time in UTC of the first of
    the reads that make it. A Standstill is a power transition of the GPU
    that does not end, and a reboot of the device ends it.

``railgating``
    What the Railgating switch of a JetPack 6 station read last, ``0`` or
    ``1``, or ``unknown``. A JetPack 7 station has no switch, and the answer
    there is ``unknown``.

The router comes from ``get_api_router()``, as every other device router
does, and the path carries no ``/api`` prefix.

``app.py`` imports this module and registers the router only on a station
whose recipe names a Rainier-VL target, so every other station answers 404
on the path. It installs the started watch through :func:`set_watch`. Until
then, and on a station whose watch did not start, the route answers
``unknown`` for the status and for the switch and null for the time.

This module imports nothing of the watch when it is imported: the watch
arrives as an object. The handler is a plain function, which FastAPI runs on
its thread pool. It reads no file: the watch's thread does the reading, and
the handler answers what that thread read last.
"""

from typing import Any, Dict, Optional

from endpoints.route.access_log_router import get_api_router

#: What a reading holds where there is no value. It is a literal, because
#: this module imports nothing of the watch when it is imported. A test
#: holds it equal to the watch's word.
UNKNOWN = "unknown"

_watch: Optional[Any] = None


def set_watch(watch: Optional[Any]) -> None:
    """Install the GPU_Power_Watch whose reading the route answers
    (``app.py`` calls this with the started watch; ``None`` uninstalls
    it)."""
    global _watch
    _watch = watch


router = get_api_router()


@router.get("/system/gpu-power")
def get_gpu_power() -> Dict[str, Optional[str]]:
    """The GPU's power status: ``{"runtime_status", "standstill_since",
    "railgating"}``, the last reading of the installed watch. Without an
    installed watch the status and the switch are ``unknown`` and the time
    is null."""
    watch = _watch
    if watch is None:
        return {"runtime_status": UNKNOWN, "standstill_since": None,
                "railgating": UNKNOWN}
    return watch.reading()
