#
#  Copyright 2025 Amazon Web Services, Inc.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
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
import logging
import threading

import awsiot.greengrasscoreipc

from utils.ipc_client import get_ipc_client
from gstreamer.gst_pipeline_executor import GstPipelineExecutor
from dao.iotshadow.IoTShadowAccessor import IoTShadowAccessor
from mqtt.PublishHandler import PublishHandler
from edgeagent.lfv_edge_agent import LFVEdgeAgent
from resources.accessors.image_source_configuration_accessor import ImageSourceConfigurationAccessor
from resources.accessors.input_configuration_accessor import InputConfigurationAccessor
from resources.accessors.output_configuration_accessor import OutputConfigurationAccessor
from resources.accessors.workflow_accessor import WorkflowAccessor
from resources.accessors.workflow_metadata_accessor import WorkflowMetadataAccessor
from resources.accessors.latency_time_accessor import LatencyTimeAccessor
from defect_detection_config.defect_detection_config import DefectDetectionConfig
from resources.accessors.image_source_accessor import ImageSourceAccessor
from resources.accessors.inference_result_accessor import InferenceResultAccessor
from utils.capture_task_manager import CaptureTaskManager
from utils.on_first_use import OnFirstUse

logger = logging.getLogger(__name__)

# set up IPC client to connect to the IPC server.
# One process-wide shared connection (DD-19576) reused by every IPC caller
# (shadow accessor, publish handler, config, gg_utils, feature-configs,
# local-auth) so no code path churns connections — the connect/close churn
# and GC-timed client finalization tripped a fatal aws-c-event-stream
# "Continuation ref count has gone negative" abort that killed the backend.
ipc_client = get_ipc_client()
iot_shadow_accessor = IoTShadowAccessor(ipc_client)
image_source_accessor = ImageSourceAccessor()
image_src_cfg_accessor = ImageSourceConfigurationAccessor()
input_cfg_accessor = InputConfigurationAccessor()
output_cfg_accessor = OutputConfigurationAccessor()
latency_time_accessor = LatencyTimeAccessor()
inference_result_accessor = InferenceResultAccessor()
workflow_accessor = WorkflowAccessor(iot_shadow_accessor)
workflow_metadata_accessor = WorkflowMetadataAccessor()
publish_handler = PublishHandler(ipc_client)
gst_pipeline_executor = GstPipelineExecutor()
capture_task_manager = CaptureTaskManager(inference_result_accessor, gst_pipeline_executor)

# The LFV edge agent's gRPC client is made at its first use. A backend that
# stays with Triton never uses it, and a process that holds a gRPC channel
# can wait in gRPC's fork handlers whenever it starts a process by a fork
# (https://github.com/grpc/grpc/issues/44214).
lfv_edge_agent = OnFirstUse(LFVEdgeAgent)

# set up local server config
defect_detection_config = DefectDetectionConfig(ipc_client)

# --- camera registry sync (camera-registry-sync feature, task 2.8) -----------
#
# Camera_Discovery + Edge_Sync_Agent run entirely on daemon threads; every
# step of their construction and start sits behind one exception guard so a
# failure is logged and leaves the rest of LocalServer startup untouched
# (Requirement 11.2). No migration is involved: the agent only reads the
# existing tables through the existing accessors (Requirement 11.4).

camera_discovery = None
camera_sync_agent = None

# Additional Camera_Discovery on_change consumers beyond the Edge_Sync_Agent
# (e.g. the WorkflowWatcher's Camera_Binding re-resolution, task 14.4 /
# Requirement 10.4). Consulted at dispatch time so listeners registered
# after the discovery loop started still receive changes; every listener
# is individually isolated (11.2).
_discovery_change_listeners = []
_discovery_listeners_lock = threading.Lock()


def add_discovery_change_listener(callback):
    """Register an extra Camera_Discovery ``on_change`` consumer.

    The callback receives the :class:`InventorySnapshot`; exceptions are
    contained per listener so one consumer can never starve another (11.2).
    """
    with _discovery_listeners_lock:
        _discovery_change_listeners.append(callback)


def _make_discovery_on_change(agent):
    """The single ``on_change`` callback handed to Camera_Discovery: the
    Edge_Sync_Agent first, then every registered extra listener."""

    def _dispatch(snapshot):
        try:
            agent.on_discovery_change(snapshot)
        except Exception:  # noqa: BLE001 - consumer isolation (11.2)
            logger.exception("Edge sync agent discovery on_change failed")
        with _discovery_listeners_lock:
            listeners = list(_discovery_change_listeners)
        for listener in listeners:
            try:
                listener(snapshot)
            except Exception:  # noqa: BLE001 - consumer isolation (11.2)
                logger.exception("Discovery change listener failed")

    return _dispatch


def start_camera_registry_sync():
    """Construct and start Camera_Discovery and the Edge_Sync_Agent.

    Imports are deferred so this module section stays importable in
    environments without the feature's optional runtime pieces; awsiot
    usage inside ``make_shadow_stream_handler`` is likewise deferred by
    the camera_sync module itself.

    Returns ``(discovery, agent)``; raises on any construction or start
    failure — the caller isolates that from server startup (11.2).
    """
    from camera_discovery import CameraDiscovery
    from camera_sync import (
        EdgeSyncAgent,
        delta_topic_prefix,
        make_shadow_stream_handler,
        set_active_agent,
        shadow_manager_size_limit_provider,
    )
    from mqtt.SubscriptionHandler import SubscriptionHandler

    # Discovery interval comes from the existing feature-config mechanism
    # (CameraDiscoveryIntervalSeconds, default 300 s — Requirement 2.3).
    discovery = CameraDiscovery(
        config_provider=defect_detection_config.get_local_server_config
    )

    # The agent reads Image_Sources only through the existing accessors
    # (11.3/11.4); shadow I/O goes through the existing IoTShadowAccessor
    # (device IoT identity, 12.4). Thing name defaults to AWS_IOT_THING_NAME.
    # Stream cameras (rtsp-rtmp-stream-cameras): the agent reports their
    # health and the device's stream capabilities, and applies Portal
    # changes that carry credentials.
    from stream_ingest.manager import get_stream_ingest_manager

    # The report cap follows ShadowManager's configured document size limit,
    # read through IPC GetConfiguration (uncached, so a deployment raising
    # the limit takes effect at the agent's next refresh).
    agent = EdgeSyncAgent(
        iot_shadow_accessor,
        image_source_accessor,
        input_configuration_accessor=input_cfg_accessor,
        camera_discovery=discovery,
        shadow_size_limit_provider=shadow_manager_size_limit_provider(
            defect_detection_config.get_component_config
        ),
        stream_ingest=get_stream_ingest_manager(),
    )

    # Build the delta subscription pieces before starting anything, so a
    # construction failure (e.g. the deferred awsiot import inside
    # make_shadow_stream_handler) never leaves half-started threads behind.
    # Each time the subscription becomes active, its worker runs the agent's
    # catch-up at the catch-up's place in the event queue: desired entries
    # that queued up in the shadow while the device was offline are applied
    # then (5.5, 5.13).
    subscription = SubscriptionHandler(
        delta_topic_prefix(agent.thing_name, agent.shadow_name),
        make_shadow_stream_handler(agent),
        publish_handler,
        on_active=agent.on_subscription_active,
    )

    # Start the report worker (schedules the full startup report, 3.4),
    # then the periodic re-enumeration loop feeding it (2.3, 2.4). Both
    # run on their own daemon threads.
    agent.start()
    discovery.start(on_change=_make_discovery_on_change(agent))

    # Image_Source CRUD in the FastAPI route layer triggers reports through
    # the hooks module (3.1).
    set_active_agent(agent)

    # From here on the agent is running: post-start steps are individually
    # guarded so a hiccup in one never abandons the running agent (11.2).

    # Delta subscription for portal-originated changes (5.2), following the
    # existing MQTT SubscriptionHandler pattern. Its first activation runs
    # the start-time catch-up. subscribe() blocks to keep its stream alive,
    # so it gets its own daemon thread.
    def _subscribe():
        try:
            subscription.subscribe()
        except Exception:  # noqa: BLE001 - subscription isolation (11.2)
            logger.exception(
                "Camera-registry shadow subscription failed; portal-originated "
                "changes will not be applied until the next restart"
            )

    try:
        threading.Thread(
            target=_subscribe, name="camera-sync-shadow-subscription", daemon=True
        ).start()
    except Exception:  # noqa: BLE001 - post-start isolation (11.2)
        logger.exception("Could not start the camera-registry shadow subscription")

    return discovery, agent


def _start_camera_registry_sync_isolated():
    """Daemon-thread entry point: any construction or start failure is
    logged and swallowed so LocalServer startup proceeds untouched (11.2)."""
    global camera_discovery, camera_sync_agent
    try:
        camera_discovery, camera_sync_agent = start_camera_registry_sync()
        logger.info("Camera registry sync started")
    except Exception:  # noqa: BLE001 - top-level failure isolation (11.2)
        logger.exception(
            "Camera registry sync failed to start; continuing LocalServer "
            "startup without it"
        )


try:
    threading.Thread(
        target=_start_camera_registry_sync_isolated,
        name="camera-sync-startup",
        daemon=True,
    ).start()
except Exception:  # noqa: BLE001 - even thread creation must not break startup
    logger.exception("Could not start the camera registry sync thread")


# --- workflow debug mode (workflow-debug-mode design §5.1 agent.py, R10.3) --
#
# The Debug_Agent follows the camera-registry-sync wiring above: it starts on
# a daemon thread behind exception guards, so a failure is logged and leaves
# the rest of LocalServer startup untouched (the fail-safe state is simply
# "no debug mode"; the device run API then reports ``debug: {active: false}``).

workflow_debug_agent = None


def start_workflow_debug():
    """Construct and start the workflow Debug_Agent.

    Imports are deferred so this module section stays importable without the
    agent's optional runtime pieces; the agent itself imports ``awsiot``
    lazily inside its shadow subscription. Returns the agent; raises on any
    construction or start failure — the caller isolates that from startup.
    """
    from workflow_engine.telemetry.debug import agent as debug_agent

    agent = debug_agent.DebugAgent()
    agent.start()
    debug_agent.set_agent(agent)
    return agent


def _start_workflow_debug_isolated():
    """Daemon-thread entry point: any construction or start failure is
    logged and swallowed so LocalServer startup proceeds untouched."""
    global workflow_debug_agent
    try:
        workflow_debug_agent = start_workflow_debug()
        logger.info("Workflow debug agent started")
    except Exception:  # noqa: BLE001 - top-level failure isolation
        logger.exception(
            "Workflow debug agent failed to start; continuing LocalServer "
            "startup without the debug mode"
        )


try:
    threading.Thread(
        target=_start_workflow_debug_isolated,
        name="workflow-debug-startup",
        daemon=True,
    ).start()
except Exception:  # noqa: BLE001 - even thread creation must not break startup
    logger.exception("Could not start the workflow debug agent thread")


# --- workflow telemetry (workflow-telemetry-dashboards design §5.2 agent.py, R5.8) --
#
# The Telemetry_Agent follows the same wiring: it starts on a daemon thread
# behind exception guards, so a failure is logged and leaves the rest of
# LocalServer startup untouched (the fail-safe state is "no telemetry"; the
# agent publishes nothing until the dda-workflow-telemetry shadow enables it).

workflow_telemetry_agent = None


def start_workflow_telemetry():
    """Construct and start the workflow Telemetry_Agent.

    Imports are deferred so this module section stays importable without the
    agent's optional runtime pieces; the agent itself imports ``awsiot``
    lazily inside its shadow subscription. Returns the agent; raises on any
    construction or start failure — the caller isolates that from startup.
    """
    from workflow_engine.telemetry import agent as telemetry_agent

    agent = telemetry_agent.TelemetryAgent()
    agent.start()
    telemetry_agent.set_agent(agent)
    return agent


def _start_workflow_telemetry_isolated():
    """Daemon-thread entry point: any construction or start failure is
    logged and swallowed so LocalServer startup proceeds untouched."""
    global workflow_telemetry_agent
    try:
        workflow_telemetry_agent = start_workflow_telemetry()
        logger.info("Workflow telemetry agent started")
    except Exception:  # noqa: BLE001 - top-level failure isolation
        logger.exception(
            "Workflow telemetry agent failed to start; continuing LocalServer "
            "startup without telemetry"
        )


try:
    threading.Thread(
        target=_start_workflow_telemetry_isolated,
        name="workflow-telemetry-startup",
        daemon=True,
    ).start()
except Exception:  # noqa: BLE001 - even thread creation must not break startup
    logger.exception("Could not start the workflow telemetry agent thread")


# --- user accounts sync + local login config (portal-user-manager, task 10.3) --
#
# The Account_Sync_Service edge agent and the Local_Login_Configuration
# poller follow the camera-registry-sync wiring above: everything runs on
# daemon threads behind exception guards, so a failure is logged and leaves
# the rest of LocalServer startup untouched (the fail-safe state is simply
# "no synced accounts / local login disabled"). Requirement 11.1.

user_accounts_sync_agent = None


def start_user_accounts_sync():
    """Construct and start the user-accounts sync agent.

    Imports are deferred so this module section stays importable in
    environments without the feature's optional runtime pieces; awsiot
    usage inside ``make_shadow_stream_handler`` is likewise deferred by
    the user_accounts_sync module itself.

    Returns the agent; raises on any construction or start failure — the
    caller isolates that from server startup.
    """
    from user_accounts_sync import (
        UserAccountsSyncAgent,
        delta_topic_prefix,
        make_shadow_stream_handler,
    )
    from mqtt.SubscriptionHandler import SubscriptionHandler

    # Shadow I/O goes through the existing IoTShadowAccessor (the device's
    # own IoT identity); thing name defaults to AWS_IOT_THING_NAME.
    agent = UserAccountsSyncAgent(iot_shadow_accessor)

    # Build the delta subscription pieces before starting anything, so a
    # construction failure (e.g. the deferred awsiot import inside
    # make_shadow_stream_handler) never leaves half-started threads behind.
    subscription = SubscriptionHandler(
        delta_topic_prefix(agent.thing_name, agent.shadow_name),
        make_shadow_stream_handler(agent),
        publish_handler,
    )

    # Startup catch-up: apply any desired sync document that arrived while
    # the device was offline (the agent guards its own failures).
    agent.start()

    # Delta subscription for portal-originated sync documents, following
    # the existing MQTT SubscriptionHandler pattern. subscribe() blocks to
    # keep its stream alive, so it gets its own daemon thread.
    def _subscribe():
        try:
            subscription.subscribe()
        except Exception:  # noqa: BLE001 - subscription isolation
            logger.exception(
                "User-accounts shadow subscription failed; portal-originated "
                "account syncs will not be applied until the next restart"
            )

    threading.Thread(
        target=_subscribe,
        name="user-accounts-sync-shadow-subscription",
        daemon=True,
    ).start()

    return agent


def _start_user_accounts_sync_isolated():
    """Daemon-thread entry point: any construction or start failure is
    logged and swallowed so LocalServer startup proceeds untouched."""
    global user_accounts_sync_agent
    try:
        user_accounts_sync_agent = start_user_accounts_sync()
        logger.info("User accounts sync started")
    except Exception:  # noqa: BLE001 - top-level failure isolation
        logger.exception(
            "User accounts sync failed to start; continuing LocalServer "
            "startup without it"
        )


def _start_local_login_config_isolated():
    """Daemon-thread entry point: start the Local_Login_Configuration
    poller (startup read + 30 s re-poll, Requirement 11.1). Any failure is
    logged and swallowed — local login then stays in its fail-safe
    disabled state."""
    try:
        from local_auth.config import get_local_login_config

        get_local_login_config().start()
        logger.info("Local login configuration poller started")
    except Exception:  # noqa: BLE001 - top-level failure isolation
        logger.exception(
            "Local login configuration poller failed to start; local login "
            "stays disabled"
        )


try:
    threading.Thread(
        target=_start_user_accounts_sync_isolated,
        name="user-accounts-sync-startup",
        daemon=True,
    ).start()
except Exception:  # noqa: BLE001 - even thread creation must not break startup
    logger.exception("Could not start the user accounts sync thread")

try:
    threading.Thread(
        target=_start_local_login_config_isolated,
        name="local-login-config-startup",
        daemon=True,
    ).start()
except Exception:  # noqa: BLE001 - even thread creation must not break startup
    logger.exception("Could not start the local login configuration thread")
