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

# System Modules
import asyncio
import importlib.util
import logging
import os
import time
import traceback
import structlog
from alembic import command
from alembic.config import Config
# Fast api
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from asgi_correlation_id import CorrelationIdMiddleware
from panorama import trace as emltriton_trace
from dda_triton.triton_setup import create_virtual_env, cp_model_conversion_files
from exceptions.api.base_types.validation_exception import ValidationException
import os
from dda_triton.triton_edge_client import TritonEdgeClient
        
 
triton_instance = None
'''
    Logging needs to be setup FIRST because the main module is the "parent" for all logging singletons to be intialized
    elsewhere. Basically this allows us to not pass around logging objects for no reason because it'll all use whats
    defined below
'''
from dda_logging.custom_logging import setup_logging

# Make this True to format all logs to JSON, for easier consumption ie: cloudwatch. For now, this favors readability
LOG_JSON_FORMAT = False
LOG_LEVEL = "INFO"
setup_logging(json_logs=LOG_JSON_FORMAT, log_level=LOG_LEVEL)

access_logger = structlog.stdlib.get_logger("api.access")
logger = logging.getLogger(__name__)
import uvicorn
# Custom Modules

from utils.digital_input_process_manager import terminate_digital_input_task, create_digital_input_process
from utils.digital_input_thread_manager import create_digital_input_thread, terminate_digital_input_task_thread
from utils.server_setup import (
    workflow_accessor, 
    workflow_metadata_accessor, 
    image_source_accessor,
    capture_task_manager
)
from dao.sqlite_db import db_migration, workflow_dao, db_backfill
from exceptions.handlers.middleware import context_var_middleware
from utils import dda_user_management_utils, constants, utils

from exceptions.api.gst_pipeline_exception import (
    PipelineExecutionException,
    PipelineSyntaxException,
)
from exceptions.api.captured_images_exception import (
    CapturedImageException,
    ImageNotFoundException
)
from exceptions.api.grpc_exceptions import GrpcException
from exceptions.api.aravis_camera_exception import AravisCameraException

from exceptions.handlers.exception_handlers import (
    request_validation_exception_handler,
    http_exception_handler,
    unhandled_exception_handler,
    pipeline_execution_exception_handler,
    pipeline_syntax_exception_handler,
    captured_image_exception_handler,
    image_not_found_exception_handler,
    grpc_exception_handler, 
    validation_exception_handler,
    aravis_camera_exception_handler
)
from endpoints import (
    camera,
    feature_config,
    system,
    workflow,
    image_source,
    auth_info,
    download_file,
    inference_result,
    streams,
    local_auth,
    health,
    mcp_proxy,
    static_image_camera,
    static_video_camera
)

# Workflow Manager engine (additive subsystem, Requirement 13)
from workflow_engine import api as workflow_engine_api
from workflow_engine import runtime as workflow_engine_runtime

# vLLM capability probe (vllm-triton-inference, Requirements 4.1, 4.2, 4.3,
# 8.3): the companion Triton_vLLM_Runtime and the Text_Generation_API router
# exist only on images whose build installed the vllm wheel (Dockerfile.jp6's
# VLLM_ENABLE layer). Images without vLLM (arm64 CPU, jp5-default, x86 variants)
# skip the import, the router registration, and the manager startup below —
# exactly the pre-feature startup sequence.
#
# llama.cpp capability probe (llamacpp-engine-support, Requirements 3.1, 3.2,
# 15.2): an image without the vllm wheel whose build installed the llama.cpp
# engine binary (Dockerfile.x86_64_nvidia) serves the same router from the
# llama.cpp runtime. available_engines() returns the vLLM answer as it was
# computed here before, so an image without the engine binary keeps its value,
# its router set and its startup sequence. The probe module imports the
# standard library only; the llamacpp_runtime package is imported inside
# start_llamacpp_runtime(), on an image that has the engine.
from utils import text_generation_engines
VLLM_AVAILABLE, LLAMACPP_AVAILABLE = text_generation_engines.available_engines(
    importlib.util.find_spec, os.access)
if VLLM_AVAILABLE and text_generation_engines.engine_binary_executable(os.access):
    # An image has one text-generation engine. With both present the probe
    # answers for vLLM alone, and this line says so.
    logger.error(
        "[LLAMACPP RUNTIME DISABLED] both the vllm package and the llama.cpp "
        "engine binary are present; only the vLLM runtime starts")
if VLLM_AVAILABLE or LLAMACPP_AVAILABLE:
    from endpoints import text_generation
# Rainier-VL target probe (rainier-vl-engine-support, Requirements 19.11,
# 20.1, 20.3): the Startup step of the JetPack 6 and of the JetPack 7 recipe
# names the station's target in DDA_RAINIER_TARGET, and the compose file
# hands the variable to this container. Every other recipe leaves it empty,
# so RAINIER_TARGET is None there, and such a station imports, registers and
# starts nothing of what stands under it below. The probe reads the
# environment and no file.
RAINIER_TARGET = text_generation_engines.rainier_target(os.environ)

import dao.sqlite_db.models as models
from dao.sqlite_db.sqlite_db_operations import SessionLocal, engine
from utils.camera_manager import disconnect_all_cameras, connect_camera
from utils.get_is_triton import get_is_triton
app = FastAPI()

app.middleware("http")(context_var_middleware)
app.add_middleware(CorrelationIdMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.add_exception_handler(RequestValidationError, request_validation_exception_handler)
app.add_exception_handler(HTTPException, http_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)
app.add_exception_handler(ValidationException, validation_exception_handler)
app.add_exception_handler(PipelineExecutionException, pipeline_execution_exception_handler)
app.add_exception_handler(PipelineSyntaxException, pipeline_syntax_exception_handler)
app.add_exception_handler(CapturedImageException, captured_image_exception_handler)
app.add_exception_handler(ImageNotFoundException, image_not_found_exception_handler)
app.add_exception_handler(GrpcException, grpc_exception_handler)
app.add_exception_handler(AravisCameraException, aravis_camera_exception_handler)

# Registered before the legacy routers so the workflow engine's fixed
# /workflows/registrations and /workflows/executions paths take precedence
# over the legacy /workflows/{workflowId} parameter route; behavior of the
# existing endpoints for real workflow ids is unchanged (Requirement 13.6).
app.include_router(workflow_engine_api.router)

app.include_router(image_source.router)
app.include_router(camera.router)
# Pin_API for the Static_Image_Camera (static-image-camera-source): pin /
# status / unpin routes backing the virtual camera's Pinned_Image.
app.include_router(static_image_camera.router)
# Video_Pin_API for the separate Static_Video_Camera (static-camera-video-
# loop): pin / status / unpin routes backing its looping Pinned_Video.
app.include_router(static_video_camera.router)
app.include_router(system.router)
app.include_router(feature_config.router)
app.include_router(workflow.router)
app.include_router(auth_info.router)
app.include_router(download_file.unauthenticated_router)
app.include_router(inference_result.router)
app.include_router(streams.router)
# Local_Login endpoints (portal-user-manager): intentionally carry no auth
# dependency — /local-auth/login and /local-auth/status must be reachable
# without credentials (exempt from authorize_request, task 9.4).
app.include_router(local_auth.router)
# Edge_MCP_Server (mcp-servers): GET /local-auth/whoami, POST /mcp and
# GET /mcp/status, behind authorize_request like every other API route.
app.include_router(local_auth.authenticated_router)
app.include_router(mcp_proxy.router)
# Health endpoint (edge-deploy-reliability, Defect B): unauthenticated like
# local_auth's router (exempt from authorize_request) — the docker healthcheck
# (healthcheck.py) probes GET /health without credentials, and the Greengrass
# Startup `compose up -d --wait` gates RUNNING on the resulting health.
app.include_router(health.router)
# Text_Generation_API: registered beside the existing routers only when the
# capability probe found the vllm wheel; vLLM-free images keep the
# pre-feature router set (Requirements 4.1, 8.3). An image with the llama.cpp
# engine registers it too (llamacpp-engine-support, Requirement 3.1).
if VLLM_AVAILABLE or LLAMACPP_AVAILABLE:
    app.include_router(text_generation.router)
# Reasoning_Settings_API (llamacpp-engine-support, Requirements 4.18, 4.19):
# the two routes of the device reasoning setting, only where llama.cpp is the
# image's text-generation engine. Every other image keeps its router set and
# answers 404 on these paths.
if LLAMACPP_AVAILABLE:
    from endpoints import text_generation_settings
    app.include_router(text_generation_settings.router)
# GPU power status (rainier-vl-engine-support, design DD19): the one route
# GET /system/gpu-power, which answers the last reading of the
# GPU_Power_Watch, only on a station whose recipe names a Rainier-VL target.
# Every other station keeps its router set and answers 404 on the path.
if RAINIER_TARGET is not None:
    from endpoints import gpu_power
    app.include_router(gpu_power.router)

# Quality Station HMI static bundle (quality-station-hmi, Requirement 6.7):
# serve the pre-built HMI single-page app same-origin with the API it
# consumes, so the kiosk browser needs nothing beyond static assets. The
# mount carries no auth dependency — static assets hold no secrets, and
# every data route the HMI calls still requires the Session_Token. Guarded
# by directory existence so devices without the HMI bundle behave
# byte-identically to today (no mount, no route changes).
HMI_DIST_DIR = os.environ.get(
    "HMI_DIST_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "hmi", "dist"),
)
if os.path.isdir(HMI_DIST_DIR):
    app.mount("/hmi", StaticFiles(directory=HMI_DIST_DIR, html=True), name="hmi")


def cleanup_workflow_digital_inputs():
    logger.info("Cleaning up digital input workflows")
    with SessionLocal() as session:
        for workflow in workflow_accessor.list_workflows_with_image_sources(session):
            if workflow.get("inputConfigurations"):
                terminate_digital_input_task(workflow)


# Bound on the SIGTERM shutdown cleanup (edge-deploy-reliability, Defect A):
# strictly below the compose stop_grace_period (120s) so the backend is never
# SIGKILLed mid-cleanup by Docker's stop timeout.
SHUTDOWN_CLEANUP_BUDGET_SECONDS = 20


@app.on_event("shutdown")
async def shutdown_event():
    def _cleanup():
        cleanup_workflow_digital_inputs()

        # On exit disconnect all cameras
        disconnect_all_cameras()

    try:
        await asyncio.wait_for(
            asyncio.get_event_loop().run_in_executor(None, _cleanup),
            timeout=SHUTDOWN_CLEANUP_BUDGET_SECONDS)
    except asyncio.TimeoutError:
        logger.warning(
            "Shutdown cleanup exceeded %ss budget; proceeding with shutdown "
            "(remaining cleanup is abandoned — the container is being torn "
            "down)", SHUTDOWN_CLEANUP_BUDGET_SECONDS)

def alembic_schema_migration():
    '''
        NOTE: ALEMBIC SPECIFIC LOGGING HAS BEEN DISABLED as it overrides the base logger for some reason. It's not meant
        to be a live-application process. It still logs to the main logger as the root logger will handle everything as 
        a catch-all dump. We can re-enable it if needed by uncommenting lines in alembic/env.py
    '''
    try:
         # # Create/Update Configuration DB
        alembic_cfg_cp = Config(constants.ALEMBIC_CONFIG_PATH, ini_section=constants.ALEMBIC_CP_DATABASE_INIT_SECTION)
        command.upgrade(alembic_cfg_cp, "head")
         # # Create/Update Inference Result Metadata DB
        alembic_cfg_metadata = Config(constants.ALEMBIC_CONFIG_PATH, ini_section=constants.ALEMBIC_METADATA_DATABASE_INIT_SECTION)
        command.upgrade(alembic_cfg_metadata, "head")
    except:
        logger.error("[UPGRADE FAILED]")
        logger.error(traceback.format_exc())

def on_startup():
    # # # [DDS-141] Permissions on writing to /aws_dda folder on the station
    dda_user_management_utils.setup_dda_users_and_groups()
  
    # # # DD-16305: Create image preview directory /aws_dda/image-capture/preview
    dda_user_management_utils.create_dda_user_directory(constants.IMAGE_CAPTURE_DIR)
    dda_user_management_utils.create_dda_user_directory(constants.DEFAULT_IMAGE_SAVE_DIR_PATH)
    try:
        db_migration.migrate()
    except:
        logger.error("[MIGRATION FAILED]")
        logger.error(traceback.format_exc())

    try:
        db_backfill.backfill()
    except:
        logger.error("[BACKFILL FAILED]")
        logger.error(traceback.format_exc())

    with SessionLocal() as session:
        workflows = workflow_accessor.list_workflows_with_image_sources(session)
        for workflow in workflows:
            # Update all configured workflow em config
            # Need this when there is em config change for backward compatibility
            if "imageSources" in workflow:
                utils.create_em_agent_config(workflow)

    # Create an entry in workflow metadata for each workflow if it does not already exist
    with SessionLocal() as session:
        all_workflow_ids = [workflow.workflowId for workflow in workflow_accessor.list_workflows(session)]
        workflow_metadata_ids = [entry.workflowId for entry in workflow_metadata_accessor.list_workflow_metadatas(session)]

        for workflow_id in all_workflow_ids:
            if workflow_id not in workflow_metadata_ids:
                workflow_metadata_entry = {"workflowId": workflow_id, "summaryStartTime": int(time.time())}
                workflow_metadata_accessor.create_workflow_metadata(session, workflow_metadata_entry)

    return None

def setup_triton():
    """
     Sets the env variable value for Triton after reading the value from file and stops lfv components if Triton is running
    """
    try:
        create_virtual_env()
        cp_model_conversion_files()
        os.environ["is_triton"] = "True"  # True by default
        from utils.edgemlsdk_trace_listener import EdgeMLSdkLoggingTraceListener

        logging_trace_listener = EdgeMLSdkLoggingTraceListener()
        emltriton_trace.add_trace_listener(logging_trace_listener)      
    except Exception as e:
        logger.error("[TRITON SETUP during startup FAILED]")
        logger.error(traceback.format_exc())

def start_gpu_power_watch():
    """
    Start the GPU_Power_Watch on a station whose recipe names a Rainier-VL
    target (rainier-vl-engine-support, design DD19, Requirements 19.6,
    19.11): one daemon thread that reads the GPU's power status once a
    second and takes a power transition that does not end as a Standstill.
    Then install the watch into the route GET /system/gpu-power, into the
    report path of the Triton model-load watchdog, which builds every
    document of the dda-model-status shadow, into the feature-config list
    with its start and stop answers and, where the Text_Generation_API
    router is registered, into that router, and return it. On every other
    station this returns None at once and imports nothing. Failures are
    contained: nothing is installed, the route answers `unknown`, no
    surface shows a Standstill, and the vision stack, the runtimes and
    every existing router start exactly as before (Requirement 20.3).
    """
    if RAINIER_TARGET is None:
        return None
    try:
        from dda_triton.gpu_power_watch import GpuPowerWatch
        from dda_triton import load_watchdog
        from utils import feature_configs_utils

        # What can fail stands before the setters, which only assign: a
        # start that fails installs nothing.
        watch = GpuPowerWatch(RAINIER_TARGET).start()
        gpu_power.set_watch(watch)
        load_watchdog.set_gpu_power_watch(watch)
        feature_configs_utils.set_gpu_power_watch(watch)
        if VLLM_AVAILABLE or LLAMACPP_AVAILABLE:
            text_generation.set_gpu_power_watch(watch)
        logger.info("GPU power watch started.")
        return watch
    except Exception:
        logger.error("[GPU POWER WATCH STARTUP FAILED]")
        logger.error(traceback.format_exc())
        return None


def start_vllm_runtime():
    """
    Start the companion Triton_vLLM_Runtime on vLLM-capable images: the
    VllmRuntimeManager plus its loopback model-control/generate server, then
    install the manager into the Text_Generation_API router and the
    feature-config status merge (Requirements 4.1, 4.2). Failures are
    contained: the vision stack and every existing router start exactly as
    before (Requirement 4.3).
    """
    if not VLLM_AVAILABLE:
        return None
    try:
        from vllm_runtime.manager import VllmRuntimeManager
        from vllm_runtime.server import VllmRuntimeServer
        from utils import feature_configs_utils

        manager = VllmRuntimeManager()
        vllm_server = VllmRuntimeServer(manager)
        vllm_server.start()
        text_generation.set_runtime(manager)
        feature_configs_utils.set_vllm_manager(manager)
        # Re-drive staged-but-unloaded models after a backend restart
        # (vllm-model-reload-after-backend-restart, design File 4 /
        # Decision 7). The import lives INSIDE this try block, after the
        # VLLM_AVAILABLE early return, so vLLM-free images never import
        # or construct the reconciler; a reconciler construction/start
        # failure is caught by the existing containment below.
        from vllm_runtime.reconciler import VllmReconciler
        VllmReconciler(manager).start()
        logger.info(
            "vLLM reconciler started (staged-model reload after restart).")
        logger.info("vLLM runtime manager started.")
        return vllm_server
    except Exception:
        logger.error("[VLLM RUNTIME STARTUP FAILED]")
        logger.error(traceback.format_exc())
        return None


def start_llamacpp_runtime():
    """
    Start the llama.cpp runtime on an image that has the llama.cpp engine
    binary and no vllm wheel (llamacpp-engine-support, Requirements 3.1,
    3.2): the LlamaCppRuntimeManager plus its loopback Control_Server, then
    install the manager into the Text_Generation_API router and the
    feature-config status merge, the two hooks the vLLM runtime uses. The
    manager gets the device reasoning setting, which reads its stored level
    here and is installed into the Reasoning_Settings_API router once the
    manager is (Requirements 4.16, 4.18). Last, with the Control_Server's
    port open and the manager installed, the manager starts the reload of
    the staged models on a thread of its own (Requirements 8.1, 8.6). On
    every other image this returns at once and imports nothing. Failures
    are contained: the vision stack and every existing router start
    exactly as before, and the text-generation and settings routes answer
    503 (Requirement 3.9). A start that is contained starts no reload.
    """
    if not LLAMACPP_AVAILABLE:
        return None
    try:
        from llamacpp_runtime.control_server import ControlServer
        from llamacpp_runtime.manager import LlamaCppRuntimeManager
        from llamacpp_runtime.reasoning_setting import ReasoningEffortSetting
        from utils import feature_configs_utils

        # A read that fails here leaves the default level in effect; the
        # load worker and the settings routes read the row again.
        reasoning_setting = ReasoningEffortSetting()
        reasoning_setting.ensure_loaded()
        manager = LlamaCppRuntimeManager(reasoning_setting=reasoning_setting)
        llamacpp_server = ControlServer(manager)
        llamacpp_server.start()
        text_generation.set_runtime(manager)
        feature_configs_utils.set_vllm_manager(manager)
        text_generation_settings.set_reasoning_setting(reasoning_setting)
        # The reload waits before its first load, so that the cleanup of a
        # model component that restarts with the LocalServer comes first.
        manager.start_reload()
        logger.info("llama.cpp runtime manager started.")
        return llamacpp_server
    except Exception:
        logger.error("[LLAMACPP RUNTIME STARTUP FAILED]")
        logger.error(traceback.format_exc())
        return None


def start_model_control_server():
    """
    Start the model-control listener on 127.0.0.1:8903: the loopback endpoint
    through which a vision model component's own Startup and Shutdown ask the
    backend to load and to unload its model, without a credential, also while
    the station's local login or token authentication is on. Failures are
    contained: the backend starts as before, and the scripts use the device
    API, as they do with a backend that has no listener.
    """
    try:
        from dda_triton.model_control_server import BackendOperations, ModelControlServer
        server = ModelControlServer(BackendOperations())
        server.start()
        return server
    except Exception as error:
        logger.error("[MODEL CONTROL SERVER STARTUP FAILED] %s; the model components' scripts "
                     "use the device API", error)
        logger.error(traceback.format_exc())
        return None


def setup_workflow_digital_inputs():
    logger.info("Setting up digital input workflows")
    with SessionLocal() as session:
        for workflow in workflow_accessor.list_workflows_with_image_sources(session):
            if workflow.get("inputConfigurations"):
                try:
                    if not get_is_triton():
                        create_digital_input_process(workflow)
                    else:
                        create_digital_input_thread(workflow)
                except Exception as err:
                    logger.error(f"Unable to start digital IO task {err}")

def connect_all_saved_cameras():
    logger.info("Establishing connection to saved cameras")
    with SessionLocal() as session:
        for camera_id in image_source_accessor.list_cameras_used_by_image_sources(session):
            try:
                connect_camera(camera_id)
            except AravisCameraException as e:
                logger.error(f"Unable to connect to camera {camera_id} {e}")


async def main():
    # Start capture task manager and FastAPI server
    loop = asyncio.get_event_loop()
    loop.create_task(capture_task_manager.run())

    if utils.is_authorization_enabled_on_station():
        logger.info("Local server starting up using SSL...")
        # nosec B104 — intentional LAN bind for an on-device edge appliance operator UI.
        # Port 5443 is TLS-protected AND gated by station authorization; no plaintext
        # traffic reaches this listener and only authorized callers may proceed.
        config = uvicorn.Config(app, host="0.0.0.0", port=5443, loop="asyncio", log_config="dda_logging/uvicorn_disable_logging.json", ssl_certfile=constants.DDA_LOCAL_SERVER_SSL_CERT, ssl_keyfile=constants.DDA_LOCAL_SERVER_SSL_KEY)  # nosec B104
    else:
        logger.info("Local server starting up...")
        # nosec B104 — intentional LAN bind for an on-device edge appliance operator UI.
        # This plaintext path is reachable ONLY when station authorization is disabled;
        # it is intentional for an on-device edge appliance serving the LAN UI.
        config = uvicorn.Config(app, host="0.0.0.0", port=5000, loop="asyncio", log_config="dda_logging/uvicorn_disable_logging.json")  # nosec B104
    server = uvicorn.Server(config)
    # AWAIT the server instead of detaching it as a task (edge-deploy-
    # reliability, deterministic shutdown): uvicorn installs its own
    # SIGTERM/SIGINT handlers and serve() RETURNS after the graceful
    # shutdown sequence (connection drain + lifespan shutdown, i.e. our
    # bounded shutdown_event) completes. When serve() was detached and the
    # process parked in loop.run_forever(), nothing ever stopped the loop
    # after shutdown finished, so on `docker stop` the process idled in
    # epoll until the stop_grace_period SIGKILL (exit 137 at exactly 120s).
    # Awaiting serve() makes main() — and run_until_complete below — return
    # as soon as the graceful shutdown is done.
    await server.serve()

if __name__ == "__main__":  # pragma: no cover
    # FIRST, before the backend forks any child: a forked child must not
    # share the main server's signal wakeup fd, or a signal the child
    # handles (vLLM's engine core on SIGTERM) runs the backend's own
    # shutdown handler (spec vllm-jp7-engine-lifecycle, Defect A).
    from utils import fork_signal_hygiene
    fork_signal_hygiene.install()
    triton_instance = TritonEdgeClient.get_instance()
    setup_triton()
    # Start schema migration using alembic tool
    alembic_schema_migration()

    # set up interrupts for digital inputs
    setup_workflow_digital_inputs()
    
    # connect to all stored cameras on app startup
    connect_all_saved_cameras()

    # add cleanup shutdown code to this function
    logger.info("Local server init.")
    on_startup()

    # Start the Workflow Manager watcher (own daemon thread). Failures are
    # contained inside start_workflow_engine: LocalServer and every
    # Pipeline_Configuration continue exactly as before (Requirement 13.6).
    workflow_engine_runtime.start_workflow_engine()

    # Start the GPU_Power_Watch before the runtimes (rainier-vl-engine-support,
    # design DD19). It is a no-op on every station whose recipe names no
    # Rainier-VL target, which run exactly the startup sequence of before
    # (Requirement 20.1). Contained: a watch that cannot be started leaves
    # GET /system/gpu-power at `unknown`, and LocalServer starts as before.
    gpu_power_watch = start_gpu_power_watch()

    # Start the companion vLLM runtime (no-op on images without the vllm
    # wheel — arm64 CPU, jp5-default, x86 — which run exactly the pre-feature
    # startup sequence, Requirement 8.3). Install the result into the /health
    # endpoint (edge-deploy-reliability, Defect B): only a genuinely started
    # runtime server (non-None) arms the 8901 reachability gate — a contained
    # startup failure (None, Requirement 4.3) never flips the backend
    # unhealthy, while a started-then-dead runtime does.
    vllm_server = start_vllm_runtime()
    # Start the llama.cpp runtime (no-op on every image without the llama.cpp
    # engine binary, and on an image with the vllm wheel). An image starts at
    # most one of the two, so the health gate covers whichever started: the
    # Control_Server has the host and port the gate's probe reads
    # (llamacpp-engine-support, Requirements 3.1, 3.2, 3.9).
    llamacpp_server = start_llamacpp_runtime()
    health.set_vllm_server(vllm_server or llamacpp_server)
    # Start the Triton model-load watchdog (triton-model-cleanup-wedge D6):
    # wedge detection and the default-on self-heal. Triton devices only, and
    # contained: LocalServer starts as before if it cannot be started.
    try:
        from dda_triton.load_watchdog import start_model_load_watchdog
        start_model_load_watchdog()
    except Exception:
        logger.exception("Triton model-load watchdog could not be started; LocalServer runs without it")

    # Start the Edge_MCP_Server supervisor (mcp-servers): it runs the MCP
    # child when McpServerEnabled is true. Contained like the watchdog
    # above: LocalServer starts as before if it cannot be started.
    mcp_supervisor = None
    try:
        import mcp_edge
        mcp_supervisor = mcp_edge.start_supervisor(
            backend_base_url=("https://127.0.0.1:5443"
                              if utils.is_authorization_enabled_on_station()
                              else "http://127.0.0.1:5000"),
            # The token means "the text-generation API is present", whichever
            # engine serves it (llamacpp-engine-support).
            features={"vllm"} if VLLM_AVAILABLE or LLAMACPP_AVAILABLE else set(),
            component_version=system.get_local_server_component_version())
    except Exception:
        logger.exception("MCP supervisor could not be started; LocalServer runs without it")

    # Start the model-control listener last, before the device API's server,
    # so that a model component's script that finds it finds a full backend.
    model_control_server = start_model_control_server()

    # Run the server to completion. main() awaits uvicorn's serve(), which
    # returns once the SIGTERM-triggered graceful shutdown (including the
    # bounded shutdown_event cleanup) has finished — no run_forever(): the
    # loop must stop when the server is done so the process can exit inside
    # the compose stop_grace_period instead of being SIGKILLed (exit 137).
    loop = asyncio.get_event_loop()
    # Give the text-generation bridge the loop that serves the device API. On
    # it the bridge runs the generate route's function for the workflow engine
    # while the station's local login or token authentication is on.
    try:
        from endpoints import text_generation_bridge
        text_generation_bridge.set_api_loop(loop)
    except Exception:
        logger.error("[TEXT GENERATION BRIDGE SETUP FAILED] the workflow engine sends its "
                     "text-generation requests to the device API")
        logger.error(traceback.format_exc())
    exit_code = 0
    try:
        loop.run_until_complete(main())
    except Exception:
        logger.error("[LOCAL SERVER CRASHED]")
        logger.error(traceback.format_exc())
        exit_code = 1
    finally:
        # Stop the companion vLLM runtime server (bounded internally); the
        # loaded engine's worker threads/processes die with the process.
        if vllm_server is not None:
            try:
                vllm_server.stop()
            except Exception:
                logger.error(traceback.format_exc())
        # Stop the llama.cpp runtime: its Control_Server first, so that no
        # load is requested any more, then every engine process. The engines
        # are processes of their own, which os._exit below would leave
        # running. shutdown() is bounded: every engine is signalled, and one
        # that still runs after the stop grace period is killed
        # (llamacpp-engine-support, Requirement 3.10).
        if llamacpp_server is not None:
            try:
                llamacpp_server.stop()
            except Exception:
                logger.error(traceback.format_exc())
            try:
                llamacpp_server.manager.shutdown()
            except Exception:
                logger.error(traceback.format_exc())
        # Stop the model-control listener (bounded: its thread is joined for
        # at most 10 s).
        if model_control_server is not None:
            try:
                model_control_server.stop()
            except Exception:
                logger.error(traceback.format_exc())
        # Stop the MCP child (SIGTERM, then SIGKILL after 10 s).
        if mcp_supervisor is not None:
            try:
                mcp_supervisor.stop()
            except Exception:
                logger.error(traceback.format_exc())
        # Close loop to prevent the resource leak.
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()
        except Exception:
            logger.error(traceback.format_exc())
        logger.info("Local server shutdown complete; exiting.")
        # Deterministic exit (edge-deploy-reliability): every cleanup the app
        # owns has already run (bounded shutdown_event, uvicorn connection
        # drain, vLLM runtime stop, asyncgens, loop close). A plain return
        # would now hang in interpreter teardown: the loaded vLLM engine,
        # Triton client and torch/NCCL leave NON-DAEMON threads (140+
        # observed on JP6) and child processes that block threading/
        # multiprocessing atexit joins far past the 120s stop grace window —
        # the incident's exit-137-at-exactly-120s shape. os._exit skips that
        # teardown and ends the process immediately with the correct code.
        logging.shutdown()
        os._exit(exit_code)  # pylint: disable=protected-access

