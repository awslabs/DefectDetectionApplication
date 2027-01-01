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

The commit that adds this file ticks tasks 1.2, 1.3 and 1.4 of the list. It does not tick task 1.1, where the sentence of task 1.4 has it tick tasks 1.1 to 1.4. The owner gave the word to start, and the check of task 1.1 also asks that every row of "What the owner has to bring" that stage 1 needs is confirmed, which waits for the rows that only the round of stage 1 needs. `tasks.md` has the record of the owner's word and of what that box waits for, under "Open decisions of the plan". The commit that writes the two sections of task 1.5 below ticks task 1.5.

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

Not written yet. Task 1.5 lists here, for each file of `main` that a task changes, what pins it at the base, with the task that brings each pin along.

## The runs at the base (task 1.5)

Not written yet. Task 1.5 puts here the command of each suite that it ran at the base, with its flags, its interpreter and its `PYTHONPATH`, and each test and each error of a type check that did not pass there.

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
