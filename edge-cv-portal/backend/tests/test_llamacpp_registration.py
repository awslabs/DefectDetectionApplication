"""Fixed cases of the registration of a llama.cpp model
(llamacpp-engine-support).

**Validates: Requirements 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.11, 10.13,
11.4, 11.7, 17.4, 17.5, 17.6**

Beside the property test ``test_property_llamacpp_registration.py``:

* ``validate_llamacpp_registration``: each rejection of a body, one finding
  on the field it concerns, with no call to Hugging Face.
* ``resolve_llamacpp_source``: the commit and the files of a model of one
  file and of a split model, each answer of Hugging Face that is refused, a
  listing that comes in pages, a listing that stays incomplete, and what
  makes Hugging Face count as unavailable.
* ``POST /api/v1/models/llamacpp`` through ``model_import.handler``: the
  record, the answer, the audit event, the role, and that a finding or a
  503 writes neither a record nor an audit event.
* The default fetch of the Hugging Face API, against a stand-in opener.

Runs against the moto-backed conftest stack with the real
functions/model_import.py. Hugging Face is a ``FakeHuggingFace`` of
``llamacpp_gguf_helpers``, put in place of the two module attributes
``llamacpp_hf_fetch`` and ``llamacpp_fetch_range``. No test reaches the
network: ``urllib.request`` is closed for every test of this file.
"""
import email.message
import json
import re
import socket
import sys
import urllib.error
import urllib.request
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from boto3.dynamodb.conditions import Attr

from conftest import REGION
from llamacpp_gguf_helpers import (
    EXAMPLE_COMMIT as COMMIT,
    EXAMPLE_ONE_FILE as ONE_FILE,
    EXAMPLE_ONE_FILE_MODEL as ONE_FILE_MODEL,
    EXAMPLE_ONE_FILE_SOURCE as ONE_FILE_SOURCE,
    EXAMPLE_ONE_FILE_SUMMARY as ONE_FILE_SUMMARY,
    EXAMPLE_PROJECTOR as PROJECTOR,
    EXAMPLE_PROJECTOR_SIZE as PROJECTOR_SIZE,
    EXAMPLE_REPO as REPO,
    EXAMPLE_SHARD_DIGESTS as SHARD_DIGESTS,
    EXAMPLE_SHARDS as SHARDS,
    EXAMPLE_SOURCE as SPLIT_SOURCE,
    EXAMPLE_SUMMARY as SPLIT_SUMMARY,
    FakeHuggingFace,
    example_repository as repository,
)

TRAINING_JOBS_TABLE_NAME = "test-training-jobs-llamacpp-registration"

MIB = 1024 ** 2
API = 'https://huggingface.co/api/models/'
FIRST_SHARD, SECOND_SHARD, THIRD_SHARD = list(SHARDS)

# What the split model needs on the GPU with the default context: 1,101
# bytes of weights, the projector, 25,600 bytes for each of 32,768 tokens,
# and 1,536 MiB of overhead.
SPLIT_REQUIRED_BYTES = 1101 + PROJECTOR_SIZE + 25600 * 32768 + 1536 * MIB

DEFAULTS = {'ctx_size': 32768, 'image_min_tokens': 1024,
            'image_max_tokens': None, 'cache_ram_mib': 2048,
            'target_gpu_memory_mib': None}
RECORD_FIELDS = {
    'training_id', 'usecase_id', 'model_name', 'model_version', 'description',
    'model_type', 'source', 'status', 'publish_eligible', 'model_source',
    'engine_configuration', 'gguf_summary', 'created_by', 'created_at',
    'updated_at'}

ABSENT = object()


def entry_of(hub, path):
    return next(entry for entry in hub.entries if entry['path'] == path)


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
    ``urllib.request`` and every new connection raises. A registration
    whose two attributes a test did not replace therefore fails."""
    def closed(*args, **kwargs):
        raise AssertionError('a test tried to reach the network')

    monkeypatch.setattr(urllib.request, 'urlopen', closed)
    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', closed)
    monkeypatch.setattr(socket, 'create_connection', closed)


@pytest.fixture
def hub(llamacpp_env, monkeypatch):
    """The repository, in place of Hugging Face."""
    hub = repository()
    use(monkeypatch, llamacpp_env, hub)
    return hub


def use(monkeypatch, llamacpp_env, hub):
    monkeypatch.setattr(
        llamacpp_env.model_import, 'llamacpp_hf_fetch', hub.hf_fetch)
    monkeypatch.setattr(
        llamacpp_env.model_import, 'llamacpp_fetch_range', hub.fetch_range)


def make_user(llamacpp_env, usecase_id, role):
    user_id = f"user-{uuid.uuid4()}"
    user = {"user_id": user_id, "email": f"{user_id}@example.com",
            "username": user_id, "role": role}
    llamacpp_env.stack.tables.user_roles.put_item(Item={
        "user_id": user_id, "usecase_id": usecase_id, "role": role})
    return user


@pytest.fixture
def seeded(llamacpp_env):
    """A fresh Use_Case and a DataScientist of it for each test."""
    usecase_id = f"uc-{uuid.uuid4()}"
    llamacpp_env.stack.tables.usecases.put_item(Item={
        "usecase_id": usecase_id,
        "name": "llama.cpp registration UC",
        "account_id": "123456789012",
    })
    return SimpleNamespace(
        usecase_id=usecase_id,
        user=make_user(llamacpp_env, usecase_id, "DataScientist"))


def body_for(seeded, **changes):
    body = {
        'usecase_id': seeded.usecase_id,
        'model_name': 'Example Model Q4',
        'model_version': '1.0',
        'huggingface_repo': REPO,
        'model_file': FIRST_SHARD,
        'mmproj_file': PROJECTOR,
    }
    body.update(changes)
    return {key: value for key, value in body.items() if value is not ABSENT}


def registration_event(user, body):
    return {
        "httpMethod": "POST",
        "resource": "/api/v1/models/llamacpp",
        "path": "/api/v1/models/llamacpp",
        "pathParameters": None,
        "queryStringParameters": None,
        "body": body if isinstance(body, (str, type(None))) else json.dumps(body),
        "requestContext": {"authorizer": {"claims": {
            "sub": user["user_id"],
            "email": user["email"],
            "cognito:username": user["username"],
            "custom:role": user["role"],
        }}},
    }


def register(llamacpp_env, user, body):
    response = llamacpp_env.model_import.handler(
        registration_event(user, body), None)
    return response["statusCode"], json.loads(response["body"])


def records_of(llamacpp_env, usecase_id):
    return llamacpp_env.training_jobs.scan(
        FilterExpression=Attr("usecase_id").eq(usecase_id)).get("Items", [])


def audit_events_of(llamacpp_env, user):
    return llamacpp_env.audit_log.scan(
        FilterExpression=Attr("user_id").eq(user["user_id"])).get("Items", [])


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


def assert_nothing_written(llamacpp_env, seeded):
    assert records_of(llamacpp_env, seeded.usecase_id) == []
    assert audit_events_of(llamacpp_env, seeded.user) == []


# --- the pure validation of a body -------------------------------------------

VALID = {
    'usecase_id': 'uc-1', 'model_name': 'Example Model Q4',
    'model_version': '1.0', 'huggingface_repo': REPO,
    'model_file': FIRST_SHARD, 'mmproj_file': PROJECTOR}


def findings_of(llamacpp_env, **changes):
    body = dict(VALID)
    body.update(changes)
    body = {key: value for key, value in body.items() if value is not ABSENT}
    return llamacpp_env.model_import.validate_llamacpp_registration(body)


def test_a_valid_body_has_no_finding(llamacpp_env):
    assert findings_of(llamacpp_env) == []
    assert findings_of(llamacpp_env, mmproj_file=ABSENT) == []


@pytest.mark.parametrize('changes', [
    {'revision': 'main'}, {'revision': 'v1.0'}, {'revision': 'c' * 40},
    {'revision': 'a' * 128}, {'revision': None},
    {'description': 'A model for reading labels.'}, {'description': None},
    {'description': ''},
    {'model_name': 'm' * 101}, {'model_name': 'Qwen4 35B (Q4_K_M)'},
    {'model_name': '  padded  '}, {'model_name': '7b'},
    {'huggingface_repo': 'a/b'}, {'huggingface_repo': 'a/' + 'b' * 198},
    {'huggingface_repo': 'Org-1.x/Model_2.5-GGUF'},
    {'model_file': 'model.gguf', 'mmproj_file': ABSENT},
    {'model_file': 'sub/dir/model.Q4_K_M.gguf'},
    {'model_file': 'model-00001-of-00002.gguf'},
    {'model_file': 'model-00001-of-00099.gguf'},
    {'model_file': 'd/' * 124 + 'm.gguf'},        # 254 characters
    {'mmproj_file': None},
    {'engine_configuration': None}, {'engine_configuration': {}},
    {'engine_configuration': {'ctx_size': 2048}},
    {'engine_configuration': {'ctx_size': 1048576}},
    {'engine_configuration': {'image_min_tokens': 64}},
    {'engine_configuration': {'image_min_tokens': 8192,
                              'image_max_tokens': 8192}},
    {'engine_configuration': {'image_max_tokens': 16384}},
    {'engine_configuration': {'image_max_tokens': None}},
    {'engine_configuration': {'cache_ram_mib': 0}},
    {'engine_configuration': {'cache_ram_mib': 65536}},
    {'engine_configuration': {'target_gpu_memory_mib': 1024}},
    {'engine_configuration': {'target_gpu_memory_mib': 1048576}},
    {'engine_configuration': {'target_gpu_memory_mib': None}},
    {'engine_configuration': dict(DEFAULTS)},
])
def test_what_a_body_may_hold(llamacpp_env, changes):
    assert findings_of(llamacpp_env, **changes) == []


@pytest.mark.parametrize('field, value, said', [
    ('usecase_id', 5, 'non-empty string'),
    ('usecase_id', '', 'non-empty string'),
    ('model_name', 5, 'non-empty string'),
    ('model_name', None, 'non-empty string'),
    ('model_name', '', 'non-empty string'),
    ('model_name', '   ', 'non-empty string'),
    ('model_name', '_model', 'start with a letter or a digit'),
    ('model_name', '.hidden', 'start with a letter or a digit'),
    ('model_name', '-model', 'start with a letter or a digit'),
    ('model_name', '(model)', 'start with a letter or a digit'),
    ('model_name', 'm' * 102, 'at most 101 characters'),
    ('model_version', 7, 'non-empty string'),
    ('model_version', None, 'non-empty string'),
    ('model_version', ' ', 'non-empty string'),
    ('description', 5, 'must be a string'),
    ('description', ['a model'], 'must be a string'),
    ('huggingface_repo', ABSENT, 'is required'),
    ('huggingface_repo', None, 'is required'),
    ('huggingface_repo', 5, 'must be a string'),
    ('huggingface_repo', 'a/' + 'b' * 199, 'at most 200 characters'),
    ('huggingface_repo', 'example/model..GGUF', 'must not contain ".."'),
    ('huggingface_repo', '../model', 'must not contain ".."'),
    ('huggingface_repo', 'model-GGUF', 'malformed'),
    ('huggingface_repo', 'a/b/c', 'malformed'),
    ('huggingface_repo', '/model', 'malformed'),
    ('huggingface_repo', 'exa mple/model', 'malformed'),
    ('huggingface_repo', 'example/model\n', 'malformed'),
    ('huggingface_repo', 'example\\model', 'malformed'),
    ('huggingface_repo', 'https://huggingface.co/example/model', 'malformed'),
    ('revision', 5, 'must be a string'),
    ('revision', '', 'malformed'),
    ('revision', 'v1..2', 'must not contain ".."'),
    ('revision', '-main', 'malformed'),
    ('revision', 'refs/pr/1', 'malformed'),
    ('revision', 'a' * 129, 'malformed'),
    ('revision', 'main\n', 'malformed'),
    ('model_file', ABSENT, 'is required'),
    ('model_file', None, 'is required'),
    ('model_file', 5, 'must be a string'),
    ('model_file', 'd/' * 125 + 'm.gguf', 'at most 255 characters'),
    ('model_file', 'model..gguf', 'must not contain ".."'),
    ('model_file', '../model.gguf', 'must not contain ".."'),
    ('model_file', 'sub/../model.gguf', 'must not contain ".."'),
    ('model_file', 'model.bin', 'must end in .gguf'),
    ('model_file', 'model.GGUF', 'must end in .gguf'),
    ('model_file', 'model.gguf\n', 'must end in .gguf'),
    ('model_file', '', 'must end in .gguf'),
    ('model_file', '/model.gguf', 'malformed'),
    ('model_file', 'sub\\model.gguf', 'malformed'),
    ('model_file', 'my model.gguf', 'malformed'),
    ('model_file', '.model.gguf', 'malformed'),
    ('model_file', 'sub//model.gguf', 'malformed'),
    ('model_file', 'model-00002-of-00003.gguf', 'first shard'),
    ('model_file', 'model-00000-of-00003.gguf', 'first shard'),
    ('model_file', 'model-00001-of-00001.gguf', '2 to 99 shards'),
    ('model_file', 'model-00001-of-00100.gguf', '2 to 99 shards'),
    ('mmproj_file', 5, 'must be a string'),
    ('mmproj_file', '', 'must end in .gguf'),
    ('mmproj_file', 'mmproj..gguf', 'must not contain ".."'),
    ('mmproj_file', 'mmproj.bin', 'must end in .gguf'),
    ('mmproj_file', '/mmproj.gguf', 'malformed'),
    ('mmproj_file', 'mmproj-00001-of-00002.gguf', 'not a shard'),
    ('mmproj_file', FIRST_SHARD, 'not a shard'),
    ('engine_configuration', [], 'must be an object'),
    ('engine_configuration', 'ctx_size=4096', 'must be an object'),
    ('engine_configuration', 5, 'must be an object'),
    ('engine_configuration', False, 'must be an object'),
])
def test_each_defect_of_a_body_gives_one_finding_on_its_field(
        llamacpp_env, field, value, said):
    findings = findings_of(llamacpp_env, **{field: value})

    assert [finding['field'] for finding in findings] == [field]
    assert set(findings[0]) == {'field', 'value', 'reason'}
    assert findings[0]['value'] == (None if value is ABSENT else value)
    assert said in findings[0]['reason']


def test_a_projector_that_is_the_model_file_is_refused(llamacpp_env):
    findings = findings_of(
        llamacpp_env, model_file='model.gguf', mmproj_file='model.gguf')

    assert [finding['field'] for finding in findings] == ['mmproj_file']
    assert 'must differ from model_file' in findings[0]['reason']


@pytest.mark.parametrize('setting, value', [
    ('ctx_size', 2047), ('ctx_size', 1048577), ('ctx_size', True),
    ('ctx_size', 4096.0), ('ctx_size', '4096'), ('ctx_size', None),
    ('ctx_size', [4096]),
    ('image_min_tokens', 63), ('image_min_tokens', 8193),
    ('image_min_tokens', None), ('image_min_tokens', False),
    ('image_max_tokens', 63), ('image_max_tokens', 16385),
    ('image_max_tokens', True), ('image_max_tokens', '2048'),
    ('cache_ram_mib', -1), ('cache_ram_mib', 65537), ('cache_ram_mib', None),
    ('cache_ram_mib', 0.5),
    # true and false are not the integers 1 and 0, which are in this range.
    ('cache_ram_mib', True), ('cache_ram_mib', False),
    ('target_gpu_memory_mib', 1023), ('target_gpu_memory_mib', 1048577),
    ('target_gpu_memory_mib', 0), ('target_gpu_memory_mib', '32768'),
    ('target_gpu_memory_mib', False),
])
def test_a_setting_outside_its_type_or_range_gives_a_finding_on_it(
        llamacpp_env, setting, value):
    findings = findings_of(llamacpp_env, engine_configuration={setting: value})

    assert findings == [{
        'field': f'engine_configuration.{setting}', 'value': value,
        'reason': findings[0]['reason']}]
    assert findings[0]['reason'].startswith(f'{setting} must be ')
    assert 'an integer from ' in findings[0]['reason']


def test_an_unknown_setting_is_refused_and_the_known_ones_are_still_checked(
        llamacpp_env):
    findings = findings_of(llamacpp_env, engine_configuration={
        'n_gpu_layers': 99, 'enable_thinking': True, 'ctx_size': 1})

    assert sorted(finding['field'] for finding in findings) == [
        'engine_configuration.ctx_size',
        'engine_configuration.enable_thinking',
        'engine_configuration.n_gpu_layers']
    unknown = [finding for finding in findings
               if 'unknown engine setting' in finding['reason']]
    assert sorted(finding['value'] for finding in unknown) == [True, 99]


def test_image_max_tokens_is_at_least_image_min_tokens(llamacpp_env):
    findings = findings_of(llamacpp_env, engine_configuration={
        'image_min_tokens': 2048, 'image_max_tokens': 1024})

    assert findings == [{
        'field': 'engine_configuration.image_max_tokens', 'value': 1024,
        'reason': 'image_max_tokens must be null or at least '
                  'image_min_tokens, which is 2048'}]
    # Against the default image_min_tokens too.
    assert [finding['field'] for finding in findings_of(
        llamacpp_env, engine_configuration={'image_max_tokens': 512})] == [
            'engine_configuration.image_max_tokens']


def test_with_a_projector_the_context_holds_an_image_and_1024_tokens_more(
        llamacpp_env):
    settings = {'ctx_size': 4096, 'image_min_tokens': 4096}

    findings = findings_of(llamacpp_env, engine_configuration=settings)
    assert findings == [{
        'field': 'engine_configuration.ctx_size', 'value': 4096,
        'reason': 'with a vision projector, ctx_size must be at least '
                  'image_min_tokens plus 1024, which is 5120'}]

    # One token less than that is refused, and that many are enough.
    assert findings_of(llamacpp_env, engine_configuration={
        'ctx_size': 5119, 'image_min_tokens': 4096}) != []
    assert findings_of(llamacpp_env, engine_configuration={
        'ctx_size': 5120, 'image_min_tokens': 4096}) == []
    # The default image_min_tokens of 1024 fits the smallest context.
    assert findings_of(
        llamacpp_env, engine_configuration={'ctx_size': 2048}) == []
    # A model without a projector has no such rule.
    assert findings_of(
        llamacpp_env, mmproj_file=ABSENT, engine_configuration=settings) == []


def test_every_defect_of_a_body_is_reported_at_once(llamacpp_env):
    findings = findings_of(
        llamacpp_env, model_name='_model', huggingface_repo='model',
        revision='a/b', model_file='model.bin', mmproj_file='p..gguf',
        engine_configuration={'ctx_size': 1, 'threads': 8})

    assert sorted(finding['field'] for finding in findings) == [
        'engine_configuration.ctx_size', 'engine_configuration.threads',
        'huggingface_repo', 'mmproj_file', 'model_file', 'model_name',
        'revision']


def test_the_validation_of_a_body_asks_nothing_of_hugging_face(
        llamacpp_env, hub):
    findings_of(llamacpp_env)
    findings_of(llamacpp_env, model_file='model.bin')

    assert hub.api_calls == []
    assert hub.range_calls == []


# --- the source on Hugging Face ----------------------------------------------


def resolve(llamacpp_env, hub, model_file=FIRST_SHARD, mmproj_file=PROJECTOR,
            revision=None, **options):
    return llamacpp_env.model_import.resolve_llamacpp_source(
        REPO, revision, model_file, mmproj_file, hf_fetch=hub.hf_fetch,
        **options)


def test_a_split_model_is_resolved_to_its_commit_and_all_its_shards(
        llamacpp_env):
    hub = repository()

    source, findings = resolve(llamacpp_env, hub)

    assert findings == []
    assert source == SPLIT_SOURCE
    # Two calls: the revision, then the one page of the listing at its
    # commit, each with 5 seconds at most.
    assert [url for url, _timeout in hub.api_calls] == [
        API + REPO + '/revision/main',
        API + REPO + '/tree/' + COMMIT + '?recursive=true']
    assert all(0 < timeout <= 5 for _url, timeout in hub.api_calls)
    # Nothing of a file is read.
    assert hub.range_calls == []


def test_a_model_of_one_file_without_a_projector(llamacpp_env):
    hub = repository()

    source, findings = resolve(
        llamacpp_env, hub, model_file=ONE_FILE, mmproj_file=None)

    assert findings == []
    assert source == ONE_FILE_SOURCE
    assert source['files'] == [{
        'role': 'model', 'path': ONE_FILE, 'size': ONE_FILE_MODEL.size,
        'sha256': 'e' * 64}]


@pytest.mark.parametrize('revision', ['v1.0', COMMIT])
def test_a_named_revision_is_asked_for_and_kept_beside_its_commit(
        llamacpp_env, revision):
    hub = repository(revisions=('main', 'v1.0'))

    source, findings = resolve(llamacpp_env, hub, revision=revision)

    assert findings == []
    assert hub.api_calls[0][0] == API + REPO + '/revision/' + revision
    assert source['requested_revision'] == revision
    assert source['revision'] == COMMIT


@pytest.mark.parametrize('status', [401, 403, 404])
@pytest.mark.parametrize('call', ['revision', 'tree'])
def test_a_repository_or_revision_that_hugging_face_does_not_show(
        llamacpp_env, call, status):
    hub = repository(revisions=('main', 'v2'))
    hub.errors[call] = urllib.error.HTTPError(
        'https://huggingface.co/', status, 'no', None, None)

    source, findings = resolve(llamacpp_env, hub, revision='v2')

    assert source is None
    assert [finding['field'] for finding in findings] == ['huggingface_repo']
    assert findings[0]['value'] == REPO
    # The answer does not say which of the two is missing: both are named.
    assert REPO in findings[0]['reason'] and 'v2' in findings[0]['reason']


def test_a_revision_that_the_repository_does_not_have(llamacpp_env):
    hub = repository()

    source, findings = resolve(llamacpp_env, hub, revision='v9')

    assert source is None
    assert [finding['field'] for finding in findings] == ['huggingface_repo']
    assert len(hub.api_calls) == 1


@pytest.mark.parametrize('info', [
    {'private': False, 'gated': False},                    # no commit id
    {'sha': 'c' * 39, 'private': False, 'gated': False},
    {'sha': 'C' * 40, 'private': False, 'gated': False},
    {'sha': 'g' * 40, 'private': False, 'gated': False},
    {'sha': 'c' * 40 + '\n', 'private': False, 'gated': False},
    {'sha': 12345, 'private': False, 'gated': False},
    ['c' * 40], 'c' * 40, None,
])
def test_an_answer_without_a_commit_id_gives_a_finding_on_the_revision(
        llamacpp_env, info):
    hub = repository()
    hub.info = info

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [finding['field'] for finding in findings] == ['revision']
    assert findings[0]['value'] == 'main'
    assert '40 hexadecimal digits' in findings[0]['reason']
    # The listing is not asked for.
    assert len(hub.api_calls) == 1


@pytest.mark.parametrize('flag, value, said', [
    ('private', True, 'is private on Hugging Face'),
    ('gated', True, 'is gated on Hugging Face'),
    ('gated', 'auto', 'is gated on Hugging Face'),
    ('gated', 'manual', 'is gated on Hugging Face'),
    ('private', None, 'did not say whether'),
    ('gated', ABSENT, 'did not say whether'),
    ('private', 0, 'did not say whether'),
])
def test_a_repository_that_is_not_public_and_open_is_refused(
        llamacpp_env, flag, value, said):
    hub = repository()
    if value is ABSENT:
        del hub.info[flag]
    else:
        hub.info[flag] = value

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [finding['field'] for finding in findings] == ['huggingface_repo']
    assert said in findings[0]['reason']
    assert len(hub.api_calls) == 1


def test_a_repository_that_is_private_and_gated_gets_a_finding_for_each(
        llamacpp_env):
    hub = repository()
    hub.info.update(private=True, gated='manual')

    _source, findings = resolve(llamacpp_env, hub)

    assert [finding['field'] for finding in findings] == [
        'huggingface_repo', 'huggingface_repo']
    assert 'is private' in findings[0]['reason']
    assert 'is gated' in findings[1]['reason']


@pytest.mark.parametrize('answer', [{'message': 'not a list'}, 'files', 7])
def test_a_listing_that_is_not_a_list_gives_a_finding_on_the_repository(
        llamacpp_env, answer):
    hub = repository()
    hub.tree_answer = answer

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [finding['field'] for finding in findings] == ['huggingface_repo']
    assert 'list of the files' in findings[0]['reason']


def test_entries_that_are_not_files_of_the_listing_are_passed_over(
        llamacpp_env):
    hub = repository()
    hub.entries[:0] = [None, 'model.gguf', 7, {'size': 5}, {'path': 5},
                       {'type': 'directory', 'oid': 'f' * 40, 'size': 0,
                        'path': 'one'}]

    source, findings = resolve(llamacpp_env, hub)

    assert findings == []
    assert source == SPLIT_SOURCE


@pytest.mark.parametrize('page_size', [1, 2, 3, 5])
def test_a_listing_that_comes_in_pages_is_followed_to_its_end(
        llamacpp_env, page_size):
    hub = repository(page_size=page_size)
    pages = -(-len(hub.entries) // page_size)

    source, findings = resolve(llamacpp_env, hub)

    assert findings == []
    assert source == SPLIT_SOURCE
    first = API + REPO + '/tree/' + COMMIT + '?recursive=true'
    assert hub.tree_calls() == [first] + [
        f'{first}&cursor={page * page_size}' for page in range(1, pages)]


def test_a_listing_of_ten_pages_is_complete(llamacpp_env):
    hub = repository(page_size=1)
    for index in range(10 - len(hub.entries)):
        hub.add(f'notes-{index}.txt', size=10, lfs=False)

    source, findings = resolve(llamacpp_env, hub)

    assert findings == []
    assert source == SPLIT_SOURCE
    assert len(hub.tree_calls()) == 10


def test_a_listing_that_is_still_incomplete_after_ten_pages(llamacpp_env):
    # Every file of the model is on the first pages, and one page more
    # than is read follows.
    hub = repository(page_size=1)
    for index in range(11 - len(hub.entries)):
        hub.add(f'notes-{index}.txt', size=10, lfs=False)

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [finding['field'] for finding in findings] == ['huggingface_repo']
    assert 'still incomplete after 10 pages' in findings[0]['reason']
    assert len(hub.tree_calls()) == 10


def test_an_incomplete_listing_gives_no_finding_on_a_file(llamacpp_env):
    # The projector is not listed in the pages that are read: it cannot
    # be told from a file that does not exist, so no finding names it.
    hub = FakeHuggingFace(REPO, COMMIT, page_size=1)
    for (path, model_file), digest in zip(SHARDS.items(), SHARD_DIGESTS):
        hub.add(path, model_file, sha256=digest)
    for index in range(8):
        hub.add(f'notes-{index}.txt', size=10, lfs=False)
    hub.add(PROJECTOR, size=PROJECTOR_SIZE, sha256='d' * 64)

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [finding['field'] for finding in findings] == ['huggingface_repo']
    assert len(hub.tree_calls()) == 10


@pytest.mark.parametrize('elsewhere', [
    'https://example.com/api/models/example/model-GGUF/tree/x?recursive=true',
    'http://huggingface.co/api/models/example/model-GGUF/tree/x?recursive=true',
    'https://huggingface.co/api/datasets/example/model-GGUF/tree/x?a=b',
    'https://huggingface.co.example.com/api/models/x?a=b',
    '/api/models/example/model-GGUF/tree/x?recursive=true',
])
def test_a_next_page_that_is_not_under_the_models_api_is_not_followed(
        llamacpp_env, elsewhere):
    hub = repository(page_size=2)
    hub.next_page_base = elsewhere

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [finding['field'] for finding in findings] == ['huggingface_repo']
    # Only the first page was asked for, and nothing elsewhere.
    assert hub.tree_calls() == [
        API + REPO + '/tree/' + COMMIT + '?recursive=true']


def test_a_missing_shard_is_named(llamacpp_env):
    hub = repository()
    hub.entries.remove(entry_of(hub, SECOND_SHARD))

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert findings == [{
        'field': 'model_file', 'value': SECOND_SHARD,
        'reason': findings[0]['reason']}]
    assert f'the shard {SECOND_SHARD} of the split model is not in {REPO}' \
        in findings[0]['reason']


def test_every_missing_file_is_named(llamacpp_env):
    hub = repository()
    for path in (FIRST_SHARD, THIRD_SHARD, PROJECTOR):
        hub.entries.remove(entry_of(hub, path))

    _source, findings = resolve(llamacpp_env, hub)

    assert [(finding['field'], finding['value']) for finding in findings] == [
        ('model_file', FIRST_SHARD), ('model_file', THIRD_SHARD),
        ('mmproj_file', PROJECTOR)]


def test_a_file_is_taken_only_under_exactly_its_path(llamacpp_env):
    hub = repository()
    hub.add('Model.gguf', size=10)
    hub.add('sub/model.gguf', size=10)
    hub.add('model.gguf.part', size=10)

    source, findings = resolve(
        llamacpp_env, hub, model_file='model.gguf', mmproj_file=None)

    assert source is None
    assert [(finding['field'], finding['value']) for finding in findings] == [
        ('model_file', 'model.gguf')]
    assert f'model.gguf is not in {REPO}' in findings[0]['reason']


def test_the_first_entry_of_a_path_is_the_one_taken(llamacpp_env):
    hub = repository()
    hub.add(PROJECTOR, size=PROJECTOR_SIZE + 1, sha256='f' * 64)
    hub.add(FIRST_SHARD, size=0, lfs=False)

    source, findings = resolve(llamacpp_env, hub)

    assert findings == []
    assert source == SPLIT_SOURCE


def test_a_file_without_a_published_sha256_is_named(llamacpp_env):
    hub = repository()
    del entry_of(hub, THIRD_SHARD)['lfs']

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [(finding['field'], finding['value']) for finding in findings] == [
        ('model_file', THIRD_SHARD)]
    assert f'no SHA-256 for {THIRD_SHARD}' in findings[0]['reason']


@pytest.mark.parametrize('lfs', [
    {'oid': 'a' * 63}, {'oid': 'a' * 65}, {'oid': 'A' * 64},
    {'oid': 'g' * 64}, {'oid': 'a' * 64 + '\n'}, {'oid': 64}, {'oid': None},
    {}, 'a' * 64, None,
])
def test_a_digest_that_is_not_64_hexadecimal_digits_is_not_used(
        llamacpp_env, lfs):
    hub = repository()
    entry_of(hub, PROJECTOR)['lfs'] = lfs

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [(finding['field'], finding['value']) for finding in findings] == [
        ('mmproj_file', PROJECTOR)]
    assert 'no SHA-256' in findings[0]['reason']


@pytest.mark.parametrize('size', [
    0, -1, True, 1.5, 4321.0, '4321', None, 2 ** 50 + 1, 10 ** 40])
def test_a_size_that_is_not_a_usable_number_of_bytes_is_not_used(
        llamacpp_env, size):
    hub = repository()
    entry_of(hub, PROJECTOR)['size'] = size

    source, findings = resolve(llamacpp_env, hub)

    assert source is None
    assert [(finding['field'], finding['value']) for finding in findings] == [
        ('mmproj_file', PROJECTOR)]
    assert 'no usable size' in findings[0]['reason']


def test_the_largest_size_a_device_accepts_is_used(llamacpp_env):
    hub = repository()
    entry_of(hub, PROJECTOR)['size'] = 2 ** 50

    source, findings = resolve(llamacpp_env, hub)

    assert findings == []
    assert source['files'][-1]['size'] == 2 ** 50


# --- when Hugging Face cannot be asked ---------------------------------------

UNAVAILABLE = [
    urllib.error.URLError('no route to host'),
    socket.timeout('timed out'),
    TimeoutError('timed out'),
    ConnectionResetError('reset'),
    urllib.error.HTTPError('https://huggingface.co/', 500, 'no', None, None),
    urllib.error.HTTPError('https://huggingface.co/', 429, 'no', None, None),
    urllib.error.HTTPError('https://huggingface.co/', 302, 'no', None, None),
    ValueError('the answer is not JSON'),
]


@pytest.mark.parametrize('error', UNAVAILABLE, ids=lambda error: repr(error))
@pytest.mark.parametrize('call', ['revision', 'tree'])
def test_everything_that_is_no_answer_makes_hugging_face_unavailable(
        llamacpp_env, call, error):
    hub = repository()
    hub.errors[call] = error

    with pytest.raises(llamacpp_env.model_import.LlamaCppSourceUnavailable):
        resolve(llamacpp_env, hub)


def test_a_fetch_that_answers_with_something_else_is_no_answer(llamacpp_env):
    with pytest.raises(llamacpp_env.model_import.LlamaCppSourceUnavailable):
        llamacpp_env.model_import.resolve_llamacpp_source(
            REPO, None, FIRST_SHARD, PROJECTOR,
            hf_fetch=lambda url, timeout: {'sha': COMMIT})


def test_a_budget_that_is_used_up_asks_nothing(llamacpp_env):
    hub = repository()

    with pytest.raises(llamacpp_env.model_import.LlamaCppSourceUnavailable):
        resolve(llamacpp_env, hub, budget_seconds=0)

    assert hub.api_calls == []


class Clock:
    """``time`` for model_import, with a ``monotonic`` that a test moves."""

    def __init__(self, real):
        self._real = real
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_each_call_gets_five_seconds_and_what_is_left_of_ten(
        llamacpp_env, monkeypatch):
    clock = Clock(llamacpp_env.model_import.time)
    monkeypatch.setattr(llamacpp_env.model_import, 'time', clock)
    hub = repository(page_size=1)

    def slow_fetch(url, timeout):
        answer = hub.hf_fetch(url, timeout)
        clock.now += 4
        return answer

    with pytest.raises(
            llamacpp_env.model_import.LlamaCppSourceUnavailable) as raised:
        llamacpp_env.model_import.resolve_llamacpp_source(
            REPO, None, FIRST_SHARD, PROJECTOR, hf_fetch=slow_fetch)

    # At 0, 4 and 8 seconds a call is made, with 5, 5 and 2 seconds. At 12
    # seconds the budget of 10 is used up and nothing more is asked.
    assert [timeout for _url, timeout in hub.api_calls] == [5, 5, 2]
    assert 'did not answer in the time' in str(raised.value)


# --- the header of a listing page --------------------------------------------

NEXT = API + REPO + '/tree/' + COMMIT + '?recursive=true&cursor=abc'


def message(*links):
    headers = email.message.Message()
    for link in links:
        headers['Link'] = link
    return headers


@pytest.mark.parametrize('headers, expected', [
    ({}, None),
    (None, None),
    ('Link', None),
    ({'Content-Type': 'application/json'}, None),
    ({'Link': f'<{NEXT}>; rel="next"'}, NEXT),
    ({'link': f'<{NEXT}>; rel="next"'}, NEXT),
    ({'Link': f'<{NEXT}>; rel=next'}, NEXT),
    ({'Link': f'<{NEXT}>;rel="next"; title="more"'}, NEXT),
    ({'Link': f'<{NEXT}>; rel="next last"'}, NEXT),
    ({'Link': f'<https://huggingface.co/api/models/x>; rel="prev", '
              f'<{NEXT}>; rel="next"'}, NEXT),
    ({'Link': f'<{NEXT}>; rel="prev"'}, None),
    ({'Link': f'<{NEXT}>'}, None),
    ({'Link': f'{NEXT}; rel="next"'}, None),
    ({'Link': 'rel="next"'}, None),
    (message(f'<{NEXT}>; rel="next"'), NEXT),
    (message('<https://huggingface.co/api/models/x>; rel="first"',
             f'<{NEXT}>; rel="next"'), NEXT),
    (message(), None),
])
def test_the_next_page_is_the_rel_next_url_of_the_link_header(
        llamacpp_env, headers, expected):
    assert llamacpp_env.model_import._llamacpp_next_page(headers) == expected


# --- the registration route --------------------------------------------------


def test_a_registration_stores_the_record_of_a_llamacpp_model(
        llamacpp_env, seeded, hub):
    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, model_name='  Example Model Q4  ', model_version=' 1.0 ',
        description='Reads labels.'))

    assert status == 201, answer
    (record,) = records_of(llamacpp_env, seeded.usecase_id)
    assert set(record) == RECORD_FIELDS
    assert record['training_id'] == answer['training_id']
    assert record['usecase_id'] == seeded.usecase_id
    assert record['model_name'] == 'Example Model Q4'
    assert record['model_version'] == '1.0'
    assert record['description'] == 'Reads labels.'
    assert record['model_type'] == 'llamacpp'
    assert record['source'] == 'llamacpp'
    assert record['status'] == 'Completed'
    assert record['publish_eligible'] is True
    assert record['created_by'] == seeded.user['email']
    assert record['created_at'] == record['updated_at'] > 0
    # The source with the commit, every shard in order and the projector,
    # each with its size and its SHA-256 as Hugging Face publishes them.
    assert native(record['model_source']) == SPLIT_SOURCE
    # The complete configuration, with the default of each omitted setting.
    assert native(record['engine_configuration']) == DEFAULTS
    # The summary of the headers of the three shards.
    assert native(record['gguf_summary']) == SPLIT_SUMMARY


def test_the_answer_holds_the_resolved_source_and_the_fit_check(
        llamacpp_env, seeded, hub):
    status, answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 201, answer
    assert set(answer) == {
        'training_id', 'publish_eligible', 'model_source', 'fit_check'}
    assert answer['publish_eligible'] is True
    assert answer['model_source'] == SPLIT_SOURCE
    fit_check = answer['fit_check']
    assert set(fit_check) == {'status', 'estimate', 'findings', 'message'}
    # No target GPU memory: unverified, with the requirement.
    assert fit_check['status'] == 'unverified'
    assert fit_check['findings'] == []
    assert fit_check['estimate']['total_bytes'] == SPLIT_REQUIRED_BYTES
    assert fit_check['estimate']['method'] == 'gguf-headers'
    for path in SHARDS:
        assert path in fit_check['estimate']['detail']
    assert 'target_gpu_memory_mib is not set' in fit_check['message']
    # The headers of the model files were read, and the projector's was not.
    assert sorted({url for url, _start, _end in hub.range_calls}) == sorted(
        hub.resolve_url(path) for path in SHARDS)


@pytest.mark.parametrize('target, fit_status, fits', [
    (32768, 'passed', True), (1024, 'warnings', False)])
def test_a_target_gpu_memory_gives_a_finding_and_never_blocks(
        llamacpp_env, seeded, hub, target, fit_status, fits):
    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, engine_configuration={'target_gpu_memory_mib': target}))

    assert status == 201, answer
    assert answer['fit_check']['status'] == fit_status
    (finding,) = answer['fit_check']['findings']
    assert finding['arch'] == 'x86_64_nvidia'
    assert finding['fits'] is fits
    assert finding['required_bytes'] == SPLIT_REQUIRED_BYTES
    (record,) = records_of(llamacpp_env, seeded.usecase_id)
    assert native(record['engine_configuration']) == dict(
        DEFAULTS, target_gpu_memory_mib=target)


def test_supplied_settings_are_kept_and_the_others_get_their_defaults(
        llamacpp_env, seeded, hub):
    supplied = {'ctx_size': 65536, 'image_max_tokens': 4096,
                'cache_ram_mib': 0}

    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, engine_configuration=supplied))

    assert status == 201, answer
    (record,) = records_of(llamacpp_env, seeded.usecase_id)
    assert native(record['engine_configuration']) == dict(DEFAULTS, **supplied)


def test_a_model_of_one_file_is_registered_at_a_named_revision(
        llamacpp_env, seeded, monkeypatch):
    hub = repository(revisions=('main', 'v1.0'))
    use(monkeypatch, llamacpp_env, hub)

    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, model_file=ONE_FILE, mmproj_file=ABSENT, revision='v1.0'))

    assert status == 201, answer
    (record,) = records_of(llamacpp_env, seeded.usecase_id)
    assert native(record['model_source']) == dict(
        ONE_FILE_SOURCE, requested_revision='v1.0')
    # An architecture without a measured value: the bound of its metadata,
    # 32 blocks * 8 heads * (128 + 128) * 2 bytes for each token. And no
    # projector, so no term for one.
    assert native(record['gguf_summary']) == ONE_FILE_SUMMARY
    assert ONE_FILE_SUMMARY['kv_bytes_per_token'] == 32 * 8 * (128 + 128) * 2
    assert 'mmproj_bytes' not in ONE_FILE_SUMMARY
    assert record['description'] == ''


def test_a_summary_that_cannot_be_read_never_fails_the_registration(
        llamacpp_env, seeded, hub, monkeypatch):
    def unreadable(url, start, end):
        raise urllib.error.URLError('no route to host')

    monkeypatch.setattr(
        llamacpp_env.model_import, 'llamacpp_fetch_range', unreadable)

    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, engine_configuration={'target_gpu_memory_mib': 32768}))

    assert status == 201, answer
    assert answer['fit_check']['status'] == 'unverified'
    assert answer['fit_check']['findings'] == []
    assert answer['fit_check']['estimate']['total_bytes'] is None
    assert 'saving the engine configuration reads them again' in \
        answer['fit_check']['message']
    # The record is written without a summary, with everything else.
    (record,) = records_of(llamacpp_env, seeded.usecase_id)
    assert set(record) == RECORD_FIELDS - {'gguf_summary'}
    assert native(record['model_source']) == SPLIT_SOURCE


def test_the_summary_is_read_with_a_deadline_of_twelve_seconds(
        llamacpp_env, seeded, hub, monkeypatch):
    seen = {}
    read = llamacpp_env.model_import.llamacpp_fit_check.read_gguf_summary

    def read_gguf_summary(model_source, fetch_range=None, deadline=None):
        seen.update(
            fetch_range=fetch_range,
            seconds=deadline - llamacpp_env.model_import.time.monotonic())
        return read(model_source, fetch_range=fetch_range, deadline=deadline)

    monkeypatch.setattr(
        llamacpp_env.model_import.llamacpp_fit_check, 'read_gguf_summary',
        read_gguf_summary)

    status, answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 201, answer
    assert 11 < seen['seconds'] <= 12
    assert seen['fetch_range'] == hub.fetch_range


@pytest.mark.parametrize('changes, fields', [
    ({'model_name': '_model'}, ['model_name']),
    ({'model_version': ''}, ['model_version']),
    ({'huggingface_repo': 'example/model..GGUF'}, ['huggingface_repo']),
    ({'huggingface_repo': ABSENT}, ['huggingface_repo']),
    ({'revision': 'v1..2'}, ['revision']),
    ({'model_file': '../model.gguf'}, ['model_file']),
    ({'model_file': 'model.bin'}, ['model_file']),
    ({'model_file': ABSENT}, ['model_file']),
    ({'model_file': SECOND_SHARD}, ['model_file']),
    ({'mmproj_file': 'sub/../p.gguf'}, ['mmproj_file']),
    ({'description': 5}, ['description']),
    ({'engine_configuration': {'ctx_size': 1}},
     ['engine_configuration.ctx_size']),
    ({'engine_configuration': {'threads': 8}},
     ['engine_configuration.threads']),
    ({'engine_configuration': {'ctx_size': 4096, 'image_min_tokens': 4096}},
     ['engine_configuration.ctx_size']),
    ({'model_name': '_model', 'model_file': 'model.bin'},
     ['model_name', 'model_file']),
])
def test_a_finding_of_the_body_writes_nothing_and_asks_nothing(
        llamacpp_env, seeded, hub, changes, fields):
    status, answer = register(
        llamacpp_env, seeded.user, body_for(seeded, **changes))

    assert status == 400, answer
    assert answer['error'] == 'llama.cpp model registration validation failed'
    assert [finding['field'] for finding in answer['findings']] == fields
    assert hub.api_calls == []
    assert hub.range_calls == []
    assert_nothing_written(llamacpp_env, seeded)


def not_there(hub):
    hub.repo = 'example/another-GGUF'


def private(hub):
    hub.info['private'] = True


def gated(hub):
    hub.info['gated'] = 'auto'


def no_commit(hub):
    hub.info['sha'] = 'main'


def no_shard(hub):
    hub.entries.remove(entry_of(hub, THIRD_SHARD))


def no_projector(hub):
    hub.entries.remove(entry_of(hub, PROJECTOR))


def no_digest(hub):
    del entry_of(hub, FIRST_SHARD)['lfs']


def no_size(hub):
    entry_of(hub, PROJECTOR)['size'] = 0


def endless(hub):
    hub.endless = True


@pytest.mark.parametrize('change, fields', [
    (not_there, ['huggingface_repo']),
    (private, ['huggingface_repo']),
    (gated, ['huggingface_repo']),
    (no_commit, ['revision']),
    (no_shard, ['model_file']),
    (no_projector, ['mmproj_file']),
    (no_digest, ['model_file']),
    (no_size, ['mmproj_file']),
    (endless, ['huggingface_repo']),
], ids=lambda value: getattr(value, '__name__', None))
def test_a_finding_of_hugging_face_writes_nothing(
        llamacpp_env, seeded, hub, change, fields):
    change(hub)

    status, answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 400, answer
    assert answer['error'] == 'llama.cpp model registration validation failed'
    assert [finding['field'] for finding in answer['findings']] == fields
    # No header is read for a model that is not registered.
    assert hub.range_calls == []
    assert_nothing_written(llamacpp_env, seeded)


def test_a_listing_in_pages_is_followed_by_a_registration(
        llamacpp_env, seeded, monkeypatch):
    hub = repository(page_size=2)
    use(monkeypatch, llamacpp_env, hub)

    status, answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 201, answer
    assert answer['model_source'] == SPLIT_SOURCE
    assert len(hub.tree_calls()) == 3


def test_a_listing_that_stays_incomplete_registers_nothing(
        llamacpp_env, seeded, monkeypatch):
    hub = repository(page_size=1)
    for index in range(20):
        hub.add(f'notes-{index}.txt', size=10, lfs=False)
    use(monkeypatch, llamacpp_env, hub)

    status, answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 400, answer
    assert [finding['field'] for finding in answer['findings']] == [
        'huggingface_repo']
    assert 'still incomplete after 10 pages' in \
        answer['findings'][0]['reason']
    assert len(hub.tree_calls()) == 10
    assert_nothing_written(llamacpp_env, seeded)


@pytest.mark.parametrize('error', UNAVAILABLE, ids=lambda error: repr(error))
@pytest.mark.parametrize('call', ['revision', 'tree'])
def test_hugging_face_unavailable_gives_503_and_writes_nothing(
        llamacpp_env, seeded, hub, call, error):
    hub.errors[call] = error
    records_before = llamacpp_env.training_jobs.scan()['Count']
    events_before = llamacpp_env.audit_log.scan()['Count']

    status, answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 503, answer
    assert set(answer) == {'error'}
    assert 'No model was registered' in answer['error']
    # The table and the audit log hold nothing new.
    assert llamacpp_env.training_jobs.scan()['Count'] == records_before
    assert llamacpp_env.audit_log.scan()['Count'] == events_before
    assert_nothing_written(llamacpp_env, seeded)
    assert hub.range_calls == []


def test_a_context_above_the_trained_context_names_both_values(
        llamacpp_env, seeded, hub):
    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, model_file=ONE_FILE, mmproj_file=ABSENT,
        engine_configuration={'ctx_size': 131073}))

    assert status == 400, answer
    assert answer['error'] == 'llama.cpp model registration validation failed'
    assert answer['findings'] == [{
        'field': 'engine_configuration.ctx_size', 'value': 131073,
        'reason': "ctx_size 131073 is more than the model's trained "
                  "context of 131072 tokens"}]
    assert_nothing_written(llamacpp_env, seeded)


def test_a_context_of_the_trained_context_is_registered(
        llamacpp_env, seeded, hub):
    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, model_file=ONE_FILE, mmproj_file=ABSENT,
        engine_configuration={'ctx_size': 131072}))

    assert status == 201, answer


def test_a_context_is_not_held_to_a_trained_context_that_was_not_read(
        llamacpp_env, seeded, hub, monkeypatch):
    def unreadable(url, start, end):
        raise urllib.error.URLError('no route to host')

    monkeypatch.setattr(
        llamacpp_env.model_import, 'llamacpp_fetch_range', unreadable)

    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, model_file=ONE_FILE, mmproj_file=ABSENT,
        engine_configuration={'ctx_size': 131073}))

    assert status == 201, answer
    assert answer['fit_check']['status'] == 'unverified'


# A key that names a credential: one of these words as a whole part of the
# key (``image_min_tokens`` is a setting, ``hf_token`` would be a credential).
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


def test_the_audit_event_holds_the_source_and_the_configuration(
        llamacpp_env, seeded, hub):
    supplied = {'ctx_size': 65536, 'target_gpu_memory_mib': 32768}

    status, answer = register(llamacpp_env, seeded.user, body_for(
        seeded, engine_configuration=supplied))

    assert status == 201, answer
    (event,) = audit_events_of(llamacpp_env, seeded.user)
    assert event['action'] == 'register_llamacpp_model'
    assert event['resource_type'] == 'training_job'
    assert event['resource_id'] == answer['training_id']
    assert event['result'] == 'success'
    details = native(event['details'])
    assert set(details) == {
        'model_name', 'model_version', 'model_source', 'engine_configuration'}
    assert details['model_name'] == 'Example Model Q4'
    assert details['model_version'] == '1.0'
    assert details['model_source'] == SPLIT_SOURCE
    assert details['engine_configuration'] == dict(DEFAULTS, **supplied)
    # No key of the event is named like a credential.
    for key in keys_of(event):
        assert CREDENTIAL_KEY.search(key.lower()) is None, key
    assert CREDENTIAL_KEY.search('hf_token')
    assert CREDENTIAL_KEY.search('authorization')


def test_no_credential_is_sent_to_hugging_face(llamacpp_env, seeded, hub):
    status, _answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 201
    # The fetch is given a URL and a time, and nothing to sign in with.
    for url, _timeout in hub.api_calls:
        assert url.startswith(API + REPO + '/')
        assert '@' not in url and 'token' not in url.lower()


@pytest.mark.parametrize('role', ['Viewer', 'Operator'])
def test_a_role_below_data_scientist_is_refused_before_anything_is_asked(
        llamacpp_env, seeded, hub, role):
    user = make_user(llamacpp_env, seeded.usecase_id, role)

    status, answer = register(llamacpp_env, user, body_for(seeded))

    assert status == 403, answer
    assert answer == {'error': 'Insufficient permissions'}
    assert hub.api_calls == []
    assert records_of(llamacpp_env, seeded.usecase_id) == []
    assert audit_events_of(llamacpp_env, user) == []


@pytest.mark.parametrize('role', ['DataScientist', 'UseCaseAdmin'])
def test_the_role_of_a_vllm_registration_registers(
        llamacpp_env, seeded, hub, role):
    user = make_user(llamacpp_env, seeded.usecase_id, role)

    status, answer = register(llamacpp_env, user, body_for(seeded))

    assert status == 201, answer
    (record,) = records_of(llamacpp_env, seeded.usecase_id)
    assert record['created_by'] == user['email']


def test_the_role_is_checked_before_the_body_is_validated(
        llamacpp_env, seeded, hub):
    user = make_user(llamacpp_env, seeded.usecase_id, 'Viewer')

    status, answer = register(
        llamacpp_env, user, body_for(seeded, model_file='model.bin'))

    assert status == 403, answer
    assert 'findings' not in answer


@pytest.mark.parametrize('missing', [
    'usecase_id', 'model_name', 'model_version'])
def test_a_required_field_that_is_missing_gives_400_with_its_name(
        llamacpp_env, seeded, hub, missing):
    status, answer = register(
        llamacpp_env, seeded.user, body_for(seeded, **{missing: ABSENT}))

    assert status == 400, answer
    assert answer == {'error': f'Missing required fields: {missing}'}
    assert hub.api_calls == []
    assert_nothing_written(llamacpp_env, seeded)


@pytest.mark.parametrize('body', [
    '[]', '"a body"', '5', 'null', 'true', '{not json', ''])
def test_a_body_that_is_not_a_json_object_gives_400(
        llamacpp_env, seeded, hub, body):
    status, answer = register(llamacpp_env, seeded.user, body)

    assert status == 400, answer
    assert set(answer) == {'error'}
    assert hub.api_calls == []
    assert_nothing_written(llamacpp_env, seeded)


def test_a_use_case_that_does_not_exist_registers_nothing(
        llamacpp_env, seeded, hub):
    # A portal administrator passes the role check of every use case.
    admin = make_user(llamacpp_env, 'global', 'PortalAdmin')
    usecase_id = f"uc-{uuid.uuid4()}"

    status, answer = register(
        llamacpp_env, admin, body_for(seeded, usecase_id=usecase_id))

    assert status == 400, answer
    assert answer == {'error': f'Use case {usecase_id} not found'}
    assert hub.api_calls == []
    assert records_of(llamacpp_env, usecase_id) == []
    assert audit_events_of(llamacpp_env, admin) == []


def test_a_registration_goes_through_the_two_attributes_and_no_other_way(
        llamacpp_env, seeded, hub, monkeypatch):
    def urlopen(*args, **kwargs):
        raise AssertionError('urllib.request.urlopen was called')

    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)

    status, answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 201, answer
    assert len(hub.api_calls) == 2
    assert len(hub.range_calls) == 3


# --- the routes of the handler -----------------------------------------------


@pytest.mark.parametrize('method, path, function', [
    ('POST', '/api/v1/models/llamacpp', 'register_llamacpp_model'),
    ('GET', '/api/v1/models/llamacpp/engine-spec',
     'get_llamacpp_engine_spec'),
    ('PUT', '/api/v1/models/llamacpp/abc-123/engine-configuration',
     'update_llamacpp_engine_configuration'),
    ('PUT', '/api/v1/models/llamacpp/abc-123/engine-configuration/',
     'update_llamacpp_engine_configuration'),
    # The vLLM routes go where they went.
    ('POST', '/api/v1/models/vllm', 'register_vllm_model'),
    ('GET', '/api/v1/models/vllm/engine-spec', 'get_vllm_engine_spec'),
    ('PUT', '/api/v1/models/vllm/abc-123/engine-configuration',
     'update_vllm_engine_configuration'),
    ('PUT', '/api/v1/models/vllm/llamacpp/engine-configuration',
     'update_vllm_engine_configuration'),
    ('PUT', '/api/v1/models/llamacpp/vllm/engine-configuration',
     'update_llamacpp_engine_configuration'),
    ('POST', '/api/v1/models/validate', 'validate_model'),
    ('POST', '/api/v1/models/import', 'import_model'),
    ('GET', '/api/v1/models/format-spec', 'get_model_format_spec'),
])
def test_each_route_reaches_its_function(
        llamacpp_env, monkeypatch, method, path, function):
    routed = ['register_llamacpp_model', 'get_llamacpp_engine_spec',
              'update_llamacpp_engine_configuration', 'register_vllm_model',
              'get_vllm_engine_spec', 'update_vllm_engine_configuration',
              'validate_model', 'import_model', 'get_model_format_spec']
    for name in routed:
        monkeypatch.setattr(
            llamacpp_env.model_import, name,
            lambda event, context, name=name: name)

    assert llamacpp_env.model_import.handler(
        {'httpMethod': method, 'path': path}, None) == function


@pytest.mark.parametrize('method, path', [
    ('GET', '/api/v1/models/llamacpp'),
    ('DELETE', '/api/v1/models/llamacpp/abc-123/engine-configuration'),
    ('PUT', '/api/v1/models/llamacpp/engine-configuration'),
    ('PUT', '/api/v1/models/llamacpp/a/b/engine-configuration'),
])
def test_another_method_or_path_is_not_found(llamacpp_env, method, path):
    response = llamacpp_env.model_import.handler(
        {'httpMethod': method, 'path': path}, None)

    assert response['statusCode'] == 404


# --- the default fetch of the Hugging Face API -------------------------------


class Response:
    def __init__(self, body, headers=None):
        self.body = body
        self.headers = headers if headers is not None else {}
        self.read_amounts = []

    def read(self, amount=None):
        self.read_amounts.append(amount)
        return self.body if amount is None else self.body[:amount]

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return False


class Opener:
    def __init__(self, response):
        self.response = response
        self.opened = []

    def open(self, request, timeout=None):
        self.opened.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.fixture
def default_fetch(llamacpp_env, monkeypatch):
    """The fetch that a deployed Portal uses, with a stand-in for the
    opener it sends its request with."""
    state = SimpleNamespace(handlers=[], opener=None)

    def build_opener(*handlers):
        state.handlers.extend(handlers)
        return state.opener

    monkeypatch.setattr(urllib.request, 'build_opener', build_opener)

    def fetch(response, url=API + REPO + '/revision/main', timeout=3.5):
        state.opener = Opener(response)
        return llamacpp_env.model_import.llamacpp_hf_fetch(url, timeout)

    state.fetch = fetch
    return state


def test_the_default_fetch_gets_a_url_of_the_api_and_decodes_its_json(
        llamacpp_env, default_fetch):
    response = Response(
        json.dumps({'sha': COMMIT, 'private': False}).encode('utf-8'),
        headers={'Link': f'<{NEXT}>; rel="next"'})

    answer, headers = default_fetch.fetch(response)

    assert answer == {'sha': COMMIT, 'private': False}
    assert headers is response.headers
    ((request, timeout),) = default_fetch.opener.opened
    assert request.full_url == API + REPO + '/revision/main'
    assert request.get_method() == 'GET'
    assert timeout == 3.5
    # JSON is asked for, and nothing to sign in with is sent.
    assert request.header_items() == [('Accept', 'application/json')]
    # A redirect is followed by the handler that stays in the API.
    assert default_fetch.handlers == [
        llamacpp_env.model_import._HuggingFaceApiRedirectHandler]


@pytest.mark.parametrize('url', [
    'http://huggingface.co/api/models/example/model-GGUF/revision/main',
    'https://huggingface.co/example/model-GGUF/resolve/main/model.gguf',
    'https://example.com/api/models/example/model-GGUF/revision/main',
    'https://huggingface.co.example.com/api/models/example/model-GGUF',
    'file:///etc/hostname', 'example/model-GGUF'])
def test_the_default_fetch_gets_nothing_outside_the_models_api(
        default_fetch, url):
    with pytest.raises(ValueError):
        default_fetch.fetch(Response(b'{}'), url=url)

    assert default_fetch.opener.opened == []


def test_the_default_fetch_reads_no_more_than_its_limit(
        llamacpp_env, default_fetch, monkeypatch):
    monkeypatch.setattr(
        llamacpp_env.model_import, 'LLAMACPP_HF_MAX_ANSWER_BYTES', 10)
    exact = Response(b'[1, 2, 3 ]')

    assert default_fetch.fetch(exact) == ([1, 2, 3], {})
    assert exact.read_amounts == [11]

    with pytest.raises(ValueError):
        default_fetch.fetch(Response(b'[1, 2, 3, 4]'))


@pytest.mark.parametrize('body', [b'<html>busy</html>', b'', b'\xff\xfe'])
def test_the_default_fetch_raises_for_an_answer_that_is_not_json(
        default_fetch, body):
    with pytest.raises(ValueError):
        default_fetch.fetch(Response(body))


def test_the_default_fetch_lets_an_error_status_through(default_fetch):
    error = urllib.error.HTTPError(
        API + REPO + '/revision/main', 404, 'Not Found', None, None)

    with pytest.raises(urllib.error.HTTPError) as raised:
        default_fetch.fetch(error)

    assert raised.value is error


def test_a_redirect_is_followed_only_within_the_models_api(llamacpp_env):
    handler = llamacpp_env.model_import._HuggingFaceApiRedirectHandler()
    request = urllib.request.Request(
        API + 'example/old-name/revision/main',
        headers={'Accept': 'application/json'})

    followed = handler.redirect_request(
        request, None, 307, 'Temporary Redirect', {},
        API + 'example/new-name/revision/main')
    assert followed.full_url == API + 'example/new-name/revision/main'

    for target in ('https://huggingface.co/login',
                   'http://huggingface.co/api/models/example/new-name',
                   'https://example.com/api/models/example/new-name',
                   'file:///etc/hostname'):
        with pytest.raises(urllib.error.HTTPError):
            handler.redirect_request(
                request, None, 307, 'Temporary Redirect', {}, target)


def test_the_headers_are_read_through_the_fetch_of_the_fit_check_module(
        llamacpp_env):
    module = llamacpp_env.model_import

    assert module.llamacpp_fetch_range \
        is module.llamacpp_fit_check.default_fetch_range


def test_a_registration_without_a_replaced_fetch_reaches_nothing(
        llamacpp_env, seeded):
    # The two attributes are the module's own here. The closed network
    # stands for a Hugging Face that cannot be reached.
    status, answer = register(llamacpp_env, seeded.user, body_for(seeded))

    assert status == 503, answer
    assert_nothing_written(llamacpp_env, seeded)
