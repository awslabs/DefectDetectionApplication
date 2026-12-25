# Implementation Plan: Workflow Tuning for the Nibbler Inference node

## Overview

The tasks follow the design in dependency order: the shared rule and its frontend port, the device export, the device score job, the backfill, the Portal backend, the Portal frontend, the documents, and the verification. Nothing is implemented yet; every box is open.

Two rules hold for the whole plan.

- **One release.** Task 2 makes the Portal list a Nibbler node as tunable. Until task 7 is in, `start_score_run` in `edge-cv-portal/backend/functions/workflow_tuning.py` would send such a node down the Bedrock path. Tasks 2, 7 and 8 are deployed to a Portal together, never task 2 alone.
- **Additive.** A workflow without a `nibbler_inference` node, and every `bedrock_inference` and `llm_inference` node, behaves as before. The existing tuning test files are not edited, except the pins named in tasks 2.3, 2.4 and 7.4.

The shared package `workflow_core` is authored under `edge-cv-portal/backend/layers/workflow_core/python/workflow_core` only; `src/backend/workflow_engine/vendor/re_vendor.sh` writes the vendored copy. New Python has to run on Python 3.9, 3.10 and 3.12. No dependency is added. Tests use obvious dummy values for an API key, and the stand-in `test/backend-test/workflow_engine/nibbler_stand_in.py` for a Nibbler server.

Property tests are tagged `Feature: nibbler-workflow-tuning, Property {number}: {title}`.

## Tasks

- [ ] 1. Confirm the prerequisites and the open questions
  - [ ] 1.1 Confirm that the LocalServer version floor for the `nibbler_inference` node exists
    - Look for the node's floor in `edge-cv-portal/backend/functions/workflow_packaging.py` and `edge-cv-portal/backend/functions/deployments.py`, beside the floors of the other node types. The branch has one (`NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS`, `nibbler_inference_feature_floor_for`). Stop and report when it is missing: it is separate work and comes first.
    - _Requirements: 10.1_
  - [ ] 1.2 Get the owner's answers to the open questions of the requirements document
    - Questions 1 to 7. The tasks below are written to the "Written to" answers. Another answer to question 1, 2, 3, 4 or 7 changes tasks 3, 4, 5, 7 or 8; rewrite them before starting.
    - _Requirements: 4.5, 5.9, 6.6, 2.5, 9.2_

- [ ] 2. Shared rule and its frontend port
  - [ ] 2.1 Teach the rule the third node type
    - In `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/anomaly_invocation.py`: add `NODE_TYPE_NIBBLER_INFERENCE = "nibbler_inference"` beside the two type ids, append it to `INSPECTION_NODE_TYPES`, and give `is_anomaly_mode` the branch `return bool(coerced)` for it. Bring the docstrings of `is_anomaly_mode` and `is_tunable_node` up to date.
    - In `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/nibbler_invocation.py`: import the constant from `.anomaly_invocation` in place of the local definition, keep exporting it, and correct the docstring paragraph that says the node is not an Inspection_Node. Leave `is_nibbler_anomaly_mode` as it is.
    - _Requirements: 1.1, 1.2, 1.4, 1.5_
  - [ ] 2.2 Re-vendor the package
    - Run `src/backend/workflow_engine/vendor/re_vendor.sh`; `diff -r edge-cv-portal/backend/layers/workflow_core/python/workflow_core src/backend/workflow_engine/vendor/workflow_core -x __pycache__` prints nothing.
    - _Requirements: 1.7_
  - [ ] 2.3 Write the property test of the rule and move the layer pins
    - **Property 1: One tunable classification, three node types**
    - **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5**
    - A new file `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_tunable_rule.py`: Hypothesis over `anomaly_mode` and `answer_format` values; `is_tunable_node("nibbler_inference", v, f) == is_nibbler_anomaly_mode(v)`; the answers for the two existing types equal a copy of the pre-feature rule kept in the test.
    - In `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_invocation.py` the three tests at lines 239-250 pin "not tunable"; change them to the new answer and the three-entry list.
  - [ ] 2.4 Extend the published case table
    - In `edge-cv-portal/backend/tests/test_property_anomaly_invocation_eligibility.py`: add `nibbler_inference` rows to the case table, treat `NIBBLER` as a third Inspection_Node type in the catalog test, and regenerate `edge-cv-portal/backend/tests/fixtures/anomaly_tuning_eligibility_cases.json` with the file's own switch `DDA_WRITE_ELIGIBILITY_FIXTURE=1`. The diff of the fixture shows added cases only.
    - _Requirements: 1.3, 1.6_
  - [ ] 2.5 Port the rule to the frontend
    - In `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.ts`: `NODE_TYPE_NIBBLER_INFERENCE`, the third entry of `INSPECTION_NODE_TYPES`, the `isAnomalyMode` branch, a new exported helper `isDeviceScoredNodeType(nodeType)`, and the header comment.
    - `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts` reads the regenerated fixture; add a case for the helper.
    - _Requirements: 1.5, 1.6, 1.8_

- [ ] 3. Device export
  - [ ] 3.1 Extract the request path of the processor
    - In `src/backend/workflow_engine/nibbler_inference.py`: the new exception `NibblerInvocationFailed` and the new function `invoke_nibbler(invocation, parameters, invoker=None)` returning `(answer, mask)`, cut out of `NibblerInferenceProcessor._run_one` as the design describes; `_run_one` calls it. No result, log line or request changes.
    - `test/backend-test/workflow_engine/test_nibbler_inference_processor.py` passes unchanged, the import-surface case included.
    - _Requirements: 3.7, 11.2_
  - [ ] 3.2 Add the export function
    - In `src/backend/workflow_engine/tuning/sample_export.py`: `export_nibbler_sample(context, node_id, invocation, parameters, answer, metadata=None, verdict=None, parse_error=None, exporter=None)` beside `export_llm_sample`, with node type `nibbler_inference`; name the third node type in the module docstring.
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.8, 2.9_
  - [ ] 3.3 Call the export from the processor
    - In `src/backend/workflow_engine/nibbler_inference.py`: `process(..., export_context=None)`; `_export_sample(...)` with the import of `export_nibbler_sample` inside the function and a contained failure; the two calls in the anomaly-mode branch of `_run_one`, with the verdict or with the parser's message.
    - _Requirements: 2.1, 2.5, 2.6, 2.7, 2.10_
  - [ ] 3.4 Pass the export context from the executor
    - In `src/backend/workflow_engine/pipeline_executor.py`, in the Nibbler block of `execute`: add `**self._export_context_kwargs(self._nibbler_processor, self._export_context(registration, execution_id))`.
    - Write the file's new sha256 into `test/backend-test/csi_nvargus_optional/goldens/backend_csi_consumers_sha256.json`, and say in the commit which hash moved and why.
    - _Requirements: 2.1_
  - [ ] 3.5 Write the export tests
    - **Property 2: An answered anomaly-mode invocation with a picture exports exactly what was sent**
    - **Property 3: Export is inert when unconfigured and contained when it fails**
    - **Property 8: The key appears nowhere** (device export side)
    - **Validates: Requirements 2.1 to 2.10, 9.4, 11.1**
    - A new file `test/backend-test/workflow_engine/test_nibbler_tuning_sample_export.py`, with the stand-in and a recording exporter: one sample for an answered anomaly-mode binding with a picture, with the exact bytes, after downscaling too; the reference; the verdict; the parser's message for an answer without a verdict; nothing in freeform mode, with `send_images` off, with an unfed `in` port and for each failure before the answer; the sidecar's key set equals that of an `llm_inference` sample; `reasoning_content` is absent; with a key file, the key is in no sidecar, object or log line; an exporter that raises changes nothing; the executor hands the context to the processor.

- [ ] 4. Device score job
  - [ ] 4.1 Read the node type and resolve the settings
    - In `src/backend/workflow_engine/tuning/job_runner.py`: `JobManifest.node_type` from `nodeType`, default `llm_inference`; `JobRunner.__init__(..., nibbler_invoker=None)`; `registered_parameters(workflow_id, node_id, node_type=...)`; in `resolve_parameters` the branch for a Nibbler manifest, which reads the Candidate's fields under both spellings and requires no `modelName`. Every other manifest takes the existing lines.
    - _Requirements: 3.5, 3.6, 3.10_
  - [ ] 4.2 Replay through the node's transport
    - `_replay` dispatches on the node type; the existing body is the `llm_inference` branch, unchanged. `_replay_nibbler(sample, repeat, parameters, node_id)` follows the six steps of the design: sample bytes, `render_prompt`, `build_nibbler_invocation`, `invoke_nibbler`, the outcome fields, `parse_verdict` and `categorize_outcome`.
    - _Requirements: 3.4, 3.7, 3.8, 3.9, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9, 5.11_
  - [ ] 4.3 Report progress by time for Nibbler jobs
    - In `_execute`: for a Nibbler manifest, flush the pending batch when it holds 20 outcomes or when `NIBBLER_JOB_REPORT_INTERVAL_SEC = 120` seconds have passed since the last report, by the injected monotonic clock. Local-node jobs keep the count-only rule.
    - _Requirements: 5.10, 9.2_
  - [ ] 4.4 Write the score-job tests
    - **Property 4: Replay equals run**
    - **Property 5: The replay's settings are layered in one order**
    - **Property 6: Every failure is one outcome with the node's reason, and the job completes**
    - **Property 7: Progress is reported within the silence limit**
    - **Property 8: The key appears nowhere** (score job side)
    - **Validates: Requirements 3.4 to 3.10, 5.1 to 5.11, 11.1, 11.2**
    - A new file `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py`, with the stand-in and the fake S3 and shadow of `test/backend-test/workflow_engine/test_tuning_job_runner_unit.py`: the recorded request of a replay equals the recorded request of a processor run with the same settings and frames; the registered `base_url`, `model` and `api_key_file` win over the manifest's; a manifest written with `prompt`, `systemPrompt` and `maxTokens` scores the Candidate's values; each row of the design's replay table gives its category and text; a stopped stand-in gives one `invocation_error` per sample and a `completed` job; the key is in no outcome batch, shadow report or log line; with a fake clock, slow samples are reported within 900 seconds; a manifest without `nodeType` and one for `llm_inference` behave as before.

- [ ] 5. Backfill
  - [ ] 5.1 Read the nibbler section
    - In `src/backend/workflow_engine/tuning/backfill.py`: the two table entries for `nibbler_inference`; the metadata snippet for both device-scored types; `build_sample` returns no sample and `missing_input` for a Nibbler node with `send_images` off. The marker rule stays.
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7_
  - [ ] 5.2 Write the backfill tests
    - **Property 9: Backfill pairs a Nibbler run by the local node's rules**
    - **Validates: Requirements 6.1 to 6.7**
    - A new file `test/backend-test/workflow_engine/test_nibbler_tuning_backfill.py`: a registration with a Nibbler node in anomaly mode and executions with a verdict, with an error, with a missing frame and with a reference frame; a node in freeform mode; a node with `send_images` off; a second start.

- [ ] 6. Checkpoint: the device suites
  - Run `PYTHONPATH=src/backend:test/backend-test python3.9 -m pytest test/backend-test/workflow_engine -q -p no:cacheprovider --continue-on-collection-errors -rfE` from the repository root and compare with the result of the commit before task 2. No case that passed there may fail. On the development host used for the node, three cases of `test/backend-test/workflow_engine/test_clip_engine_wiring.py` fail (they need Python 3.10) and `test/backend-test/workflow_engine/test_mqtt_publish_retain.py` does not collect (no `awsiot` package); both exist before this feature.
  - Run `python3.9 -m pytest test/backend-test/csi_nvargus_optional/test_preservation_csi_surface.py -q -p no:cacheprovider --noconftest` and `PYTHONPATH=src/backend:test/backend-test python3.9 -m pytest test/backend-test/test_py310_compat.py -q -p no:cacheprovider`.
  - Ask the owner when a failure is not explained by this plan.

- [ ] 7. Portal backend
  - [ ] 7.1 Prompt setting, model and device mode
    - In `edge-cv-portal/backend/functions/workflow_tuning.py`: the imports; `DEVICE_SCORED_NODE_TYPES`; `prompt_key_for` returns `prompt_template` for both device-scored types; `node_model` returns the stripped `model` or `NIBBLER_DEFAULT_MODEL` for a Nibbler node; `start_score_run` chooses `MODE_DEVICE` for both device-scored types. `build_job_manifest`, `patch_prompt_set`, `candidate_fingerprint` and `put_baseline_candidate` are not edited.
    - _Requirements: 3.1, 3.2, 3.3, 4.1, 4.2, 4.3, 4.4, 4.5, 7.2, 7.6, 8.1, 8.2, 8.3, 8.4, 8.5_
  - [ ] 7.2 Preview
    - `build_preview`: the Nibbler branch with `build_nibbler_invocation`, the parameters without `base_url`, the unrendered template and the placeholder picture. `preview_candidate`: the warning `reasoning_effort_shares_max_tokens` when the node's thinking level is not `off`.
    - _Requirements: 4.6, 4.7, 4.8, 4.9_
  - [ ] 7.3 Messages
    - The three `NODE_NOT_TUNABLE` messages name the Nibbler node in anomaly mode. The module docstring names the third node type on the device path.
    - _Requirements: 7.5_
  - [ ] 7.4 Write the Portal backend tests
    - **Property 8: The key appears nowhere** (Portal side)
    - **Property 10: Applying changes exactly three settings**
    - **Property 11: Nothing changes for the other node types**
    - **Validates: Requirements 3.1, 3.2, 3.3, 4.1 to 4.9, 7.2, 7.5, 7.6, 8.1 to 8.5, 9.1**
    - A new file `edge-cv-portal/backend/tests/test_tuning_nibbler.py`, with the harness of `edge-cv-portal/backend/tests/test_tuning_score_runs.py`: the overview lists the node with its model; a session and its Baseline_Candidate; the baseline's fingerprint equals `prompt_fingerprint` of the node's settings; the preview's texts and both warnings; a preview with an unusable `base_url`; a score run is a Device_Score_Job whose manifest equals the design's data model and no Bedrock client is built; the eligibility refusals; apply writes three settings and nothing else, and an equal Prompt_Set gives an identical document; a node switched to freeform mode is refused.
    - Run every existing `test_tuning_*.py` and `test_property_tuning_*.py` file of `edge-cv-portal/backend/tests`, one file per process. A test that pins the old `NODE_NOT_TUNABLE` wording (`edge-cv-portal/backend/tests/test_tuning_error_table.py` is the place to look) is the one pin that may move.

- [ ] 8. Portal frontend
  - [ ] 8.1 Type, label and messages
    - `edge-cv-portal/frontend/src/pages/workflow-tuning/types.ts`: `TuningNodeType` gains `'nibbler_inference'`. `edge-cv-portal/frontend/src/pages/workflow-tuning/AnomalyTuningOverview.tsx`: `nodeTypeLabel` returns `Nibbler (local server)`; `NO_TUNABLE_WORKFLOWS_MESSAGE` names the node. `edge-cv-portal/frontend/src/pages/workflow-tuning/ApplyTab.tsx` and `edge-cv-portal/frontend/src/pages/workflow-tuning/WorkflowTuningLanding.tsx`: the texts that list the tunable kinds.
    - _Requirements: 7.1, 7.5, 9.5_
  - [ ] 8.2 Score runs and candidates
    - `edge-cv-portal/frontend/src/pages/workflow-tuning/ScoreRunsTab.tsx`: `deviceMode` from `isDeviceScoredNodeType`; the header description and the Device field description in a Nibbler wording. `edge-cv-portal/frontend/src/pages/workflow-tuning/CandidatesTab.tsx`: the `Prompt template` label and its description for both device-scored types.
    - _Requirements: 7.3, 7.4, 7.7_
  - [ ] 8.3 Write the frontend tests
    - A new file `edge-cv-portal/frontend/src/pages/workflow-tuning/nibblerTuning.test.tsx`: the type label; the device picker and its texts for a Nibbler node; the prompt template label; the messages; the existing labels for the two other node types.
    - Run `npx vitest run src/pages/workflow-tuning` and `npx tsc --noEmit -p tsconfig.json` in `edge-cv-portal/frontend`.
    - _Requirements: 7.1, 7.3, 7.4, 7.5, 9.5_

- [ ] 9. Documents
  - [ ] 9.1 User guide and changelog
    - `docs/user-guide/09-workflow-tuning.md`: the lead paragraph, the type label in 9.1, the candidate fields, the Device row of the score run table, and a list "Nibbler Inference nodes" in 9.2 (the server runs with the node's model loaded during a score run; what a stopped server looks like in the Compare tab; the key file stays on the device; a text-only node exports nothing; which LocalServer release exports and scores).
    - `docs/user-guide/08-workflows.md`: in the Nibbler subsection, the bullet "The answer" drops the sentence that Workflow Tuning does not cover the node and links to chapter 9.
    - `edge-cv-portal/CHANGELOG.md`: a new entry under Unreleased. It states what was not tested against a real server.
    - _Requirements: 7.8, 10.3_

- [ ] 10. Final verification
  - [ ] 10.1 Run every suite the change touches
    - Layer: `python -m pytest tests -q -p no:cacheprovider` in `edge-cv-portal/backend/layers/workflow_core`, Python 3.11.
    - Portal backend: every file of `edge-cv-portal/backend/tests`, one file per process, compared file by file with the result of the commit before task 2.
    - Device: the commands of task 6.
    - Mirror: the `diff -r` of task 2.2 prints nothing.
    - Portal frontend: the commands of task 8.3.
    - Security audits: `python3.9 test/backend-test/security/repo_audit.py`, `python3.9 test/backend-test/security/secrets_audit.py` and `python3.9 test/backend-test/security/dependency_audit.py` exit 0; `python3.9 .github/scripts/check_windows_paths.py` exits 0.
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 10.5, 11.3_
  - [ ] 10.2 Run the feature on a device from a built component
    - Needs the owner: a LocalServer built from the branch, deployed to a device that reaches a Nibbler server, with tuning sample export enabled for the use case. Run a workflow with a Nibbler node in anomaly mode, open a session, label samples, score the baseline and one candidate, stop the server during a second run and read the outcomes, apply the candidate. Record what was run and against which model. State as not validated whatever was not run: Mistral 5 Nano, a server with an API key.
    - _Requirements: 10.2, 10.4_

## Notes

- Every design property has a test task: Property 1 in 2.3 to 2.5; Properties 2 and 3 in 3.5; Properties 4 to 7 in 4.4; Property 8 in 3.5, 4.4 and 7.4; Property 9 in 5.2; Property 10 in 7.4; Property 11 in 7.4 and in the unchanged existing files run by tasks 6 and 10.1.
- Baseline-pinned files: only `src/backend/workflow_engine/pipeline_executor.py` (task 3.4). `.kiro/steering/builds.md` asks that the commit names the hash that moved.
- No device test needs a GPU, a Nibbler server, AWS or the network.
- A LocalServer that has the node and not this feature exports no Nibbler samples, so the Portal never offers it for a score run.
- The user guide and the CHANGELOG of the branch `feat/nibbler-node` say that Workflow Tuning does not cover the node; task 9.1 is where that changes.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.2"] },
    { "id": 1, "tasks": ["2.1", "3.1"] },
    { "id": 2, "tasks": ["2.2", "2.3", "2.4", "3.2", "7.1"] },
    { "id": 3, "tasks": ["2.5", "3.3", "4.1", "5.1", "7.2", "7.3"] },
    { "id": 4, "tasks": ["3.4", "4.2", "5.2", "7.4", "8.1"] },
    { "id": 5, "tasks": ["3.5", "4.3", "8.2"] },
    { "id": 6, "tasks": ["4.4", "8.3", "9.1"] },
    { "id": 7, "tasks": ["6"] },
    { "id": 8, "tasks": ["10.1"] },
    { "id": 9, "tasks": ["10.2"] }
  ]
}
```
