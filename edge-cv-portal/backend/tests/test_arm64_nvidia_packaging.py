"""
Workflows and model components for ``arm64_nvidia``, through the real
handlers (spec arm64-nvidia-support, tasks 9.3 and 10.4).

A device recorded as ``arm64_nvidia`` runs the LocalServer component
``aws.edgeml.dda.LocalServer.arm64Nvidia``. Greengrass installs a
component's HARD dependencies, and every LocalServer variant binds the same
host ports, so a component packaged for such a device must depend on that
variant and on no other. The twin of this file for the x86 GPU build is
``test_x86_gpu_localserver_dependency.py``, whose harness it reuses.

1. Model components (Requirements 8.2, 8.3): ``packaging.package_components``
   then ``greengrass_publish.publish_component`` for the Publish_Target
   ``arm64-cuda`` beside ``jetson-xavier-jp7``. Each component depends on
   its own LocalServer, with the platform ``aarch64``.
2. Workflow components (Requirements 8.1, 8.5): ``workflow_packaging.handler``
   for ``arm64_nvidia`` alone and together with ``arm64_jp7``, on top of the
   model published in 1 and for a workflow without a model.
3. A model published for another architecture is not accepted
   (Requirement 8.5): a workflow for ``arm64_nvidia`` is refused while its
   model has a JetPack 7 component only, and the other way round.
4. **Property 7: Unverified features are refused** (Requirement 9.2): a
   workflow with an RF-DETR-Seg model or a ``layout_check`` node is refused
   for ``arm64_nvidia`` with that feature's unsupported-architecture code,
   before anything is registered, under the floors compute-stack.ts
   deploys. The same workflow without the feature packages.
5. The stream camera floor (Requirement 9.5): a stream camera workflow
   packages for ``arm64_nvidia`` under the floors compute-stack.ts deploys,
   alone and together with ``arm64_jp7``, and so does a workflow whose only
   feature node is a scene analytics node, since task 17 entered the
   architecture in that floor.

The map-level and gate-level cases are in ``test_arm64_nvidia_vocabulary.py``.

Harness: the moto-backed conftest ``aws_stack`` and ``env`` fixtures, this
module's own training-jobs / models tables, and the Greengrass fake of the
x86 twin (moto has no greengrassv2), which keeps every created recipe and
serves it back to the packager's arch-contradiction guard.

Runs from edge-cv-portal/backend WITH conftest:

    python3 -m pytest tests/test_arm64_nvidia_packaging.py \
        -q -p no:cacheprovider
"""
import io
import json
import sys
import uuid
import zipfile
from types import SimpleNamespace

import pytest

from conftest import REGION
from test_jp7_localserver_floor_exploration import (
    extract_floor_map_literal,
    extract_scalar_default,
    read_compute_stack_source,
)
from test_stream_camera_feature_floor_coverage import (
    extract_env_json_map,
    stream_definition,
)
from test_workflow_packaging_binding_points import (
    BindingPointsEnv,
    COMPONENTS_ROOT,
    cameraless_definition,
)
from test_x86_gpu_localserver_dependency import (
    ACCOUNT_ID,
    BUCKET,
    FakeGreengrass,
    WorkflowEnv,
    _load_module,
    _training_event,
    import_onnx_model,
    local_server_dependencies,
)

TRAINING_JOBS_TABLE_NAME = "test-training-jobs-arm64-nvidia-packaging"
MODELS_TABLE_NAME = "test-models-arm64-nvidia-packaging"

#: Independent oracles (not read back from the modules under test).
ARCH = "arm64_nvidia"
LOCAL_SERVER = "aws.edgeml.dda.LocalServer.arm64Nvidia"
JP7_LOCAL_SERVER = "aws.edgeml.dda.LocalServer.arm64JP7"
PUBLISH_TARGET = "arm64-cuda"
JP7_PUBLISH_TARGET = "jetson-xavier-jp7"
AARCH64 = {"os": "linux", "architecture": "aarch64"}

STREAM_FLOOR_ENV = "WORKFLOW_STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS"
SEG_FLOOR_ENV = "WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS"

OTHER_ARCHITECTURES = ("x86_64", "x86_64_nvidia", "arm64_cpu", "arm64_jp5",
                       "arm64_jp6", "arm64_jp7")

_REGIONS = json.dumps({
    "rear_fender": [[0.12, 0.44], [0.47, 0.37], [0.47, 0.86], [0.12, 0.80]],
})


# --------------------------------------------------------------------------
# Environment
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def stack(aws_stack):
    """This module's training-jobs / models tables and the bucket of the
    reused harness, with the real packaging, greengrass_publish and
    workflow_packaging modules bound to them."""
    import boto3

    mp = pytest.MonkeyPatch()
    mp.setenv("TRAINING_JOBS_TABLE", TRAINING_JOBS_TABLE_NAME)
    mp.setenv("MODELS_TABLE", MODELS_TABLE_NAME)
    client = boto3.client("dynamodb", region_name=REGION)
    for table_name, key, index in (
            (TRAINING_JOBS_TABLE_NAME, "training_id", "usecase-training-index"),
            (MODELS_TABLE_NAME, "model_id", "usecase-models-index")):
        client.create_table(
            TableName=table_name,
            KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": key, "AttributeType": "S"},
                {"AttributeName": "usecase_id", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[{
                "IndexName": index,
                "KeySchema": [{"AttributeName": "usecase_id", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }],
            BillingMode="PAY_PER_REQUEST",
        )
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket=BUCKET)
    packaging = _load_module("packaging.py", "portal_packaging_arm64_nvidia")
    publish = _load_module("greengrass_publish.py", "portal_gg_publish_arm64_nvidia")
    for module_name in ("workflow_packaging", "node_catalog_resolution",
                        "model_registry_snapshot"):
        sys.modules.pop(module_name, None)
    import workflow_packaging
    resource = boto3.resource("dynamodb", region_name=REGION)
    yield SimpleNamespace(
        packaging=packaging, publish=publish, workflow=workflow_packaging,
        s3=s3, training_jobs=resource.Table(TRAINING_JOBS_TABLE_NAME))
    mp.undo()
    sys.modules.pop("workflow_packaging", None)


@pytest.fixture(scope="module")
def deployed():
    """The floors compute-stack.ts deploys, parsed out of the source."""
    source = read_compute_stack_source()
    return SimpleNamespace(
        floors=extract_floor_map_literal(source),
        scalar=extract_scalar_default(source),
        stream=extract_env_json_map(STREAM_FLOOR_ENV, source),
        seg=extract_env_json_map(SEG_FLOOR_ENV, source),
    )


@pytest.fixture
def usecase(stack, aws_stack, deployed, monkeypatch):
    """A single-account use case whose bucket is the harness bucket, a
    DataScientist for the model steps, no polling sleeps, and the packager
    resolving the deployed floors."""
    monkeypatch.setattr(stack.publish.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(stack.workflow, "COMPONENT_STATUS_POLL_SECONDS", 0)
    monkeypatch.setattr(stack.workflow, "MIN_LOCAL_SERVER_VERSIONS",
                        dict(deployed.floors))
    monkeypatch.setattr(stack.workflow, "MIN_LOCAL_SERVER_VERSION",
                        deployed.scalar)
    monkeypatch.setattr(stack.workflow,
                        "STREAM_CAMERA_MIN_LOCAL_SERVER_VERSIONS",
                        dict(deployed.stream))
    monkeypatch.setattr(stack.workflow, "RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS",
                        dict(deployed.seg))
    usecase_id = f"uc-{uuid.uuid4()}"
    aws_stack.tables.usecases.put_item(Item={
        "usecase_id": usecase_id, "name": "arm64 NVIDIA packaging",
        "account_id": ACCOUNT_ID, "s3_bucket": BUCKET})
    user_id = f"user-{uuid.uuid4()}"
    aws_stack.tables.user_roles.put_item(Item={
        "user_id": user_id, "usecase_id": usecase_id, "role": "DataScientist"})
    return SimpleNamespace(usecase_id=usecase_id, user_id=user_id)


def package_and_publish(stack, usecase, record, gg, monkeypatch, targets,
                        component_version="1.0.0"):
    """Package the record for ``targets``, then publish it into ``gg``.
    Returns the publish response body."""
    response = stack.packaging.package_components(_training_event(
        "package", record["training_id"], usecase.user_id,
        {"targets": list(targets)}), None)
    assert response["statusCode"] == 200, response["body"]
    monkeypatch.setattr(stack.publish, "get_usecase_client",
                        lambda service, usecase_item, **kwargs: gg)
    response = stack.publish.publish_component(_training_event(
        "publish", record["training_id"], usecase.user_id, {
            "component_name": f"model-{record['model_name']}",
            "component_version": component_version,
            "friendly_name": record["model_name"],
        }), None)
    body = json.loads(response["body"])
    assert response["statusCode"] == 200, body
    assert [c for c in body["published_components"]
            if c["status"] != "published"] == [], body
    return body


def workflow_artifact(stack, workflow_id, arch, member, bucket=BUCKET):
    """One JSON member of the workflow artifact packaged for ``arch``."""
    key = (f"{COMPONENTS_ROOT}/{workflow_id}/1/1.0.0/"
           f"{arch}/workflow-{arch}.zip")
    body = stack.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        return json.loads(zf.read(member).decode("utf-8"))


def model_dependencies(recipe):
    """{model component name: dependency entry} of a recipe."""
    return {name: entry
            for name, entry in (recipe.get("ComponentDependencies") or {}).items()
            if name.startswith("model-")}


# ===========================================================================
# 1. Model components
# ===========================================================================

def test_model_components_depend_on_their_own_local_server(
        stack, usecase, monkeypatch):
    """The arm64-cuda component depends on the arm64Nvidia LocalServer and
    the jetson-xavier-jp7 component on the arm64JP7 one, each on that
    LocalServer only, and both recipes are for aarch64."""
    # Validates: Requirements 8.2, 8.3
    record = import_onnx_model(stack, usecase, "thor-model")
    gg = FakeGreengrass()
    body = package_and_publish(stack, usecase, record, gg, monkeypatch,
                               [JP7_PUBLISH_TARGET, PUBLISH_TARGET])
    assert sorted((c["target"], c["component_name"])
                  for c in body["published_components"]) == [
        (PUBLISH_TARGET, "model-thor-model-arm64-cuda"),
        (JP7_PUBLISH_TARGET, "model-thor-model-jetson-xavier-jp7"),
    ]
    nvidia = gg.recipe_of("model-thor-model-arm64-cuda")
    jp7 = gg.recipe_of("model-thor-model-jetson-xavier-jp7")
    for recipe in (nvidia, jp7):
        assert recipe["Manifests"][0]["Platform"] == AARCH64
    assert local_server_dependencies(nvidia) == {LOCAL_SERVER: {
        "VersionRequirement": "^1.0.0", "DependencyType": "HARD"}}
    assert local_server_dependencies(jp7) == {JP7_LOCAL_SERVER: {
        "VersionRequirement": "^1.0.0", "DependencyType": "HARD"}}


def test_default_targets_of_an_imported_model_include_arm64_cuda(
        stack, usecase, monkeypatch):
    """Packaging an imported ONNX model without naming targets produces the
    arm64-cuda entry beside the JetPack 7 one, from one uploaded artifact."""
    # Validates: Requirements 8.3
    record = import_onnx_model(stack, usecase, "thor-default")
    response = stack.packaging.package_components(_training_event(
        "package", record["training_id"], usecase.user_id, {}), None)
    body = json.loads(response["body"])
    assert response["statusCode"] == 200, body
    packaged = {entry["target"]: entry for entry in body["packaged_components"]
                if entry.get("status") == "packaged"}
    assert PUBLISH_TARGET in packaged
    assert JP7_PUBLISH_TARGET in packaged
    assert packaged[PUBLISH_TARGET]["component_package_s3"] \
        == packaged[JP7_PUBLISH_TARGET]["component_package_s3"]


# ===========================================================================
# 2. Workflow components
# ===========================================================================

def test_workflow_for_arm64_nvidia_depends_on_arm64nvidia_and_its_model(
        stack, usecase, env, monkeypatch):
    """Packaged for arm64_nvidia alone, the workflow depends on the model's
    arm64-cuda component and on the arm64Nvidia LocalServer, and on no
    component of another architecture."""
    # Validates: Requirements 8.1, 8.5
    record = import_onnx_model(stack, usecase, "thor-wf")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch,
                        [JP7_PUBLISH_TARGET, PUBLISH_TARGET])
    workflow = WorkflowEnv(env, stack, usecase, "thor-wf", gg, monkeypatch)
    status, payload = workflow.package([ARCH])
    assert status == 201, payload
    recipe = workflow.recipe()
    assert [m["Platform"] for m in recipe["Manifests"]] == [AARCH64]
    assert model_dependencies(recipe) == {"model-thor-wf-arm64-cuda": {
        "VersionRequirement": ">=0.0.0", "DependencyType": "HARD"}}
    assert local_server_dependencies(recipe) == {LOCAL_SERVER: {
        "VersionRequirement": ">=1.0.0", "DependencyType": "HARD"}}
    manifest = workflow_artifact(stack, workflow.workflow_id, ARCH,
                                 "manifest.json")
    assert manifest["targetArch"] == ARCH
    assert manifest["minLocalServerVersion"] == "1.0.0"
    assert manifest["minLocalServerVersions"][ARCH] == "1.0.0"


def test_workflow_for_jetpack_7_keeps_its_own_dependencies(
        stack, usecase, env, monkeypatch):
    """The same model and workflow packaged for arm64_jp7: the JetPack 7
    component and LocalServer, as before the new architecture existed."""
    # Validates: Requirements 8.5, 13.1
    record = import_onnx_model(stack, usecase, "thor-jp7")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch,
                        [JP7_PUBLISH_TARGET, PUBLISH_TARGET])
    workflow = WorkflowEnv(env, stack, usecase, "thor-jp7", gg, monkeypatch)
    status, payload = workflow.package(["arm64_jp7"])
    assert status == 201, payload
    recipe = workflow.recipe()
    assert model_dependencies(recipe) == {
        "model-thor-jp7-jetson-xavier-jp7": {
            "VersionRequirement": ">=0.0.0", "DependencyType": "HARD"}}
    assert local_server_dependencies(recipe) == {JP7_LOCAL_SERVER: {
        "VersionRequirement": ">=1.0.0", "DependencyType": "HARD"}}


def test_workflow_for_arm64_nvidia_and_jetpack_7(
        stack, usecase, env, monkeypatch):
    """Packaged for both, the recipe carries one aarch64 manifest per
    architecture, told apart by ``variant``. It names two LocalServer
    builds, so the LocalServer entry is omitted, like any multi-variant
    selection, and so are the model entries, whose names differ per
    target."""
    # Validates: Requirements 8.1
    record = import_onnx_model(stack, usecase, "thor-both")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch,
                        [JP7_PUBLISH_TARGET, PUBLISH_TARGET])
    workflow = WorkflowEnv(env, stack, usecase, "thor-both", gg, monkeypatch)
    status, payload = workflow.package(["arm64_jp7", ARCH])
    assert status == 201, payload
    recipe = workflow.recipe()
    assert [m["Platform"] for m in recipe["Manifests"]] == [
        dict(AARCH64, variant="arm64_jp7"),
        dict(AARCH64, variant=ARCH),
    ]
    assert local_server_dependencies(recipe) == {}
    assert model_dependencies(recipe) == {}
    for arch in ("arm64_jp7", ARCH):
        manifest = workflow_artifact(stack, workflow.workflow_id, arch,
                                     "manifest.json")
        assert manifest["targetArch"] == arch
        assert manifest["minLocalServerVersion"] == "1.0.0"
        # The map every variant-aware device reads its own floor from.
        assert manifest["minLocalServerVersions"]["arm64_jp7"] == "1.0.0"
        assert manifest["minLocalServerVersions"][ARCH] == "1.0.0"


def test_model_free_workflow_compiles_the_jetpack_7_pipeline(
        env, stack, usecase, monkeypatch):
    """A workflow without a model packages for arm64_nvidia, and its
    compiled pipeline is the one compiled for arm64_jp7 (the image is the
    JetPack 7 image) apart from the architecture it names."""
    # Validates: Requirements 8.1, 10.4
    harness = BindingPointsEnv(env, stack.workflow, monkeypatch,
                               cameraless_definition())
    status, payload = harness.package(["arm64_jp7", ARCH])
    assert status == 201, payload
    nvidia = harness.compiled_pipeline_text(ARCH)
    jp7 = harness.compiled_pipeline_text("arm64_jp7")
    assert ARCH in nvidia
    assert "arm64_jp7" not in nvidia
    assert nvidia.replace(ARCH, "arm64_jp7") == jp7
    item = harness.version_item()
    assert sorted(item["packaged_architectures"]) == ["arm64_jp7", ARCH]


# ===========================================================================
# 3. A model published for another architecture is not accepted
# ===========================================================================

def test_jetpack_7_model_component_is_not_accepted_for_arm64_nvidia(
        stack, usecase, env, monkeypatch):
    """A model with a jetson-xavier-jp7 component and no arm64-cuda one:
    packaging the workflow for arm64_nvidia is refused, naming the model,
    the architecture and its targets, and registers nothing. Publishing the
    model for arm64-cuda lifts the refusal."""
    # Validates: Requirements 8.5
    record = import_onnx_model(stack, usecase, "thor-jp7-only")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch,
                        [JP7_PUBLISH_TARGET])
    workflow = WorkflowEnv(env, stack, usecase, "thor-jp7-only", gg,
                           monkeypatch)
    registered = len(gg.created)
    status, payload = workflow.package([ARCH])
    assert status == 502, payload
    assert payload["error"]["code"] == "PACKAGING_FAILED"
    message = payload["error"]["message"]
    assert "thor-jp7-only" in message
    assert "arm64_nvidia (targets arm64-cuda or onnx-arm64-cuda)" in message
    assert "[jetson-xavier-jp7]" in message
    assert len(gg.created) == registered, "a component version was registered"

    package_and_publish(stack, usecase, record, gg, monkeypatch,
                        [JP7_PUBLISH_TARGET, PUBLISH_TARGET],
                        component_version="2.0.0")
    status, payload = workflow.package([ARCH])
    assert status == 201, payload
    assert list(model_dependencies(workflow.recipe())) == [
        "model-thor-jp7-only-arm64-cuda"]


def test_arm64_cuda_model_component_is_not_accepted_for_jetpack_7(
        stack, usecase, env, monkeypatch):
    """The other direction: a model published for arm64-cuda only does not
    serve an arm64_jp7 workflow."""
    # Validates: Requirements 8.5
    record = import_onnx_model(stack, usecase, "thor-cuda-only")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch,
                        [PUBLISH_TARGET])
    workflow = WorkflowEnv(env, stack, usecase, "thor-cuda-only", gg,
                           monkeypatch)
    registered = len(gg.created)
    status, payload = workflow.package(["arm64_jp7"])
    assert status == 502, payload
    assert payload["error"]["code"] == "PACKAGING_FAILED"
    message = payload["error"]["message"]
    assert "arm64_jp7 (targets jetson-xavier-jp7 or onnx-jetson-xavier-jp7)" \
        in message
    assert "[arm64-cuda]" in message
    assert len(gg.created) == registered, "a component version was registered"


@pytest.mark.parametrize("published,expected", [
    ([JP7_PUBLISH_TARGET, PUBLISH_TARGET], {"model-m-arm64-cuda"}),
    (["onnx-jetson-xavier-jp7", "onnx-arm64-cuda"], {"model-m-onnx-arm64-cuda"}),
    (["onnx-arm64-cuda", PUBLISH_TARGET, JP7_PUBLISH_TARGET, "x86_64-cuda"],
     {"model-m-arm64-cuda", "model-m-onnx-arm64-cuda"}),
])
def test_only_the_arm64_nvidia_targets_of_a_model_are_resolved(
        stack, published, expected):
    """Whatever else the model is published for, an arm64_nvidia workflow
    resolves its arm64-cuda and onnx-arm64-cuda components and no other."""
    # Validates: Requirements 8.5
    records = {"m": {"model_name": "m", "published_components": [
        {"component_name": f"model-m-{target.replace('_', '-')}",
         "component_version": "1.0.0", "target": target, "status": "published"}
        for target in published]}}
    resolved = stack.workflow.resolve_model_components(
        ["m"], "uc-unused", [ARCH], records=records)
    assert resolved == {"m": expected}


@pytest.mark.parametrize("published", [
    [JP7_PUBLISH_TARGET],
    ["onnx-jetson-xavier-jp7"],
    ["jetson-xavier-jp5", "jetson-xavier-jp6", JP7_PUBLISH_TARGET,
     "onnx-jetson-xavier-jp7", "arm64-cpu", "x86_64-cpu", "x86_64-cuda"],
])
def test_a_model_without_an_arm64_nvidia_target_is_refused(stack, published):
    # Validates: Requirements 8.5
    records = {"m": {"model_name": "m", "published_components": [
        {"component_name": f"model-m-{target.replace('_', '-')}",
         "component_version": "1.0.0", "target": target, "status": "published"}
        for target in published]}}
    with pytest.raises(stack.workflow.PackagingError) as excinfo:
        stack.workflow.resolve_model_components(
            ["m"], "uc-unused", [ARCH], records=records)
    assert "arm64_nvidia (targets arm64-cuda or onnx-arm64-cuda)" \
        in str(excinfo.value)


# ===========================================================================
# 4. Property 7: unverified features are refused, through the handler
# ===========================================================================

def published_model_record(name, detection_arch, model_type):
    """A Model_Registry record published for arm64-cuda and for
    jetson-xavier-jp7, so that no refusal below can come from a missing
    component."""
    return {
        "model_name": name,
        "model_type": model_type,
        "detection": {"detection_arch": detection_arch,
                      "output_mode": "instance"},
        "published_component": None,
        "published_components": [
            {"component_name": f"model-{name}-{target}",
             "component_version": "1.0.0", "target": target,
             "status": "published"}
            for target in (PUBLISH_TARGET, JP7_PUBLISH_TARGET)],
    }


def model_definition(model_name, with_layout=False, with_counter=False):
    """folder -> model_inference -> capture, plus a layout_check node on the
    model's output when ``with_layout``, and with a detection_counter node
    between the model and the capture when ``with_counter``."""
    nodes = [
        ("src", "folder_source", {"location": "/aws_dda/batch-input/"}),
        ("inf", "model_inference", {"modelName": model_name}),
        ("cap", "capture", {"output_path": "/aws_dda/captures"}),
    ]
    connections = [("src", "inf"), ("inf", "cap")]
    if with_counter:
        nodes.insert(2, ("count", "detection_counter", {}))
        connections[1:] = [("inf", "count"), ("count", "cap")]
    if with_layout:
        nodes.append(("layout", "layout_check", {"expected_regions": _REGIONS}))
        connections.append(("inf", "layout"))
    return {
        "schemaVersion": 1,
        "nodes": [{"id": node_id, "type": node_type,
                   "position": {"x": index * 100, "y": 0},
                   "parameters": parameters}
                  for index, (node_id, node_type, parameters) in enumerate(nodes)],
        "connections": [{"id": f"c{index}",
                         "from": {"node": source, "port": "out"},
                         "to": {"node": target, "port": "in"}}
                        for index, (source, target) in enumerate(connections)],
    }


def feature_harness(env, stack, monkeypatch, definition, *records):
    harness = BindingPointsEnv(env, stack.workflow, monkeypatch, definition)
    for record in records:
        stack.training_jobs.put_item(Item={
            "training_id": f"tr-{uuid.uuid4()}",
            "usecase_id": harness.usecase_id, "created_at": 1, **record})
    return harness


def assert_refused(harness, payload, status, code, **finding_fields):
    """The request was refused for arm64_nvidia with ``code`` and nothing
    was registered or recorded."""
    assert status == 409, payload
    error = payload["error"]
    assert error["code"] == code
    assert "'arm64_nvidia'" in error["message"]
    findings = error["details"]["findings"]
    assert [(f["code"], f["arch"]) for f in findings] == [(code, ARCH)]
    for field, value in finding_fields.items():
        assert findings[0][field] == value
    harness.greengrass.create_component_version.assert_not_called()
    assert "packaged_at" not in harness.version_item()


class TestUnverifiedFeaturesAreRefused:
    """**Property 7: Unverified features are refused.**"""

    def test_seg_workflow(self, env, stack, usecase, monkeypatch):
        # Validates: Requirements 9.2
        harness = feature_harness(
            env, stack, monkeypatch, model_definition("parts-seg"),
            published_model_record("parts-seg", "rf_detr_seg",
                                   "instance_segmentation"))
        status, payload = harness.package([ARCH])
        assert_refused(harness, payload, status,
                       "RFDETR_SEG_UNSUPPORTED_ARCH", models=["parts-seg"])

    def test_layout_check_workflow_without_a_configured_floor(
            self, env, stack, usecase, monkeypatch):
        """The Layout Check floor is per-deployment configuration:
        unconfigured, it is empty."""
        # Validates: Requirements 9.2
        monkeypatch.setattr(stack.workflow,
                            "LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS", {})
        harness = feature_harness(
            env, stack, monkeypatch,
            model_definition("car-gray", with_layout=True),
            published_model_record("car-gray", "rf_detr", "object_detection"))
        status, payload = harness.package([ARCH])
        assert_refused(harness, payload, status,
                       "LAYOUT_CHECK_UNSUPPORTED_ARCH", nodeIds=["layout"])

    def test_layout_check_workflow_with_every_other_floor_configured(
            self, env, stack, usecase, monkeypatch):
        # Validates: Requirements 9.2
        monkeypatch.setattr(
            stack.workflow, "LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS",
            {arch: "1.0.0" for arch in OTHER_ARCHITECTURES})
        harness = feature_harness(
            env, stack, monkeypatch,
            model_definition("car-gray-2", with_layout=True),
            published_model_record("car-gray-2", "rf_detr",
                                   "object_detection"))
        status, payload = harness.package([ARCH])
        assert_refused(harness, payload, status,
                       "LAYOUT_CHECK_UNSUPPORTED_ARCH", nodeIds=["layout"])

    def test_detection_workflow_without_those_features_packages(
            self, env, stack, usecase, monkeypatch):
        """The same model workflow with a plain detector and no
        layout_check node packages for arm64_nvidia: the refusals above are
        the features', not the architecture's."""
        # Validates: Requirements 8.1, 9.2
        harness = feature_harness(
            env, stack, monkeypatch, model_definition("car-plain"),
            published_model_record("car-plain", "rf_detr",
                                   "object_detection"))
        status, payload = harness.package([ARCH])
        assert status == 201, payload
        item = harness.version_item()
        assert item["has_stream_features"] is False
        assert item["has_rfdetr_seg_model"] is False
        assert item["has_layout_check"] is False
        assert list(item["packaged_architectures"]) == [ARCH]


# ===========================================================================
# 5. The stream camera floor carries arm64_nvidia, through the handler
# ===========================================================================

STREAM_URLS = {
    "rtsp_camera_source": "rtsp://192.0.2.10:554/s1",
    "rtmp_stream_source": "rtmp://192.0.2.10:1935/live/s1",
}


def stream_harness(env, stack, monkeypatch, node_type):
    """source -> capture, with a URL of the node type's own scheme."""
    definition = stream_definition(node_type)
    definition["nodes"][0]["parameters"]["url"] = STREAM_URLS[node_type]
    return BindingPointsEnv(env, stack.workflow, monkeypatch, definition)


def registered_recipe(harness):
    """The recipe of the component version the handler registered."""
    return json.loads(harness.greengrass.create_component_version
                      .call_args.kwargs["inlineRecipe"])


class TestStreamCameraWorkflowPackages:
    """Task 17 entered ``arm64_nvidia: 1.0.0`` in the stream camera floor."""

    @pytest.mark.parametrize("node_type", sorted(STREAM_URLS))
    def test_stream_workflow_packages_for_arm64_nvidia(
            self, env, stack, usecase, monkeypatch, node_type):
        """An RTSP and an RTMP workflow package for arm64_nvidia alone and
        depend on the arm64Nvidia LocalServer from 1.0.0 on."""
        # Validates: Requirements 8.1, 9.5
        harness = stream_harness(env, stack, monkeypatch, node_type)
        status, payload = harness.package([ARCH])
        assert status == 201, payload
        item = harness.version_item()
        assert item["has_stream_features"] is True
        assert list(item["packaged_architectures"]) == [ARCH]
        recipe = registered_recipe(harness)
        assert JP7_LOCAL_SERVER not in recipe["ComponentDependencies"]
        assert recipe["ComponentDependencies"][LOCAL_SERVER][
            "VersionRequirement"] == ">=1.0.0"
        assert list(local_server_dependencies(recipe)) == [LOCAL_SERVER]

    def test_stream_workflow_packages_with_jetpack_7(
            self, env, stack, usecase, monkeypatch):
        """Packaged for both, the recipe names no LocalServer, and each
        architecture's manifest carries its own floor: the stream camera
        floor of arm64_jp7 and of arm64_nvidia."""
        # Validates: Requirements 8.1, 9.5, 13.1
        harness = stream_harness(env, stack, monkeypatch, "rtsp_camera_source")
        status, payload = harness.package(["arm64_jp7", ARCH])
        assert status == 201, payload
        item = harness.version_item()
        assert item["has_stream_features"] is True
        assert sorted(item["packaged_architectures"]) == ["arm64_jp7", ARCH]
        assert local_server_dependencies(registered_recipe(harness)) == {}
        for arch, floor in (("arm64_jp7", "1.0.52"), (ARCH, "1.0.0")):
            manifest = workflow_artifact(
                stack, harness.workflow_id, arch, "manifest.json",
                bucket=harness.usecase_bucket)
            assert manifest["targetArch"] == arch
            assert manifest["minLocalServerVersion"] == floor

    def test_scene_analytics_workflow_packages_for_arm64_nvidia(
            self, env, stack, usecase, monkeypatch):
        """The floor covers the scene analytics nodes as well. A workflow
        whose only feature node is a detection counter, behind a detector
        and with no stream source, packages for arm64_nvidia as a stream
        feature workflow."""
        # Validates: Requirements 8.1, 9.5
        harness = feature_harness(
            env, stack, monkeypatch,
            model_definition("car-count", with_counter=True),
            published_model_record("car-count", "rf_detr",
                                   "object_detection"))
        status, payload = harness.package([ARCH])
        assert status == 201, payload
        item = harness.version_item()
        assert item["has_stream_features"] is True
        assert list(item["packaged_architectures"]) == [ARCH]
        recipe = registered_recipe(harness)
        assert recipe["ComponentDependencies"][LOCAL_SERVER][
            "VersionRequirement"] == ">=1.0.0"
        assert list(local_server_dependencies(recipe)) == [LOCAL_SERVER]
