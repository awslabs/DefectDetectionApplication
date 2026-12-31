"""The engine configuration of a llama.cpp model: its specification and
its update (llamacpp-engine-support).

**Validates: Requirements 10.6, 10.7, 10.11, 11.1, 11.4, 11.7, 17.5**

* ``GET /api/v1/models/llamacpp/engine-spec``: the settings with their
  defaults and ranges, as the registration validates them.
* ``PUT /api/v1/models/llamacpp/{training_id}/engine-configuration``: the
  supplied settings overlaid on the stored configuration, the record that
  is refused because it is not a llama.cpp record, the role, the findings
  of a setting and of the rules that span settings, the rule of the trained
  context, the summary that is reused or read again, the fit check of the
  answer, and the audit event with the values before and after.

Runs against the moto-backed conftest stack with the real
functions/model_import.py. Records are put into the training-jobs table as
a registration stores them. Hugging Face is the example repository of
``llamacpp_gguf_helpers`` where a test needs the headers, and the network
is closed for every test of this file.
"""
import copy
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.request
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from boto3.dynamodb.conditions import Attr

from conftest import REGION
from llamacpp_gguf_helpers import (
    EXAMPLE_ONE_FILE_SOURCE,
    EXAMPLE_ONE_FILE_SUMMARY,
    EXAMPLE_PROJECTOR_SIZE,
    EXAMPLE_SHARDS,
    EXAMPLE_SOURCE,
    EXAMPLE_SUMMARY,
    example_repository,
)

TRAINING_JOBS_TABLE_NAME = "test-training-jobs-llamacpp-engine-configuration"

MIB = 1024 ** 2
DEFAULTS = {'ctx_size': 32768, 'image_min_tokens': 1024,
            'image_max_tokens': None, 'cache_ram_mib': 2048,
            'target_gpu_memory_mib': None}
# The settings table: the default and the accepted values of each setting.
SETTINGS = {
    'ctx_size': (32768, '2048 to 1048576'),
    'image_min_tokens': (1024, '64 to 8192'),
    'image_max_tokens': (None, 'null, or image_min_tokens to 16384'),
    'cache_ram_mib': (2048, '0 to 65536'),
    'target_gpu_memory_mib': (None, 'null, or 1024 to 1048576'),
}
NOTICE = ('Engine configuration updated. The change takes effect only after '
          'the model is packaged and published again.')
SEEDED_AT = 1_700_000_000_000

ABSENT = object()


def required_bytes(ctx_size):
    """What the example split model needs on the GPU: its weights, its
    projector, 25,600 bytes for each token and 1,536 MiB of overhead."""
    return 1101 + EXAMPLE_PROJECTOR_SIZE + 25600 * ctx_size + 1536 * MIB


# --- the stack ---------------------------------------------------------------


@pytest.fixture(scope="module")
def llamacpp_env(aws_stack):
    """Training-jobs table and a freshly imported model_import bound to it
    inside moto."""
    import boto3

    mp = pytest.MonkeyPatch()
    mp.setenv("TRAINING_JOBS_TABLE", TRAINING_JOBS_TABLE_NAME)
    boto3.client("dynamodb", region_name=REGION).create_table(
        TableName=TRAINING_JOBS_TABLE_NAME,
        KeySchema=[{"AttributeName": "training_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "training_id",
                               "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )

    sys.modules.pop("model_import", None)
    import model_import

    resource = boto3.resource("dynamodb", region_name=REGION)
    yield SimpleNamespace(
        model_import=model_import,
        stack=aws_stack,
        training_jobs=resource.Table(TRAINING_JOBS_TABLE_NAME),
        audit_log=aws_stack.tables.audit_log,
    )
    mp.undo()


@pytest.fixture(autouse=True)
def closed_network(monkeypatch):
    """No test of this file reaches the network: every way out of
    ``urllib.request`` and every new connection raises."""
    def closed(*args, **kwargs):
        raise AssertionError('a test tried to reach the network')

    monkeypatch.setattr(urllib.request, 'urlopen', closed)
    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', closed)
    monkeypatch.setattr(socket, 'create_connection', closed)


@pytest.fixture
def hub(llamacpp_env, monkeypatch):
    """The example repository, in place of Hugging Face."""
    hub = example_repository()
    monkeypatch.setattr(
        llamacpp_env.model_import, 'llamacpp_hf_fetch', hub.hf_fetch)
    monkeypatch.setattr(
        llamacpp_env.model_import, 'llamacpp_fetch_range', hub.fetch_range)
    return hub


def make_user(llamacpp_env, usecase_id, role):
    user_id = f"user-{uuid.uuid4()}"
    llamacpp_env.stack.tables.user_roles.put_item(Item={
        "user_id": user_id, "usecase_id": usecase_id, "role": role})
    return {"user_id": user_id, "email": f"{user_id}@example.com",
            "username": user_id, "role": role}


@pytest.fixture
def seeded(llamacpp_env):
    """A fresh Use_Case and a DataScientist of it for each test."""
    usecase_id = f"uc-{uuid.uuid4()}"
    llamacpp_env.stack.tables.usecases.put_item(Item={
        "usecase_id": usecase_id,
        "name": "llama.cpp engine configuration UC",
        "account_id": "123456789012",
    })
    return SimpleNamespace(
        usecase_id=usecase_id,
        user=make_user(llamacpp_env, usecase_id, "DataScientist"))


def seed_record(llamacpp_env, seeded, **overrides):
    """A record as a registration of the example split model stores it."""
    item = {
        "training_id": str(uuid.uuid4()),
        "usecase_id": seeded.usecase_id,
        "model_name": "Example Model Q4",
        "model_version": "1.0",
        "description": "",
        "model_type": "llamacpp",
        "source": "llamacpp",
        "status": "Completed",
        "publish_eligible": True,
        "model_source": copy.deepcopy(EXAMPLE_SOURCE),
        "engine_configuration": dict(DEFAULTS),
        "gguf_summary": dict(EXAMPLE_SUMMARY),
        "created_by": seeded.user["email"],
        "created_at": SEEDED_AT,
        "updated_at": SEEDED_AT,
    }
    item.update(overrides)
    item = {key: value for key, value in item.items() if value is not ABSENT}
    llamacpp_env.training_jobs.put_item(Item=item)
    return item


def one_file_record(llamacpp_env, seeded, **overrides):
    """A record of the example model of one file, without a projector. Its
    trained context is 131072 tokens."""
    return seed_record(
        llamacpp_env, seeded,
        **dict({"model_source": copy.deepcopy(EXAMPLE_ONE_FILE_SOURCE),
                "gguf_summary": dict(EXAMPLE_ONE_FILE_SUMMARY)}, **overrides))


def claims(user):
    return {"authorizer": {"claims": {
        "sub": user["user_id"],
        "email": user["email"],
        "cognito:username": user["username"],
        "custom:role": user["role"],
    }}}


def put_event(training_id, user, body, engine='llamacpp', path_parameters=True):
    return {
        "httpMethod": "PUT",
        "path": f"/api/v1/models/{engine}/{training_id}/engine-configuration",
        "pathParameters": ({"training_id": training_id}
                           if path_parameters else None),
        "queryStringParameters": None,
        "body": body if isinstance(body, str) else json.dumps(body),
        "requestContext": claims(user),
    }


def update(llamacpp_env, record, user, settings, wrapped=True, **options):
    """PUT the settings for the record. Returns (status, body)."""
    body = {"engine_configuration": settings} if wrapped else settings
    response = llamacpp_env.model_import.handler(
        put_event(record["training_id"], user, body, **options), None)
    return response["statusCode"], json.loads(response["body"])


def native(value):
    """A value read from DynamoDB with its whole numbers as ``int``."""
    if isinstance(value, Decimal):
        assert value == value.to_integral_value()
        return int(value)
    if isinstance(value, dict):
        return {key: native(item) for key, item in value.items()}
    if isinstance(value, list):
        return [native(item) for item in value]
    return value


def stored(llamacpp_env, record):
    return native(llamacpp_env.training_jobs.get_item(
        Key={"training_id": record["training_id"]})["Item"])


def audit_events_of(llamacpp_env, user):
    return llamacpp_env.audit_log.scan(
        FilterExpression=Attr("user_id").eq(user["user_id"])).get("Items", [])


def assert_unchanged(llamacpp_env, record, user):
    """The record is as it was put, and no audit event was written."""
    assert stored(llamacpp_env, record) == native(record)
    assert audit_events_of(llamacpp_env, user) == []


# --- the specification -------------------------------------------------------


def get_spec(llamacpp_env, request_context=None):
    response = llamacpp_env.model_import.handler({
        "httpMethod": "GET",
        "path": "/api/v1/models/llamacpp/engine-spec",
        "pathParameters": None,
        "queryStringParameters": None,
        "body": None,
        "requestContext": request_context or {},
    }, None)
    return response["statusCode"], json.loads(response["body"])


def test_the_specification_is_the_settings_table(llamacpp_env):
    status, spec = get_spec(llamacpp_env)

    assert status == 200
    assert set(spec) == {'description', 'settings', 'source'}
    assert list(spec['settings']) == list(SETTINGS)
    for name, (default, accepted) in SETTINGS.items():
        setting = spec['settings'][name]
        assert setting['default'] == default, name
        assert setting['type'] == 'integer', name
        assert setting['range'] == accepted, name
        assert isinstance(setting['description'], str), name
        assert len(setting['description']) > 20, name
        # A setting that may be null says so, and only such a one has no
        # default value.
        assert setting.get('nullable', False) is (default is None), name
        assert set(setting) == {'default', 'type', 'range', 'description'} \
            | ({'nullable'} if default is None else set()), name


def test_the_defaults_of_the_specification_are_those_of_a_registration(
        llamacpp_env):
    _status, spec = get_spec(llamacpp_env)
    module = llamacpp_env.model_import
    defaults = {name: setting['default']
                for name, setting in spec['settings'].items()}

    assert defaults == DEFAULTS
    assert defaults == module.LLAMACPP_ENGINE_DEFAULTS
    assert module.resolve_llamacpp_engine_configuration(None) == DEFAULTS
    assert module.resolve_llamacpp_engine_configuration({}) == DEFAULTS
    # They are a configuration that the rules accept, with a projector too.
    assert module.validate_llamacpp_engine_configuration(
        defaults, has_projector=True) == []


def test_the_specification_names_the_fields_of_the_source(llamacpp_env):
    _status, spec = get_spec(llamacpp_env)

    assert set(spec['source']) == {
        'description', 'huggingface_repo', 'revision', 'model_file',
        'mmproj_file'}
    assert spec['source']['revision']['default'] == 'main'
    # Its examples are values that a registration accepts.
    assert llamacpp_env.model_import.validate_llamacpp_registration({
        'usecase_id': 'uc-1', 'model_name': 'example', 'model_version': '1',
        'huggingface_repo': spec['source']['huggingface_repo']['example'],
        'model_file': spec['source']['model_file']['example'],
        'mmproj_file': spec['source']['mmproj_file']['example']}) == []


def test_reading_the_specification_writes_nothing(llamacpp_env, seeded):
    records_before = llamacpp_env.training_jobs.scan()['Count']
    events_before = llamacpp_env.audit_log.scan()['Count']

    status, _spec = get_spec(llamacpp_env, claims(seeded.user))

    assert status == 200
    assert llamacpp_env.training_jobs.scan()['Count'] == records_before
    assert llamacpp_env.audit_log.scan()['Count'] == events_before


def test_the_vllm_specification_is_another_one(llamacpp_env):
    response = llamacpp_env.model_import.handler({
        "httpMethod": "GET", "path": "/api/v1/models/vllm/engine-spec",
        "pathParameters": None, "queryStringParameters": None, "body": None,
        "requestContext": {}}, None)
    vllm = json.loads(response["body"])

    assert response["statusCode"] == 200
    assert not set(vllm['settings']) & set(SETTINGS)
    assert 'gpu_memory_utilization' in vllm['settings']


# --- the overlay -------------------------------------------------------------


def test_a_supplied_setting_wins_over_a_stored_one_and_that_over_a_default(
        llamacpp_env):
    resolve = llamacpp_env.model_import.resolve_llamacpp_engine_configuration
    supplied = {'ctx_size': 4096, 'image_max_tokens': None}
    kept = {'ctx_size': 65536, 'image_max_tokens': 2048, 'cache_ram_mib': 0}

    resolved = resolve(supplied, kept)

    assert resolved == {
        'ctx_size': 4096, 'image_min_tokens': 1024, 'image_max_tokens': None,
        'cache_ram_mib': 0, 'target_gpu_memory_mib': None}
    # Neither argument is changed.
    assert supplied == {'ctx_size': 4096, 'image_max_tokens': None}
    assert kept == {
        'ctx_size': 65536, 'image_max_tokens': 2048, 'cache_ram_mib': 0}


def test_the_resolved_configuration_holds_the_settings_and_no_other_key(
        llamacpp_env):
    resolve = llamacpp_env.model_import.resolve_llamacpp_engine_configuration

    resolved = resolve({'threads': 8, 'ctx_size': 4096},
                       {'dtype': 'auto', 'cache_ram_mib': 1})

    assert resolved == dict(DEFAULTS, ctx_size=4096, cache_ram_mib=1)
    assert list(resolved) == list(DEFAULTS)


# --- the update --------------------------------------------------------------


def test_an_update_overlays_the_supplied_settings_on_the_stored_ones(
        llamacpp_env, seeded, hub):
    record = seed_record(llamacpp_env, seeded, engine_configuration=dict(
        DEFAULTS, cache_ram_mib=4096, image_max_tokens=2048))
    supplied = {'ctx_size': 65536, 'target_gpu_memory_mib': 32768}
    expected = dict(DEFAULTS, cache_ram_mib=4096, image_max_tokens=2048,
                    **supplied)

    status, answer = update(llamacpp_env, record, seeded.user, supplied)

    assert status == 200, answer
    assert set(answer) == {
        'training_id', 'engine_configuration', 'notice', 'fit_check'}
    assert answer['training_id'] == record['training_id']
    assert answer['engine_configuration'] == expected
    assert answer['notice'] == NOTICE
    # The record holds the complete configuration, and nothing else of it
    # has changed but the time of the update.
    after = stored(llamacpp_env, record)
    assert after['engine_configuration'] == expected
    assert after['updated_at'] > SEEDED_AT
    assert {key: value for key, value in after.items()
            if key not in ('engine_configuration', 'updated_at')} == {
                key: value for key, value in native(record).items()
                if key not in ('engine_configuration', 'updated_at')}


def test_the_stored_summary_is_reused_and_nothing_is_read(
        llamacpp_env, seeded, hub):
    record = seed_record(llamacpp_env, seeded)

    status, answer = update(llamacpp_env, record, seeded.user, {
        'ctx_size': 65536, 'target_gpu_memory_mib': 32768})

    assert status == 200, answer
    # The fit check of the new configuration, from the stored summary.
    fit_check = answer['fit_check']
    assert set(fit_check) == {'status', 'estimate', 'findings', 'message'}
    assert fit_check['status'] == 'passed'
    assert fit_check['estimate']['total_bytes'] == required_bytes(65536)
    assert fit_check['estimate']['method'] == 'gguf-headers'
    for path in EXAMPLE_SHARDS:
        assert path in fit_check['estimate']['detail']
    (finding,) = fit_check['findings']
    assert finding['fits'] is True
    assert finding['required_bytes'] == required_bytes(65536)
    assert finding['kv_bytes'] == 25600 * 65536
    assert hub.api_calls == []
    assert hub.range_calls == []


def test_the_settings_may_be_the_body_itself(llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'cache_ram_mib': 0},
        wrapped=False)

    assert status == 200, answer
    assert stored(llamacpp_env, record)['engine_configuration'] == dict(
        DEFAULTS, cache_ram_mib=0)


def test_the_record_is_found_by_the_path_without_path_parameters(
        llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'cache_ram_mib': 0},
        path_parameters=False)

    assert status == 200, answer
    assert answer['training_id'] == record['training_id']


@pytest.mark.parametrize('target, fit_status, fits', [
    (32768, 'passed', True), (1024, 'warnings', False)])
def test_a_fit_that_fails_never_refuses_the_update(
        llamacpp_env, seeded, target, fit_status, fits):
    record = seed_record(llamacpp_env, seeded)

    status, answer = update(llamacpp_env, record, seeded.user, {
        'target_gpu_memory_mib': target})

    assert status == 200, answer
    assert answer['fit_check']['status'] == fit_status
    (finding,) = answer['fit_check']['findings']
    assert finding['arch'] == 'x86_64_nvidia'
    assert finding['fits'] is fits
    assert finding['budget_bytes'] == int(target * MIB * 0.95)
    assert stored(llamacpp_env, record)['engine_configuration'] == dict(
        DEFAULTS, target_gpu_memory_mib=target)


def test_a_setting_that_may_be_null_is_set_back_to_null(llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded, engine_configuration=dict(
        DEFAULTS, target_gpu_memory_mib=32768, image_max_tokens=4096))

    status, answer = update(llamacpp_env, record, seeded.user, {
        'target_gpu_memory_mib': None, 'image_max_tokens': None})

    assert status == 200, answer
    assert answer['engine_configuration'] == DEFAULTS
    assert stored(llamacpp_env, record)['engine_configuration'] == DEFAULTS
    # Without a target memory there is nothing to compare with.
    assert answer['fit_check']['status'] == 'unverified'
    assert answer['fit_check']['findings'] == []
    assert answer['fit_check']['estimate']['total_bytes'] == \
        required_bytes(32768)


def test_a_setting_that_the_record_lacks_gets_its_default(
        llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded, engine_configuration={
        'ctx_size': 4096})

    status, answer = update(
        llamacpp_env, record, seeded.user, {'cache_ram_mib': 1024})

    assert status == 200, answer
    assert answer['engine_configuration'] == dict(
        DEFAULTS, ctx_size=4096, cache_ram_mib=1024)


# --- what an update refuses --------------------------------------------------


def test_a_model_that_does_not_exist_is_not_found(llamacpp_env, seeded):
    missing = {'training_id': str(uuid.uuid4())}

    status, answer = update(
        llamacpp_env, missing, seeded.user, {'cache_ram_mib': 0})

    assert status == 404, answer
    assert answer == {'error': f"Model {missing['training_id']} not found"}
    assert audit_events_of(llamacpp_env, seeded.user) == []


@pytest.mark.parametrize('kind', [
    {'model_type': 'vllm', 'source': 'vllm',
     'model_source': {'huggingface_model_id': 'example/model'},
     'engine_configuration': {'dtype': 'auto', 'max_model_len': 2048},
     'gguf_summary': ABSENT},
    {'model_type': 'classification', 'source': 'imported',
     'model_source': ABSENT, 'engine_configuration': ABSENT,
     'gguf_summary': ABSENT},
    {'model_type': ABSENT, 'source': ABSENT},
], ids=['vllm', 'vision', 'neither'])
def test_a_record_that_is_not_a_llamacpp_record_is_refused(
        llamacpp_env, seeded, kind):
    record = seed_record(llamacpp_env, seeded, **kind)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'ctx_size': 4096})

    assert status == 400, answer
    assert 'not a llama.cpp model' in answer['error']
    assert 'findings' not in answer
    assert_unchanged(llamacpp_env, record, seeded.user)


@pytest.mark.parametrize('kind', [
    {'model_type': 'llamacpp', 'source': ABSENT},
    {'model_type': ABSENT, 'source': 'llamacpp'},
], ids=['model_type', 'source'])
def test_either_mark_makes_a_record_a_llamacpp_record(
        llamacpp_env, seeded, kind):
    record = seed_record(llamacpp_env, seeded, **kind)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'ctx_size': 4096})

    assert status == 200, answer


def test_the_vllm_route_refuses_a_llamacpp_record(llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'max_model_len': 4096},
        engine='vllm')

    assert status == 400, answer
    assert 'not a vLLM model' in answer['error']
    assert_unchanged(llamacpp_env, record, seeded.user)


@pytest.mark.parametrize('role', ['Viewer', 'Operator'])
def test_a_role_below_data_scientist_is_refused(llamacpp_env, seeded, role):
    record = seed_record(llamacpp_env, seeded)
    user = make_user(llamacpp_env, seeded.usecase_id, role)

    status, answer = update(llamacpp_env, record, user, {'ctx_size': 4096})

    assert status == 403, answer
    assert answer == {'error': 'Insufficient permissions'}
    assert_unchanged(llamacpp_env, record, user)


def test_a_data_scientist_of_another_use_case_is_refused(
        llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded)
    stranger = make_user(llamacpp_env, f"uc-{uuid.uuid4()}", 'DataScientist')

    status, answer = update(
        llamacpp_env, record, stranger, {'ctx_size': 4096})

    assert status == 403, answer
    assert_unchanged(llamacpp_env, record, stranger)


@pytest.mark.parametrize('settings, fields, said', [
    ({}, ['engine_configuration'], 'at least one engine setting'),
    ({'threads': 8}, ['engine_configuration.threads'],
     'unknown engine setting: threads'),
    ({'enable_thinking': True, 'ctx_size': 4096},
     ['engine_configuration.enable_thinking'], 'unknown engine setting'),
    ({'ctx_size': 2047}, ['engine_configuration.ctx_size'],
     'an integer from 2048 to 1048576'),
    ({'ctx_size': None}, ['engine_configuration.ctx_size'],
     'an integer from 2048 to 1048576'),
    ({'ctx_size': True}, ['engine_configuration.ctx_size'],
     'an integer from 2048 to 1048576'),
    ({'ctx_size': '4096'}, ['engine_configuration.ctx_size'],
     'an integer from 2048 to 1048576'),
    ({'image_min_tokens': 8193}, ['engine_configuration.image_min_tokens'],
     'an integer from 64 to 8192'),
    ({'image_max_tokens': 16385}, ['engine_configuration.image_max_tokens'],
     'null or an integer from image_min_tokens to 16384'),
    ({'cache_ram_mib': -1}, ['engine_configuration.cache_ram_mib'],
     'an integer from 0 to 65536'),
    ({'cache_ram_mib': True}, ['engine_configuration.cache_ram_mib'],
     'an integer from 0 to 65536'),
    ({'cache_ram_mib': False}, ['engine_configuration.cache_ram_mib'],
     'an integer from 0 to 65536'),
    ({'target_gpu_memory_mib': 1023},
     ['engine_configuration.target_gpu_memory_mib'],
     'null or an integer from 1024 to 1048576'),
    ({'ctx_size': 1, 'cache_ram_mib': 70000},
     ['engine_configuration.ctx_size', 'engine_configuration.cache_ram_mib'],
     'an integer from'),
])
def test_a_finding_leaves_the_stored_configuration_unchanged(
        llamacpp_env, seeded, hub, settings, fields, said):
    record = seed_record(llamacpp_env, seeded)

    status, answer = update(llamacpp_env, record, seeded.user, settings)

    assert status == 400, answer
    assert answer['error'] == 'Engine configuration update validation failed'
    assert [finding['field'] for finding in answer['findings']] == fields
    for finding in answer['findings']:
        assert set(finding) == {'field', 'value', 'reason'}
        assert said in finding['reason']
    assert hub.range_calls == []
    assert_unchanged(llamacpp_env, record, seeded.user)


@pytest.mark.parametrize('body', ['[]', '"ctx_size"', '5', 'null'])
def test_a_body_that_is_not_an_object_is_refused(llamacpp_env, seeded, body):
    record = seed_record(llamacpp_env, seeded)

    response = llamacpp_env.model_import.handler(
        put_event(record['training_id'], seeded.user, body), None)

    assert response['statusCode'] == 400, response['body']
    assert json.loads(response['body']) == {
        'error': 'Request body must be a JSON object of engine settings'}
    assert_unchanged(llamacpp_env, record, seeded.user)


def test_a_body_that_is_not_json_is_refused(llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded)

    response = llamacpp_env.model_import.handler(
        put_event(record['training_id'], seeded.user, '{ctx_size: 4096'),
        None)

    assert response['statusCode'] == 400, response['body']
    assert_unchanged(llamacpp_env, record, seeded.user)


def test_an_update_without_a_model_id_is_refused(llamacpp_env, seeded):
    response = llamacpp_env.model_import.update_llamacpp_engine_configuration({
        "httpMethod": "PUT", "path": "/api/v1/models/llamacpp",
        "pathParameters": None, "queryStringParameters": None,
        "body": json.dumps({'ctx_size': 4096}),
        "requestContext": claims(seeded.user)}, None)

    assert response['statusCode'] == 400
    assert json.loads(response['body']) == {
        'error': 'training_id path parameter is required'}


# --- the rules that span settings --------------------------------------------


def test_an_image_minimum_above_the_stored_image_maximum_is_refused(
        llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded, engine_configuration=dict(
        DEFAULTS, image_max_tokens=2048))

    status, answer = update(
        llamacpp_env, record, seeded.user, {'image_min_tokens': 4096})

    assert status == 400, answer
    assert answer['findings'] == [{
        'field': 'engine_configuration.image_max_tokens', 'value': 2048,
        'reason': 'image_max_tokens must be null or at least '
                  'image_min_tokens, which is 4096'}]
    assert_unchanged(llamacpp_env, record, seeded.user)

    # With the maximum raised in the same update, both are stored.
    status, answer = update(llamacpp_env, record, seeded.user, {
        'image_min_tokens': 4096, 'image_max_tokens': 4096})
    assert status == 200, answer


def test_with_a_projector_the_context_holds_an_image_and_1024_tokens_more(
        llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded, engine_configuration=dict(
        DEFAULTS, image_min_tokens=4096))

    status, answer = update(
        llamacpp_env, record, seeded.user, {'ctx_size': 5119})

    assert status == 400, answer
    assert answer['findings'] == [{
        'field': 'engine_configuration.ctx_size', 'value': 5119,
        'reason': 'with a vision projector, ctx_size must be at least '
                  'image_min_tokens plus 1024, which is 5120'}]
    assert_unchanged(llamacpp_env, record, seeded.user)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'ctx_size': 5120})
    assert status == 200, answer


def test_a_stored_context_too_small_for_a_new_image_minimum_is_refused(
        llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded, engine_configuration=dict(
        DEFAULTS, ctx_size=4096))

    status, answer = update(
        llamacpp_env, record, seeded.user, {'image_min_tokens': 4096})

    assert status == 400, answer
    assert [finding['field'] for finding in answer['findings']] == [
        'engine_configuration.ctx_size']
    assert answer['findings'][0]['value'] == 4096
    assert_unchanged(llamacpp_env, record, seeded.user)


def test_a_model_without_a_projector_has_no_rule_for_the_image(
        llamacpp_env, seeded):
    record = one_file_record(llamacpp_env, seeded)

    status, answer = update(llamacpp_env, record, seeded.user, {
        'ctx_size': 2048, 'image_min_tokens': 8192})

    assert status == 200, answer


# --- the trained context -----------------------------------------------------


def test_a_context_above_the_trained_context_names_both_values(
        llamacpp_env, seeded):
    record = one_file_record(llamacpp_env, seeded)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'ctx_size': 131073})

    assert status == 400, answer
    assert answer['error'] == 'Engine configuration update validation failed'
    assert answer['findings'] == [{
        'field': 'engine_configuration.ctx_size', 'value': 131073,
        'reason': "ctx_size 131073 is more than the model's trained "
                  "context of 131072 tokens"}]
    assert_unchanged(llamacpp_env, record, seeded.user)


def test_a_context_of_the_trained_context_is_stored(llamacpp_env, seeded):
    record = one_file_record(llamacpp_env, seeded)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'ctx_size': 131072})

    assert status == 200, answer
    assert stored(llamacpp_env, record)['engine_configuration'][
        'ctx_size'] == 131072


def test_a_stored_context_is_held_to_the_trained_context_too(
        llamacpp_env, seeded):
    # A record whose stored context is above what its summary now says:
    # an update of another setting names the context.
    record = one_file_record(llamacpp_env, seeded, engine_configuration=dict(
        DEFAULTS, ctx_size=262144))

    status, answer = update(
        llamacpp_env, record, seeded.user, {'cache_ram_mib': 0})

    assert status == 400, answer
    assert [finding['field'] for finding in answer['findings']] == [
        'engine_configuration.ctx_size']
    assert '262144' in answer['findings'][0]['reason']
    assert '131072' in answer['findings'][0]['reason']


@pytest.mark.parametrize('summary', [
    {'architecture': 'llama', 'gpu_weights_bytes': 2048,
     'host_resident_bytes': 256, 'host_resident_small_bytes': 256},
    dict(EXAMPLE_ONE_FILE_SUMMARY, trained_context=0),
], ids=['absent', 'zero'])
def test_a_summary_without_a_trained_context_holds_no_context_to_it(
        llamacpp_env, seeded, summary):
    record = one_file_record(llamacpp_env, seeded, gguf_summary=summary)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'ctx_size': 1048576})

    assert status == 200, answer


# --- a record without a summary ----------------------------------------------


def test_a_summary_that_the_record_lacks_is_read_and_stored_with_the_update(
        llamacpp_env, seeded, hub):
    record = seed_record(llamacpp_env, seeded, gguf_summary=ABSENT)

    status, answer = update(llamacpp_env, record, seeded.user, {
        'target_gpu_memory_mib': 32768})

    assert status == 200, answer
    # The headers of the three shards were read, and nothing was asked of
    # the API: the record names its files.
    assert sorted({url for url, _start, _end in hub.range_calls}) == sorted(
        hub.resolve_url(path) for path in EXAMPLE_SHARDS)
    assert hub.api_calls == []
    # The summary is in the record with the new configuration.
    after = stored(llamacpp_env, record)
    assert after['gguf_summary'] == EXAMPLE_SUMMARY
    assert after['engine_configuration'] == dict(
        DEFAULTS, target_gpu_memory_mib=32768)
    # And the fit check of the answer is made with it.
    assert answer['fit_check']['status'] == 'passed'
    assert answer['fit_check']['estimate']['total_bytes'] == \
        required_bytes(32768)

    # The next update reuses it.
    del hub.range_calls[:]
    status, answer = update(
        llamacpp_env, record, seeded.user, {'cache_ram_mib': 0})
    assert status == 200, answer
    assert hub.range_calls == []
    assert answer['fit_check']['status'] == 'passed'


@pytest.mark.parametrize(
    'summary', [ABSENT, {}, None], ids=['absent', 'empty', 'null'])
def test_a_summary_that_cannot_be_read_never_fails_the_update(
        llamacpp_env, seeded, monkeypatch, summary):
    def unreadable(url, start, end):
        raise urllib.error.URLError('no route to host')

    monkeypatch.setattr(
        llamacpp_env.model_import, 'llamacpp_fetch_range', unreadable)
    record = seed_record(llamacpp_env, seeded, gguf_summary=summary)

    status, answer = update(llamacpp_env, record, seeded.user, {
        'ctx_size': 65536, 'target_gpu_memory_mib': 32768})

    assert status == 200, answer
    assert answer['fit_check']['status'] == 'unverified'
    assert answer['fit_check']['findings'] == []
    assert answer['fit_check']['estimate']['total_bytes'] is None
    assert 'saving the engine configuration reads them again' in \
        answer['fit_check']['message']
    # The configuration is stored, and the record's summary is as it was.
    after = stored(llamacpp_env, record)
    assert after['engine_configuration'] == dict(
        DEFAULTS, ctx_size=65536, target_gpu_memory_mib=32768)
    assert after.get('gguf_summary', ABSENT) == summary


def test_the_summary_is_read_with_a_deadline_of_twelve_seconds(
        llamacpp_env, seeded, hub, monkeypatch):
    seen = {}
    read = llamacpp_env.model_import.llamacpp_fit_check.read_gguf_summary

    def read_gguf_summary(model_source, fetch_range=None, deadline=None):
        seen.update(
            model_source=model_source, fetch_range=fetch_range,
            seconds=deadline - llamacpp_env.model_import.time.monotonic())
        return read(model_source, fetch_range=fetch_range, deadline=deadline)

    monkeypatch.setattr(
        llamacpp_env.model_import.llamacpp_fit_check, 'read_gguf_summary',
        read_gguf_summary)
    record = seed_record(llamacpp_env, seeded, gguf_summary=ABSENT)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'cache_ram_mib': 0})

    assert status == 200, answer
    assert 11 < seen['seconds'] <= 12
    assert seen['fetch_range'] == hub.fetch_range
    assert seen['model_source'] == EXAMPLE_SOURCE


def test_a_context_above_a_trained_context_that_was_just_read_is_refused(
        llamacpp_env, seeded, hub):
    record = one_file_record(llamacpp_env, seeded, gguf_summary=ABSENT)

    status, answer = update(
        llamacpp_env, record, seeded.user, {'ctx_size': 131073})

    assert status == 400, answer
    assert answer['findings'] == [{
        'field': 'engine_configuration.ctx_size', 'value': 131073,
        'reason': "ctx_size 131073 is more than the model's trained "
                  "context of 131072 tokens"}]
    assert hub.range_calls != []
    # Nothing is written, the summary that was read included.
    assert_unchanged(llamacpp_env, record, seeded.user)


def test_a_record_without_a_source_is_updated_unverified(
        llamacpp_env, seeded, hub):
    record = seed_record(
        llamacpp_env, seeded, model_source=ABSENT, gguf_summary=ABSENT)

    status, answer = update(llamacpp_env, record, seeded.user, {
        'target_gpu_memory_mib': 32768})

    assert status == 200, answer
    assert answer['fit_check']['status'] == 'unverified'
    assert hub.range_calls == []
    assert 'gguf_summary' not in stored(llamacpp_env, record)


# --- the audit event ---------------------------------------------------------

CREDENTIAL_KEY = re.compile(
    r'(^|_)(token|secret|password|passwd|credentials?|authorization|bearer'
    r'|api_?key|access_?key)($|_)')


def keys_of(value):
    """Every key of a nested value."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from keys_of(item)
    elif isinstance(value, list):
        for item in value:
            yield from keys_of(item)


def test_the_audit_event_holds_the_source_and_the_values_before_and_after(
        llamacpp_env, seeded):
    before = dict(DEFAULTS, cache_ram_mib=4096, target_gpu_memory_mib=16384)
    record = seed_record(llamacpp_env, seeded, engine_configuration=before)
    supplied = {'ctx_size': 65536, 'target_gpu_memory_mib': None}

    status, answer = update(llamacpp_env, record, seeded.user, supplied)

    assert status == 200, answer
    (event,) = audit_events_of(llamacpp_env, seeded.user)
    assert event['action'] == 'update_llamacpp_engine_configuration'
    assert event['resource_type'] == 'training_job'
    assert event['resource_id'] == record['training_id']
    assert event['result'] == 'success'
    details = native(event['details'])
    assert set(details) == {
        'model_name', 'model_version', 'model_source',
        'previous_engine_configuration', 'updated_engine_configuration'}
    assert details['model_name'] == 'Example Model Q4'
    assert details['model_version'] == '1.0'
    assert details['model_source'] == EXAMPLE_SOURCE
    assert details['previous_engine_configuration'] == before
    assert details['updated_engine_configuration'] == dict(before, **supplied)
    # No key of the event is named like a credential.
    for key in keys_of(event):
        assert CREDENTIAL_KEY.search(key.lower()) is None, key


def test_each_update_writes_one_audit_event(llamacpp_env, seeded):
    record = seed_record(llamacpp_env, seeded)

    for cache_ram_mib in (0, 1024):
        status, _answer = update(llamacpp_env, record, seeded.user, {
            'cache_ram_mib': cache_ram_mib})
        assert status == 200
        # An audit event is keyed by its user and its millisecond.
        time.sleep(0.005)

    events = sorted(audit_events_of(llamacpp_env, seeded.user),
                    key=lambda event: event['timestamp'])
    assert [event['action'] for event in events] == [
        'update_llamacpp_engine_configuration'] * 2
    assert [native(event['details'])['previous_engine_configuration'][
        'cache_ram_mib'] for event in events] == [2048, 0]
    assert [native(event['details'])['updated_engine_configuration'][
        'cache_ram_mib'] for event in events] == [0, 1024]
