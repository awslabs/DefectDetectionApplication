"""Property test for the registration of a llama.cpp model
(llamacpp-engine-support).

**Feature: llamacpp-engine-support, Property 11: Registration validation and
atomicity**

*For any* registration body and any Hugging Face answer, the handler writes a
record exactly when there are no findings; a written record holds a 40-hex
commit, every shard of a split model, and a size and digest for each file;
and the stored configuration holds every setting. No record is written for a
``model_name`` whose safe name does not match ``^[a-z0-9][a-z0-9-]{0,100}$``,
for a repository ID or file name that contains ``..``, or for a file listing
that is still incomplete after the page limit.

**Validates: Requirements 10.2, 10.3, 10.4, 10.5, 10.6, 10.13, 17.4**

Generators: a model in a repository of a made-up Hugging Face (one file or a
split model of two to five shards, with or without a projector, among other
files, listed in any order and in pages of any size) with the body that
registers it, and defects that are put into the body or into what Hugging
Face answers. Each example registers through ``model_import.handler`` on the
moto-backed conftest stack, with a fresh Use_Case and DataScientist, and
with the repository in place of the two module attributes
``llamacpp_hf_fetch`` and ``llamacpp_fetch_range``. Nothing reaches the
network: ``urllib.request`` is closed for the whole module.
"""
import json
import re
import socket
import string
import sys
import urllib.request
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from boto3.dynamodb.conditions import Attr
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from conftest import REGION
from llamacpp_gguf_helpers import FakeHuggingFace, gguf_file

TRAINING_JOBS_TABLE_NAME = "test-training-jobs-llamacpp-registration-property"

SETTINGS = ('ctx_size', 'image_min_tokens', 'image_max_tokens',
            'cache_ram_mib', 'target_gpu_memory_mib')
DEFAULTS = {'ctx_size': 32768, 'image_min_tokens': 1024,
            'image_max_tokens': None, 'cache_ram_mib': 2048,
            'target_gpu_memory_mib': None}
PAGE_LIMIT = 10


# ---------------------------------------------------------------------------
# Environment (module-scoped so hypothesis examples share the stack)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def registration_env(aws_stack):
    """Training-jobs table and a freshly imported model_import bound to it
    inside moto, with the network closed."""
    import boto3

    mp = pytest.MonkeyPatch()
    mp.setenv("TRAINING_JOBS_TABLE", TRAINING_JOBS_TABLE_NAME)

    def closed(*args, **kwargs):
        raise AssertionError('a test tried to reach the network')

    mp.setattr(urllib.request, 'urlopen', closed)
    mp.setattr(urllib.request.OpenerDirector, 'open', closed)
    mp.setattr(socket, 'create_connection', closed)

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


def fresh_scientist(env):
    """A new Use_Case and a DataScientist of it."""
    usecase_id = f"uc-{uuid.uuid4()}"
    env.stack.tables.usecases.put_item(Item={
        "usecase_id": usecase_id,
        "name": "llama.cpp registration property UC",
        "account_id": "123456789012",
    })
    user_id = f"user-{uuid.uuid4()}"
    env.stack.tables.user_roles.put_item(Item={
        "user_id": user_id, "usecase_id": usecase_id,
        "role": "DataScientist"})
    return SimpleNamespace(usecase_id=usecase_id, user={
        "user_id": user_id, "email": f"{user_id}@example.com",
        "username": user_id, "role": "DataScientist"})


def register(env, actor, body, hub):
    """POST the body as ``actor``, with ``hub`` in place of Hugging Face."""
    event = {
        "httpMethod": "POST",
        "resource": "/api/v1/models/llamacpp",
        "path": "/api/v1/models/llamacpp",
        "pathParameters": None,
        "queryStringParameters": None,
        "body": json.dumps(dict(body, usecase_id=actor.usecase_id)),
        "requestContext": {"authorizer": {"claims": {
            "sub": actor.user["user_id"],
            "email": actor.user["email"],
            "cognito:username": actor.user["username"],
            "custom:role": actor.user["role"],
        }}},
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(env.model_import, 'llamacpp_hf_fetch', hub.hf_fetch)
        patch.setattr(
            env.model_import, 'llamacpp_fetch_range', hub.fetch_range)
        response = env.model_import.handler(event, None)
    return response["statusCode"], json.loads(response["body"])


def records_of(env, actor):
    return env.training_jobs.scan(
        FilterExpression=Attr("usecase_id").eq(actor.usecase_id)
    ).get("Items", [])


def audit_events_of(env, actor):
    return env.audit_log.scan(
        FilterExpression=Attr("user_id").eq(actor.user["user_id"])
    ).get("Items", [])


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


def assert_nothing_written(env, actor):
    assert records_of(env, actor) == [], "a refused registration wrote a record"
    assert audit_events_of(env, actor) == [], (
        "a refused registration wrote an audit event")


def assert_refused(status, answer):
    """400 with at least one finding, each {field, value, reason}."""
    assert status == 400, f"expected 400, got {status}: {answer}"
    assert answer.get('findings'), f"a 400 without a finding: {answer}"
    for finding in answer['findings']:
        assert set(finding) == {'field', 'value', 'reason'}
        assert isinstance(finding['field'], str) and finding['field']
        assert isinstance(finding['reason'], str) and finding['reason']
    return [finding['field'] for finding in answer['findings']]


def assert_registered(env, actor, case, status, answer):
    """201 with exactly one record, which holds what the property names."""
    assert status == 201, f"expected 201, got {status}: {answer}"
    records = records_of(env, actor)
    assert len(records) == 1, f"expected one record, got {len(records)}"
    record = native(records[0])
    assert record['training_id'] == answer['training_id']
    assert record['model_type'] == 'llamacpp' and record['source'] == 'llamacpp'
    assert record['status'] == 'Completed'
    assert record['publish_eligible'] is True

    # A 40-hex commit, every shard of a split model in order and then the
    # projector, and a size and a digest for each file.
    source = record['model_source']
    assert source == answer['model_source']
    assert re.fullmatch(r'[0-9a-f]{40}', source['revision'])
    assert source['revision'] == case.hub.commit
    assert source['huggingface_repo'] == case.body['huggingface_repo']
    assert source['requested_revision'] == case.body.get('revision', 'main')
    assert source['files'] == case.files
    for entry in source['files']:
        assert set(entry) == {'role', 'path', 'size', 'sha256'}
        assert isinstance(entry['size'], int) and entry['size'] >= 1
        assert re.fullmatch(r'[0-9a-f]{64}', entry['sha256'])

    # The stored configuration holds every setting: a supplied value is
    # kept and an omitted one has its default.
    supplied = case.body.get('engine_configuration') or {}
    assert record['engine_configuration'] == dict(DEFAULTS, **supplied)
    assert set(record['engine_configuration']) == set(SETTINGS)

    events = audit_events_of(env, actor)
    assert [event['action'] for event in events] == ['register_llamacpp_model']
    assert events[0]['resource_id'] == answer['training_id']
    return record


# ---------------------------------------------------------------------------
# Generators: a model in a repository, and the body that registers it
# ---------------------------------------------------------------------------

_ALNUM = string.ascii_letters + string.digits
_HEX = '0123456789abcdef'

# A part of a repository ID or of a file path: it starts with a letter or a
# digit and holds no "..".
parts = st.builds(
    lambda head, tail: head + tail,
    st.sampled_from(_ALNUM),
    st.text(alphabet=_ALNUM + '._-', max_size=10),
).filter(lambda part: '..' not in part and '-of-' not in part
         and not part.endswith('.'))

commits = st.sampled_from(_HEX).map(lambda digit: digit * 40)
digests = st.sampled_from(_HEX).map(lambda digit: digit * 64)

# Tensors of a shard as (name, size): as in a real file, every size but
# the last is a multiple of the alignment.
tensors = st.lists(
    st.tuples(st.sampled_from(['token_embd.weight', 'blk.0.attn_q.weight',
                               'blk.1.ffn_up.weight', 'output.weight']),
              st.integers(1, 64).map(lambda blocks: blocks * 32)),
    max_size=3, unique_by=lambda tensor: tensor[0])


@st.composite
def valid_settings(draw, has_projector, trained_context):
    """A partial Engine_Configuration that every rule accepts."""
    supplied = {}
    if draw(st.booleans()):
        supplied['image_min_tokens'] = draw(st.integers(64, 8192))
    image_min_tokens = supplied.get('image_min_tokens', 1024)
    image_max_tokens = draw(st.sampled_from(['omitted', 'null', 'set']))
    if image_max_tokens == 'null':
        supplied['image_max_tokens'] = None
    elif image_max_tokens == 'set':
        supplied['image_max_tokens'] = draw(
            st.integers(image_min_tokens, 16384))
    least_context = max(2048, image_min_tokens + 1024) if has_projector \
        else 2048
    # The default of 32768 holds only for a model that was trained with
    # as much.
    if trained_context < 32768 or draw(st.booleans()):
        supplied['ctx_size'] = draw(
            st.integers(least_context, trained_context))
    if draw(st.booleans()):
        supplied['cache_ram_mib'] = draw(st.integers(0, 65536))
    if draw(st.booleans()):
        supplied['target_gpu_memory_mib'] = draw(
            st.none() | st.integers(1024, 1048576))
    return supplied


@st.composite
def cases(draw, pages=st.just(None)):
    """A model in a repository and the body that registers it, both valid.

    ``case.body`` lacks only ``usecase_id``. ``case.files`` is the file set
    a record of it must hold. ``pages`` gives the number of pages the
    listing has (by default it is drawn within the page limit).
    """
    repo = f'{draw(parts)}/{draw(parts)}'
    commit = draw(commits)
    directory = ''.join(part + '/' for part in draw(st.lists(parts, max_size=2)))
    stem = directory + draw(parts)
    shard_count = draw(st.integers(1, 5))
    if shard_count == 1:
        model_paths = [stem + '.gguf']
    else:
        model_paths = [f'{stem}-{index:05d}-of-{shard_count:05d}.gguf'
                       for index in range(1, shard_count + 1)]
    projector = draw(st.none() | parts.map(
        lambda part: 'mmproj-' + part + '.gguf'))
    assume(projector not in model_paths)
    trained_context = draw(st.sampled_from([16384, 131072, 1048576]))

    # The files of the repository: the model's, and others beside them.
    hub = FakeHuggingFace(repo, commit, revisions=('main', 'v1.0'))
    listing = []
    files = []
    for index, path in enumerate(model_paths):
        metadata = [('general.architecture', 'qwen4exp'),
                    ('qwen4exp.context_length', trained_context)] \
            if index == 0 else []
        content = gguf_file(metadata, draw(tensors))
        digest = draw(digests)
        listing.append((path, {'content': content, 'sha256': digest}))
        files.append({'role': 'model', 'path': path, 'size': content.size,
                      'sha256': digest})
    if projector is not None:
        size, digest = draw(st.integers(1, 2 ** 40)), draw(digests)
        listing.append((projector, {'size': size, 'sha256': digest}))
        files.append({'role': 'mmproj', 'path': projector, 'size': size,
                      'sha256': digest})
    others = draw(st.lists(parts, max_size=6, unique=True))
    for name in others:
        listing.append((f'docs/{name}.md', {'size': 100, 'lfs': False}))
    for path, options in draw(st.permutations(listing)):
        hub.add(path, **options)

    page_count = draw(pages)
    if page_count is None:
        least = -(-len(hub.entries) // PAGE_LIMIT)
        hub.page_size = draw(st.integers(least, len(hub.entries) + 2))
    else:
        # Exactly ``page_count`` pages: other files fill the listing up,
        # each at any place in it.
        least = -(-len(hub.entries) // page_count)
        hub.page_size = draw(st.integers(least, least + 2))
        first_of_last_page = hub.page_size * (page_count - 1) + 1
        for index in range(first_of_last_page - len(hub.entries)):
            hub.add(f'notes/{index}.txt', size=10, lfs=False)
            hub.entries.insert(
                draw(st.integers(0, len(hub.entries) - 1)), hub.entries.pop())

    body = {
        'model_name': draw(parts),
        'model_version': draw(st.sampled_from(['1', '1.0', '2025-01'])),
        'huggingface_repo': repo,
        'model_file': model_paths[0],
    }
    if projector is not None:
        body['mmproj_file'] = projector
    revision = draw(st.sampled_from([None, 'main', 'v1.0', commit]))
    if revision is not None:
        body['revision'] = revision
    supplied = draw(valid_settings(projector is not None, trained_context))
    if supplied or draw(st.booleans()):
        body['engine_configuration'] = supplied
    if draw(st.booleans()):
        body['description'] = draw(st.text(max_size=20))
    return SimpleNamespace(
        body=body, hub=hub, files=files, projector=projector,
        model_paths=model_paths, trained_context=trained_context)


# ---------------------------------------------------------------------------
# Defects: each makes the case one that must be refused, and returns the
# field its finding is on
# ---------------------------------------------------------------------------

DEFECTS = []


def defect(function):
    DEFECTS.append(function)
    return function


def settings_of(case):
    """The body's engine_configuration, as an object that can be changed."""
    supplied = case.body.get('engine_configuration')
    if not isinstance(supplied, dict):
        supplied = case.body['engine_configuration'] = {}
    return supplied


def with_dot_dot(draw, value):
    """``value`` with ".." put in at any place."""
    if not isinstance(value, str):
        value = 'model.gguf'
    position = draw(st.integers(0, len(value)))
    return value[:position] + '..' + value[position:]


def wanted_entry(case, draw):
    """One of the files the registration needs, as the listing holds it
    (``None`` when an earlier defect took it out), and its field."""
    path = draw(st.sampled_from(
        case.model_paths + ([case.projector] if case.projector else [])))
    entry = next((entry for entry in case.hub.entries
                  if entry['path'] == path), None)
    return entry, ('mmproj_file' if path == case.projector else 'model_file')


@defect
def a_model_name_without_a_safe_name(case, draw):
    case.body['model_name'] = draw(st.sampled_from(
        ['_model', '.model', '-model', '(model)', 'm' * 102, '', '   ', 5,
         None, ['model']]))
    return 'model_name'


@defect
def a_model_version_that_is_no_text(case, draw):
    case.body['model_version'] = draw(st.sampled_from(['', ' ', 7, None, {}]))
    return 'model_version'


@defect
def a_description_that_is_no_text(case, draw):
    case.body['description'] = draw(st.sampled_from([5, 1.5, ['x'], {}, True]))
    return 'description'


@defect
def dot_dot_in_the_repository(case, draw):
    case.body['huggingface_repo'] = with_dot_dot(
        draw, case.body['huggingface_repo'])
    return 'huggingface_repo'


@defect
def a_malformed_repository(case, draw):
    case.body['huggingface_repo'] = draw(st.sampled_from(
        ['model', 'a/b/c', '/model', 'a b/c', 'a/b\n', 5, None, '',
         'a/' + 'b' * 199]))
    return 'huggingface_repo'


@defect
def a_malformed_revision(case, draw):
    case.body['revision'] = draw(st.sampled_from(
        ['v1..0', '..', '-main', 'refs/pr/1', 'a' * 129, '', 5, 'main\n']))
    return 'revision'


@defect
def dot_dot_in_the_model_file(case, draw):
    case.body['model_file'] = with_dot_dot(draw, case.body['model_file'])
    return 'model_file'


@defect
def a_model_file_that_is_no_gguf_path(case, draw):
    stem = case.model_paths[0][:-len('.gguf')]
    case.body['model_file'] = draw(st.sampled_from(
        [stem + '.bin', stem + '.GGUF', stem, '/' + stem + '.gguf',
         stem + ' .gguf', 'sub\\' + stem + '.gguf', 5, None,
         'd/' * 125 + 'm.gguf']))
    return 'model_file'


@defect
def a_shard_that_is_not_the_first_of_two_to_ninety_nine(case, draw):
    case.body['model_file'] = draw(st.sampled_from(
        ['model-00002-of-00003.gguf', 'model-00000-of-00002.gguf',
         'model-00001-of-00001.gguf', 'model-00001-of-00100.gguf',
         'model-00003-of-00003.gguf']))
    return 'model_file'


@defect
def a_projector_that_is_no_single_gguf_file(case, draw):
    case.body['mmproj_file'] = draw(st.sampled_from(
        ['mm..proj.gguf', '../mmproj.gguf', 'mmproj.bin', '/mmproj.gguf',
         'mmproj-00001-of-00002.gguf', case.model_paths[0], 5, '']))
    return 'mmproj_file'


@defect
def a_setting_outside_its_type_or_range(case, draw):
    setting, value = draw(st.sampled_from([
        ('ctx_size', 2047), ('ctx_size', 1048577), ('ctx_size', None),
        ('ctx_size', True), ('ctx_size', '4096'), ('ctx_size', 4096.5),
        ('image_min_tokens', 63), ('image_min_tokens', 8193),
        ('image_min_tokens', None), ('image_max_tokens', 16385),
        ('image_max_tokens', 63), ('image_max_tokens', False),
        ('cache_ram_mib', -1), ('cache_ram_mib', 65537),
        ('cache_ram_mib', None), ('cache_ram_mib', True),
        ('cache_ram_mib', False), ('target_gpu_memory_mib', 1023),
        ('target_gpu_memory_mib', 1048577), ('target_gpu_memory_mib', '1024'),
    ]))
    settings_of(case)[setting] = value
    return f'engine_configuration.{setting}'


@defect
def an_unknown_setting(case, draw):
    setting = draw(st.sampled_from(
        ['n_gpu_layers', 'threads', 'enable_thinking', 'CTX_SIZE', '',
         'gpu_memory_utilization']))
    settings_of(case)[setting] = draw(st.sampled_from([1, True, None, 'x']))
    return f'engine_configuration.{setting}'


@defect
def an_engine_configuration_that_is_no_object(case, draw):
    case.body['engine_configuration'] = draw(st.sampled_from(
        [[], 'ctx_size=4096', 5, True, [{'ctx_size': 4096}]]))
    return 'engine_configuration'


@defect
def an_image_maximum_below_the_image_minimum(case, draw):
    supplied = settings_of(case)
    supplied.clear()
    supplied['image_min_tokens'] = draw(st.integers(65, 8192))
    supplied['image_max_tokens'] = draw(
        st.integers(64, supplied['image_min_tokens'] - 1))
    supplied['ctx_size'] = 16384
    return 'engine_configuration.image_max_tokens'


@defect
def a_context_too_small_for_an_image(case, draw):
    if case.projector is None:
        return a_model_name_without_a_safe_name(case, draw)
    supplied = settings_of(case)
    supplied.clear()
    supplied['image_min_tokens'] = draw(st.integers(1025, 8192))
    supplied['ctx_size'] = draw(
        st.integers(2048, supplied['image_min_tokens'] + 1023))
    return 'engine_configuration.ctx_size'


@defect
def a_context_above_the_trained_context(case, draw):
    if case.trained_context >= 1048576:
        return a_model_name_without_a_safe_name(case, draw)
    supplied = settings_of(case)
    supplied.clear()
    supplied['ctx_size'] = draw(
        st.integers(case.trained_context + 1, 1048576))
    return 'engine_configuration.ctx_size'


@defect
def a_repository_that_hugging_face_does_not_have(case, draw):
    case.hub.repo += '-renamed'
    return 'huggingface_repo'


@defect
def a_revision_that_the_repository_does_not_have(case, draw):
    case.body['revision'] = 'v9.9'
    return 'huggingface_repo'


@defect
def a_repository_that_is_not_public_and_open(case, draw):
    flag, value = draw(st.sampled_from([
        ('private', True), ('gated', True), ('gated', 'auto'),
        ('gated', 'manual'), ('private', None), ('gated', None)]))
    case.hub.info[flag] = value
    return 'huggingface_repo'


@defect
def an_answer_without_a_commit_id(case, draw):
    case.hub.info['sha'] = draw(st.sampled_from(
        ['main', 'c' * 39, 'C' * 40, 'c' * 41, None, 12345]))
    return 'revision'


@defect
def a_file_that_the_repository_does_not_hold(case, draw):
    entry, field = wanted_entry(case, draw)
    if entry is not None:
        case.hub.entries.remove(entry)
    return field


@defect
def a_file_without_a_published_digest(case, draw):
    entry, field = wanted_entry(case, draw)
    oid = draw(st.sampled_from(
        ['absent', 'a' * 63, 'A' * 64, 'g' * 64, None, 64]))
    if entry is not None and oid == 'absent':
        entry.pop('lfs', None)
    elif entry is not None:
        entry['lfs'] = {'oid': oid, 'size': entry['size'], 'pointerSize': 135}
    return field


@defect
def a_file_without_a_usable_size(case, draw):
    entry, field = wanted_entry(case, draw)
    size = draw(st.sampled_from(
        [0, -5, 1.5, '12', None, True, 2 ** 50 + 1, 10 ** 40]))
    if entry is not None:
        entry['size'] = size
    return field


@defect
def a_listing_that_never_ends(case, draw):
    case.hub.endless = True
    return 'huggingface_repo'


@defect
def a_listing_that_is_not_a_list(case, draw):
    case.hub.tree_answer = draw(st.sampled_from(
        [{'error': 'no listing'}, 'files', 7]))
    return 'huggingface_repo'


@st.composite
def cases_with_defects(draw):
    """A case and the fields of the defects that were put into it, in the
    order they were put. About half of the cases get none."""
    case = draw(cases())
    chosen = draw(st.one_of(
        st.just([]),
        st.lists(st.sampled_from(DEFECTS), min_size=1, max_size=2)))
    return case, [function(case, draw) for function in chosen]


# ---------------------------------------------------------------------------
# Property 11: Registration validation and atomicity
# ---------------------------------------------------------------------------


@settings(deadline=None)
@given(drawn=cases_with_defects())
def test_a_record_is_written_exactly_when_there_are_no_findings(
        registration_env, drawn):
    """**Feature: llamacpp-engine-support, Property 11: Registration
    validation and atomicity**

    For any body and any answer of Hugging Face, the handler answers 201
    and writes one record, which holds the commit, every file with its
    size and digest and every setting, exactly when neither holds a
    defect. Any defect gives 400 with findings, and neither a record nor
    an audit event (Requirements 10.2 to 10.6)."""
    case, fields = drawn
    actor = fresh_scientist(registration_env)

    status, answer = register(registration_env, actor, case.body, case.hub)

    if not fields:
        assert_registered(registration_env, actor, case, status, answer)
        return
    found = assert_refused(status, answer)
    assert_nothing_written(registration_env, actor)
    if len(fields) == 1:
        assert fields[0] in found, (
            f"the defect on {fields[0]} gave findings on {found}")


_JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=12)
    | st.floats(allow_nan=False, allow_infinity=False),
    lambda children: st.lists(children, max_size=3)
    | st.dictionaries(st.text(max_size=6), children, max_size=3),
    max_leaves=6)
_BODY_KEYS = ('model_name', 'model_version', 'huggingface_repo', 'revision',
              'model_file', 'mmproj_file', 'engine_configuration',
              'description')


@settings(deadline=None)
@given(case=cases(),
       replaced=st.dictionaries(st.sampled_from(_BODY_KEYS), _JSON, max_size=4),
       removed=st.sets(st.sampled_from(_BODY_KEYS), max_size=2))
def test_any_body_is_registered_or_refused_and_nothing_between(
        registration_env, case, replaced, removed):
    """**Feature: llamacpp-engine-support, Property 11: Registration
    validation and atomicity**

    Whatever JSON values a body holds, the handler answers 201 with one
    record and its audit event, or 400 with neither. It never fails
    half-way (Requirements 10.5, 10.6)."""
    body = {key: value for key, value in dict(case.body, **replaced).items()
            if key not in removed}
    actor = fresh_scientist(registration_env)

    status, answer = register(registration_env, actor, body, case.hub)

    assert status in (201, 400), f"got {status}: {answer}"
    records = records_of(registration_env, actor)
    events = audit_events_of(registration_env, actor)
    if status == 201:
        assert 'findings' not in answer
        assert [record['training_id'] for record in records] == [
            answer['training_id']]
        assert len(events) == 1
        assert set(native(records[0])['engine_configuration']) == set(SETTINGS)
    else:
        # Findings, or the names of the required fields that are missing.
        assert answer.get('findings') or 'Missing required fields' in \
            answer['error']
        assert records == [] and events == []


_NAME_TEXT = st.one_of(
    st.text(alphabet=st.characters(blacklist_categories=('Cs',)),
            max_size=110),
    st.text(alphabet=_ALNUM + ' ._-()/', max_size=110),
    st.text(alphabet=_ALNUM + '-', min_size=95, max_size=108),
)


def safe_name(model_name):
    """The name a model is served under, as the Portal derives it."""
    return re.sub(r'[^a-zA-Z0-9-]', '-', model_name.strip().lower())


@settings(deadline=None)
@given(case=cases(), model_name=_NAME_TEXT)
def test_no_record_for_a_model_name_whose_safe_name_does_not_match(
        registration_env, case, model_name):
    """**Feature: llamacpp-engine-support, Property 11: Registration
    validation and atomicity**

    A model is registered exactly when the name derived from its
    model_name matches ^[a-z0-9][a-z0-9-]{0,100}$. Otherwise the one
    finding is on model_name, nothing is asked of Hugging Face and nothing
    is written (Requirement 10.13)."""
    case.body['model_name'] = model_name
    actor = fresh_scientist(registration_env)

    status, answer = register(registration_env, actor, case.body, case.hub)

    if re.fullmatch(r'[a-z0-9][a-z0-9-]{0,100}', safe_name(model_name)):
        record = assert_registered(
            registration_env, actor, case, status, answer)
        assert record['model_name'] == model_name.strip()
        return
    assert assert_refused(status, answer) == ['model_name']
    assert case.hub.api_calls == []
    assert_nothing_written(registration_env, actor)


@settings(deadline=None)
@given(case=cases(), data=st.data())
def test_no_record_for_a_repository_id_or_a_file_name_that_contains_dot_dot(
        registration_env, case, data):
    """**Feature: llamacpp-engine-support, Property 11: Registration
    validation and atomicity**

    A repository ID, a revision or a file name with ".." anywhere in it is
    refused whatever the patterns allow, with the one finding on its
    field, before anything is asked of Hugging Face (Requirement 17.4)."""
    fields = ['huggingface_repo', 'model_file']
    fields += [field for field in ('revision', 'mmproj_file')
               if field in case.body]
    field = data.draw(st.sampled_from(fields))
    case.body[field] = with_dot_dot(data.draw, case.body[field])
    actor = fresh_scientist(registration_env)

    status, answer = register(registration_env, actor, case.body, case.hub)

    assert assert_refused(status, answer) == [field]
    assert '".."' in answer['findings'][0]['reason']
    assert case.hub.api_calls == []
    assert_nothing_written(registration_env, actor)


@settings(deadline=None)
@given(case=cases(pages=st.integers(1, 14)), endless=st.booleans())
def test_no_record_for_a_listing_that_is_still_incomplete_after_the_page_limit(
        registration_env, case, endless):
    """**Feature: llamacpp-engine-support, Property 11: Registration
    validation and atomicity**

    A listing of at most ten pages is read to its end and the model is
    registered, wherever in it the files stand. A listing that goes on
    after the tenth page gives one finding on huggingface_repo and no
    record, also when every file of the model was listed before
    (Requirement 10.5)."""
    case.hub.endless = endless
    pages = -(-len(case.hub.entries) // case.hub.page_size)
    actor = fresh_scientist(registration_env)

    status, answer = register(registration_env, actor, case.body, case.hub)

    if pages <= PAGE_LIMIT and not endless:
        assert_registered(registration_env, actor, case, status, answer)
        assert len(case.hub.tree_calls()) == pages
        return
    assert assert_refused(status, answer) == ['huggingface_repo']
    assert 'still incomplete' in answer['findings'][0]['reason']
    assert len(case.hub.tree_calls()) == PAGE_LIMIT
    assert_nothing_written(registration_env, actor)
