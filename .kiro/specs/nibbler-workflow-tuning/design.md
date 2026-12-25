# Design Document: Workflow Tuning for the Nibbler Inference node

## Overview

Workflow Tuning already works for two node types. A `bedrock_inference` node is scored by the Portal, which calls Bedrock itself. An `llm_inference` node is scored by a device, because its model is local to the device. The Nibbler Inference node is in the second position: only a device reaches a Nibbler server. This design therefore adds the node to the device path at each place where that path names `llm_inference`, in data-flow order:

1. **Shared rule** (`workflow_core/anomaly_invocation.py`, both copies, and its TypeScript port): a `nibbler_inference` node in anomaly mode is a Tunable_Node.
2. **Device export** (`nibbler_inference.py`, `tuning/sample_export.py`, `pipeline_executor.py`): an answered anomaly-mode invocation with a picture enqueues one sample.
3. **Device score job** (`tuning/job_runner.py`): a manifest of node type `nibbler_inference` is replayed through the node's own request builder and transport.
4. **Backfill** (`tuning/backfill.py`): earlier runs are read from the `nibbler` section of the run metadata.
5. **Portal backend** (`functions/workflow_tuning.py`): prompt setting name, preview, device mode.
6. **Portal frontend** (`pages/workflow-tuning`): type, labels, device picker.
7. **Documents.**

Nothing here is implemented. The open questions of the requirements document are answered by its "Written to" lines; this design follows them.

### Key findings from investigation (verified by reading the code of the branch)

- `is_anomaly_mode` and `is_tunable_node` (`edge-cv-portal/backend/layers/workflow_core/python/workflow_core/anomaly_invocation.py:90-152`) answer false for every node type but `bedrock_inference` and `llm_inference`. Outside the package they are called from two places only: `node_is_tunable` in `edge-cv-portal/backend/functions/workflow_tuning.py:663` and `tunable_nodes` in `src/backend/workflow_engine/tuning/backfill.py:295`. The processors do not call them.
- `workflow_core.nibbler_invocation` imports from `.anomaly_invocation`; the reverse import does not exist and would be a cycle. `NODE_TYPE_NIBBLER_INFERENCE` is defined in `nibbler_invocation.py`.
- Two tests pin today's "not tunable" answer and have to move with the rule: `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_invocation.py:239-250` and `edge-cv-portal/backend/tests/test_property_anomaly_invocation_eligibility.py` (the constant `NIBBLER`, and the generated fixture that the frontend test `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts` consumes).
- `NibblerInferenceProcessor.process(document, tag_values, work_dir=None, duration_sink=None)` has no `export_context`. `WorkflowExecutor._export_context_kwargs` (`src/backend/workflow_engine/pipeline_executor.py:2923`) passes the keyword only to a processor whose `process` accepts it, so adding the keyword is all the executor needs besides the call.
- `NibblerInferenceProcessor._run_one` (`src/backend/workflow_engine/nibbler_inference.py:485-606`) holds the request path in one method: the key file, the timeout, the invoker, the status, the answer, and the masking of the key in every reason. A replay that copied these lines could drift from them.
- `nibbler_inference.py` must import without `workflow_engine.output_bindings`: a test starts a subprocess with copies of six files only. `workflow_engine.tuning.sample_export` imports `workflow_engine.llm_inference` and `workflow_engine.s3_bucket_owner`, which are not among the six.
- `export_llm_sample` (`src/backend/workflow_engine/tuning/sample_export.py:1277`) reads only `anomaly_mode`, `image_b64` and `reference_b64` from the invocation, and `prompt_template` from the parameters. `NibblerInvocation` has the same three attributes, and `prompt_fingerprint` reads `prompt_template`, `system_prompt` and `max_tokens`, which are the Nibbler node's setting names.
- The captured frames are JPEG (the capture chain encodes with `jpegenc`), and `downscale_image_bytes` re-encodes as JPEG, so the sample objects `.input.jpg` and `.reference.jpg` fit.
- `JobManifest.from_document` (`src/backend/workflow_engine/tuning/job_runner.py:258`) does not read the manifest's `nodeType`, although `build_job_manifest` writes it. `JobRunner.resolve_parameters` (line 929) fails the job without a `modelName`, and `registered_parameters` (line 972) returns the registered settings of `llm_inference` nodes only (line 1001). A LocalServer that has the node and not this feature therefore fails a Nibbler job as a whole with `no modelName for node ...`.
- The Portal writes the manifest's `promptSet` as `{prompt, systemPrompt, maxTokens}`; `resolve_parameters` re-applies `prompt` and looks for `system_prompt` and `max_tokens`, which the Portal's manifest does not have. See open question 7.
- The Job_Runner reports progress only when it flushes a batch of 20 outcomes. The Portal ends a job after 900 seconds without progress (`JOB_SILENCE_SECONDS`). A Nibbler node's `timeout_s` defaults to 60 and may be 600, so 20 slow samples can take longer than 900 seconds.
- The Backfill maps a node type to its metadata section and answer key in two tables (`src/backend/workflow_engine/tuning/backfill.py:124-131`) and builds the metadata snippet for `llm_inference` only. The node's frames are persisted whatever `send_images` says, because `capturePaths` follows the wiring.
- In the Tuning_API four places name `llm_inference`: `node_model` (line 678), `prompt_key_for` (line 686), `build_preview` (line 2422) and the mode choice in `start_score_run` (line 2936). `max_tokens_bounds` reads the catalog, where the Nibbler node declares `min` 1 and no maximum. Samples, labels, synthetic negatives, outcomes, comparison and apply are written for any node type and follow `prompt_key_for`.
- In the Tuning_UI five places name `llm_inference`: `eligibility.ts`, `types.ts:17`, `AnomalyTuningOverview.tsx:63-67`, `ScoreRunsTab.tsx:88` and `CandidatesTab.tsx:455-466`.

### Key design decisions

- **The node type constant moves to `anomaly_invocation.py`.** The rule needs the type id, and the import can only go one way. `nibbler_invocation.py` imports the constant and keeps exporting it under the same name, so no caller changes.
- **One request path for run and replay.** The lines of `_run_one` from the key file to the parsed answer become a module-level function, `invoke_nibbler`, that the processor and the Job_Runner both call. The replay then cannot differ from the run in address, key handling, timeout, failure texts or key masking. The function does not return the key: it returns the answer and a function that replaces the key by `***` in a text. The existing processor tests pin that the extraction changes nothing.
- **The export is called through an import inside a function.** `nibbler_inference.py` keeps its import surface. Where the tuning package is absent the import fails, is contained, and nothing is exported.
- **The device's registered settings name the server.** The replay uses the `base_url`, `model` and `api_key_file` of the node as registered on the device that runs the job, as the local node's replay uses the registered `modelName`. The manifest's values are the fallback.
- **The key is read on the device, per invocation, by the node's reader.** The manifest carries the path. The Portal never holds a key.
- **A failure is an outcome, not a failed job.** Each failure of the server becomes that sample's `invocation_error` with the node's own reason text. The run completes and the summary shows the count. This is the local node's behaviour (open question 2).
- **Progress by time as well as by count, for Nibbler jobs only.** The pending batch is flushed when it holds 20 outcomes or when 120 seconds have passed since the last report. One invocation lasts at most 5 + 600 seconds plus the read of the sample from S3, so two reports are about 725 seconds apart at most, under the Portal's 900. Local-node jobs keep the count-only rule, so their batches stay as they are.
- **Three candidate fields.** The Prompt_Set keeps its shape; `reasoning_effort` is a Node_Parameter (open question 1).
- **Other node types take the path they take today.** In the Job_Runner only a manifest whose `nodeType` is exactly `nibbler_inference` takes the new path.

## Architecture

```mermaid
flowchart LR
    subgraph Device["LocalServer on the device"]
        X[WorkflowExecutor] -->|export_context| P[NibblerInferenceProcessor]
        P -->|invoke_nibbler| N[(Nibbler server)]
        P -->|export_nibbler_sample| E[SampleExporter]
        B[Backfill] -->|"nibbler.{nodeId} + node frames"| E
        J[JobRunner] -->|"_replay_nibbler -> invoke_nibbler"| N
        K[/Key file/] -.->|read_api_key| P
        K -.->|read_api_key| J
    end
    subgraph AWS["Use case account"]
        E -->|"sidecar + input.jpg + reference.jpg"| S[(Sample_Store)]
        S -->|sample bytes| J
        J -->|outcome batches| S
        SH[[dda-workflow-tuning shadow]] -->|"desired.jobs"| J
        J -->|"reported.jobs"| SH
    end
    subgraph Portal
        A[workflow_tuning Lambda] -->|index, label| S
        A -->|"manifest (nodeType nibbler_inference)"| S
        A --> SH
        U[Workflow Tuning pages] --> A
    end
```

The Portal never talks to the Nibbler server. The key file never leaves the device.

## Components and Interfaces

### 1. Shared rule: `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/anomaly_invocation.py`

- Add `NODE_TYPE_NIBBLER_INFERENCE = "nibbler_inference"` beside the two existing type ids (lines 59-60) and append it to `INSPECTION_NODE_TYPES` (line 63).
- `is_anomaly_mode` (line 90): one more branch, `if node_type == NODE_TYPE_NIBBLER_INFERENCE: return bool(coerced)`, the `llm_inference` rule. `is_tunable_node` (line 127) needs no change: its inspection clause names `bedrock_inference` only.
- `prompt_fingerprint` (line 1763) needs no change.
- `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/nibbler_invocation.py`: import `NODE_TYPE_NIBBLER_INFERENCE` from `.anomaly_invocation` in place of the local definition, keep it in the module's public names, and correct the docstring paragraph that says the node is not an Inspection_Node. `is_nibbler_anomaly_mode` stays.
- Run `src/backend/workflow_engine/vendor/re_vendor.sh`; the vendored tree is never edited by hand.

### 2. Frontend port of the rule: `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.ts`

- `NODE_TYPE_NIBBLER_INFERENCE`, appended to `INSPECTION_NODE_TYPES` (lines 42-48); in `isAnomalyMode` (line 128) the branch of `llm_inference` also takes the new type; the header comment names three types.
- The designer's entry points (`edge-cv-portal/frontend/src/pages/workflows/WorkflowToolbar.tsx`, `edge-cv-portal/frontend/src/pages/workflows/NodeConfigPanel.tsx`, `edge-cv-portal/frontend/src/pages/workflow-tuning/PromptTuningNodeEntry.tsx`) call the rule and need no change.

### 3. Device request path: `src/backend/workflow_engine/nibbler_inference.py`

- New function `invoke_nibbler(invocation, parameters, invoker=None) -> (answer, mask)`, cut out of `_run_one` (lines 548-579): `normalize_api_key_file` and `read_api_key`, `resolve_nibbler_timeout`, the invoker call, the status check with `nibbler_http_error` over `_body_without_key`, and `parse_nibbler_response` over `_json_body`. `answer` is the `NibblerAnswer`. `mask` is a function that replaces the key by `***` in a text and returns the text unchanged when the node has no key file; the key itself is not returned. Every failure is raised as the new exception `NibblerInvocationFailed(reason)`, whose text is the Nibbler_Failure_Reason with the key already replaced. It raises nothing else.
- `_run_one` calls `invoke_nibbler`, turns `NibblerInvocationFailed` into `_failure(node_id, str(error))` and records its own reason for an answer without a verdict (the processor's text with an excerpt of the answer, not the Verdict_Parser's message, which names Bedrock) and passes the Verdict_Parser's message through `mask` to `_export_sample` only. Results, log lines and their order stay as they are.
- `process(document, tag_values, work_dir=None, duration_sink=None, export_context=None)` passes `export_context` to `_run_one`.
- New function `_export_sample(export_context, node_id, invocation, parameters, text, metadata, verdict=None, parse_error=None)`: returns at once when `export_context` is `None`; otherwise imports `export_nibbler_sample` from `workflow_engine.tuning.sample_export` inside a `try` and calls it; any exception is logged at DEBUG and dropped. `_run_one` calls it in the anomaly-mode branch after an answer: with the verdict, or with the parser's message. It is not called in freeform mode or on a failure before the answer.
- The key is not an argument of `_export_sample`.

### 4. Executor: `src/backend/workflow_engine/pipeline_executor.py`

- In the Nibbler block of `execute` (lines 2547-2573) add `**self._export_context_kwargs(self._nibbler_processor, self._export_context(registration, execution_id))` to the `process` call, as the block of the local node above it does.
- The file's sha256 is pinned in `test/backend-test/csi_nvargus_optional/goldens/backend_csi_consumers_sha256.json`; the same commit writes the new value and says so.

### 5. Device export: `src/backend/workflow_engine/tuning/sample_export.py`

- New function `export_nibbler_sample(context, node_id, invocation, parameters, answer, metadata=None, verdict=None, parse_error=None, exporter=None)`, beside `export_llm_sample` (line 1277) and with its body, except `node_type="nibbler_inference"`. It returns without work when there is no exporter, no context, no anomaly mode or no `image_b64`. It is totally contained.
- `ExportedSample`, `build_sidecar`, `metadata_snippet` and the uploader need no change. The module docstring names the third node type.

### 6. Device score job: `src/backend/workflow_engine/tuning/job_runner.py`

- `JobManifest` gains `node_type: str = "llm_inference"`, read by `from_document` from `nodeType`; an absent or empty value gives the default.
- `JobRunner.__init__` gains the keyword `nibbler_invoker=None` (the transport of `invoke_nibbler`, injectable for tests) after `handled_jobs`.
- `registered_parameters(workflow_id, node_id, node_type=NODE_TYPE_LLM_INFERENCE)`: the comparison at line 1001 uses the argument.
- `resolve_parameters`: for a manifest of node type `nibbler_inference`, the same four layers, with two differences. The Candidate's fields are read under both spellings: `prompt_template` or `prompt`; `system_prompt` or `systemPrompt`; `max_tokens` or `maxTokens`. And no `modelName` is required, because `base_url` and `model` have defaults in the builder. Every other manifest takes the existing lines.
- `_replay` dispatches on `manifest.node_type`. The existing body becomes the `llm_inference` branch, unchanged. New method `_replay_nibbler(sample, repeat, parameters, node_id)`:
  1. read the sample's input and reference bytes, with the existing error texts;
  2. `render_prompt(parameters["prompt_template"], sample.metadata_snippet)`; an unresolved placeholder is the existing `unresolved placeholder {name}` outcome;
  3. `build_nibbler_invocation(parameters, rendered, input_bytes, reference_bytes, downscaler=...)` with the node's `_downscale_frame_or_original`; a `NibblerRequestError` is an `invocation_error` with its text;
  4. `answer, mask = invoke_nibbler(invocation, parameters, self._nibbler_invoker)`; a `NibblerInvocationFailed` is an `invocation_error` with its text;
  5. `rawAnswer` is the answer's text, `outputTokens` is `generation_metrics["output_tokens"]` when present, `latencyMs` is measured around step 4;
  6. `parse_verdict` and `categorize_outcome`, as the existing body does; the parser's message goes through `mask` before it is recorded as `parseError`.
- `_execute`: for a Nibbler manifest the pending batch is also flushed when `NIBBLER_JOB_REPORT_INTERVAL_SEC = 120` seconds have passed since the last report, measured with the injected monotonic clock.
- The module docstring describes both replays.

### 7. Backfill: `src/backend/workflow_engine/tuning/backfill.py`

- `_METADATA_SECTION` and `_ANSWER_KEY` (lines 124-131) gain `nibbler_inference: "nibbler"` and `nibbler_inference: "generated_text"`.
- `build_sample`: the metadata snippet is built for `llm_inference` and `nibbler_inference` (the condition at line 480). For a Nibbler node whose registered settings have `send_images` off (`sends_images(node.parameters)` is false) it returns no sample and the skip reason `missing_input`, checked before any frame is read: the model's input held no picture.
- `tunable_nodes` needs no change: it calls the shared rule. The marker and its one-shot rule stay.

### 8. Portal backend: `edge-cv-portal/backend/functions/workflow_tuning.py`

- Import `NODE_TYPE_NIBBLER_INFERENCE` from `workflow_core.anomaly_invocation`, and `NIBBLER_DEFAULT_MODEL` and `build_nibbler_invocation` from `workflow_core.nibbler_invocation`.
- New constant `DEVICE_SCORED_NODE_TYPES = (NODE_TYPE_LLM_INFERENCE, NODE_TYPE_NIBBLER_INFERENCE)`.
- `prompt_key_for` (line 686): `prompt_template` for both device-scored types. `prompt_set_of_node`, `invocation_parameters`, `candidate_fingerprint`, `put_baseline_candidate`, `build_job_manifest` and `patch_prompt_set` follow it and need no change of their own.
- `node_model` (line 678): for a Nibbler node, the stripped `model` or `NIBBLER_DEFAULT_MODEL`.
- `build_preview` (line 2422): a branch for the Nibbler node before the inspection branch. It calls `build_nibbler_invocation` with the parameters minus `base_url`, the unrendered template and the placeholder picture twice, and returns `userMessage`, `systemText`, `maxTokens`, `model` and `templateRendered: False`, the keys of the `llm_inference` branch.
- `preview_candidate` (line 2475): for a Nibbler node whose `reasoning_effort` resolves to another level than `off`, append the warning `{code: "reasoning_effort_shares_max_tokens", message}`.
- `start_score_run` (line 2936): `mode = MODE_DEVICE if node_type in DEVICE_SCORED_NODE_TYPES else MODE_BEDROCK`. The `NODE_NOT_TUNABLE` messages (lines 1535, 2910 and 4273) name the Nibbler node where they list the tunable kinds.
- The module docstring names the third node type where it describes the device path.

### 9. Portal frontend: `edge-cv-portal/frontend/src/pages/workflow-tuning`

- `types.ts:17`: `TuningNodeType` gains `'nibbler_inference'`.
- `AnomalyTuningOverview.tsx`: `nodeTypeLabel` (lines 63-67) returns `Nibbler (local server)`; `NO_TUNABLE_WORKFLOWS_MESSAGE` names the node.
- `ScoreRunsTab.tsx:88`: `deviceMode` is true for both device-scored types. The header description and the description of the Device field have a Nibbler wording: the run is executed by the selected device against the Nibbler server that device reaches.
- `CandidatesTab.tsx:455-466`: the `Prompt template` label and its description apply to both device-scored types.
- `ApplyTab.tsx` and `WorkflowTuningLanding.tsx`: the texts that list the tunable kinds name the node.
- A helper `isDeviceScoredNodeType(nodeType)` in `eligibility.ts` replaces the three string comparisons.

### 10. Documents

- `docs/user-guide/09-workflow-tuning.md`: the lead paragraph, 9.1 (the type label), Candidates (the prompt template, what a candidate does not change), Score runs (the device, what a stopped server looks like) and a short "Nibbler Inference nodes" list in 9.2: the server has to be running with the node's model loaded while a run executes; the key file stays on the device; text-only nodes export nothing.
- `docs/user-guide/08-workflows.md`: the bullet "The answer" of the Nibbler subsection drops "Workflow Tuning does not cover this node yet" and links to chapter 9.
- `edge-cv-portal/CHANGELOG.md`: a new entry under Unreleased; the earlier entry's sentence "Workflow Tuning does not cover the node" stays, as history.

## Data Models

### Sample sidecar for node type `nibbler_inference`

The keys of an `llm_inference` sidecar, nothing added:

```json
{
  "schemaVersion": 1,
  "source": "live",
  "workflowId": "wf-1",
  "version": 4,
  "executionId": "exec-1",
  "nodeId": "nibbler_1",
  "nodeType": "nibbler_inference",
  "thingName": "device-1",
  "exportedAt": 1700000000,
  "input": {"key": "workflow-tuning/samples/wf-1/nibbler_1/device-1/exec-1.input.jpg", "sha256": "...", "bytes": 48211},
  "reference": {"key": "workflow-tuning/samples/wf-1/nibbler_1/device-1/exec-1.reference.jpg", "sha256": "...", "bytes": 47903},
  "recorded": {"isAnomalous": false, "confidence": 0.93, "answer": "{\"is_anomalous\": false, \"confidence\": 0.93}", "parseError": null},
  "promptFingerprint": "sha256:...",
  "detectionId": null,
  "detectionSlot": null,
  "metadataSnippet": {"part_id": "A-17"}
}
```

`reference` is present only when a reference was sent, `metadataSnippet` only when the template has placeholders with values. There is no field for the address, the model, the key file or the key. `metadataSnippet` holds the top-level run metadata keys the template names; a template that reads `{nibbler.other.generated_text}` therefore carries the `nibbler` section, in which a failed node's reason can name an address or a key file path and never a key.

### Score-job manifest entry

`build_job_manifest` output for a Nibbler node, unchanged in shape:

```json
{
  "schemaVersion": 1,
  "jobId": "job-1", "sessionId": "s-1", "runId": "r-1",
  "workflowId": "wf-1", "nodeId": "nibbler_1",
  "nodeType": "nibbler_inference",
  "nodeParameters": {
    "base_url": "http://127.0.0.1:8085/v1", "model": "qwen4-35b-a3b-nibbler",
    "api_key_file": "/aws_dda/nibbler/api_key",
    "prompt_template": "<the candidate's prompt>", "system_prompt": "<the candidate's>",
    "max_tokens": 256, "anomaly_mode": true, "send_images": true,
    "max_image_dimension": null, "reasoning_effort": "off",
    "temperature": 0.7, "top_p": 1.0, "timeout_s": 60
  },
  "promptSet": {"prompt": "<the candidate's prompt>", "systemPrompt": "<the candidate's>", "maxTokens": 256},
  "repeats": 1,
  "samples": [{"sampleId": "...", "inputKey": "...", "label": "OK", "referenceKey": "...", "metadataSnippet": {"part_id": "A-17"}}]
}
```

`api_key_file` is a path. On the device the registered `base_url`, `model` and `api_key_file` replace the manifest's.

### Sample outcome

The existing object: `sampleId`, `repeat`, `label`, `category`, `isAnomalous`, `confidence`, `rawAnswer`, `outputTokens`, `latencyMs`, `error`, `parseError`. For a failure of the server `category` is `invocation_error`, `error` is the Nibbler_Failure_Reason and `rawAnswer` is null.

### Candidate

Unchanged: `prompt`, `systemPrompt`, `maxTokens`, `fingerprint`. For a Nibbler node `prompt` is the value of `prompt_template`.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: One tunable classification, three node types

*For any* `anomaly_mode` value and `answer_format` value, the Tunable_Rule, its vendored copy and the Frontend_Tunable_Rule SHALL agree on `nibbler_inference`, the answer SHALL equal `is_nibbler_anomaly_mode(anomaly_mode)`, and for `bedrock_inference` and `llm_inference` every one of them SHALL return the pre-feature answer.

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6**

### Property 2: An answered anomaly-mode invocation with a picture exports exactly what was sent

*For any* Nibbler binding, captured frames and scripted answer, with an exporter configured, the Nibbler_Processor SHALL enqueue exactly one sample when the node is in anomaly mode, the request carried an input picture and an answer arrived, and zero otherwise; the sample's input and reference bytes SHALL equal the base64 decoding of the invocation's picture fields, its answer SHALL equal the node's `generated_text`, and it SHALL carry the verdict or the parser's message, never both.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.8**

### Property 3: Export is inert when unconfigured and contained when it fails

*For any* document and run metadata, the result of `process`, the requests sent and the log lines SHALL be identical with no exporter, with an exporter, and with an exporter whose `enqueue` raises.

**Validates: Requirements 2.6, 2.7, 9.4**

### Property 4: Replay equals run

*For any* node settings, rendered prompt, input bytes and reference bytes, the request the Job_Runner sends for a sample (path, headers the node sets, and body) SHALL equal the request the Nibbler_Processor sends for a binding with the same settings and frames.

**Validates: Requirements 3.4, 3.7, 3.8**

### Property 5: The replay's settings are layered in one order

*For any* manifest Node_Parameters, registered settings and Prompt_Set in either spelling, the settings of the replay SHALL equal the manifest's, overlaid by the registered ones, overlaid by the Prompt_Set, with `anomaly_mode` true.

**Validates: Requirements 3.5, 3.6**

### Property 6: Every failure is one outcome with the node's reason, and the job completes

*For any* sequence of scripted server behaviours (answer, refused connection, delay beyond `timeout_s`, closed connection, status other than 200, body that is not a chat completion, other model, empty answer with `length`, answer without a verdict) and any key file state, the Job_Runner SHALL record exactly one outcome per sample and repeat, with the category and reason the Nibbler_Processor records for that behaviour, SHALL send at most one request per outcome, and SHALL report `completed` with `done` equal to `total`.

**Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9**

### Property 7: Progress is reported within the silence limit

*For any* `timeout_s` from 1 to 600 and any sequence of invocation durations up to the connect timeout plus `timeout_s`, the times of two consecutive progress reports of a Nibbler job SHALL differ by less than 900 seconds.

**Validates: Requirements 5.10**

### Property 8: The key appears nowhere

*For any* key of printable ASCII and any scripted server behaviour that does not copy the key into the model's text, the bytes of every sidecar, picture object, manifest, outcome batch, shadow report and captured log line SHALL NOT contain the key.

**Validates: Requirements 2.9, 5.11, 7.6, 11.1, 11.2**

### Property 9: Backfill pairs a Nibbler run by the local node's rules

*For any* registration with a Nibbler node in anomaly mode and any set of executions, the Backfill SHALL produce one sample per execution whose `nibbler.{nodeId}` outcome has no `error` and whose `in` frame is readable, with the frame bytes, the recorded answer and verdict, and source `backfill`; it SHALL produce none for a node with `send_images` off; and a second start SHALL produce none.

**Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5, 6.6**

### Property 10: Applying changes exactly three settings

*For any* Workflow_Definition with a Nibbler node and any Prompt_Set, the applied document SHALL differ from the previous one only in the node's `prompt_template`, `system_prompt` and `max_tokens`, and SHALL be identical to it when the Prompt_Set equals the node's.

**Validates: Requirements 8.1, 8.2, 8.3**

### Property 11: Nothing changes for the other node types

*For any* `bedrock_inference` or `llm_inference` node and any request of the existing tuning suites, the Tuning_API's response, the manifest, the Job_Runner's requests and batches, the exported objects and the backfilled samples SHALL equal the pre-feature ones.

**Validates: Requirements 3.10, 6.7, 9.1, 9.2, 9.3, 9.5**

## Error Handling

### Device

- **Export.** Every call is contained; a failure is logged at DEBUG and changes nothing. The exporter's own bounds apply: 200 queued samples, 8 MiB per picture, three upload attempts.
- **Replay.** Each failure is the sample's outcome. The reasons are the node's texts, built by the same functions:

| Case | Category | `error` begins or holds |
|------|----------|-------------------------|
| Sample picture cannot be read from the Sample_Store | `invocation_error` | `could not read the sample image` |
| Placeholder without a value in the recorded metadata | `invocation_error` | `unresolved placeholder` |
| Address not usable | `invocation_error` | `invalid base_url` |
| Key file missing or unreadable | `invocation_error` | `could not read the API key file` |
| Key file empty, not text, too long or with a control character | `invocation_error` | `API key file` |
| Server not reachable | `invocation_error` | `could not connect to the Nibbler server at` |
| No answer within `timeout_s` | `invocation_error` | `did not answer within` |
| Connection lost | `invocation_error` | `failed before the answer was complete` |
| HTTP status other than 200 | `invocation_error` | `returned HTTP` |
| Not a chat completion | `invocation_error` | `is not a chat completion` |
| Another model answered | `invocation_error` | `answered for model` |
| `max_tokens` used up before the answer | `invocation_error` | `was used up before the answer began` |
| Answer without a verdict | `parse_failure` | `parseError` holds the parser's message, `rawAnswer` the answer |

- **Job level.** Unchanged: an unreadable or malformed manifest fails the job; a batch that cannot be written after three attempts fails the job; cancellation keeps the outcomes already written. A stopped server does not fail the job.
- **A LocalServer without this feature.** It exports no Nibbler samples, so the Portal does not offer it for a run. If a job reaches it, it reports `failed` with `no modelName for node ...`.

### Portal

- A score run for a Nibbler node without an eligible device is refused with the existing `NO_ELIGIBLE_DEVICE`, `DEVICE_NOT_ELIGIBLE` or `DEVICE_REQUIRED` responses.
- A preview never fails on the node's address.
- Applying to a node that is no longer tunable is refused with the existing `NODE_NOT_TUNABLE` response.

### Frontend

- An unknown node type keeps falling back to the type id as its label.

## Testing Strategy

### Dual approach

Property tests (Hypothesis in Python, fast-check in the Portal frontend where the existing tuning tests use it) state the properties above; unit tests pin the texts, the labels and the exact documents. Each property test is tagged `Feature: nibbler-workflow-tuning, Property {number}: {title}`.

### The stand-in

Every device test that sends a request uses `test/backend-test/workflow_engine/nibbler_stand_in.py`: `NibblerStandIn(model_id, images=True, api_key=None)` on `127.0.0.1`, with `script_completion`, `script_status`, `script_closed_connection` and `script_raw`, and its list of recorded requests. No test needs a Nibbler server, a GPU, AWS or the network. S3 and the shadow are the fakes of the existing tuning tests.

### Suites and placement

- **Layer** (`edge-cv-portal/backend/layers/workflow_core/tests`, Python 3.11): Property 1 in a new file `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_tunable_rule.py`; the pins of `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_invocation.py:239-250` move to the new answer.
- **Portal backend** (`edge-cv-portal/backend/tests`, one file per process): `edge-cv-portal/backend/tests/test_property_anomaly_invocation_eligibility.py` gains the Nibbler rows and regenerates `edge-cv-portal/backend/tests/fixtures/anomaly_tuning_eligibility_cases.json` with its own switch; a new file `edge-cv-portal/backend/tests/test_tuning_nibbler.py` covers the overview, the session, the baseline and its fingerprint, the preview and its warnings, the device mode and the manifest, apply (Property 10) and the key (Property 8, Portal side). The existing tuning files run unchanged and are the proof of Property 11.
- **Device** (`test/backend-test/workflow_engine`, Python 3.9): a new file `test/backend-test/workflow_engine/test_nibbler_tuning_sample_export.py` (Properties 2, 3 and 8); a new file `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py` (Properties 4, 5, 6, 7 and 8); a new file `test/backend-test/workflow_engine/test_nibbler_tuning_backfill.py` (Property 9). `test/backend-test/workflow_engine/test_nibbler_inference_processor.py` runs unchanged and pins the extraction of `invoke_nibbler`, the import surface included. The existing tuning files of the directory run unchanged (Property 11).
- **Portal frontend** (vitest): `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts` reads the regenerated fixture; a new file `edge-cv-portal/frontend/src/pages/workflow-tuning/nibblerTuning.test.tsx` covers the type label, the device picker, the prompt template label and the messages.
- **Pins that move**: the sha256 of `src/backend/workflow_engine/pipeline_executor.py` in the CSI golden; the mirror check of the vendored `workflow_core`.

### Not covered by automated tests

A real Nibbler server, Mistral 5 Nano, a server with an API key, and a run inside a LocalServer on a device. The last task of the plan is a device run from a built component, with a Qwen4-35B-A3B server, that exports samples, scores a candidate and applies it. It is a deployment activity and needs the owner.
