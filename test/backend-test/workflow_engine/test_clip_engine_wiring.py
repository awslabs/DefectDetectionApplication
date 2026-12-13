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
"""How the clip folder is wired into the workflow engine
(deployed-workflow-clip-playback Requirements 1.2, 7.4, 11.2, 11.3, 15.1
and 15.3).

``runtime._start_clip_folder`` creates the clip root and starts the
housekeeping thread, ``runtime.clip_storage`` reports the bound and the
usage to the list route, and the block of ``start_workflow_engine`` that
calls the first is contained. ``runtime._start_clip_upload`` makes the
clip uploader follow the component configuration and starts nothing by
itself, and ``runtime.clip_uploads`` reports to the list route. A failure
anywhere in the clip code leaves the routes answering and the engine
starting (Property 7). The clip code is reachable only from its two
routes and the start block, and the store, the media response, the
housekeeping and the routes import no uploader.
"""
import ast
import json
import logging
import os
import pathlib
import sys
import threading
import time
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from workflow_engine_test_utils import make_session_factory

from workflow_engine import api as workflow_engine_api
from workflow_engine import runtime
from workflow_engine.clips import media as clip_media
from workflow_engine.clips import retention as clip_retention
from workflow_engine.clips import store as clip_store
from workflow_engine.clips import uploader as clip_uploader
from workflow_engine.clips.retention import DEFAULT_RETENTION_BYTES, ClipRetention
from workflow_engine.clips.store import ClipStore
from workflow_engine.clips.uploader import ClipUploadReconciler
from workflow_engine.models import WorkflowRegistration

BACKEND = pathlib.Path(__file__).resolve().parents[3] / "src" / "backend"
CLIPS_PACKAGE = BACKEND / "workflow_engine" / "clips"
WORKFLOW_ID = "wf-people"
REGISTRATION_ID = "wf-people:3"


def publish(root, clip_id, media=b"media-bytes", workflow_id=WORKFLOW_ID):
    folder = os.path.join(str(root), workflow_id)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, clip_id + ".mp4"), "wb") as handle:
        handle.write(media)
    record = {
        "schema": "dda.clip.v1", "clipId": clip_id, "workflowId": workflow_id,
        "startTs": 1797026710000, "endTs": 1797026715000, "durationS": 5.0,
        "file": {"name": clip_id + ".mp4", "bytes": len(media), "sha256": "ef" * 32},
    }
    with open(os.path.join(folder, clip_id + ".json"), "w") as handle:
        json.dump(record, handle)


def wait_until(condition, timeout_s=5.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class FakePoller:
    """The part of ``WorkflowOverridesConfig`` the clip folder uses."""

    def __init__(self):
        self.listeners = []

    def add_listener(self, listener):
        self.listeners.append(listener)

    def read(self, configuration):
        for listener in self.listeners:
            listener(configuration)


@pytest.fixture
def root(tmp_path):
    """A clip root that does not exist yet, as the process-wide store."""
    path = tmp_path / "clips"
    clip_store.set_store(ClipStore(str(path)))
    yield path
    clip_store.set_store(None)


@pytest.fixture(autouse=True)
def no_housekeeping_of_an_earlier_test(monkeypatch):
    """Nothing of the clip folder is left from another test, and what
    this test installs is put back and stopped."""
    monkeypatch.setattr(runtime, "_clip_retention", None)
    monkeypatch.setattr(runtime, "_clip_upload_reconciler", None)
    yield
    reconciler = runtime._clip_upload_reconciler
    if reconciler is not None and hasattr(reconciler, "stop"):
        reconciler.stop(timeout=5)


UPLOAD_SECTION = {"workflowClips": {"upload": {
    "enabled": True, "bucket": "clips-of-the-use-case",
    "prefix": "dda-telemetry/clips/uc-1/"}}}


def uploader_threads():
    return [thread for thread in threading.enumerate()
            if thread.name == clip_uploader.THREAD_NAME and thread.is_alive()]


@pytest.fixture
def started():
    """The retentions a test started; stopped when it ends."""
    retentions = []
    yield retentions
    for retention in retentions:
        retention.stop()


class TestStartClipFolder:
    def test_with_a_poller_the_root_is_created_and_the_first_pass_waits_for_the_configuration(
            self, root, started, monkeypatch):
        monkeypatch.setattr(clip_retention, "FIRST_PASS_WAIT_S", 30.0)
        poller = FakePoller()
        assert not root.exists()
        retention = runtime._start_clip_folder(poller)
        started.append(retention)
        assert isinstance(retention, ClipRetention)
        assert root.is_dir()                                   # Requirement 1.2
        assert poller.listeners == [
            retention.on_configuration,
            runtime._clip_upload_reconciler.on_configuration]
        threads = [thread for thread in threading.enumerate()
                   if thread.name == "clip-folder-retention"]
        assert len(threads) == 1 and threads[0].daemon
        publish(root, "clip-1")
        time.sleep(0.3)
        assert retention.usage() == {
            "limitBytes": DEFAULT_RETENTION_BYTES, "usedBytes": None}  # no pass yet
        poller.read({"workflowClips": {"retentionBytes": 67108864}})
        assert wait_until(lambda: retention.usage()["usedBytes"] is not None)
        assert retention.usage()["limitBytes"] == 67108864     # Requirement 7.4
        assert retention.usage()["usedBytes"] > 0

    def test_without_a_poller_the_default_bound_applies_at_once(self, root, started, monkeypatch):
        monkeypatch.setattr(clip_retention, "FIRST_PASS_WAIT_S", 30.0)
        retention = runtime._start_clip_folder(None)
        started.append(retention)
        assert root.is_dir()
        assert wait_until(lambda: retention.usage()["usedBytes"] is not None, 3.0)
        assert retention.usage() == {"limitBytes": DEFAULT_RETENTION_BYTES, "usedBytes": 0}

    def test_a_root_that_cannot_be_created_does_not_stop_the_start(
            self, tmp_path, started, caplog):
        blocker = tmp_path / "a-file"
        blocker.write_bytes(b"not a directory")
        clip_store.set_store(ClipStore(str(blocker / "clips")))
        try:
            with caplog.at_level(logging.ERROR, logger=clip_store.__name__):
                retention = runtime._start_clip_folder(None)
                started.append(retention)
                assert wait_until(lambda: retention.usage()["usedBytes"] is not None, 3.0)
            errors = [record for record in caplog.records if record.levelno == logging.ERROR]
            assert len(errors) == 1                            # Requirement 1.2: one ERROR
            assert clip_store.get_store().view(WORKFLOW_ID) is None
            assert clip_store.get_store().open_media(WORKFLOW_ID, "clip-1") is None
        finally:
            clip_store.set_store(None)


class TestStartClipUpload:
    """Requirements 15.1 to 15.3."""

    def test_with_a_poller_the_uploader_follows_it_and_nothing_starts(
            self, root, started, monkeypatch):
        monkeypatch.setenv("AWS_IOT_THING_NAME", "station-7")
        poller = FakePoller()
        retention = runtime._start_clip_folder(poller)
        started.append(retention)
        reconciler = runtime._clip_upload_reconciler
        assert isinstance(reconciler, ClipUploadReconciler)
        assert poller.listeners[1] == reconciler.on_configuration
        # Nothing runs until the configuration asks for it.
        assert reconciler.config is None and reconciler.uploader is None
        assert uploader_threads() == []
        publish(root, "clip-1")
        clips = clip_store.get_store().view(WORKFLOW_ID).clips
        assert runtime.clip_uploads(clips) is None
        poller.read({"workflowClips": {"retentionBytes": 67108864}})
        assert reconciler.uploader is None and uploader_threads() == []
        assert runtime.clip_uploads(clips) is None
        # Switched on by a read of the configuration, without a restart.
        poller.read(UPLOAD_SECTION)
        assert reconciler.config.bucket == "clips-of-the-use-case"
        assert len(uploader_threads()) == 1
        assert runtime.clip_uploads(clips) == [
            {"state": "skipped", "reason": "too_old", "uploadedAt": None}]
        assert retention.usage()["limitBytes"] == DEFAULT_RETENTION_BYTES
        # And switched off the same way.
        uploader = reconciler.uploader
        poller.read({})
        assert reconciler.config is None
        assert wait_until(lambda: not uploader.is_alive())
        assert runtime.clip_uploads(clips) is None

    def test_the_uploader_reads_the_process_wide_store(self, root, started, monkeypatch):
        monkeypatch.setenv("AWS_IOT_THING_NAME", "station-7")
        poller = FakePoller()
        started.append(runtime._start_clip_folder(poller))
        publish(root, "clip-1")
        poller.read(dict(UPLOAD_SECTION, workflowClips=dict(
            UPLOAD_SECTION["workflowClips"], upload=dict(
                UPLOAD_SECTION["workflowClips"]["upload"], maxClipBytes=1048576))))
        uploader = runtime._clip_upload_reconciler.uploader
        assert uploader._store_in_use() is clip_store.get_store()

    def test_without_a_poller_there_is_no_uploader(self, root, started):
        started.append(runtime._start_clip_folder(None))
        assert runtime._clip_upload_reconciler is None
        assert runtime._start_clip_upload(None) is None
        assert runtime.clip_uploads(()) is None
        assert uploader_threads() == []

    def test_an_uploader_that_cannot_be_set_up_leaves_the_clip_folder_as_it_is(
            self, root, started, caplog, monkeypatch):
        """Requirement 15.3."""
        monkeypatch.setattr(clip_retention, "FIRST_PASS_WAIT_S", 30.0)

        class NoListenerForTheUploader(FakePoller):
            def add_listener(self, listener):
                if len(self.listeners) == 1:
                    raise RuntimeError("no second listener")
                super().add_listener(listener)

        poller = NoListenerForTheUploader()
        with caplog.at_level(logging.ERROR, logger=runtime.__name__):
            retention = runtime._start_clip_folder(poller)
        started.append(retention)
        assert isinstance(retention, ClipRetention)
        assert poller.listeners == [retention.on_configuration]
        assert runtime._clip_upload_reconciler is None
        (record,) = [record for record in caplog.records
                     if record.name == runtime.__name__ and record.levelno == logging.ERROR]
        assert record.getMessage() == (
            "The clip uploader could not be set up; no clip is uploaded, and "
            "clips are listed and played as before")
        assert record.exc_info is not None
        assert runtime.clip_uploads(()) is None
        poller.read({"workflowClips": {"retentionBytes": 67108864}})
        assert wait_until(lambda: retention.usage()["usedBytes"] is not None)

    def test_an_uploader_module_that_cannot_be_imported_is_contained_too(
            self, root, started, caplog, monkeypatch):
        monkeypatch.setitem(sys.modules, "workflow_engine.clips.uploader", None)
        poller = FakePoller()
        with caplog.at_level(logging.ERROR, logger=runtime.__name__):
            retention = runtime._start_clip_folder(poller)
        started.append(retention)
        assert poller.listeners == [retention.on_configuration]
        assert runtime._clip_upload_reconciler is None
        assert [record.getMessage() for record in caplog.records
                if record.name == runtime.__name__ and record.exc_info is not None] == [
            "The clip uploader could not be set up; no clip is uploaded, and "
            "clips are listed and played as before"]

    def test_a_start_replaces_the_reconciler_of_the_start_before(self, root, started):
        first_poller, second_poller = FakePoller(), FakePoller()
        started.append(runtime._start_clip_folder(first_poller))
        first = runtime._clip_upload_reconciler
        started.append(runtime._start_clip_folder(second_poller))
        assert runtime._clip_upload_reconciler is not first
        assert second_poller.listeners[1] == runtime._clip_upload_reconciler.on_configuration

    def test_a_start_stops_the_uploader_of_the_start_before(self, root, started, monkeypatch):
        monkeypatch.setenv("AWS_IOT_THING_NAME", "station-7")
        first_poller = FakePoller()
        started.append(runtime._start_clip_folder(first_poller))
        first_poller.read(UPLOAD_SECTION)
        uploader = runtime._clip_upload_reconciler.uploader
        assert uploader.is_alive()
        started.append(runtime._start_clip_folder(FakePoller()))
        assert wait_until(lambda: not uploader.is_alive())
        assert uploader_threads() == []


class TestClipStorage:
    def test_without_a_housekeeping_the_default_bound_and_no_usage(self):
        assert runtime.clip_storage() == {
            "limitBytes": 8 * 1024 ** 3, "usedBytes": None}

    def test_with_a_housekeeping_its_usage(self, root, monkeypatch):
        root.mkdir()
        publish(root, "clip-1", media=b"0123456789")
        retention = ClipRetention(clock=lambda: time.time())
        retention.on_configuration({"workflowClips": {"retentionBytes": "134217728"}})
        monkeypatch.setattr(runtime, "_clip_retention", retention)
        assert runtime.clip_storage() == {"limitBytes": 134217728, "usedBytes": None}
        retention.sweep_once()
        assert runtime.clip_storage()["usedBytes"] > 10


def start_engine_with_fakes(start_clip_folder, order):
    """``runtime.start_workflow_engine`` with every other subsystem
    replaced by an inert stand-in, as ``test_workflow_run_retention_units``
    starts it."""
    from workflow_engine import continuous_runner as continuous_module
    from workflow_engine import pipeline_executor as executor_module
    from workflow_engine import run_retention as retention_module
    from workflow_engine import stream_leases, trigger_runtime

    poller = FakePoller()

    class FakeRetention:
        def __init__(self, *args, **kwargs):
            pass

        def reconcile_interrupted(self):
            return 0

        def capture_root_for(self, registration, context):
            return None

        def add_housekeeping_task(self, task):
            pass

    class FakeWatcher:
        def __init__(self, *args, **kwargs):
            self.registrations_listeners = []
            self.lease_refusal_lookup = None

        def start(self):
            order.append("watcher")

        def binding_resolution(self, *args, **kwargs):
            return None

        def _resync_for_bindings(self, *args, **kwargs):
            return None

    class FakeListener:
        def __init__(self, *args, **kwargs):
            pass

        def on_registrations_changed(self, *args, **kwargs):
            pass

        def refusal_reason(self, *args, **kwargs):
            return None

        def persist_counters(self):
            pass

    def fake_overrides(listeners=()):
        order.append("poller")
        return poller

    def fake_register(**kwargs):
        order.append("executor")
        return object()

    with patch.object(runtime, "_watcher", None), \
            patch.object(runtime, "_executor_instance", None), \
            patch.object(runtime, "_trigger_manager", None), \
            patch.object(runtime, "_stream_lease_keeper", None), \
            patch.object(runtime, "_continuous_manager", None), \
            patch.object(runtime, "WorkflowWatcher", FakeWatcher), \
            patch.object(runtime, "_camera_binding_dependencies", return_value=(None, None)), \
            patch.object(runtime, "_wire_camera_binding_hooks"), \
            patch.object(runtime, "_configure_sample_export", return_value=None), \
            patch.object(runtime, "_start_overrides_config", fake_overrides), \
            patch.object(runtime, "_start_clip_folder", start_clip_folder), \
            patch.object(retention_module, "RunRetention", FakeRetention), \
            patch.object(executor_module, "register_workflow_executor", fake_register), \
            patch.object(trigger_runtime, "TriggerSubscriptionManager", FakeListener), \
            patch.object(stream_leases, "StreamLeaseKeeper", FakeListener), \
            patch.object(continuous_module, "ContinuousRunnerManager", FakeListener):
        watcher = runtime.start_workflow_engine()
        return watcher, poller, runtime._clip_retention


class TestEngineStart:
    def test_the_clip_folder_starts_after_the_poller_and_gets_it(self):
        order = []
        handed_over = []
        sentinel = object()

        def start_clip_folder(overrides_config):
            order.append("clips")
            handed_over.append(overrides_config)
            return sentinel

        watcher, poller, retention = start_engine_with_fakes(start_clip_folder, order)
        assert watcher is not None
        assert order == ["watcher", "poller", "clips", "executor"]
        assert handed_over == [poller]
        assert retention is sentinel

    def test_a_clip_folder_that_cannot_start_is_logged_and_the_engine_starts_as_before(
            self, caplog):
        order = []

        def start_clip_folder(overrides_config):
            raise RuntimeError("no clip folder today")

        with caplog.at_level(logging.ERROR, logger=runtime.__name__):
            watcher, _poller, retention = start_engine_with_fakes(start_clip_folder, order)
        assert watcher is not None
        assert order == ["watcher", "poller", "executor"]
        assert retention is None
        (record,) = [record for record in caplog.records if record.levelno == logging.ERROR]
        assert record.getMessage() == (
            "Clip folder housekeeping could not start; clips are listed and "
            "played, and the folder is not bounded")
        assert record.exc_info is not None
        assert runtime.clip_storage() == {
            "limitBytes": DEFAULT_RETENTION_BYTES, "usedBytes": None}

    def test_the_real_start_function_in_the_real_block(self, root, monkeypatch):
        monkeypatch.setattr(clip_retention, "FIRST_PASS_WAIT_S", 30.0)
        order = []
        watcher, poller, retention = start_engine_with_fakes(runtime._start_clip_folder, order)
        try:
            assert watcher is not None
            assert isinstance(retention, ClipRetention)
            assert poller.listeners == [
                retention.on_configuration,
                runtime._clip_upload_reconciler.on_configuration]
            assert isinstance(runtime._clip_upload_reconciler, ClipUploadReconciler)
            assert runtime._clip_upload_reconciler.uploader is None
            assert uploader_threads() == []
            assert root.is_dir()
        finally:
            retention.stop()


_FAILURES = st.sampled_from([
    OSError(5, "Input/output error"), PermissionError(13, "Permission denied"),
    RuntimeError("unexpected"), ValueError("embedded null byte"), KeyError("file"),
    MemoryError(), RecursionError("maximum recursion depth exceeded"),
])


@pytest.fixture(scope="module")
def session_factory():
    """A database with the one registration ``wf-people:3``."""
    factory = make_session_factory()
    session = factory()
    try:
        session.add(WorkflowRegistration(
            id=REGISTRATION_ID, workflow_id=WORKFLOW_ID, version="3",
            arch="arm64_jp6", artifact_path="/aws_dda/workflows/wf-people/3",
            status="registered", registered_at=int(time.time())))
        session.commit()
    finally:
        session.close()
    return factory


class InertUploader:
    """Stands in for the upload worker where a test wants the uploader
    configured and nothing sent."""

    def __init__(self, config):
        self.config = config

    def start(self):
        pass

    def stop(self, timeout=None):
        pass


class FailingStore(ClipStore):
    """A store in which one operation fails."""

    def __init__(self, root, operation, failure):
        super().__init__(root)
        self._operation = operation
        self._failure = failure

    def _fail(self, operation):
        if operation == self._operation:
            raise self._failure

    def view(self, workflow_id):
        self._fail("view")
        return super().view(workflow_id)

    def open_media(self, workflow_id, clip_id):
        self._fail("open_media")
        return super().open_media(workflow_id, clip_id)

    def root_view(self):
        self._fail("root_view")
        return super().root_view()

    def ensure_root(self):
        self._fail("ensure_root")
        return super().ensure_root()


class TestIsolation:
    """**Feature: deployed-workflow-clip-playback, Property 7: Isolation**

    With a failure injected into the store or the retention, the list
    route answers 200 with an empty list or 404, the media route answers
    404, and the engine's start returns as before.

    **Validates: Requirements 1.2, 7.9, 11.3**
    """

    @staticmethod
    def client_for(session_factory):
        app = FastAPI()
        app.include_router(workflow_engine_api.router)

        @app.get("/workflows/registrations/{registration_id}/clips/{clip_id}/media")
        def media(registration_id: str, clip_id: str, request: Request):
            # The body of the shipped route, which test_clip_routes.py runs
            # as it is shipped.
            session = session_factory()
            try:
                registration = session.get(WorkflowRegistration, registration_id)
            finally:
                session.close()
            response = None
            if registration is not None:
                response = clip_media.media_response(
                    registration.workflow_id, clip_id,
                    request.headers.get("range"), request.headers.get("if-range"))
            if response is None:
                raise HTTPException(status_code=404, detail="Clip not found")
            return response

        def override_get_db():
            db = session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[workflow_engine_api.get_db] = override_get_db
        return TestClient(app)

    @settings(deadline=None)
    @given(
        operation=st.sampled_from(["view", "open_media", "root_view", "ensure_root",
                                   "usage", "describe", "none"]),
        failure=_FAILURES,
        known=st.booleans(),
    )
    def test_any_failure_in_the_clip_code(self, session_factory, tmp_path_factory,
                                          operation, failure, known):
        root = tmp_path_factory.mktemp("clips")
        publish(root, "clip-1", media=b"0123456789")
        store = FailingStore(str(root), operation, failure)
        retention = ClipRetention(store=store, clock=lambda: time.time())
        if operation == "usage":
            def failing_usage():
                raise failure
            retention.usage = failing_usage
        # The uploader: configured, and failing when the list asks it.
        reconciler = ClipUploadReconciler(
            store=store, thing_name="station-7",
            uploader_factory=lambda config, thing_name, **kwargs: InertUploader(config))
        reconciler.on_configuration(UPLOAD_SECTION)
        if operation == "describe":
            def failing_describe(clips, now_ms=None):
                raise failure
            reconciler.describe = failing_describe
        registration_id = REGISTRATION_ID if known else "nope:1"
        clip_store.set_store(store)
        try:
            with patch.object(runtime, "_clip_retention", retention), \
                    patch.object(runtime, "_clip_upload_reconciler", reconciler), \
                    self.client_for(session_factory) as client:
                listing = client.get(
                    "/workflows/registrations/{0}/clips".format(registration_id))
                media = client.get(
                    "/workflows/registrations/{0}/clips/clip-1/media".format(registration_id))
            # The routes: never a 500.
            if not known:
                assert listing.status_code == 404
                assert media.status_code == 404
            else:
                assert listing.status_code == 200
                body = listing.json()
                assert body["workflowId"] == WORKFLOW_ID
                if operation == "view":
                    assert (body["total"], body["clips"], body["skipped"]) == (0, [], 0)
                else:
                    assert [clip["clipId"] for clip in body["clips"]] == ["clip-1"]
                    # A failing uploader leaves the entry as it is without one.
                    assert ("upload" in body["clips"][0]) == (operation != "describe")
                if operation == "usage":
                    assert body["storage"] is None
                else:
                    assert body["storage"]["limitBytes"] == DEFAULT_RETENTION_BYTES
                if operation == "open_media":
                    assert media.status_code == 404
                else:
                    assert (media.status_code, media.content) == (200, b"0123456789")
            # The housekeeping thread: a failing pass is logged, and the next one runs.
            passes = []
            real_sweep = retention.sweep_once

            def counting_sweep():
                passes.append(1)
                return real_sweep()

            retention.sweep_once = counting_sweep
            retention._interval_s = 0.01
            retention.start(wait_for_configuration=False)
            try:
                assert wait_until(lambda: len(passes) >= 3)
                assert retention._thread.is_alive()
            finally:
                retention.stop()
            # The engine's start: as before, whatever the clip folder does.
            order = []

            def start_clip_folder(overrides_config):
                clip_store.get_store().ensure_root()
                clip_store.get_store().root_view()
                return retention

            logging.disable(logging.CRITICAL)
            try:
                watcher, _poller, _retention = start_engine_with_fakes(start_clip_folder, order)
            finally:
                logging.disable(logging.NOTSET)
            assert watcher is not None
            assert order[:2] == ["watcher", "poller"] and order[-1] == "executor"
        finally:
            clip_store.set_store(None)


def module_imports(path):
    """``(name, at module level)`` for every import in a source file."""
    tree = ast.parse(path.read_text(), filename=str(path))
    top_level = {id(node) for node in tree.body}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, id(node) in top_level) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            found.append((base, id(node) in top_level))
            found.extend(("{0}.{1}".format(base, alias.name), id(node) in top_level)
                         for alias in node.names)
    return found


class TestWhatImportsWhat:
    def test_part_a_imports_no_uploader_and_no_cloud_client(self):
        """Design, section 9: Part A does not depend on Part B. The
        store, the media response, the housekeeping and the two routes
        import no uploader."""
        part_a = [CLIPS_PACKAGE / name for name in
                  ("__init__.py", "store.py", "media.py", "retention.py")]
        part_a += [BACKEND / "workflow_engine" / "api.py",
                   BACKEND / "endpoints" / "download_file.py"]
        for path in part_a:
            for name, _top_level in module_imports(path):
                assert "uploader" not in name.split("."), (path.name, name)
        for path in part_a[:4]:
            for name, _top_level in module_imports(path):
                assert name.split(".")[0] not in ("boto3", "botocore"), (path.name, name)

    def test_only_the_start_block_imports_the_uploader_and_only_when_it_runs(self):
        """Requirement 15.3: the engine's start imports the uploader
        inside its own contained step, never at module level."""
        tree = ast.parse((BACKEND / "workflow_engine" / "runtime.py").read_text())
        importing = set()
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.ImportFrom) and node.module \
                        and "uploader" in node.module.split("."):
                    importing.add(function.name)
        assert importing == {"_start_clip_upload"}
        at_module_level = [name for name, top_level in module_imports(
            BACKEND / "workflow_engine" / "runtime.py") if top_level]
        assert not any("uploader" in name.split(".") for name in at_module_level)

    def test_the_uploader_imports_the_cloud_client_only_when_it_uploads(self):
        """Requirement 15.1: standard library and the clip store at
        import; ``boto3`` and ``botocore`` inside the two default
        factories."""
        path = CLIPS_PACKAGE / "uploader.py"
        for imported, top_level in module_imports(path):
            package = imported.split(".")[0]
            if top_level:
                assert package in sys.stdlib_module_names \
                    or imported.startswith("workflow_engine"), imported
        tree = ast.parse(path.read_text())
        cloud = {}
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef):
                continue
            for node in ast.walk(function):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for name in names:
                    if name.split(".")[0] in ("boto3", "botocore", "s3transfer"):
                        cloud.setdefault(function.name, set()).add(name)
        assert cloud == {
            "_default_s3_factory": {"boto3", "botocore.config"},
            "_default_transfer_config": {"boto3.s3.transfer"},
        }

    def test_the_store_and_the_retention_import_the_standard_library_only(self):
        for name in ("store.py", "retention.py"):
            for imported, top_level in module_imports(CLIPS_PACKAGE / name):
                if not top_level:
                    continue
                package = imported.split(".")[0]
                assert package in sys.stdlib_module_names or imported.startswith(
                    "workflow_engine.clips"), (name, imported)
        # The one import that is not: lazy, in the function that creates the root.
        lazy = [imported for imported, top_level in module_imports(CLIPS_PACKAGE / "store.py")
                if not top_level]
        assert lazy == ["utils", "utils.dda_user_management_utils"]

    def test_the_media_response_adds_the_web_framework_only(self):
        packages = {imported.split(".")[0]
                    for imported, _top in module_imports(CLIPS_PACKAGE / "media.py")}
        assert packages - set(sys.stdlib_module_names) == {
            "anyio", "starlette", "workflow_engine"}

    def test_the_media_response_does_not_use_the_frameworks_file_response(self):
        """Requirement 4.8."""
        for name in ("store.py", "media.py", "retention.py"):
            assert "FileResponse" not in (CLIPS_PACKAGE / name).read_text()
        route = next(
            node for node in ast.parse(
                (BACKEND / "endpoints" / "download_file.py").read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name == "load_workflow_clip_media")
        assert "FileResponse" not in ast.unparse(route)

    def test_only_the_two_routes_and_the_start_block_reach_the_clip_code(self):
        """Requirement 11.2: no code of the feature runs in a workflow
        run, and the workflow executor does not know of it."""
        importers = set()
        for path in BACKEND.rglob("*.py"):
            relative = path.relative_to(BACKEND).as_posix()
            if relative.startswith("workflow_engine/clips/") or "vendor" in path.parts:
                continue
            if any(name.startswith("workflow_engine.clips")
                   for name, _top_level in module_imports(path)):
                importers.add(relative)
        assert importers == {
            "workflow_engine/api.py",
            "workflow_engine/runtime.py",
            "endpoints/download_file.py",
        }
