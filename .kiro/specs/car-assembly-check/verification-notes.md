# Verification notes: car-assembly-check

Evidence for the USER tasks of `tasks.md`, filed under the section names the tasks give. Task 23.1 completes this file. Times are UTC. Evidence files named without a path in the sections from "Dataset" to "Validity of the comparison (task 4.4)" are in the run directory `/home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-docs-car-assembly-check-data-training-2026-11-27/`; its `live-log.md` lists every AWS call.

## Portal deploy #1

Task 18.2, both floors at their defaults. Evidence files named in this section by a relative path are in the run directory `/home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-live-car-assembly-check-18-19-2026-11-27/`. Its `live-log.md` lists every AWS call and every Portal call.

### What was deployed

- **Where and when:** the demo Portal (account 326334468650, us-west-2, single-account topology), 2026-11-27 21:26:47–21:50:36Z.
- **`<DEPLOY_COMMIT>`:** `16f3e8ab391a3d184530c8ae9fb01057b6fe6f04`, `main` at the PR #174 merge, which is also `<MERGE_COMMIT>`. `origin/main` was fetched again at 19:46:15Z and had not moved. The deploy ran in the detached worktree `.worktrees/car-assembly-check-deploy-16f3e8ab`, whose `git status --porcelain` was empty before and after.
- **Separately deployed commits it carries** (18.1 (b)(2); both are ancestors of `16f3e8ab`):
  - `e7547824` (PR #172), the Grounded-SAM worker image, deployed by change set at 02:33Z;
  - `d1d94f72` (PR #173), the auto-label time limits, deployed by change sets at 15:58–16:03Z and the frontend at 16:09Z.
  It also carries `c066b4c8` (PR #164, rfdetr-seg-support) and `268dc5f5` (PR #163). Before this deploy, the stacks ran the full deploy of `36934d37` (2026-11-25) plus those change sets, and BuildFleetStack ran `418b1faf`.
- **Task text followed:** 18.2 as corrected by spec-review NIT 2 (commit `a6b211e2`). The deploy went through `./deploy-infrastructure.sh` and then `./deploy-frontend.sh`, never a bare `cdk deploy`. `npx cdk diff --all` ran first with the context the scripts resolve, and every entry was classified against the corrected expected list.
- **Owner decisions applied** (relayed by the parent session):
  - D1, template-only diff;
  - D2, no deployment request to `mic-730ai`;
  - D3, the check workflows are deleted after the readings;
  - D6, the Portal checks run through the API, signed in as one temporary PortalAdmin (method A);
  - the served `config.json` is copied before `deploy-frontend.sh`;
  - the go for the deploy, including O1 and O2 below.

### Pre-deploy checks

`state-18-2/precheck-before-deploy/summary.txt`, read 21:25:37–21:26:21Z, right before the deploy:

- Only the 22 known nested stacks in `REVIEW_IN_PROGRESS` were in progress (created 2026-10-22 and 10-28 under parent stacks deleted then).
- The 12 top-level stacks were `UPDATE_COMPLETE`, none updated after 16:18:49Z, none with a change set.
- None of the 105 functions was modified after 16:03:11Z.
- All 13 `dda-portal-build-jobs` items were terminal, so no component build or JP5 Fleet job was running.
- `/dda-portal/layout-check-min-local-server-versions` and `/dda-portal/rfdetr-seg-min-local-server-versions` both returned `ParameterNotFound`.
- `LAYOUT_CHECK_FLOOR` and `RFDETR_SEG_FLOOR` were unset in the deploying shell, and no floor `-c` was passed.
- No deploy or build process ran on the host. Another session's local image build (`docker build` of `dda-workflow-test-sandbox:triton-copies-resync-branch`, no push and no AWS call) was listed and not treated as a stop, as the parent session confirmed.
- The parent session confirmed that no other run was deploying to the demo Portal and that no training launch was in progress. Labeling job `car-assembly-instances-r2` was Completed (70 of 70), and `r3` was not created (owner decision), so no auto-label ran.
- `deploy-frontend.sh` Step 6's trusted UseCase account list resolved to `326334468650` from SSM.

### Diff and classification

`npx cdk diff --all --no-change-set --profile dda-usw2-proc -c cloudFrontDomain=d23jpvi9ax40sj.cloudfront.net -c portalRegistryEnforced=false -c buildFleetNatGateway=true -c sharedAuthorizerId=ckc9gq`, run 19:48:40–19:49:56Z with the context resolved again at 19:46:59Z (identical at 21:26:20Z). It created no change set. The CLI ignores `--all` for `diff` and diffs every stack anyway. Full classification: `18.2-cdk-diff.classified.md`.

10 stacks had differences, with 91 entries: ComputeStack 48 and its ApiGateway nested stack 1, NodeDesigner 10, Telemetry 9, WorkflowDebug 8, BuildFleet 5, Assistant 4, TestRunner 2, SyntheticData 2, Mcp 2. Auth, Storage, Frontend and the other 7 nested stacks had none.

| | expected entry (18.2 as corrected) | result |
|---|---|---|
| E1 | a new code asset on every function built from `backend/functions` | 69 functions: 68 to asset `a45d53ba…`, `TrainingHandler` to its bundle `629bc840…`; the ApiGateway nested stack's `TemplateURL` |
| E2 | new versions of the changed layers | 13 replacements: the 5 `workflow_core` layers, the 7 shared layers (pending since `36934d37`; files unchanged), `AssistantGuideLayer` (guide pages 04, 08, 13) |
| E3 | first full deploy since `36934d37`: the `SageMakerEventBridgeIntegration` re-run, `MCP_BUILD_SHA`, WorkflowDebug and Telemetry versions and aliases | `Timestamp` changed; `MCP_BUILD_SHA` `36934d37e84a` to `16f3e8ab391a`; one ingest Lambda version added and one removed per stack, `IngestAlias` moved |
| E4 | no change to `EdgeCVPortalBuildFleetStack`'s NAT gateway or routes | code assets of its 5 functions only |
| E5 | code and layer updates of `workflow_packaging.py`, `deployments.py`, the `workflow_core` layer and the frontend bundle; `captures.py` only if group 11 is included | as listed; `captures.py` identical (group 11 not included) |
| E6 | `WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS={}` added on `DeploymentsHandler` and `WorkflowPackagingHandler` | added on exactly these two |
| E7 | `WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS` unchanged | no entry; the synthesized value equals the committed literal and the deployed value |
| E8 | no new route, Lambda or IAM statement | the only added resources are the 2 Lambda versions of E3; no IAM section |
| E9 | the test-runner stack's sandbox image reference unchanged | TestRunner changes `TestRunStepsHandler`'s code and its `workflow_core` layer only |
| O1 | outside the list | `QuickSetupBundle` (`Custom::CDKBucketDeployment`) `SourceObjectKeys`: the same 5 files; the asset hash includes the tree's absolute path through the bundling options |
| O2 | outside the list | the description of the Telemetry stack's output `TelemetryDataPlaneGrant` (`?12.3` deployed, `§12.3` synthesized); not printed by the CLI ("mangled non-ASCII") |

O1 and O2 were in the PR #173 diff too. They stopped the deploy until the owner's go, which included them. A leaf-by-leaf comparison of every synthesized template with the deployed one found no other change. The deployed functions and layers ran exactly the old assets the diff named. The one container image asset (`8255b4bf…`, the Grounded-SAM worker) was already in ECR, so nothing was built.

### Deploy

`scripts/18-2-run.sh`, detached from the terminal with stdin from `/dev/null` (`state-18-2/run.log`):

- 21:26:47–21:45:54Z (1147 s): `./deploy-infrastructure.sh`, rc 0. It passed the context above and ran `npx cdk deploy --all --require-approval never --force`. All 12 stacks deployed; Auth, Storage and Frontend had no changes.
- 21:45:59Z: the served `config.json` copied to `frontend/public/config.json` (sha256 `a7baf3d3…`, the 6 keys).
- 21:46:11–21:50:36Z (265 s): `./deploy-frontend.sh`, rc 0.
  - Steps 1–5 built the bundle `index-DdBY7aGs.js` (build info: commit `16f3e8ab`, 21:47:51Z) and synced `dist/` with `--delete`: the new bundle was uploaded, and `index-B4vs8VT6.js` and its map were deleted. They then uploaded `index.html` and `config.json` and invalidated `/*` (`ID7PJHYY9BQIXIZ4VQ4M67JQ7Z`).
  - Step 6 ran `cdk deploy EdgeCVPortalComputeStack` with `-c trustedUseCaseAccountIds=326334468650`: Auth, Storage and TestRunner had no changes, and ComputeStack changed only the custom resource `Timestamp`.
- Neither log has a prompt or a failure line.

Change-set summary per stack (each change set recorded while it executed; `state-18-2/changesets/`). "Static" counts the resources whose own template values change. "Dynamic only" counts the resources CloudFormation lists because a reference they read is re-evaluated; they were updated in place or not at all.

| stack | change set (created) | changes | Static | Dynamic only | added / removed | replaced |
|---|---|---|---|---|---|---|
| TestRunner | 21:29:15Z | 4 | 2: 1 function, 1 layer | 2 | – | `TestRunnerWorkflowCoreLayer` |
| Compute | 21:30:17Z | 74 | 48: 43 functions, 2 layers, `QuickSetupBundle`, `SageMakerEventBridgeIntegration`, the ApiGateway nested stack | 26 | – | `SharedLayer`, `WorkflowCoreLayer` |
| WorkflowDebug | 21:37:53Z | 24 | 6: 3 functions, 2 layers, `IngestAlias` | 16 | 1 / 1 Lambda version | 2 layers |
| SyntheticData | 21:38:50Z | 24 | 2: 1 function, 1 layer | 22 | – | `SyntheticSharedLayer` |
| BuildFleet | 21:39:41Z | 44 | 5: 5 functions | 39 | – | none |
| Telemetry | 21:40:33Z | 47 | 7: 4 functions, 2 layers, `IngestAlias` | 38 | 1 / 1 Lambda version | 2 layers |
| NodeDesigner | 21:41:41Z | 19 | 10: 8 functions, 2 layers | 9 | – | 2 layers |
| Mcp | 21:43:56Z | 13 | 2: 1 function, 1 layer | 11 | – | `McpSharedLayer` |
| Assistant | 21:44:42Z | 38 | 4: 2 functions, 2 layers | 34 | – | `AssistantSharedLayer`, `AssistantGuideLayer` |
| Compute (Step 6) | 21:49:34Z | 1 | 1: `SageMakerEventBridgeIntegration` | 0 | – | none |
| Auth, Storage, Frontend | – | no changes | | | | |

Outcome: of 1,721 resources in the 20 live stacks, 14 got a new physical id: the 13 layer versions and the `SageMakerEventBridgeIntegration` custom resource. Nothing in a nested stack was replaced. The nested change sets list their methods and permissions as possible replacements only because their parameters were known after apply, and the nested stacks' events show no resource change except `ComponentConfigurationHandler`'s code. The Build Fleet NAT gateway, EIP and routes (8 resources) keep their ids and were not updated. All 20 stacks ended `UPDATE_COMPLETE`, with no rollback and no change set left.

### Post-deploy readings

`aws lambda get-function-configuration` on both Lambdas and `aws lambda list-functions`, 21:51–21:53Z (`state-18-2/postcheck/summary.txt`):

- (i) `WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS` on `DeploymentsHandler` (`EdgeCVPortalComputeStack-DeploymentsHandler70E83D8-mKnssydwOEcW`) and `WorkflowPackagingHandler` (`EdgeCVPortalComputeStack-WorkflowPackagingHandler7-vWH7rI8irvFo`) is `{"arm64_jp5":"1.0.62","arm64_jp6":"1.0.85","x86_64":"1.0.56","x86_64_nvidia":"1.0.56"}`, byte for byte the committed literal of `16f3e8ab`. It names `arm64_jp5` with `1.0.62`, the value that refuses `mic-730ai` until 19.3.
- (ii) `WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS` is `{}` on both (LastModified 21:33:58Z and 21:33:59Z).
- (iii) No other function carries either variable.

Further readings:

- `MCP_BUILD_SHA=16f3e8ab391a`.
- The rule `sagemaker-eventbridge-enabler` is absent, as before.
- 69 functions run new code. Their code and the 13 new layer versions equal the `16f3e8ab` tree file for file: the functions asset (175 files), the `TrainingHandler` bundle (175 files plus 8 from `datasets/`), the shared layer (2,317 files), the `workflow_core` layer (153 files) and the guide layer (26 files).
- The only environment variable names added are the two Layout floor variables.
- Stack output values are unchanged.
- The served bundle carries the inline V14/W4 checks of `inlineChecks.ts` (`V14_LAYOUT_CONFIG_INVALID`, `W4_LAYOUT_NO_DETECTOR`, `layout_check`), which the old bundle did not. The served `config.json` is unchanged (sha256 `a7baf3d3…`).

### Portal checks

`scripts/portal_checks_temp_admin.py`, 2026-11-27 22:48:38–22:49:33Z, through the deployed API. Records: `state-18-2/portal-checks/`.

**Temporary PortalAdmin** (method A, the owner's choice; the procedure of the PR #173 lab check):

- **Account:** `tmp-cac-182-check-20261127T224838Z`. It was created at 22:48:43Z with `AdminCreateUser` and `MessageAction SUPPRESS`, so no email was sent. It had the pool's required attributes, with the address `<username>@example.com`, and `custom:role=PortalAdmin`. It was in no group; the pool has none.
- **Registry row:** its one global row (`PortalAdmin`, `enabled`), written at 22:48:49Z.
- **Password:** generated inside the check process, set with `AdminSetUserPassword` (permanent) and passed to the sign-in as a function argument. It never appeared in a command line, an environment variable, a file or a log. A scan of the 19 records found neither the password nor the ID token.
- **Sign-in:** at 22:48:52Z through the Portal web client, with USER_SRP_AUTH. The pool has no Lambda trigger, so signing in wrote nothing on the Portal side.
- **Deletion:** at 22:49:15Z, the registry row and then the Cognito user. Read back: `UserNotFoundException`, and no registry row for its sub or its username. The registry holds 2 rows, as before.
- **What stays:**
  - The 4 audit entries the checks made under the account (`create_workflow` and `delete_workflow` for each workflow).
  - Three alerts. The rule `dda-portal-cognito-admin-activity` fires on any pool change made outside the User Manager, and it fired 3 times in 22:45–22:50Z, once each for `AdminCreateUser`, `AdminSetUserPassword` and `AdminDeleteUser` (CloudWatch `TriggeredRules` and `Invocations` 3, no failed invocation). Its topic `dda-portal-cognito-admin-alerts` has no subscription, so no message reached anyone. The rule's 3 triggers in 22:40–22:45Z are not from this run.

**Readings:**

- **Palette:** `GET /workflows/node-catalog` lists `layout_check` ("Layout Check") under post-processing with four parameters, mapped to the executor binding `layout_check` on every architecture:
  - `expected_regions`: string, required, multiline;
  - `min_iou`: 0.7, range 0.01–1;
  - `min_confidence`: 0.5, range 0–1;
  - `min_outline_overlap`: 0.1, range 0–0.5.

  18.2 said "three parameters" because it predates O19, which added `min_outline_overlap`; its text is corrected in the same commit as this section. No browser was used. The served bundle carries the inline V14/W4 checks (see the readings above).
- **V14/W4 findings on a saved draft:** the workflow `folder_source → bedrock_inference → layout_check → mqtt_publish` was saved with a malformed `expected_regions` (`{"part_a": [[0.1, 0.1], [1.4, 0.1]]}`). `POST /workflows` gave 201, and `POST /workflows/{id}/validate` gave 200 with `passed: false` and two findings:
  - error `V14_LAYOUT_CONFIG_INVALID`: "Node 'n3': parameter 'expected_regions': Region 'part_a': point 2 x coordinate must be between 0 and 1.";
  - warning `W4_LAYOUT_NO_DETECTOR`.

  `bedrock_inference` supplies the inference input because the demo account has no registered model, so W4 is expected for this graph.
- **Refusal, the first half of Requirement 10.2(d):** the same graph with a valid `expected_regions` validated with `passed: true` and only the W4 warning. `POST /workflows/{id}/package` for all six architectures in one request gave **409 `LAYOUT_CHECK_UNSUPPORTED_ARCH`**, with one finding per architecture. Each finding names the node type and the architecture, for example: "Architecture 'arm64_jp5' has no LocalServer version known to support layout_check nodes, so node(s) n3 cannot be packaged for it. Architectures with a supporting LocalServer version: none". Nothing was registered: there is no `dda.workflow.<id>` component version and no object under `workflows/components/<id>/`.
- **Clean-up (D3):** both workflows were deleted (200) and read back 404. Their version items and documents are gone. A final listing found no `cac-182-check-*` workflow among the use case's 6.
- **A Seg workflow for `arm64_jp5` still packages (201): not run**, by the owner's decision. The demo account has no registered model, so this stays open until group 20's model is registered. Reading (i) shows that the deployed Seg floor still covers `arm64_jp5`.
- **Its deployment to `mic-730ai` is refused with 409 `INCOMPATIBLE_LOCAL_SERVER`: not sent** (D2; the device is shared and gate 0.15 is open). Open.
- **The Results tab of an existing capture set renders unchanged:** no capture set exists in the demo account (its inference-results bucket holds only `workflow-tuning/`), so nothing can render. `ResultsTab.tsx`, `ResultsViewer.tsx`, `services/api.ts` and `captures.py` are unchanged between the deployed `d1d94f72` and `16f3e8ab`.
- **An earlier run at 21:22Z,** by the owner's script from before the switch to method A, reached the Portal before the deploy. The catalog had no `layout_check`, and both validations answered `UNKNOWN_NODE_TYPE`. Its two workflows were deleted and leave nothing behind. Its records are kept apart in `state-18-2/portal-checks-run1-predeploy/` and are not post-deploy evidence.

### Notice

The tasks ask that four parties be told the demo Portal is from now on deployed from `main` at or after `16f3e8ab`: the rfdetr-seg-support session, the `main` owners, and the owners of the two separate workflows (the worker fix, PR #172, and the time-limit change, PR #173). The notice was handed to the parent session to relay, with this step's completion message.

### Stack outputs after the deploy

No output value of any stack changed. Every output of every stack, before and after, is in `state-18-2/snapshot-before/stacks.json` and `state-18-2/snapshot-after/stacks.json`. The outputs later tasks use:

- ComputeStack:
  - `ApiUrl` `https://orglxj6a3h.execute-api.us-west-2.amazonaws.com/v1/`;
  - `RfDetrSegEnabled` `true`;
  - `SageMakerEventBridgeStatus` "SageMaker EventBridge integration enabled successfully".
- FrontendStack: `DistributionDomainName` `d23jpvi9ax40sj.cloudfront.net`.
- TestRunnerStack: `TestSandboxRepositoryUri`, the `dda-workflow-test-sandbox` repository (18.3).
- BuildFleetStack:
  - `BuildJobsTableName` `dda-portal-build-jobs` and `BuildLogGroupName` `/dda/portal-builds` (19.1);
  - `BuildNatGatewayId`, unchanged, so the NAT gateway stays.
- TelemetryStack: `TelemetryDataPlaneGrant` `absent`.
- AuthStack, AssistantStack and McpStack: the user pool, its web client and the assistant and MCP endpoints are unchanged.

### Undo

There is no one-command rollback. The 'before' snapshot (`state-18-2/snapshot-before/`; the templates and resource lists are under `/home/ubuntu/dda-tmp/car-assembly-live-18-19/snapshot-before/`) is the basis for change sets that would restore the previous templates, and the old asset zips are still in the bootstrap bucket. That needs its own go.

## Sandbox image

Task 18.3: the cloud test sandbox image is built from `<DEPLOY_COMMIT>` and pushed to the demo account. As in "Portal deploy #1", a relative evidence path is in the run directory, and `live-log.md` lists every command.

### Result

- **Repository:** `326334468650.dkr.ecr.us-west-2.amazonaws.com/dda-workflow-test-sandbox`, the repository of the demo account's test-runner stack (326334468650, us-west-2).
- **Digest** (`<OWNER: image digest>`): `sha256:0a8177eaa723ebb2df3e141c56e03341737c6287746d2b7a0acab1400ad10924`. Its local image id is `sha256:4319a8415d7896d7bde5e7e3efe952b2aa04df9e8016ca521fe251d6db9b0a03`.
- **Tags:** `main-16f3e8ab`, pushed at 2026-11-27 23:21:56Z, and `latest`, set by the server-side retag at 23:22:00Z.
- **Source commit:** `16f3e8ab391a3d184530c8ae9fb01057b6fe6f04` (`<DEPLOY_COMMIT>`, 18.1), in the detached worktree `.worktrees/car-assembly-check-sandbox-16f3e8ab`. Its `git status --porcelain` was empty before and after the build.
- **Date:** 2026-11-27. Built 23:11:13–23:11:17Z, pushed and retagged 23:21:47–23:22:03Z.
- **The tag the Portal pulls:** `latest`. At `16f3e8ab`, neither `cdk.json` nor the deploy scripts set `testSandboxImageTag`, and the code default is `latest` (`test-runner-stack.ts:75`, `node-designer-stack.ts:1177`). Both deployed task definitions pull `…/dda-workflow-test-sandbox:latest` on X86_64: `EdgeCVPortalTestRunnerStackTestSandboxTaskDefinition44315046:2` (workflow test runs) and `EdgeCVPortalNodeDesignerStackSimulatorTaskDefinitionFAE45D8A:1` (plugin simulations). No CDK deploy was needed.

### Inputs at `16f3e8ab`, re-read

- **`test-sandbox/Dockerfile`:** `COPY … workflow_core` at `:218`, `COPY … harness` at `:221`, `ENV PYTHONPATH=/opt/harness` at `:223` and `CMD ["/opt/dda/harness-venv/bin/python", "-m", "harness"]` at `:228`. These are the same lines as at `268dc5f5` and `e7547824`.
- **`harness/bindings.py`:** `:285-288` define `LAYOUT_CHECK_BINDING = "layout_check"` and add it to `SCENE_ANALYTICS_BINDINGS`.
- **`test-sandbox/README.md`:** "Build and push" is at `:186-253` and "Build gotchas" at `:255`.
- **What changed since the previous image's source `e7547824`:** the image inputs differ only in five `workflow_core` files and in `harness/bindings.py`:
  - `analytics/__init__.py`;
  - `analytics/layout.py`, which is new;
  - `catalog/nodes.py`;
  - `validator/__init__.py`;
  - `validator/checks.py`.

  Two other changed files are under `test-sandbox/tests/`, which the Dockerfile does not copy.
- **Staged, git-ignored:** the DDA plugin set (README "Staging the DDA plugins"), 58 files copied from the main checkout. Their sha256 equals the set the previous image was built with. `dda_triton_resources/` was used as committed.

### Build

- **Command,** from `edge-cv-portal/` of the build worktree (the task's command, plus `--progress=plain` for the log): `docker build --progress=plain --platform linux/amd64 -f test-sandbox/Dockerfile -t 326334468650.dkr.ecr.us-west-2.amazonaws.com/dda-workflow-test-sandbox:main-16f3e8ab .` -> rc 0.
- **Build steps:** steps 1–17 of 20 came from the local cache of the `e7547824` build. The two `COPY` steps for `workflow_core` and `harness` were built, and nothing was pulled.
- **Layers:** 18 of the 20 layers equal those of the previous image. Layer 18, `workflow_core`, is 657 kB, and layer 19, `harness`, is 172 kB.
- **Image:** linux/amd64, 7,678,708,940 bytes, `Cmd ["/opt/dda/harness-venv/bin/python","-m","harness"]`.
- **Deviation, the build host:** the task names a native x86_64 host. This build ran on the run's arm64 host under qemu, as the owner decided (plan D4 (a)). The previous image, which passed a Portal test run on Fargate, was built the same way.
- **Deviation, no prune:** no `docker system prune` ran. It would have removed other sessions' images and cache, and 1.8 TB was free.

### Checks before pushing

Each check ran as `docker run --rm --platform linux/amd64 --pull=never --network none … main-16f3e8ab`, and all exited 0:

| Check | Output |
|---|---|
| README step 2: `--entrypoint python3 … -c "import sklearn; print('sklearn', sklearn.__version__)"` | `sklearn 1.3.2` |
| README step 2: `--entrypoint /opt/dda/harness-venv/bin/python … -c "import sys, PIL; print('harness', sys.version.split()[0], 'Pillow', PIL.__version__)"` | `harness 3.11.18 Pillow 13.0.0` |
| The task's check, through the interpreter the `CMD` uses: `--entrypoint /opt/dda/harness-venv/bin/python … -c "from workflow_core.analytics import layout; from harness import bindings; assert 'layout_check' in bindings.SCENE_ANALYTICS_BINDINGS; print('layout_check ok')"` | `layout_check ok` |

### Push and retag

These ran on the owner's go, relayed by the parent session.

- **Right before the push:** `describe-images` showed one image, `sha256:3813e4ebdb57f890db64857348d355242febe1e3fc485b03e6c3710a64985d0d`, tagged `latest` and `main-e7547824`. That image was built from `e7547824` and pushed 02:18:02Z. So `main-16f3e8ab` did not exist, and `latest` was on `3813e4eb…`. Either finding the other way would have stopped the step. No test-runner execution and no sandbox task was running.
- **Login:** the ECR login token was kept in a temporary docker client config, which was logged out and deleted after the push. The shared docker client configs were not changed.
- **Push:** `docker push …:main-16f3e8ab` uploaded 2 layers, and the other 15 distinct layers already existed. The digest is `sha256:0a8177ea…`.
- **Read-back:** `batch-get-image` returned a single-platform `application/vnd.docker.distribution.manifest.v2+json` manifest. The sha256 of its bytes equals the digest, and its config is the local image id.
- **Retag:** `aws ecr put-image --image-tag latest --image-manifest file://…/manifest.json --image-digest sha256:0a8177ea…` (the README's server-side retag).
- **Verification:** `aws ecr describe-images --image-ids imageTag=latest` returns `sha256:0a8177eaa723ebb2df3e141c56e03341737c6287746d2b7a0acab1400ad10924`, tags `latest` and `main-16f3e8ab`. The previous image `3813e4eb…` keeps only the tag `main-e7547824`.

### Scan on push

The registry's scanning configuration is `BASIC` with no rules, and the repository has `scanOnPush: true`.

| Image | Scan status | Completed | CRITICAL | HIGH | MEDIUM | LOW | UNDEFINED |
|---|---|---|---|---|---|---|---|
| `0a8177ea…` (new, `latest`) | `COMPLETE` | 2026-11-27 23:23:08Z | 57 | 460 | 362 | 52 | 24 |
| `3813e4eb…` (previous) | `COMPLETE` | 2026-11-27 02:22:14Z | 57 | 452 | 318 | 36 | 24 |

All 887 findings of the previous image are in the new list. The 68 extra findings are on OS packages that come from the 18 unchanged layers:
- `binutils`, `libbinutils`, `libctf0` and `libctf-nobfd0` `2.38-4ubuntu2.12`, 16 findings each;
- `libtiff5` and `tiff` `4.3.0-6ubuntu0.13`, 2 findings each.

The two new layers hold only Python sources. The extra findings therefore come from the scanner's newer vulnerability data, not from this change. The findings are recorded and were not acted on (`state-18-3/scan/compare.txt`).

### Effect and undo

- **Effect:** every workflow test run and plugin simulation started after 23:22:00Z pulls this image. Its harness keeps `layout_check` bindings instead of dropping them, as the third check above shows. Whether a cloud test run produces the `layout` section is read in 20.3, which comes only after this task.
- **Undo** (not run; needs its own go): put `latest` back on the previous image through its remaining tag:
  ```bash
  M=$(aws ecr batch-get-image --profile dda-usw2 --region us-west-2 --repository-name dda-workflow-test-sandbox --image-ids imageTag=main-e7547824 --query 'images[0].imageManifest' --output text)
  aws ecr put-image --profile dda-usw2 --region us-west-2 --repository-name dda-workflow-test-sandbox --image-tag latest --image-manifest "$M" --image-digest sha256:3813e4ebdb57f890db64857348d355242febe1e3fc485b03e6c3710a64985d0d
  ```
- **Coordination:** another session has local, unpushed sandbox images built from a tree that predates PR #174. The owner will ask that session to rebuild from `main` at or after `16f3e8ab` before it moves `latest`. An image without PR #174 would drop the `layout_check` binding again.

## Build

Task 19.1: the demo Portal's Build Fleet builds `aws.edgeml.dda.LocalServer.arm64JP5` from `<DEPLOY_COMMIT>`, and its version is read from the job. As in the sections above, a relative evidence path is in the run directory, and `live-log.md` lists every command. The task was followed as written: the spec-review NIT fixes in `a6b211e2` do not change 19.1.

### Result

- **`<DEMO_JP5_VERSION>`:** `1.0.4`, that is `aws.edgeml.dda.LocalServer.arm64JP5 1.0.4` in account 326334468650, us-west-2. It is the job's `result.published_version`, read in the job detail (`GET /builds/45e87f6a-…`, 2026-11-28 00:10:43Z) and in the re-read `dda-portal-build-jobs` item (00:11:19Z). Nobody chose it: the Fleet published the highest version plus one patch (`Publishing version: 1.0.4`, over `1.0.3`).
- **Fleet job:** `45e87f6a-7110-4406-afef-b74c2f26f0a8` (request `aa7b9a40-16e6-4555-b638-3d7321dd207a`), JP5, terminal status `succeeded`.
- **Resolved commit:** `16f3e8ab391a3d184530c8ae9fb01057b6fe6f04`, equal to `<DEPLOY_COMMIT>`. It was read from the job's log stream, because the job detail's Resolved commit is empty (see "After the job").
- **Requester:** `tmp-cac-191-build-20261127T235814Z`, a temporary PortalAdmin (sub `08a11330-50f1-70e8-06e3-df3c1338cece`), created for the request and deleted after the job.
- **Times:** submitted 2026-11-27 23:58:35Z, started 23:58:36Z, ended 2026-11-28 00:09:59Z.
- **Published artifacts:**
  - the component version, created 00:09:56Z, `DEPLOYABLE`, platform linux/aarch64;
  - `326334468650.dkr.ecr.us-west-2.amazonaws.com/dda/flask-app:arm64JP5-1.0.4` (`sha256:67498dc7bfc28d0b2636ff90dca9756455865f8715b135a95b0d19452cd3de8c`, pushed 00:09:46Z);
  - `326334468650.dkr.ecr.us-west-2.amazonaws.com/dda/react-webapp:arm64JP5-1.0.4` (`sha256:ba1cca43e6d4d77e0bef54d90f8bace3f628c04ee97915396246ca7d7f2e897e`, pushed 00:09:51Z);
  - the scripts artifact `s3://dda-component-us-west-2-326334468650/aws.edgeml.dda.LocalServer.arm64JP5/1.0.4/aws.edgeml.dda.LocalServer.arm64JP5-aarch64.zip`.

### Before the request

The state was read at 23:36–23:42Z and again at 23:57:25–23:57:55Z (`state-19-1/precheck-before-request/summary.txt`). The build-jobs table was read once more at 23:58:33Z, three seconds before the request (`state-19-1/build/build-jobs-before-request.json`).

- **The JP5 items of `dda-portal-build-jobs`** (read-only `aws dynamodb scan --table-name dda-portal-build-jobs --profile dda-usw2 --region us-west-2`; 13 items in all):

  | `build_job_id` | `status` | `requested_by_username` | `config_snapshot.source_ref` | `result.published_version` | Ended |
  |---|---|---|---|---|---|
  | `78e19e25-d96c-49c3-849d-e0518ea8d7fb` | succeeded | `admin` | none (the default branch) | `1.0.0` | 2026-11-15 21:06:17Z |
  | `e51c6f13-ed50-4cb0-8474-3f475a8c1a99` | succeeded | `kiro-temp-zone3-buildjp5` | `b0fbc53e3534725f32a8d391430dabf0823a05c2` | `1.0.1` | 2026-11-16 02:55:15Z |
  | `2ab20b2b-6ac3-497d-8c5f-24ce5d4e6cdd` | failed | `kiro-temp-zone3-fubuild` | `ab1f574d74f63e0a4bd5e4365467a7c6841fd83e` | none | 2026-11-22 04:47:37Z |
  | `37569b67-decd-425b-80af-634cc5862dd1` | succeeded | `kiro-temp-rfdetr-seg-g2-demo` | `feature/rfdetr-seg-support` | `1.0.2` | 2026-11-24 05:02:18Z |
  | `02414266-05ca-4a09-8b50-65cb567cd486` | succeeded | `kiro-temp-z3resume-jp5` | `268dc5f593b146c79131ab55e6b42022ad14efd4` | `1.0.3` | 2026-11-25 20:49:47Z |

  No JP5 item was `queued`, `provisioning`, `building` or `publishing`. No job of another target was running, on the dedicated server or elsewhere. All five ran dedicated on `srv-a4eb137f-…`.
- **The lineage:** `aws greengrassv2 list-component-versions --arn arn:aws:greengrass:us-west-2:326334468650:components:aws.edgeml.dda.LocalServer.arm64JP5 --region us-west-2` gave `1.0.3`, `1.0.2`, `1.0.1`, `1.0.0`, unchanged since 18.1.
- **No Portal deploy running:**
  - no stack was in a `*_IN_PROGRESS` status, apart from the 22 old `REVIEW_IN_PROGRESS` nested stacks;
  - the 12 top-level stacks were `*_COMPLETE`, none updated after the 18.2 deploy (the newest at 21:50:13Z) and none with a change set;
  - none of the 105 functions was modified after 21:51:16Z;
  - no deploy or build process ran on this host.

  The parent session confirmed for its runs. The data-training run's training launches do not conflict with the build.
- **The build server:** `srv-a4eb137f-3a13-4196-9ad0-991be921d9e1` (`jp5/6 build`, Ubuntu 22.04, arm64, m6g.4xlarge) was `running` with no `running_build_job_id`. Its instance `i-0758e9dd583c81d90` was `running`, with no SSM command pending or in progress.

### The request

- **Owner decisions:**
  - D5 (a): the dedicated server `jp5/6 build`, which every earlier JP5 job of this lineage used;
  - D6 (a): one temporary PortalAdmin (method A, as in "Portal deploy #1").
- **Deviation, the API instead of the Build page:** the request is the call the Build page makes. It was sent once through the Portal API, signed in as the temporary PortalAdmin through the web client (USER_SRP_AUTH): `POST /builds` with `{"targets": ["JP5"], "execution_mode": "dedicated", "server_id": "srv-a4eb137f-3a13-4196-9ad0-991be921d9e1", "repository": "https://github.com/awslabs/DefectDetectionApplication", "source_ref": "16f3e8ab391a3d184530c8ae9fb01057b6fe6f04"}` returned 201 at 23:58:36Z. The ref is the 40-character SHA, not a branch name.
- **The job as created:** `queued`, `required_arch` arm64, `config_snapshot.repository` and `config_snapshot.source_ref` as sent, `max_runtime_hours` 8.
- **The temporary user:**
  - Created at 23:58:19Z: `AdminCreateUser` with no email sent and `custom:role=PortalAdmin`. Its password was generated inside the process and never written anywhere. Its global registry row was added.
  - Deleted at 00:10:59Z with its registry row. The read-back gave `UserNotFoundException` and 0 rows.
  - Kept: one audit entry under it (`build_requested`), and the Cognito admin-activity alerts, which went to a topic with no subscribers.

### The job

- **Dispatch:** at 23:58:36Z the dispatcher sent SSM command `eaf0d27f-0a29-45b1-b64c-b304373d0ffa` (`AWS-RunShellScript`) to `i-0758e9dd583c81d90`. Its final status is `Success`, with 0 errors. The log is in `/dda/portal-builds`, stream `eaf0d27f-0a29-45b1-b64c-b304373d0ffa/i-0758e9dd583c81d90/aws-runShellScript/stdout`.
- **Source:** the log shows, in order:
  - the build lock;
  - the preflight (865 GB free);
  - `Syncing source to ref '16f3e8ab391a3d184530c8ae9fb01057b6fe6f04'...`;
  - `HEAD is now at 16f3e8ab Merge pull request #174 from awslabs/feature/car-assembly-check` and `✓ Source synced to 16f3e8ab (16f3e8ab391a3d184530c8ae9fb01057b6fe6f04)`;
  - the pre-build prune, which removed only the workspace `custom-build/` (144K);
  - `Starting portal-build.sh aarch64 5 (target JP5, …)`.
- **Status:** `queued`, then `building` (23:58:36Z), then `publishing` (seen at the 00:09:42Z poll), then `succeeded` (00:09:59Z).
- **Publish:** the artifacts were 5.8G, so the Fleet took the ECR + S3 path. The log shows, in order:
  - `Publishing version: 1.0.4` at 00:09:39Z;
  - the two image pushes;
  - the scripts zip;
  - `Creating component version via API...`, answered with `"componentVersion": "1.0.4"`;
  - `PORTAL_BUILD_RESULT {"component_name":"aws.edgeml.dda.LocalServer.arm64JP5","published_version":"1.0.4",…}`.

### After the job

- **The job detail** (`GET /builds/45e87f6a-…` at 00:10:43Z): `succeeded`, `result.published_version` `1.0.4`, `result.pushed_image_refs` the two images, no error, all terminal effects done.
- **Deviation, the resolved commit:** the job detail has no `source_commit`, so its **Resolved commit** shows `-`. The agent did emit it: its `building` event at 23:58:46Z carries `"source_commit":"16f3e8ab391a3d184530c8ae9fb01057b6fe6f04"` (`git rev-parse HEAD` after the sync).
  - **Why it is missing:** the deployed `build_events.apply_phase_event` (`16f3e8ab`, L340–L400) treats that event as a no-op for a dedicated job, which the dispatcher has already moved to `building`. It returns before it persists `source_commit`, so no dedicated job of this Portal records the commit. None of the five earlier JP5 items has it either.
  - **Where it was read instead:** the log stream, as the plan provided. The commit equals `<DEPLOY_COMMIT>`, so the published version is not a stray.
  - **Status of the defect:** it is in the Portal's build code, outside this spec. It is reported here and not fixed.
- **The JP5 items read again** (00:11:19Z, `state-19-1/precheck-after-job/summary.txt`): the five above, unchanged, plus `45e87f6a-7110-4406-afef-b74c2f26f0a8`: succeeded, requester `tmp-cac-191-build-20261127T235814Z`, ref `16f3e8ab391a3d184530c8ae9fb01057b6fe6f04`, version `1.0.4`, ended 2026-11-28 00:09:59Z. None is running.
- **The lineage:** `list-component-versions` gives `1.0.4`, `1.0.3`, `1.0.2`, `1.0.1`, `1.0.0`, so `1.0.4` is listed. It is also the highest version at this read. That is recorded but is not a check, because the lineage is shared. No higher version was seen.
- **The component:** `describe-component` of `…:versions:1.0.4` shows it created 2026-11-28 00:09:56Z, `DEPLOYABLE`, platform linux/aarch64.

### Effect and undo

- **Effect:**
  - `1.0.4` is now the highest version of the shared `arm64JP5` lineage, so **Update to latest** on any `arm64JP5` device, `mic-730ai` included, installs it. The owner was asked to tell the zone3 session.
  - No device, deployment, floor, stack or function changed.
  - On the shared build server, the checkout moved from `268dc5f5` to `16f3e8ab` (detached), and its workspace was pruned, as every Fleet build does.
- **Next:**
  - 19.3 sets both floor entries of the demo deployment to `{"arm64_jp5": "1.0.4"}`.
  - 19.4 pins `mic-730ai` to `1.0.4`, behind gate 0.15.
- **Undo** (not run; each step needs its own go):
  1. `aws greengrassv2 delete-component --arn arn:aws:greengrass:us-west-2:326334468650:components:aws.edgeml.dda.LocalServer.arm64JP5:versions:1.0.4`, which is possible only while no deployment names the version.
  2. Then the two ECR tags (`aws ecr batch-delete-image`) and the S3 object.

## Portal deploy #2

Task 19.3: the demo deployment's two floor entries and deploy #2. It was followed as corrected by spec-review NIT 2 in `a6b211e2`, which adds the `SageMakerEventBridgeIntegration` `Timestamp` to the expected `cdk diff` entries. 19.3 names no section for its record, so this one follows "Portal deploy #1". As in the sections above, a relative evidence path is in the run directory, and `live-log.md` lists every command.

### Floor entries

- **Before:** both parameters were `ParameterNotFound` at 2026-11-28 00:26:35Z. 19.1's build had ended (job `45e87f6a-…`, `succeeded` at 00:09:59Z), and none of the 14 build jobs was running (`state-19-3/precheck-before-write/summary.txt`, 00:37:28–00:38:07Z).
- **Credentials:** `dda-usw2` (`Admin/ryvan-Isengard`, 326334468650). The plan called that profile read-only; the owner authorized it for these two writes (plan decision D7).
- **Writes** (`state-19-3/ssm-write/write.log`), without `--overwrite`:
  - 00:38:18Z `aws ssm put-parameter --name /dda-portal/layout-check-min-local-server-versions --type String --value '{"arm64_jp5": "1.0.4"}' --region us-west-2 --profile dda-usw2` → Version 1, Standard tier;
  - 00:38:19Z the same for `/dda-portal/rfdetr-seg-min-local-server-versions` → Version 1, Standard tier.
- **Read back:** `aws ssm get-parameter --name <each> --region us-west-2 --query Parameter.Value --output text --profile dda-usw2` printed `{"arm64_jp5": "1.0.4"}` for both (00:38:21Z and 00:38:23Z).
- `1.0.4` is 19.1's `<DEMO_JP5_VERSION>`. No `compute-stack.ts` edit was made, and nothing was written in the lab account, whose Portal keeps the defaults (18.4).
- **What the Seg value changes:** the map now names only `arm64_jp5`, so the demo Portal refuses Seg packaging for `arm64_jp6`, `x86_64` and `x86_64_nvidia`, which the committed literal allowed. The demo account has LocalServer lineages only for `arm64JP5` and `arm64JP7` (`list-components`, 00:32:10Z), so no demo device is affected. `arm64_jp7` and `arm64_cpu` were not in the literal either.

### Deploy tree

- **Commit:** `f9e1a7f9073e1a5c2e066b28f053c29e8010a362`, `origin/main` as fetched at 02:44:48Z (`git ls-remote` agrees). It is the merge of PR #176, the training-validator fix: `training.py` reads the whole first manifest line at training launch. The parent session named it as the tree for deploy #2.
- It contains `<DEPLOY_COMMIT>` `16f3e8ab` and, through it, `c066b4c8` and the separately deployed `e7547824` (PR #172) and `d1d94f72` (PR #173). `16f3e8ab..f9e1a7f9` changes two files: `edge-cv-portal/backend/functions/training.py` and its test.
- **Worktree:** `/home/ubuntu/github/jp5/main/.worktrees/car-assembly-check-deploy-f9e1a7f9`, detached and clean before and after every step.
- **Seg literal:** filled in the tree (`compute-stack.ts:868-873`: `arm64_jp5` `1.0.62`, `arm64_jp6` `1.0.85`, `x86_64` and `x86_64_nvidia` `1.0.56`). With the SSM value set, it is no longer what the deploy uses.
- **Later:** `origin/main` moved to `50bfe898` (PR #175), which changes only test-sandbox files, tests and `CHANGELOG.md`. The owner kept deploy #2 at `f9e1a7f9`, so no redeploy followed.

### Pre-deploy checks

`state-19-3/precheck-before-deploy/summary.txt`, read 03:02:12–03:02:51Z, right before the deploy:

- Only the 22 known October `REVIEW_IN_PROGRESS` nested stacks were in progress.
- The 12 top-level stacks were `*_COMPLETE`. None had been updated since the 18.2 deploy, and none had a change set.
- None of the 105 functions had been modified since the 18.2 deploy.
- None of the 14 build jobs was running.
- Both parameters held `{"arm64_jp5": "1.0.4"}`, and `LAYOUT_CHECK_FLOOR` and `RFDETR_SEG_FLOOR` were unset.
- No deploy or build process ran on this host. The parent session confirmed that none of its runs was deploying and that no training launch was in progress.
- The deploy context, resolved at 03:02:50Z with the tree's own helpers, was the same as for deploy #1: `-c cloudFrontDomain=d23jpvi9ax40sj.cloudfront.net -c portalRegistryEnforced=false -c buildFleetNatGateway=true -c sharedAuthorizerId=ckc9gq`, with no permissions boundary and Step 6 trusted accounts `326334468650` from SSM.

**Region pre-check** (Requirements 9.3 and 9.6), in the deploying shell at 03:03:17–03:03:30Z (`state-19-3/deploy/steps.log`): `echo $AWS_REGION` printed `us-west-2`, and `CDK_DEFAULT_REGION` was unset, so `bin/app.ts` reads the parameters in `us-west-2`. `aws ssm get-parameter --name <each> --region us-west-2 --query Parameter.Value --output text --profile dda-usw2` printed `{"arm64_jp5": "1.0.4"}` for both, and so did the read `bin/app.ts` makes in that shell.

### Diff and classification

`npx cdk diff --all --no-change-set --profile dda-usw2-proc -c cloudFrontDomain=d23jpvi9ax40sj.cloudfront.net -c portalRegistryEnforced=false -c buildFleetNatGateway=true -c sharedAuthorizerId=ckc9gq`, run 02:47:52–02:49:06Z from the deploy tree. It created no change set. Full classification: `19.3-cdk-diff.classified.md`.

- **Counts:** 10 stacks with differences and 78 entries. Auth, Storage, Frontend and 7 of the 8 nested stacks had none.
- **Expected by 19.3, and found:**
  - the two environment values on exactly `DeploymentsHandler` and `WorkflowPackagingHandler`: the Seg floor from the committed literal to `{"arm64_jp5":"1.0.4"}`, and the Layout floor from `{}` to `{"arm64_jp5":"1.0.4"}`;
  - the `SageMakerEventBridgeIntegration` `Timestamp`;
  - what the newer `main` commit changes: a new code asset on the 69 functions built from `backend/functions`, which changes only `training.py`, file for file; the WorkflowDebug and Telemetry ingest versions and aliases and the ApiGateway nested stack's `TemplateURL`, which follow from it; and `MCP_BUILD_SHA` from `16f3e8ab391a` to `f9e1a7f9073e`.
- **Outside the list, through on the owner's go:** O1, `QuickSetupBundle`, whose asset hash follows the tree path while its 5 files are identical; and O2, the `TelemetryDataPlaneGrant` output description. Both also went through deploy #1.
- **Cross-checks:** a leaf-by-leaf comparison of every synthesized template with the deployed one found nothing else. Exactly the two handlers carry either floor variable, in the synth and in `deploy-frontend.sh` Step 6's synth. No layer, IAM statement, route or Build Fleet NAT resource changes, and no image is built.
- **Earlier diff:** on `16f3e8ab`, at 00:44–00:46Z, the same diff showed only the floors and the `Timestamp` (`19.3-cdk-diff.16f3e8ab.classified.md`).

### Deploy

`scripts/19-3-run.sh`, detached from the terminal with stdin from `/dev/null` (`state-19-3/run.log`), on the owner's go relayed by the parent session:

1. A snapshot of the deployed state (03:01:00–03:02:12Z), then the pre-check above.
2. `scripts/19-3-deploy.sh`: the region pre-check, then `./deploy-infrastructure.sh`, 03:03:30–03:20:04Z → rc 0. The script passed the context it resolved and ran `npx cdk deploy --all --require-approval never --force`.
3. A read of the two handlers' floors at 03:20:20Z and 03:20:36Z: both variables were `{"arm64_jp5":"1.0.4"}` on both handlers, so the run went on.
4. The served `config.json` copied into the tree (the 18.2 plan addition), then `./deploy-frontend.sh`, 03:20:52–03:25:18Z → rc 0, including Step 6 (`cdk deploy EdgeCVPortalComputeStack`).
5. The post-deploy readings below.

Change sets, as CloudFormation executed them (`state-19-3/changesets/`). Each row gives the changes, then the resources whose own template values changed; the other changes re-read a reference to a resource updated in place.

| stack | changes |
|---|---|
| TestRunner | 3 / 1 |
| Compute | 72 / 46: 43 functions, `QuickSetupBundle`, the custom resource, the ApiGateway nested stack |
| SyntheticData | 23 / 1 |
| WorkflowDebug | 22 / 4, plus one Lambda version added and one removed |
| BuildFleet | 44 / 5, functions only |
| Telemetry | 45 / 5, plus one Lambda version added and one removed |
| NodeDesigner | 17 / 8 |
| Mcp | 12 / 1 |
| Assistant | 36 / 2 |
| Compute again (Step 6) | 1 / 1, the custom resource's `Timestamp` |
| Auth, Storage, Frontend | no changes |

Outcome:

- None of the 10 change sets above replaced a resource.
- **Not captured:** the change sets of the 8 nested stacks (ComputeStack's 7 and NodeDesigner's 1). Their read at 03:29–03:30Z came after the deploy and the post-deploy readings had finished, and it failed because the `dda-usw2` session had expired. It was not repeated after the owner logged in again (read at 04:29:53Z). The nested stacks' resource events during the deploy (`state-19-3/postcheck/summary.txt`) stand in for them: one change, `ComponentConfigurationHandler` in ComputeStack's ApiGateway nested stack, the function the diff named there, and none in the other 7.
- The custom resource returned a new physical id on each of its two runs, and CloudFormation deleted the previous one in the cleanup. The rule `sagemaker-eventbridge-enabler` stays absent.
- All 20 stacks ended `UPDATE_COMPLETE`.
- 69 functions run new code. No layer version, environment variable name or stack output value changed.
- The Build Fleet NAT gateway, EIP and routes (8 resources) keep their ids and were not updated.
- The frontend serves `assets/index-coiu2_-H.js`, built from `f9e1a7f9`, and the same `config.json` (sha256 `a7baf3d3…`).

### Post-deploy readings

`aws lambda get-function-configuration` on both Lambdas, `aws lambda list-functions`, and both parameters read again, 03:25:52–03:27:58Z (`state-19-3/postcheck/summary.txt`):

- **(i)** `WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS` is `{"arm64_jp5":"1.0.4"}` on `EdgeCVPortalComputeStack-DeploymentsHandler70E83D8-mKnssydwOEcW` and `EdgeCVPortalComputeStack-WorkflowPackagingHandler7-vWH7rI8irvFo` (LastModified 03:10:15Z and 03:10:16Z). It equals its SSM value `{"arm64_jp5": "1.0.4"}` as parsed JSON: CDK writes `JSON.stringify` of the parsed map (`compute-stack.ts:883`, `:895`), so the Lambda value has no space.
- **(ii)** `WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS` is `{"arm64_jp5":"1.0.4"}` on the same two, equal to its SSM value as parsed JSON.
- **(iii)** No other function carries either variable.
- The two handlers read the same at 04:31:07Z, right before the Portal checks.

### Portal checks

`scripts/portal_checks_19_3_temp_admin.py`, 2026-11-28 04:31:22–04:33:11Z, through the deployed API. Records: `state-19-3/portal-checks/`.

- **Portal user** (owner decision D6, method A): one temporary PortalAdmin, `tmp-cac-193-check-20261128T043141Z`.
  - It was created at 04:31:46Z with its global registry row. Its password was generated inside the process and never left it.
  - It was deleted with its registry row at 04:32:53Z, and both deletions read back absent.
  - A scan of the 17 record files finds neither the password nor the ID token.
- **The test workflow:** `cac-193-check-layout-gate` (`6ddabff9-90d0-4098-b5e5-64857cd4c7bd`) in use case `reinvent`: `folder_source → bedrock_inference → layout_check → mqtt_publish`, with a valid `expected_regions`. Validation passed with the one warning `W4_LAYOUT_NO_DETECTOR`. As in 18.2, `bedrock_inference` feeds `layout_check` because the demo account has no registered model.
- **`arm64_jp6`, an arch without an entry:** packaging is refused with 409 `LAYOUT_CHECK_UNSUPPORTED_ARCH`: "Architecture 'arm64_jp6' has no LocalServer version known to support layout_check nodes, so node(s) n3 cannot be packaged for it. Architectures with a supporting LocalServer version: arm64_jp5 >= 1.0.4". The message names the node type, the arch and the required version.
- **`arm64_jp5`:** packaging answers 201 in 3.1 s and registers `dda.workflow.6ddabff9-90d0-4098-b5e5-64857cd4c7bd` `1.0.0` (`DEPLOYABLE`). Its artifact's `manifest.json` has `minLocalServerVersion` `1.0.4` and `minLocalServerVersions.arm64_jp5` `1.0.4`: the Layout_Check floor, `<DEMO_JP5_VERSION>`. The workflow references no Seg model, so the Seg floor does not enter the package. The map's other entries are the lineage floors (`arm64_cpu` `1.1.0`, the rest `1.0.0`).
- **Removal** (owner decision D3, which the owner's go extended to the package): `DELETE /workflows/6ddabff9-…` → 200, then `GET` → 404. The Portal's delete removes the workflow's records and portal-S3 documents but not its package, so the package's parts were removed with `dda-usw2`, each identified by its exact name:
  - the component version `arn:aws:greengrass:us-west-2:326334468650:components:dda.workflow.6ddabff9-90d0-4098-b5e5-64857cd4c7bd:versions:1.0.0`;
  - in `dda-usecase-reinvent-326334468650-us-west-2`, the artifact `workflows/components/6ddabff9-…/1/1.0.0/arm64_jp5/workflow-arm64_jp5.zip` and the staged copy `workflows/staging/6ddabff9-…/1/836cc85ab9ee4e4d9e30ad4fcada6b0c/arm64_jp5/workflow-arm64_jp5.zip`.

  Read back at 04:32:13Z and again at 04:35:29–04:36:02Z (`state-19-3/portal-checks-readback.txt`): the component version does not exist and the component has no version; no object is left under either prefix or under the workflow's portal-S3 prefix; and the use case lists no `cac-193-check-*` workflow.
- **Kept:** three audit entries (`create_workflow`, `package_workflow`, `delete_workflow`), and three Cognito admin-activity alerts published to a topic with no subscribers.
- **Not sent:** a deployment of the package to `mic-730ai`. It is expected to be refused with 409 `INCOMPATIBLE_LOCAL_SERVER` while the device runs `1.0.3`, but it is a request aimed at the shared device, and owner decision D2 and gate 0.15 hold it until 19.4.
- **Found, not fixed (outside this spec):** after the 201, the packager left its staged copy under `workflows/staging/`. Its `finally` deletes the staging root after a successful registration (`workflow_packaging.py:3320`), and the handler logged no cleanup error, so the delete most likely failed per key inside `delete_objects`, whose errors the best-effort helper does not read (`:2664-2680`). 34 other objects lie under `workflows/staging/` in the use-case bucket. They were counted and not touched.

**Requirement 10.2(d)** is now recorded in both halves. With the floor at `{}`, a `layout_check` workflow was refused for every arch (18.2, "Portal deploy #1"). With the floor at `{"arm64_jp5": "1.0.4"}`, an arch without an entry is refused with the required version named, and `arm64_jp5` packages with `1.0.4` in its manifest (here).

### Effect

- From this deploy on, a Seg or `layout_check` workflow on the demo Portal packages for `arm64_jp5` only. Its deployment is refused for a device whose installed `arm64JP5` LocalServer is older than `1.0.4`, which includes `mic-730ai` until 19.4 moves it. The gate is a minimum: it approves any build at or above `1.0.4`, which is why 19.4 pins the version.
- Training launches validate a manifest by its whole first line, up to 16 MiB (PR #176).
- Every later scripted deploy of the demo Portal from a tree that contains `16f3e8ab` keeps both floors, because they come from SSM.
- The two entries are the candidates. Group 21 confirms them, or they are raised to a rebuilt version if the build proves unusable. They are never lowered, and never moved for another actor's build.

### Undo

Not run; each step needs its own go. Deleting the two parameters (`aws ssm delete-parameter --name <each> --region us-west-2 --profile dda-usw2`) and redeploying restores the defaults: `{}` for Layout and the committed literal for Seg. There is no one-command rollback of the deploy itself. The 'before' snapshot (`state-19-3/snapshot-before/`; the full templates are under `/home/ubuntu/dda-tmp/car-assembly-live-18-19/19-3/snapshot-before/`) is the basis for change sets that would restore the previous templates.

## Dataset

The records of tasks 1.0, 1.1, 1.1b and 1.1c (owner inputs, `r1`, `r2`'s persisted record, the r3 outcome) are not written here yet; they belong to 23.1.

### Labeling on the job of record (task 1.2)

- Job of record: `labeling-485efbd9`, `car-assembly-instances-r2` (O17 (A), 0.13). Use case `reinvent` (`92e67861-8596-4497-b941-fbc394512528`), `labeling_backend = DDA`, `task_type = InstanceSegmentation`, `label_set = ["front_fender", "rear_fender", "roof"]`, images `s3://dda-usecase-reinvent-326334468650-us-west-2/assembly-photos/`, `image_count = 70`, `skipped_object_count = 0`, team `team-1cf6846c-3ad9-4cb2-9861-52785e902150`.
- Labeled by the Data_Labeler `Ryan`. The manifest's per-line `creation-date` runs from 2026-11-27 16:46:29 to 19:42:58 UTC.
- Completion, read 2026-11-27 19:55:58 UTC from the persisted job record with `aws dynamodb get-item --table-name dda-portal-labeling-jobs --key '{"job_id":{"S":"labeling-485efbd9"}}' --consistent-read --profile dda-usw2 --region us-west-2` (read-only): `status = Completed`, `submitted_count = 70` of `image_count = 70`, `completed_at` 1795808584 (2026-11-27 19:43:04 UTC), `blocked = false`.
- The run's brief named `aws sagemaker describe-labeling-job --labeling-job-name labeling-485efbd9` for this read. It returns `ValidationException: Requested resource not found` (19:53:49 UTC), because a DDA-backend labeling job is a Portal record, not a SageMaker Ground Truth job.

### Labeled manifest (task 1.3)

- Job `labeling-485efbd9`, name `car-assembly-instances-r2`, completed 2026-11-27 19:43:04 UTC.
- URI `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/labeling-485efbd9/output.manifest`, equal to the job record's `output_manifest_s3_uri`. Object (`head-object`, 19:55:26 UTC): 2,898,306 bytes, `LastModified` 2026-11-27 19:43:05 UTC, ETag `4979e36ffb88332a7d9366cff4da0964`.
- Downloaded 2026-11-27 19:56:12 UTC to `/home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-docs-car-assembly-check-data-training-2026-11-27/output.manifest`: 2,898,306 bytes, 70 lines, MD5 equal to the ETag, sha256 `b8f261c5b3755bab10b79ea8cb0119cce8470da2063364742b1a7c06d3905051`.
- Every line has `type = groundtruth/instance-segmentation`, `job-name = car-assembly-instances-r2`, `human-annotated = yes` and the class-map `{0: front_fender, 1: rear_fender, 2: roof}`. One line has no annotations: the empty tray `b236a70b`.

## Labels

### Task 3.1, first report (2026-11-27)

Inputs: the labeled manifest of 1.3 (sha256 `b8f261c5…5051`) and the Triage_File `/home/ubuntu/github/jp5/main/.agents/tasks/car-assembly-check/placement-triage.csv` (sha256 `da138d442a95427f725b64134c6b67dda3ca24552bd146a05de38374cae4bb0d`, unchanged since the re-confirmation of 0.10(a) at 05:29 UTC). Both commands ran with `python3` (3.9.5) from the worktree root.

1. `python3 datasets/assembly_triage.py --triage <triage>` (19:56:33 UTC): exit 0, nothing listed. Known_Good 37 / Fail_Set 33 / Occluded_Correct 0, the sizes of 0.10(a). Full output: `3.1-assembly_triage.txt`.
2. `python3 datasets/check_assembly_manifests.py --labeled <output.manifest> --triage <triage> --expect-lines 70` (19:56:39 UTC): **exit 1**. The shape checks pass on all 70 lines; the count rule fails on 6 images. Output, verbatim (also `3.1-check_assembly_manifests.txt`):

```
labeled: 70 lines from /home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-docs-car-assembly-check-data-training-2026-11-27/output.manifest
shape: 70 lines parsed, 0 failures; 1 lines with zero annotations
triage: Known_Good 37 / Fail_Set 33 / Occluded_Correct 0
counts: 6 failures
FAILED (6):
  line 9 (616kamr4-30c3ebf559f24521835ea7cfd2e72235-1794344242676.jpg): front_fender: 2 labeled, piece_counts says 1 [verdict=incorrect, piece_counts=front_fender=1;rear_fender=1;roof=1, confidence=high, notes="roof-top view (set A orientation): fenders SWAPPED: nose piece (yellow) in LEFT pocket, tab piece (black) in RIGHT pocket (bare pocket floor visible above the tab piece's notch at the right end); roof (blue) seated; extra blue piece partly in frame at the left image edge, outside the car outline"] -- cannot tell whether the label or the triage row is wrong
  line 10 (616kamr4-31d8bb5c7cf14c7eb892e7df2ac400d8-1794344108442.jpg): front_fender: 1 labeled, piece_counts says 2; rear_fender: 1 labeled, piece_counts says 0 [verdict=incorrect_and_missing, piece_counts=front_fender=2;rear_fender=0;roof=1, confidence=high, notes='roof-top view (set A orientation): two nose pieces (black LEFT, yellow RIGHT): a second front_fender sits in the LEFT (rear) pocket; no rear_fender present; roof (blue) seated; two front-fender (nose) pieces; no tab piece anywhere'] -- cannot tell whether the label or the triage row is wrong
  line 29 (616kamr4-9ec91b1c645c460a88740bc5a1d1b2c2-1794344249632.jpg): rear_fender: 0 labeled, piece_counts says 1 [verdict=incorrect_and_missing, piece_counts=front_fender=0;rear_fender=1;roof=1, confidence=low, notes='roof-bottom view (raw camera orientation, rotated 180 deg vs set A): hand holds a dark fender piece hovering over the LEFT (front) pocket, not seated; RIGHT (rear) pocket empty; yellow roof seated. Held piece read as the tab/rear piece from its visible notched lower corner (thumb covers the end) - if it is the nose piece instead, swap to misplaced=front_fender, missing=rear_fender. Extra blue piece partly in frame at the right image edge'] -- cannot tell whether the label or the triage row is wrong
  line 50 (anomaly_-616kamr4-075f4047ca504348a178ccf55aded7f5-1794424837637.jpg): front_fender: 0 labeled, piece_counts says 1 [verdict=incorrect, piece_counts=front_fender=1;rear_fender=1;roof=1, confidence=medium, notes='roof-bottom view (raw camera orientation, rotated 180 deg vs set A): black tab (rear) piece seated in the LEFT (front) pocket; yellow nose-shaped piece at the RIGHT pocket is lifted/displaced by a hand (not seated); yellow roof seated'] -- cannot tell whether the label or the triage row is wrong
  line 51 (anomaly_-616kamr4-20cab28fac1348729a5bef5f58af4474-1794424876904.jpg): front_fender: 1 labeled, piece_counts says 0; rear_fender: 1 labeled, piece_counts says 2 [verdict=incorrect_and_missing, piece_counts=front_fender=0;rear_fender=2;roof=1, confidence=high, notes='roof-bottom view (raw camera orientation, rotated 180 deg vs set A): two black tab (rear) pieces, one in each fender pocket (bare floor wedge at both ends); no nose piece; yellow roof seated'] -- cannot tell whether the label or the triage row is wrong
  line 53 (anomaly_-616kamr4-36361d7ec32f4e3cad8842d208a410eb-1794424949472.jpg): front_fender: 1 labeled, piece_counts says 0; rear_fender: 1 labeled, piece_counts says 2 [verdict=incorrect_and_missing, piece_counts=front_fender=0;rear_fender=2;roof=1, confidence=high, notes='roof-bottom view (raw camera orientation, rotated 180 deg vs set A): all pieces black; two tab (rear) pieces, one in each fender pocket (floor wedge at both ends); no nose piece; roof seated'] -- cannot tell whether the label or the triage row is wrong
```

Per image (counts are `front_fender;rear_fender;roof`). The script prints only its summary and the failures, so this table comes from the script's own functions, `check_assembly_manifests.shape_checks` and `assembly_triage.Triage.multiplicity_rule`, called on the same two files. `3.1-per-image.txt` adds each instance's class, box and area.

| Line | Image | Set | Verdict | `unlabeled_stray` | Expected (`piece_counts`) | Labeled | Result |
|---|---|---|---|---|---|---|---|
| 1 | `616kamr4-0c53be4b4bed49c3ace92b8ddea759db-1794343736630.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 2 | `616kamr4-1699e476b4a44b298fb1782a4587ffac-1794343882246.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 3 | `616kamr4-18c81d9f08494830b8fd8ebba2095dea-1794344309157.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 4 | `616kamr4-20b1996dc39042868e1762a1affab08b-1794343859272.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 5 | `616kamr4-232f9ab26c664baf8f021d55937257ae-1794343805701.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 6 | `616kamr4-25cd63135740418aab47b748827e664c-1794343926392.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 7 | `616kamr4-285cc0447fd048daa931356e94c48bc5-1794343992274.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 8 | `616kamr4-2fcca437b18a45059aa648456015dcaa-1794344130520.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 9 | `616kamr4-30c3ebf559f24521835ea7cfd2e72235-1794344242676.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 2;1;1 | **differs** |
| 10 | `616kamr4-31d8bb5c7cf14c7eb892e7df2ac400d8-1794344108442.jpg` | Fail_Set | incorrect_and_missing | 0 | 2;0;1 | 1;1;1 | **differs** |
| 11 | `616kamr4-34c4a8687d1b445f8bde33b2450e2b2a-1794343906116.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 12 | `616kamr4-38ed42ac2eb44d058a8781a3ab0be31e-1794344296562.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 13 | `616kamr4-3efc3ecb6b5c4d7e844625bdc174b4f9-1794343963415.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 14 | `616kamr4-3fee67ea1db041fe9576199782e0cc32-1794344387058.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 15 | `616kamr4-4d5f4076e0ec48f89ed4c2eb1aa700e5-1794344074320.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 16 | `616kamr4-4fdc5ea680d7451082b78e7d03513b34-1794344158627.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 17 | `616kamr4-519afa0b1fa44b21a7ac31648048aadf-1794343816674.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 18 | `616kamr4-5659c384f0aa46a2b0e5a770f1adc8e3-1794344031719.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 19 | `616kamr4-6194fb8a29eb4585b63a9be8dfe3b0c9-1794344148823.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 20 | `616kamr4-636e9e17a71f41458e93dff6c3048287-1794344366519.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 21 | `616kamr4-63c3bed825f24aab8db2e5de08fb7ac7-1794344264595.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 22 | `616kamr4-6bf7d19a9fb14b7baae572b389d41b61-1794344038437.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 23 | `616kamr4-717bdf83e37c4d258399837e87c5153c-1794343972284.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 24 | `616kamr4-7cb6572e49b048299acf51c346d81077-1794343797536.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 25 | `616kamr4-80a77693f47345c493cf9243f0d3d3fa-1794343866847.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 26 | `616kamr4-81011a0b2c9e41af840231e1208732f9-1794343986019.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 27 | `616kamr4-87efcbb46d794275a8f6d4e2a2bedb55-1794343889112.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 28 | `616kamr4-999d012aecd74811aa1ee7a47a9f80c0-1794343758618.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 29 | `616kamr4-9ec91b1c645c460a88740bc5a1d1b2c2-1794344249632.jpg` | Fail_Set | incorrect_and_missing | 1 | 0;1;1 | 0;0;1 | **differs** |
| 30 | `616kamr4-9f3c26a50838492991717a2e7e830e27-1794343920629.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 31 | `616kamr4-b46107f4166145fbac41507d6283fb9a-1794343931477.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 32 | `616kamr4-b911c6a164374a66ab85cdb85f6f4638-1794344334944.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 33 | `616kamr4-bda5aa7a247f41c391fb13cb6d26ffe6-1794344055410.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 34 | `616kamr4-beb72469ef83445ab7ec3ace2927d339-1794344208582.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 35 | `616kamr4-c3889f8226684c24b0551b88b3f8417d-1794344227042.jpg` | Known_Good | correct | 1 | 1;1;1 | 1;1;1 | match |
| 36 | `616kamr4-c7a6ac8b3ef1418d8ccfad95ec6ee582-1794344348148.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 37 | `616kamr4-d2a03de864e24638916f415f0ee889c6-1794344016631.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 38 | `616kamr4-dc7bf42a2918456e8292622f0db38b33-1794344196793.jpg` | Known_Good | correct | 1 | 1;1;1 | 1;1;1 | match |
| 39 | `616kamr4-dc86b0bcb91947f498acb71965f9b5ba-1794343945841.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 40 | `616kamr4-dfdedb11f5764bdf8cc5a795334bba64-1794343939927.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 41 | `616kamr4-e5a317cc871a416e8df470974d42f6f3-1794344142233.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 42 | `616kamr4-e799c43c69cf4720b7cf0281d9d76049-1794343842625.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 43 | `616kamr4-eb7b5271cdbd4ecc8b3dd5b526ea7b51-1794343782906.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 44 | `616kamr4-f24b1c45564a4b368f8c4a9d2054939a-1794344181725.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 45 | `616kamr4-f336da54fa5b47a392e23e441afa9c78-1794343828900.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 46 | `616kamr4-fad39a5a9d8e471bb73b1f83316804ab-1794344287976.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 47 | `616kamr4-fbfee8943df743f6a5f9f254fcc0515b-1794344234960.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 48 | `616kamr4-fcd4628dba324cf8a44007aa1d397c5c-1794344326441.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 49 | `616kamr4-ff787a14bd034634b35b68bedc601429-1794343675124.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 50 | `anomaly_-616kamr4-075f4047ca504348a178ccf55aded7f5-1794424837637.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 0;1;1 | **differs** |
| 51 | `anomaly_-616kamr4-20cab28fac1348729a5bef5f58af4474-1794424876904.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 1;1;1 | **differs** |
| 52 | `anomaly_-616kamr4-2794c3832efa453082e9178a4185c4b8-1794424911677.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 53 | `anomaly_-616kamr4-36361d7ec32f4e3cad8842d208a410eb-1794424949472.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 1;1;1 | **differs** |
| 54 | `anomaly_-616kamr4-40ea7a5c6f944841af93fa0ba987c8ba-1794424859738.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 0;2;1 | match |
| 55 | `anomaly_-616kamr4-4c0ffabcd9c9441cb32455bc76c9013f-1794424786445.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 56 | `anomaly_-616kamr4-4d2a0759492745d0b4ff2e5edbb56a48-1794424997340.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;0 | 1;0;0 | match |
| 57 | `anomaly_-616kamr4-5339fb6bd8f649e3bd04f1e161361bd5-1794424851460.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 58 | `anomaly_-616kamr4-69b1386b84714714a68374212da228b2-1794424801134.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 59 | `anomaly_-616kamr4-77dd8d24c24b4f82afec4aac5fd9a4e9-1794425010659.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 60 | `anomaly_-616kamr4-8c3400aefb1947909c1a85cc188923dd-1794424827095.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 0;2;1 | match |
| 61 | `anomaly_-616kamr4-ac414a009b3b4e45b4d3b285d8b5b0e8-1794424894452.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 62 | `anomaly_-616kamr4-b236a70bdf46469d85561f6fd571dedb-1794424988386.jpg` | Fail_Set | missing | 0 | 0;0;0 | 0;0;0 | match |
| 63 | `anomaly_-616kamr4-b5842e226ded428dae6a86cca41807a7-1794424936449.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 64 | `anomaly_-616kamr4-b834c7a986704b1ca72e7458a6f5da23-1794425017628.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 65 | `anomaly_-616kamr4-c0a0e7f4c02c4c34a10e809a7f9e676d-1794424941851.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 66 | `anomaly_-616kamr4-c4aca2ea676e455288a14b4c504d7c6b-1794424984683.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;1;1 | 0;1;1 | match |
| 67 | `anomaly_-616kamr4-d13d98e7dafd4bc2938566b79330bf9a-1794424867721.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 68 | `anomaly_-616kamr4-e1c5a92691f74d808ec87cd067117a31-1794424980854.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;1;1 | 0;1;1 | match |
| 69 | `anomaly_-616kamr4-ee8754ebed1a47109bd4635e0fe3c055-1794424815304.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 70 | `anomaly_-616kamr4-f118bc6f3738484ba105b05b05997a36-1794424821210.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |

All 37 Known_Good images match. The six that differ are all Fail_Set rows.

What the overlays show for the six (`3.1-flagged/line<NN>-<id>.jpg` draws the labeled masks on the colour image; `3.1-flagged/corners-*.jpg` crops the outer end of each fender pocket at full resolution). These are observations for the owner, not a decision; the script cannot tell whether the label or the row is wrong. Positions are in the Training_Orientation (roof pocket at the top). On the matching images a tab piece shows a steep notch to a ledge with bare pocket floor above it, and a nose piece a long gentle slope with no ledge (line 1 `0c53be4b`; lines 54 `40ea7a5c` and 60 `8c3400ae` for two tab pieces).

| Line | Image | Expected | Labeled | Observation |
|---|---|---|---|---|
| 9 | `30c3ebf5` | 1;1;1 | 2;1;1 | The yellow nose piece in the LEFT pocket carries two `front_fender` polygons (mask IoU 0.968). The classes follow the shapes. The stray blue piece at the left edge is not labeled, as the policy says. |
| 10 | `31d8bb5c` | 2;0;1 | 1;1;1 | The black piece in the LEFT pocket is labeled `rear_fender`. Its outline is a long slope with no ledge, like the nose pieces, which matches the row's "two nose pieces". |
| 29 | `9ec91b1c` | 0;1;1 | 0;0;1 | The dark piece held by a hand over the RIGHT pocket has no polygon. The hand rule (0.10(c)) says to outline its visible part. The row itself is `confidence = low` on that piece's class. |
| 50 | `075f4047` | 1;1;1 | 0;1;1 | The yellow nose piece lifted by a hand over the LEFT pocket has no polygon (the same hand rule). |
| 51 | `20cab28f` | 0;2;1 | 1;1;1 | The black piece in the LEFT pocket is labeled `front_fender`. Its outline is a long slope with no ledge and no bare floor above it, unlike the LEFT tab pieces of lines 54 and 60. The row says two tab pieces with a floor wedge at both ends. |
| 53 | `36361d7e` | 0;2;1 | 1;1;1 | The same as line 51: the LEFT piece, labeled `front_fender`, has the nose outline; the row says two tab pieces. |

### Task 3.1, fixes (owner rulings, 2026-11-27 and 2026-11-29)

The owner ruled on five of the six images after the first report (relayed by the parent session). Line 9 was not named in those rulings. Its fix was applied on the parent session's instruction, and the owner ratified it on 2026-11-29 at about 01:55 UTC (relayed by the parent session). None of the six goes to a new labeling round.

| Line | Image | Owner's ruling | Applied as |
|---|---|---|---|
| 9 | `30c3ebf5` | Not named in the rulings of 2026-11-27. Treated, on the parent session's instruction, as the label error the overlay shows: a duplicate `front_fender` polygon on one piece. Both training jobs (4.1) used the fix. Ratified by the owner on 2026-11-29 (option A): polygon 1 stays deleted and polygon 0 stays, and nothing else changes. | Label correction: polygon 1 deleted, with its `objects` entry. Polygon 0 is kept because it fits the piece better: IoU 0.9916 with the yellow piece segmented by colour, against 0.9662 for polygon 1. |
| 10 | `31d8bb5c` | Label error, confirmed by the owner: there are two front fenders, and the LEFT polygon's class is wrong. | Label correction: polygon 1 re-classed from `rear_fender` to `front_fender` (class_id 1 to 0). |
| 29 | `9ec91b1c` | The piece's shape is obscured, so it was left unlabeled on purpose. | Triage row: `piece_counts` from `front_fender=0;rear_fender=1;roof=1` to `front_fender=0;rear_fender=0;roof=1`. The verdict, `misplaced_pieces` and `missing_pieces` are kept; the reason is appended to `notes`. |
| 50 | `075f4047` | The part obscured by the hand was left unlabeled on purpose. | Triage row: `piece_counts` from `front_fender=1;rear_fender=1;roof=1` to `front_fender=0;rear_fender=1;roof=1`. The verdict, `misplaced_pieces` and `missing_pieces` are kept; the reason is appended to `notes`. |
| 51 | `20cab28f` | The labels are correct; this build has the front and rear fenders transposed. | Triage row, now a swapped build: `verdict` from `incorrect_and_missing` to `incorrect`, `misplaced_pieces` from `rear_fender` to `front_fender;rear_fender`, `missing_pieces` from `front_fender` to empty, `piece_counts` from `front_fender=0;rear_fender=2;roof=1` to `front_fender=1;rear_fender=1;roof=1`. The reason is appended to `notes`. |
| 53 | `36361d7e` | The same as line 51. | The same as line 51. |

Labeling policy, an owner decision of 2026-11-27: a piece whose shape is obscured by a hand is not labeled. The third hand image, `d13d98e7` (line 67), was checked against it and left unchanged. Its hand-held piece is the nose piece in the LEFT pocket, labeled `front_fender`. The fingers cover part of its upper-left slope, but the rounded nose end, the wheel and the whole top edge are visible, so its shape is not obscured and labeling it agrees with the rule (`3.1-rerun/r2-line67-d13d98e7-left.jpg`). Its polygon covers 9.44 % of the frame, the smallest of the 59 `front_fender` polygons on the 64 images that matched in the first report (9.44 to 9.98 %).

**Owner-decided deviation from the spec's re-label path.** Task 3.1 sends a flagged label back through the Portal's admin review or a re-labeling round, then downloads the manifest again. For line 10 the owner chose a recorded correction instead, since no polygon needs drawing. Line 9 was corrected the same way on the parent session's instruction, and the owner ratified that on 2026-11-29. `labeled/labeling-485efbd9/output.manifest` is left untouched. The corrected manifest is a new object, with a corrections file that lists each edit, and it is the input from 3.2 on.

- Corrected manifest: `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-corrected/output.manifest`, created 2026-11-27 21:35:37 UTC by a create-only put (`--if-none-match '*'`, `--content-md5`): 2,884,065 bytes, 70 lines, ETag `8ef28fde0885424b62ad01f9fc90728c` (equal to the MD5), sha256 `fa99f8d58e490c5a74dc150cd52992a512e25228fdbca418925f216175b18444`. Local copy: `car-assembly-instances-r2-corrected/output.manifest` in the run directory.
- Corrections file: `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-corrected/corrections.json`, created 21:35:40 UTC: 2,849 bytes, ETag `c0ce4c68fa8d37b668e6fe0817407fd1`, sha256 `ed1a8c6ca03c50728028578250dc77297ab361849676f235bd11001740444bfe`. That S3 object is unchanged and holds the 2026-11-27 text, which says line 9 was not named by the owner. The run directory's `car-assembly-instances-r2-corrected/corrections.json` adds the owner's ruling of 2026-11-29 on line 9 (3,834 bytes, sha256 `d8e1641feb5e388ac500eedf0c156ca3cfab97fb13ef66cdad7afb46c209b610`); its edits are unchanged. The uploaded bytes are kept beside it as `corrections.v1-uploaded.json` (sha256 `ed1a8c6c…4bfe`). This run did not write the revision to S3.
- Made by `tools/make_corrected_manifest.py` in the run directory, which refuses unless the source's sha256 and the expected annotations match. Lines 9 and 10 change; the other 68 lines are byte-identical to the source. `json.dumps` reproduces all 70 source lines, so the two edited lines keep the worker's format.

| Line | Image | Polygon (0-based, in the source line) | Edit |
|---|---|---|---|
| 9 | `616kamr4-30c3ebf559f24521835ea7cfd2e72235-1794344242676.jpg` | 1: `front_fender`, box 1010,1826,1498,1277, 1,467,576 px | deleted, with its `objects` entry |
| 10 | `616kamr4-31d8bb5c7cf14c7eb892e7df2ac400d8-1794344108442.jpg` | 1: box 1010,1832,1523,1254 | `rear_fender` to `front_fender` |

Triage_File edit:

- Backup `/home/ubuntu/github/jp5/main/.agents/tasks/car-assembly-check/placement-triage.v3.csv`, made with `cp -p --no-clobber` at 21:32:06 UTC. It is byte-identical to the file before the edit (sha256 `da138d44…bb0d`).
- Edited at 21:32:06 UTC by `tools/fix_triage_rows.py` in the run directory. The script refuses unless the file's sha256 and every old field value match, and it replaces the file atomically, keeping the CRLF line ends and the CSV quoting. `diff placement-triage.v3.csv placement-triage.csv` shows only file lines 50, 51, 52 and 54, the four rows (`3.1-rerun/placement-triage.v3-to-current.diff`). New sha256 `9d37141291a9c32dcebd9922a4a5dd52bf1e8e83548ceccb287aa3e2e66a6acd`, 34,148 bytes.
- Re-confirmation (0.10(a)): the reader lists nothing and prints 37 / 33 / 0. `cd edge-cv-portal/backend && /home/ubuntu/.dda-test-venv/bin/python -m pytest tests/test_datasets_assembly_triage.py -q -p no:cacheprovider -rP` gives 29 passed, and its smoke test on the real file prints Known_Good 37 / Fail_Set 33 / Occluded_Correct 0.

### Task 3.1, final report (2026-11-27 21:33:53 UTC)

Inputs: the corrected manifest (sha256 `fa99f8d5…8444`) and the corrected Triage_File (sha256 `9d371412…6acd`).

1. `python3 datasets/assembly_triage.py --triage <triage>`: exit 0, nothing listed. Known_Good 37 / Fail_Set 33 / Occluded_Correct 0 (`3.1-rerun/3.1-assembly_triage.txt`).
2. `python3 datasets/check_assembly_manifests.py --labeled <corrected manifest> --triage <triage> --expect-lines 70`: **exit 0**. Output, verbatim (`3.1-rerun/3.1-check_assembly_manifests.txt`):

```
labeled: 70 lines from /home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-docs-car-assembly-check-data-training-2026-11-27/car-assembly-instances-r2-corrected/output.manifest
shape: 70 lines parsed, 0 failures; 1 lines with zero annotations
triage: Known_Good 37 / Fail_Set 33 / Occluded_Correct 0
counts: 0 failures
OK
```

Per image, all 70 match (`3.1-rerun/3.1-per-image.txt`, made the same way as the first report's table):

| Line | Image | Set | Verdict | `unlabeled_stray` | Expected (`piece_counts`) | Labeled | Result |
|---|---|---|---|---|---|---|---|
| 1 | `616kamr4-0c53be4b4bed49c3ace92b8ddea759db-1794343736630.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 2 | `616kamr4-1699e476b4a44b298fb1782a4587ffac-1794343882246.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 3 | `616kamr4-18c81d9f08494830b8fd8ebba2095dea-1794344309157.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 4 | `616kamr4-20b1996dc39042868e1762a1affab08b-1794343859272.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 5 | `616kamr4-232f9ab26c664baf8f021d55937257ae-1794343805701.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 6 | `616kamr4-25cd63135740418aab47b748827e664c-1794343926392.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 7 | `616kamr4-285cc0447fd048daa931356e94c48bc5-1794343992274.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 8 | `616kamr4-2fcca437b18a45059aa648456015dcaa-1794344130520.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 9 | `616kamr4-30c3ebf559f24521835ea7cfd2e72235-1794344242676.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 10 | `616kamr4-31d8bb5c7cf14c7eb892e7df2ac400d8-1794344108442.jpg` | Fail_Set | incorrect_and_missing | 0 | 2;0;1 | 2;0;1 | match |
| 11 | `616kamr4-34c4a8687d1b445f8bde33b2450e2b2a-1794343906116.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 12 | `616kamr4-38ed42ac2eb44d058a8781a3ab0be31e-1794344296562.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 13 | `616kamr4-3efc3ecb6b5c4d7e844625bdc174b4f9-1794343963415.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 14 | `616kamr4-3fee67ea1db041fe9576199782e0cc32-1794344387058.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 15 | `616kamr4-4d5f4076e0ec48f89ed4c2eb1aa700e5-1794344074320.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 16 | `616kamr4-4fdc5ea680d7451082b78e7d03513b34-1794344158627.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 17 | `616kamr4-519afa0b1fa44b21a7ac31648048aadf-1794343816674.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 18 | `616kamr4-5659c384f0aa46a2b0e5a770f1adc8e3-1794344031719.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 19 | `616kamr4-6194fb8a29eb4585b63a9be8dfe3b0c9-1794344148823.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 20 | `616kamr4-636e9e17a71f41458e93dff6c3048287-1794344366519.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 21 | `616kamr4-63c3bed825f24aab8db2e5de08fb7ac7-1794344264595.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 22 | `616kamr4-6bf7d19a9fb14b7baae572b389d41b61-1794344038437.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 23 | `616kamr4-717bdf83e37c4d258399837e87c5153c-1794343972284.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 24 | `616kamr4-7cb6572e49b048299acf51c346d81077-1794343797536.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 25 | `616kamr4-80a77693f47345c493cf9243f0d3d3fa-1794343866847.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 26 | `616kamr4-81011a0b2c9e41af840231e1208732f9-1794343986019.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 27 | `616kamr4-87efcbb46d794275a8f6d4e2a2bedb55-1794343889112.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 28 | `616kamr4-999d012aecd74811aa1ee7a47a9f80c0-1794343758618.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 29 | `616kamr4-9ec91b1c645c460a88740bc5a1d1b2c2-1794344249632.jpg` | Fail_Set | incorrect_and_missing | 1 | 0;0;1 | 0;0;1 | match |
| 30 | `616kamr4-9f3c26a50838492991717a2e7e830e27-1794343920629.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 31 | `616kamr4-b46107f4166145fbac41507d6283fb9a-1794343931477.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 32 | `616kamr4-b911c6a164374a66ab85cdb85f6f4638-1794344334944.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 33 | `616kamr4-bda5aa7a247f41c391fb13cb6d26ffe6-1794344055410.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 34 | `616kamr4-beb72469ef83445ab7ec3ace2927d339-1794344208582.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 35 | `616kamr4-c3889f8226684c24b0551b88b3f8417d-1794344227042.jpg` | Known_Good | correct | 1 | 1;1;1 | 1;1;1 | match |
| 36 | `616kamr4-c7a6ac8b3ef1418d8ccfad95ec6ee582-1794344348148.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 37 | `616kamr4-d2a03de864e24638916f415f0ee889c6-1794344016631.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 38 | `616kamr4-dc7bf42a2918456e8292622f0db38b33-1794344196793.jpg` | Known_Good | correct | 1 | 1;1;1 | 1;1;1 | match |
| 39 | `616kamr4-dc86b0bcb91947f498acb71965f9b5ba-1794343945841.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 40 | `616kamr4-dfdedb11f5764bdf8cc5a795334bba64-1794343939927.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 41 | `616kamr4-e5a317cc871a416e8df470974d42f6f3-1794344142233.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 42 | `616kamr4-e799c43c69cf4720b7cf0281d9d76049-1794343842625.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 43 | `616kamr4-eb7b5271cdbd4ecc8b3dd5b526ea7b51-1794343782906.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 44 | `616kamr4-f24b1c45564a4b368f8c4a9d2054939a-1794344181725.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 45 | `616kamr4-f336da54fa5b47a392e23e441afa9c78-1794343828900.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 46 | `616kamr4-fad39a5a9d8e471bb73b1f83316804ab-1794344287976.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 47 | `616kamr4-fbfee8943df743f6a5f9f254fcc0515b-1794344234960.jpg` | Fail_Set | incorrect | 1 | 1;1;1 | 1;1;1 | match |
| 48 | `616kamr4-fcd4628dba324cf8a44007aa1d397c5c-1794344326441.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 49 | `616kamr4-ff787a14bd034634b35b68bedc601429-1794343675124.jpg` | Known_Good | correct | 0 | 1;1;1 | 1;1;1 | match |
| 50 | `anomaly_-616kamr4-075f4047ca504348a178ccf55aded7f5-1794424837637.jpg` | Fail_Set | incorrect | 0 | 0;1;1 | 0;1;1 | match |
| 51 | `anomaly_-616kamr4-20cab28fac1348729a5bef5f58af4474-1794424876904.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 52 | `anomaly_-616kamr4-2794c3832efa453082e9178a4185c4b8-1794424911677.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 53 | `anomaly_-616kamr4-36361d7ec32f4e3cad8842d208a410eb-1794424949472.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 54 | `anomaly_-616kamr4-40ea7a5c6f944841af93fa0ba987c8ba-1794424859738.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 0;2;1 | match |
| 55 | `anomaly_-616kamr4-4c0ffabcd9c9441cb32455bc76c9013f-1794424786445.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 56 | `anomaly_-616kamr4-4d2a0759492745d0b4ff2e5edbb56a48-1794424997340.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;0 | 1;0;0 | match |
| 57 | `anomaly_-616kamr4-5339fb6bd8f649e3bd04f1e161361bd5-1794424851460.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 58 | `anomaly_-616kamr4-69b1386b84714714a68374212da228b2-1794424801134.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 59 | `anomaly_-616kamr4-77dd8d24c24b4f82afec4aac5fd9a4e9-1794425010659.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 60 | `anomaly_-616kamr4-8c3400aefb1947909c1a85cc188923dd-1794424827095.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;2;1 | 0;2;1 | match |
| 61 | `anomaly_-616kamr4-ac414a009b3b4e45b4d3b285d8b5b0e8-1794424894452.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 62 | `anomaly_-616kamr4-b236a70bdf46469d85561f6fd571dedb-1794424988386.jpg` | Fail_Set | missing | 0 | 0;0;0 | 0;0;0 | match |
| 63 | `anomaly_-616kamr4-b5842e226ded428dae6a86cca41807a7-1794424936449.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 64 | `anomaly_-616kamr4-b834c7a986704b1ca72e7458a6f5da23-1794425017628.jpg` | Fail_Set | incorrect_and_missing | 0 | 1;0;1 | 1;0;1 | match |
| 65 | `anomaly_-616kamr4-c0a0e7f4c02c4c34a10e809a7f9e676d-1794424941851.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 66 | `anomaly_-616kamr4-c4aca2ea676e455288a14b4c504d7c6b-1794424984683.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;1;1 | 0;1;1 | match |
| 67 | `anomaly_-616kamr4-d13d98e7dafd4bc2938566b79330bf9a-1794424867721.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 68 | `anomaly_-616kamr4-e1c5a92691f74d808ec87cd067117a31-1794424980854.jpg` | Fail_Set | incorrect_and_missing | 0 | 0;1;1 | 0;1;1 | match |
| 69 | `anomaly_-616kamr4-ee8754ebed1a47109bd4635e0fe3c055-1794424815304.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |
| 70 | `anomaly_-616kamr4-f118bc6f3738484ba105b05b05997a36-1794424821210.jpg` | Fail_Set | incorrect | 0 | 1;1;1 | 1;1;1 | match |

Final set sizes: Known_Good 37 / Fail_Set 33 / Occluded_Correct 0. They are unchanged because none of the four corrected rows is Known_Good, and each still names a misplaced or missing piece.

## Derived_Manifest (task 3.2)

- Source: the corrected manifest of 3.1, by the owner's decision, instead of `labeled/labeling-485efbd9/output.manifest` as 3.2's text names it.
- `python3 datasets/rewrite_manifest_source_refs.py --manifest <corrected manifest> --out <run dir>/car-assembly-instances-r2-monochrome/output.manifest --from-prefix s3://dda-usecase-reinvent-326334468650-us-west-2/assembly-photos/ --to-prefix s3://dda-usecase-reinvent-326334468650-us-west-2/assembly-photos-monochrome/ --verify-dir /home/ubuntu/data/assembly-photos/monochrome` (21:36:53 UTC): exit 0, `lines: 70, rewritten: 70`.
- Local path `/home/ubuntu/github/jp5/main/.agents/tasks/DefectDetectionApplication-docs-car-assembly-check-data-training-2026-11-27/car-assembly-instances-r2-monochrome/output.manifest`: 2,884,835 bytes, 70 lines including the zero-annotation line of `b236a70b`, sha256 `5c37be1b9a94ade52f90b0c08a5b7729dc1b9e7f4a426a305222ac7ce49f5db5`. Every `source-ref` is under `s3://dda-usecase-reinvent-326334468650-us-west-2/assembly-photos-monochrome/`.
- All 70 rewritten `source-ref`s exist in S3 (read-only `list-objects-v2` of `assembly-photos-monochrome/`: 70 objects), each the size of its local grayscale file.
- Key `labeled/car-assembly-instances-r2-monochrome/output.manifest`, created 2026-11-27 21:37:14 UTC by a create-only put: URI `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-monochrome/output.manifest`, 2,884,835 bytes, ETag `122a2f3085fa3b01b3dfaee8bf1223f5` (equal to the MD5).
- Pre-Labeled Datasets, registered 2026-11-27 22:41:25 UTC on the demo Portal, use case `reinvent`, on the owner's go-ahead (relayed by the parent session). By the owner's decision there are two, so that the grayscale and colour jobs train on the same corrected labels:

| Dataset name | dataset_id | Manifest | Used by |
|---|---|---|---|
| `car-assembly-instances-r2-monochrome` | `e60f0f6f-8966-41af-b856-6504a39c2a54` | `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-monochrome/output.manifest` (this Derived_Manifest) | 4.1(a), the grayscale job (task 3.2's dataset) |
| `car-assembly-instances-r2-corrected` | `11b142b2-5128-4d09-8e55-4e3b93953d11` | `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-corrected/output.manifest` (the corrected colour manifest of 3.1) | 4.1(b), the colour job |

- **Owner-decided deviation for 4.1(b):** the colour job trains on `car-assembly-instances-r2-corrected` instead of the labeling job's own manifest `labeled/labeling-485efbd9/output.manifest`, which keeps the two label errors that 3.1 corrected.
- Both records: `task_type = unknown` (cosmetic for an instance manifest, as the requirements' Facts say), `image_count = 70`, `created_at` 1795819285, `created_by = tmp-cac-data-20261127T224112Z@example.com`. That creator is the temporary account below, now deleted.
- Before the registration, `POST /datasets/validate-manifest` found each manifest valid: 70 images, no error or warning, the first `source-ref` under `assembly-photos-monochrome/` and `assembly-photos/` respectively. The use case listed no dataset before and exactly these two after.
- **Credential method A (owner decision):** one temporary PortalAdmin, made the way the PR #173 lab check made one (`deploy-lab.md`):
  - The Cognito account `tmp-cac-data-20261127T224112Z` (sub `c8b1a310-d0a1-70cb-3cd4-dffeae2975d3`), created 22:41:13 UTC with `AdminCreateUser` and `MessageAction SUPPRESS` (no email was sent), the address `<username>@example.com` and `custom:role=PortalAdmin`.
  - Its one global registry row (`PortalAdmin`, `enabled`) in `dda-portal-user-roles`, written at 22:41:14 UTC.
  - Its password was made in the registering process with `secrets` and passed only as a function argument; it is in no file, command line, environment or log.
  - Deleted at 22:41:26 UTC, registry row first, then the account. Read back: `AdminGetUser` gives `UserNotFoundException`, with 0 registry rows for the sub and 0 with the username.
  - The pool has no Lambda triggers and MFA is off, so the sign-in wrote no Portal record. The audit log holds 0 entries for the sub.
- Records: `3.2-register/` in the run directory (`temp-user.json`, `temp-user-deleted.json`, `audit-entries.json`, `temp-admin-summary.json`, and the request records of the check and register runs). They hold no password or token. Scripts: `tools/register_with_temp_admin.py` and `tools/register_prelabeled_datasets.py`.

## Split

Task 3.3, 2026-11-27 21:38 UTC, on the corrected manifest, the Derived_Manifest and the corrected Triage_File.

(a) `python3 datasets/check_assembly_manifests.py --labeled <corrected manifest> --derived <Derived_Manifest> --triage <triage> --images-mono /home/ubuntu/data/assembly-photos/monochrome`: exit 0 (`3.3/3.3a-check_assembly_manifests.txt`). Pairwise identity holds (`derived: 70 lines, 0 failures`). The split replay over the 70 gives 27 groups:

| Split | Images | Known_Good | Fail_Set |
|---|---|---|---|
| train | 48 | 19 | 29 |
| valid | 11 | 8 | 3 |
| test | 11 | 10 | 1 |

`train` holds Fail_Set images, so the stop rule of Requirement 2.3 does not apply. The `test` split is the held-out set of Requirement 2.4:

| Test image | Triage set |
|---|---|
| `616kamr4-25cd63135740418aab47b748827e664c-1794343926392.jpg` | Known_Good |
| `616kamr4-5659c384f0aa46a2b0e5a770f1adc8e3-1794344031719.jpg` | Known_Good |
| `616kamr4-63c3bed825f24aab8db2e5de08fb7ac7-1794344264595.jpg` | Fail_Set |
| `616kamr4-6bf7d19a9fb14b7baae572b389d41b61-1794344038437.jpg` | Known_Good |
| `616kamr4-7cb6572e49b048299acf51c346d81077-1794343797536.jpg` | Known_Good |
| `616kamr4-b46107f4166145fbac41507d6283fb9a-1794343931477.jpg` | Known_Good |
| `616kamr4-d2a03de864e24638916f415f0ee889c6-1794344016631.jpg` | Known_Good |
| `616kamr4-eb7b5271cdbd4ecc8b3dd5b526ea7b51-1794343782906.jpg` | Known_Good |
| `616kamr4-f24b1c45564a4b368f8c4a9d2054939a-1794344181725.jpg` | Known_Good |
| `616kamr4-fad39a5a9d8e471bb73b1f83316804ab-1794344287976.jpg` | Known_Good |
| `616kamr4-ff787a14bd034634b35b68bedc601429-1794343675124.jpg` | Known_Good |

The held-out set has one Fail_Set image (`63c3bed8`), so the test-set numbers rest almost entirely on Known_Good images.

(b) The same command with `--images-color /home/ubuntu/data/assembly-photos/original` added: exit 0 (`3.3/3.3b-check_assembly_manifests.txt`). The colour replay gives the same 27 groups and the same 48 / 11 / 11 split, and the script reports `cross-set split identity: identical`: each of the 70 filenames falls in the same split for the grayscale and the colour images (Requirement 11.2).

## Golden sample (gate 0.7)

**Owner's choice (2026-11-27, relayed by the parent session): candidate 1, `616kamr4-1699e476b4a44b298fb1782a4587ffac-1794343882246.jpg`** (line 2 of the labeled manifest; gate 0.7 ticked). Its Triage_File row: `set = assembly48`, `verdict = correct`, `misplaced_pieces` and `missing_pieces` empty, `occluder = none`, `confidence = high`, `piece_counts = front_fender=1;rear_fender=1;roof=1`, `unlabeled_stray = 0`, notes "roof-top view (set A orientation): rear_fender (tab piece, black) in LEFT pocket, front_fender (nose piece, blue) in RIGHT pocket, roof (black) seated; all three flush". The filename also goes into the workflow's description at 20.1 (Requirement 4.4).

The candidates and their evidence were put to the owner on 2026-11-27. The evidence comes from the corrected labeled manifest (sha256 `fa99f8d5…8444`) and the corrected Triage_File (sha256 `9d371412…6acd`), computed with `tools/golden_candidates.py` and `tools/golden_shortlist.py` in the run directory. The outputs are in `0.7-candidates/`: `golden-candidates.tsv` covers all 37 Known_Good images, `shortlist.md` the 15 eligible ones, and the `candidate-line*.jpg` files draw the reference polygons of the first three.

- **Eligible (15 of 37).** A candidate must have a `high`-confidence row (none of those shows the stray piece) and clean labels: one component and no hole per mask, no overlap between its masks, and a polygon fit of at most 64 vertices at IoU ≥ 0.98, as `layout_reference.py` captures it. It must also be in the `train` split of 3.3's replay, so that the reference never sits among the held-out `test` rows of 6.2's calibration (Requirement 4.4: "a labeled image of the training set").
- **Not eligible:** the 6 `medium` rows, including the two stray-piece rows `c3889f82` and `dc7bf42a`; 15 `high` rows in `valid` or `test`; and `e5a317cc`, whose masks are not clean.
- **Ranking.** For each candidate and class, the IoU of its mask with the same class's mask on each of the other 36 Known_Good images, sampled every 4th pixel. The lowest of these IoUs approximates the Known_Good minimum that 6.2's table would give with a reference from that image. `position_score` compares a mask with the reference polygon, and that polygon is within the fit IoU of the candidate's mask. The implied `min_iou` applies 6.1's rule, `min(0.70, floor05(min − 0.10))`. These numbers are evidence only: 6.2's label run computes the exact values for the chosen image.

| Rank | Line | Image | Lowest IoU of another correct build (front / rear / roof) | Median (front / rear / roof) | Polygon vertices, fit IoU (front / rear / roof) | Named roofs `77dd8d24`, `b834c7a9` |
|---|---|---|---|---|---|---|
| 1 | 2 | `616kamr4-1699e476b4a44b298fb1782a4587ffac-1794343882246.jpg` | 0.934 / 0.895 / 0.863 | 0.951 / 0.943 / 0.907 | 11 / 11 / 7; 0.984 / 0.987 / 0.988 | 0.822, 0.834 |
| 2 | 30 | `616kamr4-9f3c26a50838492991717a2e7e830e27-1794343920629.jpg` | 0.916 / 0.903 / 0.857 | 0.952 / 0.948 / 0.899 | 11 / 21 / 7; 0.982 / 0.990 / 0.983 | 0.850, 0.857 |
| 3 | 25 | `616kamr4-80a77693f47345c493cf9243f0d3d3fa-1794343866847.jpg` | 0.922 / 0.892 / 0.855 | 0.955 / 0.951 / 0.914 | 13 / 12 / 8; 0.992 / 0.992 / 0.998 | 0.848, 0.856 |
| 4 | 7 | `616kamr4-285cc0447fd048daa931356e94c48bc5-1794343992274.jpg` | 0.907 / 0.914 / 0.832 | 0.941 / 0.952 / 0.910 | 12 / 12 / 8; 0.996 / 0.988 / 0.986 | 0.845, 0.853 |
| 5 | 17 | `616kamr4-519afa0b1fa44b21a7ac31648048aadf-1794343816674.jpg` | 0.899 / 0.888 / 0.826 | 0.941 / 0.947 / 0.899 | 10 / 10 / 7; 0.982 / 0.981 / 0.998 | 0.809, 0.822 |

All five rows read "roof-top view (set A orientation) … seated; all three flush" in the Triage_File, and each gives an implied `min_iou` of 0.70.

**Fail_Set check, the same proxy, for every one of the 37 candidates.** No Fail_Set image passes. Two triage-named pieces come back `ok` at the implied `min_iou`: the roofs of `77dd8d24` and `b834c7a9`. Their rows name the roof misplaced ("black roof lies rotated … and shifted, not seated"), yet these roofs overlap a candidate's roof at IoU 0.81 to 0.86. Both images still fail on their fenders (rear_fender missing, front_fender misplaced). But 6.2's rule that every triage-named piece is flagged will list these two roofs whichever image is chosen; the owner decides that at 6.2. Only rank 1 (`1699e476`) keeps both roofs below its lowest Known_Good roof (0.834 against 0.863). For ranks 2 to 5 the ranges overlap.

## Reference layout — labels (task 6.2)

The label run of 6.2, 2026-11-27 23:24:57–23:25:07 UTC, local files only (`tools/run_6_2.sh` in the run directory; `python3` 3.9.5 with OpenCV 4.13, worktree `9910ff79`). Outputs are under `6.2/` in the run directory. After the owner's Triage_File correction it was re-run at 23:54:19–23:55:03 UTC (below), with outputs under `6.2/triage-fix/`.

Inputs:
- The golden sample of gate 0.7, `616kamr4-1699e476b4a44b298fb1782a4587ffac-1794343882246.jpg`.
- The corrected labeled manifest (sha256 `fa99f8d5…8444`), which by the owner's decision is the input from 3.2 on. Its line 2, the golden sample, is byte-identical to the line in `labeled/labeling-485efbd9/output.manifest`.
- The corrected Triage_File (sha256 `9d371412…6acd`). The re-run reads it after the 6.2 correction of two rows (sha256 `d2727052…2b43`).
- The 11 `test` names of 3.3 (`6.2/test-files.txt`; all 11 are lines of the manifest).

**Capture.** `python3 datasets/layout_reference.py --manifest <corrected manifest> --source-ref s3://dda-usecase-reinvent-326334468650-us-west-2/assembly-photos/616kamr4-1699e476b4a44b298fb1782a4587ffac-1794343882246.jpg --triage <triage> --out 6.2/expected_regions.json` exits 0. The defaults applied: at most 64 vertices, polygon IoU ≥ 0.98, all three labels required. The script accepted the row as Known_Good. Output:

```
label | vertices | iou
front_fender | 11 | 0.9843
rear_fender | 11 | 0.9871
roof | 7 | 0.9884
```

The `expected_regions` JSON (`6.2/expected_regions.json`, sha256 `6e9fbef89989352134307e8fe7fa9a1c3f1b951f594a8b661f6bdedce6d49d87`):

```json
{"front_fender": [[0.54872, 0.561588], [0.559136, 0.847172], [0.624891, 0.850821], [0.673069, 0.934155], [0.720812, 0.948145], [0.765516, 0.912561], [0.789171, 0.846259], [0.853624, 0.837743], [0.881402, 0.707877], [0.837999, 0.608425], [0.721897, 0.550335]], "rear_fender": [[0.546549, 0.566758], [0.359918, 0.565237], [0.287435, 0.649483], [0.229926, 0.664994], [0.229926, 0.828315], [0.308485, 0.856904], [0.331706, 0.915298], [0.405707, 0.955748], [0.449978, 0.921989], [0.474284, 0.848996], [0.548503, 0.848996]], "roof": [[0.72819, 0.541819], [0.701714, 0.461831], [0.649197, 0.400091], [0.548069, 0.373023], [0.46799, 0.393704], [0.390516, 0.459702], [0.363824, 0.557938]]}
```

**Calibration over the 70 lines.** `python3 datasets/layout_reference.py --calibrate <corrected manifest> --regions 6.2/expected_regions.json --triage <triage> --test-files 6.2/test-files.txt` exits **1**. Output, verbatim (`6.2/6.2-calibrate.txt`):

```
source: labels
label | n | min | p5 | median | max | min(test) | swapped | flipped_roof | recommended_min_iou
front_fender | 37 | 0.9307 | 0.9335 | 0.9468 | 0.9832 | 0.9307 | 0.0035 | - | 0.70
rear_fender | 37 | 0.9061 | 0.9169 | 0.9411 | 0.9858 | 0.9061 | 0.0030 | - | 0.70
roof | 37 | 0.8680 | 0.8747 | 0.9111 | 0.9870 | 0.8799 | - | 0.5336 | 0.70
recommended_min_iou = 0.70 (source: labels)
check at min_iou = 0.70
Fail_Set true-fail check (file | set | expected pieces | verdict | pieces not flagged):
  anomaly_-616kamr4-77dd8d24c24b4f82afec4aac5fd9a4e9-1794425010659.jpg | anomaly | front_fender;rear_fender;roof | fail | roof (front_fender 0.0000, rear_fender -, roof 0.8270)
  anomaly_-616kamr4-b834c7a986704b1ca72e7458a6f5da23-1794425017628.jpg | anomaly | front_fender;rear_fender;roof | fail | roof (front_fender 0.0000, rear_fender -, roof 0.8410)
Occluded_Correct (no expectation):
```

- **Known_Good table.** All 37 rows are in the distribution: no would-be-missing and no duplicate. The lowest scores are front_fender 0.9307, rear_fender 0.9061 and roof 0.8680. The test rows' lowest are 0.9307, 0.9061 and 0.8799.
- **Margin rows.** A fender scored against the other fender's region gives at most 0.0035 (front) and 0.0030 (rear). A roof scored against the vertically flipped roof region gives at most 0.5336.
- **Recommendation.** `recommended_min_iou = 0.70 (source: labels)`: the rule of Requirement 4.6(a) reaches its 0.70 ceiling on every class.
- **Chosen value: `min_iou` = 0.70**, 6.2's label-based value, by the owner's decision of 2026-11-27 (relayed by the parent session; the first run left it unset on the parent session's instruction). It is the rule's value. The Known_Good minima are 0.9307 / 0.9061 / 0.8680. The cross-region maxima are 0.0035 / 0.0030 for a fender scored against the other fender's region and 0.5336 for a roof scored against the flipped roof region. The value feeds 13.3 and 20.1. 21.2 (grayscale) and 22.2 (colour) still recalibrate it from predicted masks.
- **Fail_Set true-fail check at 0.70, first run** (before the Triage_File correction below). All 33 Fail_Set images fail, and none passes. The listing is not empty: one triage-named piece comes back `ok` on each of two images, both with `occluder = none` and `confidence = high`:
  - `anomaly_-616kamr4-77dd8d24c24b4f82afec4aac5fd9a4e9-1794425010659.jpg`: the roof scores 0.8270. The row names it misplaced ("black roof lies rotated ~10 deg and shifted, not seated in the roof pocket"). The image still fails: front_fender misplaced 0.0000, rear_fender missing.
  - `anomaly_-616kamr4-b834c7a986704b1ca72e7458a6f5da23-1794425017628.jpg`: the roof scores 0.8410. The row names it misplaced ("black roof lies rotated and shifted, not seated in the roof pocket"). The image still fails: front_fender misplaced 0.0000, rear_fender missing.
- **Roof scores by set and capture session** (from the per-image table below):

| Set | Triage `set` (capture session) | Roof named in the row before the 6.2 correction | Images | Lowest roof IoU | Highest roof IoU |
|---|---|---|---|---|---|
| Known_Good | assembly48 | no | 37 | 0.8680 (`dc86b0bc`) | 0.9870 (`1699e476`, the golden sample) |
| Fail_Set | assembly48 | no | 11 | 0.8603 (`fbfee894`) | 0.9514 (`63c3bed8`) |
| Fail_Set | extra | no | 1 | 0.9231 (`9ec91b1c`) | 0.9231 |
| Fail_Set | anomaly | no (seated) | 17 | 0.8271 (`5339fb6b`) | 0.9029 (`2794c383`) |
| Fail_Set | anomaly | yes (not seated) | 2 | 0.8270 (`77dd8d24`) | 0.8410 (`b834c7a9`) |

The 17 seated roofs of the 21-image anomaly session score 0.8271 to 0.9029. The two roofs that are not seated (0.8270 and 0.8410) sit at the bottom of that range, so no roof threshold separates them from the seated roofs of their own session. A threshold above 0.8410 would flag both, but it is above the rule's 0.70 ceiling. It would also report four seated roofs of that session as misplaced (0.8271 to 0.8398), though those images fail on their fenders either way.

**Open point after the first run.** The task requires an empty Fail_Set listing. A non-empty one means "the reference, the labels or a triage row need attention before deployment; the owner decides which". The evidence below was put to the owner.

**Follow-up evidence for that decision** (2026-11-27 23:39:49–23:39:55 UTC, local files only; `tools/run_6_2_followup.sh` in the run directory, log `6.2/followup.log`):

- **Capture from the manifest as downloaded.** `python3 datasets/layout_reference.py --manifest <run dir>/output.manifest --source-ref <golden sample> --triage <triage> --out 6.2/original-manifest-capture/expected_regions.json` on the r2 manifest of 1.3 (sha256 `b8f261c5…5051`) exits 0 with the same 11 / 11 / 7 vertices and fit IoUs. The regions are byte-identical to `6.2/expected_regions.json` (sha256 `6e9fbef8…9d87`), so the choice between the downloaded and the corrected manifest does not change the Reference_Layout.
- **Roof overlays** (`6.2/fail-set-roofs/roof-sheet.jpg`, one crop per line, made by `tools/roof_overlay.py`). Each crop draws the reference roof region and the labeled roof. The lines are 2 and 39 (Known_Good, the highest and lowest roof score), 59 and 64 (the two named roofs), and 57 and 52 (seated roofs of the anomaly session, its lowest and highest score).
  - On lines 59 and 64 the labeled roof follows the piece. The piece is tilted: its flat edge drops from left to right, and its right end sits in the empty right-hand fender pocket.
  - On the four seated roofs the flat edge is level. Line 57 scores low (0.8271) because its label polygon overshoots the piece's curved edge at the upper left.
  - So the labels and the reference look right. The two tilted roofs score 0.8270 and 0.8410, inside the range of seated roofs (0.8271 to 0.9870), and no Position_Score threshold separates a tilt of this size from a seated roof.
- **Why it matters for later steps.** 21.2 and 22.2 read the same Triage_File. A Fail_Set piece reported `ok` in their listings is treated as the class-from-position signal: the run stops under 0.8's residual rule. With the two roofs still named, the predicted roof masks would probably follow the tilted pieces as the labels do, and the two roofs would be listed there too.

**The owner's decision (2026-11-27, relayed by the parent session): option B.** The two Triage_File rows are corrected, and the tilt is recorded as a known limit. The other options put to the owner were A, change nothing and exempt these two roofs from 0.8's stop rule in 21.2 and 22.2, and C, fix the labels or capture from another reference. C was not recommended, because the labels follow the pieces and every candidate reference reads both roofs `ok`.

**Known limit (owner decision, 2026-11-27).** The Layout Check's IoU test does not detect a roof that is tilted while still over its pocket. The two tilted roofs score 0.8270 (`77dd8d24`) and 0.8410 (`b834c7a9`), and the seated roofs score 0.8271 to 0.9870. The first tilted roof sits 0.0001 below that range and the second inside it, so no `min_iou` flags both tilted roofs without also flagging seated ones. The Fail_Set therefore no longer expects these two roofs to be flagged. Both images still fail on their fenders: front_fender misplaced, rear_fender missing.

**Triage_File correction** (2026-11-27 23:54:19 UTC, local; `tools/run_6_2_triage_fix.sh` and `tools/fix_triage_roofs.py` in the run directory, log `6.2/triage-fix.log`, outputs in `6.2/triage-fix/`):

- Backup first: `/home/ubuntu/github/jp5/main/.agents/tasks/car-assembly-check/placement-triage.v4.csv`, made with `cp -p --no-clobber`. It is byte-identical to the file before the edit (sha256 `9d371412…6acd`).
- The edit script refuses unless the file's sha256 and every old field value match. It replaces the file atomically and keeps the CRLF line ends and the CSV quoting. `diff placement-triage.v4.csv placement-triage.csv` shows only file lines 60 and 65, the two rows (`6.2/triage-fix/placement-triage.v4-to-current.diff`). New sha256 `d2727052f5daa7e2af7a7d37bdd1f0ba18de335348e0ce0b244f5bd451e52b43`, 34,808 bytes.

| File line | Image | `misplaced_pieces` before | `misplaced_pieces` after |
|---|---|---|---|
| 60 | `anomaly_-616kamr4-77dd8d24c24b4f82afec4aac5fd9a4e9-1794425010659.jpg` | `front_fender;roof` | `front_fender` |
| 65 | `anomaly_-616kamr4-b834c7a986704b1ca72e7458a6f5da23-1794425017628.jpg` | `front_fender;roof` | `front_fender` |

- Kept on both rows: `verdict = incorrect_and_missing`, `missing_pieces = rear_fender`, `piece_counts = front_fender=1;rear_fender=0;roof=1`. Appended to `notes`: "Owner correction 2026-11-27 after task 6.2: roof tilted, not seated; misplaced_pieces changed from front_fender;roof to front_fender, because the Layout Check's IoU does not detect a roof tilted while still over its pocket (a known limit, recorded in verification-notes.md for task 6.2); verdict, missing_pieces and piece_counts kept" (`6.2/triage-fix/triage-fix-fields.txt`).

**Re-confirmation, and a re-run of every `--triage` consumer run so far** (0.10(a); the same run, 23:54:20–23:55:03 UTC, worktree `85e2f332`):

- Reader: `python3 datasets/assembly_triage.py --triage <triage>` exits 0, lists nothing and prints Known_Good 37 / Fail_Set 33 / Occluded_Correct 0. Compared with 3.1's final reader output, only the two rows' lines change.
- 3.1: `check_assembly_manifests.py --labeled <corrected manifest> --triage <triage> --expect-lines 70` exits 0, and the output is identical to 3.1's final run.
- 3.3: both split checks (`--derived <Derived_Manifest> --images-mono <gray-70>`, then with `--images-color <colour-70>` as well) exit 0, and their outputs are identical to 3.3's. The split is unchanged.
- 6.2 capture: exit 0. The regions are byte-identical to `6.2/expected_regions.json`.
- 6.2 calibration: `--calibrate <corrected manifest> --regions 6.2/expected_regions.json --triage <triage> --test-files 6.2/test-files.txt` exits **0** with the same table, and the Fail_Set listing is empty. Output, verbatim (`6.2/triage-fix/6.2-calibrate.txt`):

```
source: labels
label | n | min | p5 | median | max | min(test) | swapped | flipped_roof | recommended_min_iou
front_fender | 37 | 0.9307 | 0.9335 | 0.9468 | 0.9832 | 0.9307 | 0.0035 | - | 0.70
rear_fender | 37 | 0.9061 | 0.9169 | 0.9411 | 0.9858 | 0.9061 | 0.0030 | - | 0.70
roof | 37 | 0.8680 | 0.8747 | 0.9111 | 0.9870 | 0.8799 | - | 0.5336 | 0.70
recommended_min_iou = 0.70 (source: labels)
check at min_iou = 0.70
Fail_Set true-fail check (file | set | expected pieces | verdict | pieces not flagged):
  (empty: every Fail_Set image fails with its pieces flagged or missing)
Occluded_Correct (no expectation):
```

- Per-image check at 0.70 (`tools/per_image_layout.py`): exit 0, no unexpected image. All 37 Known_Good images pass, and all 33 Fail_Set images fail with their named pieces flagged or missing. Every score and verdict is identical to the first run; only the triage-named columns of lines 59 and 64 change.
- 2.4's smoke test: `cd edge-cv-portal/backend && /home/ubuntu/.dda-test-venv/bin/python -m pytest tests/test_datasets_assembly_triage.py -q -p no:cacheprovider -rP` gives 29 passed and prints Known_Good 37 / Fail_Set 33 / Occluded_Correct 0.
- 6.2's Verify command: `cd edge-cv-portal/backend && /home/ubuntu/.dda-test-venv/bin/python -m pytest tests/test_datasets_layout_reference.py -q -p no:cacheprovider` gives 23 passed and 6 skipped (cv2 is absent in the venv). The same file under `python3` (OpenCV 4.13) gives 29 passed.

**Per-image scores at `min_iou` 0.70.** Every line is checked with the functions `--calibrate` uses (`load_manifest_images`, `layout.check_layout`, `min_confidence` 0.5, the default `min_outline_overlap`), via `tools/per_image_layout.py`. Each cell gives the status and the Position_Score. A `missing` class has no instance. A `duplicate` class has two instances, both in the triage row's `piece_counts`. The table is the re-run's, after the Triage_File correction (`6.2/triage-fix/6.2-per-image.tsv`). Its scores and verdicts are identical to the first run's (`6.2/6.2-per-image.tsv`). In the first run, lines 59 and 64 named `front_fender;rear_fender;roof`, and their roof came back `ok`.

| Line | Image | Set | front_fender | rear_fender | roof | Check | Triage-named pieces | Named piece `ok` |
|---|---|---|---|---|---|---|---|---|
| 1 | `616kamr4-0c53be4b4bed49c3ace92b8ddea759db-1794343736630.jpg` | Known_Good | ok 0.9342 | ok 0.9411 | ok 0.8822 | pass | - | - |
| 2 | `616kamr4-1699e476b4a44b298fb1782a4587ffac-1794343882246.jpg` | Known_Good | ok 0.9832 | ok 0.9858 | ok 0.9870 | pass | - | - |
| 3 | `616kamr4-18c81d9f08494830b8fd8ebba2095dea-1794344309157.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.9117 | fail | front_fender;rear_fender | - |
| 4 | `616kamr4-20b1996dc39042868e1762a1affab08b-1794343859272.jpg` | Known_Good | ok 0.9563 | ok 0.9329 | ok 0.9197 | pass | - | - |
| 5 | `616kamr4-232f9ab26c664baf8f021d55937257ae-1794343805701.jpg` | Known_Good | ok 0.9695 | ok 0.9410 | ok 0.9267 | pass | - | - |
| 6 | `616kamr4-25cd63135740418aab47b748827e664c-1794343926392.jpg` | Known_Good | ok 0.9445 | ok 0.9369 | ok 0.8848 | pass | - | - |
| 7 | `616kamr4-285cc0447fd048daa931356e94c48bc5-1794343992274.jpg` | Known_Good | ok 0.9374 | ok 0.9624 | ok 0.9199 | pass | - | - |
| 8 | `616kamr4-2fcca437b18a45059aa648456015dcaa-1794344130520.jpg` | Known_Good | ok 0.9663 | ok 0.9395 | ok 0.9340 | pass | - | - |
| 9 | `616kamr4-30c3ebf559f24521835ea7cfd2e72235-1794344242676.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.9097 | fail | front_fender;rear_fender | - |
| 10 | `616kamr4-31d8bb5c7cf14c7eb892e7df2ac400d8-1794344108442.jpg` | Fail_Set | duplicate 0.9444 | missing | ok 0.9003 | fail | front_fender;rear_fender | - |
| 11 | `616kamr4-34c4a8687d1b445f8bde33b2450e2b2a-1794343906116.jpg` | Known_Good | ok 0.9590 | ok 0.9515 | ok 0.9220 | pass | - | - |
| 12 | `616kamr4-38ed42ac2eb44d058a8781a3ab0be31e-1794344296562.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.9124 | fail | front_fender;rear_fender | - |
| 13 | `616kamr4-3efc3ecb6b5c4d7e844625bdc174b4f9-1794343963415.jpg` | Known_Good | ok 0.9508 | ok 0.9591 | ok 0.8789 | pass | - | - |
| 14 | `616kamr4-3fee67ea1db041fe9576199782e0cc32-1794344387058.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8997 | fail | front_fender;rear_fender | - |
| 15 | `616kamr4-4d5f4076e0ec48f89ed4c2eb1aa700e5-1794344074320.jpg` | Known_Good | ok 0.9493 | ok 0.9347 | ok 0.9210 | pass | - | - |
| 16 | `616kamr4-4fdc5ea680d7451082b78e7d03513b34-1794344158627.jpg` | Known_Good | ok 0.9615 | ok 0.9524 | ok 0.8797 | pass | - | - |
| 17 | `616kamr4-519afa0b1fa44b21a7ac31648048aadf-1794343816674.jpg` | Known_Good | ok 0.9448 | ok 0.9368 | ok 0.9197 | pass | - | - |
| 18 | `616kamr4-5659c384f0aa46a2b0e5a770f1adc8e3-1794344031719.jpg` | Known_Good | ok 0.9440 | ok 0.9722 | ok 0.9053 | pass | - | - |
| 19 | `616kamr4-6194fb8a29eb4585b63a9be8dfe3b0c9-1794344148823.jpg` | Known_Good | ok 0.9514 | ok 0.9345 | ok 0.9147 | pass | - | - |
| 20 | `616kamr4-636e9e17a71f41458e93dff6c3048287-1794344366519.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8935 | fail | front_fender;rear_fender | - |
| 21 | `616kamr4-63c3bed825f24aab8db2e5de08fb7ac7-1794344264595.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.9514 | fail | front_fender;rear_fender | - |
| 22 | `616kamr4-6bf7d19a9fb14b7baae572b389d41b61-1794344038437.jpg` | Known_Good | ok 0.9527 | ok 0.9581 | ok 0.8812 | pass | - | - |
| 23 | `616kamr4-717bdf83e37c4d258399837e87c5153c-1794343972284.jpg` | Known_Good | ok 0.9528 | ok 0.9490 | ok 0.9148 | pass | - | - |
| 24 | `616kamr4-7cb6572e49b048299acf51c346d81077-1794343797536.jpg` | Known_Good | ok 0.9396 | ok 0.9638 | ok 0.9180 | pass | - | - |
| 25 | `616kamr4-80a77693f47345c493cf9243f0d3d3fa-1794343866847.jpg` | Known_Good | ok 0.9485 | ok 0.9618 | ok 0.9241 | pass | - | - |
| 26 | `616kamr4-81011a0b2c9e41af840231e1208732f9-1794343986019.jpg` | Known_Good | ok 0.9584 | ok 0.9245 | ok 0.8969 | pass | - | - |
| 27 | `616kamr4-87efcbb46d794275a8f6d4e2a2bedb55-1794343889112.jpg` | Known_Good | ok 0.9335 | ok 0.9203 | ok 0.8747 | pass | - | - |
| 28 | `616kamr4-999d012aecd74811aa1ee7a47a9f80c0-1794343758618.jpg` | Known_Good | ok 0.9567 | ok 0.9539 | ok 0.9015 | pass | - | - |
| 29 | `616kamr4-9ec91b1c645c460a88740bc5a1d1b2c2-1794344249632.jpg` | Fail_Set | missing | missing | ok 0.9231 | fail | front_fender;rear_fender | - |
| 30 | `616kamr4-9f3c26a50838492991717a2e7e830e27-1794343920629.jpg` | Known_Good | ok 0.9415 | ok 0.9395 | ok 0.9478 | pass | - | - |
| 31 | `616kamr4-b46107f4166145fbac41507d6283fb9a-1794343931477.jpg` | Known_Good | ok 0.9347 | ok 0.9195 | ok 0.8881 | pass | - | - |
| 32 | `616kamr4-b911c6a164374a66ab85cdb85f6f4638-1794344334944.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8946 | fail | front_fender;rear_fender | - |
| 33 | `616kamr4-bda5aa7a247f41c391fb13cb6d26ffe6-1794344055410.jpg` | Known_Good | ok 0.9646 | ok 0.9562 | ok 0.9421 | pass | - | - |
| 34 | `616kamr4-beb72469ef83445ab7ec3ace2927d339-1794344208582.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.9189 | fail | front_fender;rear_fender | - |
| 35 | `616kamr4-c3889f8226684c24b0551b88b3f8417d-1794344227042.jpg` | Known_Good | ok 0.9408 | ok 0.9435 | ok 0.9076 | pass | - | - |
| 36 | `616kamr4-c7a6ac8b3ef1418d8ccfad95ec6ee582-1794344348148.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8915 | fail | front_fender;rear_fender | - |
| 37 | `616kamr4-d2a03de864e24638916f415f0ee889c6-1794344016631.jpg` | Known_Good | ok 0.9455 | ok 0.9061 | ok 0.8799 | pass | - | - |
| 38 | `616kamr4-dc7bf42a2918456e8292622f0db38b33-1794344196793.jpg` | Known_Good | ok 0.9558 | ok 0.9431 | ok 0.9113 | pass | - | - |
| 39 | `616kamr4-dc86b0bcb91947f498acb71965f9b5ba-1794343945841.jpg` | Known_Good | ok 0.9468 | ok 0.9633 | ok 0.8680 | pass | - | - |
| 40 | `616kamr4-dfdedb11f5764bdf8cc5a795334bba64-1794343939927.jpg` | Known_Good | ok 0.9423 | ok 0.9169 | ok 0.8808 | pass | - | - |
| 41 | `616kamr4-e5a317cc871a416e8df470974d42f6f3-1794344142233.jpg` | Known_Good | ok 0.9365 | ok 0.9482 | ok 0.8977 | pass | - | - |
| 42 | `616kamr4-e799c43c69cf4720b7cf0281d9d76049-1794343842625.jpg` | Known_Good | ok 0.9467 | ok 0.9372 | ok 0.9096 | pass | - | - |
| 43 | `616kamr4-eb7b5271cdbd4ecc8b3dd5b526ea7b51-1794343782906.jpg` | Known_Good | ok 0.9377 | ok 0.9621 | ok 0.9020 | pass | - | - |
| 44 | `616kamr4-f24b1c45564a4b368f8c4a9d2054939a-1794344181725.jpg` | Known_Good | ok 0.9620 | ok 0.9611 | ok 0.9185 | pass | - | - |
| 45 | `616kamr4-f336da54fa5b47a392e23e441afa9c78-1794343828900.jpg` | Known_Good | ok 0.9452 | ok 0.9307 | ok 0.9185 | pass | - | - |
| 46 | `616kamr4-fad39a5a9d8e471bb73b1f83316804ab-1794344287976.jpg` | Known_Good | ok 0.9478 | ok 0.9411 | ok 0.9111 | pass | - | - |
| 47 | `616kamr4-fbfee8943df743f6a5f9f254fcc0515b-1794344234960.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8603 | fail | front_fender;rear_fender | - |
| 48 | `616kamr4-fcd4628dba324cf8a44007aa1d397c5c-1794344326441.jpg` | Known_Good | ok 0.9407 | ok 0.9370 | ok 0.9219 | pass | - | - |
| 49 | `616kamr4-ff787a14bd034634b35b68bedc601429-1794343675124.jpg` | Known_Good | ok 0.9307 | ok 0.9390 | ok 0.9007 | pass | - | - |
| 50 | `anomaly_-616kamr4-075f4047ca504348a178ccf55aded7f5-1794424837637.jpg` | Fail_Set | missing | misplaced 0.0000 | ok 0.8429 | fail | front_fender;rear_fender | - |
| 51 | `anomaly_-616kamr4-20cab28fac1348729a5bef5f58af4474-1794424876904.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8316 | fail | front_fender;rear_fender | - |
| 52 | `anomaly_-616kamr4-2794c3832efa453082e9178a4185c4b8-1794424911677.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.9029 | fail | front_fender;rear_fender | - |
| 53 | `anomaly_-616kamr4-36361d7ec32f4e3cad8842d208a410eb-1794424949472.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8631 | fail | front_fender;rear_fender | - |
| 54 | `anomaly_-616kamr4-40ea7a5c6f944841af93fa0ba987c8ba-1794424859738.jpg` | Fail_Set | missing | duplicate 0.9425 | ok 0.8596 | fail | front_fender;rear_fender | - |
| 55 | `anomaly_-616kamr4-4c0ffabcd9c9441cb32455bc76c9013f-1794424786445.jpg` | Fail_Set | misplaced 0.0000 | missing | ok 0.8690 | fail | front_fender;rear_fender | - |
| 56 | `anomaly_-616kamr4-4d2a0759492745d0b4ff2e5edbb56a48-1794424997340.jpg` | Fail_Set | misplaced 0.0000 | missing | missing | fail | front_fender;rear_fender;roof | - |
| 57 | `anomaly_-616kamr4-5339fb6bd8f649e3bd04f1e161361bd5-1794424851460.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8271 | fail | front_fender;rear_fender | - |
| 58 | `anomaly_-616kamr4-69b1386b84714714a68374212da228b2-1794424801134.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8689 | fail | front_fender;rear_fender | - |
| 59 | `anomaly_-616kamr4-77dd8d24c24b4f82afec4aac5fd9a4e9-1794425010659.jpg` | Fail_Set | misplaced 0.0000 | missing | ok 0.8270 | fail | front_fender;rear_fender | - |
| 60 | `anomaly_-616kamr4-8c3400aefb1947909c1a85cc188923dd-1794424827095.jpg` | Fail_Set | missing | duplicate 0.9195 | ok 0.8624 | fail | front_fender;rear_fender | - |
| 61 | `anomaly_-616kamr4-ac414a009b3b4e45b4d3b285d8b5b0e8-1794424894452.jpg` | Fail_Set | misplaced 0.0023 | misplaced 0.0000 | ok 0.8886 | fail | front_fender;rear_fender | - |
| 62 | `anomaly_-616kamr4-b236a70bdf46469d85561f6fd571dedb-1794424988386.jpg` | Fail_Set | missing | missing | missing | fail | front_fender;rear_fender;roof | - |
| 63 | `anomaly_-616kamr4-b5842e226ded428dae6a86cca41807a7-1794424936449.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8719 | fail | front_fender;rear_fender | - |
| 64 | `anomaly_-616kamr4-b834c7a986704b1ca72e7458a6f5da23-1794425017628.jpg` | Fail_Set | misplaced 0.0000 | missing | ok 0.8410 | fail | front_fender;rear_fender | - |
| 65 | `anomaly_-616kamr4-c0a0e7f4c02c4c34a10e809a7f9e676d-1794424941851.jpg` | Fail_Set | misplaced 0.0031 | misplaced 0.0000 | ok 0.8398 | fail | front_fender;rear_fender | - |
| 66 | `anomaly_-616kamr4-c4aca2ea676e455288a14b4c504d7c6b-1794424984683.jpg` | Fail_Set | missing | misplaced 0.0000 | ok 0.8648 | fail | front_fender;rear_fender | - |
| 67 | `anomaly_-616kamr4-d13d98e7dafd4bc2938566b79330bf9a-1794424867721.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8312 | fail | front_fender;rear_fender | - |
| 68 | `anomaly_-616kamr4-e1c5a92691f74d808ec87cd067117a31-1794424980854.jpg` | Fail_Set | missing | misplaced 0.0000 | ok 0.8750 | fail | front_fender;rear_fender | - |
| 69 | `anomaly_-616kamr4-ee8754ebed1a47109bd4635e0fe3c055-1794424815304.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0007 | ok 0.8493 | fail | front_fender;rear_fender | - |
| 70 | `anomaly_-616kamr4-f118bc6f3738484ba105b05b05997a36-1794424821210.jpg` | Fail_Set | misplaced 0.0000 | misplaced 0.0000 | ok 0.8713 | fail | front_fender;rear_fender | - |

## Training (tasks 4.1, 4.2)

The subsections are in time order, and each one states the open points as of its own time. The jobs of record are `car-assembly-seg-gray-20261128-051628` (4.1(a), the relaunch) and `car-assembly-seg-color-20261128-063947` (4.1(b)), both `Completed`. Their packaging and publishing are under task 4.3, and the comparison check is under task 4.4.

### 4.1(a), the grayscale job: launch refused by the Portal (2026-11-28)

One launch attempt on the owner's go, given in advance and relayed by the parent session, with credential method A. The scripts are `tools/launch_training_with_temp_admin.py`, `tools/poll_training_job.py` and `tools/run_4_1a.sh` in the run directory, and the records are under `4.1a-gray/`. No training job exists: Create Training refuses the Derived_Manifest.

- **Request** (`4.1a-gray/20261128T002513Z-launch/10-create-training.json`). It is the body Create Training sends for RF-DETR (Roboflow) → Instance Segmentation (masks + boxes) with the Pre-Labeled Dataset selected. The fields are `model_source rf_detr`, `model_name car-assembly-seg-gray`, `model_version 1.0.0`, `model_type instance_segmentation`, and `dataset_manifest_s3` = `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-monochrome/output.manifest` (dataset `e60f0f6f-8966-41af-b856-6504a39c2a54`). The rest are `instance_type ml.g4dn.xlarge` and `max_runtime_seconds 10800`, the form's detection default, which Requirement 3.1 does not pin. The hyperparameters are `rfdetr_seg_size small`, `resolution 384`, `epochs 100`, `batch 4`, `grad_accum 4`, `lr 0.0001`, `patience 10`, `score_threshold 0.5` and `mask_threshold 0.5`, with `detection_arch rf_detr_seg`, `base_model {kind: published, ref: small}` and `output_mode instance`.
- **Checks before it, all passing.**
  - The manifest object: 2,884,835 bytes, sha256 `5c37be1b9a94ade52f90b0c08a5b7729dc1b9e7f4a426a305222ac7ce49f5db5`, 70 lines with 70 distinct source-refs under `assembly-photos-monochrome/`.
  - The training Lambda's `PORTAL_RFDETR_SEG_ENABLED = true`. No SageMaker job of the model name exists, and none is in progress. The account's quota `ml.g4dn.xlarge for training job usage` is 1, so the two jobs must run one after the other.
  - The dataset is listed once with its name and manifest. `POST /datasets/validate-manifest` finds it valid with 70 images. The use case holds no training record.
  - The deploy check, at 00:25:19 and again at 00:25:31 UTC right before the launch: no `EdgeCVPortal*` stack in progress, none changed in the last 300 s, and no pending change set. The 12 top-level stacks were `UPDATE_COMPLETE`, last changed 2026-11-27 21:50:13 UTC. The 22 `REVIEW_IN_PROGRESS` nested-stack shells of 2026-10-22/28 are excluded, as every deploy run here excludes them.
- **Answer.** `POST /training` at 00:25:31 UTC answered **HTTP 400**: `{"error": "RF-DETR-Seg requires an instance-segmentation manifest", "details": ["First manifest line is not valid JSON: Unterminated string starting at: line 1 column 339 (char 338)"], "message": "Manifest is not valid JSON Lines"}`. The request was not retried.
- **Nothing was created**, apart from the temporary account. The account `tmp-cac-train-20261128T002519Z` (sub `88d1f3a0-1011-70f9-2f7e-de438c7f7e3d`) was created at 00:25:19 UTC and deleted at 00:25:32 UTC; read back, `AdminGetUser` gives `UserNotFoundException`, with 0 registry rows. After the 400, SageMaker lists no training job, `GET /training` lists 0 records, the use-case bucket holds nothing under `models/`, and the audit log holds 0 entries for the sub. The handler refuses a manifest before it uploads the sourcedir or calls SageMaker.
- **Cause: a Portal defect, not a data error.** `validate_detection_manifest` in `edge-cv-portal/backend/functions/training.py` (line 417) reads only `response['Body'].read(10240)` and parses the first line from those bytes. The deployed TrainingHandler package has the same line, and so does GitHub `main`. Each line of this manifest carries full-resolution masks (4608 × 3288) as RLE strings. Line 1 is 43,942 bytes, and its first RLE string starts at character 338, so the 10,240-byte prefix ends inside it. 69 of the 70 lines are longer than 10,240 bytes; only line 62, the empty tray `b236a70b` (549 bytes), is shorter. The Create Training page sends the same request, so it gets the same refusal. `POST /datasets/validate-manifest` passed because it reads the manifest differently.
- **4.1(b) is blocked the same way.** Line 1 of the corrected colour manifest is 43,931 bytes.
- **A workaround that was measured, not applied.** Moving the short line 62 to the top would pass the validator: an entry with zero annotations and the three-class `class-map` is valid. But the converter assigns scene groups to splits in manifest order. A local replay with line 62 first keeps `train` at the same 48 images, but 12 images swap between `valid` and `test`. Six of the eleven `test` images of 3.3 would change, among them the only Fail_Set image, `63c3bed8`, which `31d8bb5c` would replace.
- **The owner's decision (2026-11-28, relayed by the parent session): fix the validator.** Three options were put to the owner: A, fix the validator; B, the reordered manifests; C, hold group 4 until rfdetr-seg-support fixes it. The owner chose A. A separate run, `fix-training-manifest-first-line-limit`, fixes `validate_detection_manifest` in a pull request to `main`. After the owner merges it, 19.3's second deploy deploys that commit to the demo Portal. Group 4 is held until the parent session reports the fix deployed. Then 4.1(a) and 4.1(b) run as recorded: the same Pre-Labeled Datasets, labels, split and settings, with no new manifest and no new dataset. 4.1 and 4.2 stay unticked until then.
- **Order of the two launches.** 4.1(a) is launched first and polled to its end. 4.1(b) is launched only after (a) ends, because the account's quota is 1; the owner's go covers both launches. **4.1(b) has not been launched:** no `4.1b-color/` record directory exists, and no `LAUNCHED.json` for it. Its launcher `tools/run_4_1b.sh` is prepared and has not been run. The launch tool refuses a variant whose `<variant dir>/LAUNCHED.json` exists, so a second launch of either job is refused.
- **The split both jobs will train on** (`tools/split_lists.py` in the run directory, 2026-11-28, local files only; outputs in `4.1-split/`). `train_rfdetr_seg.py` runs the bundled converter with its defaults: `parse_entries`, then `group_by_similarity` (threshold 6.0), then `split_groups` (valid 0.15, test 0.15). The assignment is deterministic, with no seed: groups form in manifest order and are assigned largest first. The script makes the same calls on the Derived_Manifest with the grayscale images and on the corrected colour manifest with the colour images. Both give 27 groups and the same split for each of the 70 files: train 48 (Known_Good 19, Fail_Set 29), valid 11 (8, 3) and test 11 (10, 1). The 11 `test` images are those of 3.3. The per-file list is `4.1-split/split-membership.tsv` (sha256 `01615947704f1c10291dbde02a50e09c698ad32f3bffb650b8c2ca666f87ee37`), and `4.1-split/split-summary.txt` lists each split's images.

### 4.1(a), the grayscale job: launched (2026-11-28 04:33:58 UTC)

The parent session released the launch after deploy #2: commit `f9e1a7f9`, the merge of PR #176, which carries the whole-first-line validator. It went to the demo Portal at 03:03:30–03:25:18 UTC. The owner's go covers the launch, and it used credential method A. The records are `4.1a-gray/preflight-20261128T043300Z.txt`, `4.1a-gray/20261128T043340Z-launch/` and `4.1a-gray/run.log` in the run directory.

- **Before the launch.**
  - At 04:33:00 UTC the `dda-usw2` session was valid (`assumed-role/Admin/ryvan-Isengard`). `aws cloudformation describe-stacks` showed 42 `EdgeCVPortal*` stacks: 20 `UPDATE_COMPLETE` and the 22 old `REVIEW_IN_PROGRESS` shells, which are excluded. None was in progress, and the latest change was `EdgeCVPortalComputeStack` at 03:24:56 UTC (deploy #2).
  - The launch tool's prechecks all passed. The manifest object was unchanged (sha256 `5c37be1b…f5db5`, 70 lines). The TrainingHandler had `PORTAL_RFDETR_SEG_ENABLED = true`, LastModified 2026-11-28T03:10:31Z and CodeSha256 `agKPgyDIMQ/Za106cvYlOHD2IHIq/vy2CIwZLm0PQMk=`. No SageMaker job of the model name existed and none was in progress, and no `tmp-cac-train-*` user existed.
  - The dataset `e60f0f6f-…` was listed once with its name and manifest. `POST /datasets/validate-manifest` found it valid with 70 images. `GET /training` listed no record of the model name.
  - The deploy checks at 04:33:45 and 04:33:57 UTC were clear.
- **Request.** `POST /training` at 04:33:58 UTC with the same body as the refused 00:25:31 attempt above (`10-create-training.json`): dataset `car-assembly-instances-r2-monochrome` (`e60f0f6f-8966-41af-b856-6504a39c2a54`, the Derived_Manifest) and the settings of Requirement 3.1.
- **Answer: HTTP 201** in 852 ms.
  - Portal training id `b40082cc-3a16-4bf8-9116-c3f81834bf0e`; `GET /training/{id}` read it as `InProgress`.
  - SageMaker job `car-assembly-seg-gray-20261128-043357` (`arn:aws:sagemaker:us-west-2:326334468650:training-job/car-assembly-seg-gray-20261128-043357`), created 04:33:58 UTC, `InProgress / Pending`.
  - `DescribeTrainingJob` (`12-sagemaker-describe.json`) shows the DLC `763104351884.dkr.ecr.us-west-2.amazonaws.com/pytorch-training:2.5.1-gpu-py311-cu124-ubuntu22.04-sagemaker`, `sagemaker_program train_rfdetr_seg.py` and the environment `RFDETR_SEG_SIZE small`, `RESOLUTION 384`, `EPOCHS 100`, `BATCH 4`, `GRAD_ACCUM 4`, `LR 0.0001`, `PATIENCE 10`, `ONNX_OPSET 17`, with `MANIFEST_S3` = the Derived_Manifest. It also shows one `ml.g4dn.xlarge` with a 60 GB volume, `MaxRuntimeInSeconds 10800`, the six metric definitions and the output path `s3://dda-usecase-reinvent-326334468650-us-west-2/models/training/car-assembly-seg-gray-20261128-043357`.
- **Temporary account.** `tmp-cac-train-20261128T043345Z` (sub `a8d1b350-9031-70f7-e666-1f6340a49f5d`) was created at 04:33:46 UTC and deleted at 04:33:59 UTC. Read back, `AdminGetUser` gives `UserNotFoundException`, with 0 registry rows for the sub and 0 with the username. The audit log keeps its one entry, `create_training_job`.
- **4.1(b) has not been launched.** It stays with the train-colour step, which runs after this job ends.

### 4.1(a): the job failed with CUDA out of memory in validation (2026-11-28 04:42:04 UTC)

- **Result.** `car-assembly-seg-gray-20261128-043357` (Portal training id `b40082cc-3a16-4bf8-9116-c3f81834bf0e`) ended **Failed** at 04:42:04 UTC (TrainingEndTime), after 425 billable seconds. The FailureReason: `AlgorithmError: ExecuteUserScriptError: ExitCode 1 ErrorMessage "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 4.40 GiB. GPU 0 has a total capacity of 14.56 GiB of which 4.11 GiB is free. Including non-PyTorch memory, this process has 10.45 GiB memory in use. Of the allocated memory 8.57 GiB is allocated by PyTorch, and 1.75 GiB is reserved by PyTorch but unallocated. …"`.
  - No metrics: `FinalMetricDataList` is empty, the log has no `TEST METRICS` line, and no `model.tar.gz` exists. 4.2's checks (`num_classes`, `class_names`, `onnx_output_shapes`, the `TEST METRICS` keys) could not be made.
  - CloudWatch log: the stream `car-assembly-seg-gray-20261128-043357/algo-1-1795840499` in `/aws/sagemaker/TrainingJobs` (https://us-west-2.console.aws.amazon.com/cloudwatch/home?region=us-west-2#logsV2:log-groups/log-group/$252Faws$252Fsagemaker$252FTrainingJobs/log-events/car-assembly-seg-gray-20261128-043357$252Falgo-1-1795840499).
- **Diagnosis from the log, before any retry.** The full write-up is `4.1a-gray/diagnosis/failure-diagnosis.md` in the run directory.
  - The allocation failed in the first validation pass, after epoch 0's 20 training batches. It failed in rfdetr 1.10.1's per-batch mask matching: `coco_eval.py:486`, then `evaluation/matching.py:68`, which makes a float32 copy of one class's predicted masks.
  - rfdetr evaluates the masks at the original 4608 × 3288 resolution. It keeps 100 predicted masks per image and 4 images per validation batch (the training batch size), and one mask takes 15.2 MB as bool and 60.6 MB as float32. The failing copy held 78 masks (4.40 GiB).
  - The same path runs in the in-fit test and in the trainer's own test evaluation.
  - The data and the split are not the cause. Every image is 4608 × 3288, so the colour job would fail the same way with the same settings.
- **The 20 training batches.** When the training set holds fewer than batch × grad_accum × 5 = 80 images, rfdetr samples 80 images per epoch with replacement. Here the training set is 48 images.
  - The job trained on 4.1-split's 48 train images and validated on its 11 valid images. Read-only checks: the bundled code equals the worktree's, and the manifest and the 70 grayscale objects are byte-identical to what `tools/split_lists.py` read. The job's converter counts (27 groups; 48 images / 131 boxes / 1 negative, 11 / 33 / 0, 11 / 33 / 0) equal 4.1-split's.
- **Runtime.** Epoch 0's training took 33 s, and its validation ran 67 s without finishing. That is at least 100 s per epoch, so 100 epochs need at least about 10,000 s against the 10,800-s limit.
- **Options put to the owner.** Each applies to both jobs, and none changes the split, the labels or the datasets.
  - A: `ml.g5.xlarge`, with no code change.
  - B: batch 2 with grad_accum 8 on `ml.g4dn.xlarge` (or B′, batch 1 with grad_accum 16), with no code change.
  - C: a trainer change that sets rfdetr's `eval_batch_size` to 1. It keeps every pinned setting but needs a code change and a deploy.
  - D: a trainer change that evaluates the masks at the mask head's resolution. It needs a code change and a deploy, and it changes the mask metric.
  - For A to C, also a higher `max_runtime_seconds` for both jobs.
  - Nothing is relaunched without the owner's go, and 4.1(b) has not been launched.

### Owner deviation from Requirement 3.1 for both jobs (2026-11-28)

- **Decision.** After the OOM above, the owner chose option A of `4.1a-gray/diagnosis/failure-diagnosis.md` in the run directory (relayed by the parent session). Both 4.1(a) and 4.1(b) run with:
  - **`instance_type = ml.g5.xlarge`** (NVIDIA A10G, 24 GB) instead of Requirement 3.1's `ml.g4dn.xlarge`;
  - **`max_runtime_seconds = 21600`** instead of the Create Training form's default 10800.
- **Unchanged from the 04:33:57 UTC request.**
  - The two Pre-Labeled Datasets and their labels, and the split of 4.1-split.
  - The hyperparameters: `rfdetr_seg_size small`, `resolution 384`, `epochs 100`, `batch 4`, `grad_accum 4`, `lr 0.0001`, `patience 10`, `score_threshold 0.5` and `mask_threshold 0.5`.
  - `detection_arch rf_detr_seg`, `base_model {kind: published, ref: small}` and `output_mode instance`.
  - The model names and versions (`car-assembly-seg-gray` and `car-assembly-seg-color`, both 1.0.0), and credential method A.
  - The grayscale relaunch request differs from the 04:33:57 one in these two fields only (`4.1a-gray/request-diff-relaunch.txt`, computed from the launch tool offline).
- **The A/B stays valid.** Both jobs get the same instance type and limit, so they still differ only in dataset and model name (Requirement 11.2, 4.4). The launch tool `tools/launch_training_with_temp_admin.py` holds the settings once (`SETTINGS`) for both variants. The offline check gives exactly `dataset_manifest_s3` and `model_name` as the colour-versus-grayscale differences.
- **The failed attempt stays as it is.** The SageMaker job `car-assembly-seg-gray-20261128-043357` and the Portal training record `b40082cc-3a16-4bf8-9116-c3f81834bf0e` are not deleted. The launch marker is kept as `4.1a-gray/LAUNCHED.failed-attempt-1.car-assembly-seg-gray-20261128-043357.json`, and the poll records stay in `4.1a-gray/poll/`. The poll tool now writes each job's records to `<variant dir>/poll-<training job name>/`.
- **Double-launch guard.** The launch tool accepts, per variant, only these known failed attempts beside a new launch. Any other job or Portal record of the model name, or a job in progress on `ml.g5.xlarge`, refuses the launch. The quota `ml.g5.xlarge for training job usage` is 1, so the jobs stay serialised.

### 4.1(a), the grayscale job: relaunched on `ml.g5.xlarge` (2026-11-28 05:16:28 UTC)

The owner's go, relayed by the parent session, with credential method A. The records are `4.1a-gray/preflight-20261128T051514Z.txt`, `4.1a-gray/20261128T051604Z-check/`, `4.1a-gray/20261128T051610Z-launch/` and `4.1a-gray/run.log` in the run directory.

- **Before the launch.**
  - At 05:15:14 UTC the `dda-usw2` session was valid. No `EdgeCVPortal*` stack was in progress (20 `UPDATE_COMPLETE`, plus the 22 old `REVIEW_IN_PROGRESS` shells, excluded), and the latest change was 03:24:56 UTC.
  - The TrainingHandler had LastModified 2026-11-28T03:10:31Z and CodeSha256 `agKPgyDIMQ/Za106cvYlOHD2IHIq/vy2CIwZLm0PQMk=`, the same as at 04:33. Its `training.py` takes `instance_type` and `max_runtime_seconds` from the request without an allow-list.
  - The check mode (05:16:04–05:16:09 UTC) and the launch's own prechecks passed. The only SageMaker job of the model name was the known failed one (`Failed`), and none was in progress on `ml.g5.xlarge`. `GET /training` listed only the known failed record `b40082cc-…`, with status `Failed`.
  - The deploy checks at 05:16:16 and 05:16:27 UTC were clear.
- **Request.** `POST /training` at 05:16:28 UTC: the 04:33:57 request with `instance_type ml.g5.xlarge` and `max_runtime_seconds 21600` (`10-create-training.json`).
- **Answer: HTTP 201.**
  - Portal training id **`71005228-95e9-46cb-a67a-d2644bb3b328`**, read as `InProgress`.
  - SageMaker job **`car-assembly-seg-gray-20261128-051628`**, created 05:16:28 UTC, `InProgress / Pending`.
  - `DescribeTrainingJob` (`12-sagemaker-describe.json`) shows `ml.g5.xlarge`, one instance, a 60 GB volume and `MaxRuntimeInSeconds 21600`, with the same DLC image, `train_rfdetr_seg.py` and environment as the failed job. The output path is `s3://dda-usecase-reinvent-326334468650-us-west-2/models/training/car-assembly-seg-gray-20261128-051628`.
- **Temporary account.** `tmp-cac-train-20261128T051615Z` (sub `089113d0-7051-70bc-f593-8d96600b1e8d`) was created at 05:16:16 UTC and deleted at 05:16:29 UTC. Read back, `AdminGetUser` gives `UserNotFoundException`, with 0 registry rows for the sub and 0 with the username. The audit log keeps its one entry, `create_training_job`.
- **4.1(b) has not been launched.** The train-colour step launches it after this job ends.

### 4.2 for 4.1(a): `car-assembly-seg-gray-20261128-051628` completed (2026-11-28 06:20:52 UTC)

Polled read-only with `tools/poll_training_job.py`. The records are in `4.1a-gray/poll-car-assembly-seg-gray-20261128-051628/` in the run directory: `final-describe.json`, `training-log.txt` (895 events), `log-extract.txt`, `training_metadata.json`, `model-tar-members.txt` and `poll-result.json`.

- **Job.**
  - Portal training id `71005228-95e9-46cb-a67a-d2644bb3b328`. The record (DynamoDB `dda-portal-training-jobs`, read at 06:2x UTC) has `status Completed`, `progress 100`, `instance_type ml.g5.xlarge` and the artifact below, for model `car-assembly-seg-gray` 1.0.0.
  - SageMaker job `car-assembly-seg-gray-20261128-051628`, `Completed / Completed`. Created 05:16:28 UTC; Pending to 05:18:59; image download to 05:22:40; Training 05:22:40–06:20:35; Uploading to 06:20:52, the TrainingEndTime. 3,713 billable seconds on one `ml.g5.xlarge`.
  - CloudWatch log: the stream `car-assembly-seg-gray-20261128-051628/algo-1-1795843139` in `/aws/sagemaker/TrainingJobs` (https://us-west-2.console.aws.amazon.com/cloudwatch/home?region=us-west-2#logsV2:log-groups/log-group/$252Faws$252Fsagemaker$252FTrainingJobs/log-events/car-assembly-seg-gray-20261128-051628$252Falgo-1-1795843139). SageMaker console: https://us-west-2.console.aws.amazon.com/sagemaker/home?region=us-west-2#/jobs/car-assembly-seg-gray-20261128-051628.
- **Training.**
  - The converter gave 27 scene groups: train 48 images / 131 instances / 1 negative, valid 11 / 33 / 0, test 11 / 33 / 0. That is the split of 4.1-split.
  - rfdetr's small-dataset sampler drew 80 training samples per epoch, 20 batches of 4.
  - Each epoch took about 22 s of training and about 105 s of validation at full mask resolution, with no OOM.
  - The best EMA validation metric (`__rfdetr_effective_map__`) rose to 0.4896 (epoch 0), 0.9387 (6), 0.9601 (7), 0.9743 (8), 0.9798 (10) and 0.9829 (13).
  - Early stopping (patience 10) ended training after 24 validated epochs (06:16:30 UTC): "did not improve in the last 10 records. Best score: 0.983". The best checkpoint is the EMA one of epoch 13 (`checkpoint_best_total.pth`, 133,905,230 bytes). It was reloaded for the test.
- **`TEST METRICS`** (one line, the reloaded best checkpoint on the 11 `test` images: 10 Known_Good, 1 Fail_Set; 33 instances): `{"test_map50": 1.0, "test_map50_95": 0.9713523983955383, "test_precision": 1.0, "test_recall": 1.0, "test_mask_map50": 1.0, "test_mask_map50_95": 0.9711670875549316}`. SageMaker's `FinalMetricDataList` carries the same six values. The raw `rfdetr evaluate(test)` line also gives `test/mAP_75 1.0`, `test/mAR 0.9788` and `test/F1 1.0`. **These are the grayscale M1 numbers of 22.3.**
- **`training_metadata.json`** (from `model.tar.gz`):
  - `num_classes = 3` and `class_names = ["front_fender", "rear_fender", "roof"]`.
  - Three `onnx_output_shapes`: `[1, 100, 4]`, `[1, 100, 4]` and `[1, 100, 96, 96]`, with `onnx_output_names` `["dets", "labels", "masks"]` and `onnx_input_shape [1, 3, 384, 384]`.
  - `logits_slots 4`, `background_slot 3`, `top_k 100`, `mask_downsample_ratio 4`, `resolution 384`, `rfdetr_seg_size small`, `model_class RFDETRSegSmall` and `base_weights RFDETRSegSmall`.
  - `device_manifest_hints`: `stage_type rf_detr_instance_segmentation`, `output_mode instance`, `score_threshold 0.5`, `mask_threshold 0.5`.
  - The trainer logged "ONNX contract OK: boxes [1, 100, 4] logits [1, 100, 4] masks [1, 100, 96, 96] names ['dets', 'labels', 'masks'] (Q=100, num_classes=3 + 1 background slot)".
- **Artifact.** `s3://dda-usecase-reinvent-326334468650-us-west-2/models/training/car-assembly-seg-gray-20261128-051628/car-assembly-seg-gray-20261128-051628/output/model.tar.gz`: 238,138,646 bytes, ETag `f3804519b836bf4bb5e01e2b031e7c03-29`, written 06:20:48 UTC. Its members are `training_metadata.json` (1,447 bytes), `model.onnx` (123,192,164 bytes) and `checkpoint_best_total.pth` (133,905,230 bytes).
- **Open in group 4.** 4.1(b), the colour job, has not been launched; the train-colour step launches it with the same settings. 4.2 for the colour job, and 4.3 and 4.4, follow. Packaging and publishing need their own go. 4.1 and 4.2 are ticked when both jobs are recorded.

### 4.1(b), the colour job: launched (2026-11-28 06:39:48 UTC)

The owner's option-A go covers this launch (relayed again by the parent session at 06:35:34 UTC), with credential method A. The records are in the run directory: `4.1b-color/preflight-20261128T063226Z.txt`, `4.1b-color/20261128T063250Z-check/`, `4.1b-color/colour-images-check.txt`, `4.1b-color/deploy-check-cli-20261128T063927Z.txt`, `4.1b-color/20261128T063929Z-launch/`, `4.1b-color/launch-vs-gray.txt`, `4.1b-color/sourcedir-check.txt` and `4.1b-color/run.log`.

- **Before the launch.**
  - At 06:32:26 UTC the `dda-usw2` session was valid. The TrainingHandler had LastModified 2026-11-28T03:10:31Z, CodeSha256 `agKPgyDIMQ/Za106cvYlOHD2IHIq/vy2CIwZLm0PQMk=` and `PORTAL_RFDETR_SEG_ENABLED = true`, the same as at the grayscale relaunch.
  - The check mode (06:32:50–06:32:56 UTC) and the launch's own prechecks (06:39:30–06:39:33 UTC) passed. The manifest object `labeled/car-assembly-instances-r2-corrected/output.manifest` was unchanged: 2,884,065 bytes, sha256 `fa99f8d58e490c5a74dc150cd52992a512e25228fdbca418925f216175b18444`, 70 lines with 70 distinct source-refs under `assembly-photos/`. No SageMaker job of the model name existed and none was in progress, so the `ml.g5.xlarge` quota of 1 was free. No `tmp-cac-train-*` user existed.
  - The 70 colour images the manifest names are byte-identical to the local files the 4.1-split replay read: each S3 ETag (none multipart) equals the local file's MD5 (06:33:14 UTC). The prefix's 71st key is the 0-byte folder marker `assembly-photos/`.
  - The dataset `11b142b2-…` was listed once with its name, its manifest and 70 images. `POST /datasets/validate-manifest` found it valid with 70 images. `GET /training` listed no record of `car-assembly-seg-color`.
  - The deploy checks were clear: `aws cloudformation describe-stacks` at 06:39:29 UTC, right before the launch, and the launch tool's own checks at 06:39:35 and 06:39:47 UTC. No `EdgeCVPortal*` stack was in progress, none had changed in the last 300 s, and no change set was pending. 20 stacks were `UPDATE_COMPLETE`, and the latest change was `EdgeCVPortalComputeStack` at 03:24:56 UTC (deploy #2). The 22 `REVIEW_IN_PROGRESS` nested-stack shells of 2026-10-22/28 are excluded, as at every earlier check. The parent session reported that none of its runs was deploying.
- **Request.** `POST /training` at 06:39:47 UTC (`10-create-training.json`): the grayscale relaunch's request with `model_name car-assembly-seg-color` and `dataset_manifest_s3` = `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-corrected/output.manifest`. No other field differs (`launch-vs-gray.txt`).
- **Answer: HTTP 201** in 851 ms.
  - Portal training id **`1c59fb7f-fffb-4674-be17-4ccffb923641`**, read as `InProgress`: model `car-assembly-seg-color` 1.0.0, `instance_type ml.g5.xlarge`.
  - SageMaker job **`car-assembly-seg-color-20261128-063947`** (`arn:aws:sagemaker:us-west-2:326334468650:training-job/car-assembly-seg-color-20261128-063947`), created 06:39:47 UTC, `InProgress / Pending`.
  - `DescribeTrainingJob` (`12-sagemaker-describe.json`) shows one `ml.g5.xlarge`, a 60 GB volume and `MaxRuntimeInSeconds 21600`. The image, role, metric definitions, network isolation and output configuration equal the grayscale job's. So do the environment and the hyperparameters, except `MANIFEST_S3`. The output path is `s3://dda-usecase-reinvent-326334468650-us-west-2/models/training/car-assembly-seg-color-20261128-063947`.
  - The job's `sourcedir.tar.gz` holds the same six files as the grayscale job's, byte for byte: `train_rfdetr_seg.py`, `manifest_to_detector_dataset.py`, `dedupe_frames.py`, `_common.py`, `train_rfdetr.py` and `requirements.txt`. Each equals its worktree file; `requirements.txt` is `datasets/detection_training/requirements-rfdetr.txt`, renamed by `build_sourcedir.sh`.
- **Temporary account.** `tmp-cac-train-20261128T063935Z` (sub `b8a19350-9051-70c8-230f-958e7e32f0d4`) was created at 06:39:36 UTC and deleted at 06:39:49 UTC. Read back, `AdminGetUser` gives `UserNotFoundException`, with 0 registry rows for the sub and 0 with the username. The audit log keeps its one entry, `create_training_job`.
- **Poll.** `tools/poll_training_job.py` (read-only) follows the job to its end. The parent session was told the job had started, so that no demo-Portal deploy runs during it.

### 4.2 for 4.1(b): `car-assembly-seg-color-20261128-063947` completed (2026-11-28 07:46:37 UTC)

Polled read-only with `tools/poll_training_job.py`. The records are in `4.1b-color/poll-car-assembly-seg-color-20261128-063947/` in the run directory: `final-describe.json`, `training-log.txt` (913 events), `log-extract.txt`, `training_metadata.json`, `model-tar-members.txt` and `poll-result.json`.

- **Job.**
  - Portal training id `1c59fb7f-fffb-4674-be17-4ccffb923641`, model `car-assembly-seg-color` 1.0.0.
  - SageMaker job `car-assembly-seg-color-20261128-063947`, `Completed / Completed`. Created 06:39:47 UTC; Pending to 06:40:35; image download to 06:44:21; Training 06:44:21–07:46:20; Uploading to 07:46:37, the TrainingEndTime. 3,962 billable seconds on one `ml.g5.xlarge`.
  - The Portal record was read after the end at 4.3's preflight, 2026-11-28 22:39:28 UTC (`aws dynamodb get-item --consistent-read` on `dda-portal-training-jobs`; `4.3/preflight/record-1c59fb7f-fffb-4674-be17-4ccffb923641.json`): `status Completed`, `progress 100`, `completed_at` 07:46:41 UTC, `instance_type ml.g5.xlarge`.
  - CloudWatch log: the stream `car-assembly-seg-color-20261128-063947/algo-1-1795848034` in `/aws/sagemaker/TrainingJobs` (https://us-west-2.console.aws.amazon.com/cloudwatch/home?region=us-west-2#logsV2:log-groups/log-group/$252Faws$252Fsagemaker$252FTrainingJobs/log-events/car-assembly-seg-color-20261128-063947$252Falgo-1-1795848034). SageMaker console: https://us-west-2.console.aws.amazon.com/sagemaker/home?region=us-west-2#/jobs/car-assembly-seg-color-20261128-063947.
- **Training.**
  - The converter read 70 manifest lines: 70 images, 197 boxes, 1 negative, classes `front_fender`, `rear_fender`, `roof`, and 27 scene groups. The splits: train 48 images / 131 instances / 1 negative, valid 11 / 33 / 0, test 11 / 33 / 0. These are the grayscale job's numbers, line for line, and the split of 4.1-split.
  - rfdetr's small-dataset sampler ("48 < 80") drew 80 training samples per epoch, 20 batches of 4, as for the grayscale job. An epoch with its validation pass at full mask resolution took about 137 s, with no OOM.
  - The best EMA validation metric (`__rfdetr_effective_map__`) rose to 0.4630 (epoch 0), 0.7601 (5), 0.9234 (6), 0.9349 (7), 0.9662 (8), 0.9824 (9) and 0.9852 (14).
  - Early stopping (patience 10) ended training after 25 validated epochs (07:42:24 UTC): "did not improve in the last 10 records. Best score: 0.985". The best checkpoint is the EMA one of epoch 14 (`checkpoint_best_total.pth`, 133,905,230 bytes). It was reloaded for the test.
  - The log has no `FATAL:` line.
- **`TEST METRICS`** (one line, the reloaded best checkpoint on the 11 `test` images: 10 Known_Good, 1 Fail_Set; 33 instances): `{"test_map50": 1.0, "test_map50_95": 0.9738073945045471, "test_precision": 1.0, "test_recall": 1.0, "test_mask_map50": 1.0, "test_mask_map50_95": 0.9800935387611389}`. SageMaker's `FinalMetricDataList` carries the same six values. The raw `rfdetr evaluate(test)` line also gives `test/mAP_75 1.0`, `test/mAR 0.9848` and `test/F1 1.0`. **These are the colour M1 numbers of 22.3.**
- **`training_metadata.json`** (from `model.tar.gz`):
  - `num_classes = 3` and `class_names = ["front_fender", "rear_fender", "roof"]`.
  - Three `onnx_output_shapes`: `[1, 100, 4]`, `[1, 100, 4]` and `[1, 100, 96, 96]`, with `onnx_output_names` `["dets", "labels", "masks"]` and `onnx_input_shape [1, 3, 384, 384]`.
  - `manifest_s3` is the corrected colour manifest. Apart from it and `metrics`, every key equals the grayscale job's metadata, including `device_manifest_hints` (`stage_type rf_detr_instance_segmentation`, `output_mode instance`, `score_threshold 0.5`, `mask_threshold 0.5`).
  - The trainer logged "ONNX contract OK: boxes [1, 100, 4] logits [1, 100, 4] masks [1, 100, 96, 96] names ['dets', 'labels', 'masks'] (Q=100, num_classes=3 + 1 background slot)".
- **Artifact.** `s3://dda-usecase-reinvent-326334468650-us-west-2/models/training/car-assembly-seg-color-20261128-063947/car-assembly-seg-color-20261128-063947/output/model.tar.gz`: 238,135,892 bytes, ETag `8035868fefe67f79ded3d4c6f730562b-29`, written 07:46:29 UTC. Its members are `training_metadata.json` (1,446 bytes), `model.onnx` (123,192,164 bytes) and `checkpoint_best_total.pth` (133,905,230 bytes).
- **Same labels and split as the grayscale job.**
  - Labels: this job trained on the corrected colour manifest, sha256 `fa99f8d5…8444`, checked at the launch. The grayscale job's Derived_Manifest was rewritten from that manifest with only the `source-ref`s changed (3.2), and 3.3(a)'s pairwise identity check found 0 failures.
  - Split: the converter's counts above equal the grayscale job's. Both jobs bundle the same converter, byte for byte (`4.1b-color/sourcedir-check.txt`). The 70 colour images in S3 were byte-identical to those of the 4.1-split replay at 06:33 UTC, before the launch, and that replay gives each of the 70 files the same split in both variants.
- **Open in group 4.** 4.3, packaging and publishing both records, needs the owner's go. 4.4, the comparison check, follows it.

## Packaging and publishing (task 4.3)

### 4.3, packaging both records (2026-11-28 23:51 UTC)

The owner's go, relayed by the parent session at 23:50 UTC, with credential method A. The tool is `tools/package_publish_with_temp_admin.py package`, run by `tools/run_4_3.sh`. The records are in the run directory: `4.3/preflight/`, `4.3/20261128T224703Z-package-check/`, `4.3/20261128T235110Z-package/`, `4.3/PACKAGED.json` and `4.3/run.log`.

- **Before.**
  - Read-only, 22:39–22:47 UTC: both training records are `Completed`, with `runtime onnx`, `model_type instance_segmentation`, `detection.detection_arch rf_detr_seg`, `detection.output_mode instance` and the artifacts of 4.2. Neither had `packaged_components` or `published_components`. No `model-*` Greengrass component and no model-registry item (`dda-portal-models`) existed, and the use-case bucket had nothing under `model_artifacts/`.
  - The PackagingHandler (900 s, 3,008 MB, 8 GB `/tmp`, `PORTAL_RFDETR_SEG_ENABLED true`) and the GreengrassPublishHandler run deploy #2's functions asset, CodeSha256 `1cuM9m6tStAwq97T6kIp+tpEfXtAlAAawoOZomsSB1U=`. The deployed `packaging.py` and `greengrass_publish.py`, and the shared layer's `detection_training.py` and `shared_utils.py` (`SharedLayer27DFABF0:10`), are byte-identical to the worktree's.
  - The run's prechecks (23:51:10–23:51:12 UTC) passed. The deploy checks at 23:51:14, 23:51:22 and 23:51:37 UTC were clear: no `EdgeCVPortal*` stack was in progress or had changed in the last 300 s, and no change set was pending. The 22 old `REVIEW_IN_PROGRESS` shells are excluded, as at every earlier check.
- **Requests.** For each record, gray first: `GET /training/{id}` (the model page's load), then `POST /training/{id}/package` with `{"output_mode": "instance"}`, the body the Package Models button sends for a trained Seg record. Each POST was sent once.
- **Answers.**
  - Gray `71005228-95e9-46cb-a67a-d2644bb3b328`: HTTP 200 at 23:51:35 UTC after 13.4 s, "Packaged detection (ONNX) component for 4 target(s)".
  - Colour `1c59fb7f-fffb-4674-be17-4ccffb923641`: HTTP 200 at 23:51:49 UTC after 11.7 s, with the same message.
  - Each record now has `packaged_output_mode instance` and `packaged_components` for `jetson-xavier-jp5`, `jetson-xavier-jp6`, `jetson-xavier-jp7` and `x86_64-cpu`. All four are `packaged` and point at the record's one ZIP. The colour record's `GET` also wrote its `metrics` from SageMaker's final metrics, the six values of 4.2.
  - The PackagingHandler's log shows the two invocations (11.9 s and 11.6 s, at most 645 MB used) with no warning. It logged no ONNX IR rewrite, and the `model.onnx` in each ZIP has the artifact's size, 123,192,164 bytes.
- **Component ZIPs**, in `s3://dda-usecase-reinvent-326334468650-us-west-2/`:

  | Model | ZIP key | Bytes | sha256 | `model.onnx` sha256 |
  |---|---|---|---|---|
  | `car-assembly-seg-gray` | `model_artifacts/model-040e795cd349/040e795cd349_greengrass_model_component.zip` | 113,991,231 | `3694772a5d344b4aa7d142e0bfa302300ce46de8c71e7f0756a3248e9970998c` | `01b50f16b246d96ef715c986b8720e84d352d79afda1be926e36e801ea8ff561` |
  | `car-assembly-seg-color` | `model_artifacts/model-d336c5cd6dfa/d336c5cd6dfa_greengrass_model_component.zip` | 113,988,530 | `f5ea45cf988f7f137912fca5be828109de9fa769b74708347a382c130d32ff7d` | `0997a316855beec289ec8180ac78e34ad1bebe51283bcdd4f09902b06de16c60` |

  Each ZIP has two members, `manifest.json` (1,648 bytes) and `rf_detr_instance_segmentation/model.onnx`. These are the only two objects under `model_artifacts/` after the run.
- **Manifest check** (read-only: each ZIP downloaded to a temporary directory, read and removed). The two `manifest.json` files are identical, and each passes all 17 checks:
  - `detection.output_names` is present and is `["dets", "labels", "masks"]`, the trainer's `onnx_output_names` (Requirement 3.3: the three-class Seg model gives boxes and logits the same shape, `[1, 100, 4]`).
  - The stage type is `rf_detr_instance_segmentation`, and `model.onnx` sits in that directory.
  - `detection`: `layout rf_detr`, `output_mode instance`, `num_classes 3`, `class_names ["front_fender", "rear_fender", "roof"]`, `score_threshold 0.5`, `mask_threshold 0.5`, `top_k 100`, `network_input 384`, `preserve_aspect false`.
  - The stage has `normalize true`, `threshold 0.5`, `output_shape [1, 100, 4]` and `output_shapes [[1, 100, 4], [1, 100, 4], [1, 100, 96, 96]]`. The input shape is `[1, 3, 384, 384]`, `runtime onnx`, `task object_detection`, and `pixel_level_classes.names` is `background` plus the three classes.
- **Temporary account.** `tmp-cac-pkg-20261128T235114Z` (sub `1821e3c0-4021-700a-04e5-566ad99c80ac`) was created at 23:51:14 UTC and deleted at 23:51:50 UTC. Read back, `AdminGetUser` gives `UserNotFoundException`, with 0 registry rows for the sub and 0 with the username. Its two audit entries, `package_components` with `success` for each record, are kept.
- **Not published.** Packaging created no Greengrass component, no model-registry item and no deployment. Publishing needs its own go.

### 4.3, publishing both records (2026-11-29 00:57–00:58 UTC)

The owner's go, relayed by the parent session at 00:56 UTC, was option C of the go request (`4.3/publish-targets.md`): every packaged target for both models, with the body the publish dialog sends. Credential method A. The tool is `tools/package_publish_with_temp_admin.py publish`, run by `tools/run_4_3.sh publish`. The records are in the run directory: `4.3/20261129T005724Z-publish/`, `4.3/PUBLISHED.json`, `4.3/20261129T010114Z-publish-recheck/` and `4.3/run.log`.

- **Before.**
  - The prechecks (00:57:24–00:57:26 UTC) passed. `PACKAGED.json` recorded a passed manifest check for both ZIPs. Both records were packaged as recorded above and had no `published_components`. Both handlers still had CodeSha256 `1cuM9m6tStAwq97T6kIp+tpEfXtAlAAawoOZomsSB1U=`. No Greengrass component of either base name existed, and no registry item `<training_id>-1.0.0`.
  - The deploy checks at 00:57:28, 00:57:35 and 00:57:53 UTC were clear.
  - The GreengrassPublishHandler's log holds two earlier publishes (2026-11-25, Seg-Nano components). In both, the component was `DEPLOYABLE` at the first status read, 2 s after its creation.
- **Requests.** For each record, gray first: `GET /training/{id}`, then one `POST /training/{id}/publish` with `{"component_name": "model-<model name>", "component_version": "1.0.0", "friendly_name": "<model name>"}`. The body has no `targets` field, so every packaged target is published, as the dialog does (`CompilationTab.tsx:409-414`).
- **Answers.**
  - Gray: HTTP 200 at 00:57:51 UTC after 15.6 s. Colour: HTTP 200 at 00:58:07 UTC after 13.3 s. Each said "Published 4 component(s) successfully".
  - In the handler's log every component was `DEPLOYABLE` at its first status read. The invocations took 14.4 s and 13.3 s.
- **Component versions.** All are in Greengrass in us-west-2, account 326334468650, created 2026-11-29 UTC. Each is tagged `dda-portal:managed true`, with the use case, the training id, the model name and the creator's sub.

  | Model | Target | Component and version | ARN | State | Created (UTC) | LocalServer dependency (stored form) | Platform |
  |---|---|---|---|---|---|---|---|
  | `car-assembly-seg-gray` | `jetson-xavier-jp5` | `model-car-assembly-seg-gray-jetson-xavier-jp5` 1.0.0 | `arn:aws:greengrass:us-west-2:326334468650:components:model-car-assembly-seg-gray-jetson-xavier-jp5:versions:1.0.0` | DEPLOYABLE | 00:57:38 | `aws.edgeml.dda.LocalServer.arm64JP5` HARD `>=1.0.0 <2.0.0` | `aarch64` |
  | `car-assembly-seg-gray` | `jetson-xavier-jp6` | `model-car-assembly-seg-gray-jetson-xavier-jp6` 1.0.0 | `arn:aws:greengrass:us-west-2:326334468650:components:model-car-assembly-seg-gray-jetson-xavier-jp6:versions:1.0.0` | DEPLOYABLE | 00:57:41 | `aws.edgeml.dda.LocalServer.arm64JP6` HARD `>=1.0.0 <2.0.0` | `aarch64` |
  | `car-assembly-seg-gray` | `jetson-xavier-jp7` | `model-car-assembly-seg-gray-jetson-xavier-jp7` 1.0.0 | `arn:aws:greengrass:us-west-2:326334468650:components:model-car-assembly-seg-gray-jetson-xavier-jp7:versions:1.0.0` | DEPLOYABLE | 00:57:45 | `aws.edgeml.dda.LocalServer.arm64JP7` HARD `>=1.0.0 <2.0.0` | `aarch64` |
  | `car-assembly-seg-gray` | `x86_64-cpu` | `model-car-assembly-seg-gray-x86-64-cpu` 1.0.0 | `arn:aws:greengrass:us-west-2:326334468650:components:model-car-assembly-seg-gray-x86-64-cpu:versions:1.0.0` | DEPLOYABLE | 00:57:48 | `aws.edgeml.dda.LocalServer.amd64` HARD `>=1.0.0 <2.0.0` | `amd64` |
  | `car-assembly-seg-color` | `jetson-xavier-jp5` | `model-car-assembly-seg-color-jetson-xavier-jp5` 1.0.0 | `arn:aws:greengrass:us-west-2:326334468650:components:model-car-assembly-seg-color-jetson-xavier-jp5:versions:1.0.0` | DEPLOYABLE | 00:57:54 | `aws.edgeml.dda.LocalServer.arm64JP5` HARD `>=1.0.0 <2.0.0` | `aarch64` |
  | `car-assembly-seg-color` | `jetson-xavier-jp6` | `model-car-assembly-seg-color-jetson-xavier-jp6` 1.0.0 | `arn:aws:greengrass:us-west-2:326334468650:components:model-car-assembly-seg-color-jetson-xavier-jp6:versions:1.0.0` | DEPLOYABLE | 00:57:57 | `aws.edgeml.dda.LocalServer.arm64JP6` HARD `>=1.0.0 <2.0.0` | `aarch64` |
  | `car-assembly-seg-color` | `jetson-xavier-jp7` | `model-car-assembly-seg-color-jetson-xavier-jp7` 1.0.0 | `arn:aws:greengrass:us-west-2:326334468650:components:model-car-assembly-seg-color-jetson-xavier-jp7:versions:1.0.0` | DEPLOYABLE | 00:58:00 | `aws.edgeml.dda.LocalServer.arm64JP7` HARD `>=1.0.0 <2.0.0` | `aarch64` |
  | `car-assembly-seg-color` | `x86_64-cpu` | `model-car-assembly-seg-color-x86-64-cpu` 1.0.0 | `arn:aws:greengrass:us-west-2:326334468650:components:model-car-assembly-seg-color-x86-64-cpu:versions:1.0.0` | DEPLOYABLE | 00:58:03 | `aws.edgeml.dda.LocalServer.amd64` HARD `>=1.0.0 <2.0.0` | `amd64` |

- **Recipe check** (read-only, `20261129T010114Z-publish-recheck/`, 01:01 UTC). All 8 recipes pass all 7 checks:
  - The component is `DEPLOYABLE`, and its name and version are right.
  - It has one dependency, on the target's LocalServer: `HARD`, `^1.0.0`, stored as `>=1.0.0 <2.0.0`.
  - The platform is the target's.
  - The artifact is the model's packaged ZIP, with `Unarchive ZIP`.
  - The stored artifact digest equals the ZIP's sha256: gray `3694772a…998c`, colour `f5ea45cf…ff7d`.
  - The Startup script converts `{artifacts:decompressedPath}/<ZIP stem>/` with `--model_version 1.0.0 --model_name <component>`.
  - The account's private components of the two base names are exactly these 8, each with only version 1.0.0.
  - The publish run's own first check failed one item on all 8 components. It compared the dependency with the literal `^1.0.0` that the handler submits, and Greengrass stores the equivalent range `>=1.0.0 <2.0.0`. That check's records are kept as written, with `ok false`: `17-` and `18-*-components.json`, and `PUBLISHED.json`. The tool now accepts both forms, and the re-check above is the result.
- **Registry items** (`dda-portal-models`):
  - `71005228-95e9-46cb-a67a-d2644bb3b328-1.0.0`, created 00:57:51 UTC:
    - `name model-car-assembly-seg-gray`, `version 1.0.0`, `stage candidate`, `training_job_id 71005228-95e9-46cb-a67a-d2644bb3b328`.
    - `dataset_manifest_id` is the Derived_Manifest `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-monochrome/output.manifest`.
    - It holds the 4.2 metrics, `component_arns` for the four targets (the ARNs above) and `deployed_devices []`.
  - `1c59fb7f-fffb-4674-be17-4ccffb923641-1.0.0`, created 00:58:06 UTC:
    - `name model-car-assembly-seg-color`, with the same fields.
    - `dataset_manifest_id` is the corrected colour manifest `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-corrected/output.manifest`.
- **Training records.** Each now has `published_components`: the four entries above, each `status published` with its target, platform, name, version and ARN.
- **Temporary account.** `tmp-cac-pub-20261129T005728Z` (sub `a8b10320-4041-70a4-4fcb-d711860debdf`) was created at 00:57:28 UTC and deleted at 00:58:07 UTC. Read back, `AdminGetUser` gives `UserNotFoundException`, with 0 registry rows for the sub and 0 with the username. Its two audit entries are kept: `publish_greengrass_component`, `success`, `published_count 4`, one per record.
- **Nothing deployed.** Publishing creates no deployment. The newest Greengrass deployment in the account is still `portal-deployment-20261115-221945` on `mic-730ai`: revision 19, created 2026-11-25 22:35:30 UTC, `COMPLETED`.
- **Open points for the owner.** These are recorded on the parent session's instruction, and 20.3's text is not changed.
  1. Both models now have an `x86_64-cpu` component.
     - The Portal sandbox picks a `-x86-64-cpu` component from the registry item (`workflow_model_staging.py:77`, `:130`), and every test run stages the models it can (`workflow_testing.py:1043-1044`).
     - The harness then runs the model on CPU (`test-sandbox/harness/model_staging.py:1-25`). It falls back to the simulated outcome only when the model cannot be staged or loaded (`:623-690`, `:729`).
     - So 20.3's expected result, which rests on "the simulated (mask-less) detections" (`misplaced` / `missing`, `pass = false`), no longer holds as written. The owner decides 20.3's expectations before group 20 runs.
  2. The `jetson-xavier-jp6` and `jetson-xavier-jp7` components cannot be used by a Seg workflow under the deployed Seg floor `{"arm64_jp5":"1.0.4"}`.
     - Workflow packaging refuses any other architecture with `RFDETR_SEG_UNSUPPORTED_ARCH` (`workflow_packaging.py:1125`).
     - The jp6 components also depend on `aws.edgeml.dda.LocalServer.arm64JP6`, which the account does not have.
     - The floor has no `x86_64` entry either, so the `x86_64-cpu` components serve only the sandbox. Their `aws.edgeml.dda.LocalServer.amd64` dependency is not in the account.
     - The owner said on 2026-11-29 (relayed by the parent session) that it is critical for these workflows and models to work on JetPack 7, on a Thor for zone3-riv, and that JP6 is less critical for now. A separate investigation run (workflow `wf_3dcf27b3a9f1043a`) is planning that work. This run planned and changed nothing for it.


## Validity of the comparison (task 4.4)

Checked 2026-11-29 from the recorded launch and job files, locally and read-only, with no AWS or Portal call. The side-by-side output, with the sha256 of each input file, is `4.4/side-by-side.txt` in the run directory.

**The two jobs differ only in dataset and model name** (Requirement 11.2). The two `POST /training` bodies, `4.1a-gray/20261128T051610Z-launch/10-create-training.json` and `4.1b-color/20261128T063929Z-launch/10-create-training.json`, side by side (the two differing fields first):

| Field | Grayscale, 4.1(a) | Colour, 4.1(b) |
|---|---|---|
| `model_name` | `car-assembly-seg-gray` | `car-assembly-seg-color` |
| `dataset_manifest_s3` | `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-monochrome/output.manifest` | `s3://dda-usecase-reinvent-326334468650-us-west-2/labeled/car-assembly-instances-r2-corrected/output.manifest` |
| `usecase_id` | `92e67861-8596-4497-b941-fbc394512528` | `92e67861-8596-4497-b941-fbc394512528` |
| `model_source` | `rf_detr` | `rf_detr` |
| `model_version` | `1.0.0` | `1.0.0` |
| `model_type` | `instance_segmentation` | `instance_segmentation` |
| `detection_arch` | `rf_detr_seg` | `rf_detr_seg` |
| `base_model` | `{kind: published, ref: small}` | `{kind: published, ref: small}` |
| `output_mode` | `instance` | `instance` |
| `instance_type` | `ml.g5.xlarge` | `ml.g5.xlarge` |
| `max_runtime_seconds` | 21600 | 21600 |
| `hyperparameters.rfdetr_seg_size` | `small` | `small` |
| `hyperparameters.resolution` | 384 | 384 |
| `hyperparameters.epochs` | 100 | 100 |
| `hyperparameters.batch` | 4 | 4 |
| `hyperparameters.grad_accum` | 4 | 4 |
| `hyperparameters.lr` | 0.0001 | 0.0001 |
| `hyperparameters.patience` | 10 | 10 |
| `hyperparameters.score_threshold` | 0.5 | 0.5 |
| `hyperparameters.mask_threshold` | 0.5 | 0.5 |

- **The SageMaker jobs** (`final-describe.json` in each poll directory). These are equal: the training image `763104351884.dkr.ecr.us-west-2.amazonaws.com/pytorch-training:2.5.1-gpu-py311-cu124-ubuntu22.04-sagemaker`, the role, the six metric definitions, one `ml.g5.xlarge` with 60 GB, `MaxRuntimeInSeconds 21600`, `sagemaker_program train_rfdetr_seg.py`, and the hyperparameters and environment `BATCH 4`, `EPOCHS 100`, `GRAD_ACCUM 4`, `LR 0.0001`, `ONNX_OPSET 17`, `PATIENCE 10`, `RESOLUTION 384` and `RFDETR_SEG_SIZE small`. The jobs differ in `MANIFEST_S3`, the dataset, and in two S3 paths named after each job: `sagemaker_submit_directory` and the output path. The two submitted `sourcedir.tar.gz` hold the same six trainer files, byte for byte (`4.1b-color/sourcedir-check.txt`).
- **The models' `training_metadata.json`.** Every key except `manifest_s3` and `metrics` is equal, including `num_classes`, `class_names`, the ONNX contract and `device_manifest_hints`.
- **The owner's deviation from Requirement 3.1** (`ml.g5.xlarge` and 21600 s instead of `ml.g4dn.xlarge` and the form's 10800 s; "Owner deviation from Requirement 3.1 for both jobs" above) applies to both jobs, so it is not a difference between the variants.
- **Labels.** The Derived_Manifest was made from the corrected colour manifest by rewriting only the `source-ref`s (3.2). 3.3(a)'s pairwise identity check found the annotations identical on all 70 lines (`3.3/3.3a-check_assembly_manifests.txt`: `derived: 70 lines, 0 failures`; Requirement 11.1).

**3.3(b) reported identical splits.** `3.3/3.3b-check_assembly_manifests.txt` (exit 0) ends with `cross-set split identity: identical`: each of the 70 filenames is in the same split for the grayscale and the colour images, with 27 groups and train 48, valid 11, test 11 ("Split" above). Both jobs' converters logged the same counts: 27 scene groups; train 48 images / 131 boxes / 1 negative, val 11 / 33 / 0, test 11 / 33 / 0 (`log-extract.txt` in each poll directory).

**Result: the comparison is valid.** 4.4 does not hold group 22. Group 22 still needs gates 0.4 and 0.5 and groups 18 to 21.
