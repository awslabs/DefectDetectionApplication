# Implementation Plan: Workflow Tuning for the Nibbler Inference node

## Overview

The tasks follow the design in dependency order: the shared rule, its fingerprint and its frontend port, the device export, the device score job, the backfill, the Portal backend, the Portal frontend, the documents, and the verification. The owner asked for the implementation on 2026-12-26. On 2026-12-27 a review left seven findings, and the owner answered the five that needed a decision: the sub-tasks 1.3, 3.6, 4.6, 4.7, 7.6, 8.4 and 9.2 are the work of those answers. On 2026-12-29 the owner answered the five findings of a second review: the sub-tasks 1.4, 3.7, 4.8, 4.9, 8.5 and 9.3 are the work of those answers. On 2026-12-30 the owner answered the two findings of a third review: the sub-tasks 1.5, 4.10 and 9.4 are the work of that answer. The boxes record what is done: a ticked box is done at the commit that holds this file, an open box is not. The box of a task with sub-tasks is ticked together with the last of its sub-tasks.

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
  - [x] 1.3 Record the owner's answers on the review's findings
    - A review of 2026-12-27 left seven findings, none of them blocking. The owner confirmed the picks for the five that needed a decision, F1, F2, F3, F4 and F6, on 2026-12-27 with the words "rec all for tuning findings". The section "Decisions of the owner" of the requirements document records each finding, the answer, who gave it and what it changed, and the readings that the answers left to the document. The requirements and the design are rewritten for the answers, and the tasks 3.6, 4.6, 4.7, 7.6, 8.4 and 9.2 below are their work. F5 and F7 needed no decision and are closed by the rebuild of the branch on `main`.
    - _Requirements: 2.11, 3.5, 3.11, 6.8, 7.9, 7.10_
  - [x] 1.4 Record the owner's answers on the second review's findings
    - A second review of 2026-12-27 left five findings, R1 to R5, none of them blocking. The owner confirmed the picks for all five on 2026-12-29 with the words "rec all". The section "Decisions of the owner" of the requirements document records each finding, the answer, who gave it and what it changed, and the readings that the answers left to the document; one of them is a working choice of the orchestrator that the owner has not confirmed. The requirements and the design are rewritten for the answers, and the tasks 3.7, 4.8, 4.9, 8.5 and 9.3 below are their work. R4 corrects a record that is not a file of the repository.
    - _Requirements: 2.11, 3.5, 3.11, 3.12, 6.8, 7.3_
  - [x] 1.5 Record the owner's answer on the third review's findings
    - A third review of 2026-12-30 left two findings, V1 and V2, none of them blocking, both about the reason of Requirement 3.11 for a device that holds registrations of the workflow and runs none of them. The owner answered them on 2026-12-30 with the word "go": the reason of its own stays, with its fix-it sentence first, the newest three versions named and the others counted, and a device whose versions were all removed gets the reason of a node that is not registered. The section "Decisions of the owner" of the requirements document records each finding, the answer, who gave it and what it changed, and the readings that the answer left to the document; that section now records the working choice of 2026-12-29 as confirmed. Requirement 3.11 and the design are rewritten for the answer, and the tasks 4.10 and 9.4 below are its work.
    - _Requirements: 3.11_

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
  - [x] 3.6 Compare numbers with the key as well
    - Finding F3 of the review. In `src/backend/workflow_engine/tuning/sample_export.py`, `sample_holds_key` asks about an `int` or a `float` that is not a `bool` as `json.dumps(value)`, the text the sidecar writes for it: where it stands as the answer, as a value or in a list of the metadata snippet, or as a key. A `bool` and `None` are not asked. `export_nibbler_sample` and the Backfill's `build_sample` call the function and are not edited.
    - **Property 8: The key appears nowhere** (device export side)
    - **Property 9: Backfill pairs a Nibbler run by the local node's rules**
    - **Validates: Requirements 2.11, 6.8**
    - In `test/backend-test/workflow_engine/test_nibbler_tuning_sample_export.py`: the test of the function asks about numbers; a run whose recorded metadata holds a number with the digits of a key made of digits exports nothing and logs the INFO line; the property test also draws keys made of digits and a number of the metadata that holds one. In `test/backend-test/workflow_engine/test_nibbler_tuning_backfill.py`: an execution whose recorded metadata holds such a number, or whose answer was recorded as one, is skipped under `answer_holds_api_key`. In both files a number that does not hold the key's digits is exported as the number it is. A dummy key made of digits has 16 digits.
    - _Requirements: 2.11, 6.8_
  - [x] 3.7 Compare the verdict's confidence with the key as well
    - Finding R3 of the second review. In `src/backend/workflow_engine/tuning/sample_export.py`, `sample_holds_key` gains a last argument `verdict` and asks about its `confidence` as the text the sidecar writes for it; `export_nibbler_sample` passes its verdict, and its INFO line names the verdict. In `src/backend/workflow_engine/tuning/backfill.py`, `build_sample` passes the verdict it records.
    - **Property 8: The key appears nowhere** (device export side)
    - **Property 9: Backfill pairs a Nibbler run by the local node's rules**
    - **Validates: Requirements 2.11, 6.8**
    - In `test/backend-test/workflow_engine/test_nibbler_tuning_sample_export.py`: an answer whose verdict's confidence holds the digits of a key made of digits exports nothing and logs the INFO line, also when the answer writes the number in another notation than the sidecar does; the test of the function asks about the confidence and not about `is_anomalous`; the property test draws a behaviour in which the confidence holds the key. In `test/backend-test/workflow_engine/test_nibbler_tuning_backfill.py`: such an execution is skipped under `answer_holds_api_key`, and a confidence without the key's digits is exported as it is.
    - _Requirements: 2.11, 6.8_

- [ ] 4. Device score job
  - [x] 4.1 Read the node type and resolve the four fields
    - In `src/backend/workflow_engine/tuning/job_runner.py`: `JobManifest.node_type` from `nodeType`, default `llm_inference`; `JobRunner.__init__(..., nibbler_invoker=None)`; `resolve_parameters` sends a Nibbler manifest to the new method `_resolve_nibbler_parameters`, which reads the Candidate's four fields under both spellings, applies a field only when its value is not null, and requires no `modelName`. Every other manifest takes the existing lines. Where the method takes the node's registered settings from is the work of task 4.6.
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
    - A new file `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py`, with the stand-in and the fake S3 and shadow of `test/backend-test/workflow_engine/test_tuning_job_runner_unit.py`: the recorded request of a replay equals the recorded request of a processor run with the same settings and frames; the layering, in either spelling; the registered `base_url`, `model` and `api_key_file` are the replay's, which task 4.6 made the only rule; each row of the design's replay table gives its category and text; one outcome per unit, at most one request per outcome, and a `completed` job; five consecutive failures to connect end the job as `failed`, with the five outcomes written and no request after them, and four, a success and four more do not; with a fake clock, slow samples are reported within 900 seconds; the key is in no outcome batch, shadow report or log line, and a raw answer that repeats it is masked; a manifest without `nodeType` and one for `llm_inference` go to the local invoker; over the parity fixture of task 7.5, the manifest the Portal wrote resolves to the Candidate's four fields, and the fingerprint of the resolved settings is the Candidate's.
  - [x] 4.6 Take the server, the model and the key file from the device's registration only
    - Finding F1 of the review. In `src/backend/workflow_engine/tuning/job_runner.py`: the constant `_NIBBLER_REGISTERED_ONLY_SETTINGS`; the new method `_registered_nibbler_settings(manifest)`, which makes the query of `registered_parameters`, is not contained and raises a `ValueError` with one reason for a node that no registration holds and another for registrations that cannot be read; `_resolve_nibbler_parameters` calls it first and leaves the manifest's `base_url`, `model` and `api_key_file` out. `registered_parameters` goes back to the text that `main` has. `run_job` is not edited: it reports such a job `failed` with `done` 0 and the reason.
    - **Property 5: The replay's settings are layered in one order**
    - **Property 4: Replay equals run**
    - **Property 11: Nothing changes for the other node types** (the Job_Runner)
    - **Property 13: One fingerprint for one request** (over the parity fixture)
    - **Validates: Requirements 3.5, 3.8, 3.10, 3.11**
    - In `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py`: a job of a test runs on a device that has the manifest's node registered, unless the test names another registration or none; a job on a device without a registration, with the node as another type, under another id or in freeform mode, or with registrations that cannot be read is reported `failed` at `done` 0 with its reason, sends no request and writes no batch; a registered node that leaves the three settings out gives the node's defaults and no key, whatever the manifest names; a request goes to the registered server and not to the manifest's; the request of a replay equals the request of a run with the key file of the registration; the local node's lookup has `main`'s signature and does not find a Nibbler node; over the parity fixture, which is not regenerated, a device without the node fails the manifest the Portal wrote.
    - _Requirements: 3.5, 3.11_
  - [x] 4.7 Lay the catalog's defaults under the replay's settings
    - Finding F2 of the review. In `src/backend/workflow_engine/tuning/job_runner.py`: `get_node_type` of the vendored catalog, the new function `_nibbler_catalog_defaults()`, and `_resolve_nibbler_parameters` starts from what it returns. `resolve_parameters` is not edited for any other manifest.
    - **Property 4: Replay equals run**
    - **Property 5: The replay's settings are layered in one order**
    - **Property 11: Nothing changes for the other node types** (the Job_Runner)
    - **Validates: Requirements 3.5, 3.7, 3.10**
    - In `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py`: a definition that leaves settings out is run as its compiled binding and replayed, and the two requests are equal, `temperature` and `top_p` included; the settings of a replay start from the 13 defaults of the catalog; over the parity fixture, the case with only the required settings resolves with the defaults; a job of a local node gets no default of a catalog.
    - _Requirements: 3.5_
  - [x] 4.8 Read only the registration that the device runs
    - Finding R1 of the second review, with the two tests of finding R2. In `src/backend/workflow_engine/tuning/job_runner.py`, `_registered_nibbler_settings` reads only the registrations with the status `registered`, and raises a reason of its own when the device holds registrations of the workflow and runs none of them. The query and its order stay. `registered_parameters` is not edited.
    - **Property 5: The replay's settings are layered in one order**
    - **Property 11: Nothing changes for the other node types** (the Job_Runner)
    - **Validates: Requirements 3.5, 3.10, 3.11**
    - In `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py`, over a device database and the real query: a node that only other workflows hold fails the job as not registered, and nothing is sent; of two registrations of the workflow the job reads the one that the device runs, also when a superseded one comes first in the order of the query, and of two that the device runs the newer one; with the device's own watcher over two version folders, a job takes the server of the version that the watcher registered and not of the one it superseded, and fails as not registered when that version holds the node in freeform mode; a device that holds the workflow only in registrations with the status `superseded`, `removed` or `invalid` fails the job with the reason of its own, at `done` 0 and without a request. The fake registration of the helper `registered` has the status `registered`.
    - _Requirements: 3.5, 3.11_
  - [x] 4.9 Leave a confidence that holds the key out of an outcome
    - Finding R3 of the second review. In `_replay_nibbler` of `src/backend/workflow_engine/tuning/job_runner.py`, the outcome's `confidence` is null when the text the outcome batch writes for it holds the key, which the mask of `invoke_nibbler` tells.
    - **Property 8: The key appears nowhere** (score job side)
    - **Validates: Requirements 3.9, 3.12, 11.1**
    - In `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py`: an answer whose confidence holds the key, written as the batch writes it or in another notation, gives an outcome with the category of its verdict and the confidence null, and no batch holds the key; a confidence without the key is recorded as it is; the property test draws keys made of digits and a behaviour in which the confidence holds the key.
    - _Requirements: 3.12_
  - [ ] 4.10 Say first what to do, and name the newest three versions, in the reason of a device that runs none of the workflow's versions
    - Findings V1 and V2 of the third review. In `src/backend/workflow_engine/tuning/job_runner.py`, `_registered_nibbler_settings`: the reason for a device that holds registrations of the workflow and runs none of them begins with the sentence that says what to do, and the new constant `_NAMED_VERSIONS` (3) bounds what `_versions_and_statuses` names: the first three registrations in the order of the query with their status, and the number of the others. A device whose registrations of the workflow all have the status `removed` gets the reason of a node that is not registered. The query, its order, the other two reasons, `run_job` and `registered_parameters` are not edited.
    - **Property 5: The replay's settings are layered in one order**
    - **Validates: Requirements 3.11**
    - In `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py`, over a device database and the real query: the reason of a device that runs none of the workflow's versions in its new words, for one, two and three versions; with more than three, the newest three by the order of the query, whatever their status, and the number of the others; with a workflow id of the Portal and a node id of the Workflow Builder, the report of a job on a device that holds forty versions carries the whole reason; a device whose registrations of the workflow all have the status `removed` fails the job with the reason of a node that is not registered, also when the device's own watcher marked them `removed` after their folders were deleted. Each of these fails on the code before the change.
    - _Requirements: 3.11_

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
  - Run again on 2026-12-27 on a development host (aarch64, Python 3.9), on the rebuilt branch after the tasks 3.6, 4.6 and 4.7, at the commit before the one that holds this record, which differs from it in the spec only, from a clean tree. `test/backend-test/workflow_engine`: 5014 passed, 14 skipped, 3 failed and one file that does not collect, the four named above. Beside the `main` commit the branch starts from, whose code is that of the commit before task 2, no case that passes there fails or is missing, and the 256 added cases all pass. The vendored copy of `workflow_core` does not differ from the layer's. `test/backend-test/csi_nvargus_optional/test_preservation_csi_surface.py` 21 passed, and `test/backend-test/test_py310_compat.py` 3 passed.
  - That is the second run of the commit. The first had one more failure, `test_property_3_containment` of `test/backend-test/workflow_engine/test_input_image_containment.py`, a file of `main` that this feature does not touch, as it does not touch the code the file tests. The test draws its inputs anew in every run. It drew a character that a file name cannot hold, and its own helper failed to create the directory before the code under test was called. With the same inputs the test fails at the `main` commit too. Both runs are kept.
  - Run again on 2026-12-29 on a development host (aarch64, Python 3.9), after the tasks 3.7, 4.8 and 4.9, at the commit before the one that holds this record, which differs from it in the spec only, from a clean tree. `test/backend-test/workflow_engine`: 5039 passed, 14 skipped, 3 failed and one file that does not collect, the four named above. Beside the `main` commit the branch starts from, no case that passes there fails or is missing, and the 281 added cases all pass. The vendored copy of `workflow_core` does not differ from the layer's. `test/backend-test/csi_nvargus_optional/test_preservation_csi_surface.py` 21 passed, and `test/backend-test/test_py310_compat.py` 3 passed.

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
  - [x] 7.6 Word the refusal without an eligible device for each kind of run
    - Finding F6 of the review. In `edge-cv-portal/backend/functions/workflow_tuning.py`, `start_score_run`: the message of the `NO_ELIGIBLE_DEVICE` refusal ends `so a Nibbler score run cannot be executed` for a Nibbler node. For an `llm_inference` node the message is the one of before, character for character, and nothing else of the response changes.
    - **Property 11: Nothing changes for the other node types**
    - **Validates: Requirements 5.14, 7.10, 9.1**
    - In `edge-cv-portal/backend/tests/test_tuning_nibbler.py`: the whole message for a Nibbler node; the whole message for an `llm_inference` node, as it was; and, for the Portal's side of task 4.6, a job that the device reports `failed` at `done` 0 because it has not registered the node ends the Score_Run as failed with the device's reason and frees the session, which needs no change of the Tuning_API.
    - _Requirements: 7.10_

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
  - [x] 8.4 Keep the node's default budget when the starter template is inserted
    - Finding F4 of the review. In `edge-cv-portal/frontend/src/pages/workflow-tuning/CandidatesTab.tsx`, `insertStarter` writes the node view's `defaultMaxTokens` into the draft's `max_tokens` for a Nibbler node, and 512 (`STARTER_CANDIDATE.maxTokens`) for the other node types, as before. `edge-cv-portal/frontend/src/pages/workflow-tuning/promptPreview.ts` is not edited.
    - **Property 11: Nothing changes for the other node types** (the Tuning_UI)
    - **Validates: Requirements 7.9, 9.5**
    - In `edge-cv-portal/frontend/src/pages/workflow-tuning/nibblerTuning.test.tsx`: for a Nibbler node the starter gives 1024 in the field and in the preview, with the starter's prompt and without the thinking warning; for a VLM node and a Bedrock node it gives 512.
    - _Requirements: 7.9_
  - [x] 8.5 Say on the Score runs tab which settings a device takes
    - Finding R5 of the second review. In `edge-cv-portal/frontend/src/pages/workflow-tuning/ScoreRunsTab.tsx`, `NIBBLER_SCORE_RUN_DESCRIPTION` gains the sentence that the run uses the server address, the model and the key file of the node as it is deployed on that device, not those of the latest workflow version. The texts for the other node types stay.
    - **Property 11: Nothing changes for the other node types** (the Tuning_UI)
    - **Validates: Requirements 7.3, 9.5**
    - In `edge-cv-portal/frontend/src/pages/workflow-tuning/nibblerTuning.test.tsx`: the tab of a Nibbler node shows the sentence, and the tab of a Bedrock node and of a VLM node shows neither it nor the rest of the Nibbler description.
    - _Requirements: 7.3_

- [ ] 9. Documents
  - [x] 9.1 User guide and changelog
    - `docs/user-guide/09-workflow-tuning.md`: the lead paragraph and the prerequisite, the type label in 9.1, the row for the thinking level and the default of an empty `max_tokens` in the Candidates table, the Device row of the score run table, four settings in the Apply paragraph, and a list "Nibbler Inference nodes" in 9.2 (the server runs with the node's model loaded during a score run; a run stops after five failures to connect in a row and keeps the outcomes it has; the four candidate fields and the thinking warning; the key file stays on the device, and a sample whose answer contains the key's text is not exported; a text-only node exports nothing; a backfill that already ran is not run again; which LocalServer release exports and scores).
    - `docs/user-guide/08-workflows.md`: in the Nibbler subsection, the bullet "The answer" drops the sentence that Workflow Tuning does not cover the node and links to chapter 9.
    - `docs/user-guide/02-use-cases.md`: the row "Tuning sample export" names the Nibbler node, as the Use Cases page does (task 8.1).
    - `edge-cv-portal/CHANGELOG.md`: a new first entry under Unreleased. It states what was not tested on the day of its commit, and that it replaces the earlier entry's sentence that Workflow Tuning does not cover the node.
    - _Requirements: 7.8, 10.3_
  - [x] 9.2 Say in the guide and the changelog what the review's answers changed
    - `docs/user-guide/09-workflow-tuning.md`, the list "Nibbler Inference nodes": a score run uses the server address, the model and the key file of the node as it is deployed on the device, and never those of the Portal's latest version; where the deployed node names none of the three, the node's default applies, as in a run; a device on which the workflow with this node in anomaly mode is not deployed reports the run as failed with a message that says so; the key check covers a number as well as a text, and a key of digits alone is advised against, because the confidence of a verdict is recorded as a number; **Insert starter template** sets `max_tokens` to the node's 1024. `edge-cv-portal/CHANGELOG.md`: the bullets "Candidates", "Score runs" and "API key" of this feature's entry say the same.
    - _Requirements: 7.8, 7.9, 10.3_
  - [x] 9.3 Say in the guide and the changelog what the second review's answers changed
    - `docs/user-guide/09-workflow-tuning.md`, the list "Nibbler Inference nodes": a score run takes the three settings from the version that the device runs, and a version that the device has retired or cannot run does not count; a device that holds versions of the workflow and runs none of them reports the run as failed with a message that names them; the key check covers the confidence of a verdict, and a score run records no confidence that holds the key, so the advice against a key of digits alone goes. `edge-cv-portal/CHANGELOG.md`: the bullets "Score runs" and "API key" of this feature's entry say the same, and "Score runs" names the sentence of the Score runs tab.
    - _Requirements: 7.3, 7.8_
  - [ ] 9.4 Say in the guide and the changelog what the third review's answer changed
    - `docs/user-guide/09-workflow-tuning.md`, the list "Nibbler Inference nodes", and the bullet "Score runs" of this feature's entry in `edge-cv-portal/CHANGELOG.md`: the message of a device that holds versions of the workflow and runs none of them says first what to do and names the newest three versions with their state and the number of the others, and a device on which every version of the workflow was removed gets the message of a workflow that is not deployed. The bullet "Not tested" of the entry says that each run against a real server ran the code of the entry as it was on the day of that run.
    - _Requirements: 7.8_

- [ ] 10. Final verification
  - [ ] 10.1 Run every suite the change touches, beside the base
    - Layer: `python -m pytest tests -q -p no:cacheprovider` in `edge-cv-portal/backend/layers/workflow_core`, Python 3.11.
    - Portal backend: every file of `edge-cv-portal/backend/tests`, one file per process, compared file by file with the result of the commit before task 2.
    - Device: the commands of task 6, and the other folders of `test/backend-test`.
    - Mirror: the `diff -r` of task 2.2 prints nothing.
    - Portal frontend: the commands of task 8.3, and the whole vitest suite of `edge-cv-portal/frontend`.
    - Security audits: `python3.9 test/backend-test/security/repo_audit.py`, `python3.9 test/backend-test/security/secrets_audit.py` and `python3.9 test/backend-test/security/dependency_audit.py` exit 0; `python3.9 .github/scripts/check_windows_paths.py` and `python3 .github/scripts/check_tracked_credentials.py` exit 0.
    - No case that passes at the commit before task 2 may fail, and every property of the design has a test that passes.
    - First done on 2026-12-27 on a development host, on the first build of the feature, which stood on the branch of the node with `main` merged in. Every suite ran from a clean tree. Beside its base no case, file, unit, step or test that passed there failed or was missing, and each of the 13 properties had passing tests that are named for it.
    - That record does not hold for the branch as it is now: the branch was built again on `main` after the node was merged, and the tasks 3.6, 4.6, 4.7, 7.6 and 8.4 changed code after it. So every suite was run again.
    - Done again on 2026-12-27 on a development host (aarch64, no GPU; Python 3.11 for the layer and the Portal backend, Python 3.9 for the device suites and the audits, node 20 for the Portal frontend), on the rebuilt branch after those tasks, at the commit before the one that ticks this box, which differs from it in this file only. Every suite ran from a clean tree, the Portal backend one test file per process.
    - Results: layer 2631 passed and 1 skipped. Portal backend 598 files, 580 of them with exit code 0. Device, `test/backend-test/workflow_engine`: 5014 passed, 14 skipped, 3 failed and one file that does not collect, the four that task 6 names. The other folders of `test/backend-test`: 45 units, 25 with exit code 0. The steps of the workflow "Build gate suites" that need no image, `.github/scripts/check_tracked_credentials.py` among them: 26 of 26 with exit code 0. Mirror: no difference. `test/backend-test/csi_nvargus_optional/test_preservation_csi_surface.py` 21 passed, `test/backend-test/test_py310_compat.py` 3 passed. Portal frontend: the folder of task 8.3 has 16 test files and 211 tests, the whole suite 294 test files and 3185 tests, all passed, and the type check exits 0. The six audit scripts of `test/backend-test/security` and `.github/scripts/check_windows_paths.py` exit 0.
    - Beside the base, which is the `main` commit the branch starts from: no case, file, unit, step or test that passes there fails or is missing. That commit holds the node and nothing of this feature, and the commit before task 2 differs from it in this spec only. The 18 Portal backend files without exit code 0, none of them a file of the tuning path, and the 20 device units without it are the same on both sides, with the same counts. The result has 436 cases more (30 of the layer, 256 of the device, 107 of the Portal backend, 43 of the Portal frontend), and none of them fails.
    - Properties: each of the 13 has passing tests that are named for it, in the six test files this feature added and in `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts`: Property 1 has 19 cases, 2 has 31, 3 has 7, 4 has 4, 5 has 30, 6 has 23, 7 has 4, 8 has 25, 9 has 55, 10 has 10, 11 has 56, 12 has 18 and 13 has 60. None of them failed or was skipped.
    - Not run, because the change touches none of their files: the suite of the device web UI, the suite of the CDK project, the test sandbox and the bats suite of the deploy scripts.
    - That record does not hold for the branch as it is now either: the tasks 3.7, 4.8, 4.9 and 8.5 change code after it, so every suite runs again.
    - Done again on 2026-12-29 on the same kind of development host, after those tasks, at the commit before the one that ticks this box, which differs from it in this file only. Every suite ran from a clean tree, the Portal backend one test file per process. The base's results are those of the run of 2026-12-27 on this host, at the same `main` commit.
    - Results: layer 2631 passed and 1 skipped. Portal backend 598 files, 580 of them with exit code 0. Device, `test/backend-test/workflow_engine`: 5039 passed, 14 skipped, 3 failed and one file that does not collect, the four that task 6 names. The other folders of `test/backend-test`: 45 units, 25 with exit code 0. The steps of the workflow "Build gate suites" that need no image: 26 of 26 with exit code 0. Mirror: no difference. `test/backend-test/csi_nvargus_optional/test_preservation_csi_surface.py` 21 passed, `test/backend-test/test_py310_compat.py` 3 passed. Portal frontend: the folder of task 8.3 has 16 test files and 212 tests, all passed, and the type check exits 0. The six audit scripts of `test/backend-test/security` and `.github/scripts/check_windows_paths.py` exit 0.
    - The whole vitest suite of the Portal frontend ran twice. The first run had 2 failed and 3184 passed of 3186 tests, in two files of `main` that the branch does not touch, nor the code they test: a test of `edge-cv-portal/frontend/src/pages/Devices.registrations.test.tsx` whose wait for its data ran out while the host was loaded, and the property test of `edge-cv-portal/frontend/src/pages/workflows/requirementsReconciliation.property.test.ts`, which draws its inputs anew in every run and drew an input that fails on the `main` commit's module too. The two files alone then passed, and the second run of the whole suite passed all 3186 tests in 294 files.
    - Beside the base: no case, file, unit, step or test that passes there fails or is missing, in the second run of the frontend suite as in every other suite. The 18 Portal backend files and the 20 device units without exit code 0 are the same on both sides, with the same counts. The result has 462 cases more (30 of the layer, 281 of the device, 107 of the Portal backend, 44 of the Portal frontend), and none of them fails.
    - Properties: each of the 13 has passing tests that are named for it: Property 1 has 19 cases, 2 has 31, 3 has 7, 4 has 4, 5 has 40, 6 has 23, 7 has 4, 8 has 34, 9 has 57, 10 has 10, 11 has 60, 12 has 18 and 13 has 60. None of them failed or was skipped.
    - Not run, because the change touches none of their files: the suite of the device web UI, the suite of the CDK project, the test sandbox and the bats suite of the deploy scripts.
    - That record does not hold for the branch as it is now either: on 2026-12-30 the branch was built again on a newer `main`, which holds the fix of the Verdict_Parser, and task 4.10 changes code after it. So every suite runs again, beside that `main` commit.
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 10.5, 11.3_
  - [ ] 10.2 Run the export and a score job against a real Nibbler server
    - The device's export code and score-job code of the branch, run where a real Nibbler server answers: an anomaly-mode invocation with a picture exports a sample; a score job replays at least two Candidates that differ in `reasoning_effort` over the exported samples and records an outcome for each sample; a job against an address where nothing listens ends by the Early_Stop; a score job takes the server address, the model and the key file from the device's registration of the node; and a job for a node that the device has not registered fails with its reason.
    - When it is done, record here the model, the kind of host in general words, the date, and what the run did not cover. No device name, host name, address or other access value goes into this file.
    - First done on 2026-12-27 against Qwen4-35B-A3B without an API key, on an arm64 host with an NVIDIA GPU that runs DDA inside WSL, with the device code of the first build of the feature, outside the LocalServer's container. Fourteen answered invocations with a picture each exported exactly one Tuning_Sample. Three times, a job for the node's own Prompt_Set and a job for a Candidate that differs in `reasoning_effort` only were each reported `completed` with one Sample_Outcome for each sample. A job against an address where nothing listens was reported `failed` at 5 of 6 by the Early_Stop.
    - That run did not cover the registration: its jobs ran on a host without one, which the code of task 4.6 fails.
    - Done again on 2026-12-27, with the device code as it is after the tasks 3.6, 4.6 and 4.7, on the same kind of host, against the same model, again without an API key and outside the LocalServer's container. The code was the 38 files of `src/backend` that the export, a score job and its registration lookup load, each compared by its sha256 with the commit before it ran. The packages that the device's database model needs were read from the LocalServer's container. The registrations were rows of `WorkflowRegistration` in a scratch database, made through the device's own model; the host's own database and its deployed workflows were not read.
    - What that run showed. Seven answered invocations with a picture each exported exactly one Tuning_Sample, with the answer and the verdict the node recorded. A job for the node's own Prompt_Set and a job for a Candidate that differs in `reasoning_effort` only were each reported `completed` with one Sample_Outcome with a category for each of four samples. The manifests of these two jobs named an address where nothing listens, another model name and a Key_File, and the registration named the real server, its model and no Key_File: all eight requests went to the registered server, with the registered model and without a key. A job for a workflow without a registration, and a job for a node that was registered in freeform mode, were each reported `failed` at 0 of 4 with the reason of Requirement 3.11 for a node that is not registered; neither sent a request or wrote an outcome, while both manifests named the real server. A job whose registration named an address where nothing listens and a Key_File, while its manifest named the real server, was reported `failed` at 5 of 6 by the Early_Stop; its five attempts to connect went to the registered address, each with the key of the registered file.
    - The Verdict_Parser read all fifteen answers of that run. An answer it does not read would have been counted and would have failed nothing: the node records its reason and the sample is exported with it, and a replay records `parse_failure`.
    - What that run did not cover: a server with an API_Key (the key of the registered file was read and reached no server, because no connection was made); Mistral 5 Nano; a run inside a LocalServer, which is task 10.3; the device's own database, the watcher that writes its registrations and a workflow deployed to it; registrations that cannot be read; real S3 and a real device shadow; the Portal; a reference picture, a metadata snippet, `max_image_dimension` and a system prompt; the Backfill; a cancelled job; an address that lets a connection time out.
    - That run does not hold for the code as it is now: the tasks 3.7, 4.8 and 4.9 change files that it ran. So it runs again, with one more case: a workflow with two registrations on the device, of which the device runs one, where the score job takes the settings of the one that the device runs.
    - Done again on 2026-12-30, with the device code as it is after the tasks 3.7, 4.8 and 4.9, on the same kind of host, against the same model, again without an API key and outside the LocalServer's container. The code was the same 38 files of `src/backend`, each compared by its sha256 with the commit before the one that ticks this box, which differs from it in this file and in the changelog only. The host's LocalServer had been replaced since the run before: the 38 files in its container were those of the `main` commit that the branch starts from, and the run rebuilt the files that the branch changes from them. The registrations were rows of `WorkflowRegistration` in a scratch database, made through the device's own model, all rows of one database with the time of one scan, as the device's watcher writes them; the host's own database and its deployed workflows were not read.
    - What that run showed. Ten answered invocations with a picture each exported exactly one Tuning_Sample, with the answer and the verdict the node recorded. The five jobs of the run before ended as they did then: the two jobs whose Candidates differ in `reasoning_effort` only were `completed` with one Sample_Outcome with a category for each of four samples, and all eight requests went to the registered server, with the registered model and without a key; the job for a workflow without a registration and the job for a node registered in freeform mode were `failed` at 0 of 4 with the reason for a node that is not registered and sent no request; the job whose registration named an address where nothing listens was `failed` at 5 of 6 by the Early_Stop. Every Sample_Outcome with a verdict kept its confidence.
    - The case of the second review: a workflow held as version 9 with the status `superseded` and version 10 with the status `registered`, both with the same registration time, so that the lookup's order puts version 9 first. The two versions and the job's manifest each named their own server address, model and Key_File, and only version 10 named the real server. The job was reported `completed` with a Sample_Outcome for each of its four invocations, and all four requests went to the server of version 10, with its model and without a key. A job for a workflow whose only registration was `superseded`, while that registration and the job's manifest both named the real server with the node in anomaly mode, was reported `failed` at 0 of 2 with the reason of Requirement 3.11 for a device that runs none of the workflow's versions, and sent no request.
    - The Verdict_Parser read all 22 answers of that run, two of them in a fenced block and one of these with text after the block.
    - What that run did not cover: a server with an API_Key (the key check of the confidence and the confidence left out of an outcome, tasks 3.7 and 4.9, ran with a dummy key in the tests only); Mistral 5 Nano; a run inside a LocalServer, which is task 10.3; the device's own database, the watcher that writes its registrations and a workflow deployed to it; a registration with the status `invalid` or `removed`; registrations that cannot be read; real S3 and a real device shadow; the Portal and its Score runs tab; a reference picture, a metadata snippet, `max_image_dimension` and a system prompt; the Backfill; a cancelled job; an address that lets a connection time out.
    - That run does not hold for the code as it is now: the branch was built again on a `main` whose fix of the Verdict_Parser changes `anomaly_invocation.py`, and task 4.10 changes `job_runner.py`. Both are among the 38 files that the run loaded. The counts of answers that the Verdict_Parser read in the runs above are those of the parser before its fix, which reads a part of what the fixed parser reads and gives the same verdict for it. So the run is made again, with the reason of task 4.10 for a workflow whose only registration the device has replaced.
    - _Requirements: 10.6_
  - [ ] 10.3 Run the feature on a device from a built component
    - Needs the owner: a LocalServer built from the branch and a Portal deployed from it, a device that reaches a Nibbler server, and tuning sample export enabled for the use case. With a deployed workflow that holds a Nibbler node in anomaly mode: a run exports one sample and the backend stays healthy; the backfill exports the earlier runs once; the Portal lists the node as `Nibbler (local server)`, and a session's baseline shows four fields; a score run of the baseline and of a Candidate that differs in `reasoning_effort` runs on the device and its outcomes arrive; the run takes the server address, the model and the key file of the version that the device runs, also after a later version was deployed beside an earlier one, and a device that runs no version with the node in anomaly mode fails the run with its reason; with the server stopped during a run, the run ends as failed after five failures to connect, and a new run can be started; a run with a long `timeout_s` is not ended by the Portal's 15 minutes of silence; apply saves a version with the four settings, and the deployed node runs with them; a Bedrock session and a local-node session on the same device behave as before. Record what was run and against which model. State as not validated whatever was not run: Mistral 5 Nano, a server with an API key.
    - _Requirements: 10.2, 10.4_

## Notes

- Every design property has a test task: Property 1 in 2.3 to 2.5; Properties 2 and 3 in 3.5; Property 4 in 4.5, 4.6 and 4.7; Property 5 in 4.5, 4.6, 4.7, 4.8 and 4.10; Properties 6 and 7 in 4.5; Property 8 in 3.5, 3.6, 3.7, 4.5, 4.9 and 7.5; Property 9 in 5.2, 3.6 and 3.7; Property 10 in 7.5; Property 11 in 2.6, 4.5, 4.6, 4.7, 4.8, 5.2, 7.5, 7.6, 8.3, 8.4 and 8.5 and in the unchanged existing files run by tasks 6 and 10.1; Property 12 in 4.5 and 7.5; Property 13 in 2.6, 3.5, 4.5, 4.6, 5.2 and 7.5.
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
    { "id": 10, "tasks": ["1.3"] },
    { "id": 11, "tasks": ["3.6", "4.6", "7.6", "8.4"] },
    { "id": 12, "tasks": ["4.7", "9.2"] },
    { "id": 13, "tasks": ["1.4"] },
    { "id": 14, "tasks": ["3.7", "4.8", "8.5"] },
    { "id": 15, "tasks": ["4.9", "9.3"] },
    { "id": 16, "tasks": ["1.5"] },
    { "id": 17, "tasks": ["4.10", "9.4"] },
    { "id": 18, "tasks": ["10.1", "10.2"] },
    { "id": 19, "tasks": ["10.3"] }
  ]
}
```
