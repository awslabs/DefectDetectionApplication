# Requirements Document

## Introduction

The Nibbler Inference node (type id `nibbler_inference`) lets a DDA workflow ask a VLM or LLM that a Nibbler server hosts. The node is a client: DDA does not install, host or manage Nibbler. This feature adds **Workflow Tuning** for that node, so that a Workflow_Author can collect the pictures the node really sent, label them, score candidate prompts against them and apply the best one, as is possible today for the Bedrock Inference node and the local VLM/LLM Inference node.

The owner first asked for this as later work: "leave this as a spec for a later run and not initial support. but I do want it eventually". This document was written as that spec on 2026-12-23. On 2026-12-26 the owner asked for the design and the implementation, and answered the seven questions that the first version had left open (section "Decisions of the owner"). This version is brought up to date with the node as it is now and with those answers. `tasks.md` records what is implemented: a ticked box is done, an open box is not.

What the node is, before this feature:

- The node: its catalog descriptor with 13 settings, the compiler's binding and capture plan, the shared request builder `workflow_core.nibbler_invocation`, and the device processor `NibblerInferenceProcessor` in `src/backend/workflow_engine/nibbler_inference.py` with its own HTTP transport.
- Its defaults: `reasoning_effort` is `high` (`NIBBLER_DEFAULT_REASONING_EFFORT`) and `max_tokens` is 1024 (`NIBBLER_DEFAULT_MAX_TOKENS`). A request resolves the two settings with `resolve_nibbler_reasoning_effort` and `resolve_nibbler_max_tokens`, so an absent or unusable value becomes the default. Thinking counts toward `max_tokens`.
- The node result under `metadata["nibbler"][nodeId]`: `{"generated_text": text}` in freeform mode; with `is_anomalous` and `confidence` in anomaly mode, both also merged flat into the run metadata; `{"error": reason}` on a failure, with `generated_text` as well when an answer arrived that held no verdict; `model` and `generation_metrics` when the server names them.
- Its own wording of an answer without a verdict: `the model's answer did not contain the expected JSON object {"is_anomalous": ..., "confidence": ...}:` followed by an excerpt of the answer. The node does not record the Verdict_Parser's message, which names Bedrock.
- The node's frames in the run artifacts (`{capture_id}.node.{nodeId}.in.jpg` and the `reference` one), its answer in the device web UI and in Debug Mode records.
- The LocalServer version floor. A LocalServer built before the node skips the binding and shows the node as successful. So the Portal packages and deploys a workflow with the node only against a LocalServer at or above the floor configured for the deployment (`nibblerInferenceMinLocalServerVersions`).
- No tuning. Before this feature the shared rule `is_tunable_node` answers false for the node whatever its settings, the node exports no Tuning_Sample, the device's score-job runner knows only the local node, the backfill knows only the Bedrock node and the local node, and the Portal's Workflow Tuning pages do not list the node. The user guide and the Portal CHANGELOG say that Workflow Tuning does not cover the node.

What was not validated, and therefore is not known to hold for this feature either:

- **Mistral 5 Nano** against a real server. Both models are covered by tests against a stand-in server only; the request and answer formats were measured against a real Qwen4-35B-A3B server.
- **A server with an API key.** The key file path, the Bearer header and the 401 answer are covered by the stand-in only.

The node itself has run inside a LocalServer on a device, from a built component, against a Qwen4-35B-A3B server. This feature has not: Requirement 10.4 asks for that run, and Requirement 10.6 asks for a run of the export code and the score-job code against a real Nibbler server before it. The run of Requirement 10.6 was made on 2026-12-27; task 10.2 of `tasks.md` records it.

Two more facts shape the requirements. The Portal cannot reach a Nibbler server: the server listens on the device itself or on the device's local network, and without an API key it answers only requests addressed by IP address or `localhost`. And only a LocalServer with this feature exports samples for the node, so only such a device can be offered for a score run.

## Glossary

Terms of `.kiro/specs/quality-prompt-tuning/requirements.md` keep their meaning: **Portal**, **LocalServer**, **Workflow_Definition**, **Use_Case**, **Workflow_Author**, **Anomaly_Mode**, **Verdict_Instruction**, **Verdict_Parser**, **Tuning_Sample**, **Sample_Export**, **Sample_Store**, **Tuning_Session**, **Candidate**, **Baseline_Candidate**, **Score_Run**, **Sample_Outcome**, **Score_Summary** and **Device_Score_Job**. The terms below are new or are narrowed for this feature.

- **Nibbler_Node**: A `nibbler_inference` node of a Workflow_Definition.
- **Nibbler_Server**: The OpenAI-style chat-completions server of the Nibbler app that a Nibbler_Node's `base_url` names. The app runs one model's server at a time.
- **Tunable_Rule**: The shared classification `is_anomaly_mode` and `is_tunable_node` in `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/anomaly_invocation.py`, vendored to the device, with the list `INSPECTION_NODE_TYPES`.
- **Frontend_Tunable_Rule**: The TypeScript port of the Tunable_Rule in `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.ts`.
- **Tunable_Node**: A node for which the Tunable_Rule answers true. After this feature: a Bedrock or local VLM/LLM node as today, or a Nibbler_Node in Anomaly_Mode.
- **Nibbler_Request_Builder**: `build_nibbler_invocation` and `parse_nibbler_response` in `workflow_core.nibbler_invocation`, which turn the node's settings, a rendered prompt and picture bytes into the request body and read the answer.
- **Nibbler_Processor**: `NibblerInferenceProcessor` in `src/backend/workflow_engine/nibbler_inference.py`, which runs the node's bindings after a pipeline run.
- **Nibbler_Transport**: The node's request path on the device, the function `invoke_nibbler` of `src/backend/workflow_engine/nibbler_inference.py`: the Key_File reader `read_api_key`, the timeout resolver, the HTTP client `_default_nibbler_invoker`, and the reading of the status and body into an answer or a Nibbler_Failure_Reason. The Nibbler_Processor and the Job_Runner both send through it.
- **Nibbler_Failure_Reason**: One of the fixed failure texts of the node, for example `could not connect to the Nibbler server at {base_url}: ...`, with the API_Key replaced by `***` wherever the server's words repeat it.
- **Connect_Failure**: An invocation that ends with the Nibbler_Failure_Reason that begins `could not connect to the Nibbler server at`: the server refused the connection, was not found, failed the TLS handshake or did not accept the connection within 5 seconds. A server that accepts the connection and then does not answer, loses the connection or answers with an HTTP status is not a Connect_Failure.
- **Early_Stop**: The end of a Device_Score_Job for a Nibbler_Node after five consecutive Connect_Failures (Requirement 5.12).
- **Key_File**: The file on the device that the node's `api_key_file` setting names. Only its path is stored with the workflow.
- **API_Key**: The content of the Key_File, sent as the request's Bearer token.
- **Prompt_Set**: The tunable settings of a Nibbler_Node: `prompt_template`, `system_prompt`, `max_tokens` and `reasoning_effort`.
- **Thinking_Level**: The value of a Nibbler_Node's `reasoning_effort`: `off`, `low`, `high` or `xhigh`. An absent value means `high`.
- **Nibbler_Fingerprint**: The fingerprint of a Nibbler_Node's Prompt_Set, computed by `nibbler_prompt_fingerprint` in `workflow_core.nibbler_invocation` over the four settings as a request carries them.
- **Node_Parameters**: The other settings of a Nibbler_Node that a request depends on: `base_url`, `model`, `api_key_file`, `send_images`, `max_image_dimension`, `temperature`, `top_p` and `timeout_s`.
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
3. THE Tuning_Sample SHALL record the answer text; the parsed verdict (`is_anomalous`, `confidence`) or, when the answer holds no verdict, the reason the node records for it; the Nibbler_Fingerprint of the node's Prompt_Set; and the run metadata keys that the node's `prompt_template` references.
4. THE Tuning_Sample SHALL NOT record the model's `reasoning_content`.
5. WHEN a Nibbler_Node runs in freeform mode, sends no picture (`send_images` unchecked or the `in` port not fed), or fails before an answer arrives, THE Nibbler_Processor SHALL enqueue nothing for that invocation.
6. WHILE Sample_Export is not configured on the device, THE Nibbler_Processor SHALL allocate no queue, construct no S3 client and send exactly the requests it sends before this feature.
7. IF the export of a sample raises, THEN THE Nibbler_Processor SHALL record the node result, the run metadata and the node status exactly as without the export.
8. THE sidecar of a Nibbler_Node's Tuning_Sample SHALL have the keys that the sidecar of an `llm_inference` sample has and no other key.
9. THE Tuning_Sample SHALL NOT hold the API_Key, any other content of the Key_File or the request's `Authorization` header.
10. THE module `src/backend/workflow_engine/nibbler_inference.py` SHALL still import without `workflow_engine.output_bindings` and without the package `workflow_engine.tuning`.
11. IF the answer text or a recorded run metadata value of a Tuning_Sample contains the API_Key, THEN THE device SHALL NOT export that sample, and SHALL log the skip at INFO with the execution and the node and without the API_Key.

### Requirement 3: Candidates are scored on a device through the node's own transport

**User Story:** As a Workflow_Author, I want a candidate for a Nibbler node scored by a device that reaches the Nibbler server, so that the score predicts what the deployed node will do.

#### Acceptance Criteria

1. WHEN a Score_Run is started for a Nibbler_Node, THE Tuning_API SHALL deliver it as a Device_Score_Job under the device eligibility rule of the local VLM/LLM node: the device exported samples for the node and reports the workflow.
2. THE Tuning_API SHALL NOT send a request to a Nibbler_Server and SHALL NOT invoke Bedrock for a Nibbler_Node.
3. THE manifest of the Device_Score_Job SHALL name node type `nibbler_inference` and SHALL carry identifiers, the Node_Parameters with the Candidate's Prompt_Set laid over them, the Prompt_Set as `prompt`, `systemPrompt`, `maxTokens` and `reasoningEffort` and, as in the manifest of every Device_Score_Job, with its system prompt also as `system_prompt` and its token budget, when the Candidate has one, also as `max_tokens`, the repeats and the Sample_Store keys of the samples, and nothing else.
4. WHEN the Job_Runner executes a manifest whose node type is `nibbler_inference`, THE Job_Runner SHALL replay each sample and repeat by reading the sample's picture bytes, rendering the `prompt_template` against the sample's recorded metadata, building the request with the Nibbler_Request_Builder and sending it through the Nibbler_Transport.
5. THE Job_Runner SHALL resolve the replay's settings in this order, later entries replacing earlier ones: the manifest's Node_Parameters; the node's settings as registered on this device; the four fields of the Candidate's Prompt_Set; `anomaly_mode` true.
6. THE Job_Runner SHALL read the Candidate's Prompt_Set from the manifest under the names the Tuning_API writes (`prompt`, `systemPrompt`, `maxTokens`, `reasoningEffort`) and under the node's setting names (`prompt_template`, `system_prompt`, `max_tokens`, `reasoning_effort`). A field that the Prompt_Set does not hold, or holds as null, SHALL leave the layered value as it is.
7. THE Job_Runner SHALL send, for a sample, a request body equal to the body the Nibbler_Processor sends for the same settings, rendered prompt and picture bytes.
8. THE Job_Runner SHALL read the Key_File on the device at each invocation and SHALL send the API_Key only as the request's Bearer token.
9. THE Sample_Outcome SHALL record the answer text as the raw answer, with the API_Key replaced by `***` where the answer repeats it, the output token count when the server reports one, the latency, and the category that `categorize_outcome` gives for the label and the parsed verdict.
10. WHEN the Job_Runner executes a manifest whose node type is absent or is not `nibbler_inference`, THE Job_Runner SHALL execute it exactly as before this feature.

### Requirement 4: The candidate fields are the prompt template, the system prompt, max_tokens and reasoning_effort

**User Story:** As a Workflow_Author, I want to vary the prompt, the system prompt, the token budget and the thinking level of a Nibbler node in a candidate, so that I tune what decides the node's verdicts and its speed.

#### Acceptance Criteria

1. THE Tuning_API SHALL read and write the prompt of a Nibbler_Node under the setting name `prompt_template`.
2. THE Tuning_API SHALL build the Baseline_Candidate of a Nibbler_Node from its `prompt_template`, `system_prompt`, `max_tokens` and the Thinking_Level that the node's `reasoning_effort` resolves to.
3. THE Tuning_API SHALL accept a Candidate's `max_tokens` from 1 upward, the bound of the node's catalog descriptor, and SHALL use the node's default, 1024 (`NIBBLER_DEFAULT_MAX_TOKENS`), for an empty value.
4. THE Tuning_API and the device SHALL compute the fingerprint of a Nibbler_Node's Prompt_Set with one function, over the four fields as a request carries them (an absent or unusable `max_tokens` is 1024, an absent or unusable `reasoning_effort` is `high`, a blank `system_prompt` is none), so that the Baseline_Candidate's fingerprint equals the fingerprint of a sample that was exported live or backfilled under the same Prompt_Set.
5. THE Tuning_API SHALL treat `base_url`, `model`, `api_key_file`, `send_images`, `max_image_dimension`, `temperature`, `top_p` and `timeout_s` as Node_Parameters that a Candidate does not change.
6. WHEN a Candidate of a Nibbler_Node is previewed, THE Tuning_API SHALL return the final user message as the Nibbler_Request_Builder builds it, with the Verdict_Instruction appended and the template shown unrendered, the system text or none when it is blank, the resolved `max_tokens`, the Thinking_Level and the node's `model`.
7. IF the node's `base_url` is not usable, THEN THE Tuning_API SHALL still return the preview, because a preview sends nothing.
8. THE Tuning_API SHALL return for a Nibbler_Node the preview warnings it returns for an `llm_inference` node with the same Prompt_Set.
9. WHEN a Candidate of a Nibbler_Node is previewed, its Thinking_Level is not `off` and its `max_tokens` is below 1024, THE Tuning_API SHALL add a warning that thinking counts toward `max_tokens`.
10. THE Tuning_API SHALL accept `off`, `low`, `high` and `xhigh` as a Candidate's Thinking_Level, SHALL refuse any other value, and SHALL use `high` for a new Candidate that names none.

### Requirement 5: A score job records each failure of the Nibbler server per sample

**User Story:** As a Workflow_Author, I want a score run to tell me when the Nibbler server was stopped, slow or refused a request, so that I do not mistake a server problem for a bad prompt.

#### Acceptance Criteria

1. IF the Nibbler_Server does not accept the connection, THEN THE Job_Runner SHALL record the Sample_Outcome with category `invocation_error` and the Nibbler_Failure_Reason that begins `could not connect to the Nibbler server at`.
2. IF the Nibbler_Server does not answer within the node's `timeout_s`, THEN THE Job_Runner SHALL record category `invocation_error` and the Nibbler_Failure_Reason that holds `did not answer within`.
3. IF the connection is lost before the answer is complete, THEN THE Job_Runner SHALL record category `invocation_error` and the Nibbler_Failure_Reason that holds `failed before the answer was complete`.
4. IF the Nibbler_Server answers with an HTTP status other than 200, THEN THE Job_Runner SHALL record category `invocation_error` and the Nibbler_Failure_Reason that holds `returned HTTP` with the status and at most 300 characters of the server's message.
5. IF the answer is not a chat completion, names another model than the node's `model`, or is empty because `max_tokens` was used up before the answer began, THEN THE Job_Runner SHALL record category `invocation_error` and the node's Nibbler_Failure_Reason for that case.
6. IF the Key_File is missing, unreadable, empty, not text, too long or holds a control character, or the node's `base_url` is not usable, THEN THE Job_Runner SHALL record category `invocation_error` with the node's Nibbler_Failure_Reason and SHALL send no request for that sample.
7. IF the answer holds no verdict, THEN THE Job_Runner SHALL record category `parse_failure` with the raw answer and the node's reason for an answer without a verdict.
8. THE Job_Runner SHALL send one request per sample and repeat, without a retry.
9. WHEN a Sample_Outcome is recorded as a failure, THE Job_Runner SHALL continue with the remaining samples and, unless the Early_Stop ends the job, SHALL report the job `completed` when every planned invocation has an outcome.
10. WHILE a Device_Score_Job for a Nibbler_Node runs, THE Job_Runner SHALL report progress to the Portal at intervals shorter than the Portal's silence limit of 900 seconds, for every `timeout_s` the node's catalog descriptor allows.
11. THE error text of a Sample_Outcome and of a job report SHALL NOT hold the API_Key.
12. WHEN five consecutive invocations of a Device_Score_Job for a Nibbler_Node each end in a Connect_Failure, THE Job_Runner SHALL write the outcomes produced so far, the five included, SHALL send no further request, and SHALL report the job `failed` with a reason that names the five consecutive failures and the last Nibbler_Failure_Reason.
13. THE Job_Runner SHALL count an invocation as a Connect_Failure only when the transport could not connect, and SHALL set the count back to zero after an invocation that ends in any other way.
14. WHEN the device reports a Device_Score_Job `failed`, THE Tuning_API SHALL end the Score_Run as failed with the device's reason and with the Score_Summary of the outcomes it ingested, and SHALL free the session for another run. This is what the Tuning_API does for every device job today; the criterion states it for the Early_Stop.

### Requirement 6: Earlier runs are backfilled from the nibbler section of the run metadata

**User Story:** As a Workflow_Author, I want the runs a device made before sample export was enabled to become samples, so that a tuning session has pictures from the first day.

#### Acceptance Criteria

1. WHEN the Backfill walks a registration that holds a Nibbler_Node in Anomaly_Mode, THE Backfill SHALL read the node's recorded outcome from `nibbler.{nodeId}` of the run metadata and the answer from its `generated_text`.
2. THE Backfill SHALL pair the persisted `in` frame of the node with the persisted `reference` frame when one exists, by the rule it uses for an `llm_inference` node.
3. THE Backfill SHALL record the verdict from the outcome's `is_anomalous` and `confidence`, the Nibbler_Fingerprint of the registered Prompt_Set, the metadata keys the registered `prompt_template` references, and source `backfill`.
4. IF the node's recorded outcome holds `error`, or the `in` frame is missing or unreadable, THEN THE Backfill SHALL skip that execution and count it under the existing skip reason.
5. WHERE the registered node has `send_images` unchecked, THE Backfill SHALL export no sample for the node, because the model did not see the persisted frames.
6. THE Backfill SHALL keep its one-shot rule: a device whose marker file exists exports nothing.
7. THE Backfill SHALL produce, for every `bedrock_inference` and `llm_inference` node, the samples it produces before this feature.
8. IF the recorded answer or a recorded metadata value of an execution contains the API_Key that the node's Key_File holds when the Backfill runs, THEN THE Backfill SHALL skip that execution and count it under the skip reason `answer_holds_api_key`. IF the Key_File cannot be read, THEN THE Backfill SHALL export without this comparison.

### Requirement 7: The Portal names the node on the tuning pages

**User Story:** As a Workflow_Author, I want the tuning pages to name a Nibbler node as such and to tell me where its score runs execute, so that I know what I am tuning.

#### Acceptance Criteria

1. THE Tuning_UI SHALL show the type of a Nibbler_Node on the overview as `Nibbler (local server)`.
2. THE Tuning_API SHALL report the model of a Nibbler_Node as its `model` setting, and as `qwen4-35b-a3b-nibbler` when the setting is absent or blank.
3. WHEN the node of a Tuning_Session is a Nibbler_Node, THE Tuning_UI SHALL show the device picker on the Score runs tab, SHALL state that the run executes on the selected device against the Nibbler server that device reaches, and SHALL state that a run stops when the server cannot be reached five times in a row.
4. WHEN the node of a Tuning_Session is a Nibbler_Node, THE Tuning_UI SHALL label the Candidate's prompt field `Prompt template`, SHALL state that placeholders are rendered on the device, and SHALL offer the four Thinking_Levels as a field of the Candidate.
5. THE messages of the Tuning_UI and of the Tuning_API that list the kinds of Tunable_Node SHALL name the Nibbler node in anomaly mode: the three `NODE_NOT_TUNABLE` messages of the Tuning_API, and in the Tuning_UI the apply refusal, the two empty states and the header of the overview, and the tool description of the landing page.
6. THE Tuning_API SHALL return the node's settings to the Tuning_UI with the `api_key_file` path and without the API_Key, which the Portal never holds.
7. THE Samples tab, the Compare tab, the synthetic negatives and the outcome views SHALL treat a Nibbler_Node's samples and outcomes as they treat those of an `llm_inference` node.
8. THE user guide chapter `docs/user-guide/09-workflow-tuning.md` SHALL describe tuning of a Nibbler node. `docs/user-guide/02-use-cases.md` and the Use Cases page's description of tuning sample export SHALL name the Nibbler node among the inspections whose pictures a device uploads. `docs/user-guide/08-workflows.md` SHALL no longer say that Workflow Tuning does not cover the node. `edge-cv-portal/CHANGELOG.md` SHALL gain an entry for the feature; the earlier entry keeps its sentence that Workflow Tuning does not cover the node, as history, and the new entry says that it replaces that sentence.

### Requirement 8: Applying a candidate writes the node's settings back

**User Story:** As a Workflow_Author, I want the winning candidate saved into the Nibbler node as a new workflow version, so that packaging and deployment take over from there.

#### Acceptance Criteria

1. WHEN the selected Candidate of a Nibbler_Node is applied, THE Tuning_API SHALL save a new Workflow_Definition version in which the node's `prompt_template`, `system_prompt`, `max_tokens` and `reasoning_effort` carry the Candidate's Prompt_Set.
2. THE Tuning_API SHALL change no other setting of the node, no other node and no connection.
3. WHEN the Candidate's Prompt_Set equals the node's Prompt_Set, THE Tuning_API SHALL produce a document identical to the previous latest version. To that end `reasoning_effort` is written only when the Candidate's Thinking_Level differs from the level the node's setting resolves to.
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

1. THE LocalServer version floor for the `nibbler_inference` node SHALL exist in the packaging and deployment checks before this feature is released. It exists: `NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS` of `edge-cv-portal/backend/functions/workflow_packaging.py` and `nibbler_inference_feature_floor_for` of `edge-cv-portal/backend/functions/deployments.py`, configured per deployment as `nibblerInferenceMinLocalServerVersions`.
2. THE Tuning_API SHALL offer for a Score_Run only devices that exported samples for the node, which only a LocalServer with this feature does.
3. THE user guide SHALL name the Portal CHANGELOG entry from whose release on a LocalServer exports samples and scores candidates for a Nibbler node.
4. THE feature SHALL be run on a device from a built LocalServer component before it is called done, as `.kiro/steering/builds.md` asks.
5. THE feature's tests SHALL run against the stand-in server `test/backend-test/workflow_engine/nibbler_stand_in.py` and SHALL need neither a Nibbler server nor a GPU.
6. THE export code and the score-job code of the feature SHALL be run against a real Nibbler server before the device run of 10.4; `tasks.md` records where and with which model.

### Requirement 11: The API key stays on the device

**User Story:** As a device owner, I want the Nibbler API key to stay in its file on the device, so that tuning does not spread it.

#### Acceptance Criteria

1. THE Sample_Export, the Backfill, the Job_Runner and the Tuning_API SHALL NOT write the API_Key or any other content of the Key_File to the Sample_Store, the job manifest, an outcome batch, a device shadow, the Portal's tables or a log, whatever the server answers.
2. THE Job_Runner SHALL replace the API_Key by `***` in every error text and in every raw answer it records after the Key_File was read.
3. THE feature's tests SHALL use obvious dummy values for an API_Key.

## Decisions of the owner

The first version of this document left seven questions open and named, for each, the answer it was written to. A pick for each question was put to the owner, who confirmed all seven on 2026-12-26 with the words "rec all". The table records each question, the answer, who gave it, and what the answer changed in this document.

| # | Question | Answer | Given by | What it changed here |
|---|----------|--------|----------|----------------------|
| 1 | Does `reasoning_effort` join the candidate fields? Thinking counts toward `max_tokens`, so the two settings interact: the same verdict prompt used 144 tokens with thinking on and 18 with it off. | Yes. A Candidate of a Nibbler_Node has four fields. | The owner, 2026-12-26 ("rec all") | The first version was written to "no". Changed: the glossary (Prompt_Set, Node_Parameters, new Thinking_Level and Nibbler_Fingerprint), 3.3, 3.5, 3.6, the title of Requirement 4, 4.2, 4.4, 4.5, 4.6, 4.9, 6.3, 7.4, 8.1 and 8.3. New: 4.10. |
| 2 | Should a score job stop early when the server cannot be reached? A stopped server costs up to 5 seconds per sample, and the session's run lock is held meanwhile. | Yes. A job stops after five consecutive failures to connect to the server. | The owner, 2026-12-26 ("rec all") | The first version was written to "no early stop". Changed: the glossary (new Connect_Failure and Early_Stop), 5.9 and 7.3. New: 5.12, 5.13 and 5.14. |
| 3 | Should devices that already ran the backfill get a second pass for Nibbler nodes? | No second pass. | The owner, 2026-12-26 ("rec all") | Nothing. 6.6 stands as written: a device whose marker file exists exports nothing, so its earlier Nibbler runs are not backfilled. |
| 4 | Is tuning wanted for a text-only Nibbler node (`send_images` unchecked)? | No. | The owner, 2026-12-26 ("rec all") | Nothing. 2.5 and 6.5 stand as written: such a node exports no sample and is listed on the overview with zero samples. |
| 5 | What happens to a sample whose answer repeats the API key? | The device skips the export of an answer that contains the API key. | The owner, 2026-12-26 ("rec all") | The first version was written to "the answer is exported as the run metadata holds it". Changed: 3.9, 11.1 and 11.2. New: 2.11 and 6.8. |
| 6 | The label of the node type. | `Nibbler (local server)`. | The owner, 2026-12-26 ("rec all") | Nothing. 7.1 stands as written. |
| 7 | The same spelling gap in local-node score jobs. Read from the code and not reproduced by a test: the Tuning_API writes the manifest's Prompt_Set as `prompt`, `systemPrompt` and `maxTokens`, and `JobRunner.resolve_parameters` reads `system_prompt` and `max_tokens` from it. | The local node's score-job path stays as it is in this change. | The owner, 2026-12-26 ("rec all") | Nothing. 9.2 stands as written, and 3.6 closes the gap for a Nibbler_Node only. The suspected gap of the local node is handled in separate work, which reproduces it first and, if it is real, fixes it in a change of its own. That work is done: the gap was reproduced and fixed on `main` (the entry "Fixed - Workflow tuning scores a VLM on device candidate with its own system prompt and max_tokens" of `edge-cv-portal/CHANGELOG.md`), and this branch took `main` in with the fix before the score job of this feature was written. The answer therefore means the local node's path as that fix left it, which this feature does not change. Since the fix, the manifest of every Device_Score_Job carries the Candidate's system prompt and token budget under both names, which 3.3 states for a Nibbler_Node too. |

### What the answers left to this document

The answers do not decide the points below. Each is the reading this document is written to, and none was put to the owner.

- **The key check covers the whole sample and both export paths** (2.11, 6.8). Answer 5 names the answer text. The check also covers a recorded run metadata value of the sample, for example the text of another Nibbler node that the template reads, and the Backfill makes it as well as the live export.
- **A score job masks the key in the raw answer** (3.9, 11.2). A job needs one outcome per sample, so it cannot skip one. It records the raw answer with the key replaced by `***` and parses the verdict from the unmasked text.
- **The thinking warning has a threshold** (4.9). The first version warned whenever thinking was on, which was written when `off` was the node's default. With `high` as the default that warning would show on every default Candidate. It shows when the Thinking_Level is not `off` and `max_tokens` is below 1024, the node's default budget.
- **An answer without a verdict is recorded with the node's own words** (2.3, 5.7), in the exported sample and in the outcome, and not with the Verdict_Parser's message.
- **A Candidate created without a Thinking_Level gets `high`** (4.10), the node's default.
- **Applying writes `reasoning_effort` only when the level changes** (8.3), so that a definition without the setting stays without it.
- **A key that is a common word.** With a key such as `test`, every answer that contains that word is left out of the samples, and a score run shows `***` in its place. The user guide and the CHANGELOG entry say so.
