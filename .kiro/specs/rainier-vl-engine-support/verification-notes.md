# Verification Notes: the managed Rainier-VL engine

The record of the work that `tasks.md` carries out: the commit of `main` that the work starts from, what `main` gained between the commit that the design read and that one, the pins and the runs at that commit, and for each stage its commits, its builds and its checks on devices. Task 1.4 of the list made this file on 2027-01-01 with its frame. A task writes its entry when it is done, and a stage has no entry before.

## The rules of a record

They are those of `tasks.md`, Overview, "What a record and a pull request say", and of Req 22.8. They hold for this file, for a commit message and for the text of a pull request.

- **A device is named by its kind,** with the versions of its software: the JetPack release or the operating system, the kernel, the driver and the container runtime, as far as the check read them. Never by its name.
- **A build is named by its variant and the commit that was built.** Never by the version number that an account gave the build.
- **No route, login, account or name of a device.** No address, host name or port of a device, no login name, password or token, no account number, no identifier that an account gave a device, no time of day of a test, and no path of the machine where a session worked.
- **No line of a raw output.** What was exercised stands here with its figures, in the record's own words.
- **What was not verified is said as such.**
- **The check.** `python3 .github/scripts/check_tracked_credentials.py "$(git write-tree)"` passes on what is staged before each commit of this file, and the loop of `.kiro/steering/builds.md` passes over the commits that a push adds.

## The base

`cad4d02e8e4f8d1413c7b0e1c9a0316ef65e5229`

- It is the commit of `main` that the work starts from (task 1.2, 2027-01-01): the head of `main` when the branches were cut, the merge of pull request #315.
- The spec branch, `spec/rainier-vl-engine-support`, holds it since its merge of `main` of that day.
- The integration branch, `feat/rainier-vl-engine`, was cut from it, and the work branch of stage 1, `feat/rainier-vl-engine-stage1`, from the integration branch. The tree of the integration branch equals the base.
- The design read `main` at `4e268624`. The list was written while the spec branch held `main` at `9f9230e5`, and names five points in which `main` at `b2a06deb` differs from what it was written against (`tasks.md`, Notes, "What the list was written against").
- `main` has moved since. When this file was made, it stood one merged pull request past the base, #299, which changes 13 files: none of this spec's folder, and of the files that a task of stage 1 changes the README alone, in another section than tasks 3.1 and 4.1 change. The spec branch took that commit in before its push, as the list's rule for that branch asks. The base stays the commit above: the list takes `main` into the integration branch when a stage begins, and into a stage's work branch before the first build of its round.

## The start

The commit that adds this file ticks tasks 1.2, 1.3 and 1.4 of the list. It does not tick task 1.1, where the sentence of task 1.4 has it tick tasks 1.1 to 1.4. The owner gave the word to start, and the check of task 1.1 also asks that every row of "What the owner has to bring" that stage 1 needs is confirmed, which waits for the rows that only the round of stage 1 needs. `tasks.md` has the record of the owner's word and of what that box waits for, under "Open decisions of the plan". The commit that wrote the two sections of task 1.5 below ticked task 1.5, on the same day.

## What `main` gained between `4e268624` and the base (task 1.3)

### How it was read

- **The two commits.** `4e268624` is an ancestor of the base. Between them lie 70 commits, 10 of them merged pull requests on the first-parent line of `main`. They change 144 files: 100 that `main` held before, and 44 that are new. No file was removed and none was renamed, so every path that resolved at `4e268624` resolves at the base.
- **The paths that the design cites.** `design.md`, with its corrections at the base, holds 439 names between backticks that look like a path or a file's name and are no absolute path. 289 of them resolve at the base: 62 as a file, 28 as a directory, 192 as the end of a tracked path and 7 by a pattern. 150 resolve to nothing there, and each was sorted by its kind: 74 are a file or a directory that the feature adds, 36 a file or a directory on a device or on an admin's machine, 11 a file of the Bundle or of a package of the Engine_Environment, 11 an id of a format, an address, a pattern, an ending of a name or a value of a variable, 8 an object or a prefix in S3, 5 a repository or a package outside DDA, 2 a unit of the host that DDA does not ship, 1 the operator's `devices.yaml`, and 2 a path of `main` in another spelling, both of which resolve. Another 112 names were set apart as no path of the repository: absolute paths on a device, routes of an API, and pairs of two words with a stroke between them. No name that the feature adds exists at the base, and of the names that resolve at the base, four did not at `4e268624`: three tests and a module that `main` gained since, which the corrections name. Before the corrections the figures were 389, 240 and 149.
- **The files themselves.** A cited file that is not among the 144 is byte for byte what the design read, so its reading stands. Each cited file that is among them was read in its difference between the two commits, and so was each file that a task changes. The sections below have the result.
- **The lines that the design cites.** The design names a line of a file of `main` in six places. Five are in files that did not change: `workflow_engine/clips/uploader.py`, `endpoints/feature_config.py`, `utils/dda_user_management_utils.py`, `image_source_accessor.py` and `test_dda_user_management_utils.py`. The sixth moved: the comment of the install step of `.github/workflows/build-gate-suites.yml`, lines 97 to 99 there, stands at lines 99 to 101 at the base and says nine steps where it said six. The design cites it so since its correction. `tasks.md` names no line.
- **The names in documents.** The headings of `docs/multi-runtime-inference.md` and of the README are the same at both commits: section 23.5 and the README's sections 4.2 and 4.8 are where the design and the list have them, and section 25 is free. The user guide did not change, and neither did `hmi/`, `src/frontend/`, the recipes, the backend's Dockerfiles, its lists of pinned packages, `src/host_scripts/`, `station_install/`, `src/backend/alembic/` or `.kiro/steering/builds.md`.

### What it established

1. **The llama.cpp engine work has reached `main` as far as its registration in the Portal** (pull request #296). Its packaging, its publishing and its deployment gate have not. The clauses of tasks 19.2, 21.2, 24.1, 24.2 and 24.5 that begin "Where task 1.3 found" hold.
2. **`main` has taken one number that the design gives the feature: loopback port 8903** (pull request #300). Open decision P9 holds it, and by its recommendation the Control_Server takes 8904, the next loopback port that is free at the base. `main` has taken no other name or number of the design. No tracked file of the base holds the word `rainier` in any case, so no route, key of a component's configuration, variable of the environment, node type, model type, service, profile or parameter that the design names with it is taken. Of the design's names without that word, none stands in a file of the base: `/system/gpu-power`, `gpuStandstill`, `DDA_BOOT_ID`, `/usr/local/lib/dda`, the unit's name, and section 25 of `docs/multi-runtime-inference.md`. No file of the base gives one of the Engine's ports 9150 to 9159 to a listener. One test of the vLLM runtime's constants, `test/backend-test/vllm_model_reload/test_preservation_vllm_model_reload.py`, names 9155 as a value of that runtime's port variable.
3. **No task as it is written would undo a rule that `main` has gained.** `main` gained six rules that a line of the feature meets, and the tasks keep each. The validator's rule for a record of an LLM type, with its two tables (tasks 21.2, 24.2 and 24.5). The three lines of `app.py` that the listener's wiring test holds (tasks 6.2 and 13.1). No proxy variable in a service of the compose file (tasks 6.2 and 14.1). Every template of the Portal's stacks below 500 resources (task 20.1: 357 at the base, and eleven more). The listener's answers equal to those of the device API's start and stop routes (task 6.4). And the text-generation suites as a step of the required check (tasks 6.5, 13.3, 13.4, 26.4, 32.1 to 32.3 and 37.4).
4. **One path, one line and two counts of the design moved, and none that a task names.** `main` now selects `test/backend-test/text_generation` as a whole in a step of the required check, the cited comment of the workflow stands two lines lower, nine steps run in the job's virtual environment where the design counted seven, and that comment says nine where it said six. The design has all four as the base has them since its correction. The 15 test files that override `get_runtime`, the five test files of the Portal's layer that a workflow runs, the three floor parameters of the installer policy and the five other test files that render the Portal's device page are as the list has them.
5. **What was changed for it.** In `tasks.md`: the check name `TEXTGEN_SUITES`, with the checks of the eight tasks and the three gates that name it; the listener's test, and a case for the listener's answers in a Standstill, in the check of task 6.4; the port in task 9.1 and in the record of P9; and a paragraph of the Notes on what the base holds. In `design.md`: the port and the eight corrections that the task lists, and, in a second commit of the same day, the listener in DD19 and in its invariant and the steps of the required check in "Where the suites run". The design's last section, "Corrections at the start of the work", names each.
6. **For the owner.** The port is the one point of this reading that is the owner's, and open decision P9 holds it. The reading found no name, no number and no rule that P1 to P14 do not hold.

### The changes, by merged pull request

In the order in which `main` took them. Each file that changed between the two commits stands under the pull request that changed it, and under each of them where several did. "(new)" marks a file that the pull request added.

#### Pull request #295, merged as `ce1723c0`: the reading of a verdict object

**What it brought.** `parse_verdict` of `workflow_core/anomaly_invocation.py`, in the Portal's layer and in the device's copy, reads a verdict object also where other text with braces stands before or behind it. Tests of the Bedrock, the LLM and the Nibbler node and of Workflow Tuning follow.

**Its files,** 10:

- `edge-cv-portal/`: `CHANGELOG.md`
- `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/`: `anomaly_invocation.py`
- `edge-cv-portal/backend/layers/workflow_core/tests/`: `test_verdict_parser.py` (new)
- `edge-cv-portal/backend/tests/`: `test_property_anomaly_invocation.py`, `test_tuning_score_runs.py`
- `src/backend/workflow_engine/vendor/workflow_core/`: `anomaly_invocation.py`
- `test/backend-test/workflow_engine/`: `test_llm_anomaly_mode.py`, `test_nibbler_inference_processor.py`, `test_tuning_job_runner_unit.py`, `test_workflow_bedrock_inference.py`

**What it means for the tasks.**

- The design cites the module for `is_tunable_node`, which did not change: no run of a `rainier_inference` node reaches the pages of Workflow Tuning. The Adapter reads the Model's answers itself and calls no `parse_verdict`.
- No task changes one of these files but the change log, into which task 22.1 writes the feature's entry above the entries that `main` gained. The two copies of the module are equal at the base, and a run of `re_vendor.sh` in tasks 11.1, 24.1 to 24.3, 32.1, 33.1 and 38.1 leaves them so.

#### Pull request #293, merged as `9f9230e5`: a note in another spec

**What it brought.** One line of the task list of another spec.

**Its files,** 1:

- `.kiro/specs/jp6-vllm-kv-cache-oom-regression/`: `tasks.md`

**What it means for the tasks.**

- No task touches it.

#### Pull request #294, merged as `a1f33944`: the LocalServer's own requests and a network proxy

**What it brought.** Five requests of the LocalServer to a service on the device read no proxy variable any more: the backend's health check (`src/backend/healthcheck.py`), the probe of the MCP supervisor, the load and the unload of the vLLM reconciler, the LLM node's request to the Text_Generation_API (`post_to_text_generation_api` of `workflow_engine/output_bindings.py`) and the health check of the frontend's service in `src/docker-compose.yaml`. Section 23.5 of `docs/multi-runtime-inference.md` says how Docker's client configuration gives a container the proxy variables and which requests follow them. New tests hold each of the five, and one of them holds that no service of the compose file names a proxy variable. Four pins of the compose file were written anew.

**Its files,** 25:

- `docs/`: `multi-runtime-inference.md`
- `src/backend/`: `healthcheck.py`
- `src/backend/mcp_edge/`: `supervisor.py`
- `src/backend/vllm_runtime/`: `reconciler.py`
- `src/backend/workflow_engine/`: `output_bindings.py`
- `src/`: `docker-compose.yaml`
- `test/backend-test/backend_jammy_pkgs/baselines/`: `docker-compose.yaml.sha256.txt`
- `test/backend-test/deploy_reliability/goldens/`: `docker_compose_defect_e_baseline.sha256.golden.txt`
- `test/backend-test/deploy_reliability/`: `test_frontend_healthcheck_proxy_variables.py` (new), `test_healthcheck_proxy_variables.py` (new)
- `test/backend-test/jp6_vllm_kv_cache_oom/`: `test_preservation_jp6_kv_cache_oom.py`
- `test/backend-test/mcp_edge/`: `test_supervisor_probe_proxy_variables.py` (new)
- `test/backend-test/output_bindings_fixes/`: `test_llm_invocation_preservation.py`, `test_llm_loading_retry_exploration.py`
- `test/backend-test/security/baselines/`: `docker_baseline_out_of_scope.json`
- `test/backend-test/vllm_hf_cache/goldens/`: `hf_home_masked_compose_structure.golden.json`
- `test/backend-test/vllm_model_reload/`: `test_llm_node_proxy_variables.py` (new), `test_reconciler_exhaustion_log.py` (new), `test_reconciler_proxy_variables.py` (new)
- `test/backend-test/workflow_engine/`: `test_anomaly_invocation_delegation.py`, `test_llm_generation_metrics_path.py`, `test_llm_reference_attachment.py`, `test_llm_system_prompt.py`, `test_property_anomaly_invocation_vendored.py`, `test_tuning_score_job_candidate_fields.py`

**What it means for the tasks.**

- The feature's own requests go the same way, by points 35 and 37 of the list's readings: the prep script's load and unload with `trust_env` off (task 14.3), the Engine_Supervisor's poll and its `http` operation with `http.client` (task 10.2), and the calling node's grant, which goes to a host outside the device and follows the proxy settings (task 38.2). Task 1.3 wrote all three into `design.md`.
- Tasks 6.2 and 14.1 change `src/docker-compose.yaml`. They write its pins anew from the file as the base has it: the hash in `docker_baseline_out_of_scope.json`, the line of `docker-compose.yaml.sha256.txt`, the golden `docker_compose_defect_e_baseline.sha256.golden.txt` and the structure in `hf_home_masked_compose_structure.golden.json`, which this pull request wrote last, and `docker_compose_structure.golden.json`, which it left. The variables that task 6.2 adds and the two services of task 14.1 name no proxy variable, so the new rule over every service holds. Its test lies in `test/backend-test/deploy_reliability/`, which `PIN_SUITES` run whole.
- Task 25.2 changes `workflow_engine/output_bindings.py`. It meets one function more there and changes nothing of it.
- Tasks 7.3 and 15.3 write into `docs/multi-runtime-inference.md`. Its sections keep their numbers: the last is 24, so section 25, which the design gives the feature, is free at the base. Task 15.3 says there that a Model_Component needs no entry in the list of addresses that Greengrass exempts.
- No task changes the health check, the MCP supervisor or the reconciler. `GET /health` stays as DD19 has it.

#### Pull request #296, merged as `468838df`: the llama.cpp registration in the Portal

**What it brought.** The llama.cpp engine work has reached `main` as far as its registration. `functions/model_import.py` has `register_llamacpp_model` with `POST /models/llamacpp`, `GET /models/llamacpp/engine-spec` and `PUT /models/llamacpp/{training_id}/engine-configuration`, and `functions/llamacpp_fit_check.py` is new. The records have the `model_type` `llamacpp` in the training-jobs table, and `functions/models.py`, `pages/Models.tsx` and `pages/ModelDetail.tsx` show them. `pages/RegisterLlm.tsx` has a choice of the engine. The validator, in both copies of `validator/checks.py`, and the model picker of `pages/workflows/NodeConfigPanel.tsx` keep a record of either LLM type, `vllm` or `llamacpp`, off every node but `llm_inference`, and two tests state in tables of their own which node takes which record. `lib/api-gateway-stack.ts` registers the three routes on `modelImportIntegration`, `ROUTE_AUTH.md` lists them, and a new test of the infrastructure holds every template of the route inventory's stacks below CloudFormation's limit of 500 resources. The Portal's MCP server is at version 1.5.0 with three tools more. Its packaging, its publishing and its deployment gate are not on `main`: at the base `functions/packaging.py`, `functions/greengrass_publish.py`, `functions/deployments.py` and `functions/workflow_packaging.py` do not name `llamacpp`.

**Its files,** 41:

- The repository's root: `README.md`
- `edge-cv-portal/`: `ADMIN_GUIDE.md`, `CHANGELOG.md`
- `edge-cv-portal/backend/functions/`: `llamacpp_fit_check.py` (new), `model_import.py`, `models.py`
- `edge-cv-portal/backend/functions/mcp_portal/`: `__init__.py`, `catalog.py`, `catalog_routes.json`, `catalog_tools.json`
- `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/validator/`: `checks.py`
- `edge-cv-portal/backend/tests/`: `llamacpp_gguf_helpers.py` (new), `test_llamacpp_engine_configuration.py` (new), `test_llamacpp_fit_check.py` (new), `test_llamacpp_model_detail.py` (new), `test_llamacpp_registration.py` (new), `test_property_llamacpp_gguf_sizing.py` (new), `test_property_llamacpp_registration.py` (new), `test_property_llm_node_model_types.py` (new)
- `edge-cv-portal/backend/tests/mcp/`: `test_mcp_auth_failure_audit.py`, `test_mcp_catalog_classification.py`, `test_mcp_catalog_permissions.py`, `test_mcp_legacy_client.py`, `test_mcp_protocol.py`, `test_mcp_rfdetr_seg.py`, `test_mcp_view_refusal.py`
- `edge-cv-portal/frontend/src/pages/`: `ModelDetail.llamacpp.test.tsx` (new), `ModelDetail.tsx`, `Models.tsx`, `RegisterLlm.llamacpp.test.tsx` (new), `RegisterLlm.tsx`
- `edge-cv-portal/frontend/src/pages/workflows/`: `NodeConfigPanel.test.tsx`, `NodeConfigPanel.tsx`, `modelMatchesNodeType.property.test.ts` (new)
- `edge-cv-portal/frontend/src/services/`: `api.ts`
- `edge-cv-portal/frontend/src/types/`: `index.ts`
- `edge-cv-portal/infrastructure/`: `ROUTE_AUTH.md`
- `edge-cv-portal/infrastructure/lib/`: `api-gateway-stack.ts`, `mcp-stack.ts`
- `edge-cv-portal/infrastructure/test/`: `llamacpp-routes-infra.test.ts` (new)
- `src/backend/workflow_engine/vendor/workflow_core/validator/`: `checks.py`

**What it means for the tasks.**

- This is what the clauses of the list that begin "Where task 1.3 found" wait for, and they hold: in tasks 19.2, 21.2, 24.1, 24.2 and 24.5. The Model's functions stand beside those of the llama.cpp registration as well, the rule of a taken name holds for a `llamacpp` record in both directions, and the two tables gain the node and the record type.
- Tasks 19.2 and 19.3 change `functions/model_import.py`. Its handler chooses a function by a part of the path, and the Model's paths hold neither `/models/vllm` nor `/models/llamacpp`, so they are routed as the tasks say. The three new tools of the Portal's MCP catalog have their handlers in that file, and task 19.2 changes one of them, so its check runs `PORTAL_GUARDS` as written. No task adds a tool, so the counts of tools in the README stay.
- Task 20.1 puts three routes into the nested stack of the API, which a comment of `lib/api-gateway-stack.ts` says once reached the limit. A synth of the route inventory's own fixture at the base, without credentials of an AWS account, counts 357 resources in that template: 220 methods, 99 resources, 29 permissions and 9 others. The three routes add eleven: four resources, their four preflight methods and three methods. So they fit, and `CDK_TEST` in the check of task 20.1 runs the new test. `ROUTE_AUTH.md` is written anew by its generator, as the list's table of the pins says.
- Task 19.7 changes `functions/models.py`, task 21.2 `pages/Models.tsx` and `pages/ModelDetail.tsx`, and tasks 21.2, 24.5, 33.1 and 38.1 `pages/workflows/NodeConfigPanel.tsx`, each beside what the llama.cpp registration added there. Task 24.2 changes both copies of `validator/checks.py` and keeps the rule of `main`.
- Task 6.7 changes `edge-cv-portal/frontend/src/types/index.ts`. The file gained the types of the llama.cpp records, and `DeviceModelStatus`, which the task extends, is as the design read it.
- Task 22.1 writes into `edge-cv-portal/CHANGELOG.md` and into the README. No task changes `edge-cv-portal/ADMIN_GUIDE.md`, `pages/RegisterLlm.tsx`, `services/api.ts` or `lib/mcp-stack.ts`.

#### Pull request #298, merged as `61e666b6`: the answer of a request that fails validation

**What it brought.** `request_validation_exception_handler` answers a request that fails FastAPI's validation with 400, as before, and now makes its message and its log record from each error's type, place and message alone: it copies nothing of the request's body.

**Its files,** 5:

- `src/backend/endpoints/route/`: `access_log_router.py`
- `src/backend/exceptions/handlers/`: `exception_handlers.py`
- `test/backend-test/api-endpoints/`: `test_access_log_status.py`, `test_captured_images_api.py`
- `test/backend-test/stream_ingest/`: `test_log_redaction.py`

**What it means for the tasks.**

- No task changes these files. The 422 answers that the tasks name for the Model's routes are findings of the routes' own checks, and a request there that fails FastAPI's own validation gets this handler's 400, as at the commit that the design read.

#### Pull request #300, merged as `8ee36abf`: the model-control listener

**What it brought.** `src/backend/dda_triton/model_control_server.py` is new: a listener in the backend's process on loopback port 8903, through which a vision model component's Startup and Shutdown load and unload its model, with any setting of Sign_In. `src/backend/app.py` has `start_model_control_server` right behind `start_llamacpp_runtime`, its call right behind the `try` statement of the MCP supervisor, and its stop right before that of the MCP child. `dda_triton/model_autostart_utils.py` has `MODEL_CONTROL_PORT = 8903` and the scripts' choice between the listener and the device API; its `wait_for_server` did not change. The Edge MCP catalog changed the text of one tool, and its version is 1.0.2. The required check has a step more, "Sign-in model control suites", which runs `test/backend-test/sign_in_model_control` by directory in the job's virtual environment. The hash of `app.py` in `iam_out_of_scope_baseline.json` was written anew.

**Its files,** 29:

- `.github/workflows/`: `build-gate-suites.yml`
- The repository's root: `README.md`
- `docs/`: `edge-mcp-server.md`, `multi-runtime-inference.md`
- `src/backend/`: `app.py`
- `src/backend/dda_triton/`: `convert_model_cleanup.py`, `model_autostart_utils.py`, `model_control_server.py` (new), `model_convertor.py`
- `src/backend/mcp_edge/`: `__init__.py`
- `src/backend/mcp_edge/child/`: `catalog.py`
- `test/backend-test/api-endpoints/`: `test_model_control_backend_operations.py` (new)
- `test/backend-test/mcp_edge/`: `test_child_legacy_client.py`, `test_child_logging.py`, `test_child_protocol.py`, `test_supervisor.py`
- `test/backend-test/security/baselines/`: `iam_out_of_scope_baseline.json`
- `test/backend-test/sign_in_model_control/`: `test_choose_backend.py` (new), `test_model_control_app.py` (new), `test_model_control_operations.py` (new), `test_model_control_server.py` (new), `test_model_control_wiring.py` (new), `test_property_choose_backend.py` (new), `test_property_model_control_admission.py` (new), `test_property_model_control_answers.py` (new), `test_property_model_scripts_endpoint.py` (new), `test_scripts_against_listener.py` (new), `test_shutdown_endpoint.py` (new), `test_startup_endpoint.py` (new)

**What it means for the tasks.**

- `main` has taken the port that the design gave the Control_Server. Open decision P9 of the list holds the point, and by its recommendation task 1.3 named the next loopback port that is free at the base: 8904. At the base 8901 is the vLLM runtime, 8902 the llama.cpp runtime and 8903 this listener, and no file of `main` names 8904. `design.md` has the number in the six places where it had 8903, and tasks 9.1, 12.9 and 14.3 take it.
- Tasks 6.2 to 6.5, 13.1, 13.3 to 13.5, 25.2, 26.3, 26.4 and 37.4 change `src/backend/app.py`. The wiring test of the listener, `test/backend-test/sign_in_model_control/test_model_control_wiring.py`, holds the three lines above in place, and the list puts the feature's functions and its shutdown outside them (point 30 of the readings). Each of those tasks writes the hash of `app.py` anew.
- The listener's load and unload call `start_feature_config` and `stop_feature_configs` of `src/backend/endpoints/feature_config.py`, the device API's own route functions, which task 6.4 passes through the overlay. So during a Standstill a model component's load and unload are answered with the overlay, as the device API's routes are. The listener's own list is read from Triton's index and not through the feature-config list, and no task changes it: DD19 leaves the model-control paths on loopback with each engine's own answer, and that list serves the model components' own scripts. DD19 and its invariant name the listener since the design's correction. A test of `main` that no workflow runs, `test/backend-test/api-endpoints/test_model_control_backend_operations.py`, holds the statuses of the listener's start and stop, and the fields of a start's answer, equal to those of the device API's routes. The check of task 6.4 runs it since this reading, and has a case of its own for the listener's answers in a Standstill.
- Task 14.3 holds the prep script's copy of `wait_for_server` equal to the function of `dda_triton/model_autostart_utils.py`, which is as the design read it.
- Task 7.1 changes `.github/workflows/build-gate-suites.yml`: the section of pull request #313 below has what the base holds there.
- No task changes the Edge MCP catalog. Its entries for the tools whose code the feature changes are as they were, and tasks 6.3 to 6.5, 13.3, 13.5, 33.3 and 37.4 run its two test files as written.

#### Pull request #304, merged as `74d53ad7`: the redaction of a stream's address

**What it brought.** `workflow_core/stream_url.py`, in the Portal's layer and in the device's copy, and its test.

**Its files,** 3:

- `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/`: `stream_url.py`
- `edge-cv-portal/backend/layers/workflow_core/tests/`: `test_stream_url.py`
- `src/backend/workflow_engine/vendor/workflow_core/`: `stream_url.py`

**What it means for the tasks.**

- No task changes these files. The two copies are equal at the base, and a run of `re_vendor.sh` leaves them so.

#### Pull request #310, merged as `b2a06deb`: a step of the wall clock during a model call, for the other variants, and the reload

**What it brought.** `src/backend/dda_triton/stub_reload.py` is new: a thread that loads a Triton model again after its stub process was ended, through Triton's own client. `utils/edgemlsdk_trace_listener.py` hands it the SDK's error traces. Three Dockerfiles of `src/edgemlsdk` apply a new patch of Triton's Python backend, with their baselines, among them entries of `docker_baseline_out_of_scope.json`. The spec of that work, the README and the change log follow.

**Its files,** 34:

- `.kiro/specs/triton-python-stub-clock-step-crash/`: `bugfix.md`, `design.md`, `tasks.md`, `verification-notes.md`
- The repository's root: `README.md`
- `edge-cv-portal/`: `CHANGELOG.md`
- `src/backend/dda_triton/`: `stub_reload.py` (new)
- `src/backend/utils/`: `edgemlsdk_trace_listener.py`
- `src/edgemlsdk/`: `Dockerfile`, `Dockerfile.jp5`, `Dockerfile.jp6`
- `src/edgemlsdk/patches/`: `edgeml-triton-python-backend-r24.04-clock-step.diff` (new)
- `test/backend-test/build_save_pkgs/`: `test_triton_python_backend_r2404_clock_step_patch.py` (new)
- `test/backend-test/dda_triton/`: `test_stub_reload.py` (new)
- `test/backend-test/edgemlsdk_cmake/baselines/`: `edgemlsdk_Dockerfile.jp5_cmake_masked.txt`, `edgemlsdk_Dockerfile.jp6.sha256.txt`, `edgemlsdk_Dockerfile_cmake_masked.txt`
- `test/backend-test/edgemlsdk_pythondev/baselines/`: `edgemlsdk_Dockerfile.jp5.sha256.txt`, `edgemlsdk_Dockerfile.jp6.sha256.txt`, `edgemlsdk_Dockerfile_pythondev_masked.txt`
- `test/backend-test/security/baselines/`: `docker_baseline_edgemlsdk_Dockerfile.jp5_masked.txt`, `docker_baseline_edgemlsdk_Dockerfile.jp6_masked.txt`, `docker_baseline_out_of_scope.json`
- `test/backend-test/triton_cleanup_wedge/`: `test_exploration_python_backend_patch.py`
- `test/backend-test/triton_clock_step/`: `README.md`, `harness.py`, `run-scenario.sh`, `run-scenarios.sh`
- `test/backend-test/triton_clock_step/models/base_model-a/1/`: `model.py` (new)
- `test/backend-test/triton_clock_step/models/base_model-a/`: `config.pbtxt` (new)
- `test/backend-test/triton_clock_step/models/marshal_model-a/1/`: `model.py` (new)
- `test/backend-test/triton_clock_step/models/marshal_model-a/`: `config.pbtxt` (new)
- `test/backend-test/triton_clock_step/models/model-a/1/`: `ensemble_model` (new)
- `test/backend-test/triton_clock_step/models/model-a/`: `config.pbtxt` (new)

**What it means for the tasks.**

- No task changes a file of `src/edgemlsdk` or the two modules. The reload changes Triton's states through Triton's client, and the report path that task 6.3 changes reads Triton's statuses as before.
- `docker_baseline_out_of_scope.json` also holds the hash of the compose file, which tasks 6.2 and 14.1 write anew: they change that entry alone.
- `BUILD_RULE_SUITES`, which tasks 3.1 to 4.2 run, holds one test file more, `test_triton_python_backend_r2404_clock_step_patch.py`. It reads the Dockerfiles of `src/edgemlsdk` alone.

#### Pull request #313, merged as `462c4c75`: the text-generation suites in the required check

**What it brought.** The required check has a step more, "Text-generation handler suites": it runs `test/backend-test/text_generation` by directory in the job's virtual environment, with `--noconftest` and the `PYTHONPATH` `src/backend:test/backend-test`. Nine steps run in that environment now, and the comments of the workflow and of its two lists say nine. The packages of the two lists did not change: the environment holds no numpy.

**Its files,** 3:

- `.github/build-gate-suites/`: `requirements-test-venv.txt`, `requirements-test.txt`
- `.github/workflows/`: `build-gate-suites.yml`

**What it means for the tasks.**

- The list could not know this step: it was written before. Every case that a task adds to `test/backend-test/text_generation` is part of the required check from its commit on, and has to pass as the step runs it: without the conftests, and with the packages of `.github/build-gate-suites/requirements-test-venv.txt`. Task 1.3 gave the list the check name `TEXTGEN_SUITES` for that command, and the checks of tasks 6.5, 13.3, 13.4, 26.4, 32.1 to 32.3 and 37.4 and the gates of stages 4, 5 and 6 name it. The 15 test files that override `get_runtime` are 15 at the base as well, 11 of them in that directory.
- The design's paragraph "Where the suites run" counted seven steps in that environment at its commit, under comments that said six, said that no step of `main` selects `test/backend-test/text_generation` as a whole, and cited the comment of the install step at lines 97 to 99, which stands at lines 99 to 101 at the base. It has the base's steps, count and lines since its correction. Task 7.1 brings the comments that count the steps up to date and names no count and no line, and tasks 32.3 and 36.1 speak of every step, so nothing of them changes.
- Task 32.3 adds numpy to the list of that environment and runs every step, as written. At the base no test file of the two new steps names numpy.

#### Pull request #315, merged as `cad4d02e`: notes in another spec

**What it brought.** Two files of the spec of another work.

**Its files,** 2:

- `.kiro/specs/triton-python-stub-clock-step-crash/`: `tasks.md`, `verification-notes.md`

**What it means for the tasks.**

- No task touches them.

## The pins at the base (task 1.5)

Task 1.5 of the list made the search for the pins again on 2027-01-01, at the base, for every file of `main` that a task changes. `tasks.md` has each pin with the way in which it is written anew, or with what the list does for the rule, and with the place where its test runs (Notes, "What pins the files of `main` that the list changes"). This section says how the search was made, what it found, and which pins each file has.

### How the search was made

- **The files.** When the search read them, the bullets of the tasks that say what is made named 95 files of `main` that a task changes: 83 sources, scripts, recipes, configurations and documents, 9 tests of `main` and helpers of tests that follow the design, and 3 files that are themselves a copy or a record that a test holds, `recipe.yaml`, `ROUTE_AUTH.md` and `catalog_baseline.json`. The count is of those bullets before the search's own additions. The search then gave tasks 4.1, 4.2 and 24.1 four test files of `main` more that follow the design: `test_pip_constraints_jp6.py` and `test_pip_constraints_variants.py` of `test/backend-test/build_save_pkgs`, and `test_catalog_content.py` and `test_catalog_nibbler_inference.py` of the layer's tests. The helper `_pip_constraints_support.py`, which the count has for task 4.1, changes in task 4.2 as well. The nine leave out `edge-cv-portal/backend/tests/test_arm64_nvidia_vocabulary_coverage.py`, whose own list `JETPACK_ONLY_SITES` gains a line in the tasks of its row. And the count does not hold the test files of `main` to which the check of a task adds cases. The search by SHA-256 covers all of these: no tracked file holds the SHA-256 of a file of the test trees that the list names, by its path or by a name with which one file of the base ends. They are 132 files. The feature also adds files to directories of `main`, and a test that reads such a directory whole holds the new file as well: `src/backend` with its packages `dda_triton`, `endpoints` and `workflow_engine`, `src/host_scripts`, the two directories of pinned lists of the JetPack images, `test/backend-test/build_save_pkgs`, the Portal's `functions` and its layer, and the source trees of the Portal's frontend, of the device's web UI and of the HMI.
- **By SHA-256.** The SHA-256 of each of the 7,990 tracked files of the base was computed and looked for in every tracked text. 240 places in 45 files hold the SHA-256 of one of 154 tracked files, and 15 of the 95 files are among those.
- **By name.** 2,545 files of the test trees were read for the base name of each of the 95 files, with its extension: everything under `test/`, the Portal's backend tests and the tests of its layer, its shell tests, the tests of its infrastructure and of its sandbox, every test file of the two frontends and of the HMI, the tests of the quick setup and those of `.github/scripts`. 73 of the files are named there, by 915 pairs of a file and a holder, 591 of them outside a comment and a docstring. A test that imports a module names it without its extension. It is the module's own test and no pin of its text, and the task that changes the module runs it.
- **By walk.** The same trees were searched for the calls that read a directory whole and for the tests that ask git which files differ from the commit: 311 lines in 137 files. Those that read a tree of the repository's sources, and not a scratch directory of the test, were read.
- **By reading.** Each holder that reads one of the files as text or as a parsed structure, and each test that walks a tree in which a task changes or adds a file, was read for the rule that it holds and for whether a line of the feature meets it. For the two recipes, the copy `recipe.yaml`, the compose file and `app.py` the writer of the list had read the tests one by one at `9f9230e5`. `main` changed or added four of those test files since, and they were read again: `test_frontend_healthcheck_proxy_variables.py` of `test/backend-test/deploy_reliability/`, `test_access_log_status.py` of `test/backend-test/api-endpoints/`, `test_preservation_jp6_kv_cache_oom.py` of `test/backend-test/jp6_vllm_kv_cache_oom/` and `test_model_control_wiring.py` of `test/backend-test/sign_in_model_control/`. The others are byte for byte what they were, and were held against the list's tables by their names.
- **By a trial, for the image tasks of stage 1.** After a review of the search found a rule that it had missed, a copy of the base outside every checkout got a stand-in of what tasks 2.1, 3.1 to 3.4, 4.1 and 4.2 write, and the steps of the required check and the suites that the list names for a change of an image ran on it. "The trial for the image tasks of stage 1" below has what was stood in, what ran and what it showed.

### What it found

1. **Every pin of the list's two tables stands at the base.** Each golden, baseline and test that the tables name is there, and each SHA-256 that they name equals its file.
2. **No file that a task changes has its SHA-256 in a place that the list did not have.** The 15 files with such a pin are the two recipes and the copy `recipe.yaml`, the compose file, the five backend Dockerfiles, the list of system packages of the JetPack 7 image, `app.py`, `pipeline_executor.py`, the two copies of `catalog/nodes.py`, which are one content, and the Portal's `packaging.py`.
3. **Two pins of a file's bytes or structure that the first table lacked,** both of the node catalog: a second test that holds the device's copy equal to the Portal's, in the layer's own test tree, and the catalog's descriptors in `catalog_baseline.json`, which the tasks named and the table did not.
4. **Fourteen rows of rules over a file's lines that the second table lacked.** Four are of tests that follow the design and keep their rule whole, with an entry in a list of their own: the lists of an image's pinned packages, the names of those lists, the runs of the build's check at an image's end, and the node types of the catalog. The row of the names came after a review of the search. One row holds no line: its tests compare the working tree with the commit. The nine others leave room, and for most of them whether a line meets the rule depends on how the code is written.
5. **One rule that a commit of the list would have broken,** which open decisions P12 and P13 do not hold. Two tests that the required check runs hold the directory of an image's pinned lists to exactly the lists that the pip steps of its Dockerfile name. Task 3.1 added the two lists of the Engine venv, and tasks 4.1 and 4.2 the layers that name them, so the commit of task 3.1 could not have left the suites green. The orchestrator ruled on 2027-01-01 that each list comes with the layer that names it, the JetPack 6 list in task 4.1 and the JetPack 7 list in task 4.2, and that task 3.1 keeps the locks and a test that covers a target from the commit in which its list exists. `tasks.md` has the three tasks in that order since. No test gives up a part of its rule for it.
6. **A second rule that a commit of the list would have broken,** which a review of the search found. `test_a_list_for_steps_that_a_later_step_overrides_has_a_name_that_dependabot_skips` of `test_pip_constraints_variants.py`, which the required check runs, holds every list of an image's entry but the list of the finished image to a name that GitHub's dependency graph does not read. Task 4.2 puts the list of the Engine venv into the entry of the JetPack 7 image, and DD5 names that list `requirements-*.txt` so that the graph reads it. The trial confirmed that this one test fails with task 4.2 as it was written. The orchestrator ruled on 2027-01-01 that the test's rule is for a list whose versions a later step replaces and that the venv's list is the list of a finished environment: the test leaves it out as it leaves out the list of the finished image, and the test beside it holds it to `requirements*.txt`. `tasks.md` has task 4.2 that way since. No test gives up a part of its rule for it, and DD5 stays as it is. The two tests of the names of the JetPack 6 image name their lists one by one, so the JetPack 6 list breaks neither.
7. **`PIN_SUITES` gained three test files and `PORTAL_GUARDS` nine.** Each holds a rule over a file that a task changes, and no workflow of `main` runs it. All twelve pass at the base.
8. **For the owner: no decision.** No rule was found for which a test has to give up a part of its rule beyond the three of open decisions P12 and P13. Two readings by which a test keeps its rule whole were the orchestrator's to take, by rulings of 2027-01-01, and the orchestrator tells the owner of both: the names of the lists, above, and the place of the new node in the inference section of the palette, behind the last one, as `main` placed each node that it appended.

### The pins of each file

Each file that a task changes, with the tasks that change it. "Hash" is the file's SHA-256 in the file that is named. A rule is named by its subject, and the list's second table has it in full. "(added)" marks what the list's tables lacked before this search.

**The recipes and the compose file**

- `recipe-arm64-jp6.yaml` (tasks 5.2, 6.2, 14.2, 14.4, 37.5). Hash in `test/backend-test/csi_nvargus_optional/goldens/recipe_sha256.json` and in `test/backend-test/vllm_hf_cache/goldens/code_baseline.sha256.golden.json`. Parsed structure in `recipe_arm64_jp6_defect_e_baseline.golden.json` and `recipe_arm64_jp6_structure.golden.json` of `test/backend-test/deploy_reliability/goldens/` and in `recipe_arm64_jp6_full.golden.json` of `test/backend-test/output_bindings_fixes/goldens/`. The copy `recipe.yaml`. Rules: the `up` lines of the Startup (open decision P12); the two override keys behind the key of the self-heal switch; `TRITON_PTXAS_PATH` in no recipe.
- `recipe-arm64-jp7.yaml` (6.2, 14.2, 14.4, 37.5). Hash in `recipe_sha256.json`. Rules: its configuration equal to that of `recipe-arm64-nvidia.yaml` (open decision P13); the two override keys; `TRITON_PTXAS_PATH`.
- `recipe.yaml` (5.2, 6.2, 14.2, 14.4, 37.5). Its own hash in `recipe_sha256.json`. Held equal to the JetPack 6 recipe by `test_f2325_recipes_declare_tes.py`, `test_recipes_soft_cli.py` and `test_recipe_override_keys.py`.
- `src/docker-compose.yaml` (6.2, 14.1, and 16.6, 16.11 and 16.12 where a fallback is taken). Hash in `test/backend-test/security/baselines/docker_baseline_out_of_scope.json`, in `test/backend-test/backend_jammy_pkgs/baselines/docker-compose.yaml.sha256.txt` and in `docker_compose_defect_e_baseline.sha256.golden.txt` of `deploy_reliability/goldens/`. Parsed structure in `docker_compose_structure.golden.json` of that directory and in `test/backend-test/vllm_hf_cache/goldens/hf_home_masked_compose_structure.golden.json`. Rules: the logging caps and the restart policy of every service; `TRITON_PTXAS_PATH`; no proxy variable in a service, and the frontend's service as it is (added).

**The images**

- `src/backend/Dockerfile` (2.1). Hash in `docker_baseline_out_of_scope.json`. Its text without the libssl step in `test/backend-test/backend_jammy_pkgs/baselines/backend_Dockerfile_libssl_masked.txt`.
- `src/backend/Dockerfile.jp5` (2.1), `src/backend/Dockerfile.jp6` (2.1, 4.1) and `src/backend/Dockerfile.jp7` (2.1, 4.2). For each: hash in `backend_Dockerfile.<image>.sha256.txt` of `backend_jammy_pkgs/baselines/`, and its masked text in `docker_baseline_backend_Dockerfile.<image>_masked.txt` of `test/backend-test/security/baselines/`.
- `src/backend/Dockerfile.x86_64_nvidia` (2.1). Hash in `backend_Dockerfile.x86_64_nvidia.sha256.txt`.
- Rules over the lines of the five. Those of `builds.md`, which `BUILD_RULE_SUITES` hold: every pip step names its list, every apt step stands between the snapshot calls, and the checks stand at the image's end. The runs of the build's check in `Dockerfile.jp6` and `Dockerfile.jp7` (added). The `COPY` line of every backend package; no here-document and no name of a process that the Build Fleet looks for; the order of the layers of `Dockerfile.jp7`; `sentry-sdk` outside the vLLM layers; and the interpreter of the introspection scanner in `Dockerfile.jp5` and `Dockerfile.jp6` (added, in one row). No `WORKDIR` in any of the five, and in `Dockerfile.jp7` no `RUN` that names a directory of lists but as the value of `PIP_CONSTRAINT` and as the list of the build's check (added to that row after a second review of the search). `TRITON_PTXAS_PATH`.
- `src/backend/apt_snapshot/jp7/dpkg-packages.list` (4.2). Hash in `test/backend-test/build_save_pkgs/baselines/src_backend_apt_snapshot_jp7.sha256.txt`, and the rules of `test_apt_snapshot.py` of `BUILD_RULE_SUITES`.
- `src/backend/pip_constraints/jp6/` and `src/backend/pip_constraints/jp7/`, to which tasks 4.1 and 4.2 add a list. The hash of each list in `src_backend_pip_constraints_<image>.sha256.txt` of the same directory of records. Rule: the directory holds exactly the lists that the Dockerfile's pip steps name (added). Rules over each list that the test's own list names: its form, which is a first comment line and then one `name==version` a line with the name in lower case and with hyphens, sorted and named once, and its name, which GitHub's dependency graph reads where the list says what is finished and does not read where a later step replaces its versions (added after a review of the search). The name that DD5 gives the venv's list breaks the rule of the names for JetPack 7 as the test has it, and task 4.2 has the tests follow. The form leaves room.

**The device's backend and its host scripts**

- `src/backend/app.py` (6.2 to 6.5, 13.1, 13.3 to 13.5, 25.2, 26.3, 26.4, 37.4). Hash in `test/backend-test/security/baselines/iam_out_of_scope_baseline.json`. Rules over its lines: those of `test_app_wiring.py` and the fork hook at the head of `__main__`, as the list has them; and the three places of the model-control listener, the exception handlers, the two lines of the vLLM reconciler, the exit of the process, and no import of the MCP server's modules (added, in one row).
- `src/backend/workflow_engine/pipeline_executor.py` (25.2). Hash in `test/backend-test/csi_nvargus_optional/goldens/backend_csi_consumers_sha256.json`.
- `src/backend/workflow_engine/vendor/workflow_core/catalog/nodes.py` (24.1, 33.1, 38.1). Hash in `backend_csi_consumers_sha256.json`. Held equal to the Portal's file by `test/backend-test/workflow_engine/test_vendored_catalog_mirror.py` and by `test_catalog_content.py` of the layer's tests (added).
- `validator/checks.py` (24.2) and `compiler/compiler.py` (24.3) of the same copy. Held equal to the Portal's files by `test_vendored_catalog_mirror.py`.
- `src/backend/workflow_engine/output_bindings.py` (25.2). No pin of its bytes. A test of the Portal's layer imports it, so what it imports at module scope has to import in the layer's test environment (added).
- `src/host_scripts/setup_dda_users.sh` (9.7). `test/backend-test/llamacpp_runtime/test_setup_script_runtime_directory.py` takes the block of its last loop as text and runs it. The check of task 9.7 runs that test, and the design says which cases it gains.
- No pin of bytes and no rule over its own lines was found for `utils/text_generation_engines.py` (2.2), `dda_triton/load_watchdog.py` (6.3), `utils/feature_configs_utils.py` (6.4, 13.5), `endpoints/feature_config.py` (6.4), `endpoints/text_generation.py` (6.5, 13.3, 37.4), `utils/constants.py` (9.1), `utils/dda_user_management_utils.py` (9.7), `utils/auth.py` (13.2, 37.1), `workflow_engine/branching.py` (25.2), `workflow_engine/telemetry/debug/recorder.py` (25.3), `workflow_engine/run_artifacts.py` (33.3) and `workflow_engine/vendor/README.md` (11.1). All but the last lie under `src/backend`, which three tests walk whole, as the list has them: the audit for Python 3.10, the rule on module-scope imports of the llama.cpp package, and the walk of the Edge MCP catalog from its route functions.

**The device's web UI and the HMI**

- The two trees are at the base what they were at the commit that the design read, and the list's rows stand. `src/frontend/src/legacySurfacePreservation.test.tsx` renders the application's shell and holds `APIList` of `config/Interface.tsx` (6.6), the side navigation, and the routes of `App.tsx` (27.3). Three test files render `components/model/DeployedModels.tsx` (13.5, 27.3) outside a router.
- No pin of bytes and no rule over its lines was found for `api/SystemHealthAPI.ts` and `components/layout/Layout.tsx` (6.6), `components/model/helpers.ts` and `components/workflow/types.ts` (13.5), `components/deployed-workflow/results/RunResults.tsx` (27.1, 34.1), `graph/previewModel.ts` (27.2, 34.1) and `graph/RunStatusGraph.tsx` (27.2). The Jest files that import them are their own tests, and `WEBUI_JEST` runs every one of them.
- The same holds for the five files of the HMI: `hmi/src/api/types.ts` (28.1, 34.2), `hmi/src/logic/verdict.ts`, `hmi/src/triple/verdicts.ts` and `hmi/src/triple/render.ts` (28.1), and `hmi/src/ui/render.ts` (28.1, 34.2), with `HMI_VITEST`.

**The Portal's backend and its layer**

- `edge-cv-portal/backend/functions/packaging.py` (19.5). Hash in `iam_out_of_scope_baseline.json`. `test_preservation_secrets_packaging.py` of the security preservation suite loads it and `functions/model_naming.py` (19.2) by their paths and holds what packaging does with a synthetic identity. It holds no line of either.
- Rules over the source of the functions. As the list has them: the vocabulary guard, the PortalAdmin gate, and the three honesty tests of the MCP catalog. Over every file of the functions and of the shared layer: the call sites of three helpers, the writers of a use case's bucket attributes, and the text `manifest_validator` (added, in one row). Over single files: the imports and the floor maps of `deployments.py` (19.6), the bare LocalServer name in `greengrass_publish.py` (19.5), and the one derivation of a compilation's status in `models.py` (19.7) (added, in one row). And `workflow_packaging.py` (19.6, 24.4) equal to the commit in the working tree, with its function `model_component_dependencies` (added).
- No other pin was found for `functions/model_import.py` (19.2, 19.3), `functions/model_naming.py` (19.2) and `functions/devices.py` (39.1). The test files that load one of the functions by its path are its own tests.
- `catalog/nodes.py` of `edge-cv-portal/backend/layers/workflow_core/python/workflow_core/` (24.1, 33.1, 38.1). Its descriptors in `catalog_baseline.json` of the layer's tests, which eight test files of that directory hold (added). The node types in the lists of two tests (added). The device's copy, above.
- `validator/checks.py` (24.2) and `compiler/compiler.py` (24.3) of the layer. The device's copies, above, and the table of `edge-cv-portal/backend/tests/test_property_llm_node_model_types.py`, as the list has it.

**The Portal's frontend and its infrastructure**

- `edge-cv-portal/frontend/src/App.tsx` (21.1). Every route behind the login maps to a chapter of the user guide, as the list has it.
- No pin of bytes and no rule over its lines was found for `types/index.ts` (6.7), `pages/DeviceDetail.tsx` (6.7, 39.1), `pages/Models.tsx` and `pages/ModelDetail.tsx` (21.2), `pages/workflows/NodeConfigPanel.tsx` (21.2, 24.5, 33.1, 38.1), `pages/CreateDeployment.tsx` (21.3), `pages/debug/types.ts` and `components/debug/RunRecordCard.tsx` (29.1). The test files that render them are theirs. The frontend's tree, which the gate of stage 1 and the gates from stage 3 on run whole, holds the rest.
- `edge-cv-portal/infrastructure/ROUTE_AUTH.md` (20.1). Held equal to the output of its generator.
- `edge-cv-portal/iam/portal-installer-policy.json` (20.1). The read of every floor parameter (open decision P14), as the list has it. The two shell tests of the policy read the file: one holds what the account script installs equal to it, and the other holds the statement that lets the installer read the boundary's document. A line in the form of the three floor parameters meets neither.
- `lib/compute-stack.ts`, `lib/api-gateway-stack.ts`, `lib/context-helpers.ts`, `lib/route-auth-inventory.ts` and `bin/app.ts` of the infrastructure (20.1). The limits of the templates and the keys of two Lambdas' environments (added). The route inventory. And the Jest tests that synthesize the stacks, all of which `CDK_TEST` runs in the check of task 20.1. Test files of the Portal's backend read `lib/compute-stack.ts` as text. Those that were read hold the floors of `main` by their names and the handlers of the Lambdas, and `PORTAL_TREES` run them.

**The documents, the required check and the harness**

- `README.md` (4.1, 4.2, 22.1, 35.1, 42.2) and `docs/multi-runtime-inference.md` (7.3, 15.3, 30.1, 40.1, 42.2). The JSON examples of a manifest, which a test of the Portal's backend holds equal to what the Portal's builder gives (added).
- `docs/user-guide/07-models.md` (22.1), `08-workflows.md` (30.1, 35.1, 40.1), `13-deployments.md` (22.1, 30.1) and `23-station-hmi.md` (30.1, 35.1). The assistant's tests hold the set of the chapters' file names against the map of the Portal's routes. No test holds their text.
- No test names `.github/workflows/build-gate-suites.yml` (7.1, 14.5), `.github/build-gate-suites/requirements-test-venv.txt` (32.3) or `.github/dependabot.yml` (32.3), and none holds the text of `edge-cv-portal/CHANGELOG.md` (22.1), of `NOTICE` (3.2) or of `.kiro/steering/builds.md` (4.1, 4.2, 22.1).
- `test/on-hardware/harness/harnesslib/config.py` and the harness's README (7.2, 15.2). The harness's self tests, which `HARNESS_SELFTEST` runs.
- The tests of `main` that a task changes because they follow the design stand with their tasks in the list: the nine of the first count, and beside them the four that the search added and the Portal's vocabulary guard ("How the search was made"). All but two stand in the list's tables of the pins. The two that state in tables of their own which node takes which record, `test_property_llm_node_model_types.py` and `modelMatchesNodeType.property.test.ts`, stand in the Notes' part on what the list was written against and in tasks 21.2, 24.2 and 24.5. The three files that a task writes anew stand in the first table. No tracked file holds the SHA-256 of one of these test files. Where another test file names one of them, it is in a comment or a docstring, or it imports the helper `_pip_constraints_support.py`, as `test_apt_snapshot.py` and its own helper do for the functions that read a Dockerfile's instructions, which no task changes.

**Rules over whole trees**

- The six pattern audits of `test/backend-test/security/` read the repository's sources for lines of a disallowed form. The required check runs them for every pull request, and every build runs them again inside the image. They were not read rule by rule for this list.
- The working tree equal to the commit (added): three tests of the Portal's backend and one of the station setup suites read `git diff` against the commit that is checked out. They pass at every commit and fail while a change of a file that they name is not committed.

### The trial for the image tasks of stage 1

A review of the search found a rule that the search had missed, in the two test files in which it had found the rule of the directory. So the second pass of this task did not read alone. It let the tests of `main` judge a stand-in of the lines that tasks 2.1, 3.1 to 3.4, 4.1 and 4.2 write.

**What was stood in.** A copy of the base outside every checkout got the changes of those tasks as four commits of its own, in the form that a test of `main` reads: the names, the places, the commands and the options that the tasks' bullets and the design word.

- Task 2.1: the package `rainier_runtime` and its `COPY` line in the five backend Dockerfiles, behind that of `llamacpp_runtime`.
- Tasks 3.1 to 3.4: the two locks of each target, the copy of `generation.py`, the locks of NVIDIA's packages, a line in `NOTICE`, and `engine_env_check.py`.
- Task 4.1: the layer of `Dockerfile.jp6` in the five steps of section 3 of the design, before the copy of the backend's code, with each pip command of the venv under its list; the list in `src/backend/pip_constraints/jp6/`; and the venv's run of `check_pip_constraints.py` in the image's last check step.
- Task 4.2: the same for `Dockerfile.jp7`, with the apt step of `python3.12-venv` and `libpython3.12-dev` and a line for each of the two in the list of system packages.

After each change the baselines of the changed Dockerfiles and the records of the changed directories were written anew by the ways of `builds.md`. The stand-in is no code of the feature. Its lists and locks name a handful of packages, their hashes are made up, and the layer builds nothing. No image was built, and nothing ran on a device.

**What ran.** 48 commands, each from the root of the copy:

- The 24 test steps of the required check, as `.github/workflows/build-gate-suites.yml` words them at the base, with the job's interpreter and the virtual environment of "The environments": 30 commands, 20 of them of pytest.
- 18 commands that no workflow runs: the second part of `DOCKERFILE_BASELINES`, `GUARD_SUITE`, the 13 commands of `PIN_SUITES` that are no step of the required check, and three over test files that name a backend Dockerfile, which are `test/backend-test/triton_cleanup_wedge/test_exploration_python_backend_patch.py`, `test/backend-test/edgemlsdk_cmake` and `test/backend-test/edgemlsdk_pythondev`.

`BUILD_RULE_SUITES`, which is one of the 24 steps, also ran alone after each change.

**What it showed.**

| State of the copy | `BUILD_RULE_SUITES` | The 48 commands |
| --- | --- | --- |
| The base | 979 pass | Each ends with status 0. In the steps of the required check: 7,096 tests of pytest pass and 21 are skipped, 166 shell tests pass, and the six pattern audits, the interpreter audit and the check of tracked credentials end with status 0. In the 18 others: 580 tests pass and 3 are skipped. What is skipped stands below the table |
| With task 2.1 | 979 pass | Each ends with status 0, and no test has another outcome than at the base |
| With tasks 3.1 to 3.4 | 979 pass | The same |
| With the layer of `Dockerfile.jp6`, its list, its record and its baselines, before a test follows | 4 fail, and what task 4.1 writes settles each. In `test_pip_constraints_jp6.py`: `test_the_dockerfile_has_no_violation`, which passes once the helper takes the venv as an interpreter of its own, and two that the task names, `test_the_directory_holds_the_lists_that_the_dockerfile_names_and_nothing_else` and `test_the_check_runs_for_both_interpreters_after_the_last_pip_step`. In `test_pip_constraints_variants.py`: `test_the_jetpack_6_check_compares_every_version_as_text`, which the task names as well | Not run |
| With task 4.1 whole | 980 pass. The one more is the case of the test of a list's form for the new list | Each ends with status 0, and no test has another outcome than at the base |
| With the layer of `Dockerfile.jp7`, its apt step with the two lines in the list of system packages, the venv's list, the two records and its baselines, before a test follows | 3 fail, each for the JetPack 7 image in `test_pip_constraints_variants.py`, and what task 4.2 writes settles each: `test_the_dockerfile_has_no_violation`, which passes once the helper gives a command of the venv the list of the image's entry, and two that the task names, `test_the_directory_holds_the_lists_that_the_dockerfile_names_and_nothing_else` and `test_the_check_runs_after_the_last_pip_step_in_the_step_of_the_dpkg_check` | Not run |
| With task 4.2 as the list had it before the review | 1 fails: `test_a_list_for_steps_that_a_later_step_overrides_has_a_name_that_dependabot_skips`, for the JetPack 7 image | Not run |
| With task 4.2 as the list has it now | 980 pass | Each ends with status 0, and no test has another outcome than at the base |

So the tests of `main` that the stand-in's lines break are those that tasks 4.1 and 4.2 provide for, with the test of the names that the review found, and no other among the 48 commands. The lines of tasks 2.1 and 3.1 to 3.4 break none. With what the tasks write, each of the four commits leaves every command green.

**What is skipped at the base.** The 20 commands of pytest in the steps of the required check collect 7,117 tests, and 21 of them are skipped: in the security fix-checking suites three tests that import a package which the job's interpreter does not hold; in the JP6 vLLM KV cache OOM suites three tests that are marked for hardware; and in the security preservation suite fifteen. The fifteen are two modules that skip at collection, each for a package that the job's interpreter does not hold, nine tests that synthesize the Portal's stacks and skip without the CDK toolchain, and four guard tests, two over `cdk.out`, which the copy does not have, and two over vendored copies that git ignores. The 18 other commands collect 583 tests, and 3 are skipped: they are in `GUARD_SUITE`, and are three of those four guard tests. A skipped test has no result at the base.
**What it does not show.** The stand-in follows the words of the tasks and of the design. A rule over a line that the layer will have and the stand-in has not does not show in it, and the check of each task runs the suites on the real lines. One such line is known. When the trial ran, section 3 of the design had the layer copy the venv's list to its build directory, and the stand-in's layer copies the target's locks, the patches and the check script there, and not the list. A `RUN` that copies the list names a directory of lists, and `test_no_step_changes_a_list_but_in_a_build_that_the_lists_do_not_describe` of `test_pip_constraints_variants.py` reports such a `RUN` for the JetPack 7 image. The test of the JetPack 6 image has no such rule. The design leaves the list out of that copy since a second review of the search, and `tasks.md` has the rule, with the rule that no backend Dockerfile sets a `WORKDIR`, in the Notes' row of the lines of the five backend Dockerfiles. The trial covers the image tasks of stage 1 alone: not the recipes, the compose file, `app.py`, the device's web UI or the Portal. The security preservation suite ran as the required check runs it, outside a backend image.

### What the search does not show

- A rule that a test holds over the behaviour of a module that it imports. Such a test is the module's own, and the task that changes the module runs it.
- A rule in a test of the two frontends or of the HMI beyond those that the list's writer found. Those trees did not change since the commit that the design read, and their test files were not read again. Every Jest file of the web UI runs for every pull request, and `WEBUI_JEST`, `HMI_VITEST` and the Portal's frontend tree run in the tasks and the gates that the list names.
- A rule in one of the tests of the recipes, of the compose file and of `app.py` that `main` did not change since `9f9230e5` and that the list's tables do not name. They were not read again.
- A rule in a Jest test of the Portal's infrastructure that was not read: those that hold a limit or a set of keys of the ComputeStack, and those that name the installer policy or a floor's parameter, were. `CDK_TEST` runs the tree whole in the check of task 20.1.
- What the gates add: every gate runs `PIN_SUITES`, at each candidate commit. Of the files of `PORTAL_GUARDS` the gates of stages 1 and 2 run the vocabulary guard alone, and the gates from stage 3 on run them all, inside `PORTAL_TREES`. So a rule that this search missed shows before a stage's Portal deploy and before its first build where one of these runs holds it.

## The runs at the base (task 1.5)

Task 1.5 ran the suites that it names on 2027-01-01, in a working tree of the work branch of stage 1 at the base, before any commit of the feature. The runs left no tracked file of that tree changed. What they left there is what git ignores: the packages of the four `npm ci`, the outputs of the two builds and of the infrastructure's compiler, and the example stores of Hypothesis. No build of a LocalServer or of one of its images ran, no device was contacted, and no call reached an AWS account: every command ran without credentials of an account, with the two files of the AWS configuration empty and the instance metadata service switched off.

### The environments

A command below names its interpreter by one of these names. Each is a virtual environment of Python 3.11 that the run made for itself.

| Name | What it holds |
| --- | --- |
| The job's interpreter | The packages of `.github/build-gate-suites/requirements-test.txt` and no other, installed as the install step of the required check installs them, with `--no-deps --only-binary :all:` and then `pip check`: pytest 9.2.0 and Hypothesis 6.176.1 among them |
| The virtual environment | The same with `.github/build-gate-suites/requirements-test-venv.txt`: what the required check calls `$RUNNER_TEMP/venv` |
| The Portal's test environment | `edge-cv-portal/backend/requirements-dev.txt` (pytest 9.0.3, moto 5.1.22), the requirement lists of the Portal's layers `shared`, `imaging`, `jwt`, `mcp` and `video` (boto3 1.43.101, Pillow 13.0.0, numpy 1.26.4), which are the packages that the Portal's functions have on Lambda, and Hypothesis 6.176.1, which no list of the Portal pins |
| The Edge MCP server's environment | The lock `src/backend/mcp_edge/requirements.lock.txt`, with pytest 9.2.0 and Hypothesis 6.176.1: the way in which the task list of the MCP servers runs the tests of the child's modules, which import `mcp` |

The other tools: Node 20 with npm 10, and `npm ci` from the lock file in each of the four directories (`npm ci --ignore-scripts --no-audit` in `src/frontend`, as the workflow of the web UI's tests has it); `jq` 1.6, which the install step of the required check installs and 13 tests of the CSI suite need; and bats-core 1.13.0.

### What a run needs of its machine

Four things made a suite fail in a first run for a reason that is the machine's and not the base's. A later run on a machine of the same kind meets them again.

- **bats 1.5.0 or later.** The two shell tests of the installer policy call `bats_require_minimum_version 1.5.0`. With an older bats every test of the two files ends at that line.
- **A temporary directory that Docker can mount.** The Jest tests of the infrastructure bundle three layers in a container that Docker starts with the staging directory mounted. Where Docker cannot mount a directory under the system's temporary directory, the bundling ends with a denied write, and 371 of the 760 tests fail. With `TMPDIR` set to a directory that Docker can mount, they pass.
- **A `pip` of Python 3.10 or later on `PATH`.** The build script of the MCP layer calls the `pip` on `PATH`. The `pip` of an older Python refuses the wheels of that layer's lock, and 14 of the 760 tests fail.
- **The Portal's test environment with the layers' packages.** With `requirements-dev.txt`, boto3 and Hypothesis alone, 53 of the 604 test files of the Portal's backend do not pass, most of them because they import Pillow or numpy. The environment above is the one of the record.

One more holds for every run: the tests that compare the working tree with the commit ("The pins at the base", "Rules over whole trees") pass only on a working tree without a change of the files that they name.

### `PIN_SUITES`

The name stands for these commands. Each runs from the repository's root. The first three are as the step of the required check that runs the suite has them, and the fourth is that step's one file of `deploy_reliability`. The others are run by no workflow of `main`, and each is as it passes at the base: with the conftests a suite needs the virtual environment and `PYTHONPATH=src/backend`, and `test_recipes_soft_cli.py` fails with the conftests, because they set `PYTHONHOME` for the children that the test starts.

| Suite | Command | Result at the base |
| --- | --- | --- |
| `test/backend-test/csi_nvargus_optional` | The job's interpreter: `python -m pytest --noconftest -p no:cacheprovider -v test/backend-test/csi_nvargus_optional` | 81 passed, none skipped |
| `test/backend-test/vllm_hf_cache` | The job's interpreter, `PYTHONPATH=src/backend`: `python -m pytest --noconftest -p no:cacheprovider -v test/backend-test/vllm_hf_cache` | 16 passed |
| `test_app_wiring.py` and `test_static_rules.py` of `test/backend-test/llamacpp_runtime` | The virtual environment, `PYTHONPATH=src/backend:test/backend-test`: `python -m pytest --noconftest -p no:cacheprovider -v` with the two files | 149 passed |
| `test/backend-test/deploy_reliability/test_amd64_nvidia_lifecycle_parity.py`, as its step runs it | The job's interpreter: `python -m pytest --noconftest -p no:cacheprovider -v` with the file | 14 passed |
| `test/backend-test/deploy_reliability` | The virtual environment, `PYTHONPATH=src/backend:test/backend-test`: `python -m pytest --noconftest -p no:cacheprovider -q test/backend-test/deploy_reliability` | 107 passed |
| `test/backend-test/output_bindings_fixes` | The virtual environment, `PYTHONPATH=src/backend`, with the conftests: `python -m pytest -p no:cacheprovider -q test/backend-test/output_bindings_fixes` | 37 passed |
| `test/backend-test/triton_cleanup_wedge/test_recipes_soft_cli.py` | The job's interpreter: `python -m pytest --noconftest -p no:cacheprovider -q` with the file | 18 passed |
| `test/backend-test/workflow_engine/test_recipe_override_keys.py` | The virtual environment, `PYTHONPATH=src/backend:test/backend-test`: `python -m pytest --noconftest -p no:cacheprovider -q` with the file | 18 passed |
| `test/backend-test/workflow_engine/test_component_log_bounds.py` | The virtual environment, `PYTHONPATH=src/backend`, with the conftests: `python -m pytest -p no:cacheprovider -q` with the file | 31 passed |
| `test/backend-test/vllm_jp7_engine_lifecycle/test_vjel_exploration_fork_wakeup.py` | The virtual environment, `PYTHONPATH=src/backend:test/backend-test`: `python -m pytest --noconftest -p no:cacheprovider -q` with the file | 7 passed |
| `test_unit_ptxas_env_and_reclaim.py` and `test_exploration_fork_cuda_init.py` of `test/backend-test/vllm_jp7_engine_cuda_init` | The same, with the two files | 13 passed |
| `test/backend-test/mcp_edge/test_child_catalog_classification.py` | The same, with the file | 129 passed |
| `test/backend-test/mcp_edge/test_child_catalog_arguments.py` | The Edge MCP server's environment, `PYTHONPATH=src/backend:test/backend-test`: `python -m pytest --confcutdir test/backend-test/mcp_edge -p no:cacheprovider -q` with the file. The file imports `mcp`, which the virtual environment does not hold | 82 passed |
| `test/backend-test/test_py310_compat.py` | The job's interpreter: `python -m pytest --noconftest -p no:cacheprovider -q` with the file | 3 passed |
| `test/backend-test/preservation/test_preservation_distro_python.py`, added by this task | The job's interpreter: `python -m pytest --noconftest -p no:cacheprovider -q` with the file | 4 passed |
| `test/backend-test/stream_ingest/test_backend_image_package_coverage.py`, added by this task | The same, with the file | 6 passed |
| `test/backend-test/mcp_edge/test_child_import_boundary.py`, added by this task | The Edge MCP server's environment, as for `test_child_catalog_arguments.py`, with the file | 19 passed |

### `PORTAL_TREES`

| Part | Command | Result at the base |
| --- | --- | --- |
| `PORTAL_PYTEST` on every test file under `tests/` | In `edge-cv-portal/backend`, the Portal's test environment: `python -m pytest tests/<file> -q -p no:cacheprovider`, for each of the 604 files `test_*.py` under `tests/`, 37 of them in `tests/mcp/` and 4 in `tests/assistant/`, each in a process of its own | 587 files pass. 17 files do not: below. Over the 604 files 14,836 tests pass. In two of the files that pass, four tests are skipped: three in `test_property_jp6_fit_preservation.py`, which are marked for hardware, and one in `test_llamacpp_fit_check.py`, which reads the headers of a model's files from Hugging Face and runs only with `DDA_LIVE_HF=1` |
| The Portal's vocabulary guard and the other files of `PORTAL_GUARDS` | Among the 604 | Each of the 14 files passes |
| `LAYER_PYTEST` | In `edge-cv-portal/backend/layers/workflow_core`, the Portal's test environment: `python -m pytest tests -q -p no:cacheprovider` | 2,652 passed, 1 skipped |
| `CDK_TEST` | In `edge-cv-portal/infrastructure`, after `npm ci`: `npm run build`, then `npx jest`, with `TMPDIR` and `PATH` as "What a run needs of its machine" has them | The build passes. 56 test suites and 760 tests pass |
| The frontend's tree | In `edge-cv-portal/frontend`, after `npm ci`: `npx vitest run`, then `npx tsc --noEmit -p tsconfig.json` | 296 test files and 3,181 tests pass. The compiler reports no error |

### The two shell tests of the installer policy

`bats edge-cv-portal/tests/setup_account.bats edge-cv-portal/tests/sagemaker_role_buckets.bats`, from the repository's root: 39 of 39 tests pass.

### The device's web UI and the HMI

| Name | Command | Result at the base |
| --- | --- | --- |
| `WEBUI_JEST` | `(cd src/frontend && npm ci --ignore-scripts --no-audit)`, then `python3 .github/scripts/run_device_web_ui_tests.py` from the repository's root, then `npx tsc --noEmit -p tsconfig.json` in `src/frontend` | 56 test files and 567 tests pass, none skipped, and no file was run a second time. The compiler reports no error |
| `WEBUI_BUILD` | In `src/frontend`: `CI=false npm run build` | The build passes, with warnings: 75 of ESLint in 37 source files, 61 of them for a missing return type, 9 for an unused name and 5 for the dependencies of a hook, and warnings for source maps of packages. None is an error, and with `CI=false` none fails the build |
| `HMI_VITEST` | In `hmi`, after `npm ci`: `npm test`, then `npx tsc --noEmit` | 37 test files and 465 tests pass. The compiler reports no error |
| `HMI_BUILD` | In `hmi`: `npm ci && npm run build` | The build passes and writes the bundle |

One test file of `main` among the Jest tests of the web UI, `src/frontend/src/components/deployed-workflow/deployedWorkflowSurface.exploration.test.tsx`, does not mock the station read of the application's shell. So each run of it sends one request to the web UI's default API port on the loopback of the machine that runs it. In the run at the base that request was refused, as the run's output shows. On a machine that is no runner of the required checks the suite, the compiler and the build therefore run in a network namespace of their own, with a loopback alone, and the install runs apart from them, with the network (the orchestrator's ruling of 2027-01-02).

### What did not pass at the base

Nothing of `PIN_SUITES`, of `LAYER_PYTEST`, of `CDK_TEST`, of the frontend's tree, of the two shell tests, of `WEBUI_JEST`, of `WEBUI_BUILD`, of `HMI_VITEST` or of `HMI_BUILD`, and no type check reports an error. 17 of the 604 test files of the Portal's backend do not pass, each alone in its process as well. No workflow of `main` runs them. A later task takes none of these for its own.

| Test file of `edge-cv-portal/backend/tests/` | What does not pass | Why |
| --- | --- | --- |
| `test_user_admin_change_role.py`, `test_user_admin_create.py`, `test_user_admin_delete.py`, `test_user_admin_forgot_password.py`, `test_user_admin_set_password.py` | `TestPortalAdminGate::test_non_portal_admin_rejected_403` for each of the four roles below PortalAdmin: 4 tests a file, 20 in all | The test expects that a refused request leaves no entry in the audit log, and the handler records the refusal as `unauthorized_access` |
| `test_user_admin_disable_enable.py` | The same test for the four roles and the two actions: 8 tests | The same |
| `test_dda_labeling_rbac_role.py` | `TestRoleAdministrationAcceptsDataLabeler::test_user_admin_portal_roles_include_data_labeler` | The test holds that the handler accepts a request to create a user that names no first name, and the handler refuses it |
| `test_property_vlm_feeder_capture_sharing.py` | `TestFeederCaptureSharing::test_one_capture_sink_per_feeder_shared_by_all_consumers` | The property holds that `videoconvert` stands before a capture sink of the compiled pipeline, and finds a workflow for which `capsfilter` stands there |
| `test_property_portal_registry_backfill.py` | `test_backfill_is_idempotent_and_preserves_access` and `test_existing_row_survives_a_blind_read` | moto's stand-in for the user pool imports `joserfc`, which no list of the Portal names |
| `test_image_preview_extensions.py`, `test_property_image_preview_extensions.py`, `test_property_image_preview_pagination.py`, `test_property_dataset_discovery_none_prefix.py`, `test_property_dataset_discovery_preservation.py` | The file is not collected | The file puts a stand-in for `shared_utils` in its place, which lacks `get_user_from_event`, a name that `functions/datasets.py` imports |
| `test_camera_shadow_sync_integration.py` | The file is not collected | It imports `camera_sync/agent.py` of the device's backend, which imports `fastapi`, and the Portal's lists name no such package |
| `test_gsam_mask_offset_exploration.py`, `test_gsam_mask_offset_preservation.py` | No test runs, and pytest ends with status 5 | The file skips itself without `onnxruntime`, which no list of the Portal's layers names |

In all: 32 tests fail in 9 files, 6 files are not collected, and 2 files run no test.

### What this task ran beside the suites that it names

Each passes at the base, so a later task that runs it meets no failure that is the base's.

| Name | Command | Result at the base |
| --- | --- | --- |
| `TEXTGEN_SUITES` | The virtual environment, `PYTHONPATH=src/backend:test/backend-test`: `python -m pytest --noconftest -p no:cacheprovider -v test/backend-test/text_generation` | 538 passed |
| `BUILD_RULE_SUITES` | The job's interpreter: `python -m pytest test/backend-test/build_save_pkgs -p no:cacheprovider --noconftest -q` | 979 passed |
| `DOCKERFILE_BASELINES` | The job's interpreter: `python -m pytest test/backend-test/security/preservation/test_preservation_docker_masked_bytes.py -p no:cacheprovider --noconftest -q`, and the same with `test/backend-test/backend_jammy_pkgs` | 12 passed, and 51 passed |
| The steps of the required check | Each of its 24 test steps as `.github/workflows/build-gate-suites.yml` words it, with the job's interpreter and the virtual environment, on a copy of the base outside the working tree, in the second pass of this task ("The trial for the image tasks of stage 1") | Each passes: in its 20 commands of pytest 7,096 tests pass and 21 are skipped, in its two steps of bats 166 tests pass, and its six pattern audits, its interpreter audit and its check of tracked credentials end with status 0. The skipped are three tests that import a package which the job's interpreter does not hold, three that are marked for hardware, and fifteen of the security preservation suite: two modules that skip at collection, nine tests that need the CDK toolchain, and four guard tests over `cdk.out` and over vendored copies ("The trial for the image tasks of stage 1", "What is skipped at the base") |

### What was not run

- `PRESERVATION` as the list has it, in a backend image. Task 1.5 does not name it. The second pass ran the security preservation suite as the required check runs it, outside an image, and `GUARD_SUITE`, on the copy of the base. In the suite 152 tests pass and 15 are skipped: two modules that skip at collection, each for a package that the job's interpreter does not hold, nine tests that synthesize the Portal's stacks and skip without the CDK toolchain, and four guard tests, two over `cdk.out` and two over vendored copies that git ignores. In `GUARD_SUITE` 4 tests pass and 3 are skipped, which are three of those four guard tests. A skipped test has no result at the base. Task 2.1 ran `PRESERVATION` in a backend image on 2027-01-01, once at the base before its change and once with its change. The image is the one that the machine where the session worked holds as `flask-app:latest`: a JetPack 6 backend image whose copy of the backend is that of `main` at `5b66bbbb`. From which checkout it was built is not established. At the base 187 tests run in it: 174 pass, 13 are skipped and none fails. Among those that pass are the 22 tests of the four modules that the required check does not run, which are the two that its step ignores and the two that skip at collection outside an image. The 13 skipped are the nine tests that need the CDK toolchain and the four guard tests, so those have no result at the base in an image either. With the change of task 2.1 each of the 187 tests has the outcome that it has at the base.
- `test/backend-test/api-endpoints/test_model_control_backend_operations.py`, which the check of task 6.4 runs. It imports the SDK's Python module, which only a backend image holds, so it runs in such an image, and task 6.4 runs it once before its change.
- `HARNESS_SELFTEST`, `MIRROR` and `RAINIER_SUITES`. The first two are run by the tasks that name them, and the third has no test before task 2.2.
- Nothing ran on a device, and no suite ran that needs a built image.

## Stage 1: the images, the Railgate_Unit and the GPU_Power_Watch

No entry yet. Tasks 8.1 to 8.12 write it.

- **The commit that the work branch was cut from.**
- **The candidate commit, and the outcome of its run of CodeQL.**
- **The builds,** each by its variant and the commit that was built: JP6, JP7, AMD64, AMD64_NVIDIA, JP5, generic ARM64 and ARM64_NVIDIA.
- **The checks on devices,** each by the kind of device and the versions of its software: a JetPack 6 device, a JetPack 7 device, and a device of each of the five other architectures.
- **What was exercised,** with its figures.
- **What was not verified.**
- **What the round settled,** of what the design could not settle.
- **The merge of the stage into the integration branch.**

What the tasks of the stage saw on `main` before the round. None of it is of the feature, and the stage changes none of it (the orchestrator's rulings of 2027-01-02).

- **The hand-off of the list route names a model that Triton's index does not name, and the two other writers of the shadow do not.** Such a model was published after the backend started and was never loaded since, and its Startup recorded a load outcome. For one that has an Active_Provider_Record, the per-model map of the GPU fallback therefore has an entry in the list route's document alone, and that document counts one GPU-chain model more, with no watch installed as well. The feature's overlay for such a model is of `modelReadiness`, where every writer names it (task 6.3).
- **Tests of `main` that fail by chance,** each on the tree before a change of the feature, and each passing in another run of the same tree. By its draw: `test_a_name_that_fails_the_check_answers_400_and_calls_no_operation` of `test/backend-test/sign_in_model_control/test_property_model_control_answers.py`, in a directory that the required check runs, and the property test of `edge-cv-portal/frontend/src/pages/workflows/requirementsReconciliation.property.test.ts`, in about one run in six when the file runs alone. By its timing: one test of `edge-cv-portal/frontend/src/pages/CreateDeployment.archFilter.test.tsx`, once in three runs of the frontend's tree and in none of ten runs of the file alone. A run in which only such tests fail is run again.
- **Tests of `main` that do not pass where no workflow runs them.** The two of `test/backend-test/vllm_latency/test_example_catalog_max_image_dimension.py`, which expect one parameter of that name in the catalog and find three. The seven of `test/backend-test/triton_cleanup_wedge/test_dio_run_registration.py` outside a backend image, for a package that the virtual environment of the required check lacks. And in a backend image one test of `test_load_tracker.py` of that directory, which fails or passes by the moment at which a thread of the backend logs.
- **The frontend's tree of the Portal** has 298 test files since `main` was taken into the work branch before task 6, with 3,194 tests before task 6.7 and 3,200 with it. Run in a network namespace, the tree opens no connection and sends no datagram.
- **Where the suites of tasks 6.3 to 6.5 run.** The directory of the Load_Watchdog's suites runs without the conftests: in the virtual environment of the required check all of it but `test_dio_run_registration.py`, and whole in a backend image. The feature-config files and `test_model_control_backend_operations.py` run in a backend image, but for `test_feature_configs_vllm_merge.py`, which needs none. The text-generation directory runs in both.

## Stage 2: the Engine_Runtime on the device

No entry yet. Tasks 16.1 to 17.7 write it.

- **The commit that the work branch was cut from.**
- **The candidate commit, and the outcome of its run of CodeQL.**
- **The builds,** each by its variant and the commit that was built: JP6, JP7, AMD64, AMD64_NVIDIA, JP5, generic ARM64 and ARM64_NVIDIA.
- **The checks on devices,** each by the kind of device and the versions of its software: a JetPack 6 device, a JetPack 7 device, and a device of each of the five other architectures.
- **What was exercised,** with its figures.
- **What was not verified.**
- **What the round settled,** of what the design could not settle.
- **The merge of the stage into the integration branch.**

## Stage 3: the Portal

No entry yet. Tasks 23.1 to 23.6 write it.

- **The commit that the work branch was cut from.**
- **The candidate commit, and the outcome of its run of CodeQL.**
- **The builds.** The stage builds no LocalServer. The Portal deploy of the stage stands here, by the commit that was deployed.
- **The checks on devices,** each by the kind of device and the versions of its software: the Portal's Model_Component on a JetPack 6 device and on a JetPack 7 device.
- **What was exercised,** with its figures.
- **What was not verified.**
- **What the round settled,** of what the design could not settle.
- **The merge of the stage into the integration branch.**

## Stage 4: the workflow node, the Verdict and the caption, calibration

No entry yet. Tasks 31.1 to 31.13 write it.

- **The commit that the work branch was cut from.**
- **The candidate commit, and the outcome of its run of CodeQL.**
- **The builds,** each by its variant and the commit that was built: JP6, JP7, AMD64, AMD64_NVIDIA, JP5, generic ARM64 and ARM64_NVIDIA.
- **The checks on devices,** each by the kind of device and the versions of its software: a JetPack 6 device, a JetPack 7 device, and a device of each of the five other architectures.
- **What was exercised,** with its figures.
- **What was not verified.**
- **What the round settled,** of what the design could not settle.
- **The merge of the stage into the integration branch.**

## Stage 5: masks, boxes and the anomaly score, and the settings of a line

No entry yet. Tasks 36.1 to 36.10 write it.

- **The commit that the work branch was cut from.**
- **The candidate commit, and the outcome of its run of CodeQL.**
- **The builds,** each by its variant and the commit that was built: JP6, JP7, AMD64, AMD64_NVIDIA, JP5, generic ARM64 and ARM64_NVIDIA.
- **The checks on devices,** each by the kind of device and the versions of its software: a JetPack 6 device, a JetPack 7 device, and a device of each of the five other architectures.
- **What was exercised,** with its figures.
- **What was not verified.**
- **What the round settled,** of what the design could not settle.
- **The merge of the stage into the integration branch.**

## Stage 6: access from other stations

No entry yet. Tasks 41.1 to 41.11 write it.

- **The commit that the work branch was cut from.**
- **The candidate commit, and the outcome of its run of CodeQL.**
- **The builds,** each by its variant and the commit that was built: JP6, JP7, AMD64, AMD64_NVIDIA, JP5, generic ARM64 and ARM64_NVIDIA.
- **The checks on devices,** each by the kind of device and the versions of its software: a JetPack 6 device, a JetPack 7 device, and a device of each of the five other architectures.
- **What was exercised,** with its figures.
- **What was not verified.**
- **What the round settled,** of what the design could not settle.
- **The merge of the stage into the integration branch.**

## After stage 6: the offer, what the work leaves behind, the merge into `main`

No entry yet. Tasks 42.1 to 46.2 write it.

- **The head of the integration branch at which every suite ran once more, and the outcome of its run of CodeQL.**
- **The record of the Feature_Validation,** complete.
- **The map of floors of the validating Portal,** by the way in which it was set, without its values where a value is a version that an account gave a build.
- **What each device runs at the end,** by the kind of device.
- **What was not verified.**
- **The merge into `main`.**
