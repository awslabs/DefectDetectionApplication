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

"""GPU_Power_Watch: the GPU's power status, and the Standstill
(rainier-vl-engine-support, design DD19).

A power transition of a Jetson's GPU can stand still: the GPU's
``power/runtime_status`` then reads ``suspending`` or ``resuming`` and stays
so, and everything that needs the GPU waits until the device is rebooted. A
restart of the backend does not end it. The spec calls that a Standstill.

:class:`GpuPowerWatch` runs one daemon thread on a station whose
``DDA_RAINIER_TARGET`` names a target. Once a second it reads the GPU's
``power/runtime_status``. Five reads in a row of a transition start a
Standstill, with the time of the first of them, and a read of anything else
ends it. The status surfaces of the LocalServer ask the watch, each through
a setter of its own, so no module imports this one when it is imported.

Where the status file is:

``arm64_jp6``
    In the GPU's device directory, which the watch finds as the
    Load_Watchdog finds it: the first entry of ``/sys/class/devfreq`` whose
    ``device/of_node/name`` is one of the Load_Watchdog's
    ``GPU_NODE_NAMES``. The same directory holds the Railgating switch,
    ``railgate_enable``, which the watch reads back every 20 s, because
    other programs of the host can write it.

``arm64_jp7``
    There the GPU is a PCI device of NVIDIA's driver ``nvidia``. The kernel
    lists the devices of a PCI driver as links in the driver's directory,
    each named by the device's PCI address, so the watch takes the first
    such link of ``/sys/bus/pci/drivers/nvidia`` whose device has the file.
    It names the driver and no address. That target has no Railgating
    switch: the watch reads none, and ``railgating`` stays ``unknown``.

What the watch reads are the status file and, on JetPack 6, the switch.
Reads of both need no root and came back at once in the device tests, on
JetPack 6 also during a Standstill. The watch never opens the GPU's ``load``
file, whose read waits for a transition to end, runs no program and calls
nothing of the GPU, so no read of it can wait for the GPU.

A file that cannot be read, a directory that is not found and a content
that is none of the kernel's words all give ``unknown``. ``unknown`` is no
Standstill.

Of the Load_Watchdog this module imports the two constants
``GPU_NODE_NAMES`` and ``GPU_POWER_TRANSITIONS`` and nothing else.
"""

import logging
import os
import re
import threading
import time
from typing import Any, Callable, Dict, Mapping, Optional

from dda_triton import model_status_records
from dda_triton.load_watchdog import GPU_NODE_NAMES, GPU_POWER_TRANSITIONS

logger = logging.getLogger(__name__)

TARGET_JP6 = "arm64_jp6"
TARGET_JP7 = "arm64_jp7"

#: What a reading holds where the file gave no word of its own.
UNKNOWN = "unknown"
#: The words that the kernel writes into ``power/runtime_status``.
RUNTIME_STATUS_WORDS = ("active", "suspended", "suspending", "resuming", "error", "unsupported")
#: What ``railgate_enable`` reads: Railgating off, and on.
RAILGATING_VALUES = ("0", "1")
#: The status of a model that a Standstill makes unusable, as the
#: Load_Watchdog and the feature-config list name it.
UNAVAILABLE = "UNAVAILABLE"

#: Seconds between two reads of the status.
POLL_INTERVAL_S = 1.0
#: So many reads in a row of a transition are a Standstill.
STANDSTILL_READS = 5
#: Seconds between two reads of the Railgating switch by the watch itself.
RAILGATING_INTERVAL_S = 20.0

THREAD_NAME = "gpu-power-watch"

#: The PCI driver of the JetPack 7 GPU.
PCI_DRIVER = "nvidia"
#: The name of a device's link in a PCI driver's directory: its address.
_PCI_ADDRESS = re.compile(r"^[0-9a-fA-F]{4,}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")


def _read_word(path: str) -> Optional[str]:
    """The content of a sysfs file without its line end and without the NUL
    that ends a device-tree string. None where the file cannot be read."""
    try:
        with open(path, "rb") as handle:
            return handle.read(64).decode("ascii", "replace").strip().strip("\x00").strip()
    except OSError:
        return None


def find_jp6_gpu_directory(sysfs: str = "/sys") -> Optional[str]:
    """The device directory of a JetPack 6 station's GPU, or None: the
    device of the first entry of ``class/devfreq``, in sorted order, whose
    device-tree node has one of the Load_Watchdog's ``GPU_NODE_NAMES``.

    It goes by ``of_node/name`` alone. ``find_gpu_load_node`` of the
    Load_Watchdog also reads the directory's ``load`` file once, and this
    function does not."""
    base = os.path.join(sysfs, "class", "devfreq")
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return None
    for entry in entries:
        device = os.path.join(base, entry, "device")
        if _read_word(os.path.join(device, "of_node", "name")) in GPU_NODE_NAMES:
            return os.path.realpath(device)
    return None


def find_jp7_gpu_directory(sysfs: str = "/sys") -> Optional[str]:
    """The device directory of a JetPack 7 station's GPU, or None: the
    first link of ``bus/pci/drivers/nvidia``, in sorted order, that has the
    name of a PCI address and whose device holds ``power/runtime_status``."""
    base = os.path.join(sysfs, "bus", "pci", "drivers", PCI_DRIVER)
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return None
    for entry in entries:
        device = os.path.join(base, entry)
        if _PCI_ADDRESS.match(entry) and os.path.isfile(
                os.path.join(device, "power", "runtime_status")):
            return os.path.realpath(device)
    return None


class GpuPowerWatch:
    """The GPU_Power_Watch of one station (DD19).

    ``target`` is what ``utils.text_generation_engines.rainier_target``
    gives: ``arm64_jp6`` or ``arm64_jp7``. ``sysfs`` and the two clocks are
    parameters for the tests."""

    def __init__(self, target: str, sysfs: str = "/sys",
                 wall: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        if target not in (TARGET_JP6, TARGET_JP7):
            raise ValueError("the GPU_Power_Watch has no target %r" % (target,))
        self.target = target
        self._sysfs = sysfs
        self._wall = wall
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._device: Optional[str] = None
        self._status = UNKNOWN
        self._railgating = UNKNOWN
        self._railgating_read_mono: Optional[float] = None
        #: The reads in a row of a transition, and when the first came.
        self._transition_reads = 0
        self._transition_wall: Optional[float] = None
        self._transition_mono: Optional[float] = None
        self._in_standstill = False
        self._status_unknown_logged = False
        self._switch_unknown_logged = False
        self._poll_failing = False

    # -- the thread ----------------------------------------------------------

    def start(self) -> "GpuPowerWatch":
        """Start the watch's thread, once. The thread makes the first read,
        so the caller does not wait for a file."""
        if self._thread is None:
            thread = threading.Thread(target=self._run, name=THREAD_NAME, daemon=True)
            self._thread = thread
            thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
                self._poll_failing = False
            except Exception:  # noqa: BLE001 - the next read runs in a second
                if not self._poll_failing:
                    logger.error("GPU_Power_Watch: a read raised; the watch reads again in "
                                 "%.0f s", POLL_INTERVAL_S, exc_info=True)
                self._poll_failing = True
            self._stop.wait(POLL_INTERVAL_S)

    # -- the reads -----------------------------------------------------------

    def _device_directory(self) -> Optional[str]:
        """The GPU's device directory. Searched for at each read until it is
        found, because the GPU's driver may not have made it yet."""
        device = self._device
        if device is None:
            find = find_jp6_gpu_directory if self.target == TARGET_JP6 else find_jp7_gpu_directory
            device = find(self._sysfs)
            if device is not None:
                self._device = device
                logger.info("GPU_Power_Watch: the GPU's power status is read from %s",
                            os.path.join(device, "power", "runtime_status"))
        return device

    def _read_status(self) -> str:
        device = self._device_directory()
        path = os.path.join(device, "power", "runtime_status") if device is not None else None
        word = _read_word(path) if path is not None else None
        if word in RUNTIME_STATUS_WORDS:
            return word
        if not self._status_unknown_logged:
            self._status_unknown_logged = True
            if path is None:
                why = "no GPU device was found in %s" % self._sysfs
            elif word is None:
                why = "%s cannot be read" % path
            else:
                why = "%s reads %r, which is no power status" % (path, word)
            logger.info("GPU_Power_Watch: %s. The GPU's power status is reported as %s, and no "
                        "Standstill is reported from it", why, UNKNOWN)
        return UNKNOWN

    def poll_once(self) -> Dict[str, Optional[str]]:
        """One read of the status, and of the Railgating switch where one is
        due. The thread calls it once a second. Returns :meth:`reading`."""
        status = self._read_status()
        wall, mono = self._wall(), self._monotonic()
        started = ended = None
        with self._lock:
            self._status = status
            if status in GPU_POWER_TRANSITIONS:
                if self._transition_reads == 0:
                    self._transition_wall, self._transition_mono = wall, mono
                self._transition_reads += 1
                if self._transition_reads >= STANDSTILL_READS and not self._in_standstill:
                    self._in_standstill = True
                    started = self._reason_locked(mono)
            else:
                if self._in_standstill:
                    ended = model_status_records.utc_iso(self._transition_wall)
                self._in_standstill = False
                self._transition_reads = 0
                self._transition_wall = self._transition_mono = None
            switch_due = self.target == TARGET_JP6 and (
                self._railgating_read_mono is None
                or mono - self._railgating_read_mono >= RAILGATING_INTERVAL_S)
        if started is not None:
            logger.warning("GPU_Power_Watch: a Standstill of the GPU's power management has "
                           "begun. %s", started)
        if ended is not None:
            logger.info("GPU_Power_Watch: the GPU's power status reads %s. The Standstill that "
                        "began at %s has ended", status, ended)
        if switch_due:
            self.read_railgating()
        return self.reading()

    def read_railgating(self) -> str:
        """The Railgating switch, read at this moment: ``0``, ``1`` or
        ``unknown``. The value becomes the last reading as well. It is for a
        caller that must not take the last reading, which can be 20 s old.

        On JetPack 7 there is no switch: nothing is read, and the answer is
        ``unknown``."""
        if self.target != TARGET_JP6:
            return UNKNOWN
        device = self._device_directory()
        path = os.path.join(device, "railgate_enable") if device is not None else None
        word = _read_word(path) if path is not None else None
        value = word if word in RAILGATING_VALUES else UNKNOWN
        mono = self._monotonic()
        with self._lock:
            self._railgating = value
            self._railgating_read_mono = mono
            first_unknown = value == UNKNOWN and not self._switch_unknown_logged
            if first_unknown:
                self._switch_unknown_logged = True
        if first_unknown:
            if path is None:
                why = "no GPU device was found in %s" % self._sysfs
            elif word is None:
                why = "%s cannot be read" % path
            else:
                why = "%s reads %r, which is neither 0 nor 1" % (path, word)
            logger.warning("GPU_Power_Watch: %s. Railgating is reported as %s", why, UNKNOWN)
        return value

    # -- what the surfaces ask -----------------------------------------------

    def reading(self) -> Dict[str, Optional[str]]:
        """The last reading: ``{runtime_status, standstill_since,
        railgating}``, which ``GET /system/gpu-power`` answers.
        ``standstill_since`` is None outside a Standstill."""
        with self._lock:
            since = self._transition_wall if self._in_standstill else None
            return {
                "runtime_status": self._status,
                "standstill_since": model_status_records.utc_iso(since)
                if since is not None else None,
                "railgating": self._railgating,
            }

    def standstill(self) -> Optional[Dict[str, str]]:
        """None outside a Standstill, and ``{"since", "runtimeStatus"}``
        during one: the key ``gpuStandstill`` of the shadow's document."""
        with self._lock:
            if not self._in_standstill:
                return None
            return {"since": model_status_records.utc_iso(self._transition_wall),
                    "runtimeStatus": self._status}

    def _reason_locked(self, mono: float) -> str:
        return (
            "The GPU's power status has read {status} for {seconds} s (since {since}). That is "
            "a power transition of the GPU that does not end, which a backend restart does not "
            "end: reboot the device.".format(
                status=self._status,
                seconds=max(0, int(mono - self._transition_mono)),
                since=model_status_records.utc_iso(self._transition_wall)))

    def reason(self) -> Optional[str]:
        """What an operator is told during a Standstill: the status, how
        long it has lasted, and that a reboot of the device ends it. None
        outside a Standstill."""
        mono = self._monotonic()
        with self._lock:
            return self._reason_locked(mono) if self._in_standstill else None

    @staticmethod
    def needs_gpu(record: Any) -> bool:
        """Whether a Triton model needs the GPU, by its
        Active_Provider_Record. The rule fails closed: false only for a
        record that reads ``gpuActive: false``. A model without a record,
        and a record without that key, need the GPU."""
        return not (isinstance(record, Mapping) and record.get("gpuActive") is False)

    def overlay_statuses(self, statuses: Mapping[str, Any],
                         records: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
        """``statuses`` (model -> Triton's status) as the status surfaces
        report them. Outside a Standstill that is ``statuses`` itself.
        During one it is a copy in which every model that needs the GPU
        (:meth:`needs_gpu`, by ``records``: model -> Active_Provider_Record)
        reads ``UNAVAILABLE``."""
        if self.standstill() is None:
            return statuses
        records = records or {}
        return {name: UNAVAILABLE if self.needs_gpu(records.get(name)) else status
                for name, status in statuses.items()}
