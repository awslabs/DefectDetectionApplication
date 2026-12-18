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

"""Workflow engine endpoints under /workflows (Requirement 9.1).

New, additive routes for Workflow_Component registrations — distinct
from the pre-existing Pipeline_Configuration routes that also live under
``/workflows`` (list/run/etc. in ``endpoints/workflow.py``), which are
not modified:

- ``GET  /workflows/registrations`` — list discovered registrations
- ``GET  /workflows/registrations/{registration_id}`` — one registration
  with its executions (status)
- ``GET  /workflows/registrations/{registration_id}/executions`` — the
  most recent runs of one registration, newest first, bounded by
  ``limit`` (HMI polling, quality-station-hmi Requirement 3.6)
- ``GET  /workflows/registrations/{registration_id}/clips`` — the clips
  published for the registration's workflow, newest first
  (deployed-workflow-clip-playback Requirement 3)
- ``POST /workflows/registrations/{registration_id}/trigger`` — trigger a
  run; invalid registrations are rejected (never runnable, 13.3)
- ``POST /workflows/registrations/{registration_id}/triggers/disable`` and
  ``.../triggers/enable`` — switch the MQTT and OPC UA triggers of the
  registration's workflow off or on on this device (``trigger_switch``)
- ``GET  /workflows/executions/{execution_id}`` — run status

The fixed ``registrations``/``executions`` path segments cannot collide
with real Pipeline_Configuration ids: this router is registered before
the legacy workflow router so its fixed paths take precedence over the
legacy ``/workflows/{workflowId}`` parameter route, whose behavior for
every actual workflow id is unchanged.
"""

import logging
import os
import time
from typing import List, Optional

from fastapi import Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from dao.sqlite_db.sqlite_db_operations import SessionLocal
from endpoints.route.access_log_router import get_api_router
from workflow_engine import executor, run_artifacts, runtime
from workflow_engine.clips import store as clip_store
from workflow_engine.continuous_runner import STATE_PAUSED as CONTINUOUS_PAUSED
from workflow_engine.discovery import (
    ACTIVE_STATUSES,
    STATUS_REGISTERED,
    WORKFLOW_FILE,
)
from workflow_engine.models import WorkflowExecution, WorkflowRegistration
from workflow_engine.trigger_runtime import redact_signed_query, redacted_run_view
from workflow_engine.trigger_switch import TriggerSwitchUnavailable
from workflow_engine.watcher import new_execution_id

logger = logging.getLogger(__name__)

router = get_api_router()

#: Initial status of a triggered run; the WorkflowExecutor (task 12.3)
#: picks pending executions up through the executor hook.
EXECUTION_STATUS_PENDING = "pending"

#: The prefix of the 409 detail refusing a manual trigger of a continuous
#: workflow that is not paused (rtsp-rtmp-stream-cameras Requirement 11.7).
#: The detail stays a string, as every other 409 here, so existing clients
#: render it unchanged.
CONTINUOUS_WORKFLOW_RUNNING = "CONTINUOUS_WORKFLOW_RUNNING"
#: The Continuous status ``state`` in which a manual trigger is accepted.
CONTINUOUS_STATE_PAUSED = CONTINUOUS_PAUSED


# Dependency (mirrors endpoints/workflow.py)
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _registration_name(registration: WorkflowRegistration) -> str:
    """Human-friendly workflow name for a registration, or None.

    Read from the deployed ``manifest.json`` (``workflowName``, written by the
    Portal packager) at serve time so no schema/migration is needed. Returns
    None for packages built before the field existed (or on any read error);
    the UI falls back to the workflowId in that case.
    """
    try:
        import json

        manifest_path = os.path.join(registration.artifact_path, "manifest.json")
        with open(manifest_path, encoding="utf-8") as fh:
            name = json.load(fh).get("workflowName")
        # Guard against empty strings / non-strings so the UI fallback triggers.
        return name if isinstance(name, str) and name.strip() else None
    except Exception:
        return None


def registration_to_dict(registration: WorkflowRegistration) -> dict:
    payload = {
        "registrationId": registration.id,
        "workflowId": registration.workflow_id,
        "name": _registration_name(registration),
        "version": registration.version,
        "arch": registration.arch,
        "artifactPath": registration.artifact_path,
        "status": registration.status,
        "registeredAt": registration.registered_at,
    }
    if registration.status != STATUS_REGISTERED:
        payload["invalidReason"] = runtime.invalid_reason(registration.id)
    # Workflow debug mode (workflow-debug-mode R2.7; additive): whether a
    # debug session is active for this workflow on this device and when it
    # expires. Absent while the Debug_Agent is not running, so the payload
    # is exactly the pre-feature one then.
    debug = _debug_status(registration.workflow_id)
    if debug is not None:
        payload["debug"] = debug
    # Trigger switch (additive): present only for a registration whose MQTT
    # or OPC UA triggers are subscribed, so every other payload is exactly
    # the pre-feature one.
    trigger_switch = _trigger_switch_status(registration.id)
    if trigger_switch is not None:
        payload["triggerSwitch"] = trigger_switch
    return payload


def _trigger_switch_status(registration_id: str):
    """The registration's ``triggerSwitch`` document, or ``None``;
    contained so the registrations API never fails over the switch."""
    try:
        return runtime.trigger_switch_status(registration_id)
    except Exception:  # noqa: BLE001 - additive field, never a 500
        logger.debug(
            "Trigger switch status of registration %s unavailable",
            registration_id, exc_info=True,
        )
        return None


def _debug_status(workflow_id: str):
    """``{active, expiresAt}`` from the Debug_Agent's status, or ``None``
    without an agent; contained so the registrations API never fails over
    telemetry."""
    try:
        from workflow_engine.telemetry.debug.agent import debug_status_for

        return debug_status_for(workflow_id)
    except Exception:  # noqa: BLE001 - additive field, never a 500
        return None


def execution_to_dict(execution: WorkflowExecution) -> dict:
    return {
        "executionId": execution.id,
        "registrationId": execution.registration_id,
        "status": execution.status,
        "startedAt": execution.started_at,
        "finishedAt": execution.finished_at,
        "failingNodeId": execution.failing_node_id,
        "error": execution.error,
        # Run observability (additive; existing keys above unchanged).
        "hasImageResults": bool(execution.has_image_results),
        "captureId": execution.capture_id,
        "outputDir": execution.output_dir,
    }


@router.get("/workflows/registrations")
def list_workflow_registrations(
    includeInactive: bool = False, db: Session = Depends(get_db)
) -> List[dict]:
    """The Workflow_Component registrations discovered on this device.

    By default only active registrations (statuses ``registered`` and
    ``invalid``) are returned — retired rows (``removed``/``superseded``,
    stale-workflow-registrations bugfix) are filtered out so the
    deployed-workflows view reflects what is actually deployed. Pass
    ``includeInactive=true`` to also return retired registrations, whose
    execution history stays reachable here and via the detail route.
    """
    query = db.query(WorkflowRegistration)
    if not includeInactive:
        query = query.filter(WorkflowRegistration.status.in_(ACTIVE_STATUSES))
    registrations = query.order_by(
        WorkflowRegistration.workflow_id, WorkflowRegistration.version
    ).all()
    return [registration_to_dict(registration) for registration in registrations]


def _get_registration_or_404(
    registration_id: str, db: Session
) -> WorkflowRegistration:
    registration = db.get(WorkflowRegistration, registration_id)
    if registration is None:
        raise HTTPException(
            status_code=404,
            detail=f"Workflow registration '{registration_id}' was not found",
        )
    return registration


@router.get("/workflows/registrations/{registration_id}")
def get_workflow_registration(
    registration_id: str, db: Session = Depends(get_db)
) -> dict:
    """One registration plus its executions (workflow status)."""
    registration = _get_registration_or_404(registration_id, db)
    executions = (
        db.query(WorkflowExecution)
        .filter(WorkflowExecution.registration_id == registration_id)
        .all()
    )
    payload = registration_to_dict(registration)
    payload["executions"] = [execution_to_dict(execution) for execution in executions]
    # Trigger_Health surfacing (Requirements 9.1, 9.2): additive field,
    # omitted entirely for trigger-less registrations (or when the trigger
    # subsystem is not running) so their responses stay byte-identical.
    health = runtime.trigger_health(registration_id)
    if health:
        payload["triggerHealth"] = health
    return payload


#: Bounds for the recent-executions ``limit`` query parameter (HMI polling,
#: Requirement 3.6): out-of-range values are clamped rather than rejected so
#: the route never fails on a malformed-but-parseable limit.
EXECUTIONS_LIMIT_DEFAULT = 10
EXECUTIONS_LIMIT_MIN = 1
EXECUTIONS_LIMIT_MAX = 50
#: How many of the newest Notable_Run ids the ``notable`` filter considers.
NOTABLE_IDS_MAX = 500


@router.get("/workflows/registrations/{registration_id}/executions")
def list_registration_executions(
    registration_id: str,
    limit: int = EXECUTIONS_LIMIT_DEFAULT,
    notable: bool = False,
    db: Session = Depends(get_db),
) -> List[dict]:
    """Most recent executions of one registration, newest first.

    Additive route for bounded run polling (Requirement 3.6): returns
    executions of this registration only, ordered ``started_at`` DESC with
    ``id`` DESC as tiebreak, at most ``limit`` entries (default 10, clamped
    to 1..50). Reuses ``execution_to_dict`` — no new response shape. 404
    for an unknown registration. No existing route or shape changes.

    ``notable=true`` (rtsp-rtmp-stream-cameras Requirement 16.2) keeps only
    the Notable_Runs of a continuous workflow: those that failed, sent an
    output, or recorded an event gate transition. It is empty for any
    other registration.
    """
    _get_registration_or_404(registration_id, db)
    bounded_limit = max(
        EXECUTIONS_LIMIT_MIN, min(limit, EXECUTIONS_LIMIT_MAX)
    )
    query = db.query(WorkflowExecution).filter(
        WorkflowExecution.registration_id == registration_id
    )
    if notable:
        # Newest first; a bounded id list keeps the query well under
        # SQLite's bound-parameter limit.
        notable_ids = runtime.notable_execution_ids(registration_id)[:NOTABLE_IDS_MAX]
        if not notable_ids:
            return []
        query = query.filter(WorkflowExecution.id.in_(notable_ids))
    executions = (
        query
        .order_by(
            WorkflowExecution.started_at.desc(), WorkflowExecution.id.desc()
        )
        .limit(bounded_limit)
        .all()
    )
    return [execution_to_dict(execution) for execution in executions]


#: Bounds for the clip list's ``limit`` query parameter
#: (deployed-workflow-clip-playback Requirement 3.3): clamped, as the
#: executions route clamps its own. The maximum is the ceiling the
#: retention pass keeps a clip folder within.
CLIPS_LIMIT_MIN = 1
CLIPS_LIMIT_MAX = CLIPS_LIMIT_DEFAULT = clip_store.MAX_CLIPS_PER_WORKFLOW


def clip_to_dict(clip: clip_store.Clip, upload: Optional[dict] = None) -> dict:
    """One entry of the clip list: the validated fields of the clip's
    record in the record's shape, without ``schema`` and ``workflowId``,
    and ``publishedAt``, the modification time of the record in epoch
    milliseconds (Requirement 3.2). ``faceBlur`` passes through as the
    producer recorded it (Requirement 10.4).

    ``upload`` is what the clip uploader says about the clip while it is
    configured: ``state``, ``uploadedAt`` and a ``reason`` when there is
    one, never the bucket or the key (Requirement 18.2). Without it the
    entry has no ``upload``."""
    payload = {
        key: value for key, value in clip.record.items()
        if key not in ("schema", "workflowId")
    }
    payload["publishedAt"] = clip.published_at_ms
    if upload is not None:
        payload["upload"] = upload
    return payload


def _clip_folder_view(workflow_id: str):
    """The view of the workflow's clip folder, or ``None``; contained so
    that nothing in a clip folder makes the list route answer 500
    (Requirements 3.5, 11.3)."""
    try:
        return clip_store.get_store().view(workflow_id)
    except Exception:  # noqa: BLE001 - an empty list, never a 500
        logger.exception(
            "The clip folder of workflow %r could not be read", workflow_id
        )
        return None


def _clip_storage():
    """``{limitBytes, usedBytes}`` of the clip folder, or ``None`` when
    the housekeeping cannot say; contained as the view above."""
    try:
        return runtime.clip_storage()
    except Exception:  # noqa: BLE001 - additive field, never a 500
        logger.exception("The clip folder's bound and usage are unavailable")
        return None


def _clip_uploads(clips) -> list:
    """What the clip uploader says about each of ``clips``, in their
    order; ``None`` for each while the upload is not configured, and
    when the uploader cannot say (Requirements 15.3 and 18.2). Contained
    as the two reads above: the list is the same with the uploader
    absent, off, on or failing."""
    uploads = None
    try:
        uploads = runtime.clip_uploads(clips)
    except Exception:  # noqa: BLE001 - additive field, never a 500
        logger.exception("The upload state of the clips is unavailable")
    if not isinstance(uploads, list) or len(uploads) != len(clips):
        return [None] * len(clips)
    return uploads


@router.get("/workflows/registrations/{registration_id}/clips")
def list_registration_clips(
    registration_id: str,
    limit: int = CLIPS_LIMIT_DEFAULT,
    db: Session = Depends(get_db),
) -> dict:
    """The clips published for the registration's workflow, newest first
    (deployed-workflow-clip-playback Requirement 3).

    Clips belong to the workflow, not to one version of it: every
    registration of a workflow lists the same clips, and each entry names
    the registration that made it. The folder that is read is named by
    the ``workflow_id`` of the registration's database row, never by a
    value of the request (Requirement 5.1).

    ``clips`` holds the newest ``limit`` published clips (default 2000,
    clamped to 1..2000), ordered by ``startTs`` and then ``clipId``,
    both descending. ``total`` is the number of published clips in the
    folder, ``skipped`` the number of records that are not listed, and
    ``storage`` the bound on the clip folder and the bytes in use as the
    last housekeeping pass counted them. While the clip uploader is
    configured, each entry carries ``upload`` (Requirement 18.2). 404 for
    an unknown registration. A workflow without a clip folder answers 200
    with an empty list.
    """
    registration = _get_registration_or_404(registration_id, db)
    view = _clip_folder_view(registration.workflow_id)
    clips = view.clips if view is not None else ()
    bounded_limit = max(CLIPS_LIMIT_MIN, min(limit, CLIPS_LIMIT_MAX))
    listed = clips[:bounded_limit]
    return {
        "workflowId": registration.workflow_id,
        "total": len(clips),
        "clips": [
            clip_to_dict(clip, upload)
            for clip, upload in zip(listed, _clip_uploads(listed))
        ],
        "skipped": view.skipped if view is not None else 0,
        "storage": _clip_storage(),
    }


@router.post("/workflows/registrations/{registration_id}/trigger")
def trigger_workflow(registration_id: str, db: Session = Depends(get_db)) -> dict:
    """Trigger a run of a registered workflow.

    Creates a WorkflowExecution with status ``pending`` and hands it to
    the executor hook (implemented by task 12.3). Invalid registrations
    can never be run (Requirements 9.1, 13.3).
    """
    registration = _get_registration_or_404(registration_id, db)
    if registration.status != STATUS_REGISTERED:
        reason = runtime.invalid_reason(registration_id)
        detail = (
            f"Workflow registration '{registration_id}' is invalid and cannot "
            f"be run"
        )
        if reason:
            detail += f": {reason}"
        raise HTTPException(status_code=409, detail=detail)

    # A continuous workflow runs on its own Sampling_Ticks; a manual run is
    # accepted only while it is paused (rtsp-rtmp-stream-cameras
    # Requirement 11.7). Registrations without a continuous stream node
    # have no continuous status and trigger exactly as before.
    continuous = runtime.continuous_status(registration_id)
    if continuous is not None and continuous.get("state") != CONTINUOUS_STATE_PAUSED:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{CONTINUOUS_WORKFLOW_RUNNING}: workflow registration "
                f"'{registration_id}' processes its stream camera "
                f"continuously; pause it before triggering a run manually"
            ),
        )

    execution = WorkflowExecution(
        id=new_execution_id(),
        registration_id=registration_id,
        started_at=int(time.time()),
        status=EXECUTION_STATUS_PENDING,
    )
    db.add(execution)
    db.commit()
    db.refresh(execution)

    executor.dispatch(execution.id)
    return execution_to_dict(execution)


def _continuous_or_404(registration_id: str, status) -> dict:
    if status is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Workflow registration '{registration_id}' does not process "
                f"a stream camera continuously"
            ),
        )
    return status


@router.get("/workflows/registrations/{registration_id}/continuous")
def get_continuous_status(registration_id: str, db: Session = Depends(get_db)) -> dict:
    """The Continuous status of a registration whose stream node runs in
    ``continuous`` mode (rtsp-rtmp-stream-cameras Requirements 11.6, 11.11,
    12.5): its state, the configured and effective rates, the counters, the
    camera's Stream_Health, ``pausedAtMs`` and ``modelReadiness``. 404 for
    any other registration.

    The state is ``running``, ``paused``, ``waiting_for_stream`` or
    ``waiting_for_model``, in the precedence paused > waiting_for_stream >
    waiting_for_model > running. ``modelReadiness`` is the model wait the
    runner is holding for (``model``, ``tritonModel``, ``state``,
    ``reason``, ``sinceMs``, ``stalled``), or null when every model the
    workflow uses is READY."""
    _get_registration_or_404(registration_id, db)
    return _continuous_or_404(registration_id, runtime.continuous_status(registration_id))


@router.post("/workflows/registrations/{registration_id}/continuous/pause")
def pause_continuous_workflow(registration_id: str, db: Session = Depends(get_db)) -> dict:
    """Pause a continuous workflow (Requirement 11.6). The pause persists
    across backend restarts until resumed; while paused, a manual trigger
    is accepted (Requirement 11.7)."""
    _get_registration_or_404(registration_id, db)
    manager = runtime.get_continuous_manager()
    return _continuous_or_404(
        registration_id, manager.pause(registration_id) if manager is not None else None)


@router.post("/workflows/registrations/{registration_id}/continuous/resume")
def resume_continuous_workflow(registration_id: str, db: Session = Depends(get_db)) -> dict:
    """Resume a paused continuous workflow (Requirement 11.6)."""
    _get_registration_or_404(registration_id, db)
    manager = runtime.get_continuous_manager()
    return _continuous_or_404(
        registration_id, manager.resume(registration_id) if manager is not None else None)


def _request_actor(request: Request) -> Optional[str]:
    """The account name the request was authorized as, recorded with a
    switch-off; None under open access."""
    decision = getattr(request.state, "auth_decision", None)
    if decision is None or getattr(decision, "source", None) == "anonymous":
        return None
    username = getattr(decision, "username", None)
    return username if isinstance(username, str) and username else None


def _set_triggers_enabled(
    registration_id: str, enabled: bool, request: Request, db: Session
) -> dict:
    _get_registration_or_404(registration_id, db)
    manager = runtime.get_trigger_manager()
    try:
        status = (
            manager.set_triggers_enabled(
                registration_id, enabled, actor=_request_actor(request))
            if manager is not None else None
        )
    except TriggerSwitchUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if status is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Workflow registration '{registration_id}' has no MQTT or "
                f"OPC UA triggers subscribed on this device"
            ),
        )
    return status


@router.post("/workflows/registrations/{registration_id}/triggers/disable")
def disable_workflow_triggers(
    registration_id: str, request: Request, db: Session = Depends(get_db)
) -> dict:
    """Switch off the MQTT and OPC UA triggers of the registration's
    workflow on this device, without a deployment (``trigger_switch``).
    Every later firing is discarded, and so is an activation still queued;
    the run in flight finishes and manual runs stay possible. The switch
    belongs to the workflow id, so it applies to every version of the
    workflow, and it persists across restarts until the triggers are
    switched on again. Idempotent. Returns the ``triggerSwitch`` document;
    404 for a registration without subscribed triggers, 503 when the
    switch cannot be saved."""
    return _set_triggers_enabled(registration_id, False, request, db)


@router.post("/workflows/registrations/{registration_id}/triggers/enable")
def enable_workflow_triggers(
    registration_id: str, request: Request, db: Session = Depends(get_db)
) -> dict:
    """Switch the MQTT and OPC UA triggers of the registration's workflow
    back on on this device. Firings discarded while they were off are not
    replayed. The ``WorkflowDisabled`` component configuration is
    independent: while it disables the workflow, its triggers start no
    runs (``configurationDisabled`` in the returned document). Idempotent;
    404 and 503 as for ``.../triggers/disable``."""
    return _set_triggers_enabled(registration_id, True, request, db)


@router.get("/workflows/executions/{execution_id}")
def get_workflow_execution(
    execution_id: str, db: Session = Depends(get_db)
) -> dict:
    """Status of one workflow run."""
    execution = db.get(WorkflowExecution, execution_id)
    if execution is None:
        raise HTTPException(
            status_code=404,
            detail=f"Workflow execution '{execution_id}' was not found",
        )
    return execution_to_dict(execution)


def _get_execution_or_404(execution_id: str, db: Session) -> WorkflowExecution:
    execution = db.get(WorkflowExecution, execution_id)
    if execution is None:
        raise HTTPException(
            status_code=404,
            detail=f"Workflow execution '{execution_id}' was not found",
        )
    return execution


def _base_output_artifact_exists(
    execution: WorkflowExecution, node_images: list
) -> bool:
    """True when the run's base output artifact — the file the
    ``.../output-image`` route serves — actually exists on disk.

    ``run_artifacts.base_output_image_path`` falls back to any non-overlay
    ``.jpg`` in the run's ``output_dir``, which includes the
    ``{capture_id}.node.{nodeId}.{port}.jpg`` inference-node frames. Those
    are surfaced as their own ``node`` entries, so a resolution that landed
    on one of them means the run has node frames and no base output image
    (vlm-bedrock-parity Requirement 4.3)."""
    resolved = run_artifacts.base_output_image_path(
        execution.output_dir, execution.capture_id
    )
    if not resolved:
        return False
    node_names = {
        "{0}.node.{1}.{2}.jpg".format(
            execution.capture_id, entry["nodeId"], entry["port"]
        )
        for entry in node_images
    }
    return os.path.basename(resolved) not in node_names


@router.get("/workflows/executions/{execution_id}/results")
def get_workflow_execution_results(
    execution_id: str, db: Session = Depends(get_db)
) -> dict:
    """Viewable-image metadata for a run (Requirements 4.1, 5.1, 5.2;
    vlm-bedrock-parity Requirement 4.3).

    ``hasImageResults`` mirrors whether the run produced viewable images —
    a routed terminal capture (File_Output_Node) or persisted
    inference-node frames — so the "View results" link appears exactly when
    viewable images exist (Property 7). When there are no image results the
    payload is empty-but-200; the base image is served separately (see
    ``download_file`` ``.../output-image``), each node frame via
    ``.../node-image?nodeId=&port=``, and the overlay mask via
    ``.../overlay``. 404 for an unknown execution (R4.6).

    ``images`` lists what actually exists on disk: the
    ``{"kind": "output"}`` entry only when the run's base output artifact
    is present (its ``hasOverlayImage`` says whether ``.../overlay-image``
    has a server-rendered overlay to serve), followed by one additive
    ``{"kind": "node", "nodeId", "port"}`` entry per persisted
    inference-node frame (``run_artifacts.list_node_images``, port-generic
    so ``bedrock_inference`` and ``llm_inference`` surface identically).
    A node-image-only run therefore no longer reports an ``output`` entry
    with no file behind it. Existing consumers ignore unknown kinds."""
    execution = _get_execution_or_404(execution_id, db)
    if not execution.has_image_results:
        return {"hasImageResults": False, "captureId": None, "images": []}
    node_images = run_artifacts.list_node_images(
        execution.output_dir, execution.capture_id
    )
    images = []
    if _base_output_artifact_exists(execution, node_images):
        images.append(
            {
                "kind": "output",
                "hasOverlay": run_artifacts.overlay_artifact_exists(
                    execution.output_dir, execution.capture_id
                ),
                # The server-rendered overlay (detection boxes) served by
                # ``.../overlay-image``; ``hasOverlay`` keeps its broader
                # "overlay or mask" meaning (run-detection-visibility 4.4).
                "hasOverlayImage": run_artifacts.overlay_image_path(
                    execution.output_dir, execution.capture_id
                )
                is not None,
            }
        )
    for entry in node_images:
        images.append(
            {
                "kind": "node",
                "nodeId": entry["nodeId"],
                "port": entry["port"],
                "hasOverlay": False,
            }
        )
    return {
        "hasImageResults": True,
        "captureId": execution.capture_id,
        "images": images,
    }


@router.get("/workflows/executions/{execution_id}/overlay")
def get_workflow_execution_overlay(
    execution_id: str, db: Session = Depends(get_db)
) -> dict:
    """The run's mask overlay as base64 + chroma-key background
    (Requirements 4.2, 5.4, 5.7).

    Returns ``{maskImage, maskBackground}`` in the exact shape the existing
    on-device overlay pipeline consumes (``getMaskImageProp`` /
    ``setupMaskImage``), so the results view reuses the mask-capable image
    component unchanged (design §5.1). ``maskImage`` is ``null`` when the
    run produced no mask (the toggle is then hidden). Best-effort: missing
    or malformed artifacts yield a null mask, never a 500 (R5.7). 404 for
    an unknown execution (R4.6)."""
    execution = _get_execution_or_404(execution_id, db)
    return run_artifacts.read_mask_overlay(
        execution.output_dir, execution.capture_id
    )


@router.get("/workflows/executions/{execution_id}/log")
def get_workflow_execution_log(
    execution_id: str, db: Session = Depends(get_db)
) -> PlainTextResponse:
    """The run's Run_Log as ``text/plain`` (Requirements 4.3, 4.6, 6.4).

    Returns the captured log text so the on-device log viewer can render it
    scrollable/copyable (R6). When the run has no ``log_path`` yet, the file
    is missing/empty, or a read error occurs, the body is an empty
    ``200`` — the frontend shows an explanatory empty state rather than an
    error (R6.4). Reading is best-effort (see
    ``run_artifacts.read_run_log``): a read failure yields an empty body,
    never a 500. 404 only for an unknown execution (R4.6). The served text has
    any signed query values masked (Item 5 Layer A), so an earlier run's
    ``tags:`` line is served masked; every other byte is unchanged."""
    execution = _get_execution_or_404(execution_id, db)
    return PlainTextResponse(
        redact_signed_query(run_artifacts.read_run_log(execution.log_path)))


@router.get("/workflows/registrations/{registration_id}/graph")
def get_workflow_registration_graph(
    registration_id: str, db: Session = Depends(get_db)
) -> dict:
    """The registration's Workflow_Definition graph (Requirements 4.4, 4.6).

    Returns the parsed ``workflow.json`` (nodes with positions +
    connections) from the registration's artifact set, sufficient to render
    the run-status graph mirror (design §5.3). 404 when the registration is
    unknown, and — because a graph the frontend cannot render is a
    not-found condition, never a server error — also 404 when the artifact
    set's ``workflow.json`` is missing or malformed (R4.6, best-effort via
    ``run_artifacts.read_workflow_graph``)."""
    registration = _get_registration_or_404(registration_id, db)
    graph_path = os.path.join(registration.artifact_path, WORKFLOW_FILE)
    graph = run_artifacts.read_workflow_graph(graph_path)
    if graph is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Workflow graph for registration '{registration_id}' "
                f"was not found or is unreadable"
            ),
        )
    return graph


@router.get("/workflows/executions/{execution_id}/node-status")
def get_workflow_execution_node_status(
    execution_id: str, db: Session = Depends(get_db)
) -> dict:
    """The run's per-node status map (Requirements 4.5, 4.6).

    Returns the ``{nodeId: {status, detail?}}`` map parsed from
    ``node_status_json`` so the run-status graph can color each node
    (design §5.3). A run that recorded no per-node status (``None``/empty/
    malformed payload) yields an empty map with a 200 — best-effort via
    ``run_artifacts.parse_node_status``, never a 500. 404 only for an
    unknown execution (R4.6)."""
    execution = _get_execution_or_404(execution_id, db)
    return run_artifacts.parse_node_status(execution.node_status_json)


@router.get("/workflows/executions/{execution_id}/metadata")
def get_workflow_execution_metadata(
    execution_id: str, db: Session = Depends(get_db)
) -> dict:
    """The run's metadata JSON (Requirements 4.1, 4.2, 4.3, 5.3).

    Returns the parsed ``{output_dir}/{capture_id}.json`` written by the
    pipeline executor — the run's final tag values, including each llm
    node's ``generated_text``/``error`` and Bedrock's merged
    ``is_anomalous``/``confidence`` fields — so the run-status graph's
    output preview card can render LLM text and Bedrock fields (R4.1).
    Best-effort via ``run_artifacts.read_run_metadata``: a missing
    ``output_dir``/``capture_id``, a missing/unreadable file, malformed
    JSON, or a non-object top level yields ``{}`` with a 200, never a 500
    (R4.2). 404 only for an unknown execution (R4.3). Additive route: no
    existing route or response shape changes (R5.3). The ``trigger`` section is
    served with its signed query values masked (Item 5 Layer A), so a run
    recorded before the upgrade is also served masked; every other field is
    unchanged."""
    execution = _get_execution_or_404(execution_id, db)
    return redacted_run_view(run_artifacts.read_run_metadata(
        execution.output_dir, execution.capture_id
    ))
