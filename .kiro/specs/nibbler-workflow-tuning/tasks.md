# Implementation Plan: Workflow Tuning for the Nibbler Inference node

## Overview

The tasks follow the design in dependency order: the shared rule, its fingerprint and its frontend port, the device export, the device score job, the backfill, the Portal backend, the Portal frontend, the documents, and the verification. The owner asked for the implementation on 2026-12-26. The boxes record what is done: a ticked box is done at the commit that holds this file, an open box is not. The box of a task with sub-tasks is ticked together with the last of its sub-tasks.

Two rules hold for the whole plan.

- **One release.** Task 2 makes the Portal list a Nibbler node as tunable. Until task 7 is in, `start_score_run` in `edge-cv-portal/backend/functions/workflow_tuning.py` would send such a node down the Bedrock path. Tasks 2, 7 and 8 are deployed to a Portal together, never task 2 alone.
- **Additive.** A workflow without a `nibbler_inference` node, and every `bedrock_inference` and `llm_inference` node, behaves as before. No existing test file is edited, except the pins that move. Each is named in its task as "Moved pin": the class `TestNotATunableNode` of the layer (task 2.3), the eligibility test with its fixture and the fixture derived from it (task 2.4), the frontend's eligibility test (task 2.5), the golden of the executor (task 3.4), one added test of the executor wiring (task 3.5), `NOT_TUNABLE_MESSAGE` of the Portal backend (task 7.4), and five texts of the frontend (task 8.1).

The shared package `workflow_core` is authored under `edge-cv-portal/backend/layers/workflow_core/python/workflow_core` only; `src/backend/workflow_engine/vendor/re_vendor.sh` writes the vendored copy. New Python has to run on Python 3.9 to 3.12. No dependency is added. Tests use obvious dummy values for an API key, and the stand-in `test/backend-test/workflow_engine/nibbler_stand_in.py` for a Nibbler server. No file of the change holds a device's address, host name, port, login name or password; a note that records a command uses placeholders, as `.kiro/steering/builds.md` asks.

A test of a property is named `test_property_<N>_<words>` in Python, or sits in a vitest `describe` whose title starts with `Property <N>:`. Each is tagged `Feature: nibbler-workflow-tuning, Property {number}: {title}`.

## Tasks

- [x] 1. Confirm the prerequisites and the owner's answers
  - [x] 1.1 Confirm that the LocalServer version floor for the `nibbler_inference` node exists
    - It exists, beside the floors of the other features: `NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS` in `edge-cv-portal/backend/functions/workflow_packaging.py` and `nibbler_inference_feature_floor_for` in `edge-cv-portal/backend/functions/deployments.py`, configured per deployment as `nibblerInferenceMinLocalServerVersions`.
    - _Requirements: 10.1_
  - [x] 1.2 Record the owner's answers to the seven questions
    - The owner confirmed the seven picks on 2026-12-26 with the words "rec all". The section "Decisions of the owner" of the requirements document records each answer, who gave it and what it changed. Answers 1, 2 and 5 differ from what the first version of this spec was written to; the requirements, the design and the tasks below are rewritten for them.
    - _Requirements: 4.5, 5.12, 6.6, 2.5, 2.11, 7.1, 9.2_

- [x] 2. Shared rule, fingerprint and frontend port
  - [x] 2.1 Teach the rule the third node type
    - In `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/anomaly_invocation.py`: add `NODE_TYPE_NIBBLER_INFERENCE = "nibbler_inference"` beside the two type ids, make `INSPECTION_NODE_TYPES` the tuple of the three, and let the `llm_inference` branch of `is_anomaly_mode` take the new type. Bring the docstring of `is_anomaly_mode` up to date. `is_tunable_node` is not edited.
    - In `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/nibbler_invocation.py`: import the constant from `.anomaly_invocation` in place of the local definition, keep it importable from the module, and correct the docstring paragraph that says the node is not an Inspection_Node. Leave `is_nibbler_anomaly_mode` as it is.
    - _Requirements: 1.1, 1.2, 1.4, 1.5_
  - [x] 2.2 Re-vendor the package
    - Run `src/backend/workflow_engine/vendor/re_vendor.sh`; `diff -r edge-cv-portal/backend/layers/workflow_core/python/workflow_core src/backend/workflow_engine/vendor/workflow_core -x __pycache__` prints nothing.
    - _Requirements: 1.7_
  - [x] 2.3 Write the property test of the rule and move the layer pins
    - **Property 1: One tunable classification, three node types**
    - **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5**
    - A new file `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_tunable_rule.py`: Hypothesis over `anomaly_mode` and `answer_format` values; `is_tunable_node("nibbler_inference", v, f)` equals `is_nibbler_anomaly_mode(v)` and `is_anomaly_mode("nibbler_inference", v)`; the answers for the two existing types equal a copy of the pre-feature rule kept in the test.
    - Moved pin: the class `TestNotATunableNode` of `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_invocation.py` pins "not tunable". Its three tests state the new answers: tunable in anomaly mode, `answer_format` ignored, three entries in `INSPECTION_NODE_TYPES`. `TestPureModule` stays and passes.
  - [x] 2.4 Extend the published case table
    - Moved pin: in `edge-cv-portal/backend/tests/test_property_anomaly_invocation_eligibility.py`, a row for `nibbler_inference` in the case table after the `llm_inference` row, the Nibbler branch in the restatement, and three Inspection_Node types in the contract text and in the guards. Regenerate `edge-cv-portal/backend/tests/fixtures/anomaly_tuning_eligibility_cases.json` with the file's own switch `DDA_WRITE_ELIGIBILITY_FIXTURE=1`. The diff of the fixture shows added cases, `inspectionNodeTypes` and the contract text, and no changed case.
    - Moved pin: `edge-cv-portal/backend/tests/fixtures/inspection_tuning_cases.json` is derived from that table by `edge-cv-portal/backend/tests/test_property_tuning_inspection_format.py`, which crosses each case with seven `answer_format` values. Regenerate it too, with that file's switch `DDA_WRITE_INSPECTION_TUNING_FIXTURE=1`. Its diff shows added cases only: for a Nibbler node every `answer_format` value has the expectation of the eligibility table. The test file is not edited.
    - _Requirements: 1.3, 1.6_
  - [x] 2.5 Port the rule to the frontend
    - In `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.ts`: `NODE_TYPE_NIBBLER_INFERENCE`, the third entry of `INSPECTION_NODE_TYPES`, the `isAnomalyMode` branch, a new exported helper `isDeviceScoredNodeType(nodeType)`, and the header comment.
    - Moved pin: `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts` reads the regenerated fixture. Its restatement, its guards and the expected `inspectionNodeTypes` take the third type, and it gains a check of the helper. Its lookup of the literals `true` and `false` is made safe against the drawn string `__proto__`, which made the test fail now and then before this feature.
    - _Requirements: 1.5, 1.6, 1.8_
  - [x] 2.6 Add the fingerprint of the Prompt_Set
    - **Property 13: One fingerprint for one request** (the function)
    - **Property 11: Nothing changes for the other node types** (the layer)
    - **Validates: Requirements 4.4, 6.3, 9.3**
    - In `anomaly_invocation.py`: `fingerprint_payload(payload)` after `prompt_fingerprint`, which is not edited. In `nibbler_invocation.py`: `nibbler_prompt_fingerprint(prompt_set)` after `resolve_nibbler_reasoning_effort`, with no new top-level import. Re-vendor (task 2.2).
    - In the test file of task 2.3: for `nibbler_prompt_fingerprint`, absent equals default for `max_tokens` and `reasoning_effort`, a blank system prompt equals none, `prompt` and `prompt_template` are one field, and a change of one resolved field changes the fingerprint; for `prompt_fingerprint`, digests pinned as literals, a `reasoning_effort` key is ignored, and `fingerprint_payload` of the three-field payload equals it.

- [x] 3. Device export
  - [x] 3.1 Extract the request path of the processor
    - In `src/backend/workflow_engine/nibbler_inference.py`: the new exceptions `NibblerConnectError` and `NibblerInvocationFailed(reason, connect_failed=False)`, the new function `no_verdict_reason(text)`, and the new function `invoke_nibbler(invocation, parameters, invoker=None, notice_sink=None)` returning `(answer, mask)`, cut out of `NibblerInferenceProcessor._run_one` as the design describes; `_run_one` calls them. No result, log line or request changes.
    - `test/backend-test/workflow_engine/test_nibbler_inference_processor.py` passes unchanged, the import-surface case included. No test file changes in this task.
    - _Requirements: 3.7, 5.13, 11.2_
  - [x] 3.2 Add the export function with the key check
    - In `src/backend/workflow_engine/tuning/sample_export.py`: `sample_holds_key(holds_key, answer, snippet)` and `export_nibbler_sample(context, node_id, invocation, parameters, answer, metadata=None, verdict=None, parse_error=None, holds_key=None, exporter=None)` beside `export_llm_sample`, with node type `nibbler_inference`, the fingerprint `nibbler_prompt_fingerprint(parameters)`, and the skip of a sample whose answer or metadata snippet holds the key, logged at INFO without the key. Name the third node type in the module docstring.
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.8, 2.9, 2.11_
  - [x] 3.3 Call the export from the processor
    - In `src/backend/workflow_engine/nibbler_inference.py`: `process(..., export_context=None)`; `_export_sample(...)` with the import of `export_nibbler_sample` inside the function, the `holds_key` made from the mask, and a contained failure; the two calls in the anomaly-mode branch of `_run_one`, with the verdict or with the node's reason for an answer without one.
    - _Requirements: 2.1, 2.5, 2.6, 2.7, 2.10, 2.11_
  - [x] 3.4 Pass the export context from the executor
    - In `src/backend/workflow_engine/pipeline_executor.py`, in the Nibbler block of `execute`: add `**self._export_context_kwargs(self._nibbler_processor, self._export_context(registration, execution_id))`.
    - Moved pin: write the file's new sha256 into `test/backend-test/csi_nvargus_optional/goldens/backend_csi_consumers_sha256.json`, and say in the commit which hash moved and why.
    - _Requirements: 2.1_
  - [x] 3.5 Write the export tests
    - **Property 2: An answered anomaly-mode invocation with a picture exports exactly what was sent**
    - **Property 3: Export is inert when unconfigured and contained when it fails**
    - **Property 8: The key appears nowhere** (device export side)
    - **Property 13: One fingerprint for one request** (the live sample)
    - **Validates: Requirements 2.1 to 2.11, 4.4, 9.4, 11.1**
    - A new file `test/backend-test/workflow_engine/test_nibbler_tuning_sample_export.py`, with the stand-in and a recording exporter: one sample for an answered anomaly-mode binding with a picture, with the exact bytes, after downscaling too; the reference; the verdict; the node's reason for an answer without a verdict; nothing in freeform mode, with `send_images` off, with an unfed `in` port and for each failure before the answer; the sidecar's key set equals that of an `llm_inference` sample; `reasoning_content` is absent; the fingerprint equals `nibbler_prompt_fingerprint` of the binding's parameters; with a key file, the key is in no sidecar, object or log line; an answer or a snippet that contains the key exports nothing and logs the INFO line; results, requests and the node's log lines are equal without a context, with a context and no exporter, with an exporter, and with an exporter that raises; importing the module loads no `workflow_engine.tuning` module.
    - Moved pin: one test is added to `test/backend-test/workflow_engine/test_nibbler_executor_wiring.py`: a processor whose `process` takes `export_context` gets the run's export context. No existing test of the file changes.

- [x] 4. Device score job
  - [x] 4.1 Read the node type and resolve the four fields
    - In `src/backend/workflow_engine/tuning/job_runner.py`: `JobManifest.node_type` from `nodeType`, default `llm_inference`; `JobRunner.__init__(..., nibbler_invoker=None)`; `registered_parameters(workflow_id, node_id, node_type=...)`; `resolve_parameters` sends a Nibbler manifest to the new method `_resolve_nibbler_parameters`, which reads the Candidate's four fields under both spellings, applies a field only when its value is not null, and requires no `modelName`. Every other manifest takes the existing lines.
    - _Requirements: 3.5, 3.6, 3.10_
  - [x] 4.2 Replay through the node's transport
    - The new method `_replay_nibbler(sample, repeat, parameters, node_id)` returns `(outcome, connect_failed)` and follows the six steps of the design: sample bytes, `render_prompt`, `build_nibbler_invocation`, `invoke_nibbler`, the outcome fields with the masked raw answer, `parse_verdict` and `categorize_outcome` with the node's reason for an answer without a verdict. `_replay` is not edited; `_execute` calls the new method for a Nibbler manifest.
    - _Requirements: 3.4, 3.7, 3.8, 3.9, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9, 5.11, 11.2_
  - [x] 4.3 Report progress by time for Nibbler jobs
    - In `_execute`: for a Nibbler manifest, flush the pending batch when it holds 20 outcomes or when `NIBBLER_JOB_REPORT_INTERVAL_SEC = 120` seconds have passed since the job started or since the last flush, by the injected monotonic clock. Local-node jobs keep the count-only rule and call the clock no more often than today.
    - _Requirements: 5.10, 9.2_
  - [x] 4.4 Stop early when the server cannot be reached
    - In `_execute`, for a Nibbler manifest: count the consecutive Connect_Failures, back to zero after any other outcome. At `NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES = 5` flush the pending batch, log an ERROR line, report the job `failed` with `stopped after 5 consecutive failures to connect to the Nibbler server; the last one: <reason>` and `done` and `total` as they stand, and send nothing more.
    - _Requirements: 5.12, 5.13_
  - [x] 4.5 Write the score-job tests
    - **Property 4: Replay equals run**
    - **Property 5: The replay's settings are layered in one order**
    - **Property 6: Every failure is one outcome with the node's reason, and the job completes**
    - **Property 7: Progress is reported within the silence limit**
    - **Property 8: The key appears nowhere** (score job side)
    - **Property 11: Nothing changes for the other node types** (the Job_Runner)
    - **Property 12: The early stop**
    - **Property 13: One fingerprint for one request** (over the parity fixture)
    - **Validates: Requirements 3.4 to 3.10, 4.4, 5.1 to 5.13, 11.1, 11.2**
    - A new file `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py`, with the stand-in and the fake S3 and shadow of `test/backend-test/workflow_engine/test_tuning_job_runner_unit.py`: the recorded request of a replay equals the recorded request of a processor run with the same settings and frames; the layering, in either spelling; the registered `base_url`, `model` and `api_key_file` win over the manifest's; each row of the design's replay table gives its category and text; one outcome per unit, at most one request per outcome, and a `completed` job; five consecutive failures to connect end the job as `failed`, with the five outcomes written and no request after them, and four, a success and four more do not; with a fake clock, slow samples are reported within 900 seconds; the key is in no outcome batch, shadow report or log line, and a raw answer that repeats it is masked; a manifest without `nodeType` and one for `llm_inference` go to the local invoker; over the parity fixture of task 7.5, the manifest the Portal wrote resolves to the Candidate's four fields, and the fingerprint of the resolved settings is the Candidate's.

- [x] 5. Backfill
  - [x] 5.1 Read the nibbler section
    - In `src/backend/workflow_engine/tuning/backfill.py`: the two table entries for `nibbler_inference`; the metadata snippet for both device-scored types; the fingerprint `nibbler_prompt_fingerprint` for a Nibbler node; `build_sample` returns no sample and `missing_input` for a Nibbler node with `send_images` off; and the new skip reason `SKIP_ANSWER_HOLDS_API_KEY` for an execution whose answer or metadata contains the key of a readable Key_File, defined outside the tuple `SKIP_REASONS`. The marker rule stays.
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8_
  - [x] 5.2 Write the backfill tests
    - **Property 9: Backfill pairs a Nibbler run by the local node's rules**
    - **Property 13: One fingerprint for one request** (the backfilled sample)
    - **Property 11: Nothing changes for the other node types** (the Backfill)
    - **Validates: Requirements 4.4, 6.1 to 6.8**
    - A new file `test/backend-test/workflow_engine/test_nibbler_tuning_backfill.py`: a registration with a Nibbler node in anomaly mode and executions with a verdict, with an error, with a missing frame and with a reference frame; a node in freeform mode; a node with `send_images` off; an answer that contains the key; a second start; the fingerprint of the backfilled sample; a Bedrock node and a local node, which keep their fingerprint and are neither skipped for `send_images` nor compared with a key.

- [x] 6. Checkpoint: the device suites
  - Run `PYTHONPATH=src/backend:test/backend-test python3.9 -m pytest test/backend-test/workflow_engine -q -p no:cacheprovider --continue-on-collection-errors -rfE` from the repository root and compare with the result of the commit before task 2. No case that passed there may fail. On the development host used for the node, three cases of `test/backend-test/workflow_engine/test_clip_engine_wiring.py` fail (they need Python 3.10) and `test/backend-test/workflow_engine/test_mqtt_publish_retain.py` does not collect (no `awsiot` package); both exist before this feature.
  - Run `python3.9 -m pytest test/backend-test/csi_nvargus_optional/test_preservation_csi_surface.py -q -p no:cacheprovider --noconftest` and `PYTHONPATH=src/backend:test/backend-test python3.9 -m pytest test/backend-test/test_py310_compat.py -q -p no:cacheprovider`.
  - Ask the owner when a failure is not explained by this plan.

- [x] 7. Portal backend
  - [x] 7.1 Prompt setting, model and device mode
    - In `edge-cv-portal/backend/functions/workflow_tuning.py`: the imports; `DEVICE_SCORED_NODE_TYPES`; `prompt_key_for` returns `prompt_template` for both device-scored types; `node_model` returns the stripped `model` or `NIBBLER_DEFAULT_MODEL` for a Nibbler node; `start_score_run` chooses `MODE_DEVICE` for both device-scored types. `build_job_manifest` is not edited.
    - _Requirements: 3.1, 3.2, 3.3, 4.1, 7.2, 7.6_
  - [x] 7.2 The fourth candidate field
    - For a Nibbler node only: `prompt_set_of_node`, `put_baseline_candidate` and `candidate_summary` carry `reasoningEffort`; `node_view` adds `reasoningEfforts` and `defaultMaxTokens`; `validate_prompt_set` uses 1024 for an empty `maxTokens` and reads, defaults and checks the thinking level (`INVALID_REASONING_EFFORT`); `create_candidate` and `update_candidate` store it; `candidate_fingerprint` uses `nibbler_prompt_fingerprint`; `invocation_parameters` lays the level over as `reasoning_effort`, which is how the manifest gets it; `patch_prompt_set` writes `reasoning_effort` only when the level changes; and the new helper `add_reasoning_effort` at the three places that build a Prompt_Set from a Candidate.
    - _Requirements: 3.3, 4.2, 4.3, 4.4, 4.5, 4.10, 8.1, 8.2, 8.3, 8.4, 8.5_
  - [x] 7.3 Preview and warnings
    - `build_preview`: the Nibbler branch with `build_nibbler_invocation`, the parameters without `base_url`, the unrendered template and the placeholder picture; it returns the thinking level too. `preview_candidate`: the warning `reasoning_effort_shares_max_tokens` when the previewed level is not `off` and the previewed `maxTokens` is below 1024.
    - _Requirements: 4.6, 4.7, 4.8, 4.9_
  - [x] 7.4 Messages
    - The three `NODE_NOT_TUNABLE` messages end with `tuning needs a Bedrock node in anomaly mode or inspection format, or a VLM node or a Nibbler node in anomaly mode`. The module docstring names the Nibbler node where it describes apply and the device path.
    - Moved pin: `NOT_TUNABLE_MESSAGE` of `edge-cv-portal/backend/tests/test_property_tuning_inspection_format.py` takes the new ending.
    - _Requirements: 7.5_
  - [x] 7.5 Write the Portal backend tests and the parity fixture
    - **Property 8: The key appears nowhere** (Portal side)
    - **Property 10: Applying changes exactly four settings**
    - **Property 11: Nothing changes for the other node types**
    - **Property 12: The early stop** (Portal side)
    - **Property 13: One fingerprint for one request** (the baseline)
    - **Validates: Requirements 3.1, 3.2, 3.3, 4.1 to 4.10, 5.14, 7.2, 7.5, 7.6, 8.1 to 8.5, 9.1**
    - A new file `edge-cv-portal/backend/tests/test_tuning_nibbler.py`, with the harness of `edge-cv-portal/backend/tests/test_tuning_score_runs.py`: the overview lists the node with its model; a session and its Baseline_Candidate of four fields, with `reasoningEfforts`, `defaultMaxTokens`, the bounds of `max_tokens`, the key file path and no key; Candidates created with a level, without one, with an unknown one and with an empty `maxTokens`; the preview's texts, a preview with an unusable `base_url`, the older warnings, and the thinking warning on both sides of its threshold; a score run is a Device_Score_Job whose manifest equals the design's data model, and no Bedrock client is built; the eligibility refusals; a reported `failed` with the reason of the Early_Stop ends the run as failed with the partial summary; apply writes four settings and nothing else, an equal Prompt_Set gives an identical document, an absent `reasoning_effort` is written only for another level, and a node switched to freeform mode is refused; a Bedrock session and a local-node session have no `reasoningEffort`, `reasoningEfforts` or `defaultMaxTokens` in any response, ignore the field in a body, and keep 256 for an empty `maxTokens`; the baseline's fingerprint is the Nibbler_Fingerprint.
    - A new file `edge-cv-portal/backend/tests/fixtures/nibbler_tuning_job_parity.json`, written by that test with the switch `DDA_WRITE_NIBBLER_TUNING_PARITY_FIXTURE=1` and read by the device test of task 4.5.
    - Run every existing `test_tuning_*.py` and `test_property_tuning_*.py` file of `edge-cv-portal/backend/tests`, one file per process.

- [x] 8. Portal frontend
  - [x] 8.1 Type, label and messages
    - `edge-cv-portal/frontend/src/pages/workflow-tuning/types.ts`: `TuningNodeType` gains `'nibbler_inference'`, and the optional fields of the thinking level. `edge-cv-portal/frontend/src/pages/workflow-tuning/AnomalyTuningOverview.tsx`: `nodeTypeLabel` returns `Nibbler (local server)`; `NO_TUNABLE_WORKFLOWS_MESSAGE`, the header description and the empty state name the node. `edge-cv-portal/frontend/src/pages/workflow-tuning/ApplyTab.tsx` and `edge-cv-portal/frontend/src/pages/workflow-tuning/WorkflowTuningLanding.tsx`: the texts that list the tunable kinds, and for a Nibbler session a note and a confirmation sentence of the Apply tab that name four settings. `edge-cv-portal/frontend/src/pages/UseCases.tsx`: the description of tuning sample export names the Nibbler node.
    - Moved pin: five of the seven texts of `edge-cv-portal/frontend/src/pages/workflow-tuning/tuningTexts.inspection.test.tsx`.
    - _Requirements: 7.1, 7.5, 7.8, 9.5_
  - [x] 8.2 Score runs and candidates with the thinking level
    - `edge-cv-portal/frontend/src/pages/workflow-tuning/ScoreRunsTab.tsx`: `deviceMode` from `isDeviceScoredNodeType`; the header description and the Device field description in a Nibbler wording, with the sentence on the early stop. `edge-cv-portal/frontend/src/pages/workflow-tuning/CandidatesTab.tsx`: the `Prompt template` label and its description for both device-scored types; for a Nibbler node the field `Thinking (reasoning_effort)` with the node's levels, `reasoningEffort` in the bodies of save and duplicate, the level in the preview, the node's default for an empty `max_tokens`, and the thinking warning. `edge-cv-portal/frontend/src/pages/workflow-tuning/promptPreview.ts`: `projectMaxTokens` with a default argument, and the new `thinkingDraftWarning`.
    - _Requirements: 4.9, 7.3, 7.4, 7.7_
  - [x] 8.3 Write the frontend tests
    - **Property 11: Nothing changes for the other node types** (the Tuning_UI)
    - **Validates: Requirements 9.5**
    - A new file `edge-cv-portal/frontend/src/pages/workflow-tuning/nibblerTuning.test.tsx`: the type label; for a Nibbler node the `Prompt template` label, the thinking field with the node's levels, `reasoningEffort` in the bodies of save and duplicate, the thinking level and the warning in the preview, the device picker and its texts, and the Apply tab's texts; for a Bedrock node and a VLM node no thinking field, bodies without `reasoningEffort`, and the texts of today.
    - Run `npx vitest run src/pages/workflow-tuning` and `npx tsc --noEmit -p tsconfig.json` in `edge-cv-portal/frontend`.
    - _Requirements: 7.1, 7.3, 7.4, 7.5, 9.5_

- [x] 9. Documents
  - [x] 9.1 User guide and changelog
    - `docs/user-guide/09-workflow-tuning.md`: the lead paragraph and the prerequisite, the type label in 9.1, the row for the thinking level and the default of an empty `max_tokens` in the Candidates table, the Device row of the score run table, four settings in the Apply paragraph, and a list "Nibbler Inference nodes" in 9.2 (the server runs with the node's model loaded during a score run; a run stops after five failures to connect in a row and keeps the outcomes it has; the four candidate fields and the thinking warning; the key file stays on the device, and a sample whose answer contains the key's text is not exported; a text-only node exports nothing; a backfill that already ran is not run again; which LocalServer release exports and scores).
    - `docs/user-guide/08-workflows.md`: in the Nibbler subsection, the bullet "The answer" drops the sentence that Workflow Tuning does not cover the node and links to chapter 9.
    - `docs/user-guide/02-use-cases.md`: the row "Tuning sample export" names the Nibbler node, as the Use Cases page does (task 8.1).
    - `edge-cv-portal/CHANGELOG.md`: a new first entry under Unreleased. It states what was not tested on the day of its commit, and that it replaces the earlier entry's sentence that Workflow Tuning does not cover the node.
    - _Requirements: 7.8, 10.3_

- [ ] 10. Final verification
  - [x] 10.1 Run every suite the change touches, beside the base
    - Layer: `python -m pytest tests -q -p no:cacheprovider` in `edge-cv-portal/backend/layers/workflow_core`, Python 3.11.
    - Portal backend: every file of `edge-cv-portal/backend/tests`, one file per process, compared file by file with the result of the commit before task 2.
    - Device: the commands of task 6, and the other folders of `test/backend-test`.
    - Mirror: the `diff -r` of task 2.2 prints nothing.
    - Portal frontend: the commands of task 8.3, and the whole vitest suite of `edge-cv-portal/frontend`.
    - Security audits: `python3.9 test/backend-test/security/repo_audit.py`, `python3.9 test/backend-test/security/secrets_audit.py` and `python3.9 test/backend-test/security/dependency_audit.py` exit 0; `python3.9 .github/scripts/check_windows_paths.py` and `python3 .github/scripts/check_tracked_credentials.py` exit 0.
    - No case that passes at the commit before task 2 may fail, and every property of the design has a test that passes.
    - Done on 2026-12-27 on a development host (aarch64, no GPU; Python 3.11 for the layer and the Portal backend, Python 3.9 for the device suites and the audits, node 20 for the Portal frontend), at the commit before the one that ticks this box, which differs from it in this file only. Every suite ran from a clean tree, the Portal backend one test file per process.
    - Results: layer 2631 passed and 1 skipped. Portal backend 598 files, 580 of them with exit code 0. Device, `test/backend-test/workflow_engine`: 4994 passed, 14 skipped, 3 failed and one file that does not collect, the four that task 6 names. The other folders of `test/backend-test`: 45 units, 25 with exit code 0. The steps of the workflow "Build gate suites" that need no image, `.github/scripts/check_tracked_credentials.py` among them: 26 of 26 with exit code 0. Mirror: no difference. `test/backend-test/csi_nvargus_optional/test_preservation_csi_surface.py` 21 passed, `test/backend-test/test_py310_compat.py` 3 passed. Portal frontend: the folder of task 8.3 has 16 test files and 203 tests, the whole suite 294 test files and 3177 tests, all passed, and the type check exits 0. The six audit scripts of `test/backend-test/security` and `.github/scripts/check_windows_paths.py` exit 0.
    - Beside the base, which is the branch right after it took `main` in for the second time and holds tasks 1 and 2: no case, file, unit, step or test that passes there fails or is missing. The 18 Portal backend files without exit code 0, none of them a file of the tuning path, and the 20 device units without it are the same on both sides, with the same counts. The result has 373 cases more (236 of the device, 105 of the Portal backend, 32 of the Portal frontend), and none of them fails.
    - Beside the commit before task 2: the same holds for the layer, the device suites, the gate steps and the Portal frontend, with the 30 layer cases and the 3 frontend cases of task 2 among the added ones. Of the Portal backend's cases at that commit nine are not in the result, and none of them fails. They are tests that `main` itself renamed, removed or numbered again in what the branch took in after task 2: five on the refusal of stream cameras for `arm64_nvidia`, which `main` now packages, one whose id quotes a line of `edge-cv-portal/infrastructure/lib/compute-stack.ts`, and three of `edge-cv-portal/backend/tests/test_docs_manifest_examples.py` whose ids hold line numbers of `README.md`. No commit of this feature touches their files.
    - Properties: each of the 13 has passing tests that are named for it, in the six test files this feature added and in `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts`: Property 1 has 19 cases, 2 has 31, 3 has 7, 4 has 3, 5 has 21, 6 has 23, 7 has 4, 8 has 21, 9 has 50, 10 has 10, 11 has 50, 12 has 18 and 13 has 60. None of them failed or was skipped.
    - Not run, because the change touches none of their files: the suite of the device web UI, the suite of the CDK project, the test sandbox and the bats suite of the deploy scripts.
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 10.5, 11.3_
  - [x] 10.2 Run the export and a score job against a real Nibbler server
    - The device's export code and score-job code of the branch, run where a real Nibbler server answers: an anomaly-mode invocation with a picture exports a sample; a score job replays at least two Candidates that differ in `reasoning_effort` over the exported samples and records an outcome for each sample; a job against an address where nothing listens ends by the Early_Stop.
    - When it is done, record here the model, the kind of host in general words, the date, and what the run did not cover. No device name, host name, address or other access value goes into this file.
    - Done on 2026-12-27 against Qwen4-35B-A3B (the server's model `qwen4-35b-a3b-nibbler`, without an API key), on an arm64 host with an NVIDIA GPU that runs DDA inside WSL. What ran is the device code of this commit: the 34 files that an import of the export code and the score-job code loads, each compared by its sha256 with the commit before it ran. They ran under the host's Python 3.12 without third-party packages, outside the LocalServer's container. The processor got the document the compiler emits for a node with the settings the Workflow Builder writes (Thinking_Level `high`, `max_tokens` 1024), Anomaly_Mode and a one-sentence rule. The Sample_Export and the Job_Runner got a store and a shadow that keep everything on the host, through the arguments the code has for them.
    - Export: fourteen invocations with a picture were answered, and each exported exactly one Tuning_Sample with node type `nibbler_inference`, the picture's bytes and the Nibbler_Fingerprint of the binding's settings. Twelve carry a verdict. Two carry the node's reason for an answer without a verdict: the model wrote prose after the verdict object, and the Verdict_Parser does not read such an answer when the prose holds another closing brace. This feature does not change the Verdict_Parser.
    - Score job: three times, a job for the node's own Prompt_Set (`high`) and a job for a Candidate that differs in `reasoning_effort` only (`off`), each over four exported samples. Every job was reported `completed` at 4 of 4 and wrote one Sample_Outcome with a category for each sample. The requests of the first carried `high`, those of the second `none`.
    - Early_Stop: a job of six planned invocations against an address where nothing listens was reported `failed` at 5 of 6 with the reason of Requirement 5.12, after its five outcomes were written as `invocation_error`. No sixth request was made.
    - Not covered by this run: a server with an API key; Mistral 5 Nano; a run inside a LocalServer from a built component (task 10.3); a real Sample_Store and a real device shadow; the node's registered settings laid over a manifest's; the Portal, whose manifest was written by its rules and compared with the committed parity fixture; the Backfill; a reference picture and a metadata snippet.
    - _Requirements: 10.6_
  - [ ] 10.3 Run the feature on a device from a built component
    - Needs the owner: a LocalServer built from the branch and a Portal deployed from it, a device that reaches a Nibbler server, and tuning sample export enabled for the use case. With a deployed workflow that holds a Nibbler node in anomaly mode: a run exports one sample and the backend stays healthy; the backfill exports the earlier runs once; the Portal lists the node as `Nibbler (local server)`, and a session's baseline shows four fields; a score run of the baseline and of a Candidate that differs in `reasoning_effort` runs on the device and its outcomes arrive; with the server stopped during a run, the run ends as failed after five failures to connect, and a new run can be started; a run with a long `timeout_s` is not ended by the Portal's 15 minutes of silence; apply saves a version with the four settings, and the deployed node runs with them; a Bedrock session and a local-node session on the same device behave as before. Record what was run and against which model. State as not validated whatever was not run: Mistral 5 Nano, a server with an API key.
    - _Requirements: 10.2, 10.4_

## Notes

- Every design property has a test task: Property 1 in 2.3 to 2.5; Properties 2 and 3 in 3.5; Properties 4 to 7 in 4.5; Property 8 in 3.5, 4.5 and 7.5; Property 9 in 5.2; Property 10 in 7.5; Property 11 in 2.6, 4.5, 5.2, 7.5 and 8.3 and in the unchanged existing files run by tasks 6 and 10.1; Property 12 in 4.5 and 7.5; Property 13 in 2.6, 3.5, 4.5, 5.2 and 7.5.
- Baseline-pinned files: only `src/backend/workflow_engine/pipeline_executor.py` (task 3.4). `.kiro/steering/builds.md` asks that the commit names the hash that moved.
- No test of the suites needs a GPU, a Nibbler server, AWS or the network. Task 10.2 is a run by hand and no test of a suite.
- A LocalServer that has the node and not this feature exports no Nibbler samples, so the Portal never offers it for a score run.
- Before task 9.1 the user guide and the CHANGELOG entry of the node said that Workflow Tuning does not cover the node. Task 9.1 changed the guide and added the CHANGELOG entry of this feature, which says that it replaces that sentence; the node's entry keeps the sentence, as history.
- `.kiro/steering/builds.md` asks that a change of device code runs on a device from a built component before it is committed. Tasks 3, 4 and 5 are committed after the suites ran them on a development host, their commits say so, and task 10.3 is where the run on a device is recorded.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.2"] },
    { "id": 1, "tasks": ["2.1", "3.1"] },
    { "id": 2, "tasks": ["2.3", "2.4", "7.1"] },
    { "id": 3, "tasks": ["2.5", "2.6", "7.4"] },
    { "id": 4, "tasks": ["2.2", "7.2"] },
    { "id": 5, "tasks": ["3.2", "4.1", "7.3"] },
    { "id": 6, "tasks": ["3.3", "4.2", "5.1", "7.5", "8.1"] },
    { "id": 7, "tasks": ["3.4", "4.3", "4.4", "5.2", "8.2"] },
    { "id": 8, "tasks": ["3.5", "4.5", "8.3"] },
    { "id": 9, "tasks": ["6", "9.1"] },
    { "id": 10, "tasks": ["10.1", "10.2"] },
    { "id": 11, "tasks": ["10.3"] }
  ]
}
```
