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

"""The GPU_Power_Watch against a fake sysfs (rainier-vl-engine-support,
design DD19).

``dda_triton.gpu_power_watch.GpuPowerWatch`` reads the GPU's
``power/runtime_status`` once a second and takes five reads in a row of
``suspending`` or ``resuming`` as a Standstill. On JetPack 6 it also reads
the Railgating switch.

No test reads this host's ``/sys``. A station is a directory of the test's
own, built as the kernel lays its sysfs out: for JetPack 6 an entry of
``class/devfreq`` whose ``device`` is a link to the GPU's platform device,
and for JetPack 7 a link in ``bus/pci/drivers/nvidia`` to a PCI device. The
PCI addresses are made up, and so are the names of the platform devices but
for the node names of the Load_Watchdog. The two clocks are the test's own,
and a test calls ``poll_once`` where the watch's thread would, so no test
waits for a second to pass.

The cases: the five reads; the kernel's status words; ``unknown``, for a
device that is not found, a file that cannot be read and a content that is
no status; how each target's device is found; ``read_railgating``, which
reads at once and becomes the last reading; ``needs_gpu``;
``overlay_statuses`` in a Standstill and out of one; the text of
``reason``; a ``load`` file that fails the test when it is opened; the
thread; and what the module imports.

Runs under ``--noconftest`` and needs pytest and Hypothesis.

**Validates: Requirements 11.3, 19.1, 19.6, 19.8, 19.9, 19.12, 19.13**

Run (finite, non-watch):

    PYTHONPATH=src/backend:test/backend-test python3 -m pytest \
        test/backend-test/rainier_runtime/test_gpu_power_watch.py \
        -q -p no:cacheprovider --noconftest
"""

import ast
import builtins
import datetime
import io
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from dda_triton import gpu_power_watch, load_watchdog
from dda_triton.gpu_power_watch import GpuPowerWatch
from utils.text_generation_engines import rainier_target

JP6 = "arm64_jp6"
JP7 = "arm64_jp7"
TARGETS = (JP6, JP7)
TRANSITIONS = ("suspending", "resuming")
KERNEL_WORDS = ("active", "suspended", "suspending", "resuming", "error", "unsupported")
LOGGER = "dda_triton.gpu_power_watch"
MODULE_SOURCE = gpu_power_watch.__file__
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(MODULE_SOURCE)))
#: The start of the test's wall clock, in seconds since the epoch.
EPOCH = 1000000000.0


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


class Sysfs:
    """A sysfs of the test's own, below one directory."""

    def __init__(self, directory):
        self.root = os.path.join(str(directory), "sys")
        os.makedirs(self.root)

    def add_devfreq_device(self, of_name, entry, status="active", railgate="0",
                           name_end="\x00"):
        """An entry of ``class/devfreq`` whose ``device`` is a link to a
        platform device, with the name of its device-tree node, a ``load``
        file, and the status and the switch where a content is given.
        Returns the device directory."""
        device = os.path.join(self.root, "devices", "platform", entry)
        write_text(os.path.join(device, "of_node", "name"), of_name + name_end)
        write_text(os.path.join(device, "load"), "0\n")
        if status is not None:
            write_text(os.path.join(device, "power", "runtime_status"), status + "\n")
        if railgate is not None:
            write_text(os.path.join(device, "railgate_enable"), railgate + "\n")
        devfreq = os.path.join(self.root, "class", "devfreq", entry)
        os.makedirs(devfreq)
        os.symlink(device, os.path.join(devfreq, "device"))
        return device

    def add_jp6_gpu(self, of_name="gpu", **how):
        return self.add_devfreq_device(of_name, "17000000." + of_name, **how)

    def pci_driver(self, driver="nvidia"):
        """The directory of a PCI driver, with the files and the link that
        the kernel puts there beside the links of the driver's devices."""
        directory = os.path.join(self.root, "bus", "pci", "drivers", driver)
        if not os.path.isdir(directory):
            for name in ("bind", "unbind", "new_id", "remove_id", "uevent"):
                write_text(os.path.join(directory, name), "")
            module = os.path.join(self.root, "module", driver)
            os.makedirs(os.path.join(module, "power"), exist_ok=True)
            os.symlink(module, os.path.join(directory, "module"))
        return directory

    def add_pci_device(self, address, driver="nvidia", status="active"):
        """A PCI device below a controller of the test's own, and its link
        in the directory of its driver. Returns the device directory."""
        device = os.path.join(self.root, "devices", "platform", "example.pcie",
                              "pci" + address.rsplit(":", 1)[0], address)
        os.makedirs(os.path.join(device, "power"))
        if status is not None:
            write_text(os.path.join(device, "power", "runtime_status"), status + "\n")
        os.symlink(device, os.path.join(self.pci_driver(driver), address))
        return device

    def add_gpu(self, target, **how):
        if target == JP6:
            return self.add_jp6_gpu(**how)
        return self.add_pci_device("0002:03:00.0", **how)


def set_status(device, status):
    write_text(os.path.join(device, "power", "runtime_status"), status + "\n")


def set_switch(device, value):
    write_text(os.path.join(device, "railgate_enable"), value + "\n")


class Clock:
    """The wall clock and the monotonic clock of a test. They give other
    figures, so a test sees which of the two a figure comes from, and
    ``wall_offset`` sets the wall clock alone."""

    def __init__(self):
        self.elapsed = 0.0
        self.wall_offset = 0.0

    def wall(self):
        return EPOCH + self.elapsed + self.wall_offset

    def monotonic(self):
        return 5000.0 + self.elapsed

    def advance(self, seconds=1.0):
        self.elapsed += seconds


class Station:
    """A sysfs with the GPU of one target, a watch on it, and the clocks."""

    def __init__(self, directory, target, **how):
        self.target = target
        self.sysfs = Sysfs(directory)
        self.device = self.sysfs.add_gpu(target, **how)
        self.clock = Clock()
        self.watch = GpuPowerWatch(target, sysfs=self.sysfs.root, wall=self.clock.wall,
                                   monotonic=self.clock.monotonic)

    def poll(self, status=None):
        """One read of the watch, a second after the one before."""
        if status is not None:
            set_status(self.device, status)
        self.clock.advance(1.0)
        return self.watch.poll_once()

    def polls(self, *statuses):
        for status in statuses:
            self.poll(status)

    def into_standstill(self, status="suspending"):
        self.polls(*[status] * 5)
        assert self.watch.standstill() is not None


def iso(epoch):
    """A time as the shadow's documents write it: UTC, whole seconds, Z."""
    moment = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture(params=TARGETS)
def station(request, tmp_path):
    return Station(tmp_path, request.param)


def watch_records(caplog, level):
    return [record for record in caplog.records
            if record.name == LOGGER and record.levelno == level]


# ---------------------------------------------------------------------------
# Five reads
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("word", TRANSITIONS)
def test_four_reads_of_a_transition_are_no_standstill_and_the_fifth_starts_one(station, word):
    station.poll("active")
    first = station.clock.wall() + 1.0
    for _ in range(4):
        reading = station.poll(word)
        assert station.watch.standstill() is None
        assert reading == {"runtime_status": word, "standstill_since": None,
                           "railgating": reading["railgating"]}
        assert station.watch.reason() is None
    reading = station.poll(word)
    # The time is the one of the first of the five reads, not of the fifth.
    assert station.clock.wall() == first + 4.0
    assert station.watch.standstill() == {"since": iso(first), "runtimeStatus": word}
    assert reading["runtime_status"] == word
    assert reading["standstill_since"] == iso(first)
    assert station.watch.reading() == reading


def test_a_standstill_lasts_while_the_status_is_a_transition(station):
    station.into_standstill("suspending")
    since = station.watch.standstill()["since"]
    for word in ("suspending", "resuming", "resuming", "suspending"):
        station.poll(word)
        assert station.watch.standstill() == {"since": since, "runtimeStatus": word}
        assert station.watch.reading()["standstill_since"] == since


def test_suspending_and_resuming_count_as_one_run(station):
    station.polls("suspending", "resuming", "suspending", "resuming")
    assert station.watch.standstill() is None
    station.poll("suspending")
    assert station.watch.standstill() is not None


@pytest.mark.parametrize("other", ["active", "suspended", "error", "unsupported"])
def test_a_read_of_another_status_ends_the_standstill_and_the_count_starts_anew(station, other):
    station.into_standstill()
    reading = station.poll(other)
    assert station.watch.standstill() is None
    assert reading["runtime_status"] == other
    assert reading["standstill_since"] is None
    assert station.watch.reason() is None
    first = station.clock.wall() + 1.0
    station.polls(*["resuming"] * 4)
    assert station.watch.standstill() is None
    station.poll("resuming")
    assert station.watch.standstill() == {"since": iso(first), "runtimeStatus": "resuming"}


@pytest.mark.parametrize("other", ["active", "suspended"])
def test_a_read_of_another_status_before_the_fifth_starts_the_count_anew(station, other):
    station.polls("suspending", "suspending", "suspending", "suspending", other,
                  "suspending", "suspending", "suspending", "suspending")
    assert station.watch.standstill() is None
    station.poll("suspending")
    assert station.watch.standstill() is not None


def test_a_status_that_cannot_be_read_ends_the_standstill(station):
    station.into_standstill()
    os.remove(os.path.join(station.device, "power", "runtime_status"))
    reading = station.poll()
    assert reading["runtime_status"] == "unknown"
    assert reading["standstill_since"] is None
    assert station.watch.standstill() is None
    station.polls(*["suspending"] * 4)
    assert station.watch.standstill() is None


def expected_standstills(words):
    """For each read of ``words``, whether a Standstill is reported after
    it: the read and the four before it are transitions."""
    run = 0
    answers = []
    for word in words:
        run = run + 1 if word in TRANSITIONS else 0
        answers.append(run >= 5)
    return answers


@settings(deadline=None)
@given(target=st.sampled_from(TARGETS),
       words=st.lists(st.sampled_from(KERNEL_WORDS + ("", "asleep")), min_size=1, max_size=40))
def test_property_a_standstill_is_reported_exactly_from_the_fifth_read_in_a_row(target, words):
    with tempfile.TemporaryDirectory() as directory:
        station = Station(directory, target)
        for word, expected in zip(words, expected_standstills(words)):
            reading = station.poll(word)
            standstill = station.watch.standstill()
            assert (standstill is not None) == expected, (words, word)
            assert (reading["standstill_since"] is not None) == expected
            assert (station.watch.reason() is not None) == expected
            assert reading["runtime_status"] == (word if word in KERNEL_WORDS else "unknown")
            if expected:
                assert standstill == {"since": reading["standstill_since"], "runtimeStatus": word}


def test_the_three_figures_of_the_rule():
    assert gpu_power_watch.POLL_INTERVAL_S == 1.0
    assert gpu_power_watch.STANDSTILL_READS == 5
    assert gpu_power_watch.RAILGATING_INTERVAL_S == 20.0


# ---------------------------------------------------------------------------
# The status words, and `unknown`
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("word", KERNEL_WORDS)
def test_each_of_the_kernels_status_words_is_reported_as_it_is_read(station, word):
    assert station.poll(word)["runtime_status"] == word


def test_the_kernels_words_are_the_words_of_the_module():
    assert gpu_power_watch.RUNTIME_STATUS_WORDS == KERNEL_WORDS
    assert set(load_watchdog.GPU_POWER_TRANSITIONS) == set(TRANSITIONS)
    assert set(TRANSITIONS) < set(gpu_power_watch.RUNTIME_STATUS_WORDS)


@pytest.mark.parametrize("content", ["", "\n", "asleep\n", "ACTIVE\n", "active suspended\n",
                                     "\x00\x00", "1\n"])
def test_a_content_that_is_no_status_word_gives_unknown(station, content):
    write_text(os.path.join(station.device, "power", "runtime_status"), content)
    station.clock.advance()
    assert station.watch.poll_once()["runtime_status"] == "unknown"
    assert station.watch.standstill() is None


def test_before_the_first_read_everything_is_unknown(station):
    assert station.watch.reading() == {"runtime_status": "unknown", "standstill_since": None,
                                       "railgating": "unknown"}
    assert station.watch.standstill() is None
    assert station.watch.reason() is None


@pytest.mark.parametrize("target", TARGETS)
def test_a_station_without_a_gpu_device_gives_unknown_and_no_standstill(tmp_path, target, caplog):
    sysfs = Sysfs(tmp_path)
    watch = GpuPowerWatch(target, sysfs=sysfs.root)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        for _ in range(7):
            assert watch.poll_once()["runtime_status"] == "unknown"
            assert watch.standstill() is None
    # Logged at INFO, once for the seven reads.
    assert len(watch_records(caplog, logging.INFO)) == 1
    assert "unknown" in watch_records(caplog, logging.INFO)[0].getMessage()
    assert not watch_records(caplog, logging.ERROR)


def test_a_status_file_that_cannot_be_read_gives_unknown_once_in_the_log(station, caplog):
    path = os.path.join(os.path.realpath(station.device), "power", "runtime_status")
    os.remove(path)
    os.mkdir(path)  # a read of it fails, as for a file without the right to read
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        for _ in range(7):
            assert station.poll()["runtime_status"] == "unknown"
            assert station.watch.standstill() is None
    messages = [r.getMessage() for r in watch_records(caplog, logging.INFO)]
    about_unknown = [m for m in messages if "unknown" in m]
    assert len(about_unknown) == 1, messages
    # On JetPack 6 the directory is found by the node's name, and the line
    # names the file. On JetPack 7 a device without the file is no device.
    assert (path in about_unknown[0]) == (station.target == JP6)


def test_seven_reads_of_a_file_that_is_gone_are_no_standstill(station):
    """`unknown` is no Standstill, however long it lasts."""
    os.remove(os.path.join(station.device, "power", "runtime_status"))
    for _ in range(7):
        station.poll()
    assert station.watch.standstill() is None


@pytest.mark.parametrize("target", TARGETS)
def test_a_device_that_appears_later_is_found_at_the_next_read(tmp_path, target):
    sysfs = Sysfs(tmp_path)
    watch = GpuPowerWatch(target, sysfs=sysfs.root)
    assert watch.poll_once()["runtime_status"] == "unknown"
    sysfs.add_gpu(target, status="suspended")
    assert watch.poll_once()["runtime_status"] == "suspended"


# ---------------------------------------------------------------------------
# Where each target's status is
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("of_name", load_watchdog.GPU_NODE_NAMES)
def test_jp6_takes_the_device_whose_node_has_one_of_the_load_watchdogs_names(tmp_path, of_name):
    sysfs = Sysfs(tmp_path)
    sysfs.add_devfreq_device("bus", "13e00000.host1x", status="suspending")
    sysfs.add_devfreq_device("vic", "15340000.vic", status="suspending")
    gpu = sysfs.add_jp6_gpu(of_name, status="suspended")
    assert gpu_power_watch.find_jp6_gpu_directory(sysfs.root) == os.path.realpath(gpu)
    watch = GpuPowerWatch(JP6, sysfs=sysfs.root)
    assert watch.poll_once()["runtime_status"] == "suspended"


@pytest.mark.parametrize("name_end", ["\x00", "\n", "", "\x00\n"])
def test_jp6_reads_the_node_name_with_and_without_its_end(tmp_path, name_end):
    sysfs = Sysfs(tmp_path)
    gpu = sysfs.add_jp6_gpu(name_end=name_end)
    assert gpu_power_watch.find_jp6_gpu_directory(sysfs.root) == os.path.realpath(gpu)


def test_jp6_takes_the_first_matching_entry_in_sorted_order(tmp_path):
    sysfs = Sysfs(tmp_path)
    sysfs.add_devfreq_device("gpu", "27000000.gpu", status="error")
    first = sysfs.add_devfreq_device("gpu", "17000000.gpu", status="active")
    assert gpu_power_watch.find_jp6_gpu_directory(sysfs.root) == os.path.realpath(first)


def test_jp6_finds_nothing_without_a_node_of_those_names(tmp_path):
    sysfs = Sysfs(tmp_path)
    assert gpu_power_watch.find_jp6_gpu_directory(sysfs.root) is None
    sysfs.add_devfreq_device("vic", "15340000.vic")
    sysfs.add_devfreq_device("gpus", "17000000.gpus")
    os.makedirs(os.path.join(sysfs.root, "class", "devfreq", "no-device"))
    assert gpu_power_watch.find_jp6_gpu_directory(sysfs.root) is None


@pytest.mark.parametrize("address", ["0002:03:00.0", "0000:00:1f.7", "0009:e1:00.0",
                                     "10000:e0:00.0", "ABCD:0A:1B.3"])
def test_jp7_takes_the_device_of_the_pci_driver_at_any_address(tmp_path, address):
    sysfs = Sysfs(tmp_path)
    sysfs.add_pci_device("0001:01:00.0", driver="r8169", status="suspending")
    gpu = sysfs.add_pci_device(address, status="suspended")
    assert gpu_power_watch.find_jp7_gpu_directory(sysfs.root) == os.path.realpath(gpu)
    watch = GpuPowerWatch(JP7, sysfs=sysfs.root)
    assert watch.poll_once()["runtime_status"] == "suspended"


def test_jp7_takes_no_other_entry_of_the_drivers_directory(tmp_path):
    """The kernel puts files and the link of the module there as well. The
    module's directory has a `power` directory in this sysfs, and a link of
    another name leads to a device with a status: neither is the GPU."""
    sysfs = Sysfs(tmp_path)
    driver = sysfs.pci_driver()
    assert sorted(os.listdir(driver)) == ["bind", "module", "new_id", "remove_id", "uevent",
                                          "unbind"]
    write_text(os.path.join(sysfs.root, "module", "nvidia", "power", "runtime_status"),
               "suspending\n")
    elsewhere = os.path.join(sysfs.root, "devices", "platform", "example.display")
    write_text(os.path.join(elsewhere, "power", "runtime_status"), "suspending\n")
    os.symlink(elsewhere, os.path.join(driver, "display"))
    os.symlink(elsewhere, os.path.join(driver, "0002:03:00"))
    os.symlink(elsewhere, os.path.join(driver, "0002:03:00.8"))
    assert gpu_power_watch.find_jp7_gpu_directory(sysfs.root) is None
    watch = GpuPowerWatch(JP7, sysfs=sysfs.root)
    assert watch.poll_once()["runtime_status"] == "unknown"


def test_jp7_takes_the_first_device_in_sorted_order_that_has_the_file(tmp_path):
    sysfs = Sysfs(tmp_path)
    sysfs.add_pci_device("0002:01:00.0", status=None)
    second = sysfs.add_pci_device("0002:03:00.0", status="active")
    sysfs.add_pci_device("0002:05:00.0", status="error")
    assert gpu_power_watch.find_jp7_gpu_directory(sysfs.root) == os.path.realpath(second)


def test_jp7_finds_nothing_without_the_driver_or_without_a_device_of_it(tmp_path):
    sysfs = Sysfs(tmp_path)
    assert gpu_power_watch.find_jp7_gpu_directory(sysfs.root) is None
    sysfs.add_pci_device("0002:03:00.0", driver="nouveau")
    assert gpu_power_watch.find_jp7_gpu_directory(sysfs.root) is None
    sysfs.pci_driver()
    assert gpu_power_watch.find_jp7_gpu_directory(sysfs.root) is None


def test_the_module_names_the_pci_driver_and_no_pci_address():
    assert gpu_power_watch.PCI_DRIVER == "nvidia"
    with open(MODULE_SOURCE, encoding="utf-8") as handle:
        source = handle.read()
    assert re.findall(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]", source) == []


def test_each_target_looks_at_its_own_place_alone(tmp_path):
    jp6_only = Sysfs(tmp_path / "jp6")
    jp6_only.add_jp6_gpu(status="suspended")
    jp7_only = Sysfs(tmp_path / "jp7")
    jp7_only.add_pci_device("0002:03:00.0", status="suspended")
    assert GpuPowerWatch(JP6, sysfs=jp6_only.root).poll_once()["runtime_status"] == "suspended"
    assert GpuPowerWatch(JP7, sysfs=jp6_only.root).poll_once()["runtime_status"] == "unknown"
    assert GpuPowerWatch(JP7, sysfs=jp7_only.root).poll_once()["runtime_status"] == "suspended"
    assert GpuPowerWatch(JP6, sysfs=jp7_only.root).poll_once()["runtime_status"] == "unknown"


def test_the_targets_are_those_of_the_probe():
    for target in TARGETS:
        assert rainier_target({"DDA_RAINIER_TARGET": target}) == target
    assert (gpu_power_watch.TARGET_JP6, gpu_power_watch.TARGET_JP7) == TARGETS


@pytest.mark.parametrize("target", [None, "", "arm64_jp5", "arm64_nvidia", "ARM64_JP6", 6])
def test_a_watch_of_no_target_is_not_made(target):
    with pytest.raises(ValueError):
        GpuPowerWatch(target)


# ---------------------------------------------------------------------------
# The Railgating switch
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["0", "1"])
def test_jp6_reads_the_switch_at_its_first_read(tmp_path, value):
    station = Station(tmp_path, JP6, railgate=value)
    assert station.poll()["railgating"] == value


def test_read_railgating_reads_at_once_and_becomes_the_last_reading(tmp_path):
    station = Station(tmp_path, JP6, railgate="0")
    assert station.poll()["railgating"] == "0"
    set_switch(station.device, "1")
    # No read of the watch's own since: the last reading is the old one.
    assert station.watch.reading()["railgating"] == "0"
    assert station.watch.read_railgating() == "1"
    assert station.watch.reading()["railgating"] == "1"
    set_switch(station.device, "0")
    assert station.watch.read_railgating() == "0"
    assert station.watch.reading()["railgating"] == "0"


def test_read_railgating_needs_no_read_of_the_watch_before_it(tmp_path):
    station = Station(tmp_path, JP6, railgate="1")
    assert station.watch.read_railgating() == "1"
    assert station.watch.reading() == {"runtime_status": "unknown", "standstill_since": None,
                                       "railgating": "1"}


def test_the_watch_reads_the_switch_back_every_20_s(tmp_path):
    station = Station(tmp_path, JP6, railgate="0")
    assert station.poll()["railgating"] == "0"      # the read at second 1
    set_switch(station.device, "1")
    for _ in range(19):                              # seconds 2 to 20
        assert station.poll()["railgating"] == "0"
    assert station.poll()["railgating"] == "1"      # second 21, 20 s after the first
    set_switch(station.device, "0")
    for _ in range(19):
        assert station.poll()["railgating"] == "1"
    assert station.poll()["railgating"] == "0"


def test_a_read_at_a_load_counts_for_the_20_s(tmp_path):
    station = Station(tmp_path, JP6, railgate="0")
    station.poll()
    for _ in range(10):
        station.poll()
    assert station.watch.read_railgating() == "0"    # 10 s after the watch's own
    set_switch(station.device, "1")
    for _ in range(19):
        assert station.poll()["railgating"] == "0"
    assert station.poll()["railgating"] == "1"


@pytest.mark.parametrize("content", [None, "", "2\n", "on\n", "01\n", "-1\n"])
def test_a_switch_that_cannot_be_read_gives_unknown_once_in_the_log(tmp_path, content, caplog):
    station = Station(tmp_path, JP6, railgate=None)
    if content is not None:
        write_text(os.path.join(station.device, "railgate_enable"), content)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert station.poll()["railgating"] == "unknown"
        for _ in range(3):
            assert station.watch.read_railgating() == "unknown"
        for _ in range(45):
            assert station.poll()["railgating"] == "unknown"
    warnings = watch_records(caplog, logging.WARNING)
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert "unknown" in warnings[0].getMessage()
    # The status is read all the same, and an unknown switch is no Standstill.
    assert station.watch.reading()["runtime_status"] == "active"
    assert station.watch.standstill() is None


def test_a_switch_that_can_be_read_again_is_reported(tmp_path):
    station = Station(tmp_path, JP6, railgate=None)
    assert station.watch.read_railgating() == "unknown"
    set_switch(station.device, "0")
    assert station.watch.read_railgating() == "0"


def test_jp7_reads_no_switch(tmp_path, caplog):
    station = Station(tmp_path, JP7)
    # A file of that name beside the status would be read by a watch that
    # took the JetPack 6 way here.
    set_switch(station.device, "1")
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        with OpenedPaths() as opened:
            for _ in range(45):
                assert station.poll()["railgating"] == "unknown"
            assert station.watch.read_railgating() == "unknown"
    assert opened.paths, "the spy saw no read"
    assert not [path for path in opened.paths if os.path.basename(path) == "railgate_enable"]
    assert not watch_records(caplog, logging.WARNING)
    assert station.watch.reading()["railgating"] == "unknown"


# ---------------------------------------------------------------------------
# needs_gpu, overlay_statuses, reason
# ---------------------------------------------------------------------------

def test_needs_gpu_is_false_only_for_a_record_that_reads_gpu_active_false(station):
    needs_gpu = station.watch.needs_gpu
    assert needs_gpu({"gpuActive": False}) is False
    assert needs_gpu({"gpuActive": False, "gpuRequested": True, "stages": []}) is False
    assert needs_gpu({"gpuActive": True}) is True
    assert needs_gpu(None) is True


@pytest.mark.parametrize("record", [{}, {"gpuRequested": False}, {"gpuActive": None},
                                    {"gpuActive": 0}, {"gpuActive": "false"}, {"gpuActive": ""},
                                    {"gpuactive": False}, [], "gpuActive: false", False, 0])
def test_needs_gpu_fails_closed(record):
    assert GpuPowerWatch.needs_gpu(record) is True


STATUSES = {"on-gpu": "READY", "on-cpu": "READY", "no-record": "READY", "loading": "LOADING",
            "no-key": "READY"}
RECORDS = {"on-gpu": {"gpuActive": True}, "on-cpu": {"gpuActive": False}, "no-record": None,
           "loading": {"gpuActive": True}, "no-key": {"gpuRequested": True}}


def test_overlay_statuses_out_of_a_standstill_returns_the_statuses_as_they_are(station):
    statuses = dict(STATUSES)
    station.polls("active", "suspending", "suspending", "suspending", "suspending")
    assert station.watch.overlay_statuses(statuses, RECORDS) is statuses
    assert statuses == STATUSES


def test_overlay_statuses_in_a_standstill_makes_each_model_that_needs_the_gpu_unavailable(
        station):
    statuses = dict(STATUSES)
    station.into_standstill()
    overlaid = station.watch.overlay_statuses(statuses, RECORDS)
    assert overlaid == {"on-gpu": "UNAVAILABLE", "on-cpu": "READY", "no-record": "UNAVAILABLE",
                        "loading": "UNAVAILABLE", "no-key": "UNAVAILABLE"}
    # A copy: what the Load_Watchdog decides from stays as Triton gave it.
    assert overlaid is not statuses
    assert statuses == STATUSES
    assert list(overlaid) == list(statuses)


@pytest.mark.parametrize("records", [None, {}])
def test_overlay_statuses_without_records_fails_closed(station, records):
    station.into_standstill()
    assert station.watch.overlay_statuses({"a": "READY", "b": "LOADING"}, records) == {
        "a": "UNAVAILABLE", "b": "UNAVAILABLE"}


def test_overlay_statuses_after_the_standstill_returns_the_statuses_as_they_are(station):
    statuses = dict(STATUSES)
    station.into_standstill()
    station.poll("active")
    assert station.watch.overlay_statuses(statuses, RECORDS) is statuses


def test_the_status_of_the_overlay_is_the_load_watchdogs():
    assert gpu_power_watch.UNAVAILABLE == load_watchdog.STATE_UNAVAILABLE == "UNAVAILABLE"


@pytest.mark.parametrize("word", TRANSITIONS)
def test_reason_names_the_status_how_long_and_the_reboot(station, word):
    station.poll("active")
    first = station.clock.wall() + 1.0
    station.polls(*[word] * 5)
    reason = station.watch.reason()
    assert reason == (
        "The GPU's power status has read %s for 4 s (since %s). That is a power transition of "
        "the GPU that does not end, which a backend restart does not end: reboot the device."
        % (word, iso(first)))
    # The time that it has lasted is read when the text is asked for.
    station.clock.advance(296.0)
    assert " for 300 s (since %s)" % iso(first) in station.watch.reason()
    station.polls(*[word] * 3)
    assert " for 303 s " in station.watch.reason()


def test_the_seconds_are_counted_on_the_monotonic_clock(station):
    """A wall clock that is set moves neither how long a Standstill has
    lasted nor the time at which it began."""
    station.into_standstill()
    since = station.watch.standstill()["since"]
    station.clock.wall_offset = -86400.0
    assert " for 4 s (since %s)" % since in station.watch.reason()
    station.poll("suspending")
    assert " for 5 s (since %s)" % since in station.watch.reason()
    assert station.watch.standstill()["since"] == since


def test_a_standstill_is_in_the_log_once_when_it_begins_and_once_when_it_ends(station, caplog):
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        station.polls(*["suspending"] * 9)
        begun = [r.getMessage() for r in watch_records(caplog, logging.WARNING)]
        assert len(begun) == 1, begun
        assert "Standstill" in begun[0] and "reboot the device" in begun[0]
        station.poll("active")
        ended = [r.getMessage() for r in watch_records(caplog, logging.INFO)
                 if "has ended" in r.getMessage()]
        assert len(ended) == 1, ended
        station.polls("active", "active")
    assert len(watch_records(caplog, logging.WARNING)) == 1


# ---------------------------------------------------------------------------
# What the watch does not open
# ---------------------------------------------------------------------------

class OpenedPaths:
    """Every path that is opened while the block runs, by ``open``,
    ``io.open`` or ``os.open``. A file named ``load`` fails the test at the
    moment at which it is opened."""

    def __init__(self):
        self.paths = []

    def _see(self, path):
        if isinstance(path, (str, bytes, os.PathLike)):
            path = os.fsdecode(path)
            self.paths.append(path)
            assert os.path.basename(path) != "load", "the watch opened %s" % path

    def __enter__(self):
        self._open, self._io_open, self._os_open = builtins.open, io.open, os.open

        def spy_open(path, *args, **kwargs):
            self._see(path)
            return self._open(path, *args, **kwargs)

        def spy_os_open(path, *args, **kwargs):
            self._see(path)
            return self._os_open(path, *args, **kwargs)

        builtins.open = io.open = spy_open
        os.open = spy_os_open
        return self

    def __exit__(self, *exc):
        builtins.open, io.open, os.open = self._open, self._io_open, self._os_open
        return False


def test_the_spy_fails_a_test_that_opens_a_load_file(tmp_path):
    path = os.path.join(str(tmp_path), "load")
    write_text(path, "0\n")
    with OpenedPaths():
        with pytest.raises(AssertionError):
            open(path, "rb")
        with pytest.raises(AssertionError):
            os.open(path, os.O_RDONLY)


def test_the_watch_never_opens_the_load_file(tmp_path):
    """Everything that the watch offers, through a Standstill and its end,
    on a JetPack 6 sysfs in which the GPU's directory holds a ``load`` file
    beside the status and the switch."""
    sysfs = Sysfs(tmp_path)
    sysfs.add_devfreq_device("vic", "15340000.vic")
    gpu = sysfs.add_jp6_gpu()
    assert os.path.isfile(os.path.join(gpu, "load"))
    clock = Clock()
    with OpenedPaths() as opened:
        assert gpu_power_watch.find_jp6_gpu_directory(sysfs.root) == os.path.realpath(gpu)
        watch = GpuPowerWatch(JP6, sysfs=sysfs.root, wall=clock.wall, monotonic=clock.monotonic)
        for word in ["active"] + ["suspending"] * 30 + ["resuming"] * 30 + ["active"] * 30:
            set_status(gpu, word)
            clock.advance()
            watch.poll_once()
            watch.reading()
            watch.standstill()
            watch.reason()
            watch.overlay_statuses(STATUSES, RECORDS)
        watch.read_railgating()
    names = {os.path.basename(path) for path in opened.paths}
    assert {"name", "runtime_status", "railgate_enable"} <= names
    assert "load" not in names


# ---------------------------------------------------------------------------
# The thread
# ---------------------------------------------------------------------------

def watch_threads():
    return [thread for thread in threading.enumerate()
            if thread.name == gpu_power_watch.THREAD_NAME]


def wait_for(condition, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


@pytest.mark.parametrize("target", TARGETS)
def test_start_runs_one_daemon_thread_that_reads_at_once(tmp_path, target):
    station = Station(tmp_path, target, status="suspended")
    assert not watch_threads()
    readers = []
    poll_once = station.watch.poll_once

    def seen_poll():
        readers.append(threading.current_thread().name)
        return poll_once()

    station.watch.poll_once = seen_poll
    try:
        assert station.watch.start() is station.watch
        assert wait_for(lambda: station.watch.reading()["runtime_status"] == "suspended")
        station.watch.start()
        threads = watch_threads()
        assert len(threads) == 1
        assert threads[0].daemon is True
        # The caller of start() reads no file: every read is the thread's.
        assert readers and set(readers) == {gpu_power_watch.THREAD_NAME}
    finally:
        station.watch.stop()
    assert wait_for(lambda: not watch_threads())


def test_a_read_that_raises_does_not_end_the_thread(tmp_path, caplog):
    station = Station(tmp_path, JP6, status="suspended")
    calls = []
    read_status = station.watch._read_status

    def failing_once():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the first read raises")
        return read_status()

    station.watch._read_status = failing_once
    original_interval = gpu_power_watch.POLL_INTERVAL_S
    gpu_power_watch.POLL_INTERVAL_S = 0.01
    try:
        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            station.watch.start()
            assert wait_for(lambda: station.watch.reading()["runtime_status"] == "suspended")
        assert len(watch_threads()) == 1
        assert len(watch_records(caplog, logging.ERROR)) == 1
    finally:
        gpu_power_watch.POLL_INTERVAL_S = original_interval
        station.watch.stop()
    assert wait_for(lambda: not watch_threads())


# ---------------------------------------------------------------------------
# What the module imports
# ---------------------------------------------------------------------------

def module_imports():
    """The module's import statements: the names of ``import``, and for
    ``from`` the module with the names that are taken from it."""
    with open(MODULE_SOURCE, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    plain, taken = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            plain.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a relative import"
            taken.setdefault(node.module, set()).update(alias.name for alias in node.names)
    return plain, taken


def test_the_module_takes_two_constants_of_the_load_watchdog_and_nothing_else_of_it():
    plain, taken = module_imports()
    assert taken["dda_triton.load_watchdog"] == {"GPU_NODE_NAMES", "GPU_POWER_TRANSITIONS"}
    assert "load_watchdog" not in taken.get("dda_triton", set())
    assert not [name for name in plain if "load_watchdog" in name]
    assert gpu_power_watch.GPU_NODE_NAMES is load_watchdog.GPU_NODE_NAMES
    assert gpu_power_watch.GPU_POWER_TRANSITIONS is load_watchdog.GPU_POWER_TRANSITIONS
    with open(MODULE_SOURCE, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "load_watchdog" not in names


def test_the_module_imports_nothing_that_runs_a_program_or_reaches_the_gpu():
    """The whole list. A module that started a program (``tegrastats``) or
    called into the GPU would import something else."""
    plain, taken = module_imports()
    assert plain == {"logging", "os", "re", "threading", "time"}
    assert taken == {
        "typing": {"Any", "Callable", "Dict", "Mapping", "Optional"},
        "dda_triton": {"model_status_records"},
        "dda_triton.load_watchdog": {"GPU_NODE_NAMES", "GPU_POWER_TRANSITIONS"},
    }
    with open(MODULE_SOURCE, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not attributes & {"system", "popen", "spawnv", "execv", "fork", "posix_spawn"}


def test_the_load_watchdog_does_not_import_the_watch():
    """In an interpreter of its own: the Load_Watchdog, whose constants the
    watch imports, does not import the watch, so the two make no cycle, and
    the watch can be imported first."""
    code = (
        "import sys\n"
        "import dda_triton.load_watchdog\n"
        "assert 'dda_triton.gpu_power_watch' not in sys.modules\n"
        "import dda_triton.gpu_power_watch\n"
    )
    # Where the conftest of the test tree is loaded, it has set PYTHONHOME for
    # Triton, and no interpreter starts with that value.
    environment = {name: value for name, value in os.environ.items() if name != "PYTHONHOME"}
    for program in (code, "import dda_triton.gpu_power_watch\nimport dda_triton.load_watchdog\n"):
        result = subprocess.run(
            [sys.executable, "-B", "-c", program], cwd=BACKEND_DIR, env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=120, check=False)
        assert result.returncode == 0, result.stderr.decode("utf-8", "replace")


def test_the_times_have_the_form_of_the_shadows_documents(station):
    station.into_standstill()
    since = station.watch.standstill()["since"]
    assert since == station.watch.reading()["standstill_since"]
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", since)
    assert since == iso(EPOCH + 1.0) == load_watchdog.iso(EPOCH + 1.0)
    assert load_watchdog.parse_iso(since) == EPOCH + 1.0
