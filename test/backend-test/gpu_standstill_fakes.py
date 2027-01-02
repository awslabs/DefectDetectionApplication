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
"""A stand-in for the GPU_Power_Watch behind the surfaces that show a
Standstill (rainier-vl-engine-support, design DD19).

A Standstill is a power transition of the GPU that does not end. The
GPU_Power_Watch (``dda_triton/gpu_power_watch.py``) reports it, and each
surface of the LocalServer that shows it reaches the watch through a setter
of its own. The tests of those surfaces install :class:`FakeWatch`, whose
Standstill is what a test sets, so that no test has to bring about five
reads of a status file.

Honesty guard: which model needs the GPU, and the overlay of the statuses,
are the real watch's own functions, so the rule is not written a second
time here. The text of a Standstill is the stand-in's own: a surface passes
the watch's text on, and the words of the real text are held by the tests
of the watch. :class:`RealWatch` is the real watch over a sysfs of the
test's own, for the cases that run a surface against it.

Imports the watch's module and the standard library, so it can be imported
wherever ``src/backend`` is on the path, with or without the conftests.
"""
import os

from dda_triton.gpu_power_watch import GpuPowerWatch


class FakeWatch:
    """Stands in for the GPU_Power_Watch.

    ``standstill`` is None, for a watch that reports no Standstill, or the
    ``{"since", "runtimeStatus"}`` that the watch reports during one. A test
    begins and ends a Standstill by setting ``current``.
    """

    needs_gpu = staticmethod(GpuPowerWatch.needs_gpu)
    overlay_statuses = GpuPowerWatch.overlay_statuses

    def __init__(self, standstill=None):
        self.current = standstill

    def standstill(self):
        return dict(self.current) if self.current is not None else None

    def reason(self):
        """What an operator is told during a Standstill, and None outside
        one, as the watch answers."""
        if self.current is None:
            return None
        return ("the stand-in's text for a GPU power status of {runtimeStatus} "
                "since {since}".format(**self.current))


class RealWatch:
    """The real GPU_Power_Watch of a JetPack 6 station, over a sysfs of the
    test's own below ``directory`` and on clocks of its own, which only a
    read moves. ``watch`` is the watch. It has read ``active`` once. No
    thread is started, and this host's ``/sys`` is not read."""

    #: The start of the wall clock, in seconds since the epoch.
    EPOCH = 1_790_000_000.0

    def __init__(self, directory):
        sysfs = os.path.join(str(directory), "sys")
        self._device = os.path.join(sysfs, "devices", "platform", "17000000.gpu")
        os.makedirs(os.path.join(self._device, "of_node"))
        os.makedirs(os.path.join(self._device, "power"))
        self._write(os.path.join("of_node", "name"), "gpu\x00")
        self._write("railgate_enable", "0\n")
        devfreq = os.path.join(sysfs, "class", "devfreq", "17000000.gpu")
        os.makedirs(devfreq)
        os.symlink(self._device, os.path.join(devfreq, "device"))
        self._elapsed = 0.0
        self.watch = GpuPowerWatch(
            "arm64_jp6", sysfs=sysfs, wall=lambda: self.EPOCH + self._elapsed,
            monotonic=lambda: 5000.0 + self._elapsed)
        self.read("active")

    def _write(self, name, text):
        with open(os.path.join(self._device, name), "w", encoding="ascii") as handle:
            handle.write(text)

    def read(self, status):
        """The GPU's power status becomes ``status``, and the watch reads it
        once, a second after its read before."""
        self._write(os.path.join("power", "runtime_status"), status + "\n")
        self._elapsed += 1.0
        self.watch.poll_once()

    def begin(self, status="suspending"):
        """Five reads of a transition: a Standstill."""
        for _ in range(5):
            self.read(status)
        assert self.watch.standstill() is not None

    def end(self):
        """One read of ``active``: the Standstill has ended."""
        self.read("active")
        assert self.watch.standstill() is None
