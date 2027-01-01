# Requirements Document

## Introduction

The Nibbler Inference node (type id `nibbler_inference`) lets a DDA workflow ask a VLM or LLM that a Nibbler server hosts. The node is a client: DDA does not install, host or manage Nibbler. This feature adds **Workflow Tuning** for that node, so that a Workflow_Author can collect the pictures the node really sent, label them, score candidate prompts against them and apply the best one, as is possible today for the Bedrock Inference node and the local VLM/LLM Inference node.

The owner first asked for this as later work: "leave this as a spec for a later run and not initial support. but I do want it eventually". This document was written as that spec on 2026-12-23. On 2026-12-26 the owner asked for the design and the implementation, and answered the seven questions that the first version had left open (section "Decisions of the owner"). This version is brought up to date with the node as it is now and with those answers. `tasks.md` records what is implemented: a ticked box is done, an open box is not.

A review of the implementation on 2026-12-27 left seven findings, none of them blocking. The owner answered the five that needed a decision (section "Decisions of the owner", "The review's findings of 2026-12-27"). This version carries those answers: Requirements 2.11, 3.5 and 6.8 are reworded, and 3.11, 7.9 and 7.10 are new. By then the node was merged to `main`, and the branch of this feature was built again on that `main`: it was `main` with this feature on top, it held no merge, and it held the node as merged.

A second review, of the branch as built again, left five findings on 2026-12-27, none of them blocking. The owner answered them on 2026-12-29 (section "Decisions of the owner", "The second review's findings of 2026-12-27"). This version carries those answers too: Requirements 2.11, 3.5, 3.11, 6.8 and 7.3 are reworded, and 3.12 is new.

A third review, of the branch with those answers, left two findings on 2026-12-30, none of them blocking. Both are about one reason of Requirement 3.11. The owner answered them on 2026-12-30 (section "Decisions of the owner", "The third review's findings of 2026-12-30"), and this version carries that answer: Requirement 3.11 is reworded. By then `main` held a fix of the shared Verdict_Parser, and the branch was built again on that `main` in the same way.

On 2027-01-01 the branch took in a newer `main` by one merge commit, without rewriting its commits. That `main` holds the fix by which a score job reaches the device, and the device takes it also when it arrives after its notification (the Portal CHANGELOG entry "Fixed - Workflow Tuning: a score job reaches the device, and the device takes it also when it arrives after its notification"). The same day the owner answered how the time budget of a job that the device takes late is handled (section "Decisions of the owner", "The time budget of a job that the device takes late, 2027-01-01"), and this version carries that answer: Requirement 5.10 gains a note.

What the node is, before this feature:

- The node: its catalog descriptor with 13 settings, the compiler's binding and capture plan, the shared request builder `workflow_core.nibbler_invocation`, and the device processor `NibblerInferenceProcessor` in `src/backend/workflow_engine/nibbler_inference.py` with its own HTTP transport.
- Its defaults: `reasoning_effort` is `high` (`NIBBLER_DEFAULT_REASONING_EFFORT`) and `max_tokens` is 1024 (`NIBBLER_DEFAULT_MAX_TOKENS`). A request resolves the two settings with `resolve_nibbler_reasoning_effort` and `resolve_nibbler_max_tokens`, so an absent or unusable value becomes the default. Thinking counts toward `max_tokens`.
- The node result under `metadata["nibbler"][nodeId]`: `{"generated_text": text}` in freeform mode; with `is_anomalous` and `confidence` in anomaly mode, both also merged flat into the run metadata; `{"error": reason}` on a failure, with `generated_text` as well when an answer arrived that held no verdict; `model` and `generation_metrics` when the server names them.
- Its own wording of an answer without a verdict: `the model's answer did not contain the expected JSON object {"is_anomalous": ..., "confidence": ...}:` followed by an excerpt of the answer. The node does not record the Verdict_Parser's message, which names Bedrock.
- Its reading of a verdict: the shared Verdict_Parser, `parse_verdict` of `workflow_core.anomaly_invocation`. Since the fix of the Portal CHANGELOG entry "Fixed - Anomaly mode reads a verdict that other text with braces follows", which `main` holds, the parser also reads a verdict object that other text with braces stands before or after, and an answer that it read before gives the same verdict. In this document an answer holds no verdict when that parser reads none from it.
- The node's frames in the run artifacts (`{capture_id}.node.{nodeId}.in.jpg` and the `reference` one), its answer in the device web UI and in Debug Mode records.
- The LocalServer version floor. A LocalServer built before the node skips the binding and shows the node as successful. So the Portal packages and deploys a workflow with the node only against a LocalServer at or above the floor configured for the deployment (`nibblerInferenceMinLocalServerVersions`).
- No tuning. Before this feature the shared rule `is_tunable_node` answers false for the node whatever its settings, the node exports no Tuning_Sample, the device's score-job runner knows only the local node, the backfill knows only the Bedrock node and the local node, and the Portal's Workflow Tuning pages do not list the node. The user guide and the Portal CHANGELOG say that Workflow Tuning does not cover the node.

What was not validated, and therefore is not known to hold for this feature either:

- **Mistral 5 Nano** against a real server. Both models are covered by tests against a stand-in server only; the request and answer formats were measured against a real Qwen4-35B-A3B server.
- **A server with an API key.** The key file path, the Bearer header and the 401 answer are covered by the stand-in only.

The node itself has run inside a LocalServer on a device, from a built component, against a Qwen4-35B-A3B server. This feature has not: Requirement 10.4 asks for that run, and Requirement 10.6 asks for a run of the export code and the score-job code against a real Nibbler server before it. The run of Requirement 10.6 was first made on 2026-12-27, before the review. Task 10.2 of `tasks.md` records each run and what it showed.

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
11. IF the answer text, the confidence of the verdict parsed from it, or a recorded run metadata value of a Tuning_Sample, a text or a number, contains the API_Key, THEN THE device SHALL NOT export that sample, and SHALL log the skip at INFO with the execution and the node and without the API_Key. A number is compared as the text the sidecar writes for it.

### Requirement 3: Candidates are scored on a device through the node's own transport

**User Story:** As a Workflow_Author, I want a candidate for a Nibbler node scored by a device that reaches the Nibbler server, so that the score predicts what the deployed node will do.

#### Acceptance Criteria

1. WHEN a Score_Run is started for a Nibbler_Node, THE Tuning_API SHALL deliver it as a Device_Score_Job under the device eligibility rule of the local VLM/LLM node: the device exported samples for the node and reports the workflow.
2. THE Tuning_API SHALL NOT send a request to a Nibbler_Server and SHALL NOT invoke Bedrock for a Nibbler_Node.
3. THE manifest of the Device_Score_Job SHALL name node type `nibbler_inference` and SHALL carry identifiers, the Node_Parameters with the Candidate's Prompt_Set laid over them, the Prompt_Set as `prompt`, `systemPrompt`, `maxTokens` and `reasoningEffort` and, as in the manifest of every Device_Score_Job, with its system prompt also as `system_prompt` and its token budget, when the Candidate has one, also as `max_tokens`, the repeats and the Sample_Store keys of the samples, and nothing else.
4. WHEN the Job_Runner executes a manifest whose node type is `nibbler_inference`, THE Job_Runner SHALL replay each sample and repeat by reading the sample's picture bytes, rendering the `prompt_template` against the sample's recorded metadata, building the request with the Nibbler_Request_Builder and sending it through the Nibbler_Transport.
5. THE Job_Runner SHALL resolve the replay's settings in this order, later entries replacing earlier ones: the defaults of the node's catalog descriptor; the manifest's Node_Parameters without `base_url`, `model` and `api_key_file`; the node's settings in a registration of the workflow that this device runs, which is a registration with the status `registered`; the four fields of the Candidate's Prompt_Set; `anomaly_mode` true. `base_url`, `model` and `api_key_file` SHALL be those of the node in that registration, or the node's defaults where it leaves them out, and never the manifest's.
6. THE Job_Runner SHALL read the Candidate's Prompt_Set from the manifest under the names the Tuning_API writes (`prompt`, `systemPrompt`, `maxTokens`, `reasoningEffort`) and under the node's setting names (`prompt_template`, `system_prompt`, `max_tokens`, `reasoning_effort`). A field that the Prompt_Set does not hold, or holds as null, SHALL leave the layered value as it is.
7. THE Job_Runner SHALL send, for a sample, a request body equal to the body the Nibbler_Processor sends for the same settings, rendered prompt and picture bytes.
8. THE Job_Runner SHALL read the Key_File on the device at each invocation and SHALL send the API_Key only as the request's Bearer token.
9. THE Sample_Outcome SHALL record the answer text as the raw answer, with the API_Key replaced by `***` where the answer repeats it, the output token count when the server reports one, the latency, and the category that `categorize_outcome` gives for the label and the parsed verdict.
10. WHEN the Job_Runner executes a manifest whose node type is absent or is not `nibbler_inference`, THE Job_Runner SHALL execute it exactly as before this feature.
11. IF no registration of the workflow that this device runs holds the manifest's node as a `nibbler_inference` Tunable_Node, or the device's registrations cannot be read, THEN THE Job_Runner SHALL send no request, SHALL write no outcome and SHALL report the job `failed` with a reason that names the node and the workflow and says which of three cases it is: the device holds registrations of the workflow, runs none of them, and not all of them have the status `removed`, and the reason then begins with what to do and names the newest three of these registrations with their status and the number of the others; the device runs no registration that holds the node, which includes a device whose registrations of the workflow all have the status `removed`; or the device's registrations cannot be read.
12. IF the confidence of a verdict, written as the outcome batch writes a number, contains the API_Key, THEN THE Job_Runner SHALL record the Sample_Outcome with the confidence null, and with its category and its other fields as for any other answer with a verdict.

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
10. WHILE a Device_Score_Job for a Nibbler_Node runs, THE Job_Runner SHALL report progress to the Portal at intervals shorter than the Portal's silence limit of 900 seconds, for every `timeout_s` the node's catalog descriptor allows. Note: the Portal counts the silence limit for the first batch from the dispatch of the job, not from its start on the device, so this criterion keeps a Score_Run within the limit only when the device starts the job within about 175 seconds of the dispatch with a `timeout_s` of 600, and within about 715 seconds with the default of 60. A job that the device starts later, for example behind another job on the same device, can have its Score_Run ended as failed while the device still runs it. The owner kept this and asked for the limit to be stated (T1 in "Decisions of the owner").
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
8. IF the recorded answer, the recorded confidence of the verdict or a recorded metadata value of an execution, a text or a number, contains the API_Key that the node's Key_File holds when the Backfill runs, THEN THE Backfill SHALL skip that execution and count it under the skip reason `answer_holds_api_key`. IF the Key_File cannot be read, THEN THE Backfill SHALL export without this comparison.

### Requirement 7: The Portal names the node on the tuning pages

**User Story:** As a Workflow_Author, I want the tuning pages to name a Nibbler node as such and to tell me where its score runs execute, so that I know what I am tuning.

#### Acceptance Criteria

1. THE Tuning_UI SHALL show the type of a Nibbler_Node on the overview as `Nibbler (local server)`.
2. THE Tuning_API SHALL report the model of a Nibbler_Node as its `model` setting, and as `qwen4-35b-a3b-nibbler` when the setting is absent or blank.
3. WHEN the node of a Tuning_Session is a Nibbler_Node, THE Tuning_UI SHALL show the device picker on the Score runs tab, SHALL state that the run executes on the selected device against the Nibbler server that device reaches, SHALL state that the run uses the server address, the model and the key file of the node as it is deployed on that device and not those of the latest workflow version, and SHALL state that a run stops when the server cannot be reached five times in a row.
4. WHEN the node of a Tuning_Session is a Nibbler_Node, THE Tuning_UI SHALL label the Candidate's prompt field `Prompt template`, SHALL state that placeholders are rendered on the device, and SHALL offer the four Thinking_Levels as a field of the Candidate.
5. THE messages of the Tuning_UI and of the Tuning_API that list the kinds of Tunable_Node SHALL name the Nibbler node in anomaly mode: the three `NODE_NOT_TUNABLE` messages of the Tuning_API, and in the Tuning_UI the apply refusal, the two empty states and the header of the overview, and the tool description of the landing page.
6. THE Tuning_API SHALL return the node's settings to the Tuning_UI with the `api_key_file` path and without the API_Key, which the Portal never holds.
7. THE Samples tab, the Compare tab, the synthetic negatives and the outcome views SHALL treat a Nibbler_Node's samples and outcomes as they treat those of an `llm_inference` node.
8. THE user guide chapter `docs/user-guide/09-workflow-tuning.md` SHALL describe tuning of a Nibbler node. `docs/user-guide/02-use-cases.md` and the Use Cases page's description of tuning sample export SHALL name the Nibbler node among the inspections whose pictures a device uploads. `docs/user-guide/08-workflows.md` SHALL no longer say that Workflow Tuning does not cover the node. `edge-cv-portal/CHANGELOG.md` SHALL gain an entry for the feature; the earlier entry keeps its sentence that Workflow Tuning does not cover the node, as history, and the new entry says that it replaces that sentence.
9. WHEN the starter template is inserted into a Candidate of a Nibbler_Node, THE Tuning_UI SHALL set the draft's `max_tokens` to the `defaultMaxTokens` of the session's node view. For the other node types it SHALL set 512, as before this feature.
10. THE `NO_ELIGIBLE_DEVICE` message of the Tuning_API SHALL say, for a Nibbler_Node, that a Nibbler score run cannot be executed. The message for an `llm_inference` node SHALL stay as it is.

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
| 7 | The same spelling gap in local-node score jobs. Read from the code and not reproduced by a test: the Tuning_API writes the manifest's Prompt_Set as `prompt`, `systemPrompt` and `maxTokens`, and `JobRunner.resolve_parameters` reads `system_prompt` and `max_tokens` from it. | The local node's score-job path stays as it is in this change. | The owner, 2026-12-26 ("rec all") | Nothing. 9.2 stands as written, and 3.6 closes the gap for a Nibbler_Node only. The suspected gap of the local node is handled in separate work, which reproduces it first and, if it is real, fixes it in a change of its own. That work is done: the gap was reproduced and fixed on `main` (the entry "Fixed - Workflow tuning scores a VLM on device candidate with its own system prompt and max_tokens" of `edge-cv-portal/CHANGELOG.md`), and the feature stands on a `main` that holds the fix. The answer therefore means the local node's path as that fix left it, which this feature does not change. Since the fix, the manifest of every Device_Score_Job carries the Candidate's system prompt and token budget under both names, which 3.3 states for a Nibbler_Node too. |

### The review's findings of 2026-12-27

A review of the implementation left seven findings, none of them blocking. Five needed a decision. A pick for each was put to the owner, who confirmed all five on 2026-12-27 with the words "rec all for tuning findings". The table records each finding, the answer, who gave it, and what the answer changed in this document.

| # | Finding | Answer | Given by | What it changed here |
|---|---------|--------|----------|----------------------|
| F1 | The manifest named the server and the key file where the registration did not. A score job started from the manifest's settings, and the device's registration replaced only the settings it held. So the manifest's `base_url`, `model` and `api_key_file` stood when the workflow was not registered on the device, when the registered version held the node in freeform mode or under another id, when the registration could not be read, or when the registered node left them out. The manifest holds the Portal's latest Workflow_Definition, which can be saved and scored without being packaged or deployed. A saved definition could therefore name the address that a device posts sample pictures to, and the file whose content it sends as the Bearer token. | Take the address, model and key file from the device's registration only, and fail a job for a node the device has not registered. | The owner, 2026-12-27 ("rec all for tuning findings") | Changed: 3.5. New: 3.11. |
| F2 | A replay sent no `temperature` and no `top_p` for a definition that leaves them out. A run sends the defaults of the node's catalog descriptor for them, because the compiler lays those defaults under the node's values. The server's own defaults then applied to the replay and not to the run. | Send the defaults in the replay too. | The owner, 2026-12-27 ("rec all for tuning findings") | Changed: 3.5. |
| F3 | The key check read texts only. A number of the recorded metadata was not compared, so with a key made of digits a sidecar could hold the key's characters. | Check numbers as well. | The owner, 2026-12-27 ("rec all for tuning findings") | Changed: 2.11 and 6.8. |
| F4 | The starter template gave a Candidate of a Nibbler_Node 512 tokens, half the node's default, with a prompt that asks for reasoning before the verdict. The thinking warning of 4.9 showed as soon as the template was inserted. | Keep the node's default. | The owner, 2026-12-27 ("rec all for tuning findings") | New: 7.9. |
| F6 | The refusal of a Score_Run without an eligible device said "a VLM score run" for a Nibbler_Node. | Word it for both kinds. | The owner, 2026-12-27 ("rec all for tuning findings") | New: 7.10. |

F5 and F7 needed no decision. Both were about what the branch had taken in from `main`, and both are closed by the rebuild of the branch on `main`.

### The second review's findings of 2026-12-27

A second review, of the branch as built again on `main`, left five findings, R1 to R5, none of them blocking. A pick for each was put to the owner, who confirmed all five on 2026-12-29 with the words "rec all". The table records each finding, the answer, who gave it, and what the answer changed in this document.

| # | Finding | Answer | Given by | What it changed here |
|---|---------|--------|----------|----------------------|
| R1 | A score job read every registration of the workflow on the device, whatever its status, the newest first. The device's watcher deletes no registration: it marks a lower version whose folder is still on the device as `superseded` and writes its registration time anew. On a device that still held an older version's folder, a job could therefore take the server address, the model and the key file of a version that the device had retired, also where the version that the device runs holds the node in freeform mode. | Read only the registration the device currently runs. A registration that the device has retired does not count, whatever its status is called. | The owner, 2026-12-29 ("rec all") | Changed: 3.5 and 3.11. |
| R2 | Every device test of the registration lookup held one registration, and the fake session of those tests returned it whatever the query asked. No test failed if the filter by workflow or the order of the lookup was lost. | Add the two tests the review names: over a real device database, one in which only another workflow holds a node of the manifest's id, and one with two registrations of the workflow. | The owner, 2026-12-29 ("rec all") | Nothing in the requirements. Task 4.8 holds the tests. |
| R3 | The key check and the mask did not read the confidence of the verdict, which a sidecar and a Sample_Outcome record as a number. With a key made of digits that the model gives as its confidence, an outcome batch held the key's digits, and so did a sidecar when the answer wrote the number in another notation than the sidecar does. | Check that number too, and leave the confidence out of an outcome when it holds the key. For an exported sample the owner's earlier answer stands: the device skips the export of an answer whose values contain the key. | The owner, 2026-12-29 ("rec all") | Changed: 2.11 and 6.8. New: 3.12. |
| R4 | One sentence of the record of the second run against a real Nibbler server, which is not a file of the repository, said that the device tests cover a registration of another status and several registrations of one workflow. They covered neither. | Correct it. | The owner, 2026-12-29 ("rec all") | Nothing. The record was corrected where it is kept. |
| R5 | The Portal's preview and node view name the model of the latest workflow version, while a device sends the model of the node as the device has it deployed, to that node's address. No outcome records either. | Add one sentence on the Score runs tab that says so: a score run on a device uses the server address, the model and the key file of the node as deployed on that device, and not those of the latest definition. | The owner, 2026-12-29 ("rec all") | Changed: 7.3. |

### The third review's findings of 2026-12-30

A third review, of the branch with the answers on R1 to R5, left two findings, V1 and V2, none of them blocking. Both are about the reason of 3.11 for a device that holds registrations of the workflow and runs none of them. The orchestrator put this proposal to the owner: "keep the message, put the fix-it sentence first, name only the newest three versions plus a count of the rest, and use the plain "not registered" message when every version was removed." The owner answered "go" on 2026-12-30, to that proposal and to the last round of this work with it: the branch built again on `main`, which then held the fix of the Verdict_Parser, and the suites and the run of 10.6 made again. The table records each finding, the answer, who gave it, and what the answer changed in this document.

| # | Finding | Answer | Given by | What it changed here |
|---|---------|--------|----------|----------------------|
| V1 | The reason named every registration of the workflow that the device does not run. The device's watcher deletes no registration and keeps one with the status `removed` for each version whose folder is gone, so on a device with a long deployment history the reason listed that history. A job report carries the first 512 characters of a reason: with a workflow id of the Portal the reason passed that at five versions and lost its last sentence, the one that says what to do, at about ten. And on a device whose versions of the workflow were all removed, the reason said that the device holds versions whose folders are gone. | Put the fix-it sentence first, name only the newest three versions plus a count of the rest, and use the plain "not registered" message when every version was removed. | The owner, 2026-12-30 ("go") | Changed: 3.11. |
| V2 | That reason, a reason of its own for a device that holds registrations of the workflow and runs none of them, was the orchestrator's working choice of 2026-12-29, which the owner had not confirmed. | Keep the message. | The owner, 2026-12-30 ("go") | Nothing more than V1 changed: 3.11 keeps a reason of its own for that case. |

### The time budget of a job that the device takes late, 2027-01-01

With the merge of a `main` that holds the fix of the delivery of a score job, the device takes a job that reaches its local copy of the shadow after the notification, where before it took such a job only at a later notification or LocalServer start. How much of the Portal's 900 seconds such a job has left for its first batch was read from the code, and three choices were put to the owner: keep the code and state the limit; let the device write the first batch of a Nibbler job after its first request; or let the Portal count the device's first `running` report as progress. The owner answered "A", the first, on 2027-01-01. The second and the third are not taken. The third is kept for separate work on the lifecycle of a score job.

| # | Finding | Answer | Given by | What it changed here |
|---|---------|--------|----------|----------------------|
| T1 | The Job_Runner counts the 120 seconds of its flush by time from the job's start on the device, and the Portal counts the 900 seconds for the first batch from the dispatch. So the first batch is in time only when the device starts the job within about 175 seconds of the dispatch with a `timeout_s` of 600, or within about 715 seconds with the default of 60. A job in the local copy at its notification, and a job that one of the reads after a single notification finds, are in time. A job that further notifications keep waiting, a job that reaches the local copy after the reads have ended, and a job that waits behind another job for the device's one worker can start later. The Portal then ends the Score_Run as failed while the device runs the job, and the device runs the job to its end. | Keep the code, and state the limit in the user guide, the CHANGELOG entry and this spec. | The owner, 2027-01-01 ("A") | Changed: 5.10, which gains a note. |

### What the answers left to this document

The answers do not decide the points below. Each is the reading this document is written to, and none was put to the owner.

- **The key check covers the whole sample and both export paths** (2.11, 6.8). Answer 5 names the answer text. The check also covers a recorded run metadata value of the sample, for example the text of another Nibbler node that the template reads, and the Backfill makes it as well as the live export.
- **A score job masks the key in the raw answer** (3.9, 11.2). A job needs one outcome per sample, so it cannot skip one. It records the raw answer with the key replaced by `***` and parses the verdict from the unmasked text.
- **The thinking warning has a threshold** (4.9). The first version warned whenever thinking was on, which was written when `off` was the node's default. With `high` as the default that warning would show on every default Candidate. It shows when the Thinking_Level is not `off` and `max_tokens` is below 1024, the node's default budget.
- **An answer without a verdict is recorded with the node's own words** (2.3, 5.7), in the exported sample and in the outcome, and not with the Verdict_Parser's message.
- **A Candidate created without a Thinking_Level gets `high`** (4.10), the node's default.
- **Applying writes `reasoning_effort` only when the level changes** (8.3), so that a definition without the setting stays without it.
- **A key that is a common word.** With a key such as `test`, every answer that contains that word is left out of the samples, and a score run shows `***` in its place. The user guide and the CHANGELOG entry say so.

The answers on the review's findings left these points, which are readings of the same kind:

- **The address, the model or the key file that the registered node leaves out is the node's default** (3.5). Answer F1 says where the address, the model and the key file come from. Where the registered node names none of them, the replay uses the default of the node's catalog descriptor: the default address, the default model, no Key_File. That is what a run of the registered node does.
- **Which registrations are read** (3.5, 3.11). This document was first written to the registrations that the Job_Runner read before: every registration of the workflow on the device, whatever its status. The owner's answer on finding R1 of the second review replaced that reading; the readings of that answer follow below.
- **Registrations that cannot be read fail the job as well** (3.11). Answer F1 names a node that the device has not registered. A device whose registrations cannot be read has no registered address either, so its job fails too, with a reason of its own.
- **The manifest stays as it is** (3.3). The Tuning_API keeps writing the Node_Parameters of the latest Workflow_Definition into the manifest, `base_url`, `model` and `api_key_file` among them, as it does for an `llm_inference` node. The device does not read these three.
- **The other settings keep their order** (3.5). Answer F1 names three settings. A setting such as `temperature`, `top_p`, `timeout_s`, `send_images` or `max_image_dimension` is still the manifest's where the registered node has none.
- **Every default of the descriptor, from the device's own catalog** (3.5). Answer F2 names the defaults that a run sends. The Job_Runner lays all defaults of the descriptor under the settings, as the compiler does for a run, and reads them from the copy of the catalog that the device carries. A binding that another release's catalog compiled could hold another default.
- **Which numbers are compared** (2.11, 6.8). A number of the recorded metadata, and an answer that is a number, each as the text the sidecar writes for it. `true`, `false` and `null` are not compared. The sidecar's own numbers, such as the time, the sizes and the version, come neither from the answer nor from the run metadata and are not compared.
- **The verdict's confidence** (2.11, 3.12, 6.8). This document was first written to a key check and a mask that read neither the confidence of a verdict in a sidecar nor the one in a Sample_Outcome. The owner's answer on finding R3 of the second review replaced that reading; the readings of that answer follow below.
- **The starter writes the number** (7.9). The field of the draft shows the budget the starter chose, as it does for the other node types.
- **One wording for each kind** (7.10). A single text for both kinds would change the response for an `llm_inference` node, which 9.1 keeps. So the message names the kind of the node.

The answers on the second review's findings left these points. The first and the third were read from the code and were not put to the owner. The second was a working choice that the orchestrator of the work on these findings made on 2026-12-29. The owner confirmed it on 2026-12-30 with a shorter reason (V1 and V2 of the third review).

- **Which registrations the device runs** (3.5, 3.11). Answer R1 names the registration that the device currently runs. A device runs a registration only when its status is `registered`: the executor, the route that triggers a run, the trigger runtime and the continuous runner start no run of a registration with another status. An `invalid` registration is never run, and a `superseded` or `removed` one is a version that the device has retired. So only a registration with the status `registered` is read. A device holds two such registrations of one workflow only beside a version folder whose name is not a number; of them the newest is read first, as before, and the first whose `workflow.json` holds the node as a Tunable_Node gives the settings.
- **A device that holds registrations of the workflow and runs none of them** (3.11). For example version 4 is `invalid` and version 3 is `superseded`. The job fails as the job of a device without the node does, at `done` 0 and before any request, with a reason of its own that names the versions the device holds with their status, so that the reason does not call a workflow that the device holds not registered. A device that runs a version which holds the node in freeform mode, under another id or not at all keeps the reason of a node that is not registered. The other way was the reason of a node that is not registered for this case too. The owner kept the reason of its own (V2), and since the answer on V1 the reason begins with what to do, names the newest three versions, and is not given when every version was removed.
- **Where the confidence stands, and what an outcome without it means** (2.11, 3.12, 6.8). A sidecar records the confidence of the verdict as `recorded.confidence`, and a Sample_Outcome as `confidence`. The confidence is compared as the text that the sidecar or the outcome batch writes for it, as a number of the recorded metadata is. An outcome whose confidence holds the key records it as null, as an outcome without a verdict does. Neither the category of an outcome nor the Score_Summary reads the confidence, so no score changes. The Compare tab shows "—" for it, and sorting the outcomes by confidence puts the outcome among those without one.

The answer on the third review's findings left these points. They were read from the code and were not put to the owner.

- **Which three are the newest** (3.11). The order of the query that reads the registrations: the time of the registration and then its id, both descending, the order in which the lookup reads them. The device's watcher writes that time when it adds a registration or changes its status, except when it marks one `removed`, which keeps the time it had. The three are the first three in that order, whatever their status, and the others are counted.
- **When every version was removed** (3.11). Every registration of the workflow on the device has the status `removed`. The device then holds the folder of no version, and the job gets the reason of a node that is not registered, word for word. A device that also holds one registration of another status gets the reason of its own, which names a `removed` registration among the newest three with that status.
- **The words** (3.11). The fix-it sentence becomes the first one and names the workflow and the node: "Deploy a version of workflow '<workflow id>' that holds node '<node id>' and that this device can run, and start the score run again." The other two sentences follow as they were, the first without the two ids: "The node is in no registration that this device runs: the device holds the workflow as <versions>. A score job takes the server address, the model and the key file from the registration of the node that the device runs, so the job sent no request." `<versions>` names one, two or three versions as in "version 5 (removed), version 4 (invalid) and version 3 (superseded)", and counts the others as in "version 7 (invalid), version 6 (superseded), version 5 (removed) and 1 more version" or "... and 9 more versions". The device's ERROR line logs the same reason.
- **The other two reasons** (3.11) stay word for word. The answer names only the reason of a device that runs none of the workflow's versions.
- **The length** (3.11). A job report carries the first 512 characters of a reason. With a workflow id of the Portal (a UUID, 36 characters), a node id of the Workflow Builder of up to 20 characters such as `nibbler_inference_12`, and version numbers of up to five digits, the reason has at most 511 characters, so a report carries it whole. A longer reason, with a longer node id, loses the end of its last sentence and keeps the sentence that says what to do.
