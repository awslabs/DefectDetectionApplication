"""A real model's results reach the bindings of a cloud test run.

When the Portal stages a model's CPU component, the harness rewrites the
model node's stub into an ``emltriton`` element and CPU Triton runs the
model. The DDA marshal model then writes the run's detections, with the
instance masks (``mask_rle``), to the sidecar ``<capture id>.detections
.json`` in the capture folder the element's ``metadata`` names. The
harness reads it, builds the run's Detection_List and passes it, the raw
entries with their masks and the size of the frame the model processed
to the bindings, so a ``layout_check`` node evaluates the real masks as
it does on a device.

The execute-level tests run the real ``run_gst_pipeline`` over a fake
GStreamer layer that plays CPU Triton: it writes the marshal's sidecar
when the ``emltriton`` element carries ``metadata``, posts the element's
tags, and reports the frame size on the element's sink pad. Their
workflow is the car-assembly-check sample without its Custom Python
``gray`` node, which the sandbox cannot run.
"""
import json
import os
import re
import sys
import types

import pytest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_TEST_SANDBOX_DIR = os.path.dirname(_TESTS_DIR)
_WORKFLOW_CORE_PYTHON = os.path.join(
    os.path.dirname(_TEST_SANDBOX_DIR), "backend", "layers", "workflow_core", "python")
if _TEST_SANDBOX_DIR not in sys.path:
    sys.path.insert(0, _TEST_SANDBOX_DIR)
if _WORKFLOW_CORE_PYTHON not in sys.path:
    sys.path.append(_WORKFLOW_CORE_PYTHON)

from harness import bindings, detections, harness, model_staging, renderer  # noqa: E402
from harness.results import ResultsStore  # noqa: E402

FIXTURE = os.path.join(_TESTS_DIR, "fixtures", "layout_check_parity_cases.json")
with open(FIXTURE, "r", encoding="utf-8") as _handle:
    CASES = {case["name"]: case for case in json.load(_handle)["cases"]}

#: The fixture's "pass" case: three pieces, each mask exactly on its region.
CASE = CASES["pass"]
MODEL_NAME = "car-assembly-seg-gray"

def sample_document(case=CASE):
    """The car-assembly-check sample as the simulation compiler emits it,
    with the source wired straight to the model (the model node's stub is
    the capsfilter + sim_inference identity pair) and ``case``'s regions
    and thresholds on the layout node."""
    def element(factory, node_id, **args):
        return {"nodeId": node_id, "factory": factory, "args": args}

    return {
        "segments": [{"name": "s0", "from": None, "linkTo": None, "elements": [
            element("multifilesrc", "source", location="{dataset_location}"),
            element("jpegparse", "source"),
            element("jpegdec", "source", **{"idct-method": 2}),
            element("videoconvert", "source"),
            element("capsfilter", "model", caps="video/x-raw,format=RGB"),
            element("identity", "model", name="sim_inference_model"),
            element("jpegenc", "capture", **{"idct-method": 2, "quality": 100}),
            element("emlcapture", "capture",
                    **{"buffer-message-id": "file-target_/aws_dda/captures-jpg",
                       "interval": 0, "meta": ""}),
        ]}],
        "executorBindings": [
            {"nodeId": "layout", "binding": "layout_check",
             "parameters": dict(case["parameters"], expected_regions=case["regions"]),
             "upstreamNodeIds": ["model"], "downstreamNodeIds": ["verdict"]},
            {"nodeId": "verdict", "binding": "conditional",
             "parameters": {"condition": "layout.layout.pass == true"},
             "upstreamNodeIds": ["layout"], "downstreamNodeIds": ["accept", "reject"],
             "downstreamNodeIdsByPort": {"true": ["accept"], "false": ["reject"]},
             "portConditions": {"true": "layout.layout.pass == true",
                                "false": "!(layout.layout.pass == true)"}},
            {"nodeId": "accept", "binding": "recording_mqtt_publish",
             "parameters": {"topic": "dda/car-assembly/pass"},
             "upstreamNodeIds": ["verdict"], "downstreamNodeIds": []},
            {"nodeId": "reject", "binding": "recording_mqtt_publish",
             "parameters": {"topic": "dda/car-assembly/fail"},
             "upstreamNodeIds": ["verdict"], "downstreamNodeIds": []},
        ],
    }


# ---------------------------------------------------------------------------
# A fake GStreamer layer that plays CPU Triton running the staged model
# ---------------------------------------------------------------------------

_METADATA_ARG = re.compile(r'metadata="((?:[^"\\]|\\.)*)"')


class _Caps:
    def __init__(self, width, height):
        self._structure = types.SimpleNamespace(
            get_int=lambda name: {"width": (True, width),
                                  "height": (True, height)}.get(name, (False, 0)))

    def get_size(self):
        return 1

    def get_structure(self, index):
        return self._structure


class _Element:
    """An emltriton element whose sink pad negotiated ``frame``."""

    def __init__(self, frame):
        caps = _Caps(frame[0], frame[1]) if frame else None
        self._pad = types.SimpleNamespace(get_current_caps=lambda: caps)

    def get_static_pad(self, name):
        return self._pad if name == "sink" else None


class _Iterator:
    def __init__(self, gst, elements):
        self._gst = gst
        self._elements = list(elements)

    def next(self):
        if not self._elements:
            return self._gst.IteratorResult.DONE, None
        return self._gst.IteratorResult.OK, self._elements.pop(0)


class _Message:
    def __init__(self, kind, tags=None):
        self.type = kind
        self.src = None
        self._tags = tags or {}

    def parse_tag(self):
        tags = self._tags
        return types.SimpleNamespace(get_value_index=lambda tag, index: tags.get(tag))


class _Bus:
    def __init__(self):
        self.callback = None

    def add_signal_watch(self):
        pass

    def connect(self, signal, callback):
        self.callback = callback

    def timed_pop_filtered(self, timeout_ns, message_type):
        return None


class _Pipeline:
    """One parsed launch string. While the main loop runs, every emltriton
    element "infers" one frame: the marshal writes the detections sidecar
    to the capture folder the element's ``metadata`` names (no
    ``metadata``: the marshal has none and writes nothing), and the
    element posts its tags; then the stream ends. With ``load_fails`` a
    pipeline with an emltriton element does not reach PLAYING, like a
    model CPU Triton cannot load."""

    def __init__(self, gst, launch, world):
        self._gst = gst
        self._world = world
        self.bus = _Bus()
        self.launch = launch
        self.inference = "emltriton " in launch
        match = _METADATA_ARG.search(launch)
        self.metadata = (json.loads(re.sub(r"\\(.)", r"\1", match.group(1)))
                         if match else None)

    def get_bus(self):
        return self.bus

    def set_state(self, state):
        if state == "PLAYING" and self.inference and self._world.get("load_fails"):
            return self._gst.StateChangeReturn.FAILURE
        return self._gst.StateChangeReturn.SUCCESS

    def get_by_name(self, name):
        return None

    def iterate_all_by_element_factory_name(self, factory):
        elements = ([_Element(frame) for frame in self._world["frames"]]
                    if factory == "emltriton" and self.inference else [])
        return _Iterator(self._gst, elements)

    def play(self):
        if self.inference:
            if self.metadata is not None and self._world["raw_entries"] is not None:
                path = os.path.join(
                    self.metadata["sagemaker_edge_core_capture_data_disk_path"],
                    "{0}.detections.json".format(self.metadata["capture_id"]))
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump({"detections": {str(index): entry for index, entry
                                              in enumerate(self._world["raw_entries"])}},
                              handle)
            self.bus.callback(self.bus, _Message("TAG", self._world["tags"]))
        self.bus.callback(self.bus, _Message("EOS"))


def install_fake_gstreamer(monkeypatch, world):
    """A fake ``gi`` whose pipelines behave as described on _Pipeline;
    ``world`` holds the raw entries the marshal writes (None: the model
    is not a detection model and writes no sidecar), the frame size of
    each emltriton element, the tags and ``load_fails``. Returns the
    parsed pipelines."""
    pipelines = []
    gst = types.SimpleNamespace(
        State=types.SimpleNamespace(PLAYING="PLAYING", NULL="NULL"),
        StateChangeReturn=types.SimpleNamespace(FAILURE="FAILURE", SUCCESS="SUCCESS"),
        MessageType=types.SimpleNamespace(ERROR="ERROR", EOS="EOS", TAG="TAG"),
        IteratorResult=types.SimpleNamespace(OK="OK", DONE="DONE"),
        SECOND=1_000_000_000,
        init=lambda *a, **k: None,
    )

    def parse_launch(launch):
        pipeline = _Pipeline(gst, launch, world)
        pipelines.append(pipeline)
        return pipeline

    gst.parse_launch = parse_launch

    class _MainLoop:
        def __init__(self):
            self._running = False

        def run(self):
            self._running = True
            pipelines[-1].play()

        def quit(self):
            self._running = False

        def is_running(self):
            return self._running

    glib = types.SimpleNamespace(MainLoop=_MainLoop,
                                 timeout_add_seconds=lambda seconds, callback: 1,
                                 source_remove=lambda source_id: None)
    repository = types.ModuleType("gi.repository")
    repository.Gst = gst
    repository.GLib = glib
    gi_module = types.ModuleType("gi")
    gi_module.require_version = lambda *a, **k: None
    gi_module.repository = repository
    monkeypatch.setitem(sys.modules, "gi", gi_module)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    return pipelines


def run_staged(monkeypatch, tmp_path, raw_entries=None, frames=((96, 68),),
               simulated_inference=None, document=None, load_fails=False):
    """harness.execute over the sample with the model staged and the fake
    GStreamer layer above; S3, the dataset and the model download are
    mocked, and the staged repository holds the ensemble config the
    staging writes for a DDA model component. Returns (exit code, final
    results document, the parsed pipelines)."""
    repo = tmp_path / "triton_model_repo"
    (repo / MODEL_NAME).mkdir(parents=True)
    (repo / MODEL_NAME / "config.pbtxt").write_text(
        model_staging.ensemble_config_pbtxt(MODEL_NAME, [-1, -1, -1]))
    monkeypatch.setenv("TRITON_MODEL_REPO", str(repo))
    monkeypatch.setenv("STAGED_MODELS", json.dumps(
        [{"nodeId": "model", "modelName": MODEL_NAME, "s3Key": "prefix/models/m.zip"}]))
    monkeypatch.delenv("STAGING_FALLBACKS", raising=False)
    if simulated_inference is None:
        monkeypatch.delenv("SIMULATED_INFERENCE", raising=False)
    else:
        monkeypatch.setenv("SIMULATED_INFERENCE", json.dumps(simulated_inference))
    monkeypatch.setattr(
        harness.model_staging, "download_and_stage_best_effort",
        lambda s3, bucket, entries, repo_dir, workdir: ({"model": MODEL_NAME}, []))
    monkeypatch.setattr(harness, "download_dataset",
                        lambda s3, bucket, prefix, target: {"a.jpg": "/x/a.jpg"})
    monkeypatch.setattr(harness.dataset_module, "stage_dataset",
                        lambda files, staging: "/x/ds/frame_%05d.jpg")
    monkeypatch.setattr(
        harness, "load_custom_plugins_manifest",
        lambda s3, bucket, key: dict(harness.EMPTY_CUSTOM_PLUGINS_MANIFEST))
    monkeypatch.setattr(
        harness, "upload_node_output",
        lambda s3, bucket, results_key, node_id, payload: "prefix/outputs/{0}.json".format(node_id))
    pipelines = install_fake_gstreamer(monkeypatch, {
        "raw_entries": raw_entries, "frames": list(frames),
        "tags": {"is_anomalous": 1, "confidence": 0.97}, "load_fails": load_fails})
    document = json.loads(json.dumps(document or sample_document()))
    snapshots = []
    store = ResultsStore(renderer.all_node_ids(document), snapshots.append)
    exit_code = harness.execute(None, "bucket", "prefix/results.json", "prefix/dataset/",
                                document, store)
    return exit_code, snapshots[-1], pipelines


def records_of(report):
    return {record["nodeId"]: record for record in report["nodes"]}


def layout_output(records):
    (output,) = [output for output in records["layout"]["outputs"]
                 if output.get("type") == "scene_analytics"]
    return output


def actuation(records, node_id):
    (activity,) = [activity for activity in records[node_id]["stubActivity"]
                   if activity.get("type") == "recorded_actuation"]
    return activity


class TestRealModelRun:
    def test_the_layout_check_evaluates_the_real_detections_masks_and_frame(
            self, monkeypatch, tmp_path):
        exit_code, report, pipelines = run_staged(
            monkeypatch, tmp_path, raw_entries=CASE["raw_entries"])
        assert exit_code == 0
        # One run, with the real model: no model-load fallback re-run.
        assert len(pipelines) == 1 and pipelines[0].inference
        records = records_of(report)
        assert records["model"]["inferenceMode"] == "real"
        assert records["model"]["fallbackReason"] is None

        output = layout_output(records)
        section = output["metadata"]
        assert (output["outcome"], output["problems"], output["detail"]) == ("ok", [], "PASS")
        assert section["pass"] is True
        assert section["frame"] == {"width": 96, "height": 68}
        assert {label: (piece["status"], piece["iou"])
                for label, piece in section["pieces"].items()} == {
            "rear_fender": ("ok", 1.0), "front_fender": ("ok", 1.0), "roof": ("ok", 1.0)}

        # The run metadata carries the real Detection_List, its count and
        # the processed frame, never a mask; the layout section names the
        # same Detection_IDs.
        metadata = actuation(records, "accept")["triggeringMetadata"]
        detections = metadata["detections"]
        assert [entry["label"] for entry in detections] == [
            "rear_fender", "roof", "front_fender"]
        assert all(re.fullmatch(r"[0-9a-f]{8}", entry["id"]) for entry in detections)
        assert metadata["detection_count"] == 3
        assert metadata["frame"] == {"width": 96, "height": 68}
        ids = {entry["label"]: entry["id"] for entry in detections}
        assert {label: [found["id"] for found in piece["detections"]]
                for label, piece in section["pieces"].items()} == {
            label: [ids[label]] for label in section["pieces"]}
        assert "mask_rle" not in json.dumps(report)

        # verdict routes the pass to accept; reject stays silent.
        verdict = [output for output in records["verdict"]["outputs"]
                   if output.get("type") == "conditional_evaluation"]
        assert verdict[0]["results"] == {"true": True, "false": False}
        assert actuation(records, "accept")["triggered"] is True
        assert actuation(records, "reject")["triggered"] is False
        assert not any(record["status"] == "failed" for record in report["nodes"])

    def test_a_misplaced_real_mask_fails_the_check_and_routes_to_reject(
            self, monkeypatch, tmp_path):
        case = CASES["one_misplaced"]
        exit_code, report, _ = run_staged(
            monkeypatch, tmp_path, raw_entries=case["raw_entries"],
            document=sample_document(case))
        assert exit_code == 0
        records = records_of(report)
        output = layout_output(records)
        section = output["metadata"]
        assert section["pass"] is False
        assert {label: (piece["status"], piece["iou"])
                for label, piece in section["pieces"].items()} == {
            "rear_fender": ("misplaced", 0.4261), "front_fender": ("ok", 1.0),
            "roof": ("ok", 1.0)}
        (rear,) = section["pieces"]["rear_fender"]["detections"]
        assert section["flagged"] == [rear["id"]]
        assert output["detail"] == "FAIL: rear_fender misplaced (IoU 0.43)"
        assert actuation(records, "accept")["triggered"] is False
        assert actuation(records, "reject")["triggered"] is True

    def test_a_model_that_writes_no_detections_leaves_none_to_check(
            self, monkeypatch, tmp_path):
        # A model that is not a detection model: no sidecar.
        exit_code, report, _ = run_staged(monkeypatch, tmp_path, raw_entries=None)
        assert exit_code == 0
        records = records_of(report)
        assert records["model"]["inferenceMode"] == "real"
        output = layout_output(records)
        assert (output["outcome"], output["detail"]) == ("warning", "no detections to check")
        assert output["metadata"]["frame"] == {"width": 96, "height": 68}
        metadata = actuation(records, "reject")["triggeringMetadata"]
        assert "detection_count" not in metadata

    def test_real_results_replace_the_configured_simulated_ones(
            self, monkeypatch, tmp_path):
        mask_less = [dict(entry) for entry in CASE["built_entries"]]
        exit_code, report, _ = run_staged(
            monkeypatch, tmp_path, raw_entries=CASE["raw_entries"],
            simulated_inference={"is_anomalous": False, "confidence": 0.5,
                                 "detections": mask_less,
                                 "frame": {"width": 10, "height": 10}})
        assert exit_code == 0
        records = records_of(report)
        output = layout_output(records)
        assert (output["outcome"], output["detail"]) == ("ok", "PASS")
        assert output["metadata"]["frame"] == {"width": 96, "height": 68}
        metadata = actuation(records, "accept")["triggeringMetadata"]
        # The real tags, not the configured outcome: no node stayed stubbed.
        assert (metadata["is_anomalous"], metadata["confidence"]) == (1, 0.97)
        assert {entry["id"] for entry in metadata["detections"]}.isdisjoint(
            entry["id"] for entry in mask_less)

    def test_a_model_load_fallback_runs_with_the_configured_outcome(
            self, monkeypatch, tmp_path):
        exit_code, report, pipelines = run_staged(
            monkeypatch, tmp_path, raw_entries=CASE["raw_entries"], load_fails=True)
        assert exit_code == 0
        # The first launch carried the metadata; the re-run after the
        # revert has neither emltriton nor metadata.
        assert [(pipeline.inference, pipeline.metadata is not None)
                for pipeline in pipelines] == [(True, True), (False, False)]
        records = records_of(report)
        assert records["model"]["inferenceMode"] == "simulated"
        assert records["model"]["fallbackReason"]
        output = layout_output(records)
        assert output["detail"] == "no detections to check; frame size unknown"


class TestInferenceMetadata:
    def write_config(self, repo, model_name, text):
        (repo / model_name).mkdir(parents=True)
        (repo / model_name / "config.pbtxt").write_text(text)

    def test_only_models_with_a_metadata_input_get_it(self, tmp_path):
        self.write_config(tmp_path, "ensemble",
                          model_staging.ensemble_config_pbtxt("ensemble", [-1, -1, -1]))
        # The device converter's one-block-per-tensor form.
        self.write_config(tmp_path, "device-form",
                          'name: "device-form"\ninput {\n  name: "input"\n}\n'
                          'input {\n  name: "METADATA"\n  dims: -1\n}\n')
        self.write_config(tmp_path, "plain", 'name: "plain"\ninput [\n  {\n'
                                             '    name: "input"\n  }\n]\n')
        document = {"segments": [{"elements": [
            {"nodeId": "a", "factory": "emltriton", "args": {"model": "ensemble"}},
            {"nodeId": "b", "factory": "emltriton", "args": {"model": "device-form"}},
            {"nodeId": "c", "factory": "emltriton", "args": {"model": "plain"}},
            {"nodeId": "d", "factory": "emltriton", "args": {"model": "absent"}},
            {"nodeId": "e", "factory": "identity", "args": {"name": "x"}},
        ]}]}
        given = model_staging.inject_inference_metadata(
            document, "/run/captures", "test-run", repo_dir=str(tmp_path))
        assert given == ["a", "b"]
        elements = {element["nodeId"]: element["args"]
                    for element in document["segments"][0]["elements"]}
        assert json.loads(elements["a"]["metadata"]) == {
            "capture_id": "test-run",
            "sagemaker_edge_core_capture_data_disk_path": "/run/captures",
            "sagemaker_edge_core_device_fleet_name": ""}
        assert elements["a"]["correlation-id"] == "test-run"
        assert "metadata" not in elements["c"] and "metadata" not in elements["d"]
        assert elements["e"] == {"name": "x"}

    def test_arguments_the_element_carries_are_kept(self, tmp_path):
        self.write_config(tmp_path, "m", model_staging.ensemble_config_pbtxt("m", [-1, -1, -1]))
        document = {"segments": [{"elements": [
            {"nodeId": "a", "factory": "emltriton",
             "args": {"model": "m", "metadata": "{}", "correlation-id": "own"}}]}]}
        model_staging.inject_inference_metadata(document, "/c", "id", repo_dir=str(tmp_path))
        assert document["segments"][0]["elements"][0]["args"] == {
            "model": "m", "metadata": "{}", "correlation-id": "own"}

    def test_the_metadata_renders_as_one_quoted_launch_value(self):
        element = {"factory": "emltriton", "args": {
            "model": "m", "metadata": model_staging.inference_metadata_json("/c d", "id")}}
        rendered = renderer.render_element(element)
        assert rendered.startswith('emltriton model=m metadata="{\\"capture_id\\": \\"id\\", ')
        assert rendered.endswith('\\"sagemaker_edge_core_device_fleet_name\\": \\"\\"}"')


class TestInferenceFrameSize:
    GST = types.SimpleNamespace(IteratorResult=types.SimpleNamespace(OK="OK", DONE="DONE"))

    def frame_of(self, *frames):
        pipeline = types.SimpleNamespace(
            iterate_all_by_element_factory_name=lambda factory: _Iterator(
                self.GST, [_Element(frame) for frame in frames]))
        return harness.inference_frame_size(pipeline, self.GST)

    def test_the_size_on_the_sink_pad(self):
        assert self.frame_of((4608, 3288)) == {"width": 4608, "height": 3288}
        assert self.frame_of((96, 68), (96, 68)) == {"width": 96, "height": 68}

    def test_unknown_without_one_size(self):
        assert self.frame_of() is None
        assert self.frame_of((96, 68), (48, 34)) is None
        assert self.frame_of(None) is None
        assert self.frame_of((0, 68)) is None

    def test_a_failure_is_an_unknown_size(self):
        def broken(factory):
            raise RuntimeError("no such method")
        pipeline = types.SimpleNamespace(iterate_all_by_element_factory_name=broken)
        assert harness.inference_frame_size(pipeline, self.GST) is None


class TestDetectionsSidecar:
    def write(self, folder, payload):
        path = folder / ("test-run" + detections.SIDECAR_SUFFIX)
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload))

    def test_raw_entries_in_record_order(self, tmp_path):
        entries = {str(index): {"class_label": "c{0}".format(index)} for index in range(12)}
        self.write(tmp_path, {"detections": entries, "detections_truncated": True})
        assert [entry["class_label"] for entry in detections.read_detections(
            str(tmp_path), "test-run")] == ["c{0}".format(index) for index in range(12)]

    def test_an_empty_map_is_an_empty_list(self, tmp_path):
        self.write(tmp_path, {"detections": {}})
        assert detections.read_detections(str(tmp_path), "test-run") == []

    def test_no_usable_sidecar_is_none(self, tmp_path):
        assert detections.read_detections(str(tmp_path), "test-run") is None
        assert detections.read_detections(None, "test-run") is None
        self.write(tmp_path, "{not json")
        assert detections.read_detections(str(tmp_path), "test-run") is None
        self.write(tmp_path, {"anomalies": {}})
        assert detections.read_detections(str(tmp_path), "test-run") is None


class TestDetectionList:
    def test_entries_are_built_like_the_device_builds_them(self):
        built = detections.build_detection_list(CASE["raw_entries"])
        assert [{key: value for key, value in entry.items() if key != "id"}
                for entry in built] == [
            {key: value for key, value in entry.items() if key != "id"}
            for entry in sorted(CASE["built_entries"], key=lambda entry: (
                entry["x_min"] + entry["x_max"], entry["y_min"] + entry["y_max"]))]
        assert len({entry["id"] for entry in built}) == 3
        assert all(re.fullmatch(r"[0-9a-f]{8}", entry["id"]) for entry in built)

    def test_left_to_right_ties_top_to_bottom(self):
        def raw(label, box):
            return {"class_label": label, "confidence": 0.9, "bounding_box": box}
        built = detections.build_detection_list([
            raw("right", [50, 0, 60, 10]), raw("low", [0, 50, 10, 60]),
            raw("high", [0, 0, 10, 10])])
        assert [entry["label"] for entry in built] == ["high", "low", "right"]

    def test_malformed_entries_are_skipped(self):
        built = detections.build_detection_list([
            "not an entry", {"class_label": "a", "confidence": 0.9, "bounding_box": [1, 2, 3]},
            {"class_label": "b", "confidence": True, "bounding_box": [1, 2, 3, 4]},
            {"confidence": 0.9, "bounding_box": [1, 2, 3, 4], "mask_area": float("nan"),
             "mask_rle": "0 12"}])
        assert [{key: value for key, value in entry.items() if key != "id"}
                for entry in built] == [
            {"label": "", "confidence": 0.9, "x_min": 1.0, "y_min": 2.0,
             "x_max": 3.0, "y_max": 4.0}]
        assert detections.build_detection_list(None) == []


@pytest.mark.parametrize("case", list(CASES.values()), ids=list(CASES))
def test_raw_entries_reproduce_the_pinned_section(case):
    """The device's computation (raw entries with the run's Detection_IDs
    joined on) gives the corpus's pinned section in the sandbox too."""
    node_bindings = [
        {"nodeId": "lay", "binding": "layout_check",
         "parameters": dict(case["parameters"], expected_regions=case["regions"]),
         "upstreamNodeIds": ["det"], "downstreamNodeIds": ["mq"]},
        {"nodeId": "mq", "binding": "recording_mqtt_publish",
         "parameters": {"topic": "dda/layout"},
         "upstreamNodeIds": ["lay"], "downstreamNodeIds": []},
    ]
    store = ResultsStore(["lay", "mq"])
    metadata = {"is_anomalous": True, "confidence": 0.9,
                "detections": case["built_entries"], "frame": case["frame"]}
    bindings.execute_bindings(node_bindings, metadata, store,
                              raw_detections=case["raw_entries"])
    (output,) = store.record("lay")["outputs"]
    assert output["metadata"] == case["expected_section"]
    (activity,) = store.record("mq")["stubActivity"]
    assert activity["triggeringMetadata"]["detections"] == case["built_entries"]
    assert "mask_rle" not in json.dumps(activity["triggeringMetadata"])
