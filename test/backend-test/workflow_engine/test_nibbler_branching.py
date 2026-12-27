# Copyright 2025 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Tests for the Bedrock branch planner and the ``nibbler_inference``
node.

The Nibbler processor runs after the Bedrock join, as the local LLM
processor does. A binding whose upstream closure reaches a Nibbler node
must therefore wait for the post-run pass: published inside a Bedrock
branch it would run before the Nibbler node had its result. A Nibbler
binding itself is never a branch member, because its own processor runs
it. Documents without a Nibbler binding get the plans they got before.
"""
from workflow_engine import branching
from workflow_engine.branching import bedrock_branches
from workflow_engine.nibbler_inference import BINDING_NIBBLER_INFERENCE


def binding(node_id, kind, upstream=(), **extra):
    made = {
        "nodeId": node_id,
        "binding": kind,
        "parameters": {},
        "upstreamNodeIds": list(upstream),
        "downstreamNodeIds": [],
    }
    made.update(extra)
    return made


def document(*bindings):
    return {
        "schemaVersion": 1,
        "workflowId": "wf-1",
        "workflowVersion": "3",
        "targetArch": "arm64_jp7",
        "segments": [],
        "executorBindings": list(bindings),
        "pluginDependencies": [],
    }


def plans_of(doc):
    return {node_id: plan.binding_ids
            for node_id, plan in bedrock_branches(doc).items()}


def test_the_planner_mirrors_the_binding_name():
    """The planner keeps its own copy of the name (it imports nothing of
    the engine); the copy must be the name the processor runs."""
    assert branching.BINDING_NIBBLER_INFERENCE == BINDING_NIBBLER_INFERENCE
    assert branching.BINDING_NIBBLER_INFERENCE == "nibbler_inference"


class TestBindingsDownstreamOfANibblerNode:
    def test_a_binding_reaching_a_bedrock_and_a_nibbler_node_is_in_no_branch(
        self
    ):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("nibbler_1", "nibbler_inference", upstream=["model_1"]),
            binding("mqtt_1", "mqtt_publish",
                    upstream=["bedrock_1", "nibbler_1"]),
        )

        assert plans_of(doc) == {"bedrock_1": []}

    def test_a_binding_reaching_a_nibbler_node_through_a_gate_is_in_no_branch(
        self
    ):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("nibbler_1", "nibbler_inference", upstream=["model_1"]),
            binding("cond_1", "conditional", upstream=["nibbler_1"]),
            binding("mqtt_1", "mqtt_publish",
                    upstream=["bedrock_1", "cond_1"]),
        )

        assert plans_of(doc) == {"bedrock_1": []}

    def test_a_binding_behind_a_nibbler_node_fed_by_a_bedrock_node(self):
        # bedrock_1 -> nibbler_1 -> mqtt_1: the publish needs the Nibbler
        # result, which exists only after the join.
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("nibbler_1", "nibbler_inference", upstream=["bedrock_1"]),
            binding("filter_1", "inference_filter", upstream=["nibbler_1"]),
            binding("mqtt_1", "mqtt_publish", upstream=["filter_1"]),
        )

        assert plans_of(doc) == {"bedrock_1": []}

    def test_only_the_bindings_that_reach_the_nibbler_node_leave_the_branch(
        self
    ):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("nibbler_1", "nibbler_inference", upstream=["bedrock_1"]),
            binding("mqtt_branch", "mqtt_publish", upstream=["bedrock_1"]),
            binding("mqtt_late", "mqtt_publish", upstream=["nibbler_1"]),
        )

        assert plans_of(doc) == {"bedrock_1": ["mqtt_branch"]}

    def test_metadata_attached_to_a_late_output_stays_out_of_the_branch(
        self
    ):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("nibbler_1", "nibbler_inference", upstream=["bedrock_1"]),
            binding("mqtt_late", "mqtt_publish", upstream=["nibbler_1"]),
            binding("meta_1", "metadata", upstream=["trigger_1"],
                    attachTo=["mqtt_late"]),
        )

        assert plans_of(doc) == {"bedrock_1": []}


class TestANibblerBindingIsNeverABranchMember:
    def test_a_nibbler_binding_downstream_of_one_bedrock_node(self):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("nibbler_1", "nibbler_inference", upstream=["bedrock_1"]),
        )

        assert plans_of(doc) == {"bedrock_1": []}

    def test_a_nibbler_binding_beside_branch_members(self):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("bedrock_2", "bedrock_inference", upstream=["model_1"]),
            binding("nibbler_1", "nibbler_inference", upstream=["bedrock_1"]),
            binding("cond_1", "conditional", upstream=["bedrock_1"]),
            binding("mqtt_1", "mqtt_publish", upstream=["cond_1"]),
            binding("mqtt_2", "mqtt_publish", upstream=["bedrock_2"]),
        )

        plans = plans_of(doc)
        assert plans == {
            "bedrock_1": ["cond_1", "mqtt_1"],
            "bedrock_2": ["mqtt_2"],
        }
        assert not any("nibbler_1" in members for members in plans.values())

    def test_a_document_with_nibbler_nodes_only_has_no_branch(self):
        doc = document(
            binding("nibbler_1", "nibbler_inference", upstream=["model_1"]),
            binding("mqtt_1", "mqtt_publish", upstream=["nibbler_1"]),
        )

        assert bedrock_branches(doc) == {}


class TestDocumentsWithoutANibblerBinding:
    """The plans of the existing node types, as they were before the
    planner knew the Nibbler node."""

    def test_a_branch_with_gates_and_metadata(self):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("filter_1", "inference_filter", upstream=["bedrock_1"]),
            binding("cond_1", "conditional", upstream=["bedrock_1"]),
            binding("mqtt_1", "mqtt_publish",
                    upstream=["filter_1", "cond_1"]),
            binding("meta_1", "metadata", upstream=["trigger_1"],
                    attachTo=["mqtt_1"]),
        )

        assert plans_of(doc) == {
            "bedrock_1": ["filter_1", "cond_1", "mqtt_1", "meta_1"]}

    def test_parallel_branches_and_a_binding_that_spans_them(self):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("bedrock_2", "bedrock_inference", upstream=["model_1"]),
            binding("mqtt_1", "mqtt_publish", upstream=["bedrock_1"]),
            binding("mqtt_2", "mqtt_publish", upstream=["bedrock_2"]),
            binding("mqtt_all", "mqtt_publish",
                    upstream=["bedrock_1", "bedrock_2"]),
            binding("mqtt_plain", "mqtt_publish", upstream=["model_1"]),
        )

        assert plans_of(doc) == {
            "bedrock_1": ["mqtt_1"], "bedrock_2": ["mqtt_2"]}

    def test_the_llm_exclusion_is_unchanged(self):
        doc = document(
            binding("bedrock_1", "bedrock_inference", upstream=["model_1"]),
            binding("llm_1", "llm_inference", upstream=["bedrock_1"]),
            binding("mqtt_branch", "mqtt_publish", upstream=["bedrock_1"]),
            binding("mqtt_late", "mqtt_publish",
                    upstream=["bedrock_1", "llm_1"]),
        )

        assert plans_of(doc) == {"bedrock_1": ["mqtt_branch"]}

    def test_a_document_without_a_bedrock_node(self):
        doc = document(
            binding("llm_1", "llm_inference", upstream=["model_1"]),
            binding("mqtt_1", "mqtt_publish", upstream=["llm_1"]),
        )

        assert bedrock_branches(doc) == {}
