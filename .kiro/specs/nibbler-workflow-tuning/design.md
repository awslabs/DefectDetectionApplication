# Design Document: Workflow Tuning for the Nibbler Inference node

## Overview

Workflow Tuning already works for two node types. A `bedrock_inference` node is scored by the Portal, which calls Bedrock itself. An `llm_inference` node is scored by a device, because its model is local to the device. The Nibbler Inference node is in the second position: only a device reaches a Nibbler server. This design therefore adds the node to the device path at each place where that path names `llm_inference`, in data-flow order:

1. **Shared rule** (`workflow_core/anomaly_invocation.py` and `workflow_core/nibbler_invocation.py`, both copies, and the TypeScript port of the rule): a `nibbler_inference` node in anomaly mode is a Tunable_Node, and its Prompt_Set has a fingerprint of its own.
2. **Device export** (`nibbler_inference.py`, `tuning/sample_export.py`, `pipeline_executor.py`): an answered anomaly-mode invocation with a picture enqueues one sample.
3. **Device score job** (`tuning/job_runner.py`): a manifest of node type `nibbler_inference` is replayed through the node's own request builder and transport, with the server address, the model and the key file of the node in the registration that the device runs, and stops early when the server cannot be reached.
4. **Backfill** (`tuning/backfill.py`): earlier runs are read from the `nibbler` section of the run metadata.
5. **Portal backend** (`functions/workflow_tuning.py`): prompt setting name, the fourth candidate field, preview, device mode.
6. **Portal frontend** (`pages/workflow-tuning`): type, labels, the thinking field, device picker.
7. **Documents.**

The owner asked for the implementation on 2026-12-26 and answered the seven questions of the requirements document (its section "Decisions of the owner"). This design follows those answers. On 2026-12-27 the owner answered the five findings of a review that needed a decision (the same section, "The review's findings of 2026-12-27"), and this design follows those answers too. On 2026-12-29 the owner answered the five findings of a second review (the same section, "The second review's findings of 2026-12-27"), and this design follows those answers as well. On 2026-12-30 the owner answered the two findings of a third review (the same section, "The third review's findings of 2026-12-30"), and this design follows that answer too. On 2027-01-01 the owner answered how the time budget of a job that the device takes late is handled (the same section, "The time budget of a job that the device takes late, 2027-01-01"), and this design states the limit that the answer keeps. `tasks.md` records what is implemented: a ticked box is done, an open box is not. Where this document says "new" or "gains", it describes the change a task makes.

### Key findings from investigation (the code before this feature)

The findings describe the code at the commit the implementation started from. The tasks change what some of them describe.

- `is_anomaly_mode` and `is_tunable_node` of `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/anomaly_invocation.py` answer false for every node type but `bedrock_inference` and `llm_inference`. Outside the package they are called from two places only: `node_is_tunable` in `edge-cv-portal/backend/functions/workflow_tuning.py` and `tunable_nodes` in `src/backend/workflow_engine/tuning/backfill.py`. The processors do not call them.
- `workflow_core.nibbler_invocation` imports from `.anomaly_invocation`; the reverse import does not exist and would be a cycle. `NODE_TYPE_NIBBLER_INFERENCE` is defined in `nibbler_invocation.py`. The class `TestPureModule` of `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_invocation.py` pins that module's imports to `base64`, `json`, `math`, `dataclasses`, `typing`, `urllib` and the one relative import, so it cannot import `hashlib`.
- `prompt_fingerprint` hashes three fields. The device calls it with a node's whole parameter mapping in four places (three in `tuning/sample_export.py`, one in `tuning/backfill.py`), so a fourth field cannot go into it without changing the fingerprints of the other node types. And three callers see three different mappings of one Nibbler node: the live export sees the compiled binding's effective parameters (the compiler lays the catalog defaults under the node's values), the Backfill and the Job_Runner see the raw parameters of the registration's `workflow.json`, and the Portal sees the raw definition. A hash over the raw values would differ between them whenever a definition leaves a setting out.
- Tests pin today's "not tunable" answer and have to move with the rule: the class `TestNotATunableNode` of `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_invocation.py`, and `edge-cv-portal/backend/tests/test_property_anomaly_invocation_eligibility.py` (the constant `NIBBLER`, the guards that name two Inspection_Node types, and the generated fixture that the frontend test `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts` consumes with its own restatement and guards).
- A second published case table is derived from the first. `edge-cv-portal/backend/tests/test_property_tuning_inspection_format.py` crosses every case of the eligibility table with seven `answer_format` values and publishes the result as `edge-cv-portal/backend/tests/fixtures/inspection_tuning_cases.json`, which the frontend test `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.inspection.property.test.ts` consumes. A new row of the eligibility table therefore changes both fixtures.
- `NibblerInferenceProcessor.process(document, tag_values, work_dir=None, duration_sink=None)` has no `export_context`. `WorkflowExecutor._export_context_kwargs` of `src/backend/workflow_engine/pipeline_executor.py` passes the keyword only to a processor whose `process` accepts it, so adding the keyword is all the executor needs besides the call.
- `NibblerInferenceProcessor._run_one` of `src/backend/workflow_engine/nibbler_inference.py` holds the request path in one method: the key file, the timeout, the invoker, the status, the answer, and the masking of the key in every reason. A replay that copied these lines could drift from them.
- The node words an answer without a verdict itself: `the model's answer did not contain the expected JSON object {"is_anomalous": ..., "confidence": ...}:` followed by an excerpt of the answer. The Verdict_Parser's message begins with "Bedrock response" and is not what the node records.
- The node's transport has one reason for a server that does not accept the connection, `could not connect to the Nibbler server at ...`, built in one place: the connection step of `_default_nibbler_invoker` (refused, name not found, TLS handshake failed, not accepted within `NIBBLER_CONNECT_TIMEOUT_SEC`, an address that cannot be used). It is raised as a `NibblerTransportError`, like a timeout of the answer and a lost connection.
- `nibbler_inference.py` must import without `workflow_engine.output_bindings`: a test starts a subprocess with copies of six files only. `workflow_engine.tuning.sample_export` imports `workflow_engine.llm_inference` and `workflow_engine.s3_bucket_owner`, which are not among the six. The processor tests also compare whole lists of the log lines of the logger `workflow_engine.nibbler_inference`.
- `export_llm_sample` of `src/backend/workflow_engine/tuning/sample_export.py` reads only `anomaly_mode`, `image_b64` and `reference_b64` from the invocation, and `prompt_template` from the parameters. `NibblerInvocation` has the same three attributes.
- The captured frames are JPEG (the capture chain encodes with `jpegenc`), and `downscale_image_bytes` re-encodes as JPEG, so the sample objects `.input.jpg` and `.reference.jpg` fit.
- `JobManifest.from_document` of `src/backend/workflow_engine/tuning/job_runner.py` does not read the manifest's `nodeType`, although `build_job_manifest` writes it. `JobRunner.resolve_parameters` fails the job without a `modelName`, and `registered_parameters` returns the registered settings of `llm_inference` nodes only. A LocalServer that has the node and not this feature therefore fails a Nibbler job as a whole with `no modelName for node ...`.
- `registered_parameters` is contained: it gives `{}` for a workflow that the device has not registered and for a read that fails alike, and `resolve_parameters` then lets the manifest's settings stand. For the local node the manifest can name no server, because that node's replay goes to the device's own text-generation route. `run_job` calls `resolve_parameters` inside a `try`: a `ValueError` of it is logged at ERROR and reported as a job `failed` with `done` 0 and the planned total, before any request is sent.
- The compiler lays the defaults of a node's catalog descriptor under the node's own values when it makes the binding of a run (`_effective_parameters` of `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/compiler/compiler.py`, vendored to the device). The node's request builder and transport have a default of their own for the address, the model, `max_tokens`, `reasoning_effort` and the timeout, and none for `temperature` and `top_p`, for which the catalog has 0.7 and 1.0.
- The Portal writes the manifest's `promptSet` through `manifest_prompt_set`: the Candidate's Prompt_Set under the names the Tuning_API keeps it (`prompt`, `systemPrompt`, `maxTokens`), and its system prompt and, when it has one, its token budget also as `system_prompt` and `max_tokens`. `resolve_parameters` reads the prompt as `prompt_template` or `prompt`, and the other two under either name, the node's name first. Both sides have this from the fix of the local node's score jobs on `main` (decision 7 of the requirements document). Before it the manifest held the Portal's three names only and the device read the node's names only, so the registered system prompt and `max_tokens` stood in for the Candidate's. The local node's path is not changed here.
- The Job_Runner reports progress only when it flushes a batch of 20 outcomes (`OUTCOME_BATCH_SIZE`). The Portal ends a job after 900 seconds without a new outcome batch (`JOB_SILENCE_SECONDS`): `lastProgressAt` moves when a batch is ingested, not when the shadow reports. A Nibbler node's `timeout_s` defaults to 60 and may be 600, so 20 slow samples can take longer than 900 seconds. A flush by time writes a batch, so it holds the limit once the device has started the job. `start_score_run` sets `lastProgressAt` when it has written the job into the shadow, and a poll ingests the new batches before it checks the time, so the first batch has to reach the Sample_Store within 900 seconds of the dispatch, however late the device starts the job ("Progress by time" below).
- `poll_score_job` of the Tuning_API turns a reported `failed` into a failed Score_Run with the device's reason and the Score_Summary of the outcomes it ingested, and frees the session's run slot. The Early_Stop needs no change of the Portal.
- The Backfill maps a node type to its metadata section and answer key in two tables (`_METADATA_SECTION` and `_ANSWER_KEY` of `src/backend/workflow_engine/tuning/backfill.py`) and builds the metadata snippet for `llm_inference` only. The node's frames are persisted whatever `send_images` says, because `capturePaths` follows the wiring. An existing test pins the set of the tuple `SKIP_REASONS`.
- In the Tuning_API four places name `llm_inference`: `node_model`, `prompt_key_for`, `build_preview` and the mode choice in `start_score_run`. `max_tokens_bounds` reads the catalog, where the Nibbler node declares `min` 1 and no maximum. `validate_prompt_set` uses `DEFAULT_MAX_TOKENS` (256) for an empty `maxTokens`, where Requirement 4.3 asks for 1024. Samples, labels, synthetic negatives, outcomes and comparison are written for any node type.
- In the Tuning_UI five places name `llm_inference`: `eligibility.ts`, `TuningNodeType` of `types.ts`, `nodeTypeLabel` of `AnomalyTuningOverview.tsx`, `deviceMode` of `ScoreRunsTab.tsx`, and the prompt label of `CandidatesTab.tsx`.
- Texts that list the tunable kinds are pinned by tests: `NOT_TUNABLE_MESSAGE` of `edge-cv-portal/backend/tests/test_property_tuning_inspection_format.py` and five of the seven texts of `edge-cv-portal/frontend/src/pages/workflow-tuning/tuningTexts.inspection.test.tsx`.
- The Use Cases page (`edge-cv-portal/frontend/src/pages/UseCases.tsx`) and `docs/user-guide/02-use-cases.md` say which inspections upload their pictures when tuning sample export is on. After this feature a Nibbler node's pictures are uploaded too.
- What `main` holds that the first version of this design did not know: text templates of output nodes, feature floors, a Validate check, video and `reasoning_effort` on the text-generation API of the llama.cpp runtime, and the tracked credentials check `.github/scripts/check_tracked_credentials.py`. None changes a file of the tuning path. That `reasoning_effort` is a field of the text-generation API and not a setting of the `llm_inference` node. The credentials check applies to the notes of this spec.
- `main` also holds the fix of the local node's score jobs named above, which does change the tuning path: `manifest_prompt_set` in the Tuning_API, two more names read by `resolve_parameters`, the fixture `edge-cv-portal/backend/tests/fixtures/tuning_score_job_manifest_cases.json`, which the Portal's tests and the device test `test/backend-test/workflow_engine/test_tuning_score_job_candidate_fields.py` both read, and one assertion in each of three Portal tuning tests. The Nibbler path is built on the manifest as that fix writes it.
- How the branch stands on `main`. The feature was first built on the branch of the node, with `main` merged in twice. After the node was merged to `main`, the branch was built again on that `main`, on 2026-12-27: it was `main` with the commits of this feature on top, in their order, and it held no merge. Where the node as merged differs from the node the feature was first built on, the feature has the merged node: documentation values in the node's examples and tests, and two lines of help text in `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/catalog/nodes.py` and its vendored copy. On 2026-12-30 the branch was built again in the same way, on a `main` that holds the fix of the Verdict_Parser below. On 2027-01-01 the branch took in a newer `main` by one merge commit, and its commits were not rewritten. That `main` holds the fix by which a score job reaches the device (the Portal CHANGELOG entry "Fixed - Workflow Tuning: a score job reaches the device, and the device takes it also when it arrives after its notification"): the Portal names the shadow `dda-workflow-tuning` in ShadowManager's configuration of a deployment, and the Job_Runner reads the local copy of the shadow again, for `LATE_JOB_WAIT_SECONDS` after a notification, for a job that the notification names and the local copy does not hold yet. Both sides change `src/backend/workflow_engine/tuning/job_runner.py`, in places that do not touch, and Git merged the file without a conflict.
- `main` then also holds a fix of the shared Verdict_Parser, `parse_verdict` of both copies of `workflow_core/anomaly_invocation.py` (the Portal CHANGELOG entry "Fixed - Anomaly mode reads a verdict that other text with braces follows"). The candidates of an answer are the content of each fenced block and then the whole answer. When none of them reads as before, as the span from its first `{` to its last `}`, the parser searches them in the same order for the first JSON object that has the key `is_anomalous`, so other text with braces before or after the verdict object no longer hides it. An answer that the parser read before gives the same verdict, and an answer without such an object fails with the same text. The feature reads every verdict with this parser and with no reading of its own: the verdict that the node merges and a sample records, and the verdict of a replay. An answer without a verdict, in this design, is one from which this parser reads none. The fix needed no change of the feature's code, and the feature's commits leave `parse_verdict` as `main` has it. The records of the tasks 10.1 and 10.2 that were made before it ran the parser as it was.

### Key design decisions

- **The node type constant moves to `anomaly_invocation.py`.** The rule needs the type id, and the import can only go one way. `nibbler_invocation.py` imports the constant and keeps exporting it under the same name, so no caller changes.
- **Four candidate fields, for this node type only.** A Candidate of a Nibbler session carries `reasoningEffort`. Candidates of other sessions never have the attribute, and their responses do not gain a key. The Candidates tab shows a field for the thinking level for a Nibbler node only, with the values of the session's node view, so the frontend holds no copy of the list. The manifest's `promptSet` gains `reasoningEffort`, and `nodeParameters` carries the Candidate's level as `reasoning_effort`. Applying writes `reasoning_effort` only when the Candidate's level differs from the level the node's setting resolves to, so an equal Prompt_Set still gives an identical document and a definition without the setting stays without it.
- **A fingerprint function of its own, which normalizes.** `prompt_fingerprint` is not edited. A new function `nibbler_prompt_fingerprint(prompt_set)` in `nibbler_invocation.py` hashes four fields, each as a request carries it: an absent or unusable `max_tokens` is 1024, an absent or unusable `reasoning_effort` is `high`, a blank `system_prompt` is none. The Portal's Baseline_Candidate, the live export and the Backfill then give one fingerprint for one request, whatever a definition leaves out. Only code paths of `nibbler_inference` call it. The hashing itself is a new function `fingerprint_payload(payload)` in `anomaly_invocation.py`, because `nibbler_invocation.py` may not import `hashlib`.
- **One request path for run and replay.** The lines of `_run_one` from the key file to the parsed answer become a module-level function, `invoke_nibbler`, that the processor and the Job_Runner both call. The replay then cannot differ from the run in address, key handling, timeout, failure texts or key masking. The function does not return the key: it returns the answer and a function that replaces the key by `***` in a text. The existing processor tests pin that the extraction changes nothing.
- **A failure to connect is told apart by type, not by text.** A subclass `NibblerConnectError` of `NibblerTransportError` is raised where the connection step raises today, with the same texts. A timeout of the answer, a lost connection, an HTTP status and every failure before the request are not failures to connect.
- **A failure is an outcome, and five failures to connect in a row end the job.** Each failure of the server becomes that sample's `invocation_error` with the node's own reason text, and the job goes on. The count of consecutive Connect_Failures goes up for each invocation that ends with one and back to zero for every other outcome. At five the job writes the pending batch first, so the five outcomes are in the Sample_Store, and then reports `failed` with `stopped after 5 consecutive failures to connect to the Nibbler server; the last one: <reason>`.
- **Progress by time as well as by count, for Nibbler jobs only.** The pending batch is flushed when it holds 20 outcomes or when 120 seconds have passed since the job started or since the last flush. One invocation lasts at most 5 seconds for the connection plus 600 for the answer plus the read of the sample from S3, so two flushes are about 725 seconds apart at most, under the Portal's 900. Local-node jobs keep the count-only rule, so their batches stay as they are. The first flush comes at most about 725 seconds after the device starts the job, and about 185 seconds with the default `timeout_s` of 60, while the Portal counts the 900 seconds for the first batch from the dispatch. So the first batch is in time when the device takes the job within about 175 seconds of the dispatch with a `timeout_s` of 600, and within about 715 seconds with the default. A job that is in the local copy of the shadow at its notification is taken at once, and a job that one of the reads for a late job finds, which come at most `LATE_JOB_WAIT_SECONDS` (120 seconds) after a single notification, is taken in time. A job is taken later when further notifications start those reads over, when it reaches the local copy after the reads have ended and is taken at a later notification or LocalServer start, or when it waits behind another job for the device's one worker. The Portal can then end the Score_Run as failed while the device runs the job, and the device runs the job to its end. The owner chose on 2027-01-01 to keep this and to state the limit (Requirement 5.10).
- **The export is called through an import inside a function.** `nibbler_inference.py` keeps its import surface. Where the tuning package is absent the import fails, is contained, and nothing is exported.
- **The key check, and where it is made.** The live export gets a function `holds_key`, made from the mask of `invoke_nibbler`, and never the key. `export_nibbler_sample` asks it about the answer, about the confidence of the verdict and about every text and every number of the metadata snippet, and exports nothing when one holds the key. A number is asked as the text the sidecar writes for it, so a key made of digits is found in a number as it is found in a text. The Backfill reads the Key_File with the node's reader when it runs and makes the same check; a file that cannot be read gives no check. A score job needs one outcome per sample, so it does not skip: it records the raw answer through the mask, parses the verdict from the unmasked text, and records the verdict's confidence as null when the text that the outcome batch writes for it holds the key. The reason it records for an answer without a verdict is built from the raw answer as it is recorded: the reason quotes the first 200 characters of the answer, and a key that is replaced before that cut leaves no piece of itself in the quotation.
- **An answer without a verdict carries the node's words.** A new function `no_verdict_reason(text)` builds the text that `_run_one` builds inline today. The processor, the exported sample and the Sample_Outcome all take it.
- **The device's registration names the server, and the manifest does not.** The replay takes `base_url`, `model` and `api_key_file` from the node in the registration of the workflow that the job's device runs, and never from the manifest. A device posts the sample pictures to that address and sends the content of that file as the Bearer token, so both have to be what was deployed to the device. The manifest holds the Portal's latest Workflow_Definition, which can be saved and scored without being packaged or deployed. A setting of the three that the registered node leaves out is the node's default, as in a run of that node. A registration counts only with the status `registered`, the one status of a registration that a device runs: a version that the device has retired (`superseded`, `removed`) or cannot run (`invalid`) names nothing. A device that runs no registration with the node, or whose registrations cannot be read, has no address to use: its job fails as a whole, before any request, with a reason that says which case it is: the device holds registrations of the workflow and runs none of them, it runs none that holds the node, or its registrations cannot be read. The first reason begins with what to do and names the newest three versions, so that a report, which carries 512 characters of it, keeps what to do. A device whose registrations of the workflow all have the status `removed` holds no version of it and gets the second. The local node's replay keeps the rule of `main`, in which the manifest's settings stand where the registration has none: its lookup `registered_parameters` is `main`'s code, and the Nibbler path has a lookup of its own.
- **The replay starts from the catalog's defaults.** The compiler lays the defaults of the node's catalog descriptor under a node's values when it makes the binding of a run. The replay does the same, with the device's own copy of the catalog, so a definition that leaves a setting out is replayed as it runs. Two settings have a default in the catalog and none in the request builder, `temperature` (0.7) and `top_p` (1.0): without the catalog's defaults a replay would send neither, and the server's own defaults would apply to it. Only the Nibbler path does this. The local node's replay is not changed.
- **The key is read on the device, per invocation, by the node's reader.** The manifest carries the path. The Portal never holds a key.
- **A parity fixture ties the Portal's manifest to the device's reader.** The Portal's test writes the manifests and fingerprints of two node definitions into a new fixture file, and the device's test reads it. The device is then tested with the manifest the Portal writes and not with a restatement of it, which is how a gap like the one of decision 7 stays out of the Nibbler path. The local node has such a fixture since its fix, `edge-cv-portal/backend/tests/fixtures/tuning_score_job_manifest_cases.json`. This feature leaves that file as it is and adds one of its own.
- **Other node types take the path they take today.** In the Job_Runner only a manifest whose `nodeType` is exactly `nibbler_inference` takes the new path. In `job_runner.py`, `sample_export.py`, `backfill.py`, `workflow_tuning.py` and the frontend, a line that another node type runs is edited only where this design says so.

## Architecture

```mermaid
flowchart LR
    subgraph Device["LocalServer on the device"]
        X[WorkflowExecutor] -->|export_context| P[NibblerInferenceProcessor]
        P -->|invoke_nibbler| N[(Nibbler server)]
        P -->|export_nibbler_sample| E[SampleExporter]
        B[Backfill] -->|"nibbler.{nodeId} + node frames"| E
        J[JobRunner] -->|"_replay_nibbler -> invoke_nibbler"| N
        G[/"Registration (workflow.json)"/] -.->|"base_url, model, api_key_file"| J
        K[/Key file/] -.->|read_api_key| P
        K -.->|read_api_key| J
        K -.->|read_api_key| B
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

The Portal never talks to the Nibbler server. The key file never leaves the device. A score job takes the address of the server, the model and the path of the key file from the device's own registration of the node, never from the manifest.

## Components and Interfaces

### 1. Shared rule and fingerprint: `edge-cv-portal/backend/layers/workflow_core/python/workflow_core`

`anomaly_invocation.py`:

- `NODE_TYPE_NIBBLER_INFERENCE = "nibbler_inference"` beside the two existing type ids, and `INSPECTION_NODE_TYPES` is the tuple of the three, in the order Bedrock, local, Nibbler.
- `is_anomaly_mode`: the `llm_inference` branch also takes the new type, `if node_type in (NODE_TYPE_LLM_INFERENCE, NODE_TYPE_NIBBLER_INFERENCE): return bool(coerced)`. `is_tunable_node` needs no change: its inspection clause names `bedrock_inference` only.
- New function `fingerprint_payload(payload)`, after `prompt_fingerprint`: `"sha256:<hex>"` over the canonical JSON of `payload` (sorted keys, compact separators, `default=str`), the digest `prompt_fingerprint` computes, for a caller that has normalized its own fields. `prompt_fingerprint` itself is not edited.

`nibbler_invocation.py`:

- It imports `NODE_TYPE_NIBBLER_INFERENCE` and `fingerprint_payload` from `.anomaly_invocation` in place of the local definition, and the name stays importable from this module: `edge-cv-portal/backend/functions/workflow_packaging.py` and `src/backend/workflow_engine/nibbler_inference.py` import it from here and are not edited for it. No top-level import is added.
- New function `nibbler_prompt_fingerprint(prompt_set)`, after `resolve_nibbler_reasoning_effort`: `fingerprint_payload` over `prompt` (`prompt` or `prompt_template`, `prompt` first, as text), `system_prompt` (`normalize_system_prompt`), `max_tokens` (`resolve_nibbler_max_tokens`) and `reasoning_effort` (`resolve_nibbler_reasoning_effort`).
- The docstring says that in anomaly mode the node is an Inspection_Node, that the type id is defined in `anomaly_invocation`, and that the fingerprint of its Prompt_Set is `nibbler_prompt_fingerprint`. `is_nibbler_anomaly_mode` stays.

`src/backend/workflow_engine/vendor/re_vendor.sh` writes the vendored copy; the vendored tree is never edited by hand.

### 2. Frontend port of the rule: `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.ts`

- `NODE_TYPE_NIBBLER_INFERENCE`, the third entry of `INSPECTION_NODE_TYPES`; in `isAnomalyMode` the branch of `llm_inference` also takes the new type; a new exported helper `isDeviceScoredNodeType(nodeType)`, true for `llm_inference` and `nibbler_inference`; the header comment names three types.
- The designer's entry points (`edge-cv-portal/frontend/src/pages/workflows/WorkflowToolbar.tsx`, `edge-cv-portal/frontend/src/pages/workflows/NodeConfigPanel.tsx`, `edge-cv-portal/frontend/src/pages/workflow-tuning/PromptTuningNodeEntry.tsx`) call the rule and need no change.

### 3. Device request path: `src/backend/workflow_engine/nibbler_inference.py`

New names, all at module level:

- `class NibblerConnectError(NibblerTransportError)`: the server did not accept the connection. `_default_nibbler_invoker` raises it in the three `except` clauses of its connection step, where it raises `NibblerTransportError` today. The texts do not change. The two clauses of the request step keep `NibblerTransportError`.
- `class NibblerInvocationFailed(Exception)`, with `__init__(self, reason, connect_failed=False)`. The message is the reason the node records, with the key already replaced by `***`. `connect_failed` is true only for a `NibblerConnectError`.
- `no_verdict_reason(text)`: the text that `_run_one` builds inline today for an answer without a verdict, character for character.
- `invoke_nibbler(invocation, parameters, invoker=None, notice_sink=None)` returns `(answer, mask)`. It is the part of `_run_one` from the key file to the parsed answer, in the same order: `normalize_api_key_file` and `read_api_key`; `resolve_nibbler_timeout` with the `notice_sink`; the invoker call (`invoker` or `_default_nibbler_invoker`) with the key and the timeout; the status check with `nibbler_http_error` over `_body_without_key`; `parse_nibbler_response` over `_json_body`. `answer` is the `NibblerAnswer`. `mask(text)` replaces the key by `***` and returns the text unchanged when the node has no key file; the key itself is not returned. Every failure is raised as `NibblerInvocationFailed` with the masked reason: a key file failure, a `NibblerConnectError` (with `connect_failed` true), any other `NibblerTransportError`, any other exception of an injected invoker, a status other than 200, a `NibblerResponseError`. Nothing else is raised.

`NibblerInferenceProcessor`:

- `process(document, tag_values, work_dir=None, duration_sink=None, export_context=None)` passes `export_context` to `_run_one`, which gains the same keyword.
- `_run_one` calls `invoke_nibbler` with its invoker and with the notice sink that logs the WARNING with the node id, as today, and turns `NibblerInvocationFailed` into `_failure(node_id, str(error))`. In anomaly mode a verdict updates the outcome and is exported; an answer without one becomes a failure with `mask(no_verdict_reason(answer.text))` and is exported with that reason as `parse_error`. `_failure` loses its `api_key` parameter, because every reason arrives masked. Results, requests and the ERROR, WARNING and INFO lines of the node's logger, with their order, stay as they are.
- New function `_export_sample(export_context, node_id, invocation, parameters, text, metadata, mask, verdict=None, parse_error=None)`: returns at once when `export_context` is `None`. Otherwise, inside one `try`, it imports `export_nibbler_sample` from `workflow_engine.tuning.sample_export` and calls it with `holds_key=lambda value: mask(value) != value`. Any exception is logged at DEBUG and dropped. It is called only in the anomaly-mode branch after an answer. The key is never an argument.

### 4. Executor: `src/backend/workflow_engine/pipeline_executor.py`

- In the Nibbler block of `execute`, the `process` call gains `**self._export_context_kwargs(self._nibbler_processor, self._export_context(registration, execution_id))`, as the block of the local node above it has.
- The file's sha256 is pinned in `test/backend-test/csi_nvargus_optional/goldens/backend_csi_consumers_sha256.json`; the same commit writes the new value and names it in its message.

### 5. Device export: `src/backend/workflow_engine/tuning/sample_export.py`

- It imports `NODE_TYPE_NIBBLER_INFERENCE` and `nibbler_prompt_fingerprint` from the vendored `nibbler_invocation` (standard library only, so the module's import rule holds).
- New function `sample_holds_key(holds_key, answer, snippet, verdict=None)`: false without a `holds_key`; true when `holds_key` is true for the answer, for the `confidence` of `verdict`, or for a key or a value found by walking `snippet` (mappings and lists). A string is asked as it is. An `int` or a `float` that is not a `bool` is asked as `json.dumps(value)`, the text the sidecar writes for it (`_key_check_text`). A `bool` and `None` are not asked, and neither is the verdict's `is_anomalous`.
- New function `export_nibbler_sample(context, node_id, invocation, parameters, answer, metadata=None, verdict=None, parse_error=None, holds_key=None, exporter=None)`, beside `export_llm_sample` and with its body, with three differences: the node type is `nibbler_inference`; the fingerprint is `nibbler_prompt_fingerprint(parameters)`; and after the snippet is built, when `sample_holds_key(holds_key, answer, snippet, verdict)` is true, it logs one INFO line (`Tuning sample export skipped for execution %s (node %s): the answer, its verdict or its recorded metadata contains the node's API key`) and returns. It returns without work when there is no exporter, no context, no anomaly mode or no `image_b64`, and it is totally contained like its neighbours.
- `ExportedSample`, `build_sidecar`, `metadata_snippet` and the uploader need no change. The module docstring names the third node type.

### 6. Device score job: `src/backend/workflow_engine/tuning/job_runner.py`

- New constants beside `OUTCOME_BATCH_SIZE`: `NIBBLER_JOB_REPORT_INTERVAL_SEC = 120` and `NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES = 5`.
- `JobManifest` gains a last field `node_type`, read by `from_document` from `nodeType`; an absent or empty value gives `llm_inference`.
- `JobRunner.__init__` gains a last keyword `nibbler_invoker=None` (the transport of `invoke_nibbler`, injectable for tests).
- `registered_parameters(workflow_id, node_id)` is `main`'s method and is not edited. It finds the registered settings of an `llm_inference` node and is contained, so it cannot tell a workflow that is not registered from a read that fails.
- New constant `_NIBBLER_REGISTERED_ONLY_SETTINGS` beside `_NIBBLER_PROMPT_SET_FIELDS`: the names `base_url`, `model` and `api_key_file`.
- New method `_registered_nibbler_settings(manifest)`: the settings of the manifest's node as this device has it registered. It makes the query of `registered_parameters`: the registrations of the manifest's workflow, `registered_at` and then `id` descending. Of these it reads only the ones with the status `registered` (`STATUS_REGISTERED` of `workflow_engine.discovery`), the registrations that the device runs. It returns the parameters of the first node that `tunable_nodes` finds in such a registration's `workflow.json` with the manifest's node id and the type `nibbler_inference`. A registration whose `workflow.json` cannot be read holds no node, as for the Backfill. The method is not contained. When the read raises, it logs the traceback at DEBUG and raises a `ValueError` whose reason begins `could not read this device's registrations of workflow` and names the class of the exception, not its message, which could hold a path. When the device holds registrations of the workflow, none of them has the status `registered` and not all of them have the status `removed` (`STATUS_REMOVED`), it raises a `ValueError` whose reason begins with the sentence that says what to do, says that the node `is in no registration that this device runs`, and names the newest versions the device holds with their status: the first `_NAMED_VERSIONS` (3) of them in the order of the query, and the number of the others (`_versions_and_statuses`). When no registration that the device runs holds the node, also when every registration of the workflow has the status `removed`, it raises a `ValueError` whose reason says that the node `is not registered on this device` as a Nibbler Inference node in anomaly mode. The three reasons name the node and the workflow and say that the job sent no request; the section "Error Handling" has the texts.
- `resolve_parameters`: a manifest of node type `nibbler_inference` goes to a new method `_resolve_nibbler_parameters(manifest)`; every other manifest takes the existing lines unchanged. The new method first reads the registered settings with `_registered_nibbler_settings`, so the job of a node that is not registered fails before anything is laid. It then lays, in this order: the defaults of the node's catalog descriptor (`_nibbler_catalog_defaults`); the manifest's `nodeParameters` without the three names of `_NIBBLER_REGISTERED_ONLY_SETTINGS`; the registered settings of the node; the Candidate's four fields from `promptSet`, each under the node's setting name first and the Portal's name second (`prompt_template` or `prompt`, `system_prompt` or `systemPrompt`, `max_tokens` or `maxTokens`, `reasoning_effort` or `reasoningEffort`); `anomaly_mode` true. A field is applied when its value is not `None`, so an empty `systemPrompt` replaces a registered system prompt and a missing `maxTokens` leaves the layered value alone. No `modelName` is required. `run_job` is not edited: it turns the `ValueError` of a job without a registered node into a report `failed` with `done` 0 and the planned total and logs the reason at ERROR, before a request is sent and before an outcome is written.
- New function `_nibbler_catalog_defaults()` at module level: the default of every setting of the node, `parameter.name: parameter.default` over the parameters of the catalog descriptor that `get_node_type` returns for `nibbler_inference`, or `{}` without a descriptor. It is the rule by which the compiler makes the binding of a run (`_effective_parameters`). Of the 13 defaults two change a request, `temperature` (0.7) and `top_p` (1.0): the request builder and the transport already use the other defaults for a setting that is absent. One limit: the defaults are those of the catalog that the device carries, so a binding that another release's catalog compiled could hold another default. The replay of a local node resolves its settings as before, without the defaults of a catalog.
- New method `_replay_nibbler(sample, repeat, parameters, node_id)`, which returns `(outcome, connect_failed)`. `_replay` is not edited.
  1. Read the sample's input and reference bytes, with the existing error texts.
  2. `render_prompt` of the `prompt_template` against the sample's metadata snippet; an unresolved placeholder is the existing `unresolved placeholder {name}` outcome.
  3. `build_nibbler_invocation(parameters, rendered, input_bytes, reference_bytes, downscaler=...)` with the node's downscaling helper; a `NibblerRequestError` is an `invocation_error` with its text.
  4. `answer, mask = invoke_nibbler(invocation, parameters, self._nibbler_invoker)`, timed with the injected monotonic clock. A `NibblerInvocationFailed` is an `invocation_error` with its text, and its `connect_failed` is the second return value. Every other path returns false there.
  5. `rawAnswer` is `mask(answer.text)`, `outputTokens` is `generation_metrics["output_tokens"]` when it is a number, `latencyMs` is the time of step 4.
  6. `parse_verdict(answer.text)` and `categorize_outcome`, as `_replay` does. An answer without a verdict is `parse_failure` with `parseError = mask(no_verdict_reason(rawAnswer))`: the node's reason, built from the raw answer of step 5. For an answer that does not repeat the key it is the reason the processor records. The outcome's `confidence` is the verdict's, or null when the text that the outcome batch writes for it (`_key_check_text` of the sample export) holds the key, which the mask tells.
- `_execute`: for a manifest of another node type every statement runs as today. For a Nibbler manifest the unit is replayed by `_replay_nibbler`; after the outcome is appended, the count of consecutive Connect_Failures goes up or back to zero, and at `NIBBLER_MAX_CONSECUTIVE_CONNECT_FAILURES` the pending batch is flushed, an ERROR line is logged, the job is reported `failed` with the reason of the Early_Stop and `done` and `total` as they stand, and the method returns; and the pending batch is also flushed when `NIBBLER_JOB_REPORT_INTERVAL_SEC` have passed since the job started or since the last flush.
- The module docstring describes both replays, where the settings come from, the early stop and the time rule.

### 7. Backfill: `src/backend/workflow_engine/tuning/backfill.py`

- `_METADATA_SECTION` and `_ANSWER_KEY` gain `nibbler_inference: "nibbler"` and `nibbler_inference: "generated_text"`.
- A new skip reason `SKIP_ANSWER_HOLDS_API_KEY = "answer_holds_api_key"`, outside the tuple `SKIP_REASONS`, whose set an existing test pins.
- `build_sample`, for a Nibbler node only: when `sends_images(node.parameters)` is false it returns no sample and the skip reason `missing_input` before any frame is read, after the check of the error outcome; the metadata snippet is built as for `llm_inference`; the fingerprint is `nibbler_prompt_fingerprint(node.parameters)`, and the other types keep `prompt_fingerprint`; and the key check: when the node's `api_key_file` names a file that `read_api_key` can read, and `sample_holds_key` finds the key in the answer, in the recorded confidence or in the snippet, in a text or in a number, it returns no sample and `SKIP_ANSWER_HOLDS_API_KEY`. The key is never logged and never written.
- `tunable_nodes` needs no change: it calls the shared rule. The marker and its one-shot rule stay. The module docstring names the third node type.

### 8. Portal backend: `edge-cv-portal/backend/functions/workflow_tuning.py`

Imports: `NODE_TYPE_NIBBLER_INFERENCE` from `workflow_core.anomaly_invocation`; `NIBBLER_DEFAULT_MAX_TOKENS`, `NIBBLER_DEFAULT_MODEL`, `NIBBLER_DEFAULT_REASONING_EFFORT`, `NIBBLER_REASONING_EFFORTS`, `build_nibbler_invocation`, `nibbler_prompt_fingerprint` and `resolve_nibbler_reasoning_effort` from `workflow_core.nibbler_invocation`. New constant `DEVICE_SCORED_NODE_TYPES = (NODE_TYPE_LLM_INFERENCE, NODE_TYPE_NIBBLER_INFERENCE)`.

| Function | Change, for a `nibbler_inference` node only unless said otherwise |
|----------|------------------------------------------------------------------|
| `node_model` | The stripped `model`, or `NIBBLER_DEFAULT_MODEL` when it is absent or blank. |
| `prompt_key_for` | `prompt_template` for both device-scored types. |
| `prompt_set_of_node` | Adds `reasoningEffort`, the level the node's `reasoning_effort` resolves to. |
| `invocation_parameters` | When the Prompt_Set holds a `reasoningEffort`, lays it over as `reasoning_effort`. |
| `candidate_summary` | Adds `reasoningEffort` when the stored item has the attribute. Items of other sessions never have it. |
| `candidate_fingerprint` | `nibbler_prompt_fingerprint` over the four fields of the Prompt_Set. Other types keep `prompt_fingerprint`. |
| `put_baseline_candidate` | The item carries `reasoningEffort`. |
| `node_view` | Adds `reasoningEfforts` (the list `NIBBLER_REASONING_EFFORTS`) and `defaultMaxTokens` (`NIBBLER_DEFAULT_MAX_TOKENS`). |
| `validate_prompt_set` | The default for an empty `maxTokens` is `NIBBLER_DEFAULT_MAX_TOKENS`. `reasoningEffort` is read from the body (`reasoningEffort`, then `reasoning_effort`), else from the existing Candidate, else it is `NIBBLER_DEFAULT_REASONING_EFFORT`; a value outside `NIBBLER_REASONING_EFFORTS` is refused with status 400 and code `INVALID_REASONING_EFFORT`. For other node types the body's field is ignored, as every unknown field is. |
| `create_candidate`, `update_candidate` | Store `reasoningEffort` when the validated Prompt_Set has it. |
| `build_preview` | A branch before the inspection branch: `build_nibbler_invocation` with the parameters without `base_url` (a preview sends nothing, so an address that cannot be used must not fail it), the unrendered template and the placeholder picture twice. It returns `userMessage`, `systemText`, `maxTokens`, `model`, `reasoningEffort` and `templateRendered: False`. |
| `preview_candidate` | The Prompt_Set carries the Candidate's `reasoningEffort`. After the existing warnings, when the previewed level is not `off` and the previewed `maxTokens` is below `NIBBLER_DEFAULT_MAX_TOKENS`, it appends the warning `{code: "reasoning_effort_shares_max_tokens", field: "maxTokens", message}`. |
| `start_score_run` | `MODE_DEVICE` for both device-scored types. The run's Prompt_Set carries the Candidate's `reasoningEffort`. The message of the `NO_ELIGIBLE_DEVICE` refusal ends `so a Nibbler score run cannot be executed` for a Nibbler node. For an `llm_inference` node it ends `so a VLM score run cannot be executed`, as before. |
| `patch_prompt_set` | When the Prompt_Set holds a `reasoningEffort` that differs from the level the node's `reasoning_effort` resolves to, writes `reasoning_effort`. |
| `apply_candidate` | The Prompt_Set carries the Candidate's `reasoningEffort`. |
| `build_job_manifest`, `manifest_prompt_set` | No edit. The manifest gets the fourth field through the run's `promptSet`, which `manifest_prompt_set` copies, and through `invocation_parameters`. |

- A new helper `add_reasoning_effort(prompt_set, node_type, candidate)` adds the field for a Nibbler node at the three places that build a Prompt_Set from a Candidate (preview, score run, apply).
- The three `NODE_NOT_TUNABLE` messages end with `tuning needs a Bedrock node in anomaly mode or inspection format, or a VLM node or a Nibbler node in anomaly mode`. The module docstring names the Nibbler node where it describes apply and the device path.
- Not changed: the session index, the labels, the synthetic negatives, the outcome routes, the comparison, `poll_score_job` and `finalize_run`. They are written for any node type.

### 9. Portal frontend: `edge-cv-portal/frontend/src/pages/workflow-tuning`

- `types.ts`: `TuningNodeType` gains `'nibbler_inference'`. Optional fields: `reasoningEffort` on `PromptSet`, `TuningCandidate`, `TuningCandidateBody` and `CandidatePreviewResponse`; `reasoningEfforts` and `defaultMaxTokens` on `TuningNodeView`.
- `AnomalyTuningOverview.tsx`: `nodeTypeLabel` returns `Nibbler (local server)`; `NO_TUNABLE_WORKFLOWS_MESSAGE`, the header description and the empty state name the node.
- `WorkflowTuningLanding.tsx` and `ApplyTab.tsx`: the texts that list the tunable kinds name the node. For a Nibbler session the Apply tab shows a note and a confirmation sentence of its own, which name the prompt template, the system prompt, `max_tokens` and `reasoning_effort`; the texts for the other node types stay.
- `ScoreRunsTab.tsx`: `deviceMode` comes from `isDeviceScoredNodeType`. For a Nibbler node the header description says that the run is executed by the selected device against the Nibbler server that device reaches, that the run uses the server address, the model and the key file of the node as it is deployed on that device and not those of the latest workflow version, that the server has to be running with the node's model loaded, and that a run stops when the server cannot be reached five times in a row. The texts for a VLM node stay.
- `CandidatesTab.tsx`: the `Prompt template` label and its description apply to both device-scored types. For a Nibbler node only: a field `Thinking (reasoning_effort)` with the levels of `node.reasoningEfforts`, disabled for the baseline; a new Candidate starts with the node's level; save and duplicate send `reasoningEffort`; the preview panel shows the level; the draft's projected `max_tokens` uses `node.defaultMaxTokens`; the draft's warnings include the thinking warning; **Insert starter template** (`insertStarter`) writes the node view's `defaultMaxTokens` into the draft's `max_tokens`, so the starter keeps the node's budget. For the other node types the starter writes 512 (`STARTER_CANDIDATE.maxTokens`), and the bodies, the fields and the texts are what they are today.
- `promptPreview.ts`: `projectMaxTokens` takes the default as a second argument; a new `thinkingDraftWarning` with the code and the wording of the backend's warning.
- `edge-cv-portal/frontend/src/pages/UseCases.tsx`: the description of "Tuning sample export" names the Nibbler node.

### 10. Documents

- `docs/user-guide/09-workflow-tuning.md`: the lead paragraph and the prerequisite name the Nibbler Inference node; 9.1 lists the third type label; the Candidates table gets the row for the thinking level and says that an empty `max_tokens` is 1024 for a Nibbler node; the Device row of the Score runs table names both device-scored types; the Apply paragraph says four settings for a Nibbler node; and a short list "Nibbler Inference nodes" in 9.2: the run executes on a device against the server that device reaches, with the node's model loaded, and with the server address, the model and the key file of the node as it is deployed on that device, which is the version that the device runs, never those of the Portal's latest version; a device on which the workflow with the node in anomaly mode is not deployed, or that runs none of the versions of the workflow it holds, reports the run as failed with a message that says so; a run stops after five failures to connect in a row and keeps the outcomes it has; the four candidate fields and the thinking warning; **Insert starter template** sets `max_tokens` to the node's 1024; the key file stays on the device, a sample whose answer, verdict's confidence or recorded metadata contains the key, in a text or in a number, is not exported, and a score run shows `***` for it in an answer and records no confidence that holds it, so a common word makes a poor key; a node with `send_images` off exports nothing; a backfill that already ran on a device is not run again; and which LocalServer release exports and scores.
- `docs/user-guide/08-workflows.md`: the bullet "The answer" of the Nibbler subsection drops "Workflow Tuning does not cover this node yet" and links to chapter 9.
- `docs/user-guide/02-use-cases.md`: the row "Tuning sample export" names the Nibbler node, as the page does.
- `edge-cv-portal/CHANGELOG.md`: a new first entry under Unreleased. It says what was not tested on the day of its commit. Its bullets "Candidates", "Score runs" and "API key" say what the guide says about the starter template, the registration that the device runs, the numbers and the confidence of a verdict, and "Score runs" names the sentence of the Score runs tab. The earlier entry's sentence "Workflow Tuning does not cover the node" stays, as history, and the new entry says that it replaces it.
- The changes to these documents add no device's address, host name, port, login name or password. The only address they may show is the node's own default, which the catalog already shows.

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

`reference` is present only when a reference was sent, `metadataSnippet` only when the template has placeholders with values. `promptFingerprint` is the Nibbler_Fingerprint. For an answer without a verdict, `parseError` holds the node's reason. There is no field for the address, the model, the key file or the key. `metadataSnippet` holds the top-level run metadata keys the template names; a template that reads `{nibbler.other.generated_text}` therefore carries the `nibbler` section, in which a failed node's reason can name an address or a key file path and never a key. A sample whose answer, verdict's confidence or snippet contains the key, in a text or in a number, is not exported.

### Score-job manifest entry

`build_job_manifest` output for a Nibbler node with the node's defaults. The shape is the local node's; `promptSet` has a fourth field:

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
    "max_tokens": 1024, "anomaly_mode": true, "send_images": true,
    "max_image_dimension": null, "reasoning_effort": "high",
    "temperature": 0.7, "top_p": 1.0, "timeout_s": 60
  },
  "promptSet": {"prompt": "<the candidate's prompt>", "systemPrompt": "<the candidate's>", "maxTokens": 1024, "reasoningEffort": "high", "system_prompt": "<the candidate's>", "max_tokens": 1024},
  "repeats": 1,
  "samples": [{"sampleId": "...", "inputKey": "...", "label": "OK", "referenceKey": "...", "metadataSnippet": {"part_id": "A-17"}}]
}
```

`api_key_file` is a path. The device does not read `base_url`, `model` and `api_key_file` from the manifest: it takes the three from the registration of the node that it runs (component 6). The Tuning_API writes them as it writes every setting of the latest definition, for both device-scored node types.

`promptSet` holds the Candidate's fields under the names the Tuning_API keeps them, and the system prompt and the token budget also under the node's setting names, as `manifest_prompt_set` writes them into the manifest of every Device_Score_Job: `system_prompt` always, an empty one meaning none, and `max_tokens` when the Candidate has a budget. The Baseline_Candidate of a node without `max_tokens` has none, so its `maxTokens` is null and `max_tokens` is absent. The thinking level is in `promptSet` as `reasoningEffort` and in `nodeParameters` as `reasoning_effort`. The Score_Run and the API keep the Prompt_Set with its four fields only.

### Sample outcome

The existing object: `sampleId`, `repeat`, `label`, `category`, `isAnomalous`, `confidence`, `rawAnswer`, `outputTokens`, `latencyMs`, `error`, `parseError`. For a failure of the server `category` is `invocation_error`, `error` is the Nibbler_Failure_Reason and `rawAnswer` is null. `rawAnswer` is the answer with the key replaced by `***` where the answer repeats it. `confidence` is the verdict's, and null when the text that the batch writes for it holds the key.

### Candidate

`prompt`, `systemPrompt`, `maxTokens` and `fingerprint`, as for the other node types, and `reasoningEffort` for a Nibbler node. For a Nibbler node `prompt` is the value of `prompt_template` and `fingerprint` is the Nibbler_Fingerprint. A Candidate of another node type has no `reasoningEffort`.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: One tunable classification, three node types

*For any* `anomaly_mode` value and `answer_format` value, the Tunable_Rule, its vendored copy and the Frontend_Tunable_Rule SHALL agree on `nibbler_inference`, the answer SHALL equal `is_nibbler_anomaly_mode(anomaly_mode)`, and for `bedrock_inference` and `llm_inference` every one of them SHALL return the pre-feature answer.

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6**

### Property 2: An answered anomaly-mode invocation with a picture exports exactly what was sent

*For any* Nibbler binding, captured frames and scripted answer, with an exporter configured, the Nibbler_Processor SHALL enqueue exactly one sample when the node is in anomaly mode, the request carried an input picture and an answer arrived, zero otherwise, and zero when the answer, the confidence of its verdict or the recorded metadata contains the key, in a text or in a number; the sample's input and reference bytes SHALL equal the base64 decoding of the invocation's picture fields, its answer SHALL equal the node's `generated_text`, and it SHALL carry the verdict or the node's reason for an answer without one, never both.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.8, 2.11**

### Property 3: Export is inert when unconfigured and contained when it fails

*For any* document and run metadata, the result of `process`, the requests sent and the log lines SHALL be identical with no exporter, with an exporter, and with an exporter whose `enqueue` raises.

**Validates: Requirements 2.6, 2.7, 9.4**

### Property 4: Replay equals run

*For any* node settings, rendered prompt, input bytes and reference bytes, the request the Job_Runner sends for a sample (path, headers the node sets, and body) SHALL equal the request the Nibbler_Processor sends for a binding with the same settings and frames. For a definition that leaves settings out, the request of the replay SHALL equal the request of the binding that the compiler makes of that definition.

**Validates: Requirements 3.4, 3.5, 3.7, 3.8**

### Property 5: The replay's settings are layered in one order

*For any* manifest Node_Parameters, registered settings and Prompt_Set of four fields in either spelling, the settings of the replay SHALL equal the defaults of the node's catalog descriptor, overlaid by the manifest's without `base_url`, `model` and `api_key_file`, overlaid by those of the node in the registration that the device runs, overlaid by the fields the Prompt_Set holds, with `anomaly_mode` true; `base_url`, `model` and `api_key_file` SHALL be that node's, or the node's defaults, and never the manifest's. On a device that runs no registration of the workflow which holds the node as a `nibbler_inference` Tunable_Node, whatever registrations with another status it holds, or whose registrations cannot be read, the job SHALL be reported `failed` with `done` 0 and its reason, SHALL send no request and SHALL write no outcome.

**Validates: Requirements 3.5, 3.6, 3.11**

### Property 6: Every failure is one outcome with the node's reason, and the job completes

*For any* sequence of scripted server behaviours (answer, refused connection, delay beyond `timeout_s`, closed connection, status other than 200, body that is not a chat completion, other model, empty answer with `length`, answer without a verdict) and any key file state, the Job_Runner SHALL record exactly one outcome per sample and repeat, with the category and reason the Nibbler_Processor records for that behaviour, SHALL send at most one request per outcome, and SHALL report `completed` with `done` equal to `total`, unless the sequence holds five consecutive Connect_Failures (Property 12).

**Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9**

### Property 7: Progress is reported within the silence limit

*For any* `timeout_s` from 1 to 600 and any sequence of invocation durations up to the connect timeout plus `timeout_s`, the times of two consecutive progress reports of a Nibbler job SHALL differ by less than 900 seconds.

**Validates: Requirements 5.10**

### Property 8: The key appears nowhere

*For any* key of printable ASCII and any scripted server behaviour, one that copies the key into the model's text or into the confidence of its verdict included, the bytes of every sidecar, picture object, manifest, outcome batch, shadow report and captured log line SHALL NOT contain the key. A sample is held back when the key stands in a text or in a number of its answer, of the confidence of its verdict or of its recorded metadata, and a Sample_Outcome records no confidence that holds the key. Two things are outside the property. A key that is part of a document's own fixed text, such as a field name: the tests draw keys that no fixed text holds. And the sidecar's own numbers, such as the time, the sizes and the version, which come neither from the answer nor from the run metadata.

**Validates: Requirements 2.9, 2.11, 3.9, 3.12, 5.11, 7.6, 11.1, 11.2**

### Property 9: Backfill pairs a Nibbler run by the local node's rules

*For any* registration with a Nibbler node in anomaly mode and any set of executions, the Backfill SHALL produce one sample per execution whose `nibbler.{nodeId}` outcome has no `error`, whose `in` frame is readable, and whose recorded answer, confidence and metadata, texts and numbers, do not contain the key of a readable Key_File, with the frame bytes, the recorded answer and verdict, the Nibbler_Fingerprint of the registered Prompt_Set and source `backfill`; it SHALL produce none for a node with `send_images` off; and a second start SHALL produce none.

**Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.8**

### Property 10: Applying changes exactly four settings

*For any* Workflow_Definition with a Nibbler node and any Prompt_Set, the applied document SHALL differ from the previous one only in the node's `prompt_template`, `system_prompt`, `max_tokens` and `reasoning_effort`, and SHALL be identical to it when the Prompt_Set equals the node's.

**Validates: Requirements 8.1, 8.2, 8.3**

### Property 11: Nothing changes for the other node types

*For any* `bedrock_inference` or `llm_inference` node and any request of the existing tuning suites, the Tuning_API's response, the manifest, the Job_Runner's requests and batches, the exported objects and the backfilled samples SHALL equal the pre-feature ones, apart from the messages of Requirement 7.5, and `prompt_fingerprint` SHALL return for every Prompt_Set what it returned before.

**Validates: Requirements 3.10, 6.7, 9.1, 9.2, 9.3, 9.5**

### Property 12: The early stop

*For any* sequence of scripted server behaviours, a Nibbler job SHALL end `failed` exactly when the sequence holds five consecutive Connect_Failures. It SHALL then have written one outcome for each invocation up to and including the fifth, SHALL send no request after it, and its reported reason SHALL name the last Nibbler_Failure_Reason.

**Validates: Requirements 5.12, 5.13, 5.14**

### Property 13: One fingerprint for one request

*For any* settings of a Nibbler node, the fingerprint of the Portal's Baseline_Candidate, of a live sample (the compiled binding's parameters) and of a backfilled sample (the registration's parameters) SHALL be equal, and two Prompt_Sets SHALL have the same fingerprint exactly when their prompt, their normalized system prompt, their resolved `max_tokens` and their resolved `reasoning_effort` are equal.

**Validates: Requirements 4.4, 6.3**

## Error Handling

### Device

- **Export.** Every call is contained; a failure is logged at DEBUG and changes nothing. A sample whose answer, verdict's confidence or metadata snippet contains the key, in a text or in a number, is not exported, and the skip is logged at INFO without the key. The exporter's own bounds apply: 200 queued samples, 8 MiB per picture, three upload attempts.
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
| Answer without a verdict | `parse_failure` | `parseError` holds the node's reason (`the model's answer did not contain the expected JSON object`), `rawAnswer` the answer |

- **The key in a quoted reason.** A reason of the node quotes words that are not the node's: a server's message, cut to 300 characters; the model name a server reports, cut to 300 characters and in quotation marks; and, for an answer without a verdict, the first 200 characters of the answer in quotation marks. The mask replaces the key where it stands as it is, and in a run three cases escape it. In the last two reasons the mask is applied after the cut and the quoting: a key that lies across the cut leaves a piece of itself, and a key with a quotation mark or a backslash stays in its escaped form. In a server's message the key is replaced before the cut, in the body as it arrived, and once more in the whole reason: a key with a quotation mark or a backslash is escaped in a JSON body and not found there, and it stays in the reason when it also lies across the cut or has two spaces in a row, which the reason collapses. This is how the node recorded these reasons before this feature, and a run is not changed. A score job records the node's reasons as they are, with one difference: its reason for an answer without a verdict is built from the masked raw answer, which leaves no piece and no escaped form. Property 8 holds in each of these cases, because none of these texts contains the key as it is.
- **The key in a recorded number.** A sidecar and a Sample_Outcome also record the `confidence` of the verdict, the number the Verdict_Parser read from the answer as it came, and a key made of digits can stand in it. The export asks about it as the text the sidecar writes for it, so a sample whose confidence holds the key is not exported, in whatever notation the answer wrote the number. A score job asks the mask about the text the outcome batch writes for it and records the outcome with the confidence null when that text holds the key. The category, the other fields of the outcome and the Score_Summary do not change, because none of them reads the confidence.
- **Job level.** As for the local node: an unreadable or malformed manifest fails the job; a batch that cannot be written after three attempts fails the job; cancellation keeps the outcomes already written. A Nibbler job has two ends of its own. The first is the job of a node that is in no registration that this device runs, or of a device whose registrations cannot be read: it is reported `failed` with `done` 0 and the planned total before any request is sent and before any outcome is written, and its reason is logged at ERROR. The three reasons stand below this list. The second is the Early_Stop: the fifth consecutive Connect_Failure ends the job as `failed` after its pending batch is written, with the reason `stopped after 5 consecutive failures to connect to the Nibbler server; the last one: <reason>`. Of the rows above only "Server not reachable" counts toward it. Fewer than five in a row, or five with another outcome between them, do not end the job.
- **A LocalServer without this feature.** It exports no Nibbler samples, so the Portal does not offer it for a run. If a job reaches it, it reports `failed` with `no modelName for node ...`.

The three reasons of a job without a registered node. The first is for a device that runs no registration of the workflow which holds the node under this id as a Nibbler Inference node in anomaly mode: it has no registration of the workflow, the registrations that it runs hold the node in another way or not at all, or every registration of the workflow has the status `removed`. The second is for a device that holds registrations of the workflow, runs none of them, and has not removed all of them. It begins with what to do. `<versions>` names the newest three with their status, in the order of the query, and the number of the others: `version 3 (superseded)`, `version 4 (invalid) and version 3 (superseded)`, `version 5 (removed), version 4 (invalid) and version 3 (superseded)`, `version 7 (invalid), version 6 (superseded), version 5 (removed) and 1 more version`, or with more of them `... and 9 more versions`. The third is for a device whose registrations could not be read. A report carries the first 512 characters of a reason, as every report of the Job_Runner does, and the ERROR line the whole reason. With a workflow id of the Portal and a node id of the Workflow Builder, the second reason is shorter than that.

```text
node '<node id>' of workflow '<workflow id>' is not registered on this device as a Nibbler Inference node in anomaly mode. A score job takes the server address, the model and the key file from the device's registration of the node, so the job sent no request. Deploy the workflow version that holds the node to this device and start the score run again.

Deploy a version of workflow '<workflow id>' that holds node '<node id>' and that this device can run, and start the score run again. The node is in no registration that this device runs: the device holds the workflow as <versions>. A score job takes the server address, the model and the key file from the registration of the node that the device runs, so the job sent no request.

could not read this device's registrations of workflow '<workflow id>' (<class of the exception>), so the job for node '<node id>' has no server address, model or key file and sent no request
```

### Portal

- A score run for a Nibbler node without an eligible device is refused with the existing `NO_ELIGIBLE_DEVICE`, `DEVICE_NOT_ELIGIBLE` or `DEVICE_REQUIRED` responses. The message of `NO_ELIGIBLE_DEVICE` names the kind of run: a Nibbler score run for a Nibbler node, and a VLM score run, the text of before, for an `llm_inference` node.
- A job that the device reports `failed`, by the Early_Stop or for a node that the device has not registered, ends the Score_Run as failed with the device's reason and the Score_Summary of the ingested outcomes, and frees the session for another run. `poll_score_job` handles every `failed` report alike, so the Portal's code needs no change for the second.
- A Candidate whose thinking level is not one of the four is refused with status 400 and code `INVALID_REASONING_EFFORT`.
- A preview never fails on the node's address.
- Applying to a node that is no longer tunable is refused with the existing `NODE_NOT_TUNABLE` response.

### Frontend

- An unknown node type keeps falling back to the type id as its label.

## Testing Strategy

### Dual approach

Property tests (Hypothesis in Python, fast-check in the Portal frontend where the existing tuning tests use it) state the properties above; unit tests pin the texts, the labels and the exact documents. Each test of a property is named so that a report shows it: a Python test `test_property_<N>_<words>`, a vitest `describe` whose title starts with `Property <N>:`. Each carries the tag `Feature: nibbler-workflow-tuning, Property {number}: {title}`.

### The stand-in

Every device test that sends a request uses `test/backend-test/workflow_engine/nibbler_stand_in.py`: `NibblerStandIn(model_id, images=True, api_key=None)` on the loopback address, with `script_completion`, `script_status`, `script_closed_connection` and `script_raw`, and its list of recorded requests. A test that needs an address where nothing listens binds a socket on the loopback address without listening. No test needs a Nibbler server, a GPU, AWS or the network. S3 and the shadow are the fakes of the existing tuning tests. Keys are obvious dummy values.

A job for the Nibbler node in a device test runs on a device that has the manifest's node registered, with the manifest's settings and in anomaly mode, unless the test names another registration or none. The helpers `run_job` and `resolved_settings` of `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py` make that registration, with the status `registered`, and the helper `expected_settings` of that file states the order of Requirement 3.5 once. The tests of which registration is read run the real query over a device database: with registrations of other workflows only, with two registrations of the workflow, with registrations of each status that a device does not run, with more than three of them, with every one of them `removed`, and with the device's own watcher over two version folders of the workflow, which it also marks `removed` when both folders are gone. A job of another node type runs there on a device without a registration, as it did before.

### Suites and placement

| Suite | File | Holds |
|-------|------|-------|
| Layer (`edge-cv-portal/backend/layers/workflow_core/tests`, Python 3.11) | new file `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_tunable_rule.py` | Property 1 for the rule. Property 13 for the function: absent equals default for `max_tokens` and `reasoning_effort`, a blank system prompt equals none, `prompt` and `prompt_template` are one field, and the fingerprint differs when one of the four resolved fields differs. Property 11 for the layer: `prompt_fingerprint` returns pinned digests and ignores a `reasoning_effort` key. |
| Portal backend (`edge-cv-portal/backend/tests`, one file per process) | new file `edge-cv-portal/backend/tests/test_tuning_nibbler.py` | The overview, a session and its baseline of four fields, the candidates and their thinking level, the preview with its warnings on both sides of the threshold, the device mode and the manifest, the eligibility refusals with the message for each kind of run, a reported `failed` with the early-stop reason (Property 12, Portal side) and with the reason of a node that the device has not registered, apply (Property 10), the other node types (Property 11), the key (Property 8, Portal side) and the baseline's fingerprint (Property 13). It also writes and checks the parity fixture. |
| Device (`test/backend-test/workflow_engine`, Python 3.9) | new file `test/backend-test/workflow_engine/test_nibbler_tuning_sample_export.py` | Properties 2, 3, 8 and 13 for the live export, the key check over texts, numbers and the verdict's confidence among them. |
| Device | new file `test/backend-test/workflow_engine/test_nibbler_tuning_job_runner.py` | Properties 4, 5, 6, 7, 8, 11, 12 and 13 for the score job, the last over the parity fixture. Property 5 holds the jobs of a device that has not registered the node and which registration is read, over a device database and the device's watcher; Property 4 a definition that leaves settings out; and Property 8 a confidence that holds the key. |
| Device | new file `test/backend-test/workflow_engine/test_nibbler_tuning_backfill.py` | Properties 9 and 13 for the Backfill, the key check over a number of the recorded metadata and over the recorded confidence among them, and Property 11 for it: a Bedrock node and a local node are backfilled as before. |
| Portal frontend (vitest) | `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts` | Property 1 for the port, over the regenerated fixture, and `isDeviceScoredNodeType`. `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.inspection.property.test.ts` runs unchanged over the fixture derived from it. |
| Portal frontend | new file `edge-cv-portal/frontend/src/pages/workflow-tuning/nibblerTuning.test.tsx` | The type label, the Candidates tab with the thinking field and the starter template, the Score runs tab, the Apply tab, and Property 11 for the Tuning_UI: the unchanged texts, bodies and starter budget of a Bedrock node and a VLM node. |

The existing tuning files of each suite run unchanged and are the proof of Property 11. In particular `test/backend-test/workflow_engine/test_nibbler_inference_processor.py` pins the extraction of `invoke_nibbler`: the results, the log lines and the six-file import.

### The parity fixture

A new file `edge-cv-portal/backend/tests/fixtures/nibbler_tuning_job_parity.json`, written by the Portal backend's test with the switch `DDA_WRITE_NIBBLER_TUNING_PARITY_FIXTURE=1`. It holds two node definitions, one with every setting and one with only the required ones. For each it holds two Candidates that differ in the thinking level, each with the fingerprint the Portal computes and the manifest `build_job_manifest` writes, with fixed identifiers. It holds no address but the node's default, and the catalog's example path as the key file. The device's score-job test reads it: the manifest the Portal wrote resolves to the Candidate's four fields, and the fingerprint of the resolved settings is the Candidate's. That holds on a device that has the node registered. On a device without it the same manifest fails the job, as Requirement 3.11 asks. The fixture did not change with the review's findings, because the manifest did not.

### Pins that move

These existing test files change, and nothing else in an existing test file does:

- `edge-cv-portal/backend/layers/workflow_core/tests/test_nibbler_invocation.py`: the class `TestNotATunableNode` states the new answers. `TestPureModule` stays and passes.
- `edge-cv-portal/backend/tests/test_property_anomaly_invocation_eligibility.py` and its generated fixture `edge-cv-portal/backend/tests/fixtures/anomaly_tuning_eligibility_cases.json`: a row for `nibbler_inference`, three Inspection_Node types in the restatement, the guards and the contract text. The fixture gains cases and changes none.
- `edge-cv-portal/backend/tests/fixtures/inspection_tuning_cases.json`, the fixture derived from that table: regenerated with its own switch, `DDA_WRITE_INSPECTION_TUNING_FIXTURE=1`. It gains the Nibbler cases, each with the eligibility table's expectation for every `answer_format` value, and changes none. Its test file and the frontend test that consumes it are not edited: they then check Requirement 1.2 for the rule and for its port.
- `edge-cv-portal/frontend/src/pages/workflow-tuning/eligibility.property.test.ts`: the restatement, the guards and the expected `inspectionNodeTypes` take the third type, and a check for `isDeviceScoredNodeType`. Its lookup of the literals `true` and `false` is made safe against the drawn string `__proto__`, which made the test fail now and then before this feature.
- `edge-cv-portal/backend/tests/test_property_tuning_inspection_format.py`: `NOT_TUNABLE_MESSAGE` takes the new ending.
- `edge-cv-portal/frontend/src/pages/workflow-tuning/tuningTexts.inspection.test.tsx`: five of the seven texts name the Nibbler node.
- `test/backend-test/csi_nvargus_optional/goldens/backend_csi_consumers_sha256.json`: the sha256 of `src/backend/workflow_engine/pipeline_executor.py`.
- `test/backend-test/workflow_engine/test_nibbler_executor_wiring.py`: one test is added, and no existing test changes.

### Not covered by automated tests

A real Nibbler server, Mistral 5 Nano, a server with an API key, and a run inside a LocalServer on a device. Task 10.2 is the run of the export code and the score-job code against a real Nibbler server (Requirement 10.6), for Qwen4-35B-A3B without a key. It was first made on 2026-12-27, before the review. `tasks.md` records each run of it: what ran, what it showed and what it did not cover, and the box of the task says whether the run was made with the code as it is now. Mistral 5 Nano and a server with a key stay untested. The last task of the plan is a device run from a built component, which is a deployment activity and needs the owner. The Portal pages are tested with jsdom: their layout, and the pages against a real Portal API, are not covered.
