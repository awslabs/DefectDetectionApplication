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
"""The device's trigger switch for deployed workflows (``trigger_switch``).

(a) ``TriggerSwitch`` on a real sqlite database: rows in ``device_settings``,
    persistence across instances (a LocalServer restart), idempotence, the
    fail-open read and the failed write;
(b) ``WorkflowActivationCore``: a switched-off workflow discards its
    firings, and an activation queued before the switch-off (or before
    ``WorkflowDisabled``) is discarded when it reaches the dispatcher;
(c) ``TriggerSubscriptionManager``: the switch is read before the first
    group starts and follows the workflow id to a new version;
(d) the API: the additive ``triggerSwitch`` field and the
    ``triggers/disable`` / ``triggers/enable`` routes.
"""
import copy
import logging
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from workflow_engine_test_utils import (
    DEVICE_ARCH,
    VALID_COMPILED,
    make_session_factory,
    write_artifact_set,
)

import stream_ingest.models  # noqa: F401 - registers device_settings on Base
from stream_ingest.models import DeviceSetting
from stream_ingest.settings import DeviceSettings, default_limits
from utils.auth import AuthDecision, authorize_request
from workflow_engine import api as workflow_engine_api
from workflow_engine import runtime
from workflow_engine.config_overrides import DISABLED_KEY, WorkflowOverridesConfig
from workflow_engine.models import WorkflowRegistration
from workflow_engine.trigger_runtime import (
    HEALTH_SUBSCRIBED,
    RunActivation,
    TriggerPolicy,
    TriggerSubscriptionManager,
    WorkflowActivationCore,
)
from workflow_engine.trigger_switch import (
    KEY_PREFIX,
    SwitchedOff,
    TriggerSwitch,
    TriggerSwitchUnavailable,
)

LOGGER = "workflow_engine.trigger_runtime"
SWITCH_LOGGER = "workflow_engine.trigger_switch"
WF_A = "wf-a"
WF_B = "wf-b"
NODE = "trig1"
CONTEXT = {"topic": "factory/line1/start", "payload": "1", "qos": 0, "timestamp": 1.0}
NOW_S = 1_790_000_000.0


def rows(session_factory):
    with session_factory() as db:
        return {row.key: row.value for row in db.query(DeviceSetting).all()}


def make_switch(session_factory, clock=lambda: NOW_S):
    return TriggerSwitch(session_factory=session_factory, clock=clock)


def wait_for(predicate, timeout=5.0, interval=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def messages(caplog, needle):
    return [r.getMessage() for r in caplog.records if needle in r.getMessage()]


def make_overrides_config(disabled):
    config = WorkflowOverridesConfig(
        read_config=lambda: {"ComponentName": "LocalServer", DISABLED_KEY: disabled}
    )
    config.refresh()
    return config


# ---------------------------------------------------------------------------
# (a) TriggerSwitch
# ---------------------------------------------------------------------------
class TestTriggerSwitchStore:
    def test_an_empty_database_has_every_workflow_on(self):
        switch = make_switch(make_session_factory())
        assert switch.loaded is False
        assert switch.ensure_loaded() is True and switch.loaded is True
        assert switch.is_off(WF_A) is False
        assert switch.state(WF_A) is None
        assert switch.is_off(None) is False and switch.state(None) is None

    def test_switch_off_writes_one_row_and_survives_a_restart(self):
        session_factory = make_session_factory()
        switch = make_switch(session_factory)
        state = switch.set_enabled(WF_A, False, actor="op1@example.com")
        assert state == SwitchedOff(int(NOW_S * 1000), "op1@example.com")
        assert switch.is_off(WF_A) and not switch.is_off(WF_B)
        assert rows(session_factory) == {
            KEY_PREFIX + WF_A: {"disabledAt": int(NOW_S * 1000),
                                "disabledBy": "op1@example.com"},
        }
        # A new process reads the switch-off back.
        restarted = make_switch(session_factory)
        assert restarted.ensure_loaded() is True
        assert restarted.state(WF_A) == state

    def test_switching_off_twice_keeps_the_first_time_and_actor(self):
        session_factory = make_session_factory()
        first = make_switch(session_factory, clock=lambda: NOW_S).set_enabled(
            WF_A, False, actor="op1")
        switch = make_switch(session_factory, clock=lambda: NOW_S + 60)
        assert switch.set_enabled(WF_A, False, actor="op2") == first
        assert rows(session_factory)[KEY_PREFIX + WF_A]["disabledBy"] == "op1"

    def test_switch_on_deletes_the_row(self):
        session_factory = make_session_factory()
        switch = make_switch(session_factory)
        switch.set_enabled(WF_A, False)
        switch.set_enabled(WF_B, False)
        assert switch.set_enabled(WF_A, True) is None
        assert switch.is_off(WF_A) is False and switch.is_off(WF_B) is True
        assert list(rows(session_factory)) == [KEY_PREFIX + WF_B]
        # On while on changes nothing.
        assert switch.set_enabled(WF_A, True) is None
        assert list(rows(session_factory)) == [KEY_PREFIX + WF_B]

    def test_open_access_records_no_actor(self):
        switch = make_switch(make_session_factory())
        assert switch.set_enabled(WF_A, False) == SwitchedOff(int(NOW_S * 1000), None)

    def test_other_settings_are_ignored_and_any_switch_row_means_off(self):
        session_factory = make_session_factory()
        with session_factory() as db:
            db.add(DeviceSetting(key="streamIngest.maxSessions", value=6, updated_at=1))
            db.add(DeviceSetting(key="WORKFLOWTRIGGERS.DISABLED.wf-x", value={}, updated_at=1))
            db.add(DeviceSetting(key=KEY_PREFIX, value={}, updated_at=1))
            db.add(DeviceSetting(key=KEY_PREFIX + "wf-odd", value="garbage", updated_at=1))
            db.add(DeviceSetting(key=KEY_PREFIX + "wf-50%_off", value={"disabledAt": True},
                                 updated_at=1))
            db.commit()
        switch = make_switch(session_factory)
        assert switch.ensure_loaded() is True
        assert switch.state("wf-odd") == SwitchedOff(None, None)
        assert switch.state("wf-50%_off") == SwitchedOff(None, None)
        assert switch.is_off("wf-x") is False
        assert switch.is_off("") is False

    def test_the_stream_limits_are_unaffected_by_switch_rows(self):
        session_factory = make_session_factory()
        make_switch(session_factory).set_enabled(WF_A, False)
        assert DeviceSettings(session_factory=session_factory).limits() == default_limits()

    def test_a_failed_read_keeps_every_workflow_on_and_is_retried(self, caplog):
        session_factory = make_session_factory()
        make_switch(session_factory).set_enabled(WF_A, False)
        healthy = {"value": False}

        def flaky():
            if not healthy["value"]:
                raise OSError("database is locked")
            return session_factory()

        switch = make_switch(flaky)
        with caplog.at_level(logging.WARNING, logger=SWITCH_LOGGER):
            assert switch.ensure_loaded() is False
            assert switch.ensure_loaded() is False
        assert len(messages(caplog, "could not be read")) == 1  # once per minute
        assert switch.is_off(WF_A) is False
        with pytest.raises(TriggerSwitchUnavailable, match="could not be read"):
            switch.set_enabled(WF_B, False)
        healthy["value"] = True
        assert switch.ensure_loaded() is True
        assert switch.is_off(WF_A) is True

    def test_a_change_before_the_first_read_reads_the_rows_first(self):
        session_factory = make_session_factory()
        make_switch(session_factory).set_enabled(WF_A, False)
        switch = make_switch(session_factory)
        switch.set_enabled(WF_B, False)
        assert switch.loaded and switch.is_off(WF_A) and switch.is_off(WF_B)

    def test_a_failed_write_leaves_the_switch_unchanged(self):
        session_factory = make_session_factory()
        switch = make_switch(session_factory)
        switch.ensure_loaded()
        with patch.object(TriggerSwitch, "_write_row", side_effect=OSError("disk full")):
            with pytest.raises(TriggerSwitchUnavailable, match="could not be switched off"):
                switch.set_enabled(WF_A, False)
        assert switch.is_off(WF_A) is False and rows(session_factory) == {}
        switch.set_enabled(WF_A, False)
        with patch.object(TriggerSwitch, "_delete_row", side_effect=OSError("disk full")):
            with pytest.raises(TriggerSwitchUnavailable, match="could not be switched on"):
                switch.set_enabled(WF_A, True)
        assert switch.is_off(WF_A) is True

    def test_a_workflow_id_is_required(self):
        switch = make_switch(make_session_factory())
        for workflow_id in ("", None):
            with pytest.raises(ValueError):
                switch.set_enabled(workflow_id, False)


# ---------------------------------------------------------------------------
# (b) WorkflowActivationCore
# ---------------------------------------------------------------------------
class FakeSwitch:
    """``is_off`` / ``state`` over a set of switched-off workflow ids."""

    def __init__(self, off=()):
        self.off = set(off)

    def is_off(self, workflow_id):
        return workflow_id in self.off

    def state(self, workflow_id):
        return SwitchedOff(1_790_000_000_000, "op1") if workflow_id in self.off else None


class BlockingStarter:
    """A run_starter whose runs block until released."""

    def __init__(self):
        self.started = []
        self.release = threading.Event()

    def __call__(self, activation):
        self.started.append(activation)
        self.release.wait(5)


class ManualTimer:
    def __init__(self, interval, function):
        self.function = function
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True

    def expire(self):
        if not self.cancelled:
            self.function()


class ManualTimerFactory:
    def __init__(self):
        self.timers = []

    def __call__(self, interval, function):
        timer = ManualTimer(interval, function)
        self.timers.append(timer)
        return timer


@pytest.fixture
def cores():
    built = []

    def build(**kwargs):
        kwargs.setdefault("policies", [TriggerPolicy(trigger_node_id=NODE, queue_depth=10)])
        kwargs.setdefault("workflow_id", WF_A)
        kwargs.setdefault("dispatch_poll_timeout", 0.01)
        core = WorkflowActivationCore("reg-1", **kwargs)
        built.append(core)
        return core

    yield build
    for core in built:
        core.stop(timeout=1.0)


class TestCoreSwitchedOff:
    def test_a_switched_off_workflow_discards_its_firings_at_info(self, cores, caplog):
        core = cores(run_starter=lambda activation: None, trigger_switch=FakeSwitch({WF_A}))
        assert core.is_switched_off() is True and core.is_disabled() is False
        with caplog.at_level(logging.INFO, logger=LOGGER):
            assert core.fire(NODE, CONTEXT) is False
        assert len(core.queue) == 0
        [line] = messages(caplog, "firing discarded")
        assert line == ("Trigger 'trig1' firing discarded: workflow wf-a (registration "
                        "reg-1) has its triggers switched off on this device")
        assert caplog.records[-1].levelno == logging.INFO

    def test_another_workflows_switch_off_and_no_switch_fire_normally(self, cores):
        assert cores(run_starter=lambda a: None, trigger_switch=FakeSwitch({WF_B})).fire(
            NODE, CONTEXT) is True
        assert cores(run_starter=lambda a: None).fire(NODE, CONTEXT) is True
        assert cores(run_starter=lambda a: None, trigger_switch=FakeSwitch({WF_A}),
                     workflow_id=None).fire(NODE, CONTEXT) is True

    def test_the_configuration_is_checked_first(self, cores, caplog):
        core = cores(run_starter=lambda a: None, trigger_switch=FakeSwitch({WF_A}),
                     overrides_config=make_overrides_config({WF_A: "true"}))
        with caplog.at_level(logging.INFO, logger=LOGGER):
            assert core.fire(NODE, CONTEXT) is False
        assert len(messages(caplog, "disabled by the WorkflowDisabled configuration")) == 1
        assert messages(caplog, "switched off on this device") == []

    def test_a_quiesced_core_discards_on_the_closed_gate_first(self, cores, caplog):
        core = cores(run_starter=lambda a: None, trigger_switch=FakeSwitch({WF_A}))
        core.quiesce()
        with caplog.at_level(logging.INFO, logger=LOGGER):
            assert core.fire(NODE, CONTEXT) is False
        assert len(messages(caplog, "gate closed")) == 1
        assert messages(caplog, "switched off") == []

    def test_a_failing_switch_counts_as_on(self, cores, caplog):
        class Broken:
            def is_off(self, workflow_id):
                raise RuntimeError("boom")

            def state(self, workflow_id):
                raise RuntimeError("boom")

        core = cores(run_starter=lambda a: None, trigger_switch=Broken())
        with caplog.at_level(logging.ERROR, logger=LOGGER):
            assert core.fire(NODE, CONTEXT) is True
            assert core.trigger_switch_status()["enabled"] is True
        assert messages(caplog, "Trigger switch check failed for workflow wf-a")

    @pytest.mark.parametrize("source", ["switch", "configuration"])
    def test_an_activation_queued_before_the_switch_off_starts_no_run(
            self, cores, caplog, source):
        """The run in flight finishes; the queued activation is discarded."""
        switch = FakeSwitch()
        disabled = {}
        config = WorkflowOverridesConfig(
            read_config=lambda: {"ComponentName": "LocalServer", DISABLED_KEY: dict(disabled)})
        config.refresh()
        starter = BlockingStarter()
        core = cores(run_starter=starter, trigger_switch=switch, overrides_config=config)
        core.start()
        assert core.fire(NODE, dict(CONTEXT, payload="first")) is True
        assert wait_for(lambda: len(starter.started) == 1)
        assert core.fire(NODE, dict(CONTEXT, payload="second")) is True
        assert core.queue.pending_count(NODE) == 1
        if source == "switch":
            switch.off.add(WF_A)
            reason = "has its triggers switched off on this device"
        else:
            disabled[WF_A] = "true"
            config.refresh()
            reason = "is disabled by the WorkflowDisabled configuration"
        with caplog.at_level(logging.INFO, logger=LOGGER):
            starter.release.set()
            assert wait_for(lambda: len(core.queue) == 0)
            assert wait_for(lambda: messages(caplog, "Queued activation"))
        assert [a.context["payload"] for a in starter.started] == ["first"]
        assert messages(caplog, "Queued activation") == [
            "Queued activation of trigger 'trig1' discarded: workflow wf-a "
            "(registration reg-1) " + reason]

    def test_a_debounced_firing_that_expires_after_the_switch_off_starts_no_run(
            self, cores, caplog):
        switch = FakeSwitch()
        started = []
        timers = ManualTimerFactory()
        core = cores(
            policies=[TriggerPolicy(trigger_node_id=NODE, concurrency_policy="debounce")],
            run_starter=started.append, trigger_switch=switch, timer_factory=timers)
        core.start()
        assert core.fire(NODE, CONTEXT) is True
        switch.off.add(WF_A)
        with caplog.at_level(logging.INFO, logger=LOGGER):
            timers.timers[-1].expire()
            assert wait_for(lambda: messages(caplog, "Queued activation"))
        assert started == []

    def test_switched_back_on_the_next_firing_runs(self, cores):
        switch = FakeSwitch({WF_A})
        started = []
        core = cores(run_starter=started.append, trigger_switch=switch)
        core.start()
        assert core.fire(NODE, CONTEXT) is False
        switch.off.clear()
        assert core.fire(NODE, dict(CONTEXT, payload="after")) is True
        assert wait_for(lambda: len(started) == 1)
        assert started[0].context["payload"] == "after"

    def test_a_direct_dispatch_still_reaches_the_run_starter(self, cores):
        started = []
        core = cores(run_starter=started.append, trigger_switch=FakeSwitch())
        activation = RunActivation(NODE, NODE, 100, 0, dict(CONTEXT))
        core.dispatcher.run_activation(activation)
        assert started == [activation]

    def test_the_status_document(self, cores):
        on = cores(run_starter=lambda a: None, trigger_switch=FakeSwitch())
        assert on.trigger_switch_status() == {
            "workflowId": WF_A, "enabled": True, "disabledAt": None,
            "disabledBy": None, "configurationDisabled": False}
        off = cores(run_starter=lambda a: None, trigger_switch=FakeSwitch({WF_A}),
                    overrides_config=make_overrides_config({"*": "true"}))
        assert off.trigger_switch_status() == {
            "workflowId": WF_A, "enabled": False, "disabledAt": 1_790_000_000_000,
            "disabledBy": "op1", "configurationDisabled": True}
        assert cores(run_starter=lambda a: None).trigger_switch_status()["enabled"] is True


# ---------------------------------------------------------------------------
# (c) TriggerSubscriptionManager
# ---------------------------------------------------------------------------
def trigger_compiled(workflow_id=WF_A, version="3"):
    document = copy.deepcopy(VALID_COMPILED)
    document.update({"workflowId": workflow_id, "workflowVersion": version})
    document["executorBindings"] = [{
        "nodeId": NODE,
        "binding": "mqtt_subscribe",
        "parameters": {"topic": "factory/line1/start", "qos": 1, "greengrass": True,
                       "concurrency_policy": "queue", "queue_depth": 10,
                       "retry_limit": 0, "priority": 100},
        "upstreamNodeIds": [],
        "downstreamNodeIds": [],
        "activates": ["input1"],
    }]
    return document


def add_registration(session_factory, root, workflow_id=WF_A, version="3",
                     compiled=None, status="registered"):
    artifact_path = write_artifact_set(
        root, workflow_id=workflow_id, version=version,
        compiled=trigger_compiled(workflow_id, version) if compiled is None else compiled)
    registration_id = "{0}:{1}".format(workflow_id, version)
    with session_factory() as db:
        db.add(WorkflowRegistration(
            id=registration_id, workflow_id=workflow_id, version=version,
            arch=DEVICE_ARCH, artifact_path=artifact_path, status=status,
            registered_at=int(time.time())))
        db.commit()
    return registration_id


def set_status(session_factory, registration_id, status):
    with session_factory() as db:
        db.get(WorkflowRegistration, registration_id).status = status
        db.commit()


class StubWorker:
    def __init__(self, kind, parameters, on_delivery, on_connection_lost, health):
        self.on_delivery = on_delivery
        self.health = health

    def start(self):
        self.health.set_state(HEALTH_SUBSCRIBED)

    def stop(self):
        pass


class StubFactory:
    def __init__(self):
        self.workers = []

    def __call__(self, *args):
        worker = StubWorker(*args)
        self.workers.append(worker)
        return worker


@pytest.fixture
def world(tmp_path):
    """A manager with stub transports, a recording run starter and the real
    switch, all on one sqlite database."""
    session_factory = make_session_factory()
    started = []
    factory = StubFactory()
    switch = make_switch(session_factory)
    world = SimpleNamespace(
        root=tmp_path, session_factory=session_factory, started=started,
        factory=factory, switch=switch, managers=[])

    def manager(overrides_config=None, trigger_switch=switch):
        built = TriggerSubscriptionManager(
            session_factory=session_factory, mqtt_transport_factory=factory,
            run_starter_factory=lambda registration_id: (
                lambda activation: started.append((registration_id, activation))),
            overrides_config=overrides_config, trigger_switch=trigger_switch)
        world.managers.append(built)
        return built

    world.manager = manager
    yield world
    for built in world.managers:
        built.stop()


class TestManagerSwitch:
    def test_a_stored_switch_off_applies_from_the_first_reconcile(self, world):
        registration_id = add_registration(world.session_factory, world.root)
        make_switch(world.session_factory).set_enabled(WF_A, False)
        manager = world.manager()
        manager.on_registrations_changed()
        assert world.switch.loaded
        assert world.factory.workers[-1].on_delivery(dict(CONTEXT)) is False
        time.sleep(0.3)
        assert world.started == []
        assert manager.trigger_switch_status(registration_id)["enabled"] is False

    def test_switch_off_and_on_through_the_manager(self, world):
        registration_id = add_registration(world.session_factory, world.root)
        manager = world.manager()
        manager.on_registrations_changed()
        worker = world.factory.workers[-1]
        status = manager.set_triggers_enabled(registration_id, False, actor="op1")
        assert status == {"workflowId": WF_A, "enabled": False,
                          "disabledAt": int(NOW_S * 1000), "disabledBy": "op1",
                          "configurationDisabled": False}
        assert worker.on_delivery(dict(CONTEXT)) is False
        status = manager.set_triggers_enabled(registration_id, True)
        assert status["enabled"] is True and status["disabledAt"] is None
        assert worker.on_delivery(dict(CONTEXT, payload="after")) is True
        assert wait_for(lambda: len(world.started) == 1)
        assert world.started[0][1].context["payload"] == "after"

    def test_registrations_without_subscribed_triggers_have_no_switch(self, world):
        plain = add_registration(world.session_factory, world.root, workflow_id=WF_B,
                                 compiled=copy.deepcopy(VALID_COMPILED))
        invalid = add_registration(world.session_factory, world.root, workflow_id="wf-c",
                                   status="invalid")
        manager = world.manager()
        manager.on_registrations_changed()
        for registration_id in (plain, invalid, "nope:1"):
            assert manager.trigger_switch_status(registration_id) is None
            assert manager.set_triggers_enabled(registration_id, False) is None
        assert rows(world.session_factory) == {}

    def test_the_switch_follows_the_workflow_to_its_next_version(self, world):
        old = add_registration(world.session_factory, world.root, version="3")
        manager = world.manager()
        manager.on_registrations_changed()
        manager.set_triggers_enabled(old, False)
        set_status(world.session_factory, old, "superseded")
        new = add_registration(world.session_factory, world.root, version="4")
        manager.on_registrations_changed()
        assert manager.group(old) is None
        assert manager.trigger_switch_status(new)["enabled"] is False
        assert world.factory.workers[-1].on_delivery(dict(CONTEXT)) is False
        time.sleep(0.3)
        assert world.started == []

    def test_a_failed_first_read_is_retried_by_the_next_reconcile(self, world):
        registration_id = add_registration(world.session_factory, world.root)
        make_switch(world.session_factory).set_enabled(WF_A, False)
        healthy = {"value": False}

        def flaky():
            if not healthy["value"]:
                raise OSError("database is locked")
            return world.session_factory()

        switch = make_switch(flaky)
        manager = world.manager(trigger_switch=switch)
        manager.on_registrations_changed()
        assert switch.loaded is False
        # Until the switch can be read, the triggers stay on (fail open).
        assert manager.trigger_switch_status(registration_id)["enabled"] is True
        healthy["value"] = True
        manager.on_registrations_changed()
        assert switch.loaded is True
        assert manager.trigger_switch_status(registration_id)["enabled"] is False

    def test_a_manager_without_a_switch_refuses_a_change(self, world):
        registration_id = add_registration(world.session_factory, world.root)
        manager = world.manager(trigger_switch=None)
        manager.on_registrations_changed()
        assert manager.trigger_switch_status(registration_id)["enabled"] is True
        with pytest.raises(TriggerSwitchUnavailable):
            manager.set_triggers_enabled(registration_id, False)


# ---------------------------------------------------------------------------
# (d) API
# ---------------------------------------------------------------------------
@pytest.fixture
def client(world):
    app = FastAPI()
    app.include_router(workflow_engine_api.router)

    def override_get_db():
        db = world.session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[workflow_engine_api.get_db] = override_get_db
    with TestClient(app) as test_client:
        test_client.app_under_test = app
        yield test_client
    app.dependency_overrides = {}


@pytest.fixture
def wired(world):
    """Registrations for a trigger-driven workflow and a trigger-less one,
    with the manager installed as the process-wide trigger manager."""
    triggered = add_registration(world.session_factory, world.root)
    plain = add_registration(world.session_factory, world.root, workflow_id=WF_B,
                             compiled=copy.deepcopy(VALID_COMPILED))
    manager = world.manager()
    manager.on_registrations_changed()
    with patch.object(runtime, "_trigger_manager", manager):
        yield SimpleNamespace(triggered=triggered, plain=plain, manager=manager)


PRE_FEATURE_KEYS = {
    "registrationId", "workflowId", "name", "version", "arch",
    "artifactPath", "status", "registeredAt",
}


class TestApi:
    def test_the_field_is_present_only_for_subscribed_triggers(self, wired, client):
        by_id = {item["registrationId"]: item
                 for item in client.get("/workflows/registrations").json()}
        assert set(by_id[wired.plain]) == PRE_FEATURE_KEYS
        assert by_id[wired.triggered]["triggerSwitch"] == {
            "workflowId": WF_A, "enabled": True, "disabledAt": None,
            "disabledBy": None, "configurationDisabled": False}
        detail = client.get(f"/workflows/registrations/{wired.triggered}").json()
        assert detail["triggerSwitch"]["enabled"] is True
        assert "triggerSwitch" not in client.get(
            f"/workflows/registrations/{wired.plain}").json()

    def test_no_trigger_manager_leaves_every_payload_unchanged(self, world, client):
        registration_id = add_registration(world.session_factory, world.root)
        with patch.object(runtime, "_trigger_manager", None):
            [item] = client.get("/workflows/registrations").json()
            assert set(item) == PRE_FEATURE_KEYS
            response = client.post(f"/workflows/registrations/{registration_id}/triggers/disable")
        assert response.status_code == 404

    def test_disable_then_enable(self, wired, client, world):
        response = client.post(f"/workflows/registrations/{wired.triggered}/triggers/disable")
        assert response.status_code == 200
        assert response.json() == {
            "workflowId": WF_A, "enabled": False, "disabledAt": int(NOW_S * 1000),
            "disabledBy": None, "configurationDisabled": False}
        assert client.get(f"/workflows/registrations/{wired.triggered}").json()[
            "triggerSwitch"]["enabled"] is False
        assert world.factory.workers[0].on_delivery(dict(CONTEXT)) is False
        # Idempotent.
        again = client.post(f"/workflows/registrations/{wired.triggered}/triggers/disable")
        assert again.status_code == 200 and again.json() == response.json()
        enabled = client.post(f"/workflows/registrations/{wired.triggered}/triggers/enable")
        assert enabled.status_code == 200 and enabled.json()["enabled"] is True
        assert rows(world.session_factory) == {}

    def test_a_manual_run_is_still_accepted_while_switched_off(self, wired, client):
        client.post(f"/workflows/registrations/{wired.triggered}/triggers/disable")
        with patch.object(workflow_engine_api.executor, "dispatch", return_value=False):
            response = client.post(f"/workflows/registrations/{wired.triggered}/trigger")
        assert response.status_code == 200 and response.json()["status"] == "pending"

    @pytest.mark.parametrize("route", ["disable", "enable"])
    def test_unknown_and_trigger_less_registrations_are_404(self, wired, client, route):
        unknown = client.post(f"/workflows/registrations/nope:1/triggers/{route}")
        assert unknown.status_code == 404
        assert "was not found" in unknown.json()["detail"]
        plain = client.post(f"/workflows/registrations/{wired.plain}/triggers/{route}")
        assert plain.status_code == 404
        assert plain.json()["detail"] == (
            f"Workflow registration '{wired.plain}' has no MQTT or OPC UA triggers "
            "subscribed on this device")

    def test_an_unavailable_switch_is_503(self, wired, client):
        with patch.object(TriggerSwitch, "_write_row", side_effect=OSError("disk full")):
            response = client.post(f"/workflows/registrations/{wired.triggered}/triggers/disable")
        assert response.status_code == 503
        assert response.json()["detail"] == (
            "The triggers of workflow wf-a could not be switched off (OSError)")

    def test_the_account_that_switched_off_is_recorded(self, wired, client):
        def as_operator(request: Request):
            request.state.auth_decision = AuthDecision(
                "local_session", "op1@example.com", "Operator", None)

        client.app_under_test.dependency_overrides[authorize_request] = as_operator
        response = client.post(f"/workflows/registrations/{wired.triggered}/triggers/disable")
        assert response.json()["disabledBy"] == "op1@example.com"

    def test_the_configuration_switch_is_reported(self, world, client):
        registration_id = add_registration(world.session_factory, world.root)
        manager = world.manager(overrides_config=make_overrides_config({WF_A: "true"}))
        manager.on_registrations_changed()
        with patch.object(runtime, "_trigger_manager", manager):
            response = client.post(f"/workflows/registrations/{registration_id}/triggers/enable")
        assert response.status_code == 200
        assert response.json()["enabled"] is True
        assert response.json()["configurationDisabled"] is True
