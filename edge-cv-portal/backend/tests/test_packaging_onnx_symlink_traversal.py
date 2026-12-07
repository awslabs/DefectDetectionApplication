# -*- coding: utf-8 -*-
"""Smart-Import -> ONNX symlink / path-traversal fix (CWE-59).

Mirrors the detector-conversion hostile-artifact suite
(test_packaging_detector_conversion.py, case "symlink") for the two sibling
functions that ingest an attacker-supplied model.tar.gz:

  * functions/model_import.py :: validate_model_artifact   (import validation)
  * functions/packaging.py    :: package_onnx_component     (component packaging)

Both now expand the archive through detector_conversion.safe_extractall, which
rejects any symlink / hard-link / device / absolute-path / '..' member BEFORE
anything is read, copied, or staged, and fails closed exactly like the
detector-conversion precedent (ConversionValidationError, rule 'tar-member';
the package_components handler surfaces HTTP 422). The located model file
additionally gets a regular-file guard (G2).

Covered:
* Fix Checking (Property 1) -- a crafted model.tar.gz whose
  export_artifacts/model.onnx is a symlink / hard-link, or that carries an
  absolute-path, '..'-traversal, or device/special-node (FIFO) member, is
  REJECTED at import AND at package, with S3 mocked and NOTHING uploaded;
  through the handler it fails closed as HTTP 422 / rule 'tar-member' and the
  record transitions Completed -> Failed with a reason (Req 2.6, task 6.1). The
  symlink target is a LOCAL marker file (never /proc/self/environ or any real
  secret), matching the task verification harness.
* Preservation (Property 2, F(X) = F'(X)) -- a well-formed BYO-ONNX package
  (regular-file config.yaml, mochi.json, export_artifacts/manifest.json and a
  regular-file export_artifacts/model.onnx) still validates with the identical
  valid / metadata / files_found, and still packages to a BYTE-IDENTICAL
  component ZIP (exact member bytes and manifest.json after the dataset merge)
  uploaded to the EXACT same bucket/key, returning the EXACT same s3_uri -- with
  the component UUID and ZIP timestamps/mode frozen so the artifact identity is
  pinned, not just a URI pattern.
* Bounded failure reason -- a GNU/PAX long-link member (a symlink whose target
  exceeds DynamoDB's 400 KB item limit) still fails closed through
  package_components: the rejection reason is BOUNDED before it is persisted /
  returned, so the record transitions Completed -> Failed with HTTP 422 (not the
  HTTP 500 an oversized DynamoDB write would raise) and nothing is uploaded.
* Property-based (Hypothesis) -- the generative invariants the spec's Testing
  Strategy called for: any randomly-placed hostile member is always rejected at
  both import and package with nothing uploaded (Fix Checking); a well-formed
  package with arbitrary opaque model.onnx bytes always packages to a
  byte-identical component ZIP (Preservation).

The unchanged detector-conversion regression suite lives in
test_packaging_detector_conversion.py (Req 3.4) and is not duplicated here.

Harness: the moto-backed conftest `aws_stack` fixture plus this module's own
training-jobs table and use-case bucket; the real packaging / model_import
modules are loaded inside the mock. S3 is mocked, everything runs offline.

Run (needs the tests-directory conftest -- no --noconftest), from
edge-cv-portal/backend/tests:
    python3 -m pytest test_packaging_onnx_symlink_traversal.py -q -p no:cacheprovider

# Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 3.1, 3.2
"""
import importlib.util
import io
import json
import os
import string
import sys
import tarfile
import uuid
import zipfile
from types import SimpleNamespace

import boto3
import pytest
from hypothesis import given, settings, strategies as st

import detector_conversion as dc
from conftest import REGION

ACCOUNT_ID = "123456789012"
BUCKET = "test-onnx-symlink-usecase-bucket"
TJ_TABLE = "test-training-jobs-onnx-symlink"
STAGE_TYPE = "yolo_object_detection"
MODEL_ONNX_BYTES = b"REGULAR-ONNX-MODEL-BYTES-" + uuid.uuid4().hex.encode()

_HERE = os.path.dirname(os.path.abspath(__file__))
_FUNCTIONS = os.path.abspath(os.path.join(_HERE, "..", "functions"))

# A well-formed BYO-ONNX package (mirrors the Smart-Import export contract used
# by test_onnx_jetson_publish_packaging_exploration.byo_onnx_package_tar).
_CONFIG_YAML = (
    "dataset:\n"
    "  image_width: 640\n"
    "  image_height: 640\n"
).encode("utf-8")
_MOCHI = {"stages": [{"input_shape": [1, 3, 640, 640], "type": "object_detection"}]}
_MANIFEST = {
    "runtime": "onnx",
    "runtime_artifact": "model.onnx",
    "model_graph": {"stages": [{"type": STAGE_TYPE, "input_shape": [1, 3, 640, 640]}]},
    "input_shape": [1, 3, 640, 640],
}

# Independent oracles for Preservation (restated, not read back from the code
# under test, so the assertions cannot drift with a behavior change).
EXPECTED_METADATA = {
    "image_width": 640,
    "image_height": 640,
    "input_shape": [1, 3, 640, 640],
    "model_type": "object_detection",
    "pt_file": "model.onnx",
    "model_file": "model.onnx",
    "framework": "ONNX",
    "framework_version": "onnx",
}
EXPECTED_FILES_FOUND = [
    "config.yaml",
    "mochi.json",
    "export_artifacts/manifest.json",
    "export_artifacts/model.onnx",
]
EXPECTED_MANIFEST = {**_MANIFEST, "dataset": {"image_width": 640, "image_height": 640}}

# Deterministic-output oracles for the component ZIP (Preservation, Property 2).
# This security fix does not touch the well-formed packaging path, so F'(X) must
# reproduce the pre-fix artifact byte for byte. Freezing the component UUID and
# the ZIP entry timestamps/mode (see _freeze_zip_metadata) makes the upload
# fully deterministic, so the preservation test pins the EXACT s3_uri, key, and
# uploaded object bytes instead of a URI pattern and decoded content.
FIXED_COMPONENT_UUID = uuid.UUID("dda00000-0000-4ab1-8ddd-0000000dda00")
_COMPONENT_UUID = str(FIXED_COMPONENT_UUID).split("-")[-1]  # packaging: uuid4()[-group]
EXPECTED_KEY = (f"model_artifacts/model-{_COMPONENT_UUID}/"
                f"{_COMPONENT_UUID}_greengrass_model_component.zip")
EXPECTED_S3_URI = f"s3://{BUCKET}/{EXPECTED_KEY}"
# A fixed DOS timestamp + regular-file mode so the ZIP entries are reproducible
# regardless of wall-clock time or umask: the two payload files are (re)created
# at package time, so their on-disk mtime/mode is otherwise nondeterministic.
FROZEN_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
FROZEN_ZIP_EXTERNAL_ATTR = 0o100644 << 16
# The component ZIP's exact member layout (manifest.json at the root, model.onnx
# nested under the stage dir), in os.walk emission order, and the exact
# manifest.json serialization after the config.yaml dataset merge.
EXPECTED_ZIP_MEMBERS = ["manifest.json", f"{STAGE_TYPE}/model.onnx"]
EXPECTED_MANIFEST_BYTES = json.dumps(EXPECTED_MANIFEST, indent=2).encode()


def _expected_component_zip_bytes(model_bytes=MODEL_ONNX_BYTES):
    """Rebuild the component ZIP independently (NOT read back from the code under
    test): the two members in emission order, each with the frozen timestamp /
    mode and DEFLATE, so the bytes equal package_onnx_component's uploaded object
    exactly. A regression in ZIP metadata, manifest serialization, or member
    layout changes these bytes. `model_bytes` lets the preservation property test
    vary the (opaque) model.onnx payload (default: the module's fixed blob)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, content in [("manifest.json", EXPECTED_MANIFEST_BYTES),
                                 (f"{STAGE_TYPE}/model.onnx", model_bytes)]:
            info = zipfile.ZipInfo(arcname, date_time=FROZEN_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = FROZEN_ZIP_EXTERNAL_ATTR
            zf.writestr(info, content)
    return buf.getvalue()


def _freeze_zip_metadata(monkeypatch):
    """Force every ZIP entry package_onnx_component writes to the frozen
    timestamp and mode, so the uploaded object is byte-reproducible.
    zipfile.ZipFile.write derives each entry's date_time / external_attr from
    os.stat of the freshly created payload file, which is otherwise
    nondeterministic across runs and machines."""
    original = zipfile.ZipInfo.from_file

    def frozen(filename, arcname=None, *, strict_timestamps=True):
        info = original(filename, arcname, strict_timestamps=strict_timestamps)
        info.date_time = FROZEN_ZIP_DATE_TIME
        info.external_attr = FROZEN_ZIP_EXTERNAL_ATTR
        return info

    monkeypatch.setattr(zipfile.ZipInfo, "from_file", staticmethod(frozen))


def _load_module(filename, alias):
    """Load a functions/*.py module under a distinct name (inside the moto
    mock, so any module-level boto3 client binds to the fake AWS)."""
    spec = importlib.util.spec_from_file_location(
        alias, os.path.join(_FUNCTIONS, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# tar builders
# ---------------------------------------------------------------------------

def _tar_bytes(members):
    """members: list of (TarInfo, data-or-None) -> gzipped tar bytes."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


def _regular(name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = 1_700_000_000  # extracted files keep it; zipfile needs >= 1980
    return info, data


def _symlink(name, target):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = tarfile.SYMTYPE, target
    return info, None


def _hardlink(name, target):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = tarfile.LNKTYPE, target
    return info, None


def _fifo(name):
    # A device / special node (here a FIFO), constructible from a bare TarInfo
    # with no privileges and never materialised on disk (safe_extractall rejects
    # it before extraction). Exercises the non-regular-member guard (Req 2.1).
    info = tarfile.TarInfo(name)
    info.type = tarfile.FIFOTYPE
    return info, None


def _well_formed_members():
    return [
        _regular("config.yaml", _CONFIG_YAML),
        _regular("mochi.json", json.dumps(_MOCHI).encode()),
        _regular("export_artifacts/manifest.json", json.dumps(_MANIFEST).encode()),
        _regular("export_artifacts/model.onnx", MODEL_ONNX_BYTES),
    ]


def _hostile_tar(case, tmp_path):
    """A well-formed package with one hostile member injected -- the link /
    escape primitive reported. Every variant must fail closed."""
    marker = f"DDA-SYMLINK-PROOF-{uuid.uuid4().hex}"
    base = _well_formed_members()
    without_onnx = [m for m in base if m[0].name != "export_artifacts/model.onnx"]
    if case == "symlink":
        # Point at a LOCAL marker file (never /proc/self/environ or any real
        # secret); extraction rejects the link before its bytes can be read.
        marker_file = tmp_path / "local_secret_stand_in.txt"
        marker_file.write_text(marker)
        return _tar_bytes(without_onnx + [
            _symlink("export_artifacts/model.onnx", str(marker_file))])
    if case == "hardlink":
        return _tar_bytes(without_onnx + [
            _hardlink("export_artifacts/model.onnx", "config.yaml")])
    if case == "absolute":
        # A non-writable absolute path; rejected before any extraction attempt.
        return _tar_bytes(base + [_regular(f"/dda-abs-{marker}.onnx", b"ABSOLUTE-ESCAPE")])
    if case == "dotdot":
        return _tar_bytes(base + [
            _regular(f"export_artifacts/../../dda-dotdot-{marker}.onnx", b"DOTDOT-ESCAPE")])
    if case == "device":
        # A device / special node (FIFO) added ALONGSIDE a valid model.onnx, so
        # only safe_extractall's non-regular-member guard stands between accept
        # and reject -- pinning that rejection branch (Req 2.1).
        return _tar_bytes(base + [_fifo(f"export_artifacts/dda-fifo-{marker}")])
    raise AssertionError(f"unknown case {case!r}")


# A GNU/PAX long-link member: a symlink whose target is far larger than
# DynamoDB's 400 KB item limit. The target is INERT (a local-looking stand-in
# path, never a real secret) and the member is rejected before extraction, so
# the target is never followed; the point is that the rejection message it
# produces must stay BOUNDED when persisted as failure_reason / returned.
OVERSIZED_LINK_TARGET = "/dda/inert/local/stand-in/" + "a" * (450 * 1024)


def _oversized_link_tar():
    """A well-formed package whose export_artifacts/model.onnx is a symlink with
    an oversized (GNU/PAX long-link) inert target."""
    without_onnx = [m for m in _well_formed_members()
                    if m[0].name != "export_artifacts/model.onnx"]
    return _tar_bytes(without_onnx + [
        _symlink("export_artifacts/model.onnx", OVERSIZED_LINK_TARGET)])


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def onnx_env(aws_stack):
    """The use-case bucket + a training-jobs table, the real packaging /
    model_import modules loaded inside the moto mock, and a single-account use
    case (its s3_bucket is the moto bucket) plus a DataScientist caller."""
    mp = pytest.MonkeyPatch()
    mp.setenv("TRAINING_JOBS_TABLE", TJ_TABLE)
    boto3.client("dynamodb", region_name=REGION).create_table(
        TableName=TJ_TABLE,
        KeySchema=[{"AttributeName": "training_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "training_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST")
    aws_stack.s3.create_bucket(Bucket=BUCKET)

    packaging = _load_module("packaging.py", "portal_packaging_onnx_symlink")
    model_import = _load_module("model_import.py", "portal_model_import_onnx_symlink")

    usecase_id = f"uc-{uuid.uuid4()}"
    # The use-case ROW the handler reads (single-account -> moto client).
    aws_stack.tables.usecases.put_item(Item={
        "usecase_id": usecase_id, "name": "ONNX Symlink", "account_id": ACCOUNT_ID,
        "s3_bucket": BUCKET, "region": REGION})
    user_id = f"user-{uuid.uuid4()}"
    aws_stack.tables.user_roles.put_item(Item={
        "user_id": user_id, "usecase_id": usecase_id, "role": "DataScientist"})

    # The DICT the direct validate/package calls take: a root ARN so
    # get_s3_client_for_bucket resolves the moto-bound default credentials.
    usecase = {"usecase_id": usecase_id, "account_id": ACCOUNT_ID, "s3_bucket": BUCKET,
               "cross_account_role_arn": f"arn:aws:iam::{ACCOUNT_ID}:root"}

    yield SimpleNamespace(
        packaging=packaging, model_import=model_import, s3=aws_stack.s3,
        usecase=usecase, usecase_id=usecase_id, user_id=user_id,
        table=boto3.resource("dynamodb", region_name=REGION).Table(TJ_TABLE))
    mp.undo()
    sys.modules.pop("portal_packaging_onnx_symlink", None)
    sys.modules.pop("portal_model_import_onnx_symlink", None)


def _put(onnx_env, key, data):
    onnx_env.s3.put_object(Bucket=BUCKET, Key=key, Body=data)
    return f"s3://{BUCKET}/{key}"


def _component_keys(onnx_env):
    """Every object under the component-upload prefix in the use-case bucket."""
    listing = onnx_env.s3.list_objects_v2(Bucket=BUCKET, Prefix="model_artifacts/")
    return {o["Key"] for o in listing.get("Contents", [])}


# ---------------------------------------------------------------------------
# Fix Checking: hostile archives are rejected and nothing is uploaded
# ---------------------------------------------------------------------------

HOSTILE_CASES = ["symlink", "hardlink", "absolute", "dotdot", "device"]


@pytest.mark.parametrize("case", HOSTILE_CASES)
def test_hostile_archive_is_rejected_at_import(onnx_env, case, tmp_path):
    """validate_model_artifact rejects the crafted archive during extraction,
    before the required-files / model-file checks can accept a linked member."""
    uri = _put(onnx_env, f"imports/import-{case}/model.tar.gz",
               _hostile_tar(case, tmp_path))
    with pytest.raises(onnx_env.model_import.ModelValidationError) as exc:
        onnx_env.model_import.validate_model_artifact(
            uri, onnx_env.usecase, purpose="model-import")
    # The screen that fired is the tar-member hostile-member rejection, not an
    # unrelated validation error.
    assert "tar-member" in str(exc.value)


@pytest.mark.parametrize("case", HOSTILE_CASES)
def test_hostile_archive_fails_closed_at_package(onnx_env, case, tmp_path):
    """package_onnx_component fails closed on the crafted archive: it raises the
    detector-conversion tar-member rejection and uploads NOTHING (no link
    target's bytes ever reach a component ZIP in the use-case bucket)."""
    uri = _put(onnx_env, f"imports/pkg-{case}/model.tar.gz",
               _hostile_tar(case, tmp_path))
    before = _component_keys(onnx_env)
    with pytest.raises(dc.ConversionValidationError) as exc:
        onnx_env.packaging.package_onnx_component(uri, onnx_env.s3, onnx_env.usecase)
    assert exc.value.rule == "tar-member"
    assert _component_keys(onnx_env) == before  # nothing staged, zipped, uploaded


def test_package_handler_fails_closed_422_for_a_hostile_archive(onnx_env, tmp_path):
    """End to end through package_components the hostile archive fails closed as
    HTTP 422 / rule 'tar-member' (the detector-conversion precedent): the record
    transitions Completed -> Failed with a reason, nothing is published, and the
    use-case bucket receives no component ZIP (Req 2.6, task 6.1)."""
    training_id = str(uuid.uuid4())
    uri = _put(onnx_env, f"imports/handler-{training_id}/model.tar.gz",
               _hostile_tar("symlink", tmp_path))
    onnx_env.table.put_item(Item={
        "training_id": training_id, "usecase_id": onnx_env.usecase_id,
        "model_name": "byo-onnx", "model_type": "object_detection", "source": "imported",
        "status": "Completed", "metadata": {"framework": "ONNX", "model_file": "model.onnx"},
        "artifact_s3": uri})
    before = _component_keys(onnx_env)
    event = {
        "httpMethod": "POST", "path": f"/api/v1/training/{training_id}/package",
        "pathParameters": {"id": training_id}, "body": json.dumps({}),
        "requestContext": {"authorizer": {"claims": {
            "sub": onnx_env.user_id, "email": f"{onnx_env.user_id}@example.com",
            "cognito:username": onnx_env.user_id}}},
    }
    response = onnx_env.packaging.package_components(event, None)
    body = json.loads(response["body"])
    assert response["statusCode"] == 422, body
    assert body["rule"] == "tar-member", body
    assert _component_keys(onnx_env) == before
    item = onnx_env.table.get_item(Key={"training_id": training_id})["Item"]
    # The seeded 'Completed' record must transition to 'Failed' with a reason
    # that names the rule (not stay Completed): a hostile archive fails closed.
    assert item["status"] == "Failed"
    assert "tar-member" in item["failure_reason"]
    assert "packaged_components" not in item  # nothing published


def test_oversized_long_link_member_fails_closed_with_a_bounded_reason(onnx_env):
    """A GNU/PAX long-link member -- a symlink whose target exceeds DynamoDB's
    400 KB item limit -- must STILL fail closed through package_components. The
    rejection reason is bounded BEFORE it is persisted / returned, so the record
    transitions Completed -> Failed and the response is HTTP 422 / rule
    'tar-member'. Without the bound the ~460 KB target would land in
    failure_reason, the conditional write would raise a DynamoDB
    ValidationException, and the record would stay Completed with an HTTP 500
    (review finding: unbounded hostile-member failure reason)."""
    training_id = str(uuid.uuid4())
    uri = _put(onnx_env, f"imports/oversized-{training_id}/model.tar.gz",
               _oversized_link_tar())
    onnx_env.table.put_item(Item={
        "training_id": training_id, "usecase_id": onnx_env.usecase_id,
        "model_name": "byo-onnx", "model_type": "object_detection", "source": "imported",
        "status": "Completed", "metadata": {"framework": "ONNX", "model_file": "model.onnx"},
        "artifact_s3": uri})
    before = _component_keys(onnx_env)
    event = {
        "httpMethod": "POST", "path": f"/api/v1/training/{training_id}/package",
        "pathParameters": {"id": training_id}, "body": json.dumps({}),
        "requestContext": {"authorizer": {"claims": {
            "sub": onnx_env.user_id, "email": f"{onnx_env.user_id}@example.com",
            "cognito:username": onnx_env.user_id}}},
    }
    response = onnx_env.packaging.package_components(event, None)
    body = json.loads(response["body"])
    # HTTP 422, not the HTTP 500 an oversized DynamoDB write would cause.
    assert response["statusCode"] == 422, body
    assert body["rule"] == "tar-member", body
    # The returned error carries the rule but is BOUNDED (never the ~460 KB
    # attacker-supplied link target).
    assert "tar-member" in body["error"]
    assert len(body["error"]) < 2000, len(body["error"])
    assert "a" * 1000 not in body["error"]
    assert _component_keys(onnx_env) == before  # nothing staged, zipped, uploaded
    item = onnx_env.table.get_item(Key={"training_id": training_id})["Item"]
    # The record transitioned to Failed and the PERSISTED reason is bounded
    # (an unbounded reason would have made this write raise).
    assert item["status"] == "Failed"
    assert "tar-member" in item["failure_reason"]
    assert len(item["failure_reason"]) < 2000, len(item["failure_reason"])
    assert "a" * 1000 not in item["failure_reason"]
    assert "packaged_components" not in item  # nothing published


# ---------------------------------------------------------------------------
# Preservation: a well-formed package is unchanged (F(X) = F'(X))
# ---------------------------------------------------------------------------

def test_wellformed_package_validates_with_identical_result(onnx_env):
    uri = _put(onnx_env, "imports/good-import/model.tar.gz",
               _tar_bytes(_well_formed_members()))
    result = onnx_env.model_import.validate_model_artifact(
        uri, onnx_env.usecase, purpose="model-import")
    assert result["valid"] is True
    assert result["metadata"] == EXPECTED_METADATA
    assert result["files_found"] == EXPECTED_FILES_FOUND


def test_wellformed_package_produces_the_identical_component_zip(onnx_env, monkeypatch):
    # Freeze the two sources of nondeterminism so the upload is reproducible and
    # we can assert the EXACT artifact identity (Property 2, F(X) = F'(X)): the
    # component UUID (packaging derives the key from uuid4) and each ZIP entry's
    # timestamp / mode. The fix does not touch this well-formed path, so the
    # frozen artifact below IS the pre-fix baseline.
    monkeypatch.setattr(onnx_env.packaging.uuid, "uuid4", lambda: FIXED_COMPONENT_UUID)
    _freeze_zip_metadata(monkeypatch)

    uri = _put(onnx_env, "imports/good-pkg/model.tar.gz",
               _tar_bytes(_well_formed_members()))
    s3_uri = onnx_env.packaging.package_onnx_component(uri, onnx_env.s3, onnx_env.usecase)

    # Exact s3_uri and key, not a startswith/endswith pattern: a regression in
    # key construction changes these.
    assert s3_uri == EXPECTED_S3_URI
    assert EXPECTED_KEY in _component_keys(onnx_env)  # the object landed at the exact key

    # Exact uploaded object bytes: the component ZIP equals an independently
    # rebuilt baseline byte for byte, pinning ZIP metadata, manifest
    # serialization, member layout, and the model bytes all at once.
    uploaded = onnx_env.s3.get_object(Bucket=BUCKET, Key=EXPECTED_KEY)["Body"].read()
    assert uploaded == _expected_component_zip_bytes()

    # ...and, decoded, the exact members in emission order, the raw manifest
    # serialization (config.yaml dataset merged in), and the regular-file model
    # bytes (never a link target) -- so a failure localises to the member.
    with zipfile.ZipFile(io.BytesIO(uploaded)) as zf:
        assert [info.filename for info in zf.infolist()] == EXPECTED_ZIP_MEMBERS
        assert zf.read("manifest.json") == EXPECTED_MANIFEST_BYTES
        assert json.loads(zf.read("manifest.json")) == EXPECTED_MANIFEST
        assert zf.read(f"{STAGE_TYPE}/model.onnx") == MODEL_ONNX_BYTES


# ---------------------------------------------------------------------------
# Property-based (Hypothesis): the generative invariants the spec's Testing
# Strategy called for, over the generatable domain of crafted tar members and
# of well-formed model payloads -- generalising the example-based cases above
# (review finding: property-based tests not implemented).
# ---------------------------------------------------------------------------

_MARKER = st.text(alphabet=string.ascii_lowercase + string.digits, min_size=1, max_size=24)


@st.composite
def _hostile_packages(draw):
    """A gzipped tar: the well-formed members plus ONE hostile member of a drawn
    shape, inserted at a drawn position, with an inert randomised name / link
    target (never a real secret). Returns (tar_bytes, shape)."""
    shape = draw(st.sampled_from(HOSTILE_CASES))
    tok = draw(_MARKER)
    base = _well_formed_members()
    without_onnx = [m for m in base if m[0].name != "export_artifacts/model.onnx"]
    if shape == "symlink":
        members, hostile = list(without_onnx), _symlink(
            "export_artifacts/model.onnx", f"/dda/inert/{tok}")
    elif shape == "hardlink":
        members, hostile = list(without_onnx), _hardlink(
            "export_artifacts/model.onnx", "config.yaml")
    elif shape == "absolute":
        members, hostile = list(base), _regular(f"/dda-abs-{tok}.onnx", b"X")
    elif shape == "dotdot":
        members, hostile = list(base), _regular(
            f"export_artifacts/../../dda-{tok}.onnx", b"X")
    else:  # device
        members, hostile = list(base), _fifo(f"export_artifacts/dda-fifo-{tok}")
    members.insert(draw(st.integers(min_value=0, max_value=len(members))), hostile)
    return _tar_bytes(members), shape


@settings(max_examples=40, deadline=None)
@given(pkg=_hostile_packages())
def test_property_any_hostile_member_is_rejected_and_nothing_uploaded(onnx_env, pkg):
    """Fix Checking (Property 1), generative: a well-formed package carrying one
    randomly-placed hostile member of any shape is ALWAYS rejected at import AND
    at package, with nothing uploaded to the use-case bucket."""
    tar_bytes, _shape = pkg
    tag = uuid.uuid4().hex
    uri = _put(onnx_env, f"imports/prop-hostile-{tag}/model.tar.gz", tar_bytes)
    with pytest.raises(onnx_env.model_import.ModelValidationError) as exc:
        onnx_env.model_import.validate_model_artifact(
            uri, onnx_env.usecase, purpose="model-import")
    assert "tar-member" in str(exc.value)
    before = _component_keys(onnx_env)
    with pytest.raises(dc.ConversionValidationError) as pexc:
        onnx_env.packaging.package_onnx_component(uri, onnx_env.s3, onnx_env.usecase)
    assert pexc.value.rule == "tar-member"
    assert _component_keys(onnx_env) == before


@settings(max_examples=25, deadline=None)
@given(model_bytes=st.binary(min_size=1, max_size=8192))
def test_property_wellformed_package_is_byte_identical_for_any_model_bytes(onnx_env, model_bytes):
    """Preservation (Property 2, F(X) = F'(X)), generative: a well-formed package
    with ARBITRARY (opaque) model.onnx bytes always packages to a component ZIP
    whose bytes equal an independently-rebuilt baseline -- the fix never touches
    the well-formed path, so the model bytes pass through byte for byte."""
    members = [
        _regular("config.yaml", _CONFIG_YAML),
        _regular("mochi.json", json.dumps(_MOCHI).encode()),
        _regular("export_artifacts/manifest.json", json.dumps(_MANIFEST).encode()),
        _regular("export_artifacts/model.onnx", model_bytes),
    ]
    tag = uuid.uuid4().hex
    uri = _put(onnx_env, f"imports/prop-good-{tag}/model.tar.gz", _tar_bytes(members))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(onnx_env.packaging.uuid, "uuid4", lambda: FIXED_COMPONENT_UUID)
        _freeze_zip_metadata(mp)
        s3_uri = onnx_env.packaging.package_onnx_component(uri, onnx_env.s3, onnx_env.usecase)
    assert s3_uri == EXPECTED_S3_URI
    uploaded = onnx_env.s3.get_object(Bucket=BUCKET, Key=EXPECTED_KEY)["Body"].read()
    assert uploaded == _expected_component_zip_bytes(model_bytes)
