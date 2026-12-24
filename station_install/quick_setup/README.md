# Station Quick Setup

One-line, token-authenticated provisioning of a Greengrass edge station from the
Edge CV Portal — no repository checkout and no operator AWS login on the station.

## Flow

1. In the portal (**Devices → Add Device**) an operator registers a device. The
   backend mints a single-use **Setup_Token** (≤90-minute lifetime, only a hash
   stored at rest) and returns a one-line **Setup_Command**:

   ```
   curl -fsSL <api>/quick-setup/bootstrap -o /tmp/dda-qs.sh \
     && echo "<sha256>  /tmp/dda-qs.sh" | sha256sum -c - \
     && sudo bash /tmp/dda-qs.sh --endpoint <api>/quick-setup --token <token>
   ```

2. The operator runs it on the station. `bootstrap.sh`:
   - checks prerequisites (curl/wget, sha256sum, root, supported Ubuntu/arch, ≥2GB free),
   - `POST /quick-setup/bundle` → downloads `setup-bundle.tar.gz`, verifies its
     SHA-256 against the manifest, then extracts and `exec`s `run.sh`.

3. `run.sh` exchanges the token for **scoped, short-lived Provisioning_Credentials**
   (`POST /quick-setup/credentials`), runs the existing `setup_station.sh`
   provisioning logic with those credentials injected as environment variables,
   joins the registered Device_Group, and reports success/failure back to the
   portal (`POST /quick-setup/status`) using a per-registration report secret.

The scripts here are packaged into the Setup_Bundle at deploy time by
`edge-cv-portal/infrastructure/scripts/build-quick-setup-bundle.sh` and served
from the portal artifacts bucket — the station never needs repository access.

## Credential model & the station-provisioning role

`POST /quick-setup/credentials` mints credentials by calling
`sts:AssumeRole` **with a per-device session policy**
(`backend/functions/session_policy.py::build_session_policy`). The effective
permissions are the *intersection* of the assumed role and that session policy.

The credentials are short-lived and issued per device: each exchange serves one
registration, and the credentials last at most 1 hour and never past the setup
token's expiry. The session policy sets these resource scopes:

- The IoT thing and thing-group actions are limited to the registered thing
  name and Device_Group.
- The IoT certificate, policy, endpoint and role-alias actions use
  `Resource: "*"`. The only role-alias action is `iot:DescribeRoleAlias`, and
  the only policy actions are `iot:GetPolicy` and `iot:AttachPolicy`: the
  station writes no IoT policy (see
  [Shared IoT policy preparation](#shared-iot-policy-preparation)).
- The only IAM actions are the read-only `iam:GetRole` and `iam:GetPolicy`, on
  the `GreengrassV2TokenExchangeRole` role and the
  `GreengrassV2TokenExchangeRoleAccess` policy. The station gets no IAM write
  action and no `iam:PassRole` (see
  [Token exchange role preparation](#token-exchange-role-preparation)).
  `setup_station.sh` installs every device with the
  `GreengrassV2TokenExchangeRole` role and the `GreengrassV2IoTThingPolicy` IoT
  policy, so these names are shared by all devices in the account.

Which role is assumed depends on the Use_Case:

- **Cross-account Use_Cases** — the Use_Case account's `DDAPortalAccessRole`
  (its `cross_account_role_arn`), the standard portal cross-account pattern.
- **Same-account Use_Cases** — these are onboarded with the *account root* ARN
  (`arn:aws:iam::<account>:root`) as `cross_account_role_arn`, which is **not
  assumable**. For these the `quick_setup` Lambda instead assumes a dedicated
  **`DDAStationProvisioningRole`** in the portal account.

### `DDAStationProvisioningRole`

- **Created by CDK** in `edge-cv-portal/infrastructure/lib/compute-stack.ts`
  (construct id `StationProvisioningRole`) as part of `EdgeCVPortalComputeStack`
  — it is infrastructure-as-code and provisioned on every `cdk deploy`; there is
  no manual step.
- **Trusted only by the `quick_setup` Lambda role** (`QuickSetupHandlerRole`).
  No other principal can assume it.
- Holds the provisioning **action ceiling**: the station's actions
  (`build_session_policy`: IoT thing/group/cert/policy/endpoint/role-alias,
  `greengrass:TagResource`, `sts:GetCallerIdentity`) plus the IAM and
  role-alias writes of the token exchange role preparation. The Lambda always
  assumes it with a session policy. The station receives the intersection
  with the per-device session policy, which limits the thing and thing-group
  actions to the registered device and holds no IoT policy write. The
  preparation session (the token exchange role and the shared IoT policies)
  gets the intersection with `build_tes_preparation_policy` and stays in the
  Lambda.
- The Lambda receives its ARN via the `QUICK_SETUP_PROVISIONING_ROLE_ARN`
  environment variable and selects it automatically when a Use_Case's
  `cross_account_role_arn` ends in `:root`.

No action is required to enable this for same-account portals beyond deploying
`EdgeCVPortalComputeStack`.

### Token exchange role preparation

Every Greengrass core device in the account gets its AWS credentials from the
`GreengrassV2TokenExchangeRole` role through the
`GreengrassCoreTokenExchangeRoleAlias` IoT role alias. Before it returns the
station's credentials, `POST /quick-setup/credentials` prepares that role
itself (`backend/functions/token_exchange_role.py`). It assumes the same role
as the station's credentials, narrowed by
`session_policy.py::build_tes_preparation_policy` to the role, its access
policy and its role alias, and those credentials never leave the Lambda.

- **Same-account Use_Cases** — the Lambda does what the Greengrass installer
  does when these resources are missing: it creates the role (trusted by
  `credentials.iot.amazonaws.com`), the role alias, and the
  `GreengrassV2TokenExchangeRoleAccess` managed policy, which it attaches to
  the role. Existing resources are left as they are. It then writes the four
  inline policies that `setup_station.sh` writes (`GreengrassComponentS3Access`,
  `CloudWatchLogsPolicy`, `ECRComponentAccess`, `ShadowManagerSyncPolicy`) and
  `BedrockInferenceAccess` (`bedrock:InvokeModel` for the device's Bedrock
  Inference nodes, the statement of the `DDAPortalComponentAccessPolicy`
  managed policy that `setup_station.sh` attaches on a manual install).
- **Cross-account Use_Cases** — `DDAPortalAccessRole` may only write inline
  policies on the role, so the Lambda writes the five inline policies when the
  role exists.

The response's `tes_role_prepared` field tells `run.sh` whether that
succeeded. When it is `true`, `run.sh` passes `DDA_TES_ROLE_PREPARED=1` to
`setup_station.sh`, which then skips its own role policy updates. When it is
`false` (a cross-account role that is missing, or a `DDAPortalAccessRole`
without the inline policy grant), `setup_station.sh` tries the updates itself,
and they end in warnings as before. Any other preparation failure returns
`503 credential_issuance_failed` and leaves the setup token unused, so the
operator can run the setup command again.

Before this change the station's credentials held `iam:CreateRole`,
`iam:AttachRolePolicy`, `iam:PutRolePolicy`, `iam:PassRole` and
`iam:CreatePolicy` on `GreengrassV2TokenExchangeRole*` names, so a setup token
holder could give that role any managed or inline policy, or create a
similarly named role with any trust policy.

### Shared IoT policy preparation

Every Greengrass device certificate in an account and region carries two IoT
policies: `GreengrassV2IoTThingPolicy` and
`GreengrassTESCertificatePolicyGreengrassCoreTokenExchangeRoleAlias`, which
lets the certificate use the token exchange role alias. In the same session,
for a same-account Use_Case, `POST /quick-setup/credentials` prepares both
(`backend/functions/iot_policies.py`):

- a missing thing policy is created with the Greengrass installer's document
  plus the `ShadowManagerHttpsDataPlaneSync` statement that `setup_station.sh`
  adds on a manual install. ShadowManager syncs the portal's named shadows
  over HTTPS with the device certificate, and the installer's document grants
  MQTT only, so without the statement every cloud sync fails with 403;
- an existing thing policy without that statement gets a new default version
  that keeps every statement and appends it (at five versions the oldest
  non-default one is deleted first);
- a missing certificate policy is created with the installer's document.

The response's `iot_policies_prepared` field tells `run.sh` whether that ran.
When it is `true`, `run.sh` passes `DDA_IOT_POLICIES_PREPARED=1` to
`setup_station.sh`, which then skips its own thing policy check. A
cross-account Use_Case reports `false`: `DDAPortalAccessRole` holds no IoT
policy permission, so the station keeps its own check, as on a manual
install. A preparation failure returns `503 credential_issuance_failed` and
leaves the setup token unused.

Before this change the station's credentials held `iot:CreatePolicy`,
`iot:CreatePolicyVersion`, `iot:DeletePolicyVersion` and
`iot:ListPolicyVersions` on the thing policy, so a setup token holder could
change what every device in the account may do, and they lacked the
`iot:GetPolicyVersion` that the station's own shadow statement check reads
first, so a Quick Setup device never got the statement.

## Detected Target_Architecture recording

On a successful run, `run.sh` determines the Station's DDA **Target_Architecture**
via `detect_arch.sh` (`detect_target_architecture`) — one of
`x86_64`, `x86_64_nvidia`, `arm64_cpu`, `arm64_nvidia`, `arm64_jp5`, `arm64_jp6`, or
`arm64_jp7`, or nothing
when it cannot be resolved. Detection is read-only: on Jetson hosts the JetPack
major is read from the L4T release (`/etc/nv_tegra_release`, falling back to the
`nvidia-l4t-core` package version), which distinguishes JetPack 5/6/7 where the
kernel CPU arch (`aarch64`) does not; an `aarch64` host with no L4T at all is
`arm64_nvidia` when its NVIDIA GPUs are supported (see
[ARM64 hosts with an NVIDIA GPU](#arm64-hosts-with-an-nvidia-gpu)) and
`arm64_cpu` otherwise (for example AWS Graviton), while an unsupported L4T
release such as
JetPack 4's R32 is left undetermined; on x86_64 the value is `x86_64_nvidia` when
an NVIDIA GPU runtime is detectable, else `x86_64`. If the architecture cannot be
determined it is simply omitted — provisioning still completes normally.

When a value is determined it is included in the `POST /quick-setup/status`
completion report (`target_architecture`). After the report's authenticated
transition to `completed` succeeds, the `quick_setup` Lambda records that value
(when it is in the fixed set) onto the portal **Devices** table
(`dda-portal-devices`, keyed by `device_id` = IoT Thing name) as
`target_architecture`, so the device is **deployment-gate-ready** without an
admin having to set it manually. This closes the onboarding gap where a
quick-setup device's first architecture-gated deployment (for example a vLLM
model) would otherwise be rejected for a missing architecture.

### ARM64 hosts with an NVIDIA GPU

An `aarch64` host with no L4T is `arm64_nvidia` when `nvidia-smi` lists at least
one NVIDIA GPU and every GPU it lists reports a CUDA compute capability that the
arm64 NVIDIA LocalServer, `aws.edgeml.dda.LocalServer.arm64Nvidia`, carries GPU
code for. The first version supports one capability, 12.1. `detect_arch.sh`
reads `nvidia-smi --query-gpu=compute_cap --format=csv,noheader` and matches each
line exactly against its list `ARM64_NVIDIA_COMPUTE_CAPS`. That list is a copy
of the one in `scripts/build-target-derivation.sh`, which the image is built
for, and `test/backend-test/build_save_pkgs/test_build_target_derivation.py`
fails when the two differ.

- Under WSL2, `nvidia-smi` is `/usr/lib/wsl/lib/nvidia-smi`, which is not on
  root's `PATH`. When `PATH` has no `nvidia-smi`, the helper queries that copy
  (`DETECT_ARCH_WSL_NVIDIA_SMI` names another path).
- A host with an NVIDIA GPU of another capability, or one whose capability
  cannot be read, stays `arm64_cpu`: the image's GPU code does not run on that
  GPU. `setup_station.sh` then writes two lines to its output and its log. They
  name the capability that was read and say that the device is set up for the
  CPU LocalServer.
- A non-Jetson arm64 host with a GPU of a supported capability was recorded as
  `arm64_cpu` until this target existed. It is recorded as `arm64_nvidia` at its
  next quick setup. Its record does not change before that.
- The recorded architecture can be changed on the device's page in the portal
  (**Overview** → **Target Architecture (DDA)** → **Edit**).

The host prerequisites of such a device and the WSL2 reference setup are in the
repository README,
[7.7 ARM64 NVIDIA Devices](../../README.md#77-arm64-nvidia-devices).

### Devices-table write permission

Recording the architecture is the one **net-new IAM permission** in this feature:
the `quick_setup` Lambda role (`QuickSetupHandlerRole`) is granted
`grantWriteData` on the portal Devices table in
`edge-cv-portal/infrastructure/lib/compute-stack.ts`. It is created via CDK
(infrastructure-as-code, applied on every `cdk deploy`) and scoped to the single
portal table the deployment architecture gate reads. The write is **best-effort**:
a Devices-table failure is logged and swallowed so a successful completion still
returns 200, and the recording never touches the registration transition or the
manual admin `PUT /api/v1/devices/{id}` architecture writer (an admin can still
view and override the value after onboarding).

## Host prerequisite checks

Before it installs Greengrass, `setup_station.sh` checks what the host has to
provide, in one block (`Checking host prerequisites (systemd, GPU containers)`).
The block installs and changes nothing.

- **systemd, on every host.** When `/run/systemd/system` is not a directory, the
  script stops: Greengrass is installed as a systemd service. Under WSL2 (a
  kernel release that contains `microsoft`) the message names the setting that
  turns systemd on, `[boot] systemd=true` in `/etc/wsl.conf`.
- **GPU containers, on a host classified `arm64_nvidia`.** The classification is
  the value that `run.sh` passes as `DDA_PLATFORM_VARIANT`, else the script's own
  detection. The script runs `docker run --rm --gpus all <image> nvidia-smi`
  and stops when the command fails. The message names the NVIDIA driver, the
  NVIDIA Container Toolkit and Docker's GPU support, and ends with the command's
  output. The image is
  `nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04@sha256:2ab6381d970b211fb93853796dc6707eb8a72575a375c422b17cf4d8b2641701`:
  the tag with the digest of its manifest list (linux/arm64 and linux/amd64),
  so every host runs the same image. `DDA_GPU_CHECK_IMAGE` in the script's
  environment names another image.
- **WSL2.** The script writes the three settings a device needs there to its
  output and its log: `[general] instanceIdleTimeout=-1` in
  `%UserProfile%\.wslconfig`, no sleep in the Windows power settings, and
  `[boot] systemd=true` in `/etc/wsl.conf`. It reads and changes nothing on the
  Windows side.

A stop ends `setup_station.sh` with `Setup completed with ERRORS`, so `run.sh`
fails the step `Provision station (setup_station.sh)` and reports `failed` to
the portal. `run.sh` writes the script's output to the installation log and not
to the terminal, so the message that names the prerequisite is in that log.

This block and the `arm64_nvidia` detection ran on the reference device, an
arm64 machine with a 12.1 GPU under WSL2, in the device validation of the
`arm64-nvidia-support` spec (its `verification-notes.md`, "16.2 Quick setup").
A second setup on the same host, after the device was deleted in the portal and
registered again, rewrote the device's Greengrass variant and the portal's record.

## Packages for the system Python

A model component's Startup and Shutdown run `/aws_dda/model_convertor.py` and
`/aws_dda/convert_model_cleanup.py` on the host with the system `python3`, which
needs protobuf 3.20 or later and requests for them. `setup_station.sh` installs
both with pip when the system `python3` cannot import them.

Where the distribution manages the system Python's packages (PEP 668: an
`EXTERNALLY-MANAGED` marker beside the standard library, Ubuntu 23.04 and
later), pip refuses a system-wide install. On such a host the script first
installs the distribution's `python3-protobuf` and `python3-requests` with
`apt-get`. When that fails it tries pip as on every other host, and the setup
ends with the warning that model deployments may fail.

## Files

| File            | Purpose                                                              |
|-----------------|---------------------------------------------------------------------|
| `bootstrap.sh`  | Prerequisite checks, bundle download + checksum gate, hands off to `run.sh`. |
| `run.sh`        | Credential exchange, `setup_station.sh` orchestration, status reporting. |
| `detect_arch.sh`| Read-only DDA `Target_Architecture` detection (sourced by `run.sh`). |
| `tests/`        | `bats` shell tests for the scripts.                                 |
