# -*- coding: utf-8 -*-
"""Member check of the model archives that packaging extracts.

functions/packaging.py extracts a model archive in five functions. Each of
them calls detector_conversion.safe_extractall, which reads the archive's
member list before it writes anything and extracts only an archive in which
every member is a directory or a regular file at a relative path without
'..'. package_onnx_component has its own suite,
test_packaging_onnx_symlink_traversal.py. This module covers the other four:

    create_dda_manifest                  the trained or imported model archive
    package_trained_detection_component  the archive of a trained or converted
                                         detection model
    package_component                    the compiled archive of one target
    package_compiled_onnx_component      the archive of the ONNX export

For each of the four:

* an archive with a symbolic link or a hard link among its members is refused
  with ConversionValidationError, rule 'tar-member', and nothing is uploaded;
* an archive of a directory as `tar` writes it (an entry for the root and for
  each directory, names that start with './') packages as before.

The last three also stage a file out of the extracted tree only when it is a
regular file. That check is tested apart from the member check, with the
extraction step replaced.

Through package_components: what the route answers for a record whose archive
is refused or is no gzip-compressed tar, and that the record gets no package.

Harness: the moto-backed conftest `aws_stack` fixture plus this module's own
training-jobs table and use-case bucket; the real packaging module is loaded
inside the mock. Everything runs offline.

Run (needs the tests-directory conftest, so no --noconftest), from
edge-cv-portal/backend/tests:

    python3 -m pytest test_packaging_archive_extraction.py -q -p no:cacheprovider
"""
import importlib.util
import io
import json
import os
import sys
import tarfile
import uuid
import zipfile
from types import SimpleNamespace

import boto3
import pytest

from conftest import REGION

ACCOUNT_ID = "123456789012"
BUCKET = "test-packaging-archive-extraction-bucket"
TJ_TABLE = "test-training-jobs-packaging-archive-extraction"
STAGE_TYPE = "yolo_object_detection"
USECASE = {"s3_bucket": BUCKET}

_HERE = os.path.dirname(os.path.abspath(__file__))
_FUNCTIONS = os.path.abspath(os.path.join(_HERE, "..", "functions"))

_MODEL_GRAPH = {"stages": [{"type": STAGE_TYPE, "input_shape": [1, 3, 640, 640]}]}

#: What create_dda_manifest returns for the trained archive below, and what the
#: two compiled packagers take as their manifest.
DDA_MANIFEST = {
    "model_graph": _MODEL_GRAPH,
    "compilable_models": [{
        "filename": "model.pt",
        "data_input_config": {"input": [1, 3, 640, 640]},
        "framework": "PYTORCH",
    }],
    "dataset": {"image_width": 640, "image_height": 640},
}

SITES = [
    "create_dda_manifest",
    "package_trained_detection_component",
    "package_component",
    "package_compiled_onnx_component",
]
#: The three that stage files out of the extracted tree.
STAGING_SITES = SITES[1:]

#: The regular files of each function's archive.
FILES = {
    "create_dda_manifest": {
        "config.yaml": b"dataset:\n  image_width: 640\n  image_height: 640\n",
        "export_artifacts/manifest.json": json.dumps({
            "model_graph": _MODEL_GRAPH, "input_shape": [1, 3, 640, 640]}).encode(),
        "export_artifacts/model.pt": b"weights of the trained model",
    },
    "package_trained_detection_component": {
        "model.onnx": b"graph of the trained detection model",
        "training_metadata.json": json.dumps({"imgsz": 640}).encode(),
    },
    "package_component": {
        "compiled.params": b"parameters of the compiled model",
        "compiled.so": b"library of the compiled model",
        "lib/compiled.meta": b"metadata of the compiled model",
    },
    "package_compiled_onnx_component": {
        "model.onnx": b"graph of the exported model",
    },
}

#: The member that each function reads or stages. The refusal cases replace it
#: with a link.
LINKED_MEMBER = {
    "create_dda_manifest": "export_artifacts/manifest.json",
    "package_trained_detection_component": "model.onnx",
    "package_component": "compiled.so",
    "package_compiled_onnx_component": "model.onnx",
}

#: The files of the component package, beside manifest.json, that each
#: packager builds from its archive above.
PACKAGED_FILES = {
    "package_trained_detection_component": {
        f"{STAGE_TYPE}/model.onnx": b"graph of the trained detection model",
    },
    "package_component": {
        f"{STAGE_TYPE}/compiled.params": b"parameters of the compiled model",
        f"{STAGE_TYPE}/compiled.so": b"library of the compiled model",
        f"{STAGE_TYPE}/lib/compiled.meta": b"metadata of the compiled model",
    },
    "package_compiled_onnx_component": {
        f"{STAGE_TYPE}/model.onnx": b"graph of the exported model",
    },
}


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
# Archives
# ---------------------------------------------------------------------------

def _tar(members):
    """A gzipped tar from (TarInfo, bytes-or-None) pairs."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return buffer.getvalue()


def _regular(name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = 1_700_000_000  # extracted files keep it; zipfile needs >= 1980
    return info, data


def _link(name, kind, target):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, target
    info.mtime = 1_700_000_000
    return info, None


def _archive(site):
    """The archive of `site` with regular files only."""
    return _tar([_regular(name, data) for name, data in FILES[site].items()])


def _archive_with_link(site, kind, tmp_path):
    """The archive of `site` with LINKED_MEMBER[site] as a link. The link's
    target holds the bytes that the member holds in the regular archive: for
    a symbolic link it is a file outside the archive, for a hard link another
    member of the archive."""
    files = dict(FILES[site])
    data = files.pop(LINKED_MEMBER[site])
    members = [_regular(name, content) for name, content in files.items()]
    if kind == "symlink":
        outside = tmp_path / f"outside-the-archive-of-{site}"
        outside.write_bytes(data)
        members.append(_link(LINKED_MEMBER[site], tarfile.SYMTYPE, str(outside)))
    else:
        members.append(_regular("source-of-the-link", data))
        members.append(_link(LINKED_MEMBER[site], tarfile.LNKTYPE, "source-of-the-link"))
    return _tar(members)


def _archive_of_directory(site, directory):
    """The archive that `tar` writes for a directory that holds the files of
    `site`: an entry for the root and for each directory, and names that start
    with './'."""
    for name, data in FILES[site].items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        tar.add(str(directory), arcname=".")
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Fixture and helpers
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def env(aws_stack):
    """The use-case bucket and a training-jobs table, the real packaging
    module loaded inside the moto mock, and a single-account use case with a
    DataScientist."""
    mp = pytest.MonkeyPatch()
    mp.setenv("TRAINING_JOBS_TABLE", TJ_TABLE)
    boto3.client("dynamodb", region_name=REGION).create_table(
        TableName=TJ_TABLE,
        KeySchema=[{"AttributeName": "training_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "training_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST")
    aws_stack.s3.create_bucket(Bucket=BUCKET)
    packaging = _load_module("packaging.py", "portal_packaging_archive_extraction")

    usecase_id = f"uc-{uuid.uuid4()}"
    aws_stack.tables.usecases.put_item(Item={
        "usecase_id": usecase_id, "name": "Archive Extraction", "account_id": ACCOUNT_ID,
        "s3_bucket": BUCKET, "region": REGION})
    user_id = f"user-{uuid.uuid4()}"
    aws_stack.tables.user_roles.put_item(Item={
        "user_id": user_id, "usecase_id": usecase_id, "role": "DataScientist"})

    yield SimpleNamespace(
        packaging=packaging, s3=aws_stack.s3, usecase_id=usecase_id, user_id=user_id,
        table=boto3.resource("dynamodb", region_name=REGION).Table(TJ_TABLE))

    mp.undo()
    sys.modules.pop("portal_packaging_archive_extraction", None)


def _put(env, data):
    """Store an archive under a key of its own; returns its S3 URI."""
    key = f"archives/{uuid.uuid4()}/model.tar.gz"
    env.s3.put_object(Bucket=BUCKET, Key=key, Body=data)
    return f"s3://{BUCKET}/{key}"


def _package_keys(env):
    """Every object under the prefix that the packagers upload to."""
    listing = env.s3.list_objects_v2(Bucket=BUCKET, Prefix="model_artifacts/")
    return {entry["Key"] for entry in listing.get("Contents", [])}


def _read_package(env, s3_uri):
    """{member name: bytes} of an uploaded component package."""
    bucket, key = s3_uri[len("s3://"):].split("/", 1)
    data = env.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        return {name: package.read(name) for name in package.namelist()}


def _call(env, site, uri):
    """Call the function of `site` on the archive at `uri`."""
    packaging = env.packaging
    if site == "create_dda_manifest":
        return packaging.create_dda_manifest(uri, "object_detection", env.s3)
    if site == "package_trained_detection_component":
        return packaging.package_trained_detection_component(uri, {}, env.s3, USECASE)
    if site == "package_component":
        return packaging.package_component(
            "training-id", "jetson-xavier-jp5", uri, DDA_MANIFEST, env.s3, USECASE)
    return packaging.package_compiled_onnx_component(uri, DDA_MANIFEST, env.s3, USECASE)


# ---------------------------------------------------------------------------
# The member check, in each of the four functions
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
@pytest.mark.parametrize("site", SITES)
def test_an_archive_with_a_link_member_is_refused_and_nothing_is_uploaded(
        env, site, kind, tmp_path):
    uri = _put(env, _archive_with_link(site, kind, tmp_path))
    before = _package_keys(env)

    with pytest.raises(env.packaging.dconv.ConversionValidationError) as refused:
        _call(env, site, uri)

    assert refused.value.rule == "tar-member"
    assert _package_keys(env) == before


@pytest.mark.parametrize("site", SITES)
def test_an_archive_of_a_directory_as_tar_writes_it_packages_as_before(env, site, tmp_path):
    archive = _archive_of_directory(site, tmp_path / "model")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        root, *others = tar.getmembers()
        assert root.name == "." and root.isdir()
        assert others and all(member.name.startswith("./") for member in others)

    result = _call(env, site, _put(env, archive))

    if site == "create_dda_manifest":
        assert result == (DDA_MANIFEST, "model.pt")
        return
    package = _read_package(env, result)
    manifest = json.loads(package.pop("manifest.json"))
    assert package == PACKAGED_FILES[site]
    assert manifest["model_graph"]["stages"][0]["type"] == STAGE_TYPE


# ---------------------------------------------------------------------------
# The regular-file check of the three functions that stage files
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("site", STAGING_SITES)
def test_a_link_in_the_extracted_tree_is_not_staged(env, site, tmp_path, monkeypatch):
    """The packager's own check, apart from the member check: the extraction
    step is replaced by one that leaves a link where the packager looks for
    its file."""
    outside = tmp_path / "outside-the-archive"
    outside.write_bytes(FILES[site][LINKED_MEMBER[site]])

    def leave_a_link(tar_path, extract_dir):
        os.symlink(str(outside), os.path.join(extract_dir, LINKED_MEMBER[site]))

    monkeypatch.setattr(env.packaging.dconv, "safe_extractall", leave_a_link)
    uri = _put(env, _archive(site))
    before = _package_keys(env)

    with pytest.raises(env.packaging.dconv.ConversionValidationError) as refused:
        _call(env, site, uri)

    assert refused.value.rule == "tar-member"
    assert "is not a regular file" in str(refused.value)
    assert _package_keys(env) == before


# ---------------------------------------------------------------------------
# Through package_components
# ---------------------------------------------------------------------------

def _seed_record(env, **fields):
    training_id = str(uuid.uuid4())
    env.table.put_item(Item={
        "training_id": training_id, "usecase_id": env.usecase_id,
        "model_name": "archive-extraction", "model_type": "classification",
        "status": "Completed", "created_at": 1_700_000_000_000,
        "updated_at": 1_700_000_000_000, **fields})
    return training_id


def _record(env, training_id):
    return env.table.get_item(Key={"training_id": training_id})["Item"]


def _package(env, training_id):
    event = {
        "httpMethod": "POST", "path": f"/api/v1/training/{training_id}/package",
        "pathParameters": {"id": training_id}, "body": json.dumps({}),
        "requestContext": {"authorizer": {"claims": {
            "sub": env.user_id, "email": f"{env.user_id}@example.com",
            "cognito:username": env.user_id}}},
    }
    response = env.packaging.package_components(event, None)
    return response["statusCode"], json.loads(response["body"])


def test_a_refused_trained_archive_answers_400_and_the_record_gets_no_package(env, tmp_path):
    training_id = _seed_record(
        env,
        artifact_s3=_put(env, _archive_with_link("create_dda_manifest", "symlink", tmp_path)),
        compilation_jobs=[{
            "target": "jetson-xavier-jp5", "status": "COMPLETED",
            "compiled_model_s3": _put(env, _archive("package_component"))}])
    before = _package_keys(env)

    status, body = _package(env, training_id)

    assert status == 400, body
    assert "tar-member" in body["error"], body
    assert _package_keys(env) == before
    assert "packaged_components" not in _record(env, training_id)


def test_a_trained_archive_that_is_no_gzip_tar_answers_400(env):
    training_id = _seed_record(
        env,
        artifact_s3=_put(env, b"not a gzip-compressed tar"),
        compilation_jobs=[{
            "target": "jetson-xavier-jp5", "status": "COMPLETED",
            "compiled_model_s3": _put(env, _archive("package_component"))}])

    status, body = _package(env, training_id)

    assert status == 400, body
    assert "unreadable artifact" in body["error"], body
    assert "packaged_components" not in _record(env, training_id)


def test_a_refused_detection_archive_answers_500_and_the_record_gets_no_package(env, tmp_path):
    training_id = _seed_record(
        env, model_type="object_detection", runtime="onnx",
        detection={"detection_arch": "yolo", "class_names": ["part"], "num_classes": 1},
        artifact_s3=_put(env, _archive_with_link(
            "package_trained_detection_component", "symlink", tmp_path)))
    before = _package_keys(env)

    status, body = _package(env, training_id)

    assert status == 500, body
    assert body["error"].startswith("Failed to package detection component:"), body
    assert "tar-member" in body["error"], body
    assert _package_keys(env) == before
    assert "packaged_components" not in _record(env, training_id)


def test_refused_compiled_archives_are_failed_entries_and_nothing_is_uploaded(env, tmp_path):
    training_id = _seed_record(
        env,
        artifact_s3=_put(env, _archive("create_dda_manifest")),
        compilation_jobs=[
            {"target": "jetson-xavier-jp5", "status": "COMPLETED",
             "compiled_model_s3": _put(env, _archive_with_link(
                 "package_component", "symlink", tmp_path))},
            {"target": "onnx", "export_format": "onnx", "status": "Completed",
             "compiled_model_s3": _put(env, _archive_with_link(
                 "package_compiled_onnx_component", "symlink", tmp_path))},
        ])
    before = _package_keys(env)

    status, body = _package(env, training_id)

    assert status == 200, body
    entries = body["packaged_components"]
    assert sorted(entry["target"] for entry in entries) == sorted(
        ["jetson-xavier-jp5"] + env.packaging.ONNX_COMPILED_TARGETS)
    for entry in entries:
        assert entry["status"] == "failed", entry
        assert "tar-member" in entry["error"], entry
        assert "component_package_s3" not in entry
    assert _package_keys(env) == before
