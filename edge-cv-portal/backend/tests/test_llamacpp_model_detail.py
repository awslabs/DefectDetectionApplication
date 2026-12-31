"""The model detail and the model list for a llama.cpp record
(llamacpp-engine-support).

**Validates: Requirements 10.9, 10.12, 11.3, 11.4, 15.1**

* ``GET /api/v1/models/{id}`` gives a llama.cpp record its stored engine
  configuration, its resolved source and the summary of its GGUF headers,
  with the fit check evaluated from them: ``passed`` or ``warnings`` for a
  record with a stored summary, ``unverified`` for one without, and
  ``unverified`` too when the evaluation raises, which never fails the
  request.
* Nothing is read from the network for it: every fetch raises here.
* ``GET /api/v1/models`` returns the record with ``model_type``
  ``llamacpp``.
* The detail of a vLLM record and of a vision record is what it was.

Runs against the moto-backed conftest stack with the real
functions/models.py, and functions/model_import.py for the one test that
registers a model first. Records are put into the training-jobs table as a
registration stores them.
"""
import copy
import json
import logging
import socket
import sys
import urllib.request
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from conftest import REGION
from llamacpp_gguf_helpers import (
    EXAMPLE_ONE_FILE,
    EXAMPLE_ONE_FILE_SOURCE,
    EXAMPLE_ONE_FILE_SUMMARY,
    EXAMPLE_PROJECTOR,
    EXAMPLE_PROJECTOR_SIZE,
    EXAMPLE_REPO,
    EXAMPLE_SHARDS,
    EXAMPLE_SOURCE,
    EXAMPLE_SUMMARY,
    example_repository,
)

TRAINING_JOBS_TABLE_NAME = "test-training-jobs-llamacpp-model-detail"

MIB = 1024 ** 2
GIB = 1024 ** 3
DEFAULTS = {'ctx_size': 32768, 'image_min_tokens': 1024,
            'image_max_tokens': None, 'cache_ram_mib': 2048,
            'target_gpu_memory_mib': None}
# What the example split model needs with the default settings: on the GPU
# its weights, its projector, 25,600 bytes for each of 32,768 tokens and
# 1,536 MiB of overhead; on the host 2 GiB of baseline, 2 GiB for context
# checkpoints, 2,048 MiB of prompt cache and its 512 bytes of input table.
REQUIRED_BYTES = 1101 + EXAMPLE_PROJECTOR_SIZE + 25600 * 32768 + 1536 * MIB
HOST_REQUIRED_BYTES = 2 * GIB + 2 * GIB + 2048 * MIB + 512
SEEDED_AT = 1_700_000_000_000

# The keys of the detail of every record, and those a llama.cpp record has
# beside them.
DETAIL_KEYS = {
    'model_id', 'usecase_id', 'name', 'version', 'stage', 'source',
    'training_job_id', 'training_job_name', 'model_type', 'description',
    'metrics', 'artifact_s3', 'component_arns', 'deployed_devices',
    'created_by', 'created_at', 'updated_at', 'completed_at', 'promoted_at',
    'promoted_by', 'compilation_status', 'compilation_jobs',
    'packaging_status', 'packaged_components', 'published_component',
    'validation_result', 'hyperparameters', 'instance_type',
    'dataset_manifest_s3'}
LLAMACPP_KEYS = {
    'engine_configuration', 'model_source', 'gguf_summary', 'fit_check'}
FINDING_FIELDS = {
    'arch', 'fits', 'budget_bytes', 'required_bytes', 'gpu_weights_bytes',
    'mmproj_bytes', 'kv_bytes', 'overhead_bytes', 'host_required_bytes',
    'kv_source', 'warnings', 'message'}

ABSENT = object()


# --- the stack ---------------------------------------------------------------


@pytest.fixture(scope="module")
def detail_env(aws_stack):
    """Training-jobs table (production index shape) with the real models
    and model_import modules bound to it inside moto."""
    import boto3

    mp = pytest.MonkeyPatch()
    mp.setenv("TRAINING_JOBS_TABLE", TRAINING_JOBS_TABLE_NAME)
    boto3.client("dynamodb", region_name=REGION).create_table(
        TableName=TRAINING_JOBS_TABLE_NAME,
        KeySchema=[{"AttributeName": "training_id", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "training_id", "AttributeType": "S"},
            {"AttributeName": "usecase_id", "AttributeType": "S"},
            {"AttributeName": "created_at", "AttributeType": "N"},
        ],
        GlobalSecondaryIndexes=[{
            "IndexName": "usecase-training-index",
            "KeySchema": [
                {"AttributeName": "usecase_id", "KeyType": "HASH"},
                {"AttributeName": "created_at", "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        }],
        BillingMode="PAY_PER_REQUEST",
    )

    sys.modules.pop("models", None)
    import models
    sys.modules.pop("model_import", None)
    import model_import

    resource = boto3.resource("dynamodb", region_name=REGION)
    yield SimpleNamespace(
        models=models,
        model_import=model_import,
        stack=aws_stack,
        training_jobs=resource.Table(TRAINING_JOBS_TABLE_NAME),
    )
    mp.undo()


@pytest.fixture(autouse=True)
def closed_network(detail_env, monkeypatch):
    """Every fetch raises: ``urllib.request``, a new connection, and the
    range read and the summary reader of the fit check module. ``tried``
    lists the fetches that were tried, and ``read_gguf_summary`` is the
    reader as the module defines it, for the test that registers a model
    first."""
    tried = []

    def closed(name):
        def fetch(*args, **kwargs):
            tried.append(name)
            raise AssertionError(f'the detail tried to reach the network '
                                 f'through {name}')
        return fetch

    fit = detail_env.models.llamacpp_fit_check
    read_gguf_summary = fit.read_gguf_summary
    monkeypatch.setattr(urllib.request, 'urlopen', closed('urlopen'))
    monkeypatch.setattr(
        urllib.request.OpenerDirector, 'open', closed('OpenerDirector.open'))
    monkeypatch.setattr(
        socket, 'create_connection', closed('create_connection'))
    monkeypatch.setattr(
        fit, 'default_fetch_range', closed('default_fetch_range'))
    monkeypatch.setattr(fit, 'read_gguf_summary', closed('read_gguf_summary'))
    return SimpleNamespace(tried=tried, read_gguf_summary=read_gguf_summary)


def make_user(detail_env, usecase_id, role):
    user_id = f"user-{uuid.uuid4()}"
    detail_env.stack.tables.user_roles.put_item(Item={
        "user_id": user_id, "usecase_id": usecase_id, "role": role})
    return {"user_id": user_id, "email": f"{user_id}@example.com",
            "username": user_id, "role": role}


@pytest.fixture
def seeded(detail_env):
    """A fresh Use_Case with a Viewer, who may read its models, and a
    DataScientist, who may register one."""
    usecase_id = f"uc-{uuid.uuid4()}"
    detail_env.stack.tables.usecases.put_item(Item={
        "usecase_id": usecase_id,
        "name": "llama.cpp model detail UC",
        "account_id": "123456789012",
    })
    return SimpleNamespace(
        usecase_id=usecase_id,
        user=make_user(detail_env, usecase_id, "Viewer"),
        scientist=make_user(detail_env, usecase_id, "DataScientist"))


def seed_record(detail_env, seeded, **overrides):
    """A record as a registration of the example split model stores it."""
    item = {
        "training_id": str(uuid.uuid4()),
        "usecase_id": seeded.usecase_id,
        "model_name": "Example Model Q4",
        "model_version": "1.0",
        "description": "Reads labels.",
        "model_type": "llamacpp",
        "source": "llamacpp",
        "status": "Completed",
        "publish_eligible": True,
        "model_source": copy.deepcopy(EXAMPLE_SOURCE),
        "engine_configuration": dict(DEFAULTS),
        "gguf_summary": dict(EXAMPLE_SUMMARY),
        "created_by": "scientist@example.com",
        "created_at": SEEDED_AT,
        "updated_at": SEEDED_AT,
    }
    item.update(overrides)
    item = {key: value for key, value in item.items() if value is not ABSENT}
    detail_env.training_jobs.put_item(Item=item)
    return item


def claims(user):
    return {"authorizer": {"claims": {
        "sub": user["user_id"],
        "email": user["email"],
        "cognito:username": user["username"],
        "custom:role": user["role"],
    }}}


def get_detail(detail_env, record, user):
    """GET the model. Returns (status, the model or the error body)."""
    response = detail_env.models.get_model({
        "httpMethod": "GET",
        "path": f"/api/v1/models/{record['training_id']}",
        "pathParameters": {"id": record["training_id"]},
        "queryStringParameters": None,
        "body": None,
        "requestContext": claims(user),
    }, None)
    body = json.loads(response["body"])
    return response["statusCode"], body.get("model", body)


def get_list(detail_env, usecase_id, user):
    response = detail_env.models.list_models({
        "httpMethod": "GET",
        "path": "/api/v1/models",
        "pathParameters": None,
        "queryStringParameters": {"usecase_id": usecase_id},
        "body": None,
        "requestContext": claims(user),
    }, None)
    return response["statusCode"], json.loads(response["body"])


# --- the detail of a llama.cpp record ----------------------------------------


def test_the_detail_of_a_llamacpp_record_carries_its_four_fields(
        detail_env, seeded):
    record = seed_record(detail_env, seeded, engine_configuration=dict(
        DEFAULTS, ctx_size=65536, target_gpu_memory_mib=32768))

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert set(model) == DETAIL_KEYS | LLAMACPP_KEYS
    assert model['model_id'] == record['training_id']
    assert model['name'] == 'Example Model Q4'
    assert model['model_type'] == 'llamacpp'
    assert model['source'] == 'llamacpp'
    # As the record stores them, with whole numbers and not strings.
    assert model['engine_configuration'] == dict(
        DEFAULTS, ctx_size=65536, target_gpu_memory_mib=32768)
    assert model['model_source'] == EXAMPLE_SOURCE
    assert model['gguf_summary'] == EXAMPLE_SUMMARY
    assert set(model['fit_check']) == {
        'status', 'estimate', 'findings', 'message'}


@pytest.mark.parametrize('target, fit_status, fits', [
    (32768, 'passed', True), (1024, 'warnings', False)])
def test_a_stored_summary_and_a_target_memory_give_a_finding(
        detail_env, seeded, target, fit_status, fits):
    record = seed_record(detail_env, seeded, engine_configuration=dict(
        DEFAULTS, target_gpu_memory_mib=target))

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    fit_check = model['fit_check']
    assert fit_check['status'] == fit_status
    assert fit_check['estimate'] == {
        'total_bytes': REQUIRED_BYTES, 'method': 'gguf-headers',
        'detail': 'GGUF headers read: ' + ', '.join(EXAMPLE_SHARDS)}
    (finding,) = fit_check['findings']
    assert set(finding) == FINDING_FIELDS
    assert finding['arch'] == 'x86_64_nvidia'
    assert finding['fits'] is fits
    assert finding['budget_bytes'] == int(target * MIB * 0.95)
    assert finding['required_bytes'] == REQUIRED_BYTES
    assert finding['gpu_weights_bytes'] == 1101
    assert finding['mmproj_bytes'] == EXAMPLE_PROJECTOR_SIZE
    assert finding['kv_bytes'] == 25600 * 32768
    assert finding['overhead_bytes'] == 1536 * MIB
    assert finding['host_required_bytes'] == HOST_REQUIRED_BYTES
    assert finding['kv_source'] == 'measured'
    assert fit_check['message'] == finding['message']


def test_a_stored_summary_without_a_target_memory_is_unverified(
        detail_env, seeded):
    record = seed_record(detail_env, seeded)

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    fit_check = model['fit_check']
    assert fit_check['status'] == 'unverified'
    assert fit_check['findings'] == []
    # The requirement is known and stated.
    assert fit_check['estimate']['total_bytes'] == REQUIRED_BYTES
    assert 'target_gpu_memory_mib is not set' in fit_check['message']


@pytest.mark.parametrize('summary, shown', [
    (ABSENT, None), (None, None), ({}, {})], ids=['absent', 'null', 'empty'])
def test_a_record_without_a_summary_is_unverified(
        detail_env, seeded, summary, shown):
    record = seed_record(
        detail_env, seeded, gguf_summary=summary,
        engine_configuration=dict(DEFAULTS, target_gpu_memory_mib=32768))

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert set(model) == DETAIL_KEYS | LLAMACPP_KEYS
    assert model['gguf_summary'] == shown
    assert model['model_source'] == EXAMPLE_SOURCE
    fit_check = model['fit_check']
    assert fit_check['status'] == 'unverified'
    assert fit_check['findings'] == []
    assert fit_check['estimate'] == {
        'total_bytes': None, 'method': 'gguf-headers',
        'detail': "No GGUF header was read: the record holds no summary of "
                  "the model's files"}
    # The alert of the page says what reads them.
    assert 'saving the engine configuration reads them again' in \
        fit_check['message']


def test_the_detail_reads_nothing_from_the_network(
        detail_env, seeded, closed_network):
    with_summary = seed_record(detail_env, seeded)
    without_summary = seed_record(detail_env, seeded, gguf_summary=ABSENT)

    for record in (with_summary, without_summary):
        status, model = get_detail(detail_env, record, seeded.user)
        assert status == 200, model

    # Not through urllib, not through a new connection, and not through
    # the range read or the summary reader of the fit check module.
    assert closed_network.tried == []
    # The record without a summary is still without one.
    assert 'gguf_summary' not in detail_env.training_jobs.get_item(
        Key={'training_id': without_summary['training_id']})['Item']


def test_an_evaluation_that_raises_is_logged_and_never_fails_the_request(
        detail_env, seeded, monkeypatch, caplog):
    def evaluate(*args, **kwargs):
        raise RuntimeError('the sizing table is broken')

    monkeypatch.setattr(
        detail_env.models.llamacpp_fit_check, 'evaluate_llamacpp_fit',
        evaluate)
    record = seed_record(detail_env, seeded, engine_configuration=dict(
        DEFAULTS, target_gpu_memory_mib=32768))

    with caplog.at_level(logging.WARNING):
        status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert model['fit_check'] == {
        'status': 'unverified',
        'estimate': {
            'total_bytes': None, 'method': 'gguf-headers',
            'detail': 'No GGUF header was read: the fit check could not be '
                      'evaluated'},
        'findings': [],
        'message': 'The fit of the model could not be verified: the fit '
                   'check could not be evaluated.'}
    # Everything else of the detail is there.
    assert model['gguf_summary'] == EXAMPLE_SUMMARY
    assert model['model_source'] == EXAMPLE_SOURCE
    warnings = [entry for entry in caplog.records
                if entry.levelno == logging.WARNING
                and 'llama.cpp fit check failed' in entry.getMessage()]
    assert len(warnings) == 1
    assert 'the sizing table is broken' in warnings[0].getMessage()


@pytest.mark.parametrize('stored, fit_status', [
    # Without a usable configuration or summary nothing can be compared.
    ({'engine_configuration': 'ctx_size=4096'}, 'unverified'),
    ({'engine_configuration': ABSENT}, 'unverified'),
    ({'engine_configuration': {'ctx_size': 'many',
                               'target_gpu_memory_mib': 32768}}, 'unverified'),
    ({'gguf_summary': 'a summary'}, 'unverified'),
    ({'gguf_summary': ['architecture']}, 'unverified'),
    ({'gguf_summary': {'gpu_weights_bytes': 'some'}}, 'unverified'),
    # The source only names the files of the estimate.
    ({'model_source': ['model.gguf']}, 'passed'),
    ({'model_source': ABSENT}, 'passed'),
    ({'model_source': {'files': 'model.gguf'}}, 'passed'),
    ({'model_source': {'files': ['model.gguf', None, {'role': 'model'}]}},
     'passed'),
], ids=lambda value: '+'.join(value) if isinstance(value, dict) else None)
def test_a_record_with_a_value_of_the_wrong_kind_still_has_its_detail(
        detail_env, seeded, stored, fit_status):
    record = seed_record(detail_env, seeded, **dict(
        {'engine_configuration': dict(DEFAULTS, target_gpu_memory_mib=32768)},
        **stored))

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert set(model) == DETAIL_KEYS | LLAMACPP_KEYS
    assert model['fit_check']['status'] == fit_status
    assert set(model['fit_check']) == {
        'status', 'estimate', 'findings', 'message'}


@pytest.mark.parametrize('marks', [
    {'model_type': 'llamacpp', 'source': ABSENT},
    {'model_type': ABSENT, 'source': 'llamacpp'},
], ids=['model_type', 'source'])
def test_either_mark_makes_a_record_a_llamacpp_record(
        detail_env, seeded, marks):
    record = seed_record(detail_env, seeded, **marks)

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert set(model) == DETAIL_KEYS | LLAMACPP_KEYS
    assert model['gguf_summary'] == EXAMPLE_SUMMARY


def test_a_model_of_one_file_has_no_projector_term(detail_env, seeded):
    record = seed_record(
        detail_env, seeded,
        model_source=copy.deepcopy(EXAMPLE_ONE_FILE_SOURCE),
        gguf_summary=dict(EXAMPLE_ONE_FILE_SUMMARY),
        engine_configuration=dict(DEFAULTS, target_gpu_memory_mib=32768))

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert model['fit_check']['status'] == 'passed'
    (finding,) = model['fit_check']['findings']
    assert finding['mmproj_bytes'] == 0
    assert finding['kv_source'] == 'upper-bound'
    assert finding['kv_bytes'] == 131072 * 32768
    assert model['fit_check']['estimate']['detail'] == \
        'GGUF headers read: ' + EXAMPLE_ONE_FILE


# --- the list ----------------------------------------------------------------


def test_the_list_returns_the_record_with_its_model_type(detail_env, seeded):
    record = seed_record(detail_env, seeded)

    status, body = get_list(detail_env, seeded.usecase_id, seeded.user)

    assert status == 200, body
    assert body['count'] == 1
    (model,) = body['models']
    assert model['model_id'] == record['training_id']
    assert model['model_type'] == 'llamacpp'
    assert model['source'] == 'llamacpp'
    assert model['name'] == 'Example Model Q4'
    assert model['version'] == '1.0'
    assert model['description'] == 'Reads labels.'
    # The list carries no field that only the detail has.
    assert not LLAMACPP_KEYS & set(model)


def test_the_list_tells_the_three_kinds_of_record_apart(detail_env, seeded):
    llamacpp = seed_record(detail_env, seeded, created_at=SEEDED_AT + 2)
    vllm = seed_record(
        detail_env, seeded, **VLLM_RECORD, created_at=SEEDED_AT + 1)
    vision = seed_record(detail_env, seeded, **VISION_RECORD)

    status, body = get_list(detail_env, seeded.usecase_id, seeded.user)

    assert status == 200, body
    assert [(model['model_id'], model['model_type'], model['source'])
            for model in body['models']] == [
        (llamacpp['training_id'], 'llamacpp', 'llamacpp'),
        (vllm['training_id'], 'vllm', 'vllm'),
        (vision['training_id'], 'classification', 'imported')]
    # A source filter selects the llama.cpp records alone.
    response = detail_env.models.list_models({
        "httpMethod": "GET", "path": "/api/v1/models",
        "pathParameters": None,
        "queryStringParameters": {"usecase_id": seeded.usecase_id,
                                  "source": "llamacpp"},
        "body": None, "requestContext": claims(seeded.user)}, None)
    assert [model['model_id']
            for model in json.loads(response['body'])['models']] == [
        llamacpp['training_id']]


# --- the other records are what they were ------------------------------------

VLLM_CONFIGURATION = {
    "dtype": "bfloat16",
    "gpu_memory_utilization": Decimal("0.3"),
    "max_model_len": 4096,
    "tensor_parallel_size": 1,
    "enforce_eager": True,
    "limit_mm_per_prompt": {"image": 1, "video": 0},
}
VLLM_RECORD = {
    "model_name": "example-llm", "model_type": "vllm", "source": "vllm",
    "description": "",
    "model_source": {"huggingface_model_id": "example/llm"},
    "engine_configuration": VLLM_CONFIGURATION,
    "gguf_summary": ABSENT,
}
VISION_RECORD = {
    "model_name": "example-classifier", "model_type": "classification",
    "source": "imported", "description": "",
    "model_source": ABSENT, "engine_configuration": ABSENT,
    "gguf_summary": ABSENT,
}


def detail_of_today(record, **changes):
    """The detail of a record as the Portal answered it before a llama.cpp
    record existed: every key of it, with the values of a record that was
    put with ``seed_record``."""
    model = {
        'model_id': record['training_id'],
        'usecase_id': record['usecase_id'],
        'name': record['model_name'],
        'version': '1.0',
        'stage': 'candidate',
        'source': record['source'],
        'training_job_id': record['training_id'],
        'training_job_name': None,
        'model_type': record['model_type'],
        'description': '',
        'metrics': {},
        'artifact_s3': None,
        'component_arns': {},
        'deployed_devices': [],
        'created_by': 'scientist@example.com',
        'created_at': SEEDED_AT,
        'updated_at': SEEDED_AT,
        'completed_at': None,
        'promoted_at': None,
        'promoted_by': None,
        'compilation_status': None,
        'compilation_jobs': [],
        'packaging_status': None,
        'packaged_components': [],
        'published_component': None,
        'validation_result': None,
        'hyperparameters': {},
        'instance_type': None,
        'dataset_manifest_s3': None,
    }
    model.update(changes)
    return model


def test_the_detail_of_a_vllm_record_is_what_it_was(detail_env, seeded):
    record = seed_record(detail_env, seeded, **VLLM_RECORD)

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert model == detail_of_today(record, engine_configuration={
        "dtype": "bfloat16", "gpu_memory_utilization": 0.3,
        "max_model_len": 4096, "tensor_parallel_size": 1,
        "enforce_eager": True, "limit_mm_per_prompt": {"image": 1, "video": 0}})
    assert set(model) == DETAIL_KEYS | {'engine_configuration'}


def test_the_detail_of_a_vision_record_is_what_it_was(detail_env, seeded):
    record = seed_record(detail_env, seeded, **VISION_RECORD)

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert model == detail_of_today(record)
    assert set(model) == DETAIL_KEYS


def test_a_record_of_another_kind_gains_nothing_from_llamacpp_values(
        detail_env, seeded):
    # A vision record that holds values under the names a llama.cpp record
    # uses is not one, and its detail shows none of them.
    record = seed_record(
        detail_env, seeded, **dict(
            VISION_RECORD, gguf_summary=dict(EXAMPLE_SUMMARY),
            model_source=copy.deepcopy(EXAMPLE_SOURCE),
            engine_configuration=dict(DEFAULTS)))

    status, model = get_detail(detail_env, record, seeded.user)

    assert status == 200, model
    assert model == detail_of_today(record)


# --- a registration, then its detail -----------------------------------------


def register(detail_env, seeded, hub, monkeypatch, **changes):
    monkeypatch.setattr(
        detail_env.model_import, 'llamacpp_hf_fetch', hub.hf_fetch)
    monkeypatch.setattr(
        detail_env.model_import, 'llamacpp_fetch_range', hub.fetch_range)
    body = {
        'usecase_id': seeded.usecase_id, 'model_name': 'Example Model Q4',
        'model_version': '1.0', 'huggingface_repo': EXAMPLE_REPO,
        'model_file': list(EXAMPLE_SHARDS)[0], 'mmproj_file': EXAMPLE_PROJECTOR,
        'engine_configuration': {'target_gpu_memory_mib': 32768}}
    body.update(changes)
    response = detail_env.model_import.handler({
        "httpMethod": "POST", "path": "/api/v1/models/llamacpp",
        "pathParameters": None, "queryStringParameters": None,
        "body": json.dumps(body),
        "requestContext": claims(seeded.scientist)}, None)
    assert response["statusCode"] == 201, response["body"]
    return json.loads(response["body"])


def test_the_detail_shows_the_fit_check_of_the_registration_again(
        detail_env, seeded, monkeypatch, closed_network):
    hub = example_repository()
    with monkeypatch.context() as registration:
        # The registration reads the headers, through its replaced fetch.
        registration.setattr(
            detail_env.model_import.llamacpp_fit_check, 'read_gguf_summary',
            closed_network.read_gguf_summary)
        answer = register(detail_env, seeded, hub, registration)
    read_at_registration = len(hub.range_calls)
    assert read_at_registration == len(EXAMPLE_SHARDS)

    status, model = get_detail(
        detail_env, {'training_id': answer['training_id']}, seeded.user)

    assert status == 200, model
    assert answer['fit_check']['status'] == 'passed'
    assert model['fit_check'] == answer['fit_check']
    assert model['model_source'] == answer['model_source'] == EXAMPLE_SOURCE
    assert model['gguf_summary'] == EXAMPLE_SUMMARY
    assert model['engine_configuration'] == dict(
        DEFAULTS, target_gpu_memory_mib=32768)
    assert model['model_type'] == 'llamacpp'
    # The page load read nothing: the summary is the record's.
    assert len(hub.range_calls) == read_at_registration
    assert closed_network.tried == []


def test_the_detail_of_a_registration_whose_headers_were_not_read(
        detail_env, seeded, monkeypatch, closed_network):
    # The summary reader stays closed here, as a Hugging Face that cannot
    # be read: the registration succeeds without a summary.
    hub = example_repository()
    with monkeypatch.context() as registration:
        registration.setattr(
            detail_env.model_import.llamacpp_fit_check, 'read_gguf_summary',
            lambda *args, **kwargs: (None, [], 'the headers were not read'))
        answer = register(detail_env, seeded, hub, registration)

    status, model = get_detail(
        detail_env, {'training_id': answer['training_id']}, seeded.user)

    assert status == 200, model
    assert answer['fit_check']['status'] == 'unverified'
    assert model['gguf_summary'] is None
    assert model['fit_check']['status'] == 'unverified'
    assert model['fit_check']['estimate']['total_bytes'] is None
    assert model['model_source'] == EXAMPLE_SOURCE
    assert closed_network.tried == []
