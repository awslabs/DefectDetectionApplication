"""The LocalServer dependency of the Portal's x86 components.

A device recorded as ``x86_64_nvidia`` runs the NVIDIA GPU LocalServer,
``aws.edgeml.dda.LocalServer.amd64Nvidia``. Greengrass installs a
component's HARD dependencies, and the GPU and CPU LocalServers bind the same
host ports, so a component published for such a device must depend on the GPU
build and never on the CPU build ``aws.edgeml.dda.LocalServer.amd64``. x86 CPU
components keep the CPU build.

Covered here, end to end through the real handlers:

1. model components: ``packaging.package_components`` then
   ``greengrass_publish.publish_component`` for the ``x86_64-cpu`` and
   ``x86_64-cuda`` targets;
2. workflow components: ``workflow_packaging.handler`` for ``x86_64``,
   ``x86_64_nvidia`` and both, on top of the model published in 1;
3. a model component published before this fix (its ``x86_64-cuda`` recipe
   still depends on the CPU build) blocks an ``x86_64_nvidia`` workflow until
   the model is published again;
4. multi-account setups: ``shared_components`` copies the GPU LocalServer
   into a use case account, so the dependency resolves there.

Harness: the moto-backed conftest ``aws_stack`` and ``env`` fixtures, this
module's own training-jobs / models tables and bucket, and a Greengrass fake
(moto has no greengrassv2) that keeps every created recipe and serves it back
to the packager's arch-contradiction guard.
"""
import importlib.util
import io
import json
import os
import sys
import tarfile
import uuid
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from conftest import REGION

TRAINING_JOBS_TABLE_NAME = "test-training-jobs-x86-gpu-localserver"
MODELS_TABLE_NAME = "test-models-x86-gpu-localserver"
ACCOUNT_ID = "123456789012"
BUCKET = "test-x86-gpu-localserver-bucket"

_FUNCTIONS = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "functions"))

#: Independent oracles (not read back from the modules under test).
CPU_LOCAL_SERVER = "aws.edgeml.dda.LocalServer.amd64"
GPU_LOCAL_SERVER = "aws.edgeml.dda.LocalServer.amd64Nvidia"
LOCAL_SERVER_PREFIX = "aws.edgeml.dda.LocalServer."
X86_TARGETS = ["x86_64-cpu", "x86_64-cuda"]


def _load_module(filename, name):
    """Load a functions/*.py module under a distinct module name (inside the
    moto mock, so module-level boto3 clients bind to the fake AWS)."""
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(_FUNCTIONS, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def local_server_dependencies(recipe):
    """{LocalServer component name: dependency entry} of a recipe."""
    return {name: entry
            for name, entry in (recipe.get("ComponentDependencies") or {}).items()
            if name.startswith(LOCAL_SERVER_PREFIX)}


# ---------------------------------------------------------------------------
# Greengrass fake
# ---------------------------------------------------------------------------

def component_arn(name, version=None):
    arn = f"arn:aws:greengrass:{REGION}:{ACCOUNT_ID}:components:{name}"
    return f"{arn}:versions:{version}" if version else arn


class FakeGreengrass:
    """The greengrassv2 calls of the model publisher and the workflow
    packager. Every created version is DEPLOYABLE at once; ``get_component``
    serves its recipe back, which is what the packager's arch-contradiction
    guard reads for each resolved model component."""

    def __init__(self):
        self.recipes = {}   # versioned arn -> recipe
        self.latest = {}    # component name -> versioned arn of its newest version
        self.created = []   # every accepted recipe, in order

    def create_component_version(self, inlineRecipe, tags=None):
        recipe = json.loads(inlineRecipe)
        arn = component_arn(recipe["ComponentName"], recipe["ComponentVersion"])
        self.recipes[arn] = recipe
        self.latest[recipe["ComponentName"]] = arn
        self.created.append(recipe)
        return {"arn": arn}

    def describe_component(self, arn):
        return {"status": {"componentState": "DEPLOYABLE", "message": ""}}

    def get_component(self, arn, recipeOutputFormat):
        return {"recipe": json.dumps(self.recipes[arn]).encode("utf-8")}

    def get_paginator(self, operation):
        fake = self

        class _Paginator:
            def paginate(self, **kwargs):
                if operation == "list_components":
                    yield {"components": [
                        {"componentName": name, "arn": component_arn(name),
                         "latestVersion": {"arn": arn}}
                        for name, arn in sorted(fake.latest.items())]}
                elif operation == "list_component_versions":
                    prefix = kwargs["arn"] + ":versions:"
                    yield {"componentVersions": [
                        {"componentVersion": arn[len(prefix):], "arn": arn}
                        for arn in fake.recipes if arn.startswith(prefix)]}
                else:  # pragma: no cover - unexpected call in these paths
                    raise AssertionError(f"unexpected paginator: {operation}")

        return _Paginator()

    def recipe_of(self, name):
        """The newest recipe created for ``name``."""
        return self.recipes[self.latest[name]]


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def stack(aws_stack):
    """This module's training-jobs / models tables and bucket, with the real
    packaging, greengrass_publish and workflow_packaging modules bound to
    them."""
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

    packaging = _load_module("packaging.py", "portal_packaging_x86_gpu_ls")
    publish = _load_module("greengrass_publish.py", "portal_gg_publish_x86_gpu_ls")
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


@pytest.fixture
def usecase(stack, aws_stack, monkeypatch):
    """A single-account use case whose bucket is this module's bucket, a
    DataScientist for the model steps, and no publish polling sleeps."""
    monkeypatch.setattr(stack.publish.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(stack.workflow, "COMPONENT_STATUS_POLL_SECONDS", 0)
    usecase_id = f"uc-{uuid.uuid4()}"
    aws_stack.tables.usecases.put_item(Item={
        "usecase_id": usecase_id, "name": "x86 GPU LocalServer",
        "account_id": ACCOUNT_ID, "s3_bucket": BUCKET})
    user_id = f"user-{uuid.uuid4()}"
    aws_stack.tables.user_roles.put_item(Item={
        "user_id": user_id, "usecase_id": usecase_id, "role": "DataScientist"})
    return SimpleNamespace(usecase_id=usecase_id, user_id=user_id)


# ---------------------------------------------------------------------------
# Model steps: import record -> package -> publish
# ---------------------------------------------------------------------------

def _onnx_package_tar():
    """An imported ONNX package (is_onnx_import), as Smart Import writes it."""
    manifest = {
        "runtime": "onnx",
        "runtime_artifact": "model.onnx",
        "model_graph": {"stages": [{"type": "yolo_object_detection",
                                    "input_shape": [1, 3, 640, 640]}]},
        "input_shape": [1, 3, 640, 640],
    }
    members = {
        "config.yaml": b"dataset:\n  image_width: 640\n  image_height: 640\n",
        "export_artifacts/manifest.json": json.dumps(manifest).encode("utf-8"),
        "export_artifacts/model.onnx": b"onnx-protobuf-placeholder",
    }
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path, data in members.items():
            info = tarfile.TarInfo(name=path)
            info.size = len(data)
            info.mtime = 1_700_000_000
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _training_event(action, training_id, user_id, body):
    return {
        "httpMethod": "POST",
        "path": f"/api/v1/training/{training_id}/{action}",
        "pathParameters": {"id": training_id},
        "body": json.dumps(body),
        "requestContext": {"authorizer": {"claims": {
            "sub": user_id, "email": f"{user_id}@example.com",
            "cognito:username": user_id}}},
    }


def import_onnx_model(stack, usecase, model_name):
    """An imported ONNX model record with its package in S3."""
    training_id = str(uuid.uuid4())
    key = f"imports/{training_id}/model.tar.gz"
    stack.s3.put_object(Bucket=BUCKET, Key=key, Body=_onnx_package_tar())
    record = {
        "training_id": training_id,
        "usecase_id": usecase.usecase_id,
        "model_name": model_name,
        "model_type": "object_detection",
        "source": "imported",
        "status": "Completed",
        "metadata": {"framework": "ONNX", "model_file": "model.onnx"},
        "artifact_s3": f"s3://{BUCKET}/{key}",
        "created_at": 1_700_000_000_000,
        "updated_at": 1_700_000_000_000,
    }
    stack.training_jobs.put_item(Item=record)
    return record


def package_and_publish(stack, usecase, record, gg, monkeypatch,
                        component_version="1.0.0"):
    """Package the record for both x86 targets, then publish it into ``gg``.
    Returns the publish response body."""
    response = stack.packaging.package_components(_training_event(
        "package", record["training_id"], usecase.user_id,
        {"targets": X86_TARGETS}), None)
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


# ---------------------------------------------------------------------------
# Workflow steps: a workflow using the model -> package
# ---------------------------------------------------------------------------

def model_workflow_definition(model_name):
    """folder_source -> model_inference -> mqtt_publish, bound to one model."""
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "src", "type": "folder_source", "position": {"x": 0, "y": 0},
             "parameters": {"location": "/data/images"}},
            {"id": "inf", "type": "model_inference",
             "position": {"x": 200, "y": 0},
             "parameters": {"modelName": model_name}},
            {"id": "pub", "type": "mqtt_publish", "position": {"x": 400, "y": 0},
             "parameters": {"topic": "results", "broker_host": "localhost"}},
        ],
        "connections": [
            {"id": "c1", "from": {"node": "src", "port": "out"},
             "to": {"node": "inf", "port": "in"}},
            {"id": "c2", "from": {"node": "inf", "port": "out"},
             "to": {"node": "pub", "port": "in"}},
        ],
    }


class WorkflowEnv:
    """A validated workflow version bound to the model, packaged through
    workflow_packaging.handler into the same Greengrass fake."""

    def __init__(self, env, stack, usecase, model_name, gg, monkeypatch):
        self.env = env
        self.stack = stack
        self.gg = gg
        self.user = env.make_user(role="UseCaseAdmin")
        status, payload = env.invoke("POST", "/workflows", self.user, body={
            "usecase_id": usecase.usecase_id,
            "name": "x86 model workflow",
            "definition": model_workflow_definition(model_name),
        })
        assert status == 201, payload
        self.workflow_id = payload["workflow"]["workflow_id"]
        env.stack.tables.versions.update_item(
            Key={"workflow_id": self.workflow_id, "version": 1},
            UpdateExpression="SET validation_status = :v",
            ExpressionAttributeValues={":v": {
                "status": "passed", "validated_at": 1,
                "findings_key": "findings/none.json"}},
        )

        def usecase_client(service_name, usecase_item, session_name=None,
                           region=None):
            if service_name == "s3":
                return stack.s3
            if service_name == "greengrassv2":
                return gg
            raise AssertionError(f"unexpected usecase client: {service_name}")

        monkeypatch.setattr(stack.workflow, "get_usecase_client", usecase_client)

    def package(self, architectures):
        event = self.env.event(
            "POST", "/workflows/{id}/package", self.user,
            workflow_id=self.workflow_id, body={"architectures": architectures})
        response = self.stack.workflow.handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    def recipe(self):
        return self.gg.recipe_of(f"dda.workflow.{self.workflow_id}")


# ===========================================================================
# 1. Model components
# ===========================================================================

def test_x86_model_components_depend_on_their_own_local_server(
        stack, usecase, monkeypatch):
    """The x86_64-cpu component depends on the CPU LocalServer and the
    x86_64-cuda component on the GPU LocalServer only."""
    record = import_onnx_model(stack, usecase, "x86-model")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch)

    cpu = gg.recipe_of("model-x86-model-x86-64-cpu")
    gpu = gg.recipe_of("model-x86-model-x86-64-cuda")
    for recipe in (cpu, gpu):
        assert recipe["Manifests"][0]["Platform"] == {
            "os": "linux", "architecture": "amd64"}
    assert local_server_dependencies(cpu) == {CPU_LOCAL_SERVER: {
        "VersionRequirement": "^1.0.0", "DependencyType": "HARD"}}
    assert local_server_dependencies(gpu) == {GPU_LOCAL_SERVER: {
        "VersionRequirement": "^1.0.0", "DependencyType": "HARD"}}


# ===========================================================================
# 2. Workflow components
# ===========================================================================

@pytest.mark.parametrize("architectures,model_component,local_server", [
    (["x86_64"], "model-x86-wf-x86-64-cpu", CPU_LOCAL_SERVER),
    (["x86_64_nvidia"], "model-x86-wf-x86-64-cuda", GPU_LOCAL_SERVER),
])
def test_x86_workflow_component_depends_on_its_own_local_server(
        stack, usecase, env, monkeypatch, architectures, model_component,
        local_server):
    """A workflow packaged for one x86 architecture depends on that
    architecture's model component and LocalServer build, and on no other
    LocalServer."""
    record = import_onnx_model(stack, usecase, "x86-wf")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch)
    workflow = WorkflowEnv(env, stack, usecase, "x86-wf", gg, monkeypatch)

    status, payload = workflow.package(architectures)
    assert status == 201, payload
    dependencies = workflow.recipe()["ComponentDependencies"]
    assert dependencies[model_component] == {
        "VersionRequirement": ">=0.0.0", "DependencyType": "HARD"}
    floor = stack.workflow.min_local_server_version_for(architectures[0])
    assert local_server_dependencies(workflow.recipe()) == {local_server: {
        "VersionRequirement": ">=" + floor, "DependencyType": "HARD"}}


def test_workflow_for_both_x86_architectures_depends_on_no_local_server(
        stack, usecase, env, monkeypatch):
    """Packaged for x86_64 and x86_64_nvidia, the recipe names two
    LocalServer builds. Greengrass would install both on any device, so the
    LocalServer entry is omitted, like any multi-variant selection, and so
    are the model entries, whose names differ per target."""
    record = import_onnx_model(stack, usecase, "x86-both")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch)
    workflow = WorkflowEnv(env, stack, usecase, "x86-both", gg, monkeypatch)

    status, payload = workflow.package(["x86_64", "x86_64_nvidia"])
    assert status == 201, payload
    recipe = workflow.recipe()
    assert local_server_dependencies(recipe) == {}
    assert not any(name.startswith("model-")
                   for name in recipe.get("ComponentDependencies") or {})
    assert [m["Platform"] for m in recipe["Manifests"]] == [
        {"os": "linux", "architecture": "amd64", "runtime": "nvidia"},
        {"os": "linux", "architecture": "amd64"},
    ]


# ===========================================================================
# 3. A model component published before this fix
# ===========================================================================

def test_stale_gpu_model_component_blocks_the_gpu_workflow_until_republished(
        stack, usecase, env, monkeypatch):
    """Greengrass component versions are immutable: an x86_64-cuda model
    version published before this fix keeps its dependency on the CPU
    LocalServer. Packaging an x86_64_nvidia workflow on it is refused, naming
    the component, until the model is published again."""
    record = import_onnx_model(stack, usecase, "x86-stale")
    gg = FakeGreengrass()
    package_and_publish(stack, usecase, record, gg, monkeypatch)
    stale_name = "model-x86-stale-x86-64-cuda"
    stale = json.loads(json.dumps(gg.recipe_of(stale_name)))
    stale["ComponentDependencies"] = {CPU_LOCAL_SERVER: {
        "VersionRequirement": "^1.0.0", "DependencyType": "HARD"}}
    gg.create_component_version(inlineRecipe=json.dumps(stale))
    workflow = WorkflowEnv(env, stack, usecase, "x86-stale", gg, monkeypatch)
    registered = len(gg.created)

    status, payload = workflow.package(["x86_64_nvidia"])
    assert status == 502, payload
    assert payload["error"]["code"] == "PACKAGING_FAILED"
    message = payload["error"]["message"]
    # The brackets pin the list of contradicting variants. The bare CPU name
    # is a prefix of the GPU name, which the message always prints as the
    # expected variant.
    assert stale_name in message and f"[{CPU_LOCAL_SERVER}]" in message
    assert "x86_64_nvidia" in message
    assert len(gg.created) == registered, "a component version was registered"

    package_and_publish(stack, usecase, record, gg, monkeypatch,
                        component_version="2.0.0")
    status, payload = workflow.package(["x86_64_nvidia"])
    assert status == 201, payload
    assert local_server_dependencies(workflow.recipe()) == {GPU_LOCAL_SERVER: {
        "VersionRequirement":
            ">=" + stack.workflow.min_local_server_version_for("x86_64_nvidia"),
        "DependencyType": "HARD"}}


# ===========================================================================
# 4. Multi-account setups: the GPU LocalServer is copied to use case accounts
# ===========================================================================

PORTAL_ACCOUNT = "111111111111"
USECASE_ACCOUNT = "222222222222"


class FakePortalGreengrass:
    """Portal-account Greengrass: the latest published version of each
    portal-managed component, and its recipe."""

    def __init__(self, published):
        self.published = dict(published)   # component name -> version

    def list_component_versions(self, arn, nextToken=None):
        name = arn.rsplit(":components:", 1)[1]
        if name not in self.published:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException",
                                         "Message": "not found"}},
                              "ListComponentVersions")
        return {"componentVersions": [{"componentVersion": self.published[name]}]}

    def get_component(self, arn, recipeOutputFormat):
        name, version = arn.rsplit(":components:", 1)[1].split(":versions:")
        assert self.published.get(name) == version, arn
        return {"recipe": json.dumps({
            "RecipeFormatVersion": "2020-01-25",
            "ComponentName": name,
            "ComponentVersion": version,
            "Manifests": [{"Platform": {"os": "linux", "architecture": "amd64"}}],
        }).encode("utf-8")}


class FakeUsecaseGreengrass:
    """Use case account Greengrass: records the copied recipes."""

    class exceptions:
        class ConflictException(Exception):
            pass

    def __init__(self):
        self.created = []

    def create_component_version(self, inlineRecipe, tags=None):
        recipe = json.loads(inlineRecipe)
        self.created.append(recipe)
        return {"arn": (f"arn:aws:greengrass:{REGION}:{USECASE_ACCOUNT}:"
                        f"components:{recipe['ComponentName']}:versions:"
                        f"{recipe['ComponentVersion']}")}


@pytest.fixture(scope="module")
def shared_components(aws_stack):
    mp = pytest.MonkeyPatch()
    mp.setenv("PORTAL_ACCOUNT_ID", PORTAL_ACCOUNT)
    mp.setenv("AWS_REGION", REGION)
    sys.modules.pop("shared_components", None)
    import shared_components
    yield shared_components
    mp.undo()
    sys.modules.pop("shared_components", None)


def provision(shared_components, monkeypatch, published):
    """Run provision_shared_components_for_usecase against fakes; returns
    (results, recipes created in the use case account, table items)."""
    usecase_gg = FakeUsecaseGreengrass()
    items = []
    monkeypatch.setattr(shared_components, "_component_cache", {})
    monkeypatch.setattr(shared_components, "greengrass_portal",
                        FakePortalGreengrass(published))
    monkeypatch.setattr(shared_components, "assume_cross_account_role",
                        lambda role_arn, external_id: {"AccessKeyId": "test"})
    monkeypatch.setattr(shared_components, "create_boto3_client",
                        lambda service, credentials, region: usecase_gg)
    monkeypatch.setattr(shared_components, "dynamodb", SimpleNamespace(
        Table=lambda name: SimpleNamespace(
            put_item=lambda Item: items.append(Item))))
    results = shared_components.provision_shared_components_for_usecase(
        usecase_id="uc-multi-account",
        usecase_account_id=USECASE_ACCOUNT,
        cross_account_role_arn=f"arn:aws:iam::{USECASE_ACCOUNT}:role/DDAPortalAccessRole",
        external_id="ext-1",
        user_id="portal-admin",
        usecase_region=REGION,
    )
    return results, usecase_gg.created, items


def test_gpu_local_server_is_copied_into_the_usecase_account(
        shared_components, monkeypatch):
    results, created, items = provision(shared_components, monkeypatch, {
        CPU_LOCAL_SERVER: "1.0.56",
        GPU_LOCAL_SERVER: "1.0.5",
    })
    assert [(r["ComponentName"], r["ComponentVersion"]) for r in created] == [
        (CPU_LOCAL_SERVER, "1.0.56"), (GPU_LOCAL_SERVER, "1.0.5")]
    copied = {r["component_name"]: r for r in results
              if r["component_name"].startswith(LOCAL_SERVER_PREFIX)}
    assert copied[GPU_LOCAL_SERVER]["status"] == "shared"
    assert copied[GPU_LOCAL_SERVER]["platform"] == "amd64Nvidia"
    assert copied[CPU_LOCAL_SERVER]["platform"] == "amd64"
    assert {(i["component_name"], i["platform"]) for i in items} == {
        (CPU_LOCAL_SERVER, "amd64"), (GPU_LOCAL_SERVER, "amd64Nvidia")}


def test_portal_without_a_gpu_build_still_copies_the_other_variants(
        shared_components, monkeypatch):
    results, created, items = provision(shared_components, monkeypatch, {
        CPU_LOCAL_SERVER: "1.0.56",
    })
    assert [r["ComponentName"] for r in created] == [CPU_LOCAL_SERVER]
    assert [r["component_name"] for r in results
            if r["component_name"].startswith(LOCAL_SERVER_PREFIX)] == [
        CPU_LOCAL_SERVER]
    assert all(r["status"] == "shared" for r in results)
