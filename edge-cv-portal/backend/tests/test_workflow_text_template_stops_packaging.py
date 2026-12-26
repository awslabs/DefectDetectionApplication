"""
A workflow version whose output node holds a text template that the device
can render for no values is stopped before it is packaged
(functions/workflow_validation.py, functions/workflow_packaging.py).

The validator reports such a template as the error
TEXT_TEMPLATE_UNRENDERABLE (workflow_core/validator/checks.py). This file
shows what that does at the two routes, with moto DynamoDB and S3:

- POST /workflows/{id}/validate answers with the finding and records the
  version as failed, and POST /workflows/{id}/package then refuses the
  version (VALIDATION_FAILED);
- a version that was recorded as passed before the validator had the
  check is refused by POST /workflows/{id}/package too: the compiler runs
  the validator again (COMPILATION_FAILED), and no component is registered;
- the same workflow with the template written the way the finding says
  passes validation.

The template is the one a JSON message is most often written as by
mistake: a JSON object with single braces as the payload_template of an
MQTT Publish node in text mode.
"""
import json
import sys
import uuid
from unittest.mock import MagicMock

import pytest

CODE = "TEXT_TEMPLATE_UNRENDERABLE"

SINGLE_BRACES = '{"verdict": "{bedrock.check.verdict}", "station": "{station}"}'
DOUBLED_BRACES = '{{"verdict": "{bedrock.check.verdict}", "station": "{station}"}}'


def definition(payload_template):
    """folder_source -> bedrock_inference -> mqtt_publish (text mode)."""
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "src", "type": "folder_source", "position": {"x": 0, "y": 0},
             "parameters": {"location": "/data/images"}},
            {"id": "check", "type": "bedrock_inference", "position": {"x": 200, "y": 0},
             "parameters": {"prompt": "Is the part damaged?"}},
            {"id": "publish", "type": "mqtt_publish", "position": {"x": 400, "y": 0},
             "parameters": {"topic": "factory/line1/inspection", "greengrass": True,
                            "payload_template": payload_template}},
        ],
        "connections": [
            {"id": "c1", "from": {"node": "src", "port": "out"},
             "to": {"node": "check", "port": "in"}},
            {"id": "c2", "from": {"node": "check", "port": "out"},
             "to": {"node": "publish", "port": "in"}},
        ],
    }


@pytest.fixture(scope="module")
def validation(aws_stack):
    """workflow_validation imported inside the moto mock."""
    sys.modules.pop("workflow_validation", None)
    import workflow_validation
    yield workflow_validation
    sys.modules.pop("workflow_validation", None)


@pytest.fixture(scope="module")
def packaging(aws_stack):
    """workflow_packaging imported inside the moto mock."""
    sys.modules.pop("workflow_packaging", None)
    import workflow_packaging
    return workflow_packaging


class Harness:
    """A use case with a bucket, one workflow version, and the two routes."""

    def __init__(self, env, validation, packaging, monkeypatch, payload_template):
        self.env = env
        self.validation = validation
        self.packaging = packaging
        monkeypatch.setattr(packaging, "COMPONENT_STATUS_POLL_SECONDS", 0)
        self.user = env.make_user(role="UseCaseAdmin")
        self.usecase_bucket = f"usecase-bucket-{uuid.uuid4()}"
        env.s3.create_bucket(Bucket=self.usecase_bucket)
        self.usecase_id = env.create_usecase("Text template test")
        env.stack.tables.usecases.update_item(
            Key={"usecase_id": self.usecase_id},
            UpdateExpression="SET s3_bucket = :bucket",
            ExpressionAttributeValues={":bucket": self.usecase_bucket})
        status, payload = env.invoke("POST", "/workflows", self.user, body={
            "usecase_id": self.usecase_id, "name": "publishes a verdict",
            "definition": definition(payload_template)})
        assert status == 201, payload
        self.workflow_id = payload["workflow"]["workflow_id"]
        self.greengrass = MagicMock(name="greengrassv2")

        def fake_get_usecase_client(service_name, usecase, session_name=None,
                                    region=None):
            if service_name == "s3":
                return env.s3
            if service_name == "greengrassv2":
                return self.greengrass
            raise AssertionError(f"unexpected usecase client: {service_name}")
        monkeypatch.setattr(packaging, "get_usecase_client", fake_get_usecase_client)

    def validate(self):
        event = self.env.event("POST", "/workflows/{id}/validate", self.user,
                               workflow_id=self.workflow_id, body={})
        response = self.validation.handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    def package(self):
        event = self.env.event("POST", "/workflows/{id}/package", self.user,
                               workflow_id=self.workflow_id,
                               body={"architectures": ["x86_64"]})
        response = self.packaging.handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    def version_item(self):
        return self.env.stack.tables.versions.get_item(
            Key={"workflow_id": self.workflow_id, "version": 1})["Item"]

    def record_as_passed(self):
        """The record of a version that passed validation earlier."""
        self.env.stack.tables.versions.update_item(
            Key={"workflow_id": self.workflow_id, "version": 1},
            UpdateExpression="SET validation_status = :v",
            ExpressionAttributeValues={
                ":v": {"status": "passed", "validated_at": 1,
                       "findings_key": "findings/none.json"}})


@pytest.fixture
def harness(env, validation, packaging, monkeypatch):
    def make(payload_template):
        return Harness(env, validation, packaging, monkeypatch, payload_template)
    return make


def test_validate_reports_the_template_and_records_the_version_as_failed(harness):
    workflow = harness(SINGLE_BRACES)
    status, body = workflow.validate()
    assert status == 200, body
    assert body["passed"] is False
    assert body["error_count"] == 1
    (finding,) = [f for f in body["findings"] if f["code"] == CODE]
    assert finding["severity"] == "error"
    assert finding["nodeId"] == "publish"
    assert finding["message"].startswith(
        "Node 'publish': parameter 'payload_template': the template holds a "
        "JSON object written with single braces")
    assert "write the object's braces doubled" in finding["message"]
    assert "set 'payload_format' to json" in finding["message"]
    assert workflow.version_item()["validation_status"]["status"] == "failed"


def test_package_refuses_the_version_that_failed_validation(harness):
    workflow = harness(SINGLE_BRACES)
    workflow.validate()
    status, body = workflow.package()
    assert status == 400, body
    assert body["error"]["code"] == "VALIDATION_FAILED"
    workflow.greengrass.create_component_version.assert_not_called()
    assert not workflow.version_item().get("component_arn")


def test_package_refuses_a_version_that_passed_validation_before_the_check(harness):
    workflow = harness(SINGLE_BRACES)
    workflow.record_as_passed()
    status, body = workflow.package()
    assert status == 400, body
    assert body["error"]["code"] == "COMPILATION_FAILED"
    (error,) = body["error"]["details"]["errors"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["nodeId"] == "publish"
    assert error["message"].startswith(
        "Node 'publish': parameter 'payload_template': the template holds a "
        "JSON object written with single braces")
    workflow.greengrass.create_component_version.assert_not_called()
    item = workflow.version_item()
    assert not item.get("component_arn")
    assert "packaged_architectures" not in item


def test_the_template_written_as_the_finding_says_passes_validation(harness):
    workflow = harness(DOUBLED_BRACES)
    status, body = workflow.validate()
    assert status == 200, body
    assert [f for f in body["findings"] if f["code"] == CODE] == []
    assert body["passed"] is True
    assert workflow.version_item()["validation_status"]["status"] == "passed"
