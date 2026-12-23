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
"""CameraBindingStore: cached access to the ``dda-camera-bindings``
named shadow (camera-registry-sync Requirements 10.2, 10.4, 11.1).

The Portal's Deployment_Service writes Camera_Bindings for each deployed
workflow version into the per-thing shadow's desired state:

    { "desired": { "bindings": {
        "{workflowId}/{version}": { "{nodeId}": binding, ... }, ... } } }

The store reads the shadow through the existing ``IoTShadowAccessor``
(device IoT identity, Requirement 12.4), caches the whole ``bindings``
map, and is invalidated on shadow delta so the next read refetches. Read
outcomes are three-valued, and the distinction matters to the watcher:

- a readable shadow yields the bindings map (possibly empty);
- a shadow that does not exist yet (no deployment ever delivered
  bindings to this device) counts as readable with **no** bindings —
  documents register exactly as today (10.5, 11.1);
- an unreadable shadow (transport/IPC error) yields ``None`` — the
  watcher marks documents *with* binding points invalid with reason
  ``bindings unavailable`` while legacy documents without binding
  points register as today (11.1). Failures are never cached, so the
  next scan retries and recovery flips registrations back (10.4). The
  one exception: when a re-read fails, bindings that were read since
  the last delta stay in use until a read succeeds again.

An invalidation does not make the very next read authoritative. The delta
notification arrives over IoT Core MQTT, while the read goes to the
device's LOCAL copy of the shadow, which aws.greengrass.ShadowManager
updates from the cloud on its own schedule. A read made before
ShadowManager has applied the Portal's write returns the previous bindings;
cached until the next delta, they made a deployment that bound a workflow
to another camera (for example a static image instead of the live Aravis
camera) run the workflow's compiled-in camera about half the time. So for
:data:`DELTA_SETTLE_SECONDS` after an invalidation a read serves for at most
:data:`SETTLING_CACHE_SECONDS`, one watcher scan, and every later scan
reads the local shadow again until ShadowManager's copy has caught up.

:meth:`CameraBindingStore.refresh` is the lighter request, for a hint that
the bindings may have changed although no delta said so: one more read,
and the cached bindings stay in use until it succeeds.
"""
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

#: The named shadow carrying Camera_Bindings (design: Camera_Binding
#: delivery decision).
BINDINGS_SHADOW_NAME = "dda-camera-bindings"

#: How long after an invalidation (a bindings delta) the store keeps
#: re-reading the local shadow instead of caching it: long enough for
#: ShadowManager to apply the cloud write, a restart of ShadowManager by the
#: same deployment included.
DELTA_SETTLE_SECONDS = 120.0

#: Within that window, how long one read serves: the lookups of one watcher
#: scan share a read, and the next scan reads again.
SETTLING_CACHE_SECONDS = 1.0


def binding_key(workflow_id: str, version: str) -> str:
    """The ``desired.bindings`` key for one deployed workflow version."""
    return "{}/{}".format(workflow_id, version)


def bindings_delta_topic_prefix(
    thing_name: str, shadow_name: str = BINDINGS_SHADOW_NAME
) -> str:
    """The shadow update topic prefix for the MQTT ``SubscriptionHandler``
    (its ``#`` wildcard covers the ``delta`` subtopic)."""
    return "$aws/things/{}/shadow/name/{}/update/".format(thing_name, shadow_name)


class CameraBindingStore:
    """Cached reader of the ``dda-camera-bindings`` shadow.

    ``iot_shadow_accessor`` is the existing ``IoTShadowAccessor`` (or a
    fake exposing ``get_thing_shadow_state_request``). Its contract:
    a state dict on success, ``False`` when the shadow does not exist,
    and ``None`` (or an exception) on transport errors.

    Thread-safe: the watcher thread reads while the MQTT delta handler
    invalidates.

    ``clock`` is the monotonic clock of the settling window (injectable
    for tests).
    """

    def __init__(
        self,
        iot_shadow_accessor,
        thing_name: Optional[str] = None,
        shadow_name: str = BINDINGS_SHADOW_NAME,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._shadow = iot_shadow_accessor
        self.thing_name = (
            thing_name
            if thing_name is not None
            else os.environ.get("AWS_IOT_THING_NAME", "")
        )
        self.shadow_name = shadow_name
        self._clock = clock
        self._lock = threading.Lock()
        self._cached = False
        self._bindings: Dict[str, Any] = {}
        # When the cached read was made, and until when reads stay short-
        # lived after an invalidation (the settling window).
        self._loaded_at = 0.0
        self._settle_until: Optional[float] = None
        # Set by refresh(): the next read goes to the shadow, and the
        # cached bindings serve until it succeeds.
        self._refresh_due = False

    def bindings_for(
        self, workflow_id: str, version: str
    ) -> Optional[Dict[str, Any]]:
        """The bindings map for ``{workflow_id}/{version}``.

        Returns ``{}`` when the shadow is readable but carries no
        bindings for this version, and ``None`` when the bindings shadow
        is unreadable and no read since the last delta succeeded (the
        ``bindings unavailable`` case, 10.2/11.1).
        """
        bindings = self._load()
        if bindings is None:
            return None
        entry = bindings.get(binding_key(workflow_id, version))
        return dict(entry) if isinstance(entry, Mapping) else {}

    def invalidate(self) -> None:
        """Drop the cache; the next read refetches the shadow (delta
        refresh, 10.4), and reads stay short-lived for
        :data:`DELTA_SETTLE_SECONDS` while ShadowManager's local copy may
        still lag the cloud write."""
        with self._lock:
            self._cached = False
            self._refresh_due = False
            self._settle_until = self._clock() + DELTA_SETTLE_SECONDS

    def refresh(self) -> None:
        """Read the shadow again on the next read, and keep the cached
        bindings until that read succeeds.

        For a hint that the bindings may have changed without a delta
        saying so: the watcher calls this when a scan finds a new artifact
        set, because the Portal writes a deployment's bindings just before
        it creates the deployment. Unlike :meth:`invalidate` it opens no
        settling window, so it costs one read and not one per scan, and a
        failed read does not make the bindings unavailable."""
        with self._lock:
            self._refresh_due = True

    def on_delta(self, message: Optional[Mapping[str, Any]] = None) -> None:
        """Shadow delta notification: refresh on next read."""
        self.invalidate()

    # ------------------------------------------------------------------

    def _cache_serves_locked(self) -> bool:
        """True while the cached read may answer: always once settled,
        for :data:`SETTLING_CACHE_SECONDS` inside the settling window, and
        not while a :meth:`refresh` is due."""
        if not self._cached or self._refresh_due:
            return False
        if self._settle_until is None:
            return True
        now = self._clock()
        if now >= self._settle_until:
            self._settle_until = None
            return True
        return now - self._loaded_at < SETTLING_CACHE_SECONDS

    def _load(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._cache_serves_locked():
                return dict(self._bindings)
        fetched = self._fetch()
        with self._lock:
            if fetched is None:
                # Never cache a failure: the next scan retries (10.4).
                # Bindings read since the last delta stay in use meanwhile:
                # the re-reads of the settling window and of refresh() are
                # extra reads, and one of them failing must not turn
                # registrations that resolved into ``bindings unavailable``.
                return dict(self._bindings) if self._cached else None
            self._cached = True
            self._refresh_due = False
            self._loaded_at = self._clock()
            self._bindings = fetched
            return dict(self._bindings)

    def _fetch(self) -> Optional[Dict[str, Any]]:
        try:
            state = self._shadow.get_thing_shadow_state_request(
                self.thing_name, self.shadow_name
            )
        except Exception:  # noqa: BLE001 - transport errors => unavailable
            logger.exception("Could not read the camera-bindings shadow")
            return None
        if state is False:
            # Shadow does not exist: no bindings were ever delivered.
            return {}
        if not isinstance(state, Mapping):
            # The accessor swallowed a transport error and returned None.
            return None
        desired = state.get("desired")
        bindings = desired.get("bindings") if isinstance(desired, Mapping) else None
        return dict(bindings) if isinstance(bindings, Mapping) else {}


# --- delta subscription (SubscriptionHandler pattern) -------------------------


def make_bindings_shadow_handler(watcher):
    """A ``SubscribeToIoTCoreStreamHandler`` for the bindings shadow,
    following the existing ``SubscriptionHandler`` pattern (see
    ``camera_sync.agent.make_shadow_stream_handler``): a ``delta``
    notification invalidates the store's cache and re-resolves invalid
    registrations through ``watcher.on_bindings_delta`` (10.4).

    The awsiot import is deferred so this module stays importable without
    the Greengrass IPC runtime (tests use fakes).
    """
    import awsiot.greengrasscoreipc.client as client

    from dao.iotshadow.ShadowUtils import decode_shadow_payload, remove_prefix

    store = watcher.binding_store
    prefix = bindings_delta_topic_prefix(store.thing_name, store.shadow_name)

    class _CameraBindingsShadowHandler(client.SubscribeToIoTCoreStreamHandler):
        def on_stream_event(self, event) -> None:
            try:
                topic_name = event.message.topic_name
                subtopic = remove_prefix(topic_name, prefix)
                if subtopic == "delta":
                    message = decode_shadow_payload(event.message.payload)
                    watcher.on_bindings_delta(message)
                # accepted/documents notifications need no edge-side action
            except Exception:  # noqa: BLE001 - handler isolation (11.2)
                logger.exception("Error handling camera-bindings shadow message")

        def on_stream_error(self, error: Exception) -> bool:
            logger.error("Camera-bindings shadow stream error: %s", error)
            return True  # close the stream; the wiring layer resubscribes

        def on_stream_closed(self) -> None:
            logger.info("Camera-bindings shadow stream closed")

    return _CameraBindingsShadowHandler()
