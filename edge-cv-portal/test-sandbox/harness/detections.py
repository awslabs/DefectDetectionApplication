"""The real model's Detection_List in a cloud test run.

When a staged model runs for real (an ``emltriton`` element on CPU
Triton), the DDA marshal model writes the run's detections to the sidecar
``{capture_folder}/{capture_id}.detections.json``: boxes in the pixels of
the frame the model processed and, for an instance segmentation model,
each instance's ``mask_rle``. The folder and the id are the ones the
harness gives the element in its ``metadata`` argument
(:func:`harness.model_staging.inject_inference_metadata`). The sandbox
stubs the capture sink, so no capture record is written and the sidecar
is the only source, as on a device graph without a capture node.

This module mirrors the two parts of the device's
``src/backend/workflow_engine/detections.py`` the sandbox needs: reading
the sidecar's raw entries (:func:`read_detections`) and building the
Detection_List the run metadata carries (:func:`build_detection_list`).
The Layout Check joins the Detection_IDs back onto the raw entries, which
keep their masks (``workflow_core.analytics.layout.attach_detection_ids``),
as the device does.
"""

import json
import logging
import math
import os
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger("sandbox-harness")

#: Filename suffix of the marshal-written detections sidecar (the
#: device's ``detections._SIDECAR_SUFFIX``).
SIDECAR_SUFFIX = ".detections.json"

#: Run metadata key the device merges beside the Detection_List.
DETECTION_COUNT_KEY = "detection_count"


def read_detections(capture_folder: Optional[str],
                    capture_id: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    """The raw entries of the run's detections sidecar, in record order
    (numeric keys ascending), or None.

    ``[]`` when the sidecar's map is empty (the model ran and detected
    nothing); None when there is no sidecar (a model that is not a
    detection model writes none), or it cannot be read, or it carries no
    ``detections`` map. Best-effort, like the device's reader: a bad
    sidecar is logged, never an error."""
    if not capture_folder or not capture_id:
        return None
    path = os.path.join(capture_folder, capture_id + SIDECAR_SUFFIX)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("Could not read the detections sidecar %s", path,
                       exc_info=True)
        return None
    detections = payload.get("detections") if isinstance(payload, dict) else None
    if not isinstance(detections, dict):
        logger.warning("The detections sidecar %s carries no detections map",
                       path)
        return None
    return [detections[key] for key in _ordered_keys(detections)]


def _ordered_keys(detections: Dict[str, Any]) -> List[str]:
    """The marshal's keys "0", "1", ... ascending; any other key after
    them, in lexicographic order."""
    return sorted(detections, key=lambda key: (0, int(key), "")
                  if str(key).isdigit() else (1, 0, str(key)))


def build_detection_list(raw: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """The run's Detection_List, built from the raw entries as the device's
    ``build_detection_list`` builds it.

    Each entry becomes ``{id, label, confidence, x_min, y_min, x_max,
    y_max}``, plus ``mask_area`` when the raw entry carries a finite one;
    ``mask_rle`` is never copied, so the run metadata stays small. Each
    Detection_ID is 8 random hex characters, unique in the run, drawn in
    raw order before the list is sorted. An entry without a four-number
    box or a numeric confidence is skipped with a warning.

    The list is sorted left to right by box centre, ties top to bottom.
    The device sorts by the model node's ``detection_sort_order``, which
    the compiled document the sandbox runs does not carry; ``left_to_right``
    is that parameter's default."""
    entries: List[Dict[str, Any]] = []
    used_ids: set = set()
    for raw_entry in raw or []:
        entry = _normalize_entry(raw_entry)
        if entry is None:
            logger.warning("Skipping a malformed detection entry: %r", raw_entry)
            continue
        entry["id"] = _draw_detection_id(used_ids)
        entries.append(entry)
    return sorted(entries, key=lambda entry: (
        (entry["x_min"] + entry["x_max"]) / 2.0,
        (entry["y_min"] + entry["y_max"]) / 2.0))


def _normalize_entry(raw_entry: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw_entry, dict):
        return None
    box = raw_entry.get("bounding_box")
    confidence = raw_entry.get("confidence")
    label = raw_entry.get("class_label")
    if (not isinstance(box, (list, tuple)) or len(box) != 4
            or not all(_is_number(value) for value in box)
            or not _is_number(confidence)):
        return None
    entry = {
        "label": str(label) if label is not None else "",
        "confidence": float(confidence),
        "x_min": float(box[0]),
        "y_min": float(box[1]),
        "x_max": float(box[2]),
        "y_max": float(box[3]),
    }
    mask_area = raw_entry.get("mask_area")
    if _is_number(mask_area) and math.isfinite(mask_area):
        entry["mask_area"] = mask_area
    return entry


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _draw_detection_id(used_ids: set) -> str:
    while True:
        detection_id = uuid.uuid4().hex[:8]
        if detection_id not in used_ids:
            used_ids.add(detection_id)
            return detection_id
