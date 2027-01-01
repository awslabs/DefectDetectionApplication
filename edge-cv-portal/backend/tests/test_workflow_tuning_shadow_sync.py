"""ShadowManager sync entry for the dda-workflow-tuning shadow.

Workflow Tuning delivers a Device_Score_Job through the device's named shadow
``dda-workflow-tuning``: ``workflow_tuning.py`` writes ``desired.jobs[jobId]``
into the cloud copy and reads ``reported.jobs[jobId]`` from it, and the
LocalServer's job runner reads the job from the device's LOCAL copy and
reports into it. Greengrass keeps the two copies equal only for the shadows
that ShadowManager's ``synchronize`` configuration names, and a device gets
that configuration from the deployments the Portal creates. The Portal's
list did not name the shadow. By the code a job then never reaches the
device's copy, and the score run ends as failed after 15 minutes without
progress.

These tests hold the fix: every ShadowManager configuration the Portal
builds for a deployment names the shadow the Portal writes score jobs into.

- the name: ``deployments.py`` carries the constant, and it is the name
  ``workflow_tuning.py`` writes to;
- ``portal_shadow_sync_config()``, the one source of the merge;
- ``create_deployment``: the entry the Portal adds, and a caller-supplied
  entry it completes;
- ``create_workflow_deployment``: a carried-over entry without a
  configuration, and one with the three names that deployments carried
  before the fix (a device that was deployed before it);
- nothing else moves: without the new name the submitted merge is the one
  that was submitted before the fix, and a carried-over merge that already
  names all four is submitted byte for byte.

Every assertion is about the SUBMITTED deployment document (the
FakeGreengrass ``create_deployment_calls`` capture). Nothing here shows a
device synchronizing the shadow.
"""
import json
import sys

import pytest

from test_deployment_shadow_manager import (
    LOCAL_SERVER_COMPONENT, ShadowManagerEnv)
from test_workflow_deploy_subscribe_merge_exploration import (
    LOCAL_SERVER_ARM64JP6, WorkflowDeployEnv)

SHADOW_MANAGER = "aws.greengrass.ShadowManager"

# The shadow Device_Score_Jobs travel on, restated here on purpose (the
# device's job runner, src/backend/workflow_engine/tuning/job_runner.py,
# restates it too).
TUNING_SHADOW_NAME = "dda-workflow-tuning"

# The three names the list had before, in their order.
EARLIER_SHADOW_NAMES = ["dda-camera-registry", "dda-camera-bindings",
                        "dda-model-status"]

# The merge string the fresh-add path submitted before the fix, byte for
# byte (recorded from the commit before it).
MERGE_BEFORE_THE_FIX = (
    '{"synchronize": {"direction": "betweenDeviceAndCloud", "coreThing": '
    '{"classic": true, "namedShadows": ["dda-camera-registry", '
    '"dda-camera-bindings", "dda-model-status"]}}}')

# The merge a deployment made before the fix carries, in the compact form
# in which Greengrass returns it (GetDeployment).
CARRIED_THREE_NAME_MERGE = (
    '{"synchronize":{"direction":"betweenDeviceAndCloud","coreThing":'
    '{"classic":true,"namedShadows":["dda-camera-registry",'
    '"dda-camera-bindings","dda-model-status"]}}}')


@pytest.fixture(scope="module")
def deployments(aws_stack):
    """Import deployments inside the moto mock (the established pattern)."""
    for module_name in ("deployments", "workflow_guards"):
        sys.modules.pop(module_name, None)
    import deployments

    return deployments


@pytest.fixture(scope="module")
def tuning(aws_stack):
    """workflow_tuning.py, for the name of the shadow it writes jobs into."""
    import workflow_tuning

    return workflow_tuning


@pytest.fixture
def sm_env(env, deployments, monkeypatch):
    return ShadowManagerEnv(env, deployments, monkeypatch)


@pytest.fixture
def wf_env(env, deployments, monkeypatch):
    return WorkflowDeployEnv(env, deployments, monkeypatch)


def submitted_named_shadows(entry):
    """synchronize.coreThing.namedShadows of a submitted ShadowManager
    entry's merge; [] when the entry carries no merge."""
    merge = (entry.get("configurationUpdate") or {}).get("merge")
    if not merge:
        return []
    return (json.loads(merge).get("synchronize", {})
            .get("coreThing", {}).get("namedShadows", []))


def seed_revision(wf_env, shadow_manager_entry):
    """A target whose current deployment carries LocalServer and the given
    ShadowManager entry; returns the workflow to deploy to it."""
    # topics=None: no subscribe merge, so the submitted document isolates
    # the ShadowManager entry.
    workflow_id = wf_env.seed_subscribing_workflow(topics=None)
    wf_env.register_device()
    wf_env.gg.seed_deployment(wf_env.thing_arn(), {
        LOCAL_SERVER_ARM64JP6: {"componentVersion": "1.0.51"},
        SHADOW_MANAGER: shadow_manager_entry,
    })
    return workflow_id


def test_the_list_names_the_shadow_score_jobs_are_written_into(
        deployments, tuning):
    """The constant in deployments.py is the name workflow_tuning.py writes
    a score job to. A drift would leave the job in a shadow that no device
    synchronizes."""
    assert tuning.TUNING_SHADOW_NAME == TUNING_SHADOW_NAME
    assert (getattr(deployments, "WORKFLOW_TUNING_SHADOW_NAME", None)
            == tuning.TUNING_SHADOW_NAME)


def test_portal_sync_config_appends_the_tuning_shadow(deployments, tuning):
    """portal_shadow_sync_config(), the source of the merge on both
    submission paths: the three earlier names in their order, then the
    tuning shadow."""
    named = deployments.portal_shadow_sync_config()[
        "synchronize"]["coreThing"]["namedShadows"]
    assert named == EARLIER_SHADOW_NAMES + [tuning.TUNING_SHADOW_NAME]


def test_fresh_deployment_syncs_the_tuning_shadow(sm_env, tuning):
    """A LocalServer deployment without a ShadowManager entry (what the
    Deployments page submits): the entry the Portal adds names the shadow,
    and so does the reason reported to the caller."""
    status, payload = sm_env.deploy_components(
        [LOCAL_SERVER_COMPONENT], target_devices=["line-a-camera-01"])

    assert status == 201, payload
    [call] = sm_env.gg.create_deployment_calls
    entry = call["components"][SHADOW_MANAGER]
    assert tuning.TUNING_SHADOW_NAME in submitted_named_shadows(entry)

    [reported] = [e for e in payload["auto_included"]
                  if e["component_name"] == SHADOW_MANAGER]
    assert tuning.TUNING_SHADOW_NAME in reported["reason"]


def test_fresh_deployment_sends_the_earlier_shadows_as_before(
        sm_env, tuning):
    """What a deployment sends for the three earlier shadows does not
    change: with the new name taken out, the submitted merge is the string
    that was submitted before the fix, byte for byte, and the pinned
    version is the same."""
    status, payload = sm_env.deploy_components(
        [LOCAL_SERVER_COMPONENT], target_devices=["line-a-camera-01"])

    assert status == 201, payload
    [call] = sm_env.gg.create_deployment_calls
    entry = call["components"][SHADOW_MANAGER]
    assert (entry["componentVersion"]
            == sm_env.deployments.SHADOW_MANAGER_VERSION)

    document = json.loads(entry["configurationUpdate"]["merge"])
    named = document["synchronize"]["coreThing"]["namedShadows"]
    assert named[:len(EARLIER_SHADOW_NAMES)] == EARLIER_SHADOW_NAMES
    if tuning.TUNING_SHADOW_NAME in named:
        named.remove(tuning.TUNING_SHADOW_NAME)
    assert json.dumps(document) == MERGE_BEFORE_THE_FIX


def test_caller_supplied_entry_syncs_the_tuning_shadow(sm_env, tuning):
    """A request that names ShadowManager itself (name and version): the
    entry is completed with a merge that names the shadow, and the caller's
    version is kept."""
    status, payload = sm_env.deploy_components(
        [LOCAL_SERVER_COMPONENT,
         {"component_name": SHADOW_MANAGER, "component_version": "2.3.5"}],
        target_devices=["line-a-camera-01"])

    assert status == 201, payload
    [call] = sm_env.gg.create_deployment_calls
    entry = call["components"][SHADOW_MANAGER]
    assert entry["componentVersion"] == "2.3.5"
    assert tuning.TUNING_SHADOW_NAME in submitted_named_shadows(entry)


def test_workflow_revision_of_a_bare_entry_syncs_the_tuning_shadow(
        wf_env, tuning):
    """A workflow deployment to a target whose current deployment carries
    ShadowManager with a version only."""
    workflow_id = seed_revision(wf_env, {"componentVersion": "2.3.15"})

    status, payload = wf_env.deploy(workflow_id)

    assert status == 201, payload
    entry = wf_env.submitted_components()[SHADOW_MANAGER]
    assert entry["componentVersion"] == "2.3.15"
    assert tuning.TUNING_SHADOW_NAME in submitted_named_shadows(entry)


def test_workflow_revision_of_a_device_deployed_before_the_fix(
        wf_env, tuning):
    """A workflow deployment to a target whose current deployment carries
    the three names (a device the Portal deployed before the fix): the
    tuning shadow is appended, the three names keep their place, and the
    other values and the version are kept."""
    workflow_id = seed_revision(wf_env, {
        "componentVersion": "2.3.17",
        "configurationUpdate": {"merge": CARRIED_THREE_NAME_MERGE},
    })

    status, payload = wf_env.deploy(workflow_id)

    assert status == 201, payload
    entry = wf_env.submitted_components()[SHADOW_MANAGER]
    assert entry["componentVersion"] == "2.3.17"
    document = json.loads(entry["configurationUpdate"]["merge"])
    assert document == {"synchronize": {
        "direction": "betweenDeviceAndCloud",
        "coreThing": {
            "classic": True,
            "namedShadows": EARLIER_SHADOW_NAMES + [tuning.TUNING_SHADOW_NAME],
        },
    }}


def test_workflow_revision_of_a_device_that_has_the_fix_is_unchanged(
        wf_env, tuning):
    """A workflow deployment to a target whose current deployment already
    names all four: the merge is submitted byte for byte."""
    carried = CARRIED_THREE_NAME_MERGE.replace(
        '"dda-model-status"]',
        '"dda-model-status","%s"]' % tuning.TUNING_SHADOW_NAME)
    assert carried != CARRIED_THREE_NAME_MERGE
    workflow_id = seed_revision(wf_env, {
        "componentVersion": "2.3.17",
        "configurationUpdate": {"merge": carried},
    })

    status, payload = wf_env.deploy(workflow_id)

    assert status == 201, payload
    entry = wf_env.submitted_components()[SHADOW_MANAGER]
    assert entry == {"componentVersion": "2.3.17",
                     "configurationUpdate": {"merge": carried}}
