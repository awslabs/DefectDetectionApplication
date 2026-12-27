# Requirements Document

## Introduction

The Nibbler Inference node (type id `nibbler_inference`) lets a DDA workflow ask a VLM or LLM that a Nibbler server hosts. The node is a client: DDA does not install, host or manage Nibbler. This feature adds **Workflow Tuning** for that node, so that a Workflow_Author can collect the pictures the node really sent, label them, score candidate prompts against them and apply the best one, as is possible today for the Bedrock Inference node and the local VLM/LLM Inference node.

The owner asked for this as later work: "leave this as a spec for a later run and not initial support. but I do want it eventually". This document is that spec. Nothing in it is implemented.

What exists after the branch `feat/nibbler-node`:

- The node: its catalog descriptor with 13 settings, the compiler's binding and capture plan, the shared request builder `workflow_core.nibbler_invocation`, and the device processor `NibblerInferenceProcessor` in `src/backend/workflow_engine/nibbler_inference.py` with its own HTTP transport.
- The node result under `metadata["nibbler"][nodeId]`: `{"generated_text": text}` in freeform mode; with `is_anomalous` and `confidence` in anomaly mode, both also merged flat into the run metadata; `{"error": reason}` on a failure, with `generated_text` as well when an answer arrived that held no verdict; `model` and `generation_metrics` when the server names them.
- The node's frames in the run artifacts (`{capture_id}.node.{nodeId}.in.jpg` and the `reference` one), its answer in the device web UI and in Debug Mode records.
- No tuning. The shared rule `is_tunable_node` answers false for the node whatever its settings, the node exports no Tuning_Sample, the device's score-job runner knows only the local node, the backfill knows only the Bedrock node and the local node, and the Portal's Workflow Tuning pages do not list the node. The user guide and the Portal CHANGELOG say that Workflow Tuning does not cover the node.

What was not validated on that branch, and therefore is not known to hold for this feature either:

- **Mistral 5 Nano** against a real server. Both models are covered by tests against a stand-in server only; the request and answer formats were measured against a real Qwen4-35B-A3B server.
- **A server with an API key.** The key file path, the Bearer header and the 401 answer are covered by the stand-in only.
- **A run inside a LocalServer on a device.** The node's engine code was run by the test suites on a development host. No LocalServer component was built from the branch.

Two more facts shape the requirements. The Portal cannot reach a Nibbler server: the server listens on the device itself or on the device's local network, and without an API key it answers only requests addressed by IP address or `localhost`. And a LocalServer built before the branch skips the binding and shows the node as successful, which is why the node has a LocalServer version floor: the Portal packages and deploys a workflow with the node only against a LocalServer at or above the floor configured for the deployment.

## Glossary

Terms of `.kiro/specs/quality-prompt-tuning/requirements.md` keep their meaning: **Portal**, **LocalServer**, **Workflow_Definition**, **Use_Case**, **Workflow_Author**, **Anomaly_Mode**, **Verdict_Instruction**, **Verdict_Parser**, **Tuning_Sample**, **Sample_Export**, **Sample_Store**, **Tuning_Session**, **Candidate**, **Baseline_Candidate**, **Score_Run**, **Sample_Outcome**, **Score_Summary** and **Device_Score_Job**. The terms below are new or are narrowed for this feature.

- **Nibbler_Node**: A `nibbler_inference` node of a Workflow_Definition.
- **Nibbler_Server**: The OpenAI-style chat-completions server of the Nibbler app that a Nibbler_Node's `base_url` names. The app runs one model's server at a time.
- **Tunable_Rule**: The shared classification `is_anomaly_mode` and `is_tunable_node` in `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/anomaly_invocation.py`, vendored to the device, with the list `INSPECTION_NODE_TYPES`.
- **Frontend_Tunable_Rule**: The TypeScript port of the Tunable_Rule in `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.ts`.
- **Tunable_Node**: A node for which the Tunable_Rule answers true. After this feature: a Bedrock or local VLM/LLM node as today, or a Nibbler_Node in Anomaly_Mode.
- **Nibbler_Request_Builder**: `build_nibbler_invocation` and `parse_nibbler_response` in `workflow_core.nibbler_invocation`, which turn the node's settings, a rendered prompt and picture bytes into the request body and read the answer.
- **Nibbler_Processor**: `NibblerInferenceProcessor` in `src/backend/workflow_engine/nibbler_inference.py`, which runs the node's bindings after a pipeline run.
- **Nibbler_Transport**: The node's request path on the device: the Key_File reader `read_api_key`, the timeout resolver, the HTTP client `_default_nibbler_invoker`, and the reading of the status and body into an answer or a Nibbler_Failure_Reason.
- **Nibbler_Failure_Reason**: One of the fixed failure texts of the node, for example `could not connect to the Nibbler server at {base_url}: ...`, with the API_Key replaced by `***` wherever the server's words repeat it.
- **Key_File**: The file on the device that the node's `api_key_file` setting names. Only its path is stored with the workflow.
- **API_Key**: The content of the Key_File, sent as the request's Bearer token.
- **Prompt_Set**: The tunable settings of a Nibbler_Node: `prompt_template`, `system_prompt` and `max_tokens`.
- **Node_Parameters**: The other settings of a Nibbler_Node that a request depends on: `base_url`, `model`, `api_key_file`, `send_images`, `max_image_dimension`, `reasoning_effort`, `temperature`, `top_p` and `timeout_s`.
- **Job_Runner**: The device's score-job runner `JobRunner` in `src/backend/workflow_engine/tuning/job_runner.py`.
- **Backfill**: The one-shot reconstruction of Tuning_Samples from earlier runs in `src/backend/workflow_engine/tuning/backfill.py`.
- **Tuning_API**: The Portal Lambda `edge-cv-portal/backend/functions/workflow_tuning.py`.
- **Tuning_UI**: The Portal pages under `edge-cv-portal/frontend/src/pages/workflow-tuning`.

## Requirements

### Requirement 1: A Nibbler node in anomaly mode is a tunable node

**User Story:** As a Workflow_Author, I want a Nibbler Inference node in anomaly mode to count as a tunable node everywhere, so that the Portal offers tuning for it and the device exports and backfills its samples under one rule.

#### Acceptance Criteria

1. THE Tunable_Rule SHALL classify a Nibbler_Node as a Tunable_Node exactly when its `anomaly_mode` value, coerced by `coerce_parameter_value`, is truthy; an absent value, `null`, `false` and the string `"false"` SHALL give false.
2. THE Tunable_Rule SHALL ignore `answer_format` for a Nibbler_Node.
3. THE Tunable_Rule SHALL return, for every `bedrock_inference` and `llm_inference` input of the published case table `edge-cv-portal/backend/tests/fixtures/anomaly_tuning_eligibility_cases.json`, the result it returns before this feature.
4. THE Tunable_Rule and `is_nibbler_anomaly_mode` SHALL return the same result for every `anomaly_mode` value, so that the Nibbler_Processor and the tuning code read Anomaly_Mode identically.
5. THE list `INSPECTION_NODE_TYPES` SHALL hold `bedrock_inference`, `llm_inference` and `nibbler_inference`, in this order, in the Tunable_Rule and in the Frontend_Tunable_Rule.
6. THE Frontend_Tunable_Rule SHALL return the Tunable_Rule's result for every case of the published case table, which SHALL gain cases for `nibbler_inference`.
7. THE copies of `workflow_core` under `edge-cv-portal/backend/layers/workflow_core` and `src/backend/workflow_engine/vendor/workflow_core` SHALL remain byte-identical.
8. WHEN the Workflow Builder shows a Workflow_Definition that holds a Nibbler_Node in Anomaly_Mode, THE Tuning_UI SHALL show the toolbar action and the node configuration link that it shows for the other Tunable_Nodes.

### Requirement 2: The device exports a sample for each answered anomaly-mode invocation

**User Story:** As a Workflow_Author, I want the device to export what a Nibbler node sent and what the model answered, so that I tune against the pictures the model really saw.

#### Acceptance Criteria

1. WHEN the Nibbler_Processor receives an answer for a Nibbler_Node in Anomaly_Mode whose request carried an input picture, and Sample_Export is configured on the device, THE Nibbler_Processor SHALL enqueue exactly one Tuning_Sample with node type `nibbler_inference`.
2. THE Tuning_Sample SHALL hold the input picture bytes exactly as the request carried them, after downscaling when `max_image_dimension` applies, and the reference picture bytes when the request carried a reference.
3. THE Tuning_Sample SHALL record the answer text, the parsed verdict (`is_anomalous`, `confidence`) or the Verdict_Parser's message when the answer holds no verdict, the prompt fingerprint of the node's Prompt_Set, and the run metadata keys that the node's `prompt_template` references.
4. THE Tuning_Sample SHALL NOT record the model's `reasoning_content`.
5. WHEN a Nibbler_Node runs in freeform mode, sends no picture (`send_images` unchecked or the `in` port not fed), or fails before an answer arrives, THE Nibbler_Processor SHALL enqueue nothing for that invocation.
6. WHILE Sample_Export is not configured on the device, THE Nibbler_Processor SHALL allocate no queue, construct no S3 client and send exactly the requests it sends before this feature.
7. IF the export of a sample raises, THEN THE Nibbler_Processor SHALL record the node result, the run metadata and the node status exactly as without the export.
8. THE sidecar of a Nibbler_Node's Tuning_Sample SHALL have the keys that the sidecar of an `llm_inference` sample has and no other key.
9. THE Tuning_Sample SHALL NOT hold the API_Key, any other content of the Key_File or the request's `Authorization` header.
10. THE module `src/backend/workflow_engine/nibbler_inference.py` SHALL still import without `workflow_engine.output_bindings` and without the package `workflow_engine.tuning`.

### Requirement 3: Candidates are scored on a device through the node's own transport

**User Story:** As a Workflow_Author, I want a candidate for a Nibbler node scored by a device that reaches the Nibbler server, so that the score predicts what the deployed node will do.

#### Acceptance Criteria

1. WHEN a Score_Run is started for a Nibbler_Node, THE Tuning_API SHALL deliver it as a Device_Score_Job under the device eligibility rule of the local VLM/LLM node: the device exported samples for the node and reports the workflow.
2. THE Tuning_API SHALL NOT send a request to a Nibbler_Server and SHALL NOT invoke Bedrock for a Nibbler_Node.
3. THE manifest of the Device_Score_Job SHALL name node type `nibbler_inference` and SHALL carry identifiers, the Node_Parameters with the Candidate's Prompt_Set laid over them, the Prompt_Set, the repeats and the Sample_Store keys of the samples, and nothing else.
4. WHEN the Job_Runner executes a manifest whose node type is `nibbler_inference`, THE Job_Runner SHALL replay each sample and repeat by reading the sample's picture bytes, rendering the `prompt_template` against the sample's recorded metadata, building the request with the Nibbler_Request_Builder and sending it through the Nibbler_Transport.
5. THE Job_Runner SHALL resolve the replay's settings in this order, later entries replacing earlier ones: the manifest's Node_Parameters; the node's settings as registered on this device; the Candidate's Prompt_Set; `anomaly_mode` true.
6. THE Job_Runner SHALL read the Candidate's Prompt_Set from the manifest under the names the Tuning_API writes (`prompt`, `systemPrompt`, `maxTokens`) and under the node's setting names (`prompt_template`, `system_prompt`, `max_tokens`).
7. THE Job_Runner SHALL send, for a sample, a request body equal to the body the Nibbler_Processor sends for the same settings, rendered prompt and picture bytes.
8. THE Job_Runner SHALL read the Key_File on the device at each invocation and SHALL send the API_Key only as the request's Bearer token.
9. THE Sample_Outcome SHALL record the answer text as the raw answer, the output token count when the server reports one, the latency, and the category that `categorize_outcome` gives for the label and the parsed verdict.
10. WHEN the Job_Runner executes a manifest whose node type is absent or is not `nibbler_inference`, THE Job_Runner SHALL execute it exactly as before this feature.

### Requirement 4: The candidate fields are the prompt template, the system prompt and max_tokens

**User Story:** As a Workflow_Author, I want to vary the prompt, the system prompt and the token budget of a Nibbler node in a candidate, so that I tune the same things as for the other inference nodes.

#### Acceptance Criteria

1. THE Tuning_API SHALL read and write the prompt of a Nibbler_Node under the setting name `prompt_template`.
2. THE Tuning_API SHALL build the Baseline_Candidate of a Nibbler_Node from its `prompt_template`, `system_prompt` and `max_tokens`.
3. THE Tuning_API SHALL accept a Candidate's `max_tokens` from 1 upward, the bound of the node's catalog descriptor, and SHALL use the node's default, 1024 (`NIBBLER_DEFAULT_MAX_TOKENS`), for an empty value.
4. THE Tuning_API SHALL compute a Candidate's fingerprint so that the Baseline_Candidate's fingerprint equals the fingerprint the device records for a sample exported under the same Prompt_Set.
5. THE Tuning_API SHALL treat `base_url`, `model`, `api_key_file`, `send_images`, `max_image_dimension`, `reasoning_effort`, `temperature`, `top_p` and `timeout_s` as Node_Parameters that a Candidate does not change.
6. WHEN a Candidate of a Nibbler_Node is previewed, THE Tuning_API SHALL return the final user message as the Nibbler_Request_Builder builds it, with the Verdict_Instruction appended and the template shown unrendered, the system text or none when it is blank, the resolved `max_tokens` and the node's `model`.
7. IF the node's `base_url` is not usable, THEN THE Tuning_API SHALL still return the preview, because a preview sends nothing.
8. THE Tuning_API SHALL return for a Nibbler_Node the preview warnings it returns for an `llm_inference` node with the same Prompt_Set.
9. WHEN a Candidate of a Nibbler_Node is previewed and the node's `reasoning_effort` is not `off`, THE Tuning_API SHALL add a warning that thinking counts toward `max_tokens`.

### Requirement 5: A score job records each failure of the Nibbler server per sample

**User Story:** As a Workflow_Author, I want a score run to tell me when the Nibbler server was stopped, slow or refused a request, so that I do not mistake a server problem for a bad prompt.

#### Acceptance Criteria

1. IF the Nibbler_Server does not accept the connection, THEN THE Job_Runner SHALL record the Sample_Outcome with category `invocation_error` and the Nibbler_Failure_Reason that begins `could not connect to the Nibbler server at`.
2. IF the Nibbler_Server does not answer within the node's `timeout_s`, THEN THE Job_Runner SHALL record category `invocation_error` and the Nibbler_Failure_Reason that holds `did not answer within`.
3. IF the connection is lost before the answer is complete, THEN THE Job_Runner SHALL record category `invocation_error` and the Nibbler_Failure_Reason that holds `failed before the answer was complete`.
4. IF the Nibbler_Server answers with an HTTP status other than 200, THEN THE Job_Runner SHALL record category `invocation_error` and the Nibbler_Failure_Reason that holds `returned HTTP` with the status and at most 300 characters of the server's message.
5. IF the answer is not a chat completion, names another model than the node's `model`, or is empty because `max_tokens` was used up before the answer began, THEN THE Job_Runner SHALL record category `invocation_error` and the node's Nibbler_Failure_Reason for that case.
6. IF the Key_File is missing, unreadable, empty, not text, too long or holds a control character, or the node's `base_url` is not usable, THEN THE Job_Runner SHALL record category `invocation_error` with the node's Nibbler_Failure_Reason and SHALL send no request for that sample.
7. IF the answer holds no verdict, THEN THE Job_Runner SHALL record category `parse_failure` with the raw answer and the Verdict_Parser's message.
8. THE Job_Runner SHALL send one request per sample and repeat, without a retry.
9. WHEN a Sample_Outcome is recorded as a failure, THE Job_Runner SHALL continue with the remaining samples and SHALL report the job `completed` when every planned invocation has an outcome.
10. WHILE a Device_Score_Job for a Nibbler_Node runs, THE Job_Runner SHALL report progress to the Portal at intervals shorter than the Portal's silence limit of 900 seconds, for every `timeout_s` the node's catalog descriptor allows.
11. THE error text of a Sample_Outcome and of a job report SHALL NOT hold the API_Key.

### Requirement 6: Earlier runs are backfilled from the nibbler section of the run metadata

**User Story:** As a Workflow_Author, I want the runs a device made before sample export was enabled to become samples, so that a tuning session has pictures from the first day.

#### Acceptance Criteria

1. WHEN the Backfill walks a registration that holds a Nibbler_Node in Anomaly_Mode, THE Backfill SHALL read the node's recorded outcome from `nibbler.{nodeId}` of the run metadata and the answer from its `generated_text`.
2. THE Backfill SHALL pair the persisted `in` frame of the node with the persisted `reference` frame when one exists, by the rule it uses for an `llm_inference` node.
3. THE Backfill SHALL record the verdict from the outcome's `is_anomalous` and `confidence`, the prompt fingerprint of the registered Prompt_Set, the metadata keys the registered `prompt_template` references, and source `backfill`.
4. IF the node's recorded outcome holds `error`, or the `in` frame is missing or unreadable, THEN THE Backfill SHALL skip that execution and count it under the existing skip reason.
5. WHERE the registered node has `send_images` unchecked, THE Backfill SHALL export no sample for the node, because the model did not see the persisted frames.
6. THE Backfill SHALL keep its one-shot rule: a device whose marker file exists exports nothing.
7. THE Backfill SHALL produce, for every `bedrock_inference` and `llm_inference` node, the samples it produces before this feature.

### Requirement 7: The Portal names the node on the tuning pages

**User Story:** As a Workflow_Author, I want the tuning pages to name a Nibbler node as such and to tell me where its score runs execute, so that I know what I am tuning.

#### Acceptance Criteria

1. THE Tuning_UI SHALL show the type of a Nibbler_Node on the overview as `Nibbler (local server)`.
2. THE Tuning_API SHALL report the model of a Nibbler_Node as its `model` setting, and as `qwen4-35b-a3b-nibbler` when the setting is absent or blank.
3. WHEN the node of a Tuning_Session is a Nibbler_Node, THE Tuning_UI SHALL show the device picker on the Score runs tab and SHALL state that the run executes on the selected device against the Nibbler server that device reaches.
4. WHEN the node of a Tuning_Session is a Nibbler_Node, THE Tuning_UI SHALL label the Candidate's prompt field `Prompt template` and SHALL state that placeholders are rendered on the device.
5. THE messages of the Tuning_UI and of the Tuning_API that list the kinds of Tunable_Node SHALL name the Nibbler node in anomaly mode.
6. THE Tuning_API SHALL return the node's settings to the Tuning_UI with the `api_key_file` path and without the API_Key, which the Portal never holds.
7. THE Samples tab, the Compare tab, the synthetic negatives and the outcome views SHALL treat a Nibbler_Node's samples and outcomes as they treat those of an `llm_inference` node.
8. THE user guide chapter `docs/user-guide/09-workflow-tuning.md` SHALL describe tuning of a Nibbler node, and `docs/user-guide/08-workflows.md` and `edge-cv-portal/CHANGELOG.md` SHALL no longer say that Workflow Tuning does not cover the node.

### Requirement 8: Applying a candidate writes the node's settings back

**User Story:** As a Workflow_Author, I want the winning candidate saved into the Nibbler node as a new workflow version, so that packaging and deployment take over from there.

#### Acceptance Criteria

1. WHEN the selected Candidate of a Nibbler_Node is applied, THE Tuning_API SHALL save a new Workflow_Definition version in which the node's `prompt_template`, `system_prompt` and `max_tokens` carry the Candidate's Prompt_Set.
2. THE Tuning_API SHALL change no other setting of the node, no other node and no connection.
3. WHEN the Candidate's Prompt_Set equals the node's Prompt_Set, THE Tuning_API SHALL produce a document identical to the previous latest version.
4. IF the node is no longer a Tunable_Node in the latest version, THEN THE Tuning_API SHALL refuse to apply, with the response it gives for the other node types.
5. THE Tuning_API SHALL NOT validate, package or deploy when it applies a Candidate.

### Requirement 9: Bedrock tuning and local-node tuning stay exactly as they are

**User Story:** As a Workflow_Author who tunes Bedrock or local VLM/LLM nodes, I want this feature to change nothing for them, so that my sessions, samples and scores stay comparable.

#### Acceptance Criteria

1. THE Tuning_API SHALL return, for every request about a `bedrock_inference` or `llm_inference` node, the response it returns before this feature, apart from the messages of Requirement 7.5.
2. THE Job_Runner SHALL build and send, for an `llm_inference` manifest, the requests it builds and sends before this feature.
3. THE Sample_Export SHALL write, for a `bedrock_inference` or `llm_inference` invocation, the objects it writes before this feature.
4. WHEN a workflow holds no Nibbler_Node, THE device SHALL run, export and backfill it exactly as before this feature.
5. THE Tuning_UI SHALL show, for a `bedrock_inference` or `llm_inference` node, the labels and controls it shows before this feature, apart from the messages of Requirement 7.5.
6. THE feature SHALL add no dependency and SHALL change no Dockerfile, recipe, requirements file or CDK file.

### Requirement 10: Prerequisites

**User Story:** As a release owner, I want to know what has to exist before this feature ships, so that a device never shows a tuning result it could not have produced.

#### Acceptance Criteria

1. THE LocalServer version floor for the `nibbler_inference` node SHALL exist in the packaging and deployment checks before this feature is released. The branch `feat/nibbler-node` has it: the `nibbler_inference` floor of `edge-cv-portal/backend/functions/workflow_packaging.py` and `edge-cv-portal/backend/functions/deployments.py`, configured per deployment as `nibblerInferenceMinLocalServerVersions`.
2. THE Tuning_API SHALL offer for a Score_Run only devices that exported samples for the node, which only a LocalServer with this feature does.
3. THE user guide SHALL name the Portal CHANGELOG entry from whose release on a LocalServer exports samples and scores candidates for a Nibbler node.
4. THE feature SHALL be run on a device from a built LocalServer component before it is called done, as `.kiro/steering/builds.md` asks.
5. THE feature's tests SHALL run against the stand-in server `test/backend-test/workflow_engine/nibbler_stand_in.py` and SHALL need neither a Nibbler server nor a GPU.

### Requirement 11: The API key stays on the device

**User Story:** As a device owner, I want the Nibbler API key to stay in its file on the device, so that tuning does not spread it.

#### Acceptance Criteria

1. THE Sample_Export, the Backfill, the Job_Runner and the Tuning_API SHALL NOT write the API_Key or any other content of the Key_File to the Sample_Store, the job manifest, an outcome batch, a device shadow, the Portal's tables or a log.
2. THE Job_Runner SHALL replace the API_Key by `***` in every error text it records after the Key_File was read.
3. THE feature's tests SHALL use obvious dummy values for an API_Key.

## Open questions for the owner

The code and the owner's words do not decide the points below. Each names the answer this spec is written to, so that the tasks can be carried out, and what changes with the other answer.

1. **Does `reasoning_effort` join the candidate fields?** Thinking counts toward `max_tokens`, so the two settings interact: with thinking on, the same verdict prompt used 144 tokens against 18 with it off. The existing Prompt_Set has three fields, and its fingerprint, the candidate form, the manifest and the apply step are built for three. *Written to:* no. `reasoning_effort` is a Node_Parameter, replayed as the device has it registered, and Requirement 4.9 warns about it. *With yes:* the Prompt_Set of a Nibbler_Node gains a fourth field, which changes the fingerprint, the candidate item, the candidate form, the manifest and the apply step for this node type.
2. **Should a score job stop early when the server cannot be reached?** A stopped server costs up to 5 seconds per sample, so a run of 600 invocations can take 50 minutes to report 600 identical errors, and the session's run lock is held meanwhile. *Written to:* no early stop. Every sample gets its outcome (Requirement 5.9), as for the local node. *With yes:* the Job_Runner reports the job `failed` with the Nibbler_Failure_Reason after a number of consecutive connection failures that the owner names.
3. **Should devices that already ran the backfill get a second pass for Nibbler nodes?** The backfill runs once per device, and its marker file ends it. A device that enabled sample export before it got this feature has the marker, so its earlier Nibbler runs are never backfilled. The inspection-format amendment kept the single marker. *Written to:* no second pass (Requirement 6.6). *With yes:* the marker records which node types it covered, and a device walks its registrations once more for Nibbler nodes only.
4. **Is tuning wanted for a text-only Nibbler node (`send_images` unchecked)?** A Tuning_Sample is built around an input picture; without one the local node exports nothing. *Written to:* no sample and therefore no tuning (Requirement 2.5). Such a node is listed on the overview with zero samples. *With yes:* the sample format, the Samples tab and the replay need a sample without a picture, for every node type.
5. **What happens to a sample whose answer repeats the API key?** The node keeps the model's text as it is, because replacing a key that is a common word (`test`, `EMPTY`) would damage real answers. A server would have to copy the request header into the model's text for the key to appear there. *Written to:* the answer is exported as the run metadata holds it. *With a stricter rule:* the device skips the export of an answer that contains the key.
6. **The label of the node type.** *Written to:* `Nibbler (local server)`, beside `Bedrock (cloud VLM)` and `VLM on device`. The server can also run on another machine of the device's network.
7. **The same spelling gap in local-node score jobs.** Read from the code, not reproduced by a test: the Tuning_API writes the manifest's Prompt_Set as `prompt`, `systemPrompt` and `maxTokens`, and `JobRunner.resolve_parameters` reads `system_prompt` and `max_tokens` from it. When the node is registered on the device with those two settings, the registered values replace the Candidate's. Requirement 3.6 closes this for a Nibbler_Node. *Written to:* the local node's path is left as it is (Requirement 9.2). *With yes:* the same reading is applied to `llm_inference` manifests, which changes what a local-node score run sends.
