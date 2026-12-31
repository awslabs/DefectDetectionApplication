# deploy-portal.sh test harness

Offline `bats` test harness for the one-command portal deploy orchestrator
(`edge-cv-portal/deploy-portal.sh`). No AWS account or network is required.

## Prerequisites

[Bats](https://github.com/bats-core/bats-core) (Bash Automated Testing System),
version 1.5+ (`registry_enforcement.bats`, `build_fleet_nat.bats`, `setup_account.bats` and the trusted-account, region and usecase/data files call `bats_require_minimum_version 1.5.0` and use `run --separate-stderr`, and `fresh_account_preflight.bats` and `host_preflight.bats` call it too; `harness.bats`, `cdk_context_guard.bats` and `add_usecase_to_data_account.bats` still run on 1.2). Distribution packages can be older; check `bats --version` and install from source if it is below 1.5.

```bash
# macOS
brew install bats-core
# Debian/Ubuntu
sudo apt-get install bats
# From source
git clone https://github.com/bats-core/bats-core.git && cd bats-core && sudo ./install.sh /usr/local
```

Verify with `bats --version`.

## Running

```bash
cd edge-cv-portal/tests
bats harness.bats      # self-tests for the harness itself
bats .                 # run every *.bats file in this directory
```

A CI workflow runs one file of this suite: "Build gate suites" runs `add_usecase_to_data_account.bats`. No workflow runs the other files yet; run the suite locally before changing a deploy script. `harness.bats` and the trusted-account, region, usecase/data, fresh-account preflight and host preflight files scrub the AWS environment themselves in their setup (`portal_scrub_aws_env`) and refuse to run unless the tools resolve to the stubs (`portal_require_stubbed_tools`). None of the files needs Docker: `docker` is stubbed, and the fresh-account preflight tests that need it absent run on a `PATH` without any `docker`.

## Layout

| File | Purpose |
|------|---------|
| `helpers/stub.sh` | Single generic stub backing every stubbed executable. Records each invocation (name, order, `$PWD`, args, selected env vars, stdin) to `$STUB_TRACE` and emits caller-controlled stdout/stderr/exit codes. Serves canned `aws` responses for a clean account (`ecr describe-repositories` and `dynamodb describe-table` find nothing; `s3api head-bucket` finds the component bucket and `s3api create-bucket` creates it), plus opt-in ones while their variable is set: the SSM parameter `/dda-portal/trusted-usecase-account-ids` (`STUB_SSM_TRUSTED_FILE`, `STUB_SSM_TRUSTED_GET_STDERR`, `STUB_SSM_TRUSTED_PUT_STDERR`), `cloudformation get-template` (`STUB_CFN_TEMPLATES_DIR`), missing, refused and per-status stacks (`STUB_CFN_MISSING_STACKS`, `STUB_CFN_DENIED_STACKS`, `STUB_CFN_STACK_STATUSES`), `s3api head-bucket` / `create-bucket` errors (`STUB_S3_HEAD_BUCKET_STDERR`, `STUB_S3_CREATE_BUCKET_STDERR`), existing ECR repositories and DynamoDB tables (`STUB_ECR_REPOSITORIES`, `STUB_DYNAMODB_TABLES`), per-profile accounts and regions (`STUB_AWS_PROFILE_ACCOUNTS`, `STUB_AWS_PROFILE_REGIONS`), the `CDKToolkit` stack's permissions boundary (`STUB_CDKTOOLKIT_BOUNDARY`, `None` when unset), the portal's account-wide names, none of which exists unless named (`STUB_IAM_ROLES`, `STUB_IAM_INSTANCE_PROFILES`, `STUB_S3_FRONTEND_BUCKETS`; `STUB_IAM_DENIED` and `STUB_S3_FRONTEND_HEAD_STDERR` for a failed lookup) and stubs that leave stdin unread (`STUB_IGNORE_STDIN_FOR`). `aws configure export-credentials` always fails. A stubbed `sudo` never runs its command; a Docker package install puts a `docker` stub next to it. `<runtime> build` answers from `STUB_<NAME>_BUILD_STDOUT`, `STUB_<NAME>_BUILD_STDERR` and `STUB_<NAME>_BUILD_EXIT` while one of them is set, so `info` can succeed and the build fail. |
| `test_helper.bash` | `bats` setup helper: builds a temp `bin/` (prepended to `PATH`) with PATH-shadow stubs for `deploy-account-role.sh`, `deploy-auth.sh`, `deploy-infrastructure.sh`, `deploy-frontend.sh`, `configure-bucket-cors.sh` and for `aws`/`node`/`cdk`/`npx`/`docker`; seeds a fake `edge-cv-portal` working tree, which carries the real permissions-boundary, Build Fleet NAT gateway and name suffix helpers that the deploy scripts source; and provides seed + trace-query helpers. |
| `fixtures/trusted-accounts/` | Hand-written stack templates (not synthesized) that grant `sts:AssumeRole` on one account, two accounts (and the same two reordered), the pre-scoping wildcard, or no `DDAPortalAccessRole` at all. |
| `trusted_accounts_helper.bats` | `scripts/portal-trusted-accounts.sh` on its own: the source order (CDK context, `TRUSTED_USECASE_ACCOUNT_IDS`, SSM, the deployed stacks), every fail-closed case, the comparison with the deployed stacks and the create-only store. |
| `trusted_accounts_deploy.bats` | The scripts that use the trusted list: `deploy-portal.sh` single-account (first deploy, re-run, every stop before a step, the store error in the Deployment_Log), the compute redeploys of `deploy-frontend.sh` and `deploy_portal_fixes.sh`, what `deploy-infrastructure.sh` shows without changing the list, and `deploy-auth.sh`'s exported `AWS_PROFILE`. |
| `region_profile.bats` | One region for every call of each deploy script (an exported region before the configured one, a hint when there is none) and `deploy-portal.sh`'s profile and region order. |
| `usecase_data_setup.bats` | UseCase/Data account setup: `npm ci` before the first `npx` call, a bootstrap through that account's own CDK app, and one region throughout. |
| `fresh_account_preflight.bats` | `deploy-portal.sh`'s fresh-account preflight: the Greengrass component artifact bucket (present, absent, refused, unreadable, created concurrently or taken), the RETAIN resources a failed first create of `EdgeCVPortalComputeStack` leaves behind (for each stack state), the container runtime (Docker missing, stopped or refused, `CDK_DOCKER`, `--install-docker`), the usecase topology that runs none of it, and the Docker install instructions and commands per distribution. |
| `host_preflight.bats` | `deploy-portal.sh`'s checks of the machine it runs on: the Node.js version the frontend build needs (the versions in and out of vite's range, an unreadable version, the topologies that build no frontend, and the range pinned to `frontend/package-lock.json`), and the `linux/amd64` probe build on a container daemon that is not x86_64 (with and without an emulator, another build failure, the CDK context files that turn the worker images off, `CDK_DOCKER`). `node --version` and `docker info` answer what a test sets, so the host's Node.js, Docker and architecture do not change an outcome. |
| `harness.bats` | Self-tests proving the harness works offline. |
| `registry_enforcement.bats` | `scripts/portal-registry-enforcement.sh` and three of the deploy scripts that use it: an unset `PORTAL_REGISTRY_ENFORCED` keeps the value the deployed handlers carry, an explicit one wins, a region without a portal is a new install that `deploy-infrastructure.sh` deploys with enforcement on, a deployed portal whose handlers carry no value keeps enforcement off, and a failed lookup of the handlers or of `EdgeCVPortalComputeStack` stops the deploy. |
| `build_fleet_nat.bats` | `scripts/portal-build-fleet-nat.sh` and the two deploy scripts that use it (`deploy-infrastructure.sh` and `infrastructure/deploy_portal_fixes.sh`): an unset `BUILD_FLEET_NAT_GATEWAY` keeps the deployed state (the Build Fleet stack's `BuildNatGatewayId` output), an explicit value wins, a fresh install passes no value, and an unreadable state stops the deploy. |
| `name_suffix.bats` | `scripts/portal-name-suffix.sh` and the scripts that use it (`deploy-portal.sh`, `deploy-infrastructure.sh`, `deploy-frontend.sh`, `infrastructure/deploy_portal_fixes.sh`): a deployed portal keeps its suffix (the `NameSuffix` output of `EdgeCVPortalComputeStack`, none without it), a first deploy in a region takes `-<region>` exactly when one of the four account-wide names is taken, `DDA_NAME_SUFFIX` / `--name-suffix` wins unless it would rename a deployed portal's resources, a failed lookup stops the deploy before any change, and `deploy-portal.sh` hands the value to every step. |
| `cdk_context_guard.bats` | Every script that synthesizes the portal app passes the enforcement context: the pinned set of four scripts, every `cdk bootstrap` naming an app with `-a` or carrying the context itself, `deploy-auth.sh`'s bootstrap and deploy context on a new install, a deployed value and a failed lookup, and the provenance and `Data-plane scoping:` lines of the deploy scripts, for a new install (`true (new install)`) and for a deployed portal whose handlers carry no value (`false (kept from deployed)`). |
| `permissions_boundary.bats` | `scripts/portal-permissions-boundary.sh` (the bootstrap's boundary, none, `DDA_PERMISSIONS_BOUNDARY` and `none`, an unbootstrapped account, a failed lookup) and the four scripts that deploy the portal app passing `-c ddaPermissionsBoundary=<name>` only when the bootstrap has one. |
| `setup_account.bats` | `iam/setup-account.sh`, the administrator's one-time least-privilege setup, against its own stateful fake `aws` (IAM policies, versions and roles) and a recording `cdk`: argument checks, the tags it adds to the KMS keys and network resources of earlier `EdgeCVPortal*` stacks in the Portal Account, the policies each account kind creates with the account and region filled in, the bootstrap with the execution policies, the installer role, re-runs (unchanged, changed and five-version policies), the `DDASageMakerExecutionRole` boundary, `--name-suffix`, `--no-installer-role`, `--dry-run` and a failed or missing `cdk`. It does not use `test_helper.bash`. |
| `sagemaker_role_buckets.bats` | `deploy-account-role.sh single-account` against its own stateful fake `aws`: `DDASageMakerExecutionRole` gets `PortalManagedBucketAccess` (its S3 actions under the `dda-portal:managed` tag condition), the boundary file allows that statement, and a boundary from an earlier release is brought up to the file (kept when equal, the oldest version deleted at five, reported when the identity may not update or read it). |
| `plugin_build_images.bats` | `plugin-build-images/build-and-push.sh`, which builds and pushes the Node Designer's per-architecture plugin build images, against the stub `aws` and `docker`: `arm64_nvidia` is built from `Dockerfile.arm64_jp7` for `linux/arm64` and pushed under its own tag, the other architectures from `Dockerfile.<arch>` as before, all seven without an argument, and an unknown architecture stops before the login. |
| `add_usecase_to_data_account.bats` | `infrastructure/add-usecase-to-data-account.sh`, which adds a use case account to the policy of a Data Account bucket, against its own fake `aws` that keeps each bucket's policy: a read of the policy that is refused, throttled or cut off, an empty answer, and a bucket that does not exist stop the script before it writes, so that a bucket keeps its policy; a bucket whose read answers `NoSuchBucketPolicy` gets a new policy, also where the operator has set the AWS CLI's error format to `json`, `yaml`, `text` or `table`; and a policy that a bucket has keeps its other statements. The three tests that change a policy need `jq`, as the script does, and skip without it. It does not use `test_helper.bash`. |

## Using the harness in a test

```bash
load test_helper

setup()    { portal_harness_setup; portal_scrub_aws_env; portal_require_stubbed_tools; }
teardown() { portal_harness_teardown; }

@test "example" {
  set_account_id "123456789012"
  set_region "us-east-1"
  set_bootstrap_version "21"
  set_cfn_output EdgeCVPortalFrontendStack DistributionDomainName d1.cloudfront.net
  seed_config_file usecase 123456789012          # optional *-config.txt fixture
  stub_exit deploy-infrastructure.sh 1           # make a step fail
  stub_output deploy-frontend.sh "done" ""       # control a step's output

  install_deploy_portal                          # copy the real deploy-portal.sh in
  run bash -c 'cd "$PORTAL_TREE" && ./deploy-portal.sh single-account'

  # assert against the recorded trace
  stub_called deploy-auth.sh
  [ "$(stub_pwd_of deploy-auth.sh)" = "$PORTAL_TREE/infrastructure" ]
  [ "$(stub_order_of deploy-account-role.sh)" = "1" ]
}
```

### Key seed helpers

- `set_account_id <id>` / `fail_identity` — `aws sts get-caller-identity`.
- `set_region <region>` — `aws configure get region` (empty simulates none).
- `set_bootstrap_version <n>` / `unset_bootstrap_version` — SSM bootstrap version.
- `set_cfn_output <stack> <key> <value>` — `aws cloudformation describe-stacks`.
- `set_deployed_enforcement [value ...]` / `fail_lambda_list` — the `PORTAL_REGISTRY_ENFORCED` values `aws lambda list-functions` reports (none = no handler carries one), or a failed lookup. With none, `missing_stacks EdgeCVPortalComputeStack` makes the region a new install; without it the stub answers that the stack exists, a deployed portal.
- `seed_config_file <usecase|data> <account> [key=value ...]` — fake `*-config.txt`.
- `stub_output <name> <stdout> [stderr]`, `stub_exit <name> <code>` — per-step output/exit.
- `portal_scrub_aws_env` — unset every AWS identity, credential, region and deploy input from the caller's shell; `AWS_CONFIG_FILE`/`AWS_SHARED_CREDENTIALS_FILE` `/dev/null`, `AWS_EC2_METADATA_DISABLED=true`, `HOME` and `TMPDIR` in the sandbox.
- `portal_require_stubbed_tools [name ...]` — fail unless `aws`, `node`, `cdk`, `npx`, `docker` and the named tools resolve to the stubs.
- `install_real_if_present <path>` — copy a real script into the fake tree; a file the checkout does not have is skipped.
- `stub_tools_ignore_stdin` — the tool stubs leave stdin unread, so answers piped to a real `deploy-account-role.sh` reach its prompts.
- `trusted_param_absent` / `trusted_param_found <ids>` / `trusted_param_read_fails [error]` / `trusted_param_write_fails [error]` / `trusted_param_value` — the SSM parameter `/dda-portal/trusted-usecase-account-ids`.
- `portal_not_deployed` / `deploy_stack_template <stack> <fixture>` / `deploy_portal_stacks <compute> [<nodedesigner>|-] [<syntheticdata>|-]` / `deny_stack_template <stack>` — the templates `cloudformation get-template` serves.
- `missing_stacks <stack ...>` — `cloudformation describe-stacks` says these do not exist.
- `deny_describe_stacks <stack ...>` / `set_stack_status <stack> <status>` — `describe-stacks` of these stacks is refused (AccessDenied), and what `describe-stacks --query Stacks[0].StackStatus` answers.
- `component_bucket_absent` / `head_bucket_fails <error>` / `create_bucket_fails <error>` — the component artifact bucket's `s3api head-bucket` and `create-bucket` (present, and created, by default).
- `ecr_repositories_exist <name ...>` / `dynamodb_tables_exist <name ...>` — the repositories and tables that exist (none by default).
- `set_profile_account <profile> <id>` / `set_profile_region <profile> <region>` — what `sts` and `configure get region` answer under `AWS_PROFILE=<profile>`.
- `set_cdk_json_context <json>` / `set_cdk_context_json <json>` / `set_user_cdk_json <json>` — the CDK context files.
- `seed_frontend_stack_outputs` — the stack outputs `deploy-frontend.sh` and the Deployment Summary read.

### Key trace-query helpers

`stub_calls`, `stub_called <name>`, `stub_call_count <name>`, `stub_order_of <name>`,
`stub_pwd_of <name>`, `stub_args_of <name>`, `stub_env_of <name>`,
`stub_env_value <name> <VAR>`, `stub_stdin_of <name>`.

Per call, rather than the first call of a name:

- `stub_trace_table` — one row per call: index, name, `$PWD`, args and env (space-joined).
- `stub_call_index <name> <ERE>` / `stub_call_count_matching <name> <ERE>` — the first matching call's index, and how many calls match (the ERE is matched against the space-joined args).
- `stub_call_args_n <n>` / `stub_call_env_n <n>` / `stub_call_env_value_n <n> <VAR>` / `stub_call_pwd_n <n>` / `stub_call_stdin_n <n>` / `stub_call_has_pair <n> <option> <value>` — one call's args, env, `$PWD` and stdin.
- `stub_env_values_all <name> <VAR>` — the value of `VAR` in every call of `<name>` (`<unset>` when not set).
- `stub_regions_used` — the region each regional `aws`/`npx`/`cdk` call would use.
- `output_has_line <text>` / `log_has_line <text>` / `log_line_of <text>` — exact lines of the last `run` output and of `$PORTAL_SANDBOX/deploy.log`.

## Optional npm alias (`deploy:portal`)

The canonical entrypoint is the bash script `edge-cv-portal/deploy-portal.sh`,
matching the existing deploy scripts and the on-device/steering conventions.

There is currently **no portal-root `package.json`** (neither at the repository
root nor under `edge-cv-portal/` — only `edge-cv-portal/frontend` and
`edge-cv-portal/infrastructure` carry their own specialized CDK/build
manifests). Because no suitable root manifest exists, **no npm alias is defined
and none is created**; introducing a manifest solely for an alias is out of
scope (Req 1.1).

If a portal-root `package.json` is ever introduced, add a thin passthrough entry
only — it must carry no behavior of its own:

```jsonc
{
  "scripts": {
    // path is relative to the repository root that holds this package.json
    "deploy:portal": "./edge-cv-portal/deploy-portal.sh"
  }
}
```

Invoke it as:

```bash
npm run deploy:portal -- <TOPOLOGY> [options]
# e.g. npm run deploy:portal -- single-account
```

All deployment behavior stays in `deploy-portal.sh`; the alias is a passthrough.
