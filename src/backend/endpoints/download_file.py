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
import io
import json
import os
import zipfile
import time
from datetime import datetime
from fastapi import APIRouter, Depends, Path, HTTPException, Query, Request
from pydantic import BaseModel
from typing import Optional, List
from starlette.responses import FileResponse
from fastapi.responses import StreamingResponse
from typing_extensions import Annotated
from sqlalchemy.orm import Session
from dao.sqlite_db.sqlite_db_operations import SessionLocal
from starlette.status import HTTP_404_NOT_FOUND

# Custom Modules
from utils.auth import authorize_credential
from utils.constants import SNAPSHOT_FILE_PATTERN, PREDICTION, CAPTURED_IDS_PATH_PATTERN, DDA_SYSTEM_FOLDER, INFERENCE_RESULTS_DIR
from utils import utils, inference_results_utils
import logging
from model.workflow import Workflow
from utils.server_setup import workflow_accessor, inference_result_accessor
from utils.get_is_triton import get_is_triton
from workflow_engine import run_artifacts
from workflow_engine.clips import media as clip_media
from workflow_engine.models import WorkflowExecution, WorkflowRegistration

unauthenticated_router = APIRouter()

logger = logging.getLogger(__name__)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Following function is to handle token added in url parameter 
def validate_token_in_query_param(token: str):
    # Downloads open a new browser link, so the credential arrives as a URL
    # query parameter instead of an Authorization header. Apply the same
    # per-request decision matrix as authorize_request: open access when both
    # mechanisms are off, and either/or acceptance of a valid existing bearer
    # or a valid Local_Session_Token otherwise (Requirements 10.1, 10.2).
    authorize_credential(token)


### Following APIs will need separate Auth check instead of in API router, 
### Since download opens a new link, and would require token to send as url parameter.
### All APIs returning downloadable object will need separate Auth check.
@unauthenticated_router.get("/snapshotfile/{fileName}")
def get_snapshotfile(
    fileName: Annotated[
        str,
        Path(title="File Name of Snapshot", pattern=SNAPSHOT_FILE_PATTERN),
    ],
    token: str = None
):
    validate_token_in_query_param(token)
    file_path = os.path.join(DDA_SYSTEM_FOLDER, fileName)
    if os.path.exists(file_path):
        return FileResponse(file_path)

    raise HTTPException(
        status_code=HTTP_404_NOT_FOUND,
        detail=f"The server can't get the snapshot file. Error: 'The path {file_path} couldn't be found'. Check the path and try again.",
    )

@unauthenticated_router.get("/workflows/{workflowId}/capture-details/{captureId}/input-image")
def load_input_image_from_worflow_by_capture_id(workflowId: str, captureId: str, token: str = None, db: Session = Depends(get_db)):
    validate_token_in_query_param(token)
    # Retrieve input image from output path, image might arrive later then results.
    image_path = ""
    if get_is_triton():
        # Triton jsonl file writes are faster than DB writes
        # As DB writes are done after Gstreamer pipeline is fully completed
        # So DB entry is not garanteed be there when this API gets called from UI

        capture_details = inference_result_accessor.get_inference_result(db, captureId)
        if capture_details is None:
            logger.info("Getting image from jsonl file")
            jsonl_file = None
            try:
                base = os.path.realpath(INFERENCE_RESULTS_DIR)
                jsonl_file = os.path.realpath(
                    os.path.join(INFERENCE_RESULTS_DIR, workflowId, f"{captureId}.jsonl")
                )
            except ValueError:  # embedded NUL: cannot name a file inside
                jsonl_file = None
            if jsonl_file is None or not jsonl_file.startswith(base + os.sep):
                raise HTTPException(
                    status_code=HTTP_404_NOT_FOUND,
                    detail="Server cannot find the input image path.",
                )
            try:
                with open(jsonl_file, 'r') as f:
                    json_str = f.read()
                    json_dict = json.loads(json_str)
                    image_path = json_dict["deviceGroundTruthData"][0]["source-ref"]
            except Exception:
                logger.warning("Could not read the input-image jsonl", exc_info=True)
                raise HTTPException(
                    status_code=500,
                    detail="Server cannot find the input image path.",
                )
        else:
            image_path = capture_details.inputImageFilePath
    else:
        for _ in range(20):
            capture_details = inference_result_accessor.get_inference_result(db, captureId)
            if capture_details is None:
                logger.info("wait for image...")
                time.sleep(0.1)
            else:
                image_path = capture_details.inputImageFilePath
                break
    if image_path and os.path.exists(image_path):
        logger.info("image exist")
        return FileResponse(image_path, media_type="image/jpg")

    raise HTTPException(
        status_code=HTTP_404_NOT_FOUND,
        detail=f"Server unable to load input image for Workflow id: {workflowId} and Capture id: {captureId}. Error: 'Image not found'. Check workflow id and try again",
    )


@unauthenticated_router.get("/workflows/{workflowId}/capture-details/{captureId}/output-image")
def load_output_image_from_worflow_by_capture_id(workflowId: str, captureId: str, token: str = None, db: Session = Depends(get_db)):
    validate_token_in_query_param(token)
    
    workflow: Workflow = workflow_accessor.get_workflow_by_id(workflowId, db)
    output_path = workflow.get("workflowOutputPath")
    query = inference_results_utils.GetInferenceResults(output_path, None, 0, 1)
    capture_details = query.get_infer_res_with_capture_id(
        capture_id=captureId, workflow_output_path=output_path
    )
    image_path = capture_details.get("imageDataFilePath")
    if image_path and os.path.exists(image_path):
        logger.info("image exist")
        return FileResponse(image_path, media_type="image/jpg")

    raise HTTPException(
        status_code=HTTP_404_NOT_FOUND,
        detail=f"Server unable to load output image for Workflow id: {workflowId} and Capture id: {captureId}. Error: 'Image not found'. Check error message and try again",
    )


@unauthenticated_router.get("/workflows/executions/{execution_id}/output-image")
def load_workflow_execution_output_image(
    execution_id: str, token: str = None, db: Session = Depends(get_db)
):
    """Serve a deployed-workflow run's base output image (Requirements 4.2,
    4.7).

    Served here on the unauthenticated_router with token-in-query so a
    browser ``<img>`` load carries the credential as a URL parameter, matching
    the existing capture-image serving above (the SPA cannot attach an
    Authorization header to an image element). Reads the run's per-execution
    artifact directory recorded on the WorkflowExecution and returns the base
    captured frame via FileResponse. 404 when the execution or the file is
    unavailable (R4.6)."""
    validate_token_in_query_param(token)

    execution = db.get(WorkflowExecution, execution_id)
    if execution is None:
        raise HTTPException(
            status_code=HTTP_404_NOT_FOUND,
            detail=f"Workflow execution '{execution_id}' was not found",
        )

    image_path = run_artifacts.base_output_image_path(
        execution.output_dir, execution.capture_id
    )
    if image_path and os.path.exists(image_path):
        return FileResponse(image_path, media_type="image/jpeg")

    raise HTTPException(
        status_code=HTTP_404_NOT_FOUND,
        detail=(
            f"Server unable to load output image for execution "
            f"'{execution_id}'. Error: 'Image not found'."
        ),
    )


@unauthenticated_router.get("/workflows/executions/{execution_id}/overlay-image")
def load_workflow_execution_overlay_image(
    execution_id: str, token: str = None, db: Session = Depends(get_db)
):
    """Serve a deployed-workflow run's server-rendered overlay image
    (run-detection-visibility Requirements 4.1-4.3, 4.5).

    ``{capture_id}.overlay.jpg`` is the frame with the model's overlay
    drawn in (for detection models: boxes, labels and percentages). Same
    shape as the output-image route above: token-in-query auth, because a
    browser ``<img>`` cannot attach an Authorization header, and the path
    comes only from the execution record via
    ``run_artifacts.overlay_image_path``. 404 when the execution is unknown
    or the run produced no overlay image."""
    validate_token_in_query_param(token)

    execution = db.get(WorkflowExecution, execution_id)
    if execution is None:
        raise HTTPException(
            status_code=HTTP_404_NOT_FOUND,
            detail=f"Workflow execution '{execution_id}' was not found",
        )

    image_path = run_artifacts.overlay_image_path(
        execution.output_dir, execution.capture_id
    )
    if image_path:
        return FileResponse(image_path, media_type="image/jpeg")

    raise HTTPException(
        status_code=HTTP_404_NOT_FOUND,
        detail=(
            f"Server unable to load overlay image for execution "
            f"'{execution_id}'. Error: 'Image not found'."
        ),
    )


@unauthenticated_router.get("/workflows/executions/{execution_id}/node-image")
def load_workflow_execution_node_image(
    execution_id: str,
    nodeId: str = None,
    port: str = None,
    token: str = None,
    db: Session = Depends(get_db),
):
    """Serve a run's persisted inference-node frame for ``(nodeId, port)``
    (vlm-bedrock-parity Requirement 4.3).

    Mirrors the output-image route above: on the unauthenticated_router with
    token-in-query so a browser ``<img>`` load carries the credential as a
    URL parameter (the SPA cannot attach an Authorization header to an image
    element). The frames were persisted by
    ``pipeline_executor._persist_node_frames`` as
    ``{capture_id}.node.{nodeId}.{port}.jpg`` under the run's artifact
    directory.

    ``run_artifacts.node_image_path`` resolves only pairs that
    ``run_artifacts.list_node_images`` actually reports for the execution, so
    traversal shapes and fabricated node/port names cannot escape
    ``output_dir`` — they resolve to ``None`` and answer 404 by construction.
    404 also for an unknown execution or a run with no such node frame."""
    validate_token_in_query_param(token)

    execution = db.get(WorkflowExecution, execution_id)
    if execution is None:
        raise HTTPException(
            status_code=HTTP_404_NOT_FOUND,
            detail=f"Workflow execution '{execution_id}' was not found",
        )

    image_path = run_artifacts.node_image_path(
        execution.output_dir, execution.capture_id, nodeId, port
    )
    if image_path:
        return FileResponse(image_path, media_type="image/jpeg")

    raise HTTPException(
        status_code=HTTP_404_NOT_FOUND,
        detail=(
            f"Server unable to load node image for execution "
            f"'{execution_id}', node '{nodeId}', port '{port}'. "
            f"Error: 'Image not found'."
        ),
    )


@unauthenticated_router.get(
    "/workflows/registrations/{registration_id}/clips/{clip_id}/media"
)
def load_workflow_clip_media(
    registration_id: str,
    clip_id: str,
    request: Request,
    download: bool = False,
    token: str = None,
    db: Session = Depends(get_db),
):
    """Serve the media of one clip published for the registration's
    workflow, with HTTP byte ranges (deployed-workflow-clip-playback
    Requirements 4 to 6).

    On the unauthenticated_router with token-in-query, as the image routes
    above: a browser ``<video>`` cannot attach an Authorization header any
    more than an ``<img>`` can. The token is checked first, so a request
    without a valid credential reads neither the database nor a file.

    The clip folder is named by the ``workflow_id`` of the registration's
    database row, and ``clip_id`` is validated by the clip store, which
    opens the file without following a link. ``download=true`` answers
    ``Content-Disposition: attachment``. 404 with one message for an
    unknown registration, a ``clip_id`` that is not a clip id, and a clip
    that is not published.

    The answer is sent for as long as the browser plays or holds the clip,
    and a newer FastAPI ends the database dependency only after that. So
    the session is closed here, as soon as the registration is read: an
    answer in flight holds no database connection."""
    validate_token_in_query_param(token)

    registration = db.get(WorkflowRegistration, registration_id)
    workflow_id = registration.workflow_id if registration is not None else None
    db.close()
    response = None
    if workflow_id is not None:
        response = clip_media.media_response(
            workflow_id,
            clip_id,
            request.headers.get("range"),
            request.headers.get("if-range"),
            download=download,
        )
    if response is None:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail="Clip not found")
    return response


class RetrainInputImagesRequest(BaseModel):
    startTime: Optional[int] = None
    endTime: Optional[int] = None
    modelId: Optional[str] = None
    inputImageLimit: Optional[int] = None
    predictionResult: Optional[str] = None
    captureIdPath: Optional[str] = None

 
@unauthenticated_router.get("/workflows/{workflow_id}/results/export")
def get_inference_result_data_for_retraining(
    workflow_id: str,
    startTime: int = None,
    endTime: int = None,
    modelId: str = None,
    inputImageLimit: int = 10,
    predictionResult: str = None,
    captureIdPath: str = Query(default=None, pattern=CAPTURED_IDS_PATH_PATTERN),
    manifest_format: str = Query(default="classification", pattern=r"^(classification|instance)$"),
    token: str = None,
    db: Session = Depends(get_db)):

    validate_token_in_query_param(token)

    inference_result_data_list = []

    # Special case for UI:
    # First, POST to /workflows/{workflow_id}/results/export, which writes out the data to a file on disk
    # Then, GET from /workflows/{workflow_id}/results/export (here), which loads the data from said file on disk
    if captureIdPath:
        resolved = None
        try:
            base = os.path.realpath(DDA_SYSTEM_FOLDER)
            resolved = os.path.realpath(captureIdPath)
        except ValueError:  # embedded NUL: cannot name a file inside
            resolved = None
        if (resolved is None
                or not resolved.startswith(base + os.sep)
                or not os.path.exists(resolved)):
            raise HTTPException(
                status_code=HTTP_404_NOT_FOUND,
                detail="The server can't get the capture id file. Check the path and try again.",
            )
        with open(resolved) as json_file:
            inference_result_data_list = json.load(json_file)
    else:
        # Regular case, query the data ourselves
        request = RetrainInputImagesRequest(startTime=startTime, endTime=endTime, modelId=modelId, 
                                        inputImageLimit=inputImageLimit, predictionResult=predictionResult)
        data = request.dict(exclude_none=True)
        inference_result_data_list = inference_result_accessor.list_inference_result_data_for_retraining(db, workflow_id, data)

    if len(inference_result_data_list) < 1:
        raise HTTPException(
                status_code=442,
                detail=f"The server can't find any inference results from the query. Check filters and try again",
            )

    now = datetime.now()
    # `manifest_format=instance` writes the Instance_Manifest (one line per row
    # whose stored Detection_List carries instance masks, rfdetr-seg-support
    # Requirement 11.4); the default keeps the classification manifest
    # byte-identical. An unknown value fails the Query pattern above and the
    # app's validation handler answers 400 (the `captureIdPath` precedent; the
    # route is also exercised lifted into a bare namespace by the export-path
    # suites, so no new module-level name).
    if manifest_format == "instance":
        manifest_data = inference_results_utils.generate_instance_manifest(inference_result_data_list)
    else:
        manifest_data = inference_results_utils.generate_smgt_format_manifest(inference_result_data_list)
    manifest_file_name = "manifest-{}".format(now.strftime("%Y-%m-%d-%H-%M-%S"))
    manifest_file_path = os.path.join(DDA_SYSTEM_FOLDER, manifest_file_name)
    with open(manifest_file_path, "w") as json_file:
        for entry in manifest_data:
            json_file.write(json.dumps(entry) + "\n")

    if predictionResult in PREDICTION:
        # Only prefix the zip file name with prediction type if the contents have guaranteed prediction results (we filtered)
        zip_filename = "{}-images-{}-{}.zip".format(predictionResult, workflow_id, now.strftime("%Y-%m-%d-%H-%M-%S"))
    else:
        # We cannot guarantee if the contents are all Normal, all Anomaly, or a mix of both
        # We could search all of the selected images to figure this out, but the performance hit doesn't seem worth it just for a zip file name
        zip_filename = "images-{}-{}.zip".format(workflow_id, now.strftime("%Y-%m-%d-%H-%M-%S"))
    zip_io = io.BytesIO()
    with zipfile.ZipFile(zip_io, mode='w', compression=zipfile.ZIP_DEFLATED) as temp_zip:
        temp_zip.write(manifest_file_path, "manifest")
        for entry in inference_result_data_list:
            temp_zip.write(entry["inputImageFilePath"], os.path.basename(entry["inputImageFilePath"]))
    return StreamingResponse(
        iter([zip_io.getvalue()]), 
        media_type="application/x-zip-compressed", 
        headers = { "Content-Disposition": f"attachment; filename={zip_filename}"}
    )
