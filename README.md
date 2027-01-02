# Defect Detection Application (DDA) - Portal Edition

[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Python](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Docker](https://img.shields.io/badge/docker-%230db7ed.svg?style=flat&logo=docker&logoColor=white)](https://www.docker.com/)

The Defect Detection Application (DDA) is an edge-deployed computer vision solution for quality assurance in discrete manufacturing environments. Originally developed by the AWS EdgeML service team, DDA is now available as an open-source project under the stewardship of the AWS Manufacturing TFC and Auto/Manufacturing IBU.

> **New to DDA?** Watch the [overview video](https://youtu.be/w9OQLEbeSf0), then follow the [video tutorial series](#video-tutorials).
>
> **Agentic operations.** DDA has a built-in Portal assistant and MCP servers for the Portal and the edge devices, so AI agents such as Kiro can work with it under the same permission checks as its web pages: see [Agentic Operations](#agentic-operations).

## Table of Contents

- [Overview](#overview)
- [Agentic Operations](#agentic-operations)
- [Video Tutorials](#video-tutorials)
- [User Guide](#user-guide)
- [Deployment](#deployment)
  - [IAM Permissions for Installation](#iam-permissions-for-installation)
  - [Step 1: Deploy Portal Infrastructure](#step-1-deploy-portal-infrastructure-portal-account)
  - [Step 2: Redeploy the Frontend (Optional)](#step-2-redeploy-the-frontend-optional)
  - [Step 3: Post-Deployment Setup](#step-3-post-deployment-setup)
  - [Step 4: Build the DDA LocalServer Component (Build Fleet)](#step-4-build-the-dda-localserver-component-build-fleet)
    - [JetPack 7 (JP7) Builds](#45-jetpack-7-jp7-builds)
  - [Step 5: Set Up Accounts](#step-5-set-up-accounts)
  - [Step 6: Create UseCase](#step-6-create-usecase)
  - [Step 7: Set Up Edge Devices (Add Device)](#step-7-set-up-edge-devices-add-device)
    - [JetPack 7 (JP7) Devices](#76-jetpack-7-jp7-devices)
    - [ARM64 NVIDIA Devices](#77-arm64-nvidia-devices)
- [Deploy DDA Application to Edge Device](#deploy-dda-application-to-edge-device)
  - [Revise a Deployment](#revise-a-deployment)
- [Devices](#devices)
- [Using the Portal](#using-the-portal)
- [ML Workflow](#ml-workflow)
- [Using ONNX Models](#using-onnx-models)
- [Using LLMs (vLLM)](#using-llms-vllm)
- [Remote Device Access (SSH)](#remote-device-access-ssh)
- [Optional Datasets](#optional-datasets-before-model-training)
- [Inference Results Upload](#inference-results-upload-optional)
- [Edge Device Management](#edge-device-management)
- [Troubleshooting](#troubleshooting)
- [Project Structure](#project-structure)
- [Contributing](#contributing)
- [License](#license)
- [Support](#support)

## Overview

DDA provides real-time defect detection capabilities for manufacturing quality control using computer vision and machine learning. The system runs at the edge using AWS IoT Greengrass, enabling low-latency inference and reducing dependency on cloud connectivity.

### Key Benefits

- **Real-time Processing**: Sub-second inference times for immediate quality feedback
- **Edge Deployment**: Operates independently of cloud connectivity
- **Scalable Architecture**: Supports multiple camera inputs and production lines
- **ML Model Flexibility**: Compatible with various computer vision models
- **Manufacturing Integration**: RESTful APIs for integration with existing systems
- **Portal Management**: Centralized multi-tenant admin portal for managing all deployments
- **Agentic Operations**: A built-in Portal assistant and MCP servers for the Portal and the edge devices let AI agents work with DDA under the same permission checks as its web pages

### Portal Features

| Feature | Description |
|---------|-------------|
| **Data Management** | Browse & upload training images to S3 |
| **Data Accounts** | Centralized management of cross-account data access with dropdown selection |
| **Labeling** | Create Ground Truth labeling jobs (classification & segmentation) |
| **Manifest Transformation** | Auto-transform Ground Truth manifests to DDA-compatible format |
| **Training** | SageMaker training with AWS Marketplace algorithm and manifest validation |
| **Compilation** | Compile models for edge (x86-64, ARM64) |
| **Components** | Manage Greengrass components |
| **Builds** | Build and publish the DDA LocalServer component (JP5, JP6, JP7, ARM64_NVIDIA, AMD64, AMD64_NVIDIA) on ephemeral or dedicated build compute |
| **Build Fleet** | Launch, start, stop, and terminate dedicated build servers (PortalAdmin only) |
| **Deployments** | Deploy LocalServer, models, and workflows to edge devices, revise a device's deployment, optional Inference Uploader |
| **Inference Uploader** | Automatically upload inference results from edge devices to S3 |
| **Devices** | Register devices with a one-line setup command (Add Device) and monitor IoT Greengrass devices |
| **Settings** | Portal configuration, Data Accounts, Build Infrastructure and Assistant settings (PortalAdmin only) |
| **Assistant** | Chat panel on every page: answers from the User Guide, looks things up and proposes changes that the user confirms, as the signed-in user |
| **MCP Server** | Model Context Protocol endpoint for MCP clients such as Kiro: 190 tools, of which the 100 mutating ones are offered only after an administrator turns them on |

## Agentic Operations

> **Video:** [Module 14: MCP support](https://youtu.be/8CWPi96EpcY) · **User guide:** [24. MCP support](docs/user-guide/24-mcp-support.md), [25. The assistant](docs/user-guide/25-assistant.md)

DDA can be operated by AI agents as well as through its web pages. The Portal has a built-in assistant and serves a Model Context Protocol (MCP) endpoint for MCP clients such as Kiro IDE and Kiro CLI, and the LocalServer on an edge device can serve one too. On the Portal, and on an edge device with local login or token authentication, an agent works with the credential of the user it acts for. Every tool call goes through the same role and permission checks as the matching web page, and nothing changes without the user's confirmation or an administrator's opt-in.

| | Portal assistant | Portal MCP server | Edge MCP server |
|---|---|---|---|
| **What it is** | A chat panel on every Portal page, for every role except DataLabeler-only accounts | An MCP endpoint of the Portal: one URL for every tool, and one per view (data, models, devices, workflows, admin) | An MCP endpoint (`POST /mcp`) of the LocalServer on an edge device |
| **How you use it** | Open the panel and ask; it answers with the Bedrock model chosen under Settings → Bedrock Configuration | Connect an MCP client and sign in with your Portal account through the Portal's Cognito user pool (remote OAuth; no stdio package) | Connect an MCP client through a port forward, which works on every device, or, if the device has token authentication (TLS on port 5443), over the device's network ([Connect to the device](docs/edge-mcp-server.md#connect-to-the-device)) |
| **Tools** | The Portal MCP server's tool catalog, called inside the Portal as you, plus the User Guide (answers cite the section used) and the next step on the end-to-end path | 190: 90 read-only and 100 mutating (they create, change or delete something), 31 of them destructive | 73: 47 read-only and 26 mutating, 14 of them destructive |
| **Changes** | Non-destructive changes only, each shown as a card you confirm before it runs; destructive tools (deletions, cancellations, deployments and the like) are never proposed | Mutating tools are listed and accepted only while an administrator has `mcpMutatingToolsEnabled` on; a destructive one also needs its target repeated in `confirm` | Mutating tools are listed and accepted only while `McpMutatingToolsEnabled` is on, and accepted only for a local sign-in with the Operator, UseCaseAdmin or PortalAdmin role; a destructive one also needs `confirm` |
| **By default** | On, with its actions on | Deployed with the Portal, mutating tools off | Off on every device |
| **Recorded in** | Portal Audit Logs, channel **Assistant** | Portal Audit Logs, channel **MCP** | The device's LocalServer log (`mcp.access` records) |

Each of them can be switched off through configuration:

- **Portal assistant.** A PortalAdmin turns the assistant, or only its actions, off under Settings → Assistant, without a deploy ([19.4](docs/user-guide/19-settings.md#194-assistant)). To remove it from a deployed Portal, destroy `EdgeCVPortalAssistantStack`, deploy again with `DEPLOY_ASSISTANT=false` (CDK context `deployAssistant=false`), then run `./deploy-frontend.sh` so the frontend no longer shows the panel, as described in [Deploying and removing the assistant stack](edge-cv-portal/ADMIN_GUIDE.md#deploying-and-removing-the-assistant-stack).
- **Portal MCP server.** Its mutating tools stay off until an administrator sets the CDK context `mcpMutatingToolsEnabled`. To remove the server, destroy `EdgeCVPortalMcpStack` and deploy again with `DEPLOY_MCP_SERVER=false`, the two steps in [Enabling and disabling the MCP stack](edge-cv-portal/ADMIN_GUIDE.md#enabling-and-disabling-the-mcp-stack).
- **Edge MCP server.** `McpServerEnabled` turns the server on for one device and `McpMutatingToolsEnabled` its mutating tools. Both are LocalServer component settings, `"false"` by default, changed through a deployment ([Enable it on a device](docs/edge-mcp-server.md#enable-it-on-a-device)). On a device with neither token authentication nor local login (off by default), the read-only tools need no sign-in, like the device's own API, so turn on local login before the MCP server if reads should need one ([Open-access devices](docs/edge-mcp-server.md#open-access-devices)).

No assistant runs on the edge device. Its MCP server provides tools, and an MCP client, such as Kiro on your computer, calls them.

## Video Tutorials

The DDA video tutorial series on YouTube has an overview video and one video per module. Where this README covers the same topic, the third column links to that section; the last column links to the matching pages of the [User Guide](#user-guide).

Watch the full playlist: [Defect Detection Application - Learning Series](https://www.youtube.com/playlist?list=PLDTkDYXAuWR4).

| Module | Video | Related README section | User guide |
|--------|-------|------------------------|------------|
| Overview | [Overview](https://youtu.be/w9OQLEbeSf0) | [Overview](#overview) | [1. Getting started](docs/user-guide/01-getting-started.md) |
| Module 0 | [Portal Setup](https://youtu.be/HtH_4zT23Fo) | [Step 1: Deploy Portal Infrastructure](#step-1-deploy-portal-infrastructure-portal-account) | [2. Use Cases](docs/user-guide/02-use-cases.md), [19. Settings](docs/user-guide/19-settings.md) |
| Module 1 | [Device Setup](https://youtu.be/PFdFycCQXA0) | [Step 7: Set Up Edge Devices (Add Device)](#step-7-set-up-edge-devices-add-device) | [15. Devices](docs/user-guide/15-devices.md) |
| Module 2 | [Labeling](https://youtu.be/pxSoAIOLp18) | [Labeling](#labeling) | [4. Labeling](docs/user-guide/04-labeling.md) |
| Module 3 | [Workflows](https://youtu.be/vpL62wIT218) | - | [8. Workflows](docs/user-guide/08-workflows.md) |
| Module 4 | [Custom Node Designer](https://youtu.be/si5gOzzPhn0) | - | [10. Node Designer](docs/user-guide/10-node-designer.md), [17. Plugin Review](docs/user-guide/17-plugin-review.md) |
| Module 5 | [Synthetic Data](https://youtu.be/n-egAmfZiJw) | - | [5. Synthetic Data](docs/user-guide/05-synthetic-data.md) |
| Module 6 | [Build Servers](https://youtu.be/ZNJBk94Ucjo) | [Step 4: Build the DDA LocalServer Component (Build Fleet)](#step-4-build-the-dda-localserver-component-build-fleet) | [12. Builds](docs/user-guide/12-builds.md), [18. Build Fleet](docs/user-guide/18-build-fleet.md) |
| Module 7 | [Deployments](https://youtu.be/FTYq8aql-CU) | [Deploy DDA Application to Edge Device](#deploy-dda-application-to-edge-device) | [13. Deployments](docs/user-guide/13-deployments.md) |
| Module 8 | [Devices](https://youtu.be/r8nz33LQPoc) | [Devices](#devices) | [15. Devices](docs/user-guide/15-devices.md) |
| Module 9 | [Training Models](https://youtu.be/azKIaPPlhZM) | [Training](#training) | [6. Training](docs/user-guide/06-training.md), [7. Models](docs/user-guide/07-models.md) |
| Module 10 | [Prompt Tuning](https://youtu.be/ZnxGwMxCB1M) | - | [9. Workflow Tuning](docs/user-guide/09-workflow-tuning.md) |
| Module 11 | [User Access](https://youtu.be/_HDKtKvft3c) | [3.2 Create Portal Admin User](#32-create-portal-admin-user) | [20. User Manager](docs/user-guide/20-user-manager.md) |
| Module 12 | [Edge Software](https://youtu.be/pInKqoADn2c) | [Edge Device Management](#edge-device-management) | [22. Device web UI](docs/user-guide/22-device-web-ui.md), [23. Quality Station HMI](docs/user-guide/23-station-hmi.md) |
| Module 13 | [Dashboards](https://youtu.be/wTwUSNUQbac) | - | [14. Workflow dashboards](docs/user-guide/14-workflow-dashboards.md) |
| Module 14 | [MCP support](https://youtu.be/8CWPi96EpcY) | [Agentic Operations](#agentic-operations) | [24. MCP support](docs/user-guide/24-mcp-support.md), [25. The assistant](docs/user-guide/25-assistant.md) |

## User Guide

The [User Guide](docs/user-guide/README.md) has one page per section of the system, with screenshots and an explanation of every field and value, written around the blue-plates example. Start with the [guide index](docs/user-guide/README.md) for the end-to-end path and the role table.

| Portal | | Edge |
|--------|--|------|
| [1. Getting started](docs/user-guide/01-getting-started.md) | [13. Deployments](docs/user-guide/13-deployments.md) | [22. Device web UI](docs/user-guide/22-device-web-ui.md) |
| [2. Use Cases](docs/user-guide/02-use-cases.md) | [14. Workflow dashboards](docs/user-guide/14-workflow-dashboards.md) | [23. Quality Station HMI](docs/user-guide/23-station-hmi.md) |
| [3. Data Management](docs/user-guide/03-data-management.md) | [15. Devices](docs/user-guide/15-devices.md) | [26. Using with NVIDIA Spark Laptops with Webcams under Windows and WSL](docs/user-guide/26-nvidia-spark-laptop-webcams.md) |
| [4. Labeling](docs/user-guide/04-labeling.md) | [16. Debug log](docs/user-guide/16-debug-log.md) | |
| [5. Synthetic Data](docs/user-guide/05-synthetic-data.md) | [17. Plugin Review](docs/user-guide/17-plugin-review.md) | |
| [6. Training](docs/user-guide/06-training.md) | [18. Build Fleet](docs/user-guide/18-build-fleet.md) | |
| [7. Models](docs/user-guide/07-models.md) | [19. Settings](docs/user-guide/19-settings.md) | |
| [8. Workflows](docs/user-guide/08-workflows.md) | [20. User Manager](docs/user-guide/20-user-manager.md) | |
| [9. Workflow Tuning](docs/user-guide/09-workflow-tuning.md) | [21. Audit Logs](docs/user-guide/21-audit-logs.md) | |
| [10. Node Designer](docs/user-guide/10-node-designer.md) | [24. MCP support](docs/user-guide/24-mcp-support.md) | |
| [11. Components](docs/user-guide/11-components.md) | [25. The assistant](docs/user-guide/25-assistant.md) | |
| [12. Builds](docs/user-guide/12-builds.md) | | |

## Deployment

### Architecture Overview

DDA supports both single-account and multi-account architectures:

**Single-Account** (Recommended for Getting Started)
- All components in one AWS account
- Simplest setup and management
- Deployed end to end by one command, `./deploy-portal.sh single-account`, which also creates the `DDASageMakerExecutionRole` (it runs `./deploy-account-role.sh single-account` as its first step)

**Multi-Account** (Recommended for Production)
- Separates Portal, UseCase, and Data accounts
- Better security and governance
- Requires cross-account IAM roles, created by running `./deploy-portal.sh usecase` in the UseCase account and `./deploy-portal.sh data` in the Data account (see [Step 5](#step-5-set-up-accounts))

#### Architecture Components

```
Portal Account          UseCase Account         Data Account (Optional)
┌──────────────┐       ┌──────────────┐        ┌──────────────┐
│ CloudFront   │       │ SageMaker    │        │ S3 Buckets   │
│ API Gateway  │──────▶│ Greengrass   │◀──────▶│ (Training    │
│ Cognito      │ STS   │ IoT Core     │        │  Data)       │
│ DynamoDB     │       │ S3 Buckets   │        │              │
└──────────────┘       └──────────────┘        └──────────────┘
```

**Portal Account** - Central management hub
- DDA Portal web interface, user authentication and RBAC
- Training and compilation job orchestration

**UseCase Account** - ML workflow execution
- SageMaker training jobs, model compilation for edge deployment
- Greengrass component management
- Can be the same as Portal Account for single-account setups

**Data Account** (Optional) - Centralized data storage
- Training datasets and inference results from edge devices

### Prerequisites

- AWS CLI configured, with a region: a default region (`aws configure`) or `AWS_REGION` (`deploy-portal.sh` also takes `--region <region>`)
- Credentials for an IAM role with the DDA installer permissions. An administrator user is not needed: see [IAM Permissions for Installation](#iam-permissions-for-installation)
- Node.js 20.19 or a later 20.x, or 22.12 or later (what the frontend's build tool, vite, runs on), and Python 3.11+
- AWS CDK: `npm install -g aws-cdk`
- Docker, with its daemon running and reachable by your user, and on an arm64 host able to build `linux/amd64` images (see [Docker](#docker) below)
- [AWS Marketplace subscription](https://aws.amazon.com/marketplace/pp/prodview-j72hhmlt6avp6) (in UseCase Account — see below)

> `deploy-portal.sh` (Step 1.2) checks the AWS CLI, your credentials, the region, Node.js and its version, CDK and Docker before it changes anything, as well as `linux/amd64` image builds when the Docker daemon is not x86_64, and stops when the account/region is not bootstrapped (or its bootstrap version is below 21), naming the administrator setup `iam/setup-account.sh` (see [IAM Permissions for Installation](#iam-permissions-for-installation)). With `--allow-admin-bootstrap` it runs a plain `cdk bootstrap` instead, which gives the CloudFormation execution role `AdministratorAccess`. It takes the region from `--region`, else `AWS_REGION` / `AWS_DEFAULT_REGION`, else the CLI's default region, and every step deploys to that region. For the `single-account` topology it also creates the Greengrass component artifact bucket if it is absent (see [Component artifact bucket](#component-artifact-bucket)) and stops if a previous failed deploy left a retained resource behind that would collide on create. It does not check the Marketplace subscription or the API Gateway CloudWatch Logs role from Step 1.1.

#### Docker

Docker is needed at **synthesis** time, not only at deploy time: the compute stack stages a Lambda layer asset (`ImagingLayer`) and builds a Lambda container image by shelling out to `docker`. Without it the run fails while synthesizing the CDK app — during the `auth` step, before anything is deployed — with:

```
«FailedToBundleAsset» Failed to bundle asset EdgeCVPortalComputeStack/ImagingLayer/Code/Stage
Error: spawnSync docker ENOENT
```

On Ubuntu, install from Docker's official repository (it carries the buildx plugin that CDK image assets use). On Debian, use `debian` in place of `ubuntu` in both URLs and `$VERSION_CODENAME` as the codename:

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
  https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

On RHEL/Fedora/Amazon Linux: `sudo dnf install -y docker` (older Amazon Linux 2: `yum`). Avoid the snap build of Docker — its confinement blocks bind mounts from arbitrary paths, and CDK bundling bind-mounts the asset staging directory into the container.

Then enable the daemon and grant your user access:

```bash
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

Group membership only applies to a **new** login session, so start a fresh shell (or run `newgrp docker`) and confirm with `docker info` before deploying. A `permission denied` on `/var/run/docker.sock` means the group change has not taken effect in your current shell; that is a different failure from Docker being missing entirely.

If you build with another container runtime through CDK's `CDK_DOCKER` variable (for example `CDK_DOCKER=finch`), `deploy-portal.sh` checks that command instead of `docker`.

`./deploy-portal.sh --install-docker` performs the install above automatically (from the Ubuntu or the Debian repository, whichever matches the host). It needs root or `sudo` and a recognized distribution, and it is opt-in by design — the default is to stop with instructions rather than install system packages on your host unasked.

**On an arm64 host** (AWS Graviton, Windows on Arm under WSL2, Apple silicon) Docker also has to build `linux/amd64` images. The portal's Lambdas are x86_64, and the Grounded-SAM worker is a container image that `cdk deploy` builds on your machine, so its build steps run through an emulator. Docker Desktop has one built in. With Docker Engine, register QEMU's:

```bash
docker run --privileged --rm tonistiigi/binfmt --install amd64
```

The registration lasts until the next reboot (under WSL2, until WSL restarts), so repeat it then. `deploy-portal.sh` builds a one-step `linux/amd64` image before it changes anything, and stops with these instructions when that fails with `exec format error`; `deploy-infrastructure.sh` run on its own does not check. Under emulation the first build of the worker image is slow (about 19 minutes on an AWS Graviton instance); later deploys reuse the image in ECR until `backend/grounded-sam-worker/` changes. To deploy without the image, set `"deployGroundedSamWorker": false` in `infrastructure/cdk.json`: Grounded-SAM pre-labeling and the prompt-tuning preview then report failures, and a worker that is already deployed is deleted.

The Lambda layers need no emulator. Their wheels are downloaded for x86_64 on any host, by the host's `pip` or, without one, by `pip` in the bundling image.

#### Component artifact bucket

The compute stack configures, but never creates, the Greengrass component artifact bucket `dda-component-<region>-<account-id>`: it applies a CORS configuration and a staging lifecycle rule to it for the static image pin upload flow. That bucket normally comes into existence as a side effect of publishing a Greengrass component with GDK, so an account that has never published one does not have it, and the deploy fails partway through `EdgeCVPortalComputeStack` with `The specified bucket does not exist`.

`deploy-portal.sh` creates the bucket when it is absent and leaves it untouched when your account already owns it. It stops, creating nothing, when the name belongs to another account or when it cannot tell (the check is `aws s3api head-bucket` with `--expected-bucket-owner <account-id>`, repeated right after a create). The publish scripts apply the same rule through `scripts/s3-bucket-owner-guard.sh`: because the name is predictable from your account id, anyone could create it first in another account, so every S3 call against it asserts `ExpectedBucketOwner` and a bucket of that name that your account does not own is a hard error (`SECURITY ERROR: S3 bucket ownership conflict`). Never work around that error by adopting the existing bucket; report it to your security contact. The bucket is deliberately **not** managed by CDK: GDK owns it, and in an established account it holds live component artifacts, so putting it under CloudFormation's delete lifecycle would risk the component artifact store. To create it by hand instead:

```bash
# every region except us-east-1 requires the LocationConstraint
aws s3api create-bucket --bucket "dda-component-<region>-<account-id>" \
  --region "<region>" --create-bucket-configuration "LocationConstraint=<region>"

# us-east-1 must NOT pass --create-bucket-configuration
aws s3api create-bucket --bucket "dda-component-us-east-1-<account-id>" --region us-east-1
```

#### Retrying a failed first deploy

A failed *initial* create of a stack leaves it in `ROLLBACK_COMPLETE`, which CloudFormation will not update; the next `cdk deploy` deletes that stack and creates it again. Resources whose removal policy is `RETAIN` are kept by the rollback and are no longer part of the stack, and `EdgeCVPortalComputeStack` has three with fixed names: the ECR repository `dda-detector-export` and the DynamoDB tables `dda-portal-edge-credentials` and `dda-portal-account-sync`. The next attempt then fails at changeset validation with `already exists`, and because each attempt re-creates them before failing further in, every rollback leaves them behind again.

`deploy-portal.sh` detects this before synthesis (when the compute stack does not exist yet, or is in `ROLLBACK_COMPLETE`, `ROLLBACK_FAILED` or `REVIEW_IN_PROGRESS`) and prints the cleanup commands for the ones it finds, but does not run them; deleting AWS resources is left to you:

```bash
aws ecr delete-repository --repository-name dda-detector-export --region "<region>"
# add --force if it holds images; that deletes those images
aws dynamodb delete-table --table-name dda-portal-edge-credentials --region "<region>"
aws dynamodb delete-table --table-name dda-portal-account-sync --region "<region>"
# deleting a table deletes its items; after a failed first deploy both are empty
```

The rollback also keeps the stack's KMS key for those two tables (description `DDA Portal: encryption at rest for dda-portal-edge-credentials and dda-portal-account-sync...`). It has no fixed name, so it does not block the retry; once the tables it encrypted are deleted you can schedule its deletion with `aws kms schedule-key-deletion`.

> **Important: AWS Marketplace Subscription Required**
> 
> The DDA training algorithm is an AWS Marketplace product. You must subscribe **in the UseCase Account** (the account where SageMaker runs) before creating training jobs.
> 
> 1. Sign in to the **UseCase Account** AWS Console
> 2. Go to [AWS Marketplace - DDA Algorithm](https://aws.amazon.com/marketplace/pp/prodview-j72hhmlt6avp6)
> 3. Click **Continue to Subscribe** → **Accept Terms**
> 4. Wait for the subscription to become active (usually a few minutes)
> 
> For multi-account setups, the subscription must be in the UseCase Account (where SageMaker runs), not the Portal Account or Data Account.

### IAM Permissions for Installation

Installing DDA does not need an administrator user. An administrator does a one-time setup in each account (create the policies, bootstrap CDK with them, create an installer role); the person installing DDA then runs every step with the installer role. The policy documents are in [`edge-cv-portal/iam/`](edge-cv-portal/iam/).

#### Roles involved

| Role | Created by | Purpose |
|------|------------|---------|
| Installer role (for example `DDAInstaller`) | An administrator, once per account | Runs the deploy scripts and the CLI commands in this README. Its direct calls are listed in [What each step needs](#what-each-step-needs) |
| CDK deploy, file-publishing and image-publishing roles (`cdk-hnb659fds-<name>-role-<account>-<region>`) | `cdk bootstrap` | The CDK CLI assumes them: the deploy role starts the CloudFormation deployments, the publishing roles upload the Lambda code and the container image |
| CloudFormation execution role (`cdk-hnb659fds-cfn-exec-role-<account>-<region>`) | `cdk bootstrap` | Creates, updates and deletes the DDA resources. A plain `cdk bootstrap` attaches `AdministratorAccess` to it, so bootstrap with the DDA execution policies instead (below) |

The installer role does not use the CDK lookup role: the DDA CDK apps make no context lookups. `cdk deploy` and `cdk diff` print that the current credentials could not be used to assume the lookup role and then proceed with the installer's own permissions; that warning is expected. When a deploy fails, the CDK CLI also tries to read CloudTrail for the cause, which the installer policy does not allow: read the failed resource's reason in the stack events instead.

#### Policy files

`iam/setup-account.sh` fills in `ACCOUNT_ID` and `REGION`; if you create a policy by hand, replace them first. The ARNs use the `aws` partition.

| Account | File in `edge-cv-portal/iam/` | Policy name | Attach to |
|---------|-------------------------------|-------------|-----------|
| Portal (also single-account) | `portal-installer-policy.json` | `dda-installer-portal` | Installer role |
| Portal (also single-account) | `portal-cfn-execution-iam-policy.json`, `portal-cfn-execution-app-policy.json`, `portal-cfn-execution-platform-policy.json`, `portal-cfn-execution-network-policy.json` | `dda-cfn-exec-portal-iam`, `dda-cfn-exec-portal-app`, `dda-cfn-exec-portal-platform`, `dda-cfn-exec-portal-network` | CloudFormation execution role, through `cdk bootstrap` |
| UseCase | `usecase-installer-policy.json` | `dda-installer-usecase` | Installer role |
| UseCase | `usecase-cfn-execution-policy.json` | `dda-cfn-exec-usecase` | CloudFormation execution role, through `cdk bootstrap` |
| Data | `data-installer-policy.json` | `dda-installer-data` | Installer role |
| Data | `data-cfn-execution-policy.json` | `dda-cfn-exec-data` | CloudFormation execution role, through `cdk bootstrap` |
| Portal (also single-account) | `portal-permissions-boundary-policy.json` | `dda-portal-permissions-boundary` | Permissions boundary of the CloudFormation execution role (through `cdk bootstrap --custom-permissions-boundary`) and of every role the portal app creates |
| Portal (also single-account) | `sagemaker-execution-boundary-policy.json` | `dda-sagemaker-execution-boundary` | Permissions boundary of `DDASageMakerExecutionRole`: the installer can create that role and write its inline policies only with it |
| Any | `cdk-bootstrap-policy.json` | `dda-cdk-bootstrap` | Optional: a separate bootstrap role, if an administrator does not run `cdk bootstrap` (not the installer role) |
| UseCase (the Portal Account in single-account) | AWS managed policy `AWSMarketplaceManageSubscriptions` | - | Installer role, for the Marketplace subscription only |

The Portal execution policy is split into four files because IAM limits a managed policy to 6,144 characters.

The Portal execution policies manage KMS keys and EC2 network resources (VPCs, subnets, route tables, internet gateways, NAT gateways, Elastic IPs, security groups, VPC endpoints) only when they carry the tag `dda-portal:managed=true`, the tag the portal already uses for its buckets and core devices. The portal stacks create every key and network resource with that tag, and the execution role can create one only with the tag in the create request. It can add EC2 tags only while creating a resource or to a resource that already has the tag, so it cannot take over another network resource by tagging it. No deploy can remove the tag: both policies deny `ec2:DeleteTags` and `kms:UntagResource` for `dda-portal:managed`, so a template without the tag (an older version of the portal) fails instead of leaving resources the policies no longer let it manage. KMS is weaker: to create a key with tags, KMS requires `kms:TagResource` on every key in the account and Region, so the execution role can still add `dda-portal:managed=true` to another key and then manage it. On an account deployed before these conditions, `iam/setup-account.sh` first adds the tag to the KMS keys and network resources of the `EdgeCVPortal*` stacks, as the administrator; a deploy that changes an untagged one is refused. IAM Access Analyzer reports `apigateway:TagResource` and `apigateway:UntagResource` in `portal-cfn-execution-app-policy.json` as unknown actions. Keep them: API Gateway checks `apigateway:TagResource` when CloudFormation creates the stage of the MCP server's HTTP API, and the deploy fails without it. An account set up before the Build Fleet NAT gateway option must run `iam/setup-account.sh portal` again before it turns the gateway on ([Build Fleet NAT gateway](edge-cv-portal/ADMIN_GUIDE.md#build-fleet-nat-gateway)).

**Permissions boundary (Portal Account).** `iam/setup-account.sh portal` bootstraps CDK with `dda-portal-permissions-boundary` as the permissions boundary of the CloudFormation execution role. That boundary lets a role be created, or given a boundary, only with the same boundary, so every role the portal app creates carries it: the deploy scripts read the boundary from the `CDKToolkit` stack and pass `-c ddaPermissionsBoundary=dda-portal-permissions-boundary`, and `bin/app.ts` puts it on every role. Within it a role can use only the AWS services the portal uses. It can change only the portal's own roles, policies and instance profile, and pass only the portal's roles. It cannot create IAM users or access keys or remove a boundary. The one exception is the devices' `GreengrassV2TokenExchangeRole`, which Quick Setup or the Greengrass installer creates without a boundary. A role inside the boundary can still use those services on any resource in the account; its own policies decide which. To upgrade an install, run `iam/setup-account.sh portal` again, then deploy: CloudFormation adds the boundary to every role. `DDA_PERMISSIONS_BOUNDARY=<policy name>` (or `none`) overrides the name the deploy scripts read. The UseCase and Data accounts do not use a boundary yet.

#### One-time setup (administrator)

Run [`edge-cv-portal/iam/setup-account.sh`](edge-cv-portal/iam/setup-account.sh) once in each account and region, as an administrator, with that account's kind: `portal` (also a single-account install), `usecase` or `data`.

```bash
cd edge-cv-portal
# The user or role that assumes the installer role, for example an IAM Identity Center role
./iam/setup-account.sh portal --installer-principal "<principal-arn>" --region "<region>"
```

The script:

1. Fills the account and region into the policy files. In the Portal Account it first tags the KMS keys and network resources of the `EdgeCVPortal*` stacks `dda-portal:managed=true`, which the execution policies require.
2. Creates the policies, or adds a new default version when a document changed. That covers the execution policies, the installer policy and, in the Portal Account, the `DDASageMakerExecutionRole` permissions boundary. It also puts that boundary on a `DDASageMakerExecutionRole` left by an earlier install.
3. Bootstraps CDK with the execution policies instead of `AdministratorAccess`.
4. Creates the `DDAInstaller` role, trusting `--installer-principal`, and attaches the installer policy. An existing role keeps its trust policy.

Re-running it is safe. `--dry-run` prints the calls that change anything instead of making them, and `--help` lists the other options. For a second region in the same account, pass `--name-suffix` (for example `--name-suffix -eu-west-1`) so that region gets its own policies, then attach the second installer policy to the same installer role. That run also updates the account's one `dda-portal-permissions-boundary`, which must allow the second region's role names ([A second region in the same account](#a-second-region-in-the-same-account)); the first region's policies need no change.

For the Marketplace subscription (the UseCase Account, or the Portal Account in single-account), attach the AWS managed policy `AWSMarketplaceManageSubscriptions` to the installer role, subscribe, then detach it.

With IAM Identity Center, use a permission set with the same customer managed policies instead of the `DDAInstaller` role.

- **Bootstrap before the first deploy.** A plain `cdk bootstrap` would give the execution role `AdministratorAccess`, so `deploy-portal.sh`, `infrastructure/deploy-auth.sh` and `deploy-account-role.sh` no longer run one. On an account or region that is not bootstrapped (or is below version 21), they stop and name `iam/setup-account.sh`. To bootstrap with `AdministratorAccess` anyway, run `deploy-portal.sh` with `--allow-admin-bootstrap`, or set `DDA_ALLOW_ADMIN_BOOTSTRAP=1` for the other two. A later `cdk bootstrap` keeps the execution policies unless you pass new ones.
- **Already bootstrapped with `AdministratorAccess`?** Run `iam/setup-account.sh`: its bootstrap replaces it.
- **The execution role is shared.** Every CDK app that deploys to the same account and region with the default bootstrap qualifier uses it, so after the setup those apps get only the DDA policies. Give DDA its own accounts, or add those apps' policies with more `--cloudformation-execution-policies` options.
- **Data bucket names.** If you give `deploy-portal.sh data` data bucket names (`--data-buckets`), the Data stack sets each bucket's policy. Before you run `iam/setup-account.sh data`, replace `DATA_BUCKET_NAME` in `data-cfn-execution-policy.json` with those buckets, one ARN each. Otherwise leave it: it matches no bucket, and the portal sets the bucket policies when you onboard each use case. The stack replaces a bucket's whole policy, so it drops statements already on the bucket, and a later update of the Data stack drops the ones the portal added.
- **Bootstrapping without an administrator.** `cdk-bootstrap-policy.json` lists what `cdk bootstrap` needs, for a separate bootstrap role. Treat that role as privileged: it can write the inline policies of the `cdk-hnb659fds-*` roles, which the installer assumes. It attaches to the bootstrap roles only `ReadOnlyAccess`, `AWSCloudFormationReadOnlyAccess` (both used by the bootstrap template) and policies named `dda-cfn-exec-*`, so a plain `cdk bootstrap` rolls back with it; delete the `CDKToolkit` stack and run `iam/setup-account.sh`. Only an administrator creates the `dda-cfn-exec-*` policies: neither the installer policies nor the execution policies allow it.

#### What each step needs

Every `cdk deploy` goes through the CDK roles. The table lists the calls each step makes with the installer role itself; the installer policy files allow these calls, except where a row says otherwise, and no others.

| Step | Account | Calls made with the installer role |
|------|---------|------------------------------------|
| [1.1](#11-configure-cloudwatch-logs-for-api-gateway) API Gateway logging role | Portal | `iam:CreateRole` and `iam:GetRole` on `APIGatewayCloudWatchLogsRole`, `iam:AttachRolePolicy` (only `AmazonAPIGatewayPushToCloudWatchLogs`), `iam:PassRole` to API Gateway; `apigateway:GET` and `apigateway:PATCH` on the account settings |
| [1.2](#12-deploy-the-portal-with-one-command) preflight checks | Portal | `ssm:GetParameter` on `/cdk-bootstrap/hnb659fds/version`, `/dda-portal/trusted-usecase-account-ids`, `/dda-portal/detector-export-image` and the three LocalServer floor parameters, `/dda-portal/layout-check-min-local-server-versions`, `/dda-portal/rfdetr-seg-min-local-server-versions` and `/dda-portal/nibbler-inference-min-local-server-versions` (the CDK app reads the last four when it is synthesized); `ssm:PutParameter` on the trusted list; `cloudformation:DescribeStacks` and `cloudformation:GetTemplate` on the `EdgeCVPortal*` stacks and `CDKToolkit`; `s3:ListBucket` and `s3:CreateBucket` on `dda-component-<region>-<account>`; `ecr:DescribeRepositories` and `dynamodb:DescribeTable` on the three retained resources; on a first deploy in the region, `iam:GetRole` on `DDAStationProvisioningRole` and `dda-build-role`, `iam:GetInstanceProfile` on `dda-build-role` and `s3:ListBucket` on `dda-portal-frontend-<account>` (whether another region of the account already uses these names, see [A second region in the same account](#a-second-region-in-the-same-account)) |
| 1.2 `account-role` step | Portal | `iam:GetRole` on `DDASageMakerExecutionRole`, and `iam:GetPolicy` and `iam:GetPolicyVersion` on its boundary (the step reports a boundary older than this release, which an administrator updates with `iam/setup-account.sh portal`); `iam:CreateRole` and `iam:PutRolePolicy` on `DDASageMakerExecutionRole` only while it carries the `dda-sagemaker-execution-boundary` permissions boundary (after a region change, an administrator updates its trust policy); `iam:CreatePolicy` and `iam:GetPolicy` on `DDAPortalComponentAccessPolicy`; for `Greengrass_ServiceRole`: `iam:CreateRole`, `iam:GetRole`, `iam:AttachRolePolicy` (only `AWSGreengrassResourceAccessRolePolicy`) and `iam:PassRole` to Greengrass; `greengrass:GetServiceRoleForAccount` and `greengrass:AssociateServiceRoleToAccount` |
| 1.2 `auth`, `infrastructure` and `frontend` steps, [Step 2](#step-2-redeploy-the-frontend-optional) | Portal | `sts:AssumeRole` on the CDK deploy and publishing roles; `cloudformation:DescribeStackResources` on the `EdgeCVPortal*` stacks (the CDK CLI reads the failed resources when a deploy fails); `lambda:ListFunctions` (reads the deployed `PORTAL_REGISTRY_ENFORCED` value) and, where no function carries one, `cloudformation:DescribeStacks` on `EdgeCVPortalComputeStack` (reads whether the region has a portal yet); `cloudformation:DescribeStacks` on `EdgeCVPortalBuildFleetStack` (reads whether the Build Fleet NAT gateway is on); `apigateway:GET` on the API's authorizers; `s3:ListBucket`, `s3:PutObject` and `s3:DeleteObject` on `dda-portal-frontend-<account>` (`dda-portal-frontend-<account><suffix>` in a second region); `cloudfront:CreateInvalidation` |
| [3.2](#32-create-portal-admin-user) first PortalAdmin | Portal | `cognito-idp:AdminCreateUser`, `cognito-idp:AdminSetUserPassword` and `cognito-idp:AdminGetUser` on the user pool; `dynamodb:PutItem` and `dynamodb:GetItem` on `dda-portal-user-roles`. `backfill_portal_registry.py` also uses `cognito-idp:ListUsers` |
| [4.1](#41-one-time-setup) build alerts (optional) | Portal | `sns:Subscribe` on `dda-portal-build-alerts` |
| [5.1](#51-usecase-account-required) `deploy-portal.sh usecase` | UseCase | `sts:AssumeRole` on the CDK deploy and file-publishing roles; `ssm:GetParameter` on the bootstrap version; the `Greengrass_ServiceRole` calls listed above |
| 5.1 trust the UseCase Account | Portal | The trusted-list `ssm:GetParameter` and `ssm:PutParameter`, `cloudformation:GetTemplate`, then the 1.2 deploy |
| [5.2](#52-data-account-optional-for-multi-account) `deploy-portal.sh data` | Data | `sts:AssumeRole` on the CDK deploy and file-publishing roles; `ssm:GetParameter` on the bootstrap version |
| Marketplace subscription | UseCase | `AWSMarketplaceManageSubscriptions`, in the AWS Console |
| Tag an existing bucket for a use case ([1.2](#12-deploy-the-portal-with-one-command) note) | Bucket owner | `s3:TagResource` and `s3:PutBucketAbac` on that bucket. Not in the files, because the bucket names are yours |
| Steps 4, 6 and 7, deployments | - | Nothing: the portal's own roles do this work, and devices use the setup token |

#### What the execution policies allow

CloudFormation can create, change and delete only the resource types the DDA stacks use, and only under DDA's names where a resource has one:

- **IAM:** roles named `EdgeCVPortal*` (the names CloudFormation generates for the portal stacks) and each stack's fixed-name roles (`DDAStationProvisioningRole` and `dda-build-role` in the Portal Account, also with a `-<suffix>` for a second region of the account, the six `DDA*` roles of the UseCase stack, the two of the Data stack); managed policies named `EdgeCVPortal*` or `DDAPortalComponentAccessPolicy`; the `dda-build-role` instance profile, also with a `-<suffix>`. In the Portal Account it can put a permissions boundary on the portal's roles, and only `dda-portal-permissions-boundary`. It attaches only `AWSLambdaBasicExecutionRole`, `AmazonSSMManagedInstanceCore`, `AmazonEventBridgeFullAccess` and its own `EdgeCVPortal*` policies, passes roles only to the services that use them, and creates only the ECS and API Gateway service-linked roles (on a new account, the first deploy creates them).
- **Read-only checks:** the `/cdk-bootstrap/hnb659fds/version` parameter, which CloudFormation resolves with this role, and the checks CloudFormation runs before a deployment (IAM account summary, Lambda account settings, service quotas, the CDK staging bucket's configuration).
- **Named resources:** `dda-portal-*` tables, queues, topics, Firehose streams, schedules and `/dda-portal/*` parameters; `dda-portal-*` and `EdgeCVPortal*` alarms; `dda-portal-*` and `edgecv-portal-telemetry-*` buckets; `EdgeCVPortal*` and `dda-*` Lambda functions; `dda-*` ECR repositories, ECS clusters, CodeBuild projects and state machines; `dda_*` IoT rules; `dda-*` and `EdgeCVPortal*` EventBridge rules; `/dda/*`, `/dda-portal/*` and `/aws/kinesisfirehose/dda-portal-*` log groups; `EdgeCVPortal*` nested stacks.
- **Without a DDA name to scope by** (limited to the deploy region where the service is regional): API Gateway APIs, the Cognito user pool, the CloudFront distribution, KMS keys, Lambda layers and event source mappings, ECS task definitions, CloudWatch Logs deliveries and resource policies, and the VPC networking.
- **Not allowed:** reading or writing table items or bucket objects (other than the CDK assets it deploys), launching instances, and changing any other named resource.

These policies keep CloudFormation to what DDA deploys. In the Portal Account the permissions boundary (above) also limits the roles a deploy creates: a template can still give an `EdgeCVPortal*` role any inline policy, but the role can use only what the boundary allows. The UseCase and Data accounts have no boundary yet, so there anyone who can use the installer role can deploy a template that creates a DDA role with any inline policy. Grant the installer role only to the people who install and update DDA.

The files match the stacks in this version of the repository. If a later version needs an action they do not list, the deploy stops with a stack event that says the `cdk-hnb659fds-cfn-exec-role` is not authorized to perform that action: add it to the matching `dda-cfn-exec-*` policy (`aws iam create-policy-version --set-as-default`) and deploy again. `teardown-portal.sh` and the maintenance scripts in `edge-cv-portal/scripts/` are not covered.

### Step 1: Deploy Portal Infrastructure (Portal Account)

> **Video:** [Module 0: Portal Setup](https://youtu.be/HtH_4zT23Fo) · **User guide:** [1. Getting started](docs/user-guide/01-getting-started.md)

#### 1.1 Configure CloudWatch Logs for API Gateway

```bash
# 1. Create IAM role for API Gateway CloudWatch Logs
aws iam create-role \
  --role-name APIGatewayCloudWatchLogsRole \
  --assume-role-policy-document '{
    "Version": "2012-10-17",
    "Statement": [{
      "Effect": "Allow",
      "Principal": {"Service": "apigateway.amazonaws.com"},
      "Action": "sts:AssumeRole"
    }]
  }'

# 2. Attach the AWS managed policy API Gateway uses to write logs
aws iam attach-role-policy \
  --role-name APIGatewayCloudWatchLogsRole \
  --policy-arn arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs

# 3. Get the role ARN and set it in API Gateway, in the region you deploy the portal to
ROLE_ARN=$(aws iam get-role --role-name APIGatewayCloudWatchLogsRole --query 'Role.Arn' --output text)
aws apigateway update-account \
  --patch-operations op=replace,path=/cloudwatchRoleArn,value=$ROLE_ARN \
  --region <REGION>
```

> **Note**: The role is created once per AWS account; the API Gateway setting is per region. If `aws apigateway get-account --region <REGION>` already shows a `cloudwatchRoleArn`, skip this step.

#### 1.2 Deploy the Portal with One Command

Run the orchestrator from the `edge-cv-portal` directory with the Portal Account's credentials. It deploys the whole portal end to end:

```bash
cd edge-cv-portal
./deploy-portal.sh single-account
```

`deploy-portal.sh` checks the prerequisites (AWS CLI, credentials, region, Node.js, CDK, Docker) and for resources a failed first deploy left behind, resolves the trusted UseCase account list (see below), ensures the Greengrass component artifact bucket exists, bootstraps CDK in the account/region if needed, prints the resolved account, region and log path, and then runs the existing deployment scripts in this order:

1. `./deploy-account-role.sh single-account` — IAM roles and policies (`DDASageMakerExecutionRole`, `DDAPortalComponentAccessPolicy`, `Greengrass_ServiceRole`)
2. `infrastructure/deploy-auth.sh` — the Cognito `EdgeCVPortalAuthStack`
3. `./deploy-infrastructure.sh` — the main CDK stacks (`cdk deploy --all`). On a new install a second `cdk deploy` follows for the workflow debug and telemetry stacks, which attach to the authorizer of the API that the first one creates
4. `./deploy-frontend.sh` — generates `config.json` from the stack outputs, builds and publishes the React frontend, and redeploys the compute stack with the CloudFront domain

Each step's output is shown on the terminal and written to `edge-cv-portal/deploy-portal-<UTC-timestamp>.log` (override with `--log-file <path>`). If a step fails, the command stops, prints `Deployment failed at step: <name>` and the log path, and rolls nothing back; fix the cause and re-run the same command. When every step succeeds it prints a **Deployment Summary** with the Portal URL (the CloudFront domain), the created role ARNs and each step's outcome.

**Trusted UseCase accounts.** The portal's Lambda roles may assume `DDAPortalAccessRole` only in the accounts on the portal's trusted UseCase account list; the same list decides whose `DDASageMakerExecutionRole` may pull the detector-export image and which accounts may send messages to the portal's device queues. A single-account setup needs nothing here: on a first deploy (no list configured, no portal deployed yet) `deploy-portal.sh` uses the Portal Account ID and stores it in the SSM parameter `/dda-portal/trusted-usecase-account-ids`, never overwriting an existing parameter. Every run resolves the list once, before any step, from the first of: the CDK context value `trustedUseCaseAccountIds` (in `infrastructure/cdk.json`, `infrastructure/cdk.context.json` or `~/.cdk.json`), `TRUSTED_USECASE_ACCOUNT_IDS`, the SSM parameter, and the list the deployed portal stacks grant; on a deployed portal it never falls back to the Portal Account ID. It prints the list and its source before the first step, with a `⚠️  <stack>: removes <ids>` line when the deploy drops an account the deployed stacks trust and a `⚠️  <stack>: adds <ids> (the portal may then assume their DDAPortalAccessRole)` line when it trusts a new one, writes both to the log and shows the list in the Deployment Summary (`Trusted accounts:`). When the list cannot be determined (an SSM or CloudFormation read error, a value that is not 12-digit account IDs, or deployed stacks that grant different lists), it stops before any step and prints the commands that set the list. The SSM parameter is not part of any stack, and it is where a multi-account list is kept: to trust a UseCase Account, see [5.1 UseCase Account](#51-usecase-account-required). Anyone who can write the parameter decides, at the next deploy, which accounts' `DDAPortalAccessRole` the portal may assume, so restrict `ssm:PutParameter` on it to the administrators who deploy the portal.

Useful options (`./deploy-portal.sh --help` lists them all):

- `--profile <name>` / `--region <region>` — AWS CLI profile and region for all steps (env: `AWS_PROFILE`, `AWS_REGION`)
- `--sso` — enable SSO on the auth stack; export `SSO_METADATA_URL` (and optionally `SSO_PROVIDER_NAME`, `COGNITO_DOMAIN_PREFIX`) first, see [edge-cv-portal/infrastructure/SSO_SETUP.md](edge-cv-portal/infrastructure/SSO_SETUP.md)
- `--install-docker` — install Docker automatically when it is missing, instead of stopping with instructions. Needs root or `sudo` and a recognized distribution (env: `PORTAL_DEPLOY_INSTALL_DOCKER`)
- `--non-interactive` — never prompt (for CI). The `single-account` topology needs no further inputs:

  ```bash
  ./deploy-portal.sh single-account --non-interactive
  ```
- `--name-suffix <suffix>` — the suffix of the portal's account-wide names in this region, for example `-eu-west-1`, or `none` (env: `DDA_NAME_SUFFIX`). You rarely need it: see the next paragraph

##### A second region in the same account

A portal can run in several regions of one account, one portal per region. Four of the portal's resource names are account-wide, not regional: the IAM roles `DDAStationProvisioningRole` and `dda-build-role`, the `dda-build-role` instance profile and the frontend bucket `dda-portal-frontend-<account>` (bucket names are global). A second region cannot create them again, so its portal adds a suffix to all four, for example `DDAStationProvisioningRole-eu-west-1` and `dda-portal-frontend-<account>-eu-west-1`. Every other portal resource is regional and keeps its name.

You do not have to choose the suffix. On a first deploy in a region, `deploy-portal.sh` (and `deploy-infrastructure.sh` run on its own) checks the four names before it changes anything: when one of them already exists in the account, the region's portal uses `-<region>`; when all four are free, it uses no suffix, so the first region keeps the names an existing install has. Every later deploy in that region keeps the suffix it deployed with: `EdgeCVPortalComputeStack` records it in its `NameSuffix` output, and no output means no suffix. The deploy prints the decision (`Name suffix: ...`), and the Deployment Summary shows it.

```bash
cd edge-cv-portal
./deploy-portal.sh single-account --region us-east-1   # first region: no suffix
./deploy-portal.sh single-account --region eu-west-1   # second region: -eu-west-1
```

- `--name-suffix <suffix>` (or `DDA_NAME_SUFFIX`) chooses the suffix of a first deploy: a hyphen, then lowercase letters and digits joined by single hyphens, at most 31 characters. `none` asks for no suffix. The deploy refuses a value that differs from the suffix of the portal already deployed in that region, because CloudFormation would replace the four resources and a running build server would lose its instance profile.
- When it cannot read the stack or check a name (credentials, permissions), the deploy stops before any change and asks you to set `DDA_NAME_SUFFIX`.
- With least-privilege installation, an administrator first runs `iam/setup-account.sh portal --name-suffix -<region> --region <region>` for the second region (see [IAM Permissions for Installation](#iam-permissions-for-installation)); this release's policy files allow the suffixed names.
- The API Gateway logging setting of [1.1](#11-configure-cloudwatch-logs-for-api-gateway) is per region: in the new region, run only its step 3 (`aws apigateway update-account ... --region <region>`), because the role already exists.
- A `cdk deploy` or `cdk diff` you run by hand in a region whose portal has a suffix must pass `-c nameSuffix=<suffix>`; without it CloudFormation tries to go back to the account-wide names and the update fails with "already exists".
- The UseCase and Data stacks (`deploy-portal.sh usecase` and `data`) keep their fixed role names, one set per account.
- `deploy-account-role.sh single-account` reuses the account's `DDASageMakerExecutionRole`, `DDAPortalComponentAccessPolicy` and `Greengrass_ServiceRole`, and associates the Greengrass service role in the new region. Run by an administrator, it also points the `DDASageMakerExecutionRole` trust policy at the new region's SageMaker Ground Truth account (the installer role cannot change it and reports that).

**Manual path (advanced).** The four scripts above remain runnable on their own, in the same order, from `edge-cv-portal/` (`deploy-auth.sh` from `edge-cv-portal/infrastructure/`). Use them to repeat a single step, e.g. `./deploy-frontend.sh` after a frontend change. When you skip the orchestrator on an account/region that is not bootstrapped yet, have an administrator run `iam/setup-account.sh` first (see [IAM Permissions for Installation](#iam-permissions-for-installation)), or, for `AdministratorAccess` on the execution role, bootstrap it from `edge-cv-portal/`: `cdk bootstrap aws://<ACCOUNT_ID>/<REGION>`. There is no `cdk.json` in that directory, so the CLI bootstraps that environment without synthesizing the portal app; run from `infrastructure/`, it would synthesize the app first, which fails until `npm ci` has run there and the trusted UseCase account list is set. On an account that has never published a Greengrass component, also create the component artifact bucket first (see [Component artifact bucket](#component-artifact-bucket)): `deploy-infrastructure.sh` does not create it. `deploy-auth.sh` and `deploy-infrastructure.sh` synthesize the whole portal app, so set the list before you run them: the SSM parameter `/dda-portal/trusted-usecase-account-ids` (a first `./deploy-portal.sh single-account` creates it; or `aws ssm put-parameter --name /dda-portal/trusted-usecase-account-ids --type String --value <ACCOUNT_ID> --region <REGION>`), `TRUSTED_USECASE_ACCOUNT_IDS` (that run only), or the CDK context value `trustedUseCaseAccountIds`; without one they stop with `ComputeStack requires a non-empty trustedUseCaseAccountIds list`. `deploy-frontend.sh` resolves the list the same way as `deploy-portal.sh` and, when none is configured, uses the list the deployed portal stacks grant. `deploy-infrastructure.sh` has no such fallback: it deploys the list the CDK app reads (the CDK context value, `TRUSTED_USECASE_ACCOUNT_IDS`, then the SSM parameter) and prints it first, with the same `⚠️` lines for each account the deploy removes or adds. `deploy-infrastructure.sh` handles the npm install and `cdk deploy` for you. Run on their own, the scripts use `AWS_REGION` (or `AWS_DEFAULT_REGION`) when set, otherwise the CLI's default region; `deploy-auth.sh` also takes `--region`.

> **Registry enforcement and allowed buckets.** Production deployments run with the Portal_Identity registry enforced, and a new install starts that way. A portal that was deployed with enforcement off keeps it off until you turn it on: `PORTAL_REGISTRY_ENFORCED=true ./deploy-infrastructure.sh`, after the role of each account in the plan of `edge-cv-portal/backfill_portal_registry.py` has been reviewed, the plan applied and the accounts verified (the script prints a warning whenever the value it resolves for a deploy is not `true`). Independently of that flag, the portal reads and writes S3 only in each use case's **allowed buckets** — its configured S3 bucket, its Data Account bucket, and the **Additional S3 buckets** a UseCaseAdmin allows (Use Cases → Edit → Allowed buckets, or "Allow for this use case" in Data Management). A bucket must be tagged `dda-portal:managed=true` (`aws s3control tag-resource --account-id ACCOUNT_ID --resource-arn arn:aws:s3:::BUCKET --tags Key=dda-portal:managed,Value=true`, plus `aws s3api put-bucket-abac --bucket BUCKET --abac-status Status=Enabled` for a bucket reached through a cross-account role) **before** a use case is created with it or allows it; buckets created through the portal are tagged, ABAC-enabled and allowed automatically. See `edge-cv-portal/ADMIN_GUIDE.md`, "Use case buckets and Additional S3 buckets", "Backfilling the registry" and "The enforcement flag".

**What gets deployed:** CloudFront, API Gateway, Cognito, DynamoDB, Lambda functions, S3 buckets, IAM roles.

**Save the CDK outputs:** `ApiUrl` (`EdgeCVPortalComputeStack`), `DistributionDomainName` (`EdgeCVPortalFrontendStack`), and `UserPoolId`, `UserPoolClientId`, `AuthConfig` (`EdgeCVPortalAuthStack`). The Deployment Summary prints the Portal URL (`https://` + `DistributionDomainName`), and the stack outputs printed during each `cdk deploy` are recorded in the deploy log, `edge-cv-portal/deploy-portal-<UTC-timestamp>.log`.

### Step 2: Redeploy the Frontend (Optional)

`deploy-portal.sh` already built and published the frontend as its last step. To redeploy only the frontend later (for example after changing it), run:

```bash
cd edge-cv-portal
./deploy-frontend.sh
```

This automatically generates `config.json` from CDK stack outputs, builds the React app, uploads to S3, and invalidates CloudFront cache.

It then redeploys the compute stack with the trusted UseCase account list from the CDK context, `TRUSTED_USECASE_ACCOUNT_IDS` or the SSM parameter `/dda-portal/trusted-usecase-account-ids`, else the list the deployed portal stacks grant (see [Trusted UseCase accounts](#12-deploy-the-portal-with-one-command)). It never substitutes the Portal Account ID, and when the list cannot be determined it stops before it builds, uploads or deploys anything.

### Step 3: Post-Deployment Setup

#### 3.1 Shared Components

The portal shares the following Greengrass components with UseCase accounts:

- **LocalServer** - Core DDA inference component. The backend container packages the **NVIDIA Triton Inference Server**, which loads compiled models and serves inference; the GStreamer pipeline calls into Triton via the `emltriton` plugin. The portal deploy does not create it: build it with Build Fleet in [Step 4](#step-4-build-the-dda-localserver-component-build-fleet) before you create a UseCase, because a variant with no published version is not shared.
- **InferenceUploader** - Optional component for uploading inference results to S3

These are automatically shared when you create a UseCase in the portal. The UseCase creation also provisions the `DDAPortalComponentAccessPolicy` required by edge devices.

#### 3.2 Create Portal Admin User

> **Video:** [Module 11: User Access](https://youtu.be/_HDKtKvft3c) · **User guide:** [20. User Manager](docs/user-guide/20-user-manager.md)

Self sign-up is off, so you create the first PortalAdmin by hand with the AWS CLI, using credentials for the portal account. Two things make it a working admin:

- **Its global row in the Portal_Identity registry**, the DynamoDB table `dda-portal-user-roles`. This row is what grants PortalAdmin. A new install runs with `PORTAL_REGISTRY_ENFORCED` on, where an account without the row is refused every route; the row also grants PortalAdmin on a portal that runs with it off.
- **The `custom:role=PortalAdmin` attribute.** The portal UI reads it to decide which pages to show; without it the admin gets a Viewer UI with no User Manager and none of the Builds, Build Fleet, or Settings pages that Step 4 uses. With enforcement on it grants nothing. Never grant or change a role by editing `custom:role` (for example with `admin-update-user-attributes`); use the User Manager.

Registry background: [ADMIN_GUIDE.md, "Portal Users and Privilege (Portal_Identity Registry)"](edge-cv-portal/ADMIN_GUIDE.md#portal-users-and-privilege-portal_identity-registry).

Replace `<REGION>`, `<ADMIN_EMAIL>`, and `<YOUR_SECURE_PASSWORD>`, then run:

```bash
# The region you deployed the portal to (deploy-infrastructure.sh printed it as "Region:")
REGION="<REGION>"
# A mailbox you control: password recovery is email-only
ADMIN_EMAIL="<ADMIN_EMAIL>"

# Get User Pool ID from CDK output (or use the value from config.json)
USER_POOL_ID=$(aws cloudformation describe-stacks \
  --stack-name EdgeCVPortalAuthStack \
  --query 'Stacks[0].Outputs[?OutputKey==`AuthConfig`].OutputValue' \
  --output text --region "$REGION" | python3 -c "import sys,json; print(json.load(sys.stdin)['userPoolId'])")

# 1. Create the account. The username can't be an email address (email is a sign-in alias).
aws cognito-idp admin-create-user \
  --user-pool-id "$USER_POOL_ID" \
  --username admin \
  --user-attributes \
    Name=email,Value="$ADMIN_EMAIL" \
    Name=email_verified,Value=true \
    Name=given_name,Value=Portal \
    Name=family_name,Value=Admin \
    Name=custom:role,Value=PortalAdmin \
  --message-action SUPPRESS \
  --region "$REGION"

# 2. Set a permanent password: 12+ characters with upper and lower case, a digit and a symbol.
#    Keep the single quotes, and pick a password without a single quote (') in it,
#    because a single quote would end the quoted string.
aws cognito-idp admin-set-user-password \
  --user-pool-id "$USER_POOL_ID" \
  --username admin \
  --password '<YOUR_SECURE_PASSWORD>' \
  --permanent \
  --region "$REGION"

# 3. Grant PortalAdmin: write the account's global row in the Portal_Identity registry
USER_SUB=$(aws cognito-idp admin-get-user \
  --user-pool-id "$USER_POOL_ID" \
  --username admin \
  --query 'UserAttributes[?Name==`sub`].Value' \
  --output text --region "$REGION")

aws dynamodb put-item \
  --table-name dda-portal-user-roles \
  --region "$REGION" \
  --item "{
    \"user_id\":     {\"S\": \"$USER_SUB\"},
    \"usecase_id\":  {\"S\": \"global\"},
    \"role\":        {\"S\": \"PortalAdmin\"},
    \"status\":      {\"S\": \"enabled\"},
    \"username\":    {\"S\": \"admin\"},
    \"email\":       {\"S\": \"$ADMIN_EMAIL\"},
    \"assigned_by\": {\"S\": \"bootstrap\"},
    \"assigned_at\": {\"N\": \"$(date +%s)\"}
  }"

# 4. Check the row: role should be PortalAdmin and status enabled
aws dynamodb get-item \
  --table-name dda-portal-user-roles \
  --key "{\"user_id\": {\"S\": \"$USER_SUB\"}, \"usecase_id\": {\"S\": \"global\"}}" \
  --region "$REGION"
```

Authorization reads only `user_id` (the account's Cognito `sub`), `usecase_id` (`global`), `role` (exactly `PortalAdmin`), and, with enforcement on, `status` (`enabled`; any other value denies). The other attributes are the ones the User Manager also writes, for display and attribution; `assigned_at` is in epoch seconds.

Sign in at the portal URL that `./deploy-frontend.sh` printed in Step 2 (the `FrontendUrl` output of `EdgeCVPortalFrontendStack`) with username `admin` and the password you set. Open the user menu (top right) and choose **User Manager**: the **Accounts** table lists the pool's accounts, including `admin`. Create every other account there with **Create user**, which writes both the Cognito account and its registry row.

### Step 4: Build the DDA LocalServer Component (Build Fleet)

> **Video:** [Module 6: Build Servers](https://youtu.be/ZNJBk94Ucjo) · **User guide:** [12. Builds](docs/user-guide/12-builds.md), [18. Build Fleet](docs/user-guide/18-build-fleet.md)

The DDA application runs on each edge device as the LocalServer Greengrass component, `aws.edgeml.dda.LocalServer.<variant>`, with one variant per device architecture. Build it from the portal's **Builds** page: the portal provisions build compute, builds the component from a GitHub repository, and publishes it to AWS IoT Greengrass in the portal account. This is the LocalServer component that [3.1 Shared Components](#31-shared-components) shares with UseCase accounts, so build every variant your devices need before you create the UseCase in [Step 6](#step-6-create-usecase).

#### 4.1 One-Time Setup

Step 1 already deployed the build fleet (`EdgeCVPortalBuildFleetStack`): the build job API and dispatcher, a dedicated build VPC, and the `dda-build-role` instance profile. Build instances have no SSH key and no inbound rules; the portal runs builds on them through AWS Systems Manager. The default **Ephemeral compute** mode needs no further setup.

Build instances reach the internet through the build VPC's internet gateway. If VPC Block Public Access blocks that gateway in ingress-only mode, turn on the optional NAT gateway with `BUILD_FLEET_NAT_GATEWAY=true ./deploy-infrastructure.sh`, for about $36.50 a month plus data ([Build Fleet NAT gateway](edge-cv-portal/ADMIN_GUIDE.md#build-fleet-nat-gateway)).

| Task | Page | Roles |
|------|------|-------|
| Submit, monitor, cancel, and retry builds | **Builds** (`/builds`) | DataScientist, UseCaseAdmin, PortalAdmin |
| Launch, start, stop, and terminate dedicated build servers | **Build Fleet** (`/admin/fleet`) | PortalAdmin |
| Change build defaults | **Settings** → **Build Infrastructure** | PortalAdmin |

Optional PortalAdmin setup:

- **Settings** → **Build Infrastructure**: **ARM64 instance type** (default `m6g.4xlarge`), **x86_64 instance type** (default `m6i.4xlarge`), **Volume size (GB)** (default 200), **Max runtime (hours)** (default 4), **Ephemeral runners** (Spot instances, off by default), **Default Ubuntu flavor**, and optional **Per-target volume sizes** and **Runtime budgets (per target and mode)**. A build keeps the settings that were in effect when it was submitted.
- **Build Fleet** → **Launch server** (dedicated builds): enter a **Server name**; pick the **CPU architecture** (**ARM64** for JP5, JP6, JP7, and ARM64_NVIDIA, **x86_64** for AMD64 and AMD64_NVIDIA) and the **Ubuntu flavor** (**Standard** or **Ubuntu Pro**); for ARM64, also pick the **Ubuntu version** (**Ubuntu 22.04 (default)** for JP5/JP6, **Ubuntu 24.04** for JP7 and ARM64_NVIDIA). The build environment installs automatically, and the server shows `running` when it is ready. **Start** works on a stopped server; **Stop** and **Terminate** work only while no build runs on the server. **Terminate** asks you to type the server name and permanently destroys the instance and its build workspace. Stop dedicated servers you are not using to save cost.
- Subscribe to the `dda-portal-build-alerts` SNS topic for orphaned-runner notifications.

#### 4.2 Start a Build

On **Builds**, fill in **Submit build**:

1. **Build targets**: select one or more. Each target becomes its own build job; the jobs run one after another in the order you selected them.

   | Target | Component | Devices (Target Architecture) |
   |--------|-----------|-------------------------------|
   | JP5 | `aws.edgeml.dda.LocalServer.arm64JP5` | Jetson, JetPack 5 (L4T R35, Ubuntu 20.04): `arm64_jp5` |
   | JP6 | `aws.edgeml.dda.LocalServer.arm64JP6` | Jetson, JetPack 6 (L4T R36, Ubuntu 22.04): `arm64_jp6` |
   | JP7 | `aws.edgeml.dda.LocalServer.arm64JP7` | Jetson Thor, JetPack 7 (L4T R38 or R39, Ubuntu 24.04): `arm64_jp7` |
   | ARM64_NVIDIA | `aws.edgeml.dda.LocalServer.arm64Nvidia` | arm64 with an NVIDIA GPU of compute capability 12.1, Ubuntu 24.04, no Jetson Linux: `arm64_nvidia` ([7.7](#77-arm64-nvidia-devices)) |
   | AMD64 | `aws.edgeml.dda.LocalServer.amd64` | x86_64 CPU: `x86_64` |
   | AMD64_NVIDIA | `aws.edgeml.dda.LocalServer.amd64Nvidia` | x86_64 with an NVIDIA GPU: `x86_64_nvidia` |

2. **Repository**: pre-filled with the configured repository (`https://github.com/awslabs/DefectDetectionApplication` by default). To build a fork, enter `https://github.com/<owner>/<repo>`; only HTTPS GitHub repositories are accepted.
3. **Branch or ref** (optional): pick a discovered branch, or type any branch, tag, or 40-character commit SHA. Leave it empty to build the repository's default branch. Branch discovery works only for public repositories; if it fails, you can still type a ref.
4. **Execution mode**: **Ephemeral compute** (default) launches a build instance for the job and terminates it when the job ends. **Dedicated build server** runs on a running fleet server that you select; its CPU architecture must match every selected target. This option is unavailable until the fleet has a server.
5. Click **Submit build request**. The page confirms how many build jobs were created.

Portal builds always use the default build options: the JetPack targets and ARM64_NVIDIA compile the GPU ONNX Runtime from source, and JP6, JP7, and ARM64_NVIDIA include vLLM. The portal has no option for a vLLM-free (`VLLM_ENABLE=0`) or CPU-only ONNX Runtime image.

> **Not a Build Fleet target:** the generic ARM64 CPU component, `aws.edgeml.dda.LocalServer.arm64` (non-Jetson arm64 devices such as AWS Graviton, Target Architecture `arm64_cpu`), cannot be built from the portal.

#### 4.3 Monitor a Build

The **Builds** table lists the build jobs of the last 90 days, newest first, and refreshes every 15 seconds. It shows **Build job**, **Status**, **Target**, **Mode**, **Requested by**, **Submitted**, **Started**, **Ended**, and, for succeeded jobs, **Published version**.

| Status | Meaning |
|--------|---------|
| `queued` | Waiting to start, for example behind the previous target of the same request or a build already running on the dedicated server |
| `provisioning` | The ephemeral build instance is starting (ephemeral mode only) |
| `building` | The build is running |
| `publishing` | The component is being published to Greengrass |
| `succeeded` | Published; see **Published version** |
| `failed` | The build or the publish failed, or the job exceeded its runtime limit |
| `interrupted` | The build compute was lost before the build finished (for example, a reclaimed Spot instance) |
| `cancelled` | Cancelled by a user |

Click a **Build job** to open its detail page:

- **Job information**: target, execution mode, requester, **Repository**, **Source ref**, **Resolved commit**, and the submitted, started, and ended times.
- **Build log**: the build output (CloudWatch Logs group `/dda/portal-builds`), refreshed every 30 seconds while the job runs. Output can take a few minutes to appear after the job starts.
- **Execution diagnostics**, when the portal retained them: classification, command status and response code, queue-wait, provisioning, and execution times, the timeout budget, the last heartbeat and progress, runner disk space, and stdout/stderr excerpts.
- **Published artifacts** (succeeded jobs): **Component**, **Published version**, and **Pushed images**.
- A **Build failed** alert with the error. When the publish step failed, it lists what was and was not published.

Actions:

- **Cancel** (table) or **Cancel build** (detail page) is available while a job is `queued`, `building`, or `publishing`. A queued job is cancelled at once. A running build is cancelled only if its build process is confirmed stopped within 5 minutes; otherwise the job keeps its status. A job cannot be cancelled while it is `provisioning`.
- **Retry** (table) or **Retry build** (detail page) is available for `interrupted` jobs and reruns the same target and execution mode. For a `failed` job, submit a new build.
- A job that runs past its runtime limit fails: **Max runtime (hours)** (default 4), or the runtime budget set for its target and mode.

#### 4.4 Use the Published Component

Each successful build publishes the next patch version of its component (the first build publishes `1.0.0`) to AWS IoT Greengrass in the portal account and region, tagged `dda-portal:managed=true`. The container images go to the `dda/flask-app` and `dda/react-webapp` ECR repositories in the same account and are listed under **Pushed images**.

Every build of a target publishes to the same component, whatever its repository or ref. A build of a fork or a test branch therefore becomes that component's latest version, which Create Deployment adds by default and offers through **Update to latest**, and which the next copy to UseCase accounts takes. Build only refs that are meant for rollout.

How the new version becomes deployable:

- **Single-account setup** (the UseCase uses the portal account): the version appears on **Create Deployment** right away, on the **Recommended** and **Portal Components** tabs.
- **Multi-account setup**: the portal copies LocalServer components into each UseCase account. Creating a UseCase ([Step 6](#step-6-create-usecase)) copies the latest version of each published variant. After a later build, a UseCaseAdmin or PortalAdmin opens **Use Cases** → **Actions** → **Re-provision Shared Components** for the UseCase. A PortalAdmin can also click **Update All Usecases** in the **Shared Components Status** panel when it lists UseCases that need an update. The copy covers the `arm64JP5`, `arm64JP6`, `arm64Nvidia`, `amd64`, `amd64Nvidia`, and generic `arm64` variants. `arm64JP7` is not copied yet, so in a multi-account setup its builds do not appear on Create Deployment.

To move a device to the new version, revise its deployment and click **Update to latest** on the LocalServer row (see [Revise a Deployment](#revise-a-deployment)).

#### 4.5 JetPack 7 (JP7) Builds

The ARM64_NVIDIA target (`aws.edgeml.dda.LocalServer.arm64Nvidia`, for `arm64_nvidia` devices) builds from the JetPack 7 image inputs: `src/backend/Dockerfile.jp7`, CUDA 13.0 on Ubuntu 24.04. This section therefore applies to both targets.

- Ephemeral JP7 and ARM64_NVIDIA builds run on an Ubuntu 24.04 arm64 build instance, selected automatically.
- Dedicated JP7 and ARM64_NVIDIA builds need an **ARM64** server launched with **Ubuntu 24.04**. The portal rejects a request for either target for a server on another Ubuntu release.
- No prebuilt GPU ONNX Runtime or vLLM wheels exist for Jetson Thor, so the JP7 image compiles both from source (vLLM `v0.11.2`). The ARM64_NVIDIA image compiles the same two releases for its own GPUs, CUDA compute capability 12.1 instead of Thor's 11.0, and the image build checks the compiled GPU code ([4.6](#46-onnx-runtime-wheels-for-the-jetson-images)). If JP7 or ARM64_NVIDIA builds fail on the runtime limit, a PortalAdmin can raise **Max runtime (hours)** or add an entry for the target under **Runtime budgets (per target and mode)** in **Settings** → **Build Infrastructure**, then submit the build again.
- **Build time.** The first ARM64_NVIDIA build that ran to the end took 3 hours 3 minutes on a dedicated `m6g.4xlarge` server: 1 hour 58 minutes of it for vLLM, with a staged ONNX Runtime wheel ([4.6](#46-onnx-runtime-wheels-for-the-jetson-images)) and the SDK image's early layers in the server's cache. Compiling ONNX Runtime took 49 minutes in the build before it. By these figures a build on a new server without a staged wheel takes about 4 hours 15 minutes, which is above the default **Max runtime (hours)** of 4: raise it before the first build.
- **Disk.** 200 GB, the default **Volume size (GB)**, was not enough for that build. The server's Docker (29.10) keeps an image's layers twice in its containerd image store. The volume held 184 GB once the images were saved, 34 GB of it the cache of the build before, and the archive and its copy then added about 30 GB. The volume was enlarged to 400 GB while the build ran. A dedicated server takes its volume size from **Settings** → **Build Infrastructure** when it is launched, so set **Volume size (GB)** to 400 before you launch a server for JP7 or ARM64_NVIDIA builds. A launch with that value was not tried ([verification notes](.kiro/specs/arm64-nvidia-support/verification-notes.md), "16.1 Build").

#### 4.6 ONNX Runtime wheels for the Jetson images

The JP5, JP6 and JP7 images carry a GPU `onnxruntime` built from source (a 1-2 hour compile) by `src/backend/edge_ml1_p_camera_management/install_onnxruntime_gpu.sh`. The file `onnxruntime-wheels.manifest` beside that script records, per JetPack line, the ONNX Runtime version, the upstream release commit the source build checks out, and the sha256 of the wheel that build produces. A build uses it in two ways:

- **Staged wheel.** When the portal account's component bucket (`dda-component-<region>-<account>`) holds the listed wheel under `onnxruntime-wheels/<file>`, `build-custom.sh` downloads it next to the script (reading as the bucket owner), checks its sha256 against the manifest, and the image build installs it instead of compiling. A digest that differs stops the build; a missing object only means the build compiles from source.
- **Source build.** With no staged wheel, the script clones the ONNX Runtime repository (`ORT_SOURCE_REPO_URL`, a complete mirror by default) and checks out the manifest's release commit by id, so the checkout does not depend on which tags the mirror carries. The build stops unless the checked-out tree's `VERSION_NUMBER` equals the manifest's version.

To stage a wheel, take it from a published image of that JetPack line (`install_onnxruntime_gpu.sh` keeps a copy of every wheel it installs under `/opt/onnxruntime-wheels/` in the image), check that its sha256 equals the manifest row, and upload it with `aws s3api put-object --expected-bucket-owner <account>` to `onnxruntime-wheels/<file>` in the component bucket of every account that builds. A new ONNX Runtime version needs a new manifest row: the version, the wheel name a source build of it produces, that wheel's sha256, and the 40-character release commit. The commit recorded for each wheel is the one the wheel's own build info reports (`python3 -c 'import onnxruntime as o; print(o.get_build_info())'`); compare it against the upstream release tag when you update a row. `ORT_STAGED_WHEEL=0` skips the staging step for one build.

The ARM64_NVIDIA image (`aws.edgeml.dda.LocalServer.arm64Nvidia`, for `arm64_nvidia` devices) is built from the JetPack 7 inputs with the same ONNX Runtime release, compiled for CUDA compute capability 12.1. The JetPack 7 wheel carries GPU code for Thor only. The two wheels have the same file name, so the ARM64_NVIDIA wheel has a line of its own, `arm64nvidia`:

- **Manifest.** `scripts/onnxruntime-wheels-arm64nvidia.manifest`, in the format of `onnxruntime-wheels.manifest`, with one row. Its first column is 7, because the target builds with the JetPack 7 line of the scripts. `build-custom.sh` copies the file into the image build, where `install_onnxruntime_gpu.sh` reads it in place of the JetPack manifest.
- **Key.** `onnxruntime-wheels/arm64nvidia/<file>` in the component bucket. The JetPack keys stay `onnxruntime-wheels/<file>`.
- **The row today.** It holds the sha256 of a wheel that the unchanged `install_onnxruntime_gpu.sh` built for 12.1 (`CUDA_ARCHITECTURES=121`) in a published JetPack 7 image, and that ran on the reference device. No published image has shipped that wheel. A build that finds no staged wheel compiles from source and does not use the sha256.
- **Staging, and replacing the row.** Stage the wheel as above, under the line's key, after checking its sha256 against this manifest. Once an ARM64_NVIDIA image is published, take the wheel from that image. If its sha256 differs from the row, write the new sha256 into the row before you stage the wheel: a staged wheel whose digest differs from the manifest stops the build.

The ARM64_NVIDIA image build also checks the GPU code it compiled, in two steps of `src/backend/Dockerfile.jp7` that a JetPack 7 build skips. Each step reads a library with `cuobjdump --list-elf` and stops the build, naming the library and the compute capability, unless the library lists code that runs on each supported capability. For a capability `M.m` that is an architecture `sm_M<n>` with `n` from 0 to `m`: for 12.1, `sm_120` or `sm_121`. Code for another GPU generation (Thor's `sm_110`), a variant with a letter suffix (`sm_120a`), and PTX do not count.

- **ONNX Runtime**, directly after its install step: the CUDA provider, `libonnxruntime_providers_cuda.so`. With a wheel built for Thor, a session on a 12.1 GPU still lists the CUDA provider, and inference then fails with `cudaErrorSymbolNotFound`.
- **vLLM**, directly after its build: `vllm/_C.abi3.so` and `vllm/_moe_C.abi3.so`. A vLLM built for Thor loads a model on a 12.1 GPU and returns wrong text without reporting an error.

The supported compute capabilities are one list, `ARM64_NVIDIA_COMPUTE_CAPS` in `scripts/build-target-derivation.sh` (`12.1`). `station_install/quick_setup/detect_arch.sh` carries a copy for the device setup ([7.7](#77-arm64-nvidia-devices)), and a test fails when the two differ. To support another GPU generation, add its capability to both lists and build again.

#### 4.7 llama.cpp engine in the amd64Nvidia image

The AMD64_NVIDIA image (`aws.edgeml.dda.LocalServer.amd64Nvidia`) carries `llama-server`, the HTTP server of [llama.cpp](https://github.com/ggml-org/llama.cpp), as an LLM engine for x86_64 hosts with NVIDIA GPUs. No other LocalServer image carries it, and nothing in the LocalServer starts it yet. During the image build, `src/backend/edge_ml1_p_camera_management/install_llamacpp_gpu.sh` builds it from the official repository with no source changes: the CUDA backend for the image's CUDA 12.6 toolkit, compiled device code for compute capability 7.0 (Volta GPUs), and video input. The download of llama.cpp's prebuilt web UI is off. The script installs `llama-server` and its libraries in `/opt/dda/llama.cpp/bin`. Each of those files has the RUNPATH `$ORIGIN`, its own directory, so `llama-server` finds its libraries there without `LD_LIBRARY_PATH`. llama.cpp is MIT licensed.

The file `llamacpp.manifest` beside the script pins the build, with one row per image target:

```
x86_64_nvidia v1.1.1 1579b02545274244eb159d204218d8dfab37baf0 50-virtual;61-virtual;70-real;75-virtual;80-virtual;86-real;89-real;90-virtual
```

The columns are the image target, the llama.cpp release tag, the 40-character commit of that release, and the `CMAKE_CUDA_ARCHITECTURES` list. The list is the one llama.cpp's own CMake picks for a CUDA 12.6 toolkit, with `70-virtual` changed to `70-real`. The build fetches the tag and stops unless it resolves to the manifest commit. After the build, six gates check the result, and a gate that fails stops the image build with its name:

- `runpath`: `readelf` shows one library search path in `llama-server` and in each installed library, the RUNPATH `$ORIGIN`. A build directory, an empty entry (which the loader reads as the current directory), any other directory or an RPATH fails it.
- `version`: `llama-server --version` reports the manifest commit.
- `cuda-backend`: the CUDA backend library, `libggml-cuda.so`, is installed.
- `cuda-architectures`: the architecture list in the build cache equals the manifest list.
- `video`: video input is compiled in (`MTMD_VIDEO` is `ON`).
- `shared-libraries`: `ldd` finds every library of the engine except `libcuda.so.1` and `libnvidia-*`, which the NVIDIA Container Toolkit provides at run time.

A later layer stops the build unless `ffmpeg` and `ffprobe` are on `PATH`, because the engine's video input runs them.

The `ffmpeg` of the image's packages is release 4.4.2 on Ubuntu 22.04, and its `ffprobe` rejects the query the engine sends for a video. So the image also builds a newer FFmpeg for the engine alone. The last layer before the application code runs `src/backend/llamacpp_ffmpeg/install_ffmpeg_for_llamacpp.sh`, which builds `ffmpeg` and `ffprobe` from the official [FFmpeg](https://github.com/FFmpeg/FFmpeg) repository with no source changes and installs those two programs, and nothing else, in `/opt/dda/llama.cpp/ffmpeg/bin`. The engine process gets that directory first on its `PATH`. The system's `ffmpeg` is not replaced, so GStreamer and everything else in the image use it as before. The file `ffmpeg.manifest` beside the script pins the build, with one row per image target:

```
x86_64_nvidia n6.1.7 64f08760e20e4b48b5278f1cc1f8829f3c198f5c
```

The columns are the image target, the FFmpeg release tag, and the 40-character commit of that release. The build fetches the tag and stops unless it resolves to the manifest commit. It takes `nasm` from the image's package repositories for the build and removes it again when the build is done. The script's `apt-get` calls keep their package lists in a directory of its own, which it removes as well, so the layer holds none of them and the image's own lists stay as they were. The layer therefore adds no system package to the image, whose list (section 4.9) does not name `nasm`. The script configures FFmpeg without documentation, `ffplay` and debug symbols. FFmpeg is built without network support (`--disable-network`), because the engine gives the two programs their input on a pipe and they need nothing else. FFmpeg's own libraries are linked into the two programs, so they need no library path. One more gate, `ffmpeg`, stops the image build unless both installed programs run, report the manifest's release and list no network protocol in the output of `-protocols`, and a build that passes it prints `llama.cpp gate ffmpeg passed`. The script appends two lines, `FFMPEG_TAG` and `FFMPEG_COMMIT`, to the `BUILD_INFO` file described below. FFmpeg is built with neither `--enable-gpl` nor `--enable-nonfree`, so the two programs are under the LGPL, version 2.1 or later. To change the FFmpeg version, change that one manifest row, then run the on-hardware validation on a build of it before you roll it out. A manual image build with `--build-arg LLAMACPP_ENABLE=0` skips this layer together with the engine's.

`/opt/dda/llama.cpp/BUILD_INFO` records the tag, the commit, the architecture list and the `MTMD_VIDEO` value read from the build cache, the CUDA toolkit version, and the compiler version. To read it from a built image:

```bash
docker run --rm --entrypoint cat <image> /opt/dda/llama.cpp/BUILD_INFO
```

To change the engine version, change that one manifest row, then run the on-hardware validation on a build of it before you roll it out. Portal builds always include the engine. For a manual image build without it, pass `--build-arg LLAMACPP_ENABLE=0`.

#### 4.8 Pinned Python packages in the LocalServer images

Each LocalServer backend image that the Build Fleet builds is built with a fixed version of every Python package that pip installs, for each of its interpreters. `requirements.txt` and the Dockerfiles say which packages are wanted. Lists in `src/backend/pip_constraints/<image>/` say at which version each of them, and each of their dependencies, is installed, with one `name==version` line per package. Without the lists a build installs the newest release of every package that no file names with a version, so two builds of one commit can hold different packages. Section 4.9 does the same for the system packages.

| Image | Dockerfile in `src/backend/` | List in `src/backend/pip_constraints/` | What it holds | Used by |
|-------|------------------------------|----------------------------------------|---------------|---------|
| JP5 | `Dockerfile.jp5` | `jp5/requirements-py311.txt` | what the finished image holds | every pip step, and the check |
| JP6 | `Dockerfile.jp6` | `jp6/requirements-py310.txt` | what the finished image holds for Python 3.10, which runs the backend | every Python 3.10 pip step from the vLLM layer on, and the check |
| | | `jp6/requirements-py311.txt` | what the finished image holds for Python 3.11, which runs the Triton Python-backend stub | every Python 3.11 pip step, and the check |
| | | `jp6/py310-before-vllm.constraints` | what the Python 3.10 pip steps before the vLLM layer install | those steps |
| | | `jp6/requirements-rainier-engine-py310.txt` | what the Engine venv holds (`/opt/dda/rainier/venv`, the virtualenv of the Rainier-VL engine) | every pip step of the Engine venv, and its check |
| JP7 | `Dockerfile.jp7` | `jp7/requirements-py311.txt` | what the finished image holds | every pip step after the vLLM layer, and the check |
| | | `jp7/py311-before-vllm.constraints` | what the pip steps before the vLLM layer install | those steps, the torch layer among them |
| | | `jp7/py311-vllm-layer.constraints` | what the image holds at the end of the vLLM layer | the vLLM layer |
| | | `jp7/requirements-rainier-engine-py312.txt` | what the Engine venv holds (`/opt/dda/rainier/venv`, the virtualenv of the Rainier-VL engine) | every pip step of the Engine venv, and its check |
| AMD64 | `Dockerfile` | `amd64/requirements-py311.txt` | what the finished image holds | every pip step, and the check |
| AMD64_NVIDIA | `Dockerfile.x86_64_nvidia` | `amd64nvidia/requirements-py311.txt` | what the finished image holds | every pip step, and the check |

Every image but JP6 has one interpreter, Python 3.11. The head of each list says which build its versions were taken from. The generic ARM64 component, which `src/backend/Dockerfile` also builds, has no list (see "A build that the lists do not describe" below).

The ARM64_NVIDIA image (`aws.edgeml.dda.LocalServer.arm64Nvidia`) has no list of its own: it takes the JP7 lists. `Dockerfile.jp7` builds it as well (section 4.5), so the pip commands of its build name the JP7 lists, and its build ends with the JP7 check, the option for `vllm` included. The builds of the two images differ in the GPUs that ONNX Runtime and vLLM are compiled for, and no step installs a package for one of the two images alone. A change to a JP7 list therefore changes both images.

**Why JP6 and JP7 have more than one list.** One constraints file cannot hold two versions of a package, and in these two images a later step replaces packages that an earlier step installed.

- JP6: `requirements.txt`, which every image shares, pins `jsonschema` and `numpy` at versions that the JP6 image's vLLM layer then replaces, and asks for a `setuptools` that a later step replaces with an older one. `py310-before-vllm.constraints` holds these three at the version that the steps before the vLLM layer install, and every other package of those steps at the version of `requirements-py310.txt`.
- JP7: the vLLM layer replaces the same two packages and `protobuf`, which `model_conversion_requirements.txt` pins, and a later step replaces `setuptools`. `py311-before-vllm.constraints` holds these four at the version that the steps before the vLLM layer install, and every other package of those steps at the version of `requirements-py311.txt`. The vLLM layer first installs the build requirements of vLLM, which ask for a newer `setuptools` than the finished image holds, and then the wheel that it has built, with everything the wheel needs. `py311-vllm-layer.constraints` is therefore `requirements-py311.txt` with one line changed: `setuptools`, at the version of `py311-before-vllm.constraints`.

**How pip gets a list.** Each pip command of a backend Dockerfile names its list with the environment variable `PIP_CONSTRAINT` in front of the command:

```dockerfile
RUN PIP_CONSTRAINT=/pip_constraints/jp6/py310-before-vllm.constraints pip install --no-cache-dir -r ./requirements.txt
```

A constraints file installs nothing. It limits the version of whatever a step installs, and pip stops with a conflict when a requirement contradicts it. The variable also reaches the pip calls inside the install scripts (`install_onnxruntime_gpu.sh`, `install_vllm_gpu.sh`, `prereqs_install.sh` and `install_edgemlsdk.sh`), so the scripts carry no option. In the JetPack images it reaches `get-pip.py` as well, so pip itself, `setuptools`, `wheel` and `packaging` are pinned too. The two x86 Dockerfiles run no `get-pip.py`: those images keep the pip that the Python built from source brings, and it is a line of their lists although no pip step installs it. That Python also brings `setuptools` 65.5.0, in these two images and in the JP5 image. The step that installs `requirements.txt` replaces it there, because `requirements.txt` asks for `setuptools>=78.1.1,<81`.

The MCP server's virtualenv (`/opt/dda/mcp-venv`) installs from its own lock, `src/backend/mcp_edge/requirements.lock.txt`, which holds other versions of some of the same packages. Its pip command therefore names no list, and the variable is set on each command and not with `ENV`. Two tests fail when a pip command of a Dockerfile names no list or the wrong one: `test/backend-test/build_save_pkgs/test_pip_constraints_jp6.py` for JP6 and `test_pip_constraints_variants.py`, beside it, for the other four images.

The Engine venv, the virtualenv of the Rainier-VL engine in the JP6 image and in the JP7 image (`/opt/dda/rainier/venv`), installs from hash locks of its own, `engine-native.lock` and `engine-pypi.lock` in `src/backend/rainier_engine_env/jp6/` and in `src/backend/rainier_engine_env/jp7/`. A line of a lock names one wheel by its version and its SHA-256, and pip installs each lock from one index, without dependency resolution. Unlike the MCP server's virtualenv it also has a list, `jp6/requirements-rainier-engine-py310.txt` and `jp7/requirements-rainier-engine-py312.txt`, which names the packages of the image's two locks at their versions. Every pip command of the Engine venv names that list and no other, and the Engine venv has a check of its own: the step of the check runs `check_pip_constraints.py` once more, under the venv's interpreter (`/opt/dda/rainier/venv/bin/python`) and against that list. `test_rainier_engine_locks.py`, beside the two tests above, fails while the locks and the list differ. So a version of the Engine venv changes in its lock, with the SHA-256 of the new wheel, and in the list, with the record of the lists. The list's name is one that GitHub's dependency graph reads, because it says what a finished environment holds. A build with `RAINIER_ENGINE=0` makes no Engine venv and skips its check.

In the JP7 image the Engine venv is made from Ubuntu's Python 3.12, which stands beside the image's interpreter. Its layer first installs two system packages of that Python, `python3.12-venv` and `libpython3.12-dev`, from the snapshot, and `jp7/dpkg-packages.list` names them with what they bring (section 4.9). So a JP7 build with `RAINIER_ENGINE=0` skips the check of the system packages as well. The ARM64_NVIDIA image holds the Engine venv too, because `Dockerfile.jp7` builds it, and does not use it.

**The check.** After the last pip step the image build runs `src/backend/check_pip_constraints.py` once for each interpreter of the image. It compares the packages in the directory into which pip installs with the list of the finished image. That directory is `/usr/local/lib/python3.10/dist-packages` and `/usr/local/lib/python3.11/dist-packages` in the JP6 image, `/usr/local/lib/python3.11/dist-packages` in the JP7 image, and `/usr/local/lib/python3.11/site-packages` in the other three. When they agree the check prints one line for each interpreter:

```
check_pip_constraints: OK: Python 3.10, /usr/local/lib/python3.10/dist-packages: 180 packages, as listed in /pip_constraints/jp6/requirements-py310.txt
```

When they differ the image build stops, so nothing is published, and the check prints one line for each difference, and then a few lines that say what to do:

```
check_pip_constraints: FAILED: Python 3.10, /usr/local/lib/python3.10/dist-packages differs from /pip_constraints/jp6/requirements-py310.txt
check_pip_constraints:   180 packages installed, 180 listed, 3 differences
check_pip_constraints:   other version: pybase64: installed 1.5.3, listed 1.5.4
check_pip_constraints:   installed but not listed: example-package==0.1.0
check_pip_constraints:   listed but not installed: panorama==1.0
```

- `other version`: the step that installs the package ran under a line with another version. In the JP6 and JP7 images that can be a line of a list for the steps before or in the vLLM layer that was not changed together with its line in the list of the finished image.
- `installed but not listed`: a step installed a package that the list does not name, at its newest version. It is usually a new dependency of a package whose version was changed. Add the printed `name==version` to the list.
- `listed but not installed`: no step installs the package any more, or its install failed. Delete the line, or look for the failure further up in the build log.

The same build step runs the check of the system packages (section 4.9). Every check of the step runs before the step fails, so one build reports every difference of both kinds.

**The version of vLLM in the JP7 image.** The JP7 build compiles vLLM from a source tree that it changes, so the version of the wheel ends in a local label that names the commit of the source, the day of the build and the CUDA build, for example `0.11.3.dev0+g275de3417.d20261227.cu130`. No list can name the day of a later build, and pip refuses a wheel whose label differs from a listed one. So the three JP7 lists of the image's interpreter name `vllm==0.11.3.dev0`, the part before the `+`, which is all that pip compares for a listed version without a label. What holds the rest:

- The commit and the CUDA build: `Dockerfile.jp7` gives the check the option `--day-not-compared vllm=0.11.3.dev0+g275de3417.dYYYYMMDD.cu130`. For that one package the check compares the whole installed version with this value and takes any eight digits for `YYYYMMDD`. No other Dockerfile passes the option, and without it the check compares every version as text.
- The tag of the source and the `torch` that the wheel is compiled against: `ARG VLLM_VERSION` and `ARG TORCH_SPEC` of `Dockerfile.jp7`.
- The day of the build: nothing. It is the day on which the image is built.

Whether it passes or fails, the check prints what the image holds of that package:

```
check_pip_constraints: day of the build not compared: vllm 0.11.3.dev0+g275de3417.d20261227.cu130 (asked for 0.11.3.dev0+g275de3417.dYYYYMMDD.cu130, listed 0.11.3.dev0)
```

When the source of vLLM or `TORCH_SPEC` changes, the version of the wheel can change with it, and no file can name it before a build has compiled the wheel. On a branch that serves this one build, delete the line of `vllm` from the three lists and take the option off the check's command. The check of that build fails and names the wheel as `installed but not listed: vllm==<the whole version>`. The part before the `+` is the new line of the three lists, and the whole version with `YYYYMMDD` in the place of the day is the new value of the option. Change both together, with the record of the lists and the two baselines of `Dockerfile.jp7`. Another vLLM usually needs other versions of its dependencies as well: see "To take the newest versions of everything" below.

**To change one version**, change the line in every list of the image that holds the package: in the JP6 image `requirements-py310.txt` and, when the steps before the vLLM layer install it, `py310-before-vllm.constraints`, and `requirements-py311.txt` for the Python 3.11 interpreter; in the JP7 image each of the three lists of its interpreter that holds it. In a list for the steps before or in the vLLM layer, leave the lines that its head names: they say what those steps install, not what the finished image holds. A version that `requirements.txt`, `model_conversion_requirements.txt` or a pip command of a Dockerfile names exactly has to change there as well. When the new version contradicts a requirement or another line, the pip step stops and names the packages. The check at the end of the build confirms that the image holds what the lists say. Write the record of the lists anew in the same commit (see "The record of the lists" below). An edit of a Dockerfile needs its baselines as well (see `.kiro/steering/builds.md`). Each image of the table above has lists of its own: a change in one image's lists changes nothing in another of them. A change in the JP7 lists changes the ARM64_NVIDIA image as well.

**To take the newest versions of everything**, make two builds of the image, because only pip can say what the requirements resolve to on a given day:

1. On a branch that serves this one build, delete every `name==version` line from the lists of the image, so that each holds only its comments, and build the image. In the JP7 lists keep the line of `vllm`: the check's option needs it. The pip steps install the newest versions that the requirements allow. The check stops the build, and its lines `installed but not listed:` name every installed package of each interpreter as `name==version`, sorted. If an earlier step of that build fails, the newest versions do not fit together, and that has to be solved first, as in any build without lists.
2. Those lines are the new list of the finished image, for JP7 together with the line of `vllm`. In a list for the steps before the vLLM layer keep the names, take each version from the new list of the finished image, and leave the lines that its head names. The new `py311-vllm-layer.constraints` is the new `requirements-py311.txt` with the line of `setuptools` at the version of `py311-before-vllm.constraints`. Say in the head of each list which build its versions are from, and write the record of the lists anew.
3. Build again with the new lists. The check passes when the image holds what they say. If it reports a package at another version although its line is right, a step before the vLLM layer installs that package, and the list for those steps lacks its line.

Verify the second build on a device of that image before you roll it out, as for any change to what runs on a device. The refresh of section 4.9 takes the system packages anew in the same two builds.

**The record of the lists.** Each directory of lists has a record in `test/backend-test/build_save_pkgs/baselines/`, `src_backend_pip_constraints_<image>.sha256.txt` (`jp5`, `jp6`, `jp7`, `amd64`, `amd64nvidia`). It holds the sha256 of each list of the directory, one line for each, as `sha256sum` prints it. A change of a list is complete only with its record. After you change a list, write the record anew from the repository root and run the suite, which needs pytest and Hypothesis and no image. For JP6:

```bash
sha256sum src/backend/pip_constraints/jp6/* > test/backend-test/build_save_pkgs/baselines/src_backend_pip_constraints_jp6.sha256.txt
python3 -m pytest test/backend-test/build_save_pkgs -p no:cacheprovider --noconftest -q
```

Commit the record with the lists, and say in the commit which version changed and why. Tests of that suite, in `test_pip_constraints_jp6.py` and `test_pip_constraints_variants.py`, hold the lists together:

- One fails when a list differs from its line of the record, when a list has no line there, and when the record is missing. The suite never writes the record. So a pull request that changes a list and leaves the record as it is does not pass.
- Others fail when a list for the steps before or in the vLLM layer and the list of the finished image hold a package at two versions, unless the head of the first list names the package, and when a package that the head names has the same version in both.

The suite runs in the check "Run the suites that need no image", which every pull request into `main` has to pass. No build runs it, so a record that does not fit fails that check and not a build.

**What the lists do not hold:**

- The MCP server's virtualenv, which has its own lock.
- The Python packages that Ubuntu provides in `/usr/lib/python3/dist-packages`. In the JP6 image pip finds four of them present (`six`, `distro`, `mako`, `markupsafe`) and does not install them. Section 4.9 holds them as system packages.
- The build tools that pip fetches to build a package from source, in the JetPack images. The pip that `get-pip.py` installs there puts them into a temporary environment that a constraints file does not reach, and they are not in the image. The two x86 images are different: the pip that they keep hands `PIP_CONSTRAINT` on to that environment, so a build tool that the list names (`setuptools`, `wheel`, `packaging`) is fetched at the listed version when pip builds `pycairo`, `PyGObject` and `Jetson.GPIO` from source. A changed line of one of these three tools in an x86 list changes the tools that build these packages.
- The content of a file: a wheel that an index replaces under the same version passes. The GPU `onnxruntime` wheel of the Jetson images has a sha256 of its own (see 4.6).
- System packages and base images: see 4.9.

**A build that the lists do not describe.** The lists describe each image as the Build Fleet builds it. A manual build with a switch that changes the set of packages installs under the same lists, and its check is skipped with a line that says so, for example:

```
check_pip_constraints: skipped (ONNXRUNTIME_GPU=0): the list describes the image with the GPU onnxruntime
```

| Image | The Python check runs when |
|-------|----------------------------|
| JP5 | `ONNXRUNTIME_GPU=1` and `VLLM_ENABLE` is not `1` |
| JP6 | Python 3.10: `VLLM_ENABLE=1` and `VLLM_SPEC` is not empty. Python 3.11: `ONNXRUNTIME_GPU=1`. The Engine venv: `RAINIER_ENGINE=1` |
| JP7 | `VLLM_ENABLE=1` and `ONNXRUNTIME_GPU=1`. The Engine venv: `RAINIER_ENGINE=1` |
| AMD64 | the build is for amd64 on Ubuntu 22.04 |
| AMD64_NVIDIA | `ONNXRUNTIME_GPU=1` |

A build argument that asks for another version than a list holds, `VLLM_SPEC` for example, stops at pip with a conflict.

`src/backend/Dockerfile` builds two images: the AMD64 component and the generic ARM64 component, which is not a Build Fleet target and has no list. In a build for another architecture than amd64 or another Ubuntu release than 22.04, the Dockerfile empties its copy of the list before the first pip step, so that pip installs without a held version, as it did before the lists, and both checks are skipped. Such a build prints:

```
pip_constraints: not used: the list describes the image for amd64 on Ubuntu 22.04, which this build is not. Its copy in this image is emptied, and pip holds no version
check_pip_constraints: skipped: the list describes the image for amd64 on Ubuntu 22.04, which this build is not
```

`build-custom.sh` gives the AMD64 build the Ubuntu release of the machine that builds. On a machine with another release than 22.04 the AMD64 build therefore prints these lines too, holds no version and still succeeds. Read the log of an AMD64 build for the `OK` line of each check.

**Dependabot.** A list named `requirements-<interpreter>.txt` is named so that GitHub's dependency graph lists it. A Dependabot alert can therefore name any of its lines, also a package that no other file of the repository names, and each image's list raises alerts of its own for a version that several images hold. A list that ends in `.constraints` has a name that the dependency graph does not read, on purpose. Every package it names is in the list of the finished image as well, and the versions that only it holds are not in the finished image, so its alerts would be doubles or would name versions that the image does not ship.

`.github/dependabot.yml` tells Dependabot to open no pull request against a list. Its entry for the five directories of lists switches version updates off there (`open-pull-requests-limit: 0`) and ignores every package at every version (`ignore`), which Dependabot applies to security updates as well. The entry does not reach the alerts: they are switched on in the repository's settings, and an alert for a line of a list stays open until the line changes. A new directory of lists gets a line in the entry. Before the file had that entry, Dependabot opened pull requests against the lists, and one of them may still be open.

A Dependabot pull request against a list is a notice, not a change to merge. It changes the package's line in the lists that Dependabot reads and nothing else: not a `.constraints` list, not the record, and not the requirement or the pip command that may hold the version. No build has shown that the image can be built with it. Its check "Run the suites that need no image" therefore fails at the record, and the pull request cannot be merged. That matters here, because pull requests of Dependabot are merged in this repository without a person: a GitHub App, `avm-dependabot-auto-merge`, approves some of them and merges those about seven days after they were opened. No file of this repository configures the app. When the version can be taken, make the change yourself as "To change one version" describes, and Dependabot closes its pull request once `main` holds the version. When it cannot, close the pull request with a comment that says what holds the version.

**What holds a version.** Some lines cannot move to a newer version by a change of the lists alone: the image build would stop at pip. An alert for such a line stands until what holds the version changes. As of December 2026:

- **The backend's interpreter in the JP6 image.** The backend of that image runs Python 3.10, because the Jetson wheels of `torch` and `vllm` that the image installs are built for Python 3.10 only. `pillow`, `filelock` and `dnspython` are at their last release for Python 3.10, and every later release needs Python 3.11. `requirements-py311.txt` holds the newer `pillow`.
- **The vLLM wheel of the JP6 image.** `vllm==0.9.3+cu126` requires `xgrammar==0.1.21` exactly and does not work with `transformers` 5, so `Dockerfile.jp6` installs `transformers` below 5. `torch` is the CUDA build of the Jetson index, which the Dockerfile names as `torch==2.8.0`. These lines, and the line of `vllm` itself, move together with the vLLM layer.
- **The vLLM layer of the JP7 image.** `Dockerfile.jp7` names the `torch` of the image as `torch==2.9.0+cu130`, and the line of `vllm` follows the source that the build compiles (see "The version of vLLM in the JP7 image").
- **Requirements of this repository.** `scikit-learn` is installed from the range `>=1.1.3,<1.2`, which `requirements.txt`, `model_conversion_requirements.txt`, `install_edgemlsdk.sh` and `Dockerfile.jp6` name. `setuptools` is installed from the range `>=78.1.1,<81`, which `requirements.txt` names, below 81 by steps of the three JetPack Dockerfiles, and below 71 by a step of `Dockerfile.jp6` and of `Dockerfile.jp7`. Every version that `requirements.txt` names exactly is held there.

#### 4.9 Pinned system packages in the LocalServer images

Each LocalServer backend image that the Build Fleet builds is also built with a fixed version of every system package. An apt step installs what Ubuntu's archive offers on the day of the build, so two builds of one commit can hold different packages. Ubuntu's snapshot service (`snapshot.ubuntu.com`) keeps the archive as it was at any past moment, and does the same for PPAs, though it may not reach as far back for a PPA. During an image build the apt sources of the image point at that service, at timestamps that a file of the repository names, and at the end of the build a check compares the system packages of the image with a list.

| File | What it is |
|------|------------|
| `src/backend/apt_snapshot/<image>/snapshots` | the timestamps at which the apt steps of the image read the archive (`jp5`, `jp6`, `jp7`, `amd64`, `amd64nvidia`) |
| `src/backend/apt_snapshot/<image>/dpkg-packages.list` | what the finished image holds: one line per package, as dpkg's status file names it |
| `src/backend/apt_snapshot/use_apt_snapshot.sh` | points the apt sources of an image at the snapshot service, and puts them back |
| `src/backend/check_dpkg_packages.py` | the check at the end of the build |
| `test/backend-test/build_save_pkgs/baselines/src_backend_apt_snapshot_<image>.sha256.txt` | the record of the two files of an image |

The ARM64_NVIDIA image has no directory of its own here either: it takes the two `jp7` files. `Dockerfile.jp7` builds it as well (section 4.8), so the apt steps of its build read the archive at the `jp7` timestamps, and the check at the end of its build compares its system packages with the `jp7` list. A change to one of the two `jp7` files therefore changes both images.

**The timestamps.** The `snapshots` file of the JP6 image holds:

```
architecture arm64
release 22.04
group early ubuntu 20261225T000000Z
group main ubuntu 20261225T000000Z
```

`architecture` and `release` name the image that the file is for. A group is a set of apt steps that read one state of the archive, and its `ubuntu` line names that state as `YYYYMMDDTHHMMSSZ`, in UTC. A PPA is read at the same timestamp unless a line of the group names the PPA. No group reads an older archive than the group before it. The head of each file says which build read the archive at its timestamps, and names the steps of each group. Since the first refresh (below), in December 2026, all groups of all five files have the same timestamp. Before it each file named two or three, those of a published image that held apt layers of two or three builds: a build reuses the layers of its early steps from an earlier build as long as those steps do not change.

**The script.** Each backend Dockerfile copies the script and its `snapshots` file and calls the script before its first apt step, again after a line that adds a PPA, and at each place where the next group begins:

```dockerfile
RUN sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/jp6/snapshots early
```

The script rewrites every entry of the image's apt sources: Ubuntu's archive (`archive.ubuntu.com`, `security.ubuntu.com`, `ports.ubuntu.com`) becomes `https://snapshot.ubuntu.com/ubuntu/<timestamp>/`, and a PPA becomes `https://snapshot.ppa.launchpadcontent.net/<owner>/<name>/ubuntu/<timestamp>/`. Then it runs `apt-get update` and stops the build when apt has not read the index of each rewritten source. Every apt call after it installs from the snapshot, the apt calls inside the install scripts included, so no install script carries an option. In the build log of the JP6 image the first call, the call for the second group and the last call print:

```
use_apt_snapshot: group early: apt reads Ubuntu's archive as of 20261225T000000Z (1 of 1 sources files rewritten)
use_apt_snapshot: group main: nothing to do, the sources carry its timestamps already (Ubuntu's archive as of 20261225T000000Z, ppa:deadsnakes/ppa as of 20261225T000000Z, ppa:ubuntu-toolchain-r/test as of 20261225T000000Z)
use_apt_snapshot: restored: the sources files of /etc/apt are as they were before this script changed them (files put back: 3). apt reads the live archive again.
```

- A group whose timestamps the sources carry already changes nothing and says so (`nothing to do, the sources carry its timestamps already`).
- An apt source of any other host stops the build, because its packages would not be held. Two hosts are left as they are: NVIDIA's repositories (`repo.download.nvidia.com`, `developer.download.nvidia.com`), which the service does not keep. The line of a group names them (`left as they are, the snapshot service does not keep them`).
- After the last step that installs a system package the script puts the apt sources back (`restore`), so the image that ships reads the live archive, as it did before.
- The SDK builder hands the backend image one Ubuntu package as a file, `liborc-0.4-0` (`liborc-0.4-0t64` in the JP7 image), which it took from the live archive on the day it was built. The backend Dockerfile fetches that package again from the snapshot and puts it in the file's place before `install_edgemlsdk.sh` installs it.

`test/backend-test/build_save_pkgs/test_apt_snapshot.py` fails when an apt step of a backend Dockerfile stands before the first call of the script or after the check, when a source is added without the script after it, and when a Dockerfile names a group that its `snapshots` file does not have. A script of the build context that calls apt counts as an apt step.

**The base images.** Each backend Dockerfile names its base image by digest. For the two x86 Dockerfiles that is new with the snapshot:

```dockerfile
FROM public.ecr.aws/ubuntu/ubuntu:${OS/22.04/22.04@sha256:6b9a65177e10e66138afa53e4d7d6d501e294980ef532adc55af51eaf459e398}
FROM nvidia/cuda:12.6.3-cudnn-devel-ubuntu22.04@sha256:b3e7fba84d169f46939f00c25be7d016f712a8d651f4756d6a55e693d84d94f2
```

A tag moves to a newer image every few weeks, and apt cannot install from a snapshot that is older than the packages of the base image: the first apt step ends with unmet dependencies. In `src/backend/Dockerfile` the build argument `OS` names the Ubuntu release. For `22.04` the substitution gives the image of that digest, and for any other value the release's tag, as before. The substitution needs the Dockerfile syntax 1.7, which Docker Engine has from version 26 on. The digest is that of an image for several architectures, so a build of the generic ARM64 component on Ubuntu 22.04 starts from the held base image as well. Its installs are not held.

**The one fetch without the check of the server's TLS certificate.** The snapshot service answers over https only, and the base image of the AMD64 image, the plain Ubuntu image, has no CA certificates: apt there cannot check the certificate of any server. So in an image without the file `/etc/ssl/certs/ca-certificates.crt`, and only there, the first call of the script makes one fetch with that check off:

- What is switched off: the check of the server's TLS certificate, for the host `snapshot.ubuntu.com` and no other, as options of two commands. Nothing is written into the image's apt configuration.
- For which fetch: one `apt-get update` that reads the `main` indexes of the release, of `-updates` and of `-security` from the snapshot and nothing else, and one `apt-get install` of `ca-certificates`, which brings `openssl` with it. Every apt command after these two checks the certificate.
- What still vouches for the two packages: apt checks, as always, the signature of Ubuntu's archive key on each index, with the key that the base image holds, and the SHA256 of each package against that signed index. Neither check is switched off, here or anywhere else. They are what vouched for every package of that image before: its base image reads Ubuntu's archive over plain http.

The build log says when the fetch was made:

```
use_apt_snapshot: this image had no CA certificates (/etc/ssl/certs/ca-certificates.crt), and the snapshot service answers over https only: ca-certificates and the package it depends on were fetched from the snapshot of 20261225T000000Z without the check of the server's TLS certificate, for snapshot.ubuntu.com and for this one fetch. apt checked the signature of each index and the SHA256 of each package as always. Every apt command from here on checks the certificate.
```

The other four base images hold CA certificates and never make this fetch. `test/backend-test/build_save_pkgs/test_use_apt_snapshot_script.py` fails when an option that switches off a check of apt stands anywhere else in a backend Dockerfile, in a script of `src/backend` or in a file of `src/backend/apt_snapshot`.

**The check.** After the last step that installs a system package, the image build runs `src/backend/check_dpkg_packages.py`, in the same step as the check of the Python packages (section 4.8). It compares dpkg's status file, `/var/lib/dpkg/status`, with `dpkg-packages.list`. A line of the list holds `<package>:<architecture>`, the version and the status as dpkg writes it, with one tab between them. When the image holds what the list says, the check prints:

```
check_dpkg_packages: OK: /var/lib/dpkg/status: 901 packages, as listed in /apt_snapshot/jp6/dpkg-packages.list
check_dpkg_packages: version not compared, the list holds *: openssl:arm64 20260904-1
check_dpkg_packages: version not compared, the list holds *: panorama:arm64 1.0.20261221
```

A version `*` in the list is not compared, and the check prints the version that the image holds. Two packages carry it, because their version is the day of a build: `panorama`, the product's own package, and `openssl`, which the SDK builder builds. When the image differs from the list, the image build stops, so nothing is published, and the check prints one line for each difference, and then the `version not compared` lines and a few lines that say what to do:

```
check_dpkg_packages: FAILED: /var/lib/dpkg/status differs from /apt_snapshot/jp6/dpkg-packages.list
check_dpkg_packages:   901 packages in the image, 901 listed, 4 differences
check_dpkg_packages:   other version: libarchive13:arm64: 3.6.0-1ubuntu1.9 in the image, 3.6.0-1ubuntu1.10 listed
check_dpkg_packages:   other status: tar:arm64: `hold ok installed` in the image, `install ok installed` listed
check_dpkg_packages:   in the image but not listed: example-package:arm64	0.1.0-1	install ok installed
check_dpkg_packages:   listed but not in the image: patch:arm64	2.7.6-7build2	install ok installed
```

- `other version`: the image holds the package at another version than the list. An apt step read another state of the archive than the list was taken from, or the base image is another one.
- `other status`: dpkg's status of the package is not the listed one, for example a package that is held, or one that was removed and left its configuration files.
- `in the image but not listed`: a step installed a package that the list does not name. The line ends with the package as a line of the list, with its tabs.
- `listed but not in the image`: no step installs the package any more, or its install failed. Look for the failure further up in the build log.

A list describes the image as the Build Fleet builds it. A manual build with a switch that changes the set of packages skips the check with a line that says so (`check_dpkg_packages: skipped`): JP5 with `ONNXRUNTIME_GPU=0` or `VLLM_ENABLE=1`, JP6 with `VLLM_ENABLE=0`, an empty `VLLM_SPEC` or `ONNXRUNTIME_GPU=0`, JP7 with `VLLM_ENABLE=0`, `ONNXRUNTIME_GPU=0` or `RAINIER_ENGINE=0`, AMD64_NVIDIA with `ONNXRUNTIME_GPU=0` or `LLAMACPP_ENABLE=0`. A JP5 build that compiles ONNX Runtime because no staged wheel is there (see 4.6) installs a compiler that the list does not name, and the check fails and names its packages. `src/backend/Dockerfile` uses the snapshot and the check only in a build for amd64 on Ubuntu 22.04. In any other build, the generic ARM64 component among them, the script changes nothing and each call says so:

```
use_apt_snapshot: not used: /apt_snapshot/amd64/snapshots is for amd64 and Ubuntu 22.04, and this image is arm64 and Ubuntu 22.04. apt reads its sources as they are.
```

**What is not held:**

- NVIDIA's repositories. The snapshot service does not keep them. Their packages come with the base image, which is named by digest, or are installed at versions that `Dockerfile.jp7` names. The check holds the result: a package of theirs at another version than the list fails the build.
- The SDK builder image (`src/edgemlsdk`). Its own apt and pip steps install what the day of its build offers. It hands the backend image eight packages of its own as files (`aws-c-iot`, `aws-crt-cpp`, `aws-iot-device-sdk-cpp-v2`, `aws-sdk-cpp`, `triton-core`, `triton-python-backend`, `panorama` and `openssl`). The list holds their names and their status, and the version of the first six. What was compiled into them is not held.
- The web UI image (`src/frontend/Dockerfile`): its base images are named by tag, and nothing of this section or of 4.8 reaches it.
- The generic ARM64 component (see above).
- What a step fetches without apt or pip, such as a source archive or `get-pip.py`: it is held only where the step itself names a version or a checksum.

**The refresh.** The timestamps and the lists age: a package with a security fix reaches an image only through a newer timestamp or a newer line. Refresh every image once a month, and at once when an alert or a scan names a package that a list holds. A refresh is one pull request for all images, and it takes two builds of each image, because only a build can say what apt and pip install on a given day:

1. On a branch that serves the first builds only, give every `group` line of each `snapshots` file one new timestamp, a moment of the past few days. Delete every package line from each `dpkg-packages.list`, and every `name==version` line from the Python lists as section 4.8 says, so that each holds only its comments. Build each image. The apt and pip steps install what the snapshot of that moment and the indexes of that day offer. The check stops each build, and its lines name everything the image holds: `in the image but not listed:` for the system packages, `installed but not listed:` for the Python packages. The suite fails on this branch, which is never merged.
2. On the branch of the pull request, set the same timestamps. The lines after `in the image but not listed: ` are the new `dpkg-packages.list`: put `*` in the place of the version of `panorama` and of `openssl`, and keep the lines sorted by name. Make the Python lists as section 4.8 says. Say in the head of each file which build it is from, and write the records anew (below).
3. Build each image again. Both checks pass when the image holds what the lists say.
4. Verify each second build on a device of that image before you roll it out.

A refresh need not change a base image. When a `FROM` line gets a new digest, the timestamp of the first group must not be older than the new base image, and the commit updates the baselines of that Dockerfile (see `.kiro/steering/builds.md`). A changed timestamp reruns every step of the build from the first apt step on, and a changed `dpkg-packages.list` reruns the check alone.

Dependabot does not read the two files of an image, on purpose: their names are ones that GitHub's dependency graph does not list, so no alert names a system package. Between two refreshes, Amazon ECR's scan on push reports the system packages of a pushed image that have a known vulnerability, where it is switched on for the repositories that hold the images.

**The record of the two files.** `test/backend-test/build_save_pkgs/baselines/src_backend_apt_snapshot_<image>.sha256.txt` holds the sha256 of the two files of an image, as `sha256sum` prints it. The timestamps and the list change together, and the commit that changes them writes the record anew, from the repository root. For JP6:

```bash
sha256sum src/backend/apt_snapshot/jp6/* > test/backend-test/build_save_pkgs/baselines/src_backend_apt_snapshot_jp6.sha256.txt
python3 -m pytest test/backend-test/build_save_pkgs -p no:cacheprovider --noconftest -q
```

`test_apt_snapshot.py` fails when a file differs from its line of the record, when a file has no line there, and when the record is missing. The suite never writes the record.

### Step 5: Set Up Accounts

#### 5.1 UseCase Account (Required)

- **Single-account setup**: nothing to do — `./deploy-portal.sh single-account` (Step 1.2) already created the `DDASageMakerExecutionRole`, and its first deploy put the Portal Account ID on the trusted UseCase account list.
- **Multi-account setup**: run the orchestrator with the `usecase` topology **in the UseCase Account** (with that account's credentials). It runs only the account-role step, prompts for the Portal Account ID and External ID, and creates `DDAPortalAccessRole` + `DDASageMakerExecutionRole`:

  ```bash
  cd edge-cv-portal
  ./deploy-portal.sh usecase
  ```

  Non-interactive (CI):

  ```bash
  ./deploy-portal.sh usecase --non-interactive \
      --portal-account-id 123456789012 --external-id abc-123
  ```

The Deployment Summary prints the cross-account role ARN and the External ID. Save the generated `usecase-account-*-config.txt` file (written to `edge-cv-portal/`) — you'll upload it when creating a UseCase.

**Trust the UseCase Account in the Portal Account (multi-account, before Step 6).** The portal can assume `DDAPortalAccessRole` only in accounts on its trusted list (Step 1.2), so add the UseCase Account ID to the list and redeploy the portal, with the Portal Account's credentials:

```bash
# In the Portal Account, in the portal's region
# 1. The list the portal trusts now:
aws ssm get-parameter --name /dda-portal/trusted-usecase-account-ids \
    --query Parameter.Value --output text --region <region>
#    ParameterNotFound? Then it is the list the deployed portal stacks grant:
aws cloudformation get-template --stack-name EdgeCVPortalComputeStack --region <region> \
    --query TemplateBody --output json | grep -oE ':iam::[0-9]{12}:role/DDAPortalAccessRole"' | cut -d: -f4 | sort -u
# 2. Store it with the UseCase Account ID added:
aws ssm put-parameter --name /dda-portal/trusted-usecase-account-ids --type String --overwrite \
    --value "<current-ids>,<usecase-account-id>" --region <region>
# 3. Redeploy the portal with it:
cd edge-cv-portal
./deploy-portal.sh single-account --region <region>
```

- The value is a comma-separated list of 12-digit account IDs. Keep the IDs already on it; the Portal Account ID needs to stay only if use cases also run in the Portal Account. Removing an account is the same edit. Before its first step the deploy prints `⚠️  <stack>: adds <id> (the portal may then assume their DDAPortalAccessRole)` for each account it adds and `⚠️  <stack>: removes <id>` for each one it drops; `./deploy-infrastructure.sh`, `./deploy-frontend.sh` and `infrastructure/deploy_portal_fixes.sh` print the same lines, and a `cdk deploy` you run yourself prints neither.
- Deploy the UseCase Account stack (above) before you redeploy: the list also names each account's `DDASageMakerExecutionRole` in the portal's detector-export repository policy.
- Keep a multi-account list in the SSM parameter. `export TRUSTED_USECASE_ACCOUNT_IDS=<ids>` overrides it for one run only: a later run without the variable, including `./deploy-infrastructure.sh` on its own or a `cdk deploy` you run in `infrastructure/`, deploys the parameter's list again and drops every account only the variable added. With no parameter, only `./deploy-portal.sh single-account`, `./deploy-frontend.sh` and `infrastructure/deploy_portal_fixes.sh` fall back to the list the deployed stacks grant; `deploy-auth.sh`, `deploy-infrastructure.sh` and `cdk` stop with `ComputeStack requires a non-empty trustedUseCaseAccountIds list`. A `trustedUseCaseAccountIds` CDK context value in `infrastructure/cdk.json`, `infrastructure/cdk.context.json` or `~/.cdk.json` overrides both.
- Restrict `ssm:PutParameter` on `/dda-portal/trusted-usecase-account-ids` to the administrators who deploy the portal: whoever can write it decides, at the next deploy, which accounts' `DDAPortalAccessRole` the portal may assume.
- Until the redeploy has finished, the onboarding wizard's **Verify Role** fails with `AccessDenied: ` followed by STS's message that the portal's role is not authorized to perform `sts:AssumeRole` on the UseCase Account's `DDAPortalAccessRole`, and creating the use case answers `400 bucket_not_eligible`, shown as "The portal could not assume the role configured for this bucket". A wrong External ID gives the same errors.

> `./deploy-account-role.sh` can still be run directly (menu option 1 = single-account, 2 = UseCase account, 3 = Data account); it is the script the orchestrator runs for you.

#### 5.2 Data Account (Optional, for multi-account)

If your training data lives in a separate AWS account, run the `data` topology **in the Data Account**:

```bash
cd edge-cv-portal
./deploy-portal.sh data
```

For CI add `--non-interactive --portal-account-id <id> --external-id <id>`, and optionally `--data-buckets <bucket1,bucket2>`.

Save the generated `data-account-*-config.txt` file, then register it in the portal:

1. Go to **Settings** → **Data Accounts** → **Add Data Account**
2. Upload the `data-account-*-config.txt` file to auto-fill the fields
3. Enter a name and click **Register**

This only needs to be done once per data account. All future UseCases can select it from a dropdown.

### Step 6: Create UseCase

> **User guide:** [2. Use Cases](docs/user-guide/02-use-cases.md)

1. Go to **Use Cases** → **Onboard New Use Case**
2. Choose setup type (Single Account or Multi-Account)
3. For multi-account: upload `usecase-account-*-config.txt` to auto-fill role details
4. Configure data account (select from registered accounts or enter manually)
5. Select the use case's S3 bucket: an existing bucket must already be tagged `dda-portal:managed=true` (and ABAC-enabled when it is reached through a cross-account role), or a PortalAdmin creates one with **Create new bucket**, which tags and allows it automatically
6. Click **Create Use Case**

This provisions Greengrass components, creates `DDAPortalComponentAccessPolicy`, and sets up S3 buckets. The portal checks each configured bucket's tags through the use case's role at creation and answers `400 bucket_not_eligible` with a remedy for an untagged, unreadable or already-configured bucket (see `edge-cv-portal/ADMIN_GUIDE.md`, "Onboarding a New Customer").

### Step 7: Set Up Edge Devices (Add Device)

> **Video:** [Module 1: Device Setup](https://youtu.be/PFdFycCQXA0) · **User guide:** [15. Devices](docs/user-guide/15-devices.md)

Register each edge device with **Add Device** on the **Devices** page. The portal generates a one-line setup command that contains a single-use setup token. Running the command on the device installs AWS IoT Greengrass and the DDA host dependencies, provisions the device in the UseCase account, and registers it with the portal. The device needs no repository checkout, AWS login, IAM user, or access keys. Create the UseCase first ([Step 6](#step-6-create-usecase)): every device is registered under a UseCase.

#### 7.1 Device Prerequisites

- Ubuntu 20.04, 22.04, or 24.04 on x86_64 or aarch64. That covers Jetson devices on JetPack 5 (Ubuntu 20.04), JetPack 6 (Ubuntu 22.04), or JetPack 7 (Ubuntu 24.04), x86_64 machines with or without an NVIDIA GPU, arm64 machines with a supported NVIDIA GPU on Ubuntu 24.04 without Jetson Linux ([7.7](#77-arm64-nvidia-devices)), and generic arm64 machines. JetPack 4 (Ubuntu 18.04) is not supported.
- `sudo` access and the `curl` (or `wget`), `sha256sum`, `tar`, and `lsb_release` commands.
- At least 2 GB free on `/` for the installer. The LocalServer container images deployed later are larger than 2 GB, so leave room for them.
- Outbound internet access to the portal API and AWS. The installer downloads packages and the Greengrass software.

The installer checks these first. If any are missing, it lists every unmet prerequisite and exits without changing the system.

Every device also needs systemd as its init system, because Greengrass is installed as a systemd service. The setup checks this later, after it has installed the host packages and before it installs Greengrass, and stops there when systemd is not running. Under WSL2 the message names the setting that turns systemd on ([7.7](#77-arm64-nvidia-devices)).

x86_64 machines with an NVIDIA GPU also need the NVIDIA driver and the NVIDIA Container Toolkit, configured for Docker, before you deploy `aws.edgeml.dda.LocalServer.amd64Nvidia`. The setup does not install them, and it registers the NVIDIA container runtime only on Jetson.

arm64 machines that are to run `aws.edgeml.dda.LocalServer.arm64Nvidia` (Target Architecture `arm64_nvidia`, build target ARM64_NVIDIA) need three more things before you run the setup command: the NVIDIA driver (`nvidia-smi` lists the GPU), Docker, and the NVIDIA Container Toolkit configured for Docker (`sudo nvidia-ctk runtime configure --runtime=docker`, then `sudo systemctl restart docker`). The setup keeps a Docker that is already installed. It installs neither the driver nor the toolkit, and it does not configure Docker for the GPU. On a host that it detects as `arm64_nvidia` it checks them at the same point as systemd: it runs `docker run --rm --gpus all nvcr.io/nvidia/cuda:13.0.2-base-ubuntu24.04 nvidia-smi`, with the image pinned by digest, and stops when that command fails. Docker pulls the image from `nvcr.io` unless the host already has it.

When one of the two checks stops the setup, Greengrass is not installed, the output shows `Provisioning failed at step: Provision station (setup_station.sh)` with the path of the installation log, and the registration becomes `Failed`. The message that names the missing prerequisite, with the output of the failed command, is in that log ([7.3](#73-run-the-setup-command-on-the-device)). Fix the prerequisite, click **Regenerate**, and run the new command.

To try the portal without edge hardware, launch an Ubuntu x86_64 EC2 instance with 30 GB or more of disk and run the setup command on it. A Graviton (arm64) instance is detected as `arm64_cpu` and needs the generic ARM64 LocalServer, which Build Fleet does not build ([4.2](#42-start-a-build)).

#### 7.2 Register the Device

Registering a device takes the Operator, UseCaseAdmin, or PortalAdmin role.

1. Go to **Devices**, select the UseCase in **Use Case**, and click **Add Device**.
2. In **Register Edge Device**, fill in:
   - **Device name**: the IoT Thing name for the device, 1–128 letters, digits, colons (`:`), underscores (`_`), or hyphens (`-`). The name must not already exist in the UseCase account or in another registration.
   - **Device group**: an existing IoT thing group, or a new group name (same characters). The device joins this group during setup. If the group already has a group deployment, the device receives that deployment once it is set up ([Thing Group Targets](#thing-group-targets)).
3. Click **Register device**. The **Setup command for `<device name>`** dialog shows the command and when its token expires. Click **Copy command**.

The command has this form. Always copy the real command from the portal, because it contains the token and the installer checksum:

```bash
curl -fsSL https://<portal-api>/quick-setup/bootstrap -o /tmp/dda-qs.sh && echo "<sha256>  /tmp/dda-qs.sh" | sha256sum -c - && sudo bash /tmp/dda-qs.sh --endpoint https://<portal-api>/quick-setup --token <setup-token>
```

The registration appears in the **Device Registrations** panel with **Status** `Pending` and its **Token Expires** time.

#### 7.3 Run the Setup Command on the Device

Paste the command into a shell on the device, as a user that can run `sudo`, and keep the shell session open until the command finishes. The command:

1. Downloads the installer and verifies its SHA-256 checksum before running it.
2. Checks the prerequisites.
3. Downloads the setup bundle and verifies its checksum.
4. Exchanges the token for short-lived AWS credentials limited to the provisioning steps for this device. The token is used up here. The credentials stay in memory and are cleared when the run ends.
5. Provisions the device. It installs Java, Python 3.11, the AWS CLI, GStreamer, and Docker; on Jetson it also registers the NVIDIA container runtime. For the host scripts of model components it gives the system Python the `protobuf` and `requests` packages: with pip, or from the distribution's packages (`python3-protobuf`, `python3-requests`) where the distribution manages the system Python and pip may not install, as on Ubuntu 24.04. It then checks that the host runs systemd and, on an `arm64_nvidia` host, that a container can use the GPU, which `aws.edgeml.dda.LocalServer.arm64Nvidia` (build target ARM64_NVIDIA) needs ([7.1](#71-device-prerequisites)). It installs Greengrass Core v2 under `/aws_dda/greengrass/v2`, creates the IoT thing in the device group, sets up the `GreengrassV2TokenExchangeRole` permissions, and tags the core device `dda-portal:managed=true` so the portal lists it.
6. Checks that the device is in the device group and that the `greengrass` service is active.
7. Detects the device's DDA Target Architecture (`arm64_jp5`, `arm64_jp6`, `arm64_jp7`, `arm64_nvidia`, `x86_64`, `x86_64_nvidia`, or `arm64_cpu`) and reports the result to the portal.

The output shows each step and ends with `✅ Station Quick Setup completed successfully`. The full log is in `/var/log/dda-quick-setup-<timestamp>.log` (in `/tmp` if `/var/log` is not writable).

A run that is interrupted after the token exchange (step 4), for example by Ctrl-C, a closed SSH session, or a reboot, reports no result to the portal, so the registration stays `In progress` ([7.4 Setup Token Rules](#74-setup-token-rules)). The same happens when the output warns that the setup status could not be reported to the Edge CV Portal.

If the output warns that `DDAPortalComponentAccessPolicy` could not be verified or attached, make sure that policy is attached to `GreengrassV2TokenExchangeRole` in the UseCase account. Without it, deployments can fail with S3 or ECR access errors (see [Edge Device Issues](#edge-device-issues)).

For details of the setup flow, see [station_install/quick_setup/README.md](station_install/quick_setup/README.md).

#### 7.4 Setup Token Rules

- A token is valid for 90 minutes from when the command is generated.
- Run the command with at least 15 minutes of validity left. The credential exchange refuses a token closer to expiry.
- A token works once. It is consumed when the device exchanges it for credentials, so the same command cannot be run a second time.
- Until it has run, the command works for whoever runs it first. Share it only with the person setting up the device, and click **Delete** or **Regenerate** if it may have reached anyone else.
- **Regenerate**, in the **Device Registrations** panel, issues a new command for a registration that is not completed and invalidates the previous token. An `Expired` or `Failed` registration returns to `Pending`. An `In progress` registration keeps that status, and its new command is refused at the credential exchange, so **Regenerate** does not restart it.
- **Delete** removes a registration that is not completed and invalidates its token.
- Neither **Regenerate** nor **Delete** stops a run that has already exchanged its token: the run's credentials stay valid until they expire (at most 1 hour) but can no longer report its result, so do not use either while the command is still running.
- An invalid or expired token stops the installer with "Generate a new setup command from the Edge CV Portal and run it again." Repeated invalid attempts from the same IP address are rate-limited.

#### 7.5 Verify the Device

- **Devices** → **Refresh**: the registration **Status** goes from `Pending` to `In progress` to `Completed` (or `Failed`).
- The device appears in the **Devices** table under its device name. Its **Status** shows `Healthy` once Greengrass connects. It has no DDA components until you deploy them.
- Open the device. **Overview** shows the **Target Architecture (DDA)** that the setup recorded, for example `arm64_jp6`. If it shows **Not recorded**, click **Edit** and set it: vLLM and node-plugin deployments are rejected without it, and Create Deployment can only filter LocalServer variants for a device whose architecture is recorded.
- On the device, `sudo systemctl status greengrass` shows the service running. More commands are in [Edge Device Management](#edge-device-management).
- If the registration **Status** is `Failed`, read the log on the device and fix the cause. Then click **Regenerate** and run the new command.

#### 7.6 JetPack 7 (JP7) Devices

- Jetson Thor devices on JetPack 7 (L4T R38, or R39 from JetPack 7.2; Ubuntu 24.04) are recorded as `arm64_jp7` and need `aws.edgeml.dda.LocalServer.arm64JP7`. Create Deployment does not offer them the JP5 or JP6 LocalServer, and it does not offer the JP7 LocalServer to JP5 or JP6 devices.
- An Orin on JetPack 7.2 also reports L4T R39, but setup leaves its architecture unrecorded, because the JP7 build targets Thor's GPU.
- GPU access needs the NVIDIA container runtime registered with Docker. The setup registers it with `nvidia-ctk` or in `/etc/docker/daemon.json`. If the output warns that neither `nvidia-ctk` nor `nvidia-container-runtime` was found, GPU containers will not start: install the NVIDIA Container Toolkit on the device before you deploy.
- DLR-only (Neo-compiled) models are not supported on JP7. Use ONNX models instead ([Using ONNX Models](#using-onnx-models)).
- The JP7 LocalServer includes vLLM ([Using LLMs (vLLM)](#using-llms-vllm)).

#### 7.7 ARM64 NVIDIA Devices

An arm64 machine with a supported NVIDIA GPU that runs Ubuntu 24.04 without Jetson Linux (L4T) is recorded as `arm64_nvidia` and needs `aws.edgeml.dda.LocalServer.arm64Nvidia`, the ARM64_NVIDIA build target ([4.2](#42-start-a-build)). The reference device is an NVIDIA Spark-class Windows on Arm machine that runs Ubuntu 24.04 under WSL2. This section describes WSL2 as the setup that was tried, not as general support. A bare-metal machine with the same GPU is the same target and has not been tried.

> **Validated on the reference device.** Version 1.0.0 of this LocalServer was built from a test portal and run on the reference device on 2026-12-24: the setup command, the component, an ONNX object detector on the GPU, two workflows and a vLLM model. The detector's and the LLM's results equal those of CPU references ([verification notes](.kiro/specs/arm64-nvidia-support/verification-notes.md), "Task 16"). Stream cameras (RTSP and RTMP) and the scene analytics nodes ran on it on 2026-12-24 and 2026-12-25 ("Task 17" there): RTSP and RTMP sources with H.264 and H.265 on the GPU's decoders, a triggered workflow on the laptop's webcam, and a continuous workflow with the three analytics nodes. The workflow checks passed with the device's time service stopped, and the continuous workflow passed again on 2026-12-25 after the service had been switched off for good. With it running, the backend restarted twice under the continuous workflow ("A step of the wall clock" below). Below, **not tested** marks what is still open.

Which hosts are recorded as `arm64_nvidia`:

- **Supported GPUs.** The image carries GPU code for CUDA compute capability 12.1 and for no other. `nvidia-smi --query-gpu=compute_cap --format=csv,noheader` prints a GPU's capability. The setup records `arm64_nvidia` when the host has no L4T, `nvidia-smi` lists at least one GPU, and every GPU it lists reports 12.1.
- **Other NVIDIA GPUs stay `arm64_cpu`.** An arm64 host with an NVIDIA GPU that reports another capability, for example a Graviton instance with a T4G (7.5), or whose capability cannot be read, is set up for the CPU LocalServer, `aws.edgeml.dda.LocalServer.arm64`. The installation log says so and names the capability that was read, or that none could be read.
- **Hosts recorded as `arm64_cpu` until now.** Before this target existed, every arm64 host without Jetson Linux was recorded as `arm64_cpu`. Such a host with a 12.1 GPU is recorded as `arm64_nvidia` at its next quick setup. Its record does not change before that.
- **Changing the record.** The recorded architecture can be changed on the device's page in the portal: **Overview** → **Target Architecture (DDA)** → **Edit** ([7.5](#75-verify-the-device)). The edit changes the portal's record, which decides what Create Deployment offers. It does not change the device. The setup also writes the architecture into the device's Greengrass configuration (`platformOverride.variant`), and Greengrass matches plugin components, and workflow components packaged for more than one arm64 architecture, against that value. To change both, delete the device in the portal together with its IoT thing, register it again and run the new setup command. On the reference device that second setup rewrote the value and the record, in both directions.
- **Create Deployment** offers a device recorded as `arm64_nvidia` this LocalServer and the model components published for it. It does not offer such a device the JetPack or CPU LocalServer or their model components. It hides this LocalServer and its model components for a device of another recorded architecture and for a device with no recorded architecture.

Host and GPU access:

- **Prerequisites.** The NVIDIA driver, Docker, the NVIDIA Container Toolkit configured for Docker, and systemd ([7.1](#71-device-prerequisites)). Under WSL2 the Windows NVIDIA driver provides the GPU, and `nvidia-smi` is `/usr/lib/wsl/lib/nvidia-smi`, which is not on root's `PATH`. The setup looks for it there too.
- **GPU access.** The component starts its backend under the Compose profile `generic_nvidia`, which requests the GPUs through the NVIDIA Container Toolkit, as `aws.edgeml.dda.LocalServer.amd64Nvidia` does. The image is built from the JetPack 7 inputs, with its ONNX Runtime and vLLM compiled for 12.1 ([4.6](#46-onnx-runtime-wheels-for-the-jetson-images)). It uses its own CUDA 13.0, and nothing of a Jetson is mounted into it.
- **CSI cameras are not supported.** The component installs no CSI camera service.
- **If the component does not start.** The component reports RUNNING only after the backend container has passed its health check. Otherwise the deployment fails. Read `/aws_dda/greengrass/v2/logs/aws.edgeml.dda.LocalServer.arm64Nvidia.log` and the backend container's log (`docker ps -a` names the container, `docker logs <container>` prints its log). A container that cannot get the GPU, or that misses a driver library, points to the prerequisites: the NVIDIA driver, the NVIDIA Container Toolkit, and Docker's GPU support.

Models, workflows, and LLMs:

- A model's components for this target are named `model-<name>-arm64-cuda` and, for a compiled ONNX export, `model-<name>-onnx-arm64-cuda`. They depend on `aws.edgeml.dda.LocalServer.arm64Nvidia`. A model published before the portal knew this target has no such component: package and publish it again, then package the workflows that use it for `arm64_nvidia`.
- DLR-only (Neo-compiled) models are not supported, as on JP7. Use ONNX models instead ([Using ONNX Models](#using-onnx-models)).
- **The first model on a new device needs one restart.** On a device that has never had a model, the first model does not load: the model component's log ends with `the load request was not accepted (last state unknown, last start answer HTTP 500)`. Restart the application once, with **Restart application** in the device web UI or with `curl -X POST http://localhost:5000/restart-dda` on the device. The model then loads, and later models need no restart. This holds for every LocalServer variant, not only this one, and a fix is in a separate change.
- A workflow with a stream camera (RTSP or RTMP) or scene analytics node can be packaged for `arm64_nvidia`. The device needs LocalServer 1.0.0 or later. A workflow with an RF-DETR-Seg model cannot be packaged for it yet (`RFDETR_SEG_UNSUPPORTED_ARCH`): that feature is turned on for this target once a build has run it on a device.
- **A step of the wall clock during a model call no longer restarts the backend, in a build with the fix.** A build of `aws.edgeml.dda.LocalServer.arm64Nvidia` from a tree with `src/edgemlsdk/patches/edgeml-triton-python-backend-r25.11.diff` keeps its backend running when the device's wall clock is stepped while a model call is in flight. To tell whether a device's build has the fix: `docker exec <backend container> grep -a -c "It was ended when it stopped answering" /opt/tritonserver/backends/python/libtriton_python.so` prints 1 with the fix and 0 without. A build of this target from before the fix does this: when the wall clock is set forward by a second or more during a model call, Triton reports `Stub process ... is not healthy`, the runs that follow fail, and seconds later the backend container crashes and Docker starts it again. Under WSL2 each crash also writes two crash dumps, about 4.6 GB together, into `AppData\Local\Temp\wsl-crashes` of the Windows user. Every workflow with a model makes that call. The distribution's journal has a `systemd-resolved` line `Clock change detected` for each step, and `sudo journalctl -u systemd-resolved --since "10 minutes ago" | grep -c "Clock change detected"` counts the steps of the last ten minutes. On the reference device the clock is stepped about every 33 seconds while `systemd-timesyncd` runs, and with a build without the fix a continuous workflow at 2 runs a second crashed the backend twice in 11 minutes. There, `systemctl disable --now systemd-timesyncd` stops the steps (`systemctl enable --now systemd-timesyncd` undoes it). What was checked: on 2026-12-27 a build with the fix ran that continuous workflow on the reference device for 45 minutes with the time service on. The clock took 78 forward steps of 1.0 to 1.3 seconds, 5,448 runs completed, none failed, and the backend container did not restart. 21 of the steps fell into a model call, after the workflow had been paused briefly to place its runs on the steps, and each of those runs completed. The reference device was then put back on the build it ran before, which has no fix. Later on 2026-12-27 it got a build of `main` with the fix, and since 2026-12-28 its time service is enabled and on again: before that, in 52 minutes of that continuous workflow with the service on, the clock took 64 forward steps of 1.0 to 1.2 seconds, 6,237 runs completed and none failed, 19 of them with a step in their model call (again after brief pauses that placed the runs on the steps), and in the 61 minutes after the service was enabled the clock took 111 more steps; the backend container did not restart. The clock after the laptop sleeps or the distribution restarts with the service off is **not tested**. With the fix, a stub process that really stops answering is ended, and the runs of its model fail with `Stub process ... is not healthy. It was ended when it stopped answering; the model has to be loaded again.` A build that also has the reload then loads the model again by itself, at most three times in an hour for a model: the backend's log has a WARNING with `Loading the model again: automatic reload <n> of at most 3 in an hour` and then `Triton model <name> is READY again <t>s after its stub was ended`, and the runs after it complete. A triggered run that arrives while the model is being loaded again can be refused with HTTP 503, with `state UNLOADING` or with `state UNAVAILABLE. The model failed to load; redeploy or restart its model component.`: no load has failed then, and nothing has to be redeployed or restarted, because the model is `READY` again seconds later. `docker exec <backend container> test -f /dda_triton/stub_reload.py` succeeds on a build with the reload. A build with the fix and without the reload, which the reference device's build is, leaves the model down until it is stopped and started. `aws.edgeml.dda.LocalServer.arm64JP7` is built from the same file. A build of it with the fix and the reload passed the reproduction of `test/backend-test/triton_clock_step/` in a container on 2026-12-30; on a JetPack 7 device it is **not tested**. The components with Triton 2.45.0 (`arm64JP5`, `arm64JP6`, `amd64`, `amd64Nvidia`, `arm64`) had the fault in a harsher form: the backend process ended in the run in which a stub was reported, also when a stub really stalled or ended. They have a fix of their own, `src/edgemlsdk/patches/edgeml-triton-python-backend-r24.04-clock-step.diff`, and the `grep` above tells a build with it too. What was checked: builds of `amd64Nvidia` and `arm64JP6` with the fix and the reload ran on an x86-64 workstation with NVIDIA GPUs on 2026-12-30 and on a Jetson AGX Orin with JetPack 6 on 2026-12-31. On each, the wall clock was set 1.5 seconds forward and back, 252 times each in 42 minutes, while a workflow ran twice a second: 5,280 runs completed, none failed, and the backend container did not restart. Then the stub of the workflow's model was stopped for 2.5 seconds and, in a second pass, killed: each time the run in flight failed, the model was `READY` again 4 to 5 seconds later without anyone acting, and the runs after it completed. Both devices were then put back on the version they ran before. Builds of `arm64JP5` and `amd64` passed the reproduction in a container and are **not tested** on a device, and `arm64` was not built. The spec is [`.kiro/specs/triton-python-stub-clock-step-crash/bugfix.md`](.kiro/specs/triton-python-stub-clock-step-crash/bugfix.md), and `verification-notes.md` beside it has the check.
- The LocalServer includes vLLM, built for compute capability 12.1 ([Using LLMs (vLLM)](#using-llms-vllm)). Its model components are named `model-vllm-<name>-arm64-cuda`. The portal's memory fit check has no profile for this target, so it neither warns about nor blocks a model for it.
- **vLLM's memory check under WSL2.** At start, vLLM treats a 12.1 GPU as one that shares the system's memory, and compares `gpu_memory_utilization` times the GPU's memory with the free memory of the WSL distribution. With WSL's default memory (50% of the Windows memory, about 25 GiB on the reference device against 110 GiB that CUDA reports), `gpu_memory_utilization` has to stay below about 0.2 there. The value 0.3 of the smoke test in [Using LLMs (vLLM)](#using-llms-vllm) stops with `Free memory on device ... is less than desired GPU memory utilization`, and 0.15 starts. Raising `[wsl2] memory` in `.wslconfig` should raise that bound: **not tested**. The two values were measured with a vLLM installed by hand into the JetPack 7 image. A deployed vLLM model component with 0.15 loaded on the reference device, beside a loaded ONNX model.

WSL2, the reference setup. The reference device needed these three settings. On a WSL2 host the setup writes them to the installation log. It reads and changes nothing on the Windows side.

- `/etc/wsl.conf` in the distribution, so that systemd runs. After the change, run `wsl --shutdown` in Windows and start the distribution again.

  ```ini
  [boot]
  systemd=true
  ```

- `%UserProfile%\.wslconfig` on Windows, so that WSL does not stop the distribution while it is idle. By default WSL stops a distribution that has been idle for 15 seconds. With this setting the reference device's distribution kept running for 11 minutes after every terminal window was closed. That test does not settle it, because WSL's own init process still held the closed terminal. A run after a Windows restart is **not tested**.

  ```ini
  [general]
  instanceIdleTimeout=-1
  ```

- Windows power settings: the machine must not go to sleep.

On the reference device the setup ran the GPU container command of [7.1](#71-device-prerequisites) with the NVIDIA driver 617.74 on Windows and, inside the distribution, Docker Engine 29.10.2 and NVIDIA Container Toolkit 1.20.3. Docker Desktop was not tried.

Starting the distribution after Windows restarts (**not tested**). Microsoft's `.wslconfig` reference lists no setting that starts a distribution with Windows. A scheduled task can start it when the Windows account that owns the distribution logs on. These steps have not been run on the reference device, and no Windows restart has been tested. In PowerShell, signed in as that account and not elevated (`wsl -l -v` lists the distribution's name, `Ubuntu-24.04` on the reference device):

```powershell
$action   = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\wsl.exe" -Argument "-d Ubuntu-24.04 --exec /bin/true"
$trigger  = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Start WSL Ubuntu-24.04" -Action $action -Trigger $trigger -Settings $settings
```

The task starts the distribution, runs `/bin/true`, and ends. systemd then starts the enabled services, Docker and Greengrass among them. Nothing stays attached, so the distribution keeps running only because of `instanceIdleTimeout=-1`. `Unregister-ScheduledTask -TaskName "Start WSL Ubuntu-24.04" -Confirm:$false` removes the task. Its limits:

- The distribution starts when that account logs on, not when Windows starts. After a restart without a logon, for example one that Windows Update does at night, the device stays down until someone signs in. Starting it before logon was not tried.
- Without `instanceIdleTimeout=-1`, WSL stops the distribution about 15 seconds after the task's command ends.

To check the task without a Windows restart, run the following in PowerShell. It stops everything that runs in the distribution. Afterwards `wsl -l -v` should show the distribution as `Running` with no terminal window open.

```powershell
wsl --shutdown
Start-ScheduledTask -TaskName "Start WSL Ubuntu-24.04"
Start-Sleep 90
wsl -l -v
```

Cameras and the device web UI on the reference device:

- **Verified:** the static image camera and the folder source. A workflow with each ran to a result. The static image was pinned from the device's page in the portal, and the workflow's camera node was bound to it at deployment; the portal refuses the deployment without that binding.
- **Verified: RTSP and RTMP stream cameras.** The connection test passed over RTSP and over RTMP, from a synthetic stream with H.264 and with H.265 and from the laptop's webcam with H.264; the device decoded on the GPU (`nvh264dec`, `nvh265dec`). A deployed workflow ran triggered runs on webcam frames over RTSP. A deployed continuous workflow processed a synthetic RTMP stream at 2 frames a second for 20 minutes, 2,400 runs, with a detection counter, an object association and an event gate node whose results equal a recomputation. The workflow runs were made with the device's time service stopped, and the continuous workflow and a triggered run on a webcam frame again with it switched off ("A step of the wall clock" above). Every source was on the device's loopback address.
- **Not tried:** USB (V4L2), GigE Vision, and the static video camera. Camera discovery lists Aravis' fake camera.
- **The device web UI from Windows.** The reference device's `.wslconfig` has `networkingMode=mirrored`. With it, Windows reaches the web UI at `http://localhost:3000` (and at `https://localhost:3443`, with a self-signed certificate) and the API at `http://localhost:5000`. This was checked with Windows' `curl.exe`, not in a browser. The machine's own network address does not answer from Windows itself. Access from another machine on the network, and WSL's default NAT networking, are **not tested**.

A Windows camera through an RTSP bridge. Under WSL2 a camera of the Windows machine, such as a laptop's built-in webcam, belongs to Windows, and the distribution has no `/dev/video*`. On the reference device, an ASUS ProArt P14 Spark laptop, an RTSP server on the Windows side publishes the webcam, and DDA reads it as an RTSP camera. This is the setup that ran there ("Task 17" of the verification notes). It is not a part of DDA, and DDA installs nothing on Windows. The user guide has the steps, in [26. Using with NVIDIA Spark Laptops with Webcams under Windows and WSL](docs/user-guide/26-nvidia-spark-laptop-webcams.md), and the bridge's start script, its settings and a readme are in [`assets/dda-webcam-bridge`](assets/dda-webcam-bridge/README.md).

- **What runs on Windows.** One folder with two programs and two text files. There is no installer, no service, no startup entry and no `PATH` change; deleting the folder removes the bridge.
  - `mediamtx.exe`: [MediaMTX v1.23.0](https://github.com/bluenviron/mediamtx/releases/tag/v1.23.0), the RTSP server, from `mediamtx_v1.23.0_windows_amd64.zip` (SHA-256 `4bd2a2d5347c9644faa1479aacfb6bd7d376870f4b27a60de829ac8d3c5a1534`). The x64 program runs emulated on Windows on Arm.
  - `ffmpeg.exe`: FFmpeg n9.1 for Windows arm64, which captures and encodes. The checks and the figures below were made with `ffmpeg-n9.1-58-gdc3fa0e87b-winarm64-gpl-9.1.zip` (SHA-256 `27337db6a18fbf7dcada89ae31ee513b1729ad04c4f3aaf6728183e14db5625d`) of [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-24-14-01). It is a daily build, whose release FFmpeg-Builds removes once 14 newer builds exist. On 2026-12-25 the bridge also ran once, for one triggered run on a webcam frame, with that project's last build of November 2026, which it keeps for two years: `ffmpeg-n9.1-7-gb19b76de55-winarm64-gpl-9.1.zip` (SHA-256 `aacf1a4bb73a3da118361d0a7e02dc9a3ebbd805b9218994b1a1cfad2579b73f`) of the [release of 2026-11-30](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-11-30-12-45). The [readme](assets/dda-webcam-bridge/README.md) of the bridge's files names that build for a new setup.
  - [`mediamtx.yml`](assets/dda-webcam-bridge/mediamtx.yml), the settings, and [`start-webcam-bridge.cmd`](assets/dda-webcam-bridge/start-webcam-bridge.cmd), which starts the bridge. Closing its window, or Ctrl+C in it, stops the bridge and releases the camera. Both files are in `assets/dda-webcam-bridge` as they ran on the reference device.
- **`mediamtx.yml`.** The camera name in `-i "video=ASUS FHD webcam"` is the one value to change for another machine. In a terminal in the folder, `ffmpeg.exe -f dshow -list_devices true -i dummy` lists the camera names, and `ffmpeg.exe -f dshow -list_options true -i "video=ASUS FHD webcam"` lists a camera's sizes and frame rates.
- **Networking.** The distribution needs `networkingMode=mirrored` in `.wslconfig`, as for the device web UI above. With it, Windows' `127.0.0.1` is the distribution's, so DDA reads `rtsp://127.0.0.1:8554/webcam` and the stream does not leave the machine.
- **Loopback only.** MediaMTX listens on `127.0.0.1:8554` and accepts `127.0.0.1` and `::1` as clients. MediaMTX 1.23.0 turns its MoQ server on by default, on all interfaces; the configuration switches it off, with every other server MediaMTX has. With this configuration the process's only socket on the reference device was `127.0.0.1:8554`. Windows Firewall there holds two inbound Allow rules for `mediamtx.exe`, left from a first test that ran with MoQ still on. They have no effect while MediaMTX listens on `127.0.0.1` only. If `rtspAddress` is changed to another address, the network can reach the stream. On the machine itself the configuration asks for no user name and no password: any program there, on the Windows side or in the distribution, can read the stream, which switches the webcam on, and can publish to `webcam` in ffmpeg's place, because MediaMTX 1.23.0 by default lets a new publisher replace the current one (`overridePublisher`). This is what the configuration permits: a read from the Windows side and a second publisher were not tried, and in the checks every reader ran inside the distribution.
- **The camera in the portal.** On the device's page, **Cameras** → **Create camera source** ([user guide 15.6](docs/user-guide/15-devices.md#156-cameras-tab)): type **RTSP**, stream URL `rtsp://127.0.0.1:8554/webcam`, transport `tcp`. The reference device's camera kept the other defaults (latency 200 ms, decoder `auto`, maximum frame dimension 1920, stall timeout 10 s). In the workflow, use an **RTSP Camera** node, package the workflow for `arm64_nvidia`, and bind the node to that camera when you create the deployment. A workflow created on the device itself (a classic workflow) cannot use a stream camera: the device refuses it and answers that stream cameras are supported in deployed workflows, live preview and image capture.
- **How it behaves**, as measured on the reference device:
  - The camera opens when the first reader connects, with a first frame after about 2 seconds, and is released 10 seconds after the last reader has left. DDA connects for a connection test, a live preview, or a deployed workflow that uses the camera. After a connection test or a live preview DDA stays connected for about 30 seconds, so the webcam is then on for about 45 seconds.
  - A deployed workflow that uses the camera stays connected all the time, not only during a run, whether its runs are triggered or continuous. So while such a workflow is deployed, the webcam is on for as long as the bridge runs. To switch the webcam off, stop the bridge.
  - While the bridge is stopped, DDA keeps trying to connect: the camera's stream reads `reconnecting`, and a triggered run fails on the camera node after about 2 seconds (`stream camera ... delivered no frame newer than 2000 ms`). A continuous workflow waits (`waiting_for_stream`) and starts no run.
  - After a start of the bridge the webcam's stream was `streaming` again after 17 seconds at one start and after 41 at another: DDA waits up to 30 seconds between its attempts to connect. A continuous workflow on an RTMP stream of the same MediaMTX was `running` again after 33 seconds.
  - A triggered run on a 1920x1080 webcam frame, with the test detector, completed in 0.5 to 0.6 seconds.
- **Cost.** At 1920x1080 and 15 frames a second, `ffmpeg.exe` used 1.1 of the laptop's 20 logical processors while a reader was connected, and MediaMTX 5 % of one. At 30 frames a second ffmpeg used 2. ffmpeg does not run while no reader is connected. DDA decoded the stream on the GPU (`nvh264dec`).
- **The clock.** The reference device's workflow runs with this camera were made with the distribution's time service stopped or, on 2026-12-25, switched off. See "A step of the wall clock during a model call no longer restarts the backend, in a build with the fix" above.
- **Not tested:** USB passthrough of the camera into WSL (usbipd-win), WSL's default NAT networking, another camera or machine, another version or build of the two programs, and starting the bridge with Windows. The start script was run with `cmd.exe` from the distribution, not with a double-click on the desktop, and every stop ended the bridge's processes from the distribution: a stop by closing the window or with Ctrl+C was not tried.

## Deploy DDA Application to Edge Device

> **Video:** [Module 7: Deployments](https://youtu.be/FTYq8aql-CU) · **User guide:** [13. Deployments](docs/user-guide/13-deployments.md)

Every device needs the LocalServer variant that matches its **Target Architecture (DDA)** (see the table in [4.2 Start a Build](#42-start-a-build)) before models or workflows can run on it. All deployments are created and revised in the portal.

### Create the First Deployment

1. Go to **Deployments** → **Create Deployment**.
2. **Use Case**: select the UseCase the device is registered in. **Deployment Name** is optional; without one, the portal names the deployment `portal-deployment-<timestamp>`.
3. **Deployment Target**: keep **Specific Devices** and select the device in **Target Devices**. Select one device per deployment (see [One Deployment per Device](#one-deployment-per-device)). If the device's group already has a deployment, the device already runs it: revise the group deployment instead ([Thing Group Targets](#thing-group-targets)). The portal does not warn you when a device-level deployment overlaps a group deployment.
4. **Components**: the **Recommended** tab lists the LocalServer variant that matches the device's recorded architecture. Click **Add**. Add exactly one LocalServer variant: two variants on one device conflict. If the device has no recorded Target Architecture, Create Deployment cannot filter the JetPack variants, so set it first ([7.5 Verify the Device](#75-verify-the-device)).
5. Optional: under **Advanced Options**, set **Auto Rollback** (on by default) and **Component Update Timeout** (60 seconds by default).
6. Click **Create Deployment**. The deployment's detail page opens.
7. Verify on **Devices** → device → **Components**: `aws.edgeml.dda.LocalServer.<variant>` reaches Lifecycle State **Running**.

If the device already has a deployment, the form switches to **Update Deployment**. See [Revise a Deployment](#revise-a-deployment).

### One Deployment per Device

A Greengrass deployment targets one device or one thing group, and each target has one current deployment. A new deployment for the same target replaces the previous one instead of running alongside it. The portal treats the new deployment as a revision: it keeps the deployment name, titles the form **Update Deployment**, and shows the **Revising existing deployment** banner ("A device can only have one active deployment …"). The **Deployments** list shows each target's current deployment.

A deployment's component list is the complete list for its target. Greengrass removes components that are installed on the device but left out of the new deployment. For a device target, the portal lists them in a **Components will be removed** dialog before it submits; **Continue Deployment** goes ahead. So every deployment and revision must include LocalServer and every model, workflow, and plugin component the device should keep. The dialog does not list `aws.greengrass.SecureTunneling`, the Remote Access component, so enable Remote Access again if a deployment leaves it out.

There is one exception. A component you remove that a remaining component still requires stays installed as a dependency: model components depend on their LocalServer variant, and workflow components depend on their models. In that case the portal stops with **Deployment not submitted: de-selected component(s) will remain installed on the device**. Acknowledge the named component and submit again, or also remove the components that require it.

Other portal actions also revise a device's deployment. On a device that has its own deployment, enabling or disabling Remote Access ([Remote Device Access (SSH)](#remote-device-access-ssh)) revises that deployment: it adds or removes `aws.greengrass.SecureTunneling` and keeps the other components. Devices managed through a thing group behave differently ([Thing Group Targets](#thing-group-targets)).

### Revise a Deployment

1. Open the deployment (**Deployments** → deployment ID, or **Devices** → device → **Deployments** tab) and click **Revise Deployment**. On **Create Deployment**, selecting the same single device has the same effect, but only before you add any component: the form loads the current components only while none are selected, and the **Deployment Target** field is below **Components**. For a thing group, use **Revise Deployment** ([Thing Group Targets](#thing-group-targets)).
2. The form loads the target's current deployment: its name and its components. `aws.greengrass.Nucleus`, `aws.greengrass.LogManager`, and `aws.greengrass.ShadowManager` are not listed because the portal adds them again ([Deployment Options](#deployment-options)).
3. Change the list. You can **Add** components, **Remove** components, or update versions. A component with a newer version shows an **update available** badge; **Update to latest** (one component) or **Update all to latest** changes the version in place. This is how a new LocalServer build reaches a device.
4. Click **Update Deployment**, and confirm the **Components will be removed** dialog if it appears.
5. The portal creates a new deployment for the same target, which replaces the old one. With **Auto Rollback** on, a failed revision is rolled back automatically.

Revision needs exactly one selected device, or a thing group. With several devices selected, the portal does not load an existing deployment.

### Add Models or Workflows Later

To add models, workflows, or plugins to a device that already runs LocalServer, revise its deployment: open it, click **Revise Deployment**, add the components (the **Recommended** tab lists the model components for the device's architecture), and click **Update Deployment**. LocalServer and the other components stay because they are pre-loaded.

Some shortcuts open Create Deployment with components already selected: **Deploy Selected** on the **Components** page, **Deploy Component** on a component's page, **Deploy this workflow** after packaging a workflow, and **Clone Deployment**. These select only those components and do not load the device's current deployment. Add LocalServer and everything else the device should keep (the **Components will be removed** dialog shows what would be removed), or start from **Revise Deployment** instead. If the device has Remote Access enabled, a shortcut deployment that leaves out `aws.greengrass.SecureTunneling` removes it from the device, and the dialog does not list it. Enable Remote Access again on the device's **Remote Access** tab afterwards.

A packaged workflow is offered only to devices whose recorded architecture is among the architectures it was packaged for.

### Thing Group Targets

- **Deployment Target** → **Thing Group**, then enter the **Thing Group Name**, for example the device group chosen in Add Device. Every device in the group gets the group's components, and devices added to the group later receive the group's deployment too. The group has one current deployment of its own. To revise it, open the group deployment and click **Revise Deployment**, which sets the group name in one step and pre-loads the group's component list. What you submit replaces that list on every member. Group deployments get no **Components will be removed** dialog, so check the deployment name and component list before you submit any group deployment, including the first.
- A device that also has its own device-level deployment runs both deployments at once, and its components can conflict. When you target a group, the portal lists members that have their own deployment (**Devices in this group have individual deployments**) and asks you to confirm with **Deploy anyway**. It recommends cancelling those individual deployments first (**Cancel Deployment**, available while a deployment is `ACTIVE`). Greengrass cancels a deployment only for devices that have not received it yet, so a device that already applied its own deployment keeps those components.
- So use one approach per device, and decide before its first deployment: deploy to the device, or to its group, not both. Devices registered with Add Device are already members of their device group.
- Remote Access reads and writes only device-level deployments. On a device that gets its components from a group deployment, enabling Remote Access creates a separate device-level deployment that contains only `aws.greengrass.SecureTunneling`, and disabling it afterwards leaves the component installed.
- For a group, the portal cannot check member architectures. Keep one architecture per group and add the LocalServer variant for it.

### Deployment Options

- **Auto-included components**: when a deployment contains LocalServer or a model component, the portal adds `aws.greengrass.Nucleus` (pinned to the Nucleus version the device runs, when it can be read), `aws.greengrass.LogManager` (uploads logs to CloudWatch every 5 minutes), `aws.greengrass.ShadowManager` (syncs the camera registry, camera bindings, model status, and workflow tuning shadows with IoT Core), and `aws.edgeml.dda.InferenceUploader` when the UseCase enables it.
- **Advanced Options**: **Auto Rollback** sets the Greengrass failure handling to `ROLLBACK` (off: `DO_NOTHING`). **Component Update Timeout** sets `timeoutInSeconds` in the Greengrass component update policy.

### Monitoring Deployments

- **Deployments**: select the UseCase. The table shows **Deployment ID**, **Name**, **Target**, **Status**, **Latest**, and **Created**. You can filter by status: `ACTIVE`, `COMPLETED`, `FAILED`, `CANCELED`, or `INACTIVE`.
- Deployment detail: **Status**, **Target**, **Components**, and **Latest for Target**, with **Auto-refresh** (every 5 seconds) while the deployment is `ACTIVE`. The tabs are **Overview** (IDs, revision ID, and per-device failure details), **Device Status** (each device's status, such as `QUEUED`, `IN_PROGRESS`, `SUCCEEDED`, `FAILED`, `REJECTED`, `TIMED_OUT`, or `CANCELED`, with the reason), **Components**, **Deployment Policies**, and **AI Diagnostics**.
- Actions: **Revise Deployment**; **Clone Deployment**, which opens Create Deployment with the same components (except the `aws.greengrass.*` ones) and no target; and **Cancel Deployment** while the deployment is `ACTIVE`.
- On the device page, the **Components** tab lists the installed components with their lifecycle state, and the **Deployments** tab lists the device's effective deployments.

## Devices

> **Video:** [Module 8: Devices](https://youtu.be/r8nz33LQPoc) · **User guide:** [15. Devices](docs/user-guide/15-devices.md)

### Device Management (via Portal)

- **Devices** page shows all registered devices with status, platform, architecture, last seen
- Click a device for: Overview, Components, Deployments, Cameras, Logs, Results, AI Diagnostics, Remote Access
- Logs are sent to CloudWatch and viewable in the portal
- **Results** browses the inference-results captures uploaded from the device
- **AI Diagnostics** analyzes the device's logs with AI (**Analyze Logs with AI**) and lists detected issues

## Using the Portal

### Simplified Workflow

```
1. Labeling     → Create labeling job → Complete in Ground Truth UI
2. Transform    → Click "Transform Manifest" (auto-fills URIs)
3. Training     → Select job (shows ✓ Transformed) → Start training
4. Compilation  → Select target architecture (ARM64/x86)
5. Deployment   → Revise the device's deployment → Add the model (keep LocalServer) → Optional: Inference Uploader
```

### Data Management

> **User guide:** [3. Data Management](docs/user-guide/03-data-management.md)

- Upload and organize training images to S3
- Browse datasets with image counts
- Register pre-labeled datasets for quick testing

### Labeling

> **Video:** [Module 2: Labeling](https://youtu.be/pxSoAIOLp18) · **User guide:** [4. Labeling](docs/user-guide/04-labeling.md)

- Create Ground Truth labeling jobs (classification & segmentation)
- Status auto-syncs from SageMaker
- Supports pre-drawn masks for segmentation guidance

> **Important**: Labeling work is completed in the Ground Truth UI, not the DDA Portal.

### Manifest Transformation

> **User guide:** [4.5 Monitoring a job](docs/user-guide/04-labeling.md#45-monitoring-a-job)

Ground Truth creates manifests with job-specific attribute names. The portal auto-transforms them to DDA format during training job creation:

- `{job-name}` → `anomaly-label`
- `{job-name}-metadata` → `anomaly-label-metadata`
- `{job-name}-ref` → `anomaly-mask-ref` (segmentation)

### Training

> **Video:** [Module 9: Training Models](https://youtu.be/azKIaPPlhZM) · **User guide:** [6. Training](docs/user-guide/06-training.md), [7. Models](docs/user-guide/07-models.md)

- Select Ground Truth job or pre-labeled dataset
- Auto-detect and transform manifests
- Configure model type (Classification, Segmentation, Robust variants)
- Instance types: ml.g4dn.2xlarge (GPU), ml.p3.2xlarge (GPU), ml.m5.xlarge (CPU)
- Optional auto-compile after training

### Compilation

> **User guide:** [7. Models](docs/user-guide/07-models.md)

- Compile trained models for edge deployment
- Targets: x86_64 CPU, ARM64 CPU, Jetson (JetPack 5/6/7)
- Compiled models are packaged as Greengrass components

## ML Workflow

### Path A: Ground Truth Labeling (Recommended)

1. **Create Labeling Job** → Upload images, configure task type
2. **Complete Labeling** → Workers label in Ground Truth UI
3. **Create Training Job** → Transform manifest → Start training
4. **Compile Model** → Select target architecture
5. **Deploy to Device** → Via portal Deployments page

### Path B: Pre-Labeled Datasets (Quick Start)

1. **Register Dataset** → Data Management → Pre-Labeled Datasets
2. **Create Training Job** → Select dataset → Start training
3. **Compile Model** → Select target architecture
4. **Deploy to Device** → Via portal Deployments page

## Using ONNX Models

> **User guide:** [7.2 Smart Import](docs/user-guide/07-models.md#72-smart-import-recommended-for-your-own-models)

DDA supports **pluggable inference runtimes** so a model can run on the ONNX
Runtime engine (or native PyTorch) alongside the default SageMaker Neo / DLR
path — selected **per model**. This lets you bring your own ONNX model (e.g. a
YOLO object detector) and migrate off Neo/DLR one model at a time, with no
change to existing DLR models. See
[docs/multi-runtime-inference.md](docs/multi-runtime-inference.md) for the design.

### Runtime selection

Each model package's `manifest.json` declares which engine loads it via a
`runtime` field:

| `runtime` | Engine | Artifact |
|-----------|--------|----------|
| `dlr` (default when absent) | SageMaker Neo / DLR — full backward compatibility | Neo `compiled.*` + bundled `libdlr.so` |
| `onnx` | ONNX Runtime | `model.onnx` |
| `pytorch` | Native PyTorch (TorchScript) | `model.pt` |

GPU acceleration for ONNX (CUDA + TensorRT execution providers) is available on
**JetPack 5, 6, and 7**; the CPU images (x86_64, arm64 CPU) run ONNX on CPU. GPU requires a
LocalServer backend image built with the ONNX GPU runtime (see
[Build requirement for GPU](#build-requirement-for-gpu) below).

> **Note**: `dlr` (Neo-compiled) models are not supported on **JetPack 7** —
> migrate those models to `runtime: onnx`. See
> [JetPack 7 (JP7) Devices](#76-jetpack-7-jp7-devices).

### Object detection (YOLO)

ONNX object-detection models add a `task` field and a `detection` block. The
raw YOLO output tensor (e.g. `[1, 84, 8400]`) is decoded on-device (threshold →
class-wise NMS → boxes scaled to the source image). Detections are returned as
bounding boxes drawn onto the output overlay image plus a `detections` block in
the capture metadata.

```json
{
  "runtime": "onnx",
  "runtime_artifact": "model.onnx",
  "task": "object_detection",
  "detection": {
    "num_classes": 80,
    "score_threshold": 0.25,
    "iou_threshold": 0.45,
    "network_input": 640,
    "class_names": ["person", "bicycle", "..."]
  },
  "model_graph": {
    "model_graph_type": "single_stage_model_graph",
    "stages": [{
      "type": "yolo_object_detection",
      "threshold": 0.25,
      "image_width": 640,
      "image_height": 640,
      "image_range_scale": true,
      "normalize": false
    }]
  }
}
```

Classification/anomaly ONNX models omit `task` (they default to the anomaly
output contract) and use their normal stage type.

### Object detection (RF-DETR / DETR-family)

Object detection is **architecture-pluggable** via a `detection.layout`
selector, so DETR-family models work alongside YOLO. RF-DETR differs from YOLO
in output shape and decode:

| | YOLO (v5/v8) | RF-DETR (DETR-family) |
|---|---|---|
| ONNX outputs | 1 tensor `[1, 4+C, N]` | 2 tensors: boxes `[1, Q, 4]` + logits `[1, Q, C]` |
| Box encoding | xywh (center), network-pixel scale | cxcywh, normalized 0..1 |
| Scoring | max class score per anchor | per-query sigmoid (or softmax) |
| Filtering | score threshold + **NMS** | **NMS-free** top-k over query×class |

The on-device decoder (`rf_detr_object_detection`) identifies the boxes vs
logits tensors **by shape** (tolerating exporter output-order differences), does
sigmoid/softmax scoring, a flattened top-k, applies `score_threshold`, converts
cxcywh→xyxy, and scales normalized boxes back to the source image. It returns
the same detection result contract as YOLO, so overlay rendering and metadata
are unchanged.

The manifest below is what the Portal writes for a trained or imported RF-DETR
`small` (native 512) model with two classes. It is generated from the shared
manifest builder and checked against it by
`edge-cv-portal/backend/tests/test_docs_manifest_examples.py` (the comment
above it names the arguments); RF-DETR needs `normalize: true` (ImageNet
mean/std after 0..1 scaling) and `preserve_aspect: false` (square resize, no
letterbox), the geometry it trains with.

<!-- manifest: rf_detr small -->
```json
{
  "runtime": "onnx",
  "runtime_artifact": "model.onnx",
  "model_graph": {
    "model_graph_type": "single_stage_model_graph",
    "stages": [{
      "type": "rf_detr_object_detection",
      "input_shape": [1, 3, 512, 512],
      "output_shape": [1, 6, 8400],
      "image_width": 512,
      "image_height": 512,
      "image_range_scale": true,
      "normalize": true,
      "threshold": 0.5,
      "num_classes": 2
    }]
  },
  "input_shape": [1, 3, 512, 512],
  "preprocessing": {"resize": [512, 512], "channel_order": "RGB"},
  "task": "object_detection",
  "detection": {
    "layout": "rf_detr",
    "num_classes": 2,
    "score_threshold": 0.5,
    "network_input": 512,
    "preserve_aspect": false,
    "top_k": 300,
    "class_names": ["plate", "scratch"]
  }
}
```

Additional `detection` keys for RF-DETR: `layout: "rf_detr"`, `top_k` (default
300), `use_softmax` (default false → sigmoid), and `background_class` (optional
index to drop when using softmax). NMS-only keys (`iou_threshold`) are ignored.
`output_shape` is the builder's nominal value; the packager replaces it with
the exported graph's real shape (and adds `output_shapes` for the two RF-DETR
tensors). The device reads neither.

> Verified end to end on 2026-09-22 on a JetPack 7 Jetson AGX Thor devkit
> (LocalServer `arm64JP7`): a Portal-trained RF-DETR `small` `blue_plate`
> detector, packaged and deployed through the Portal, returned exactly three
> `blue_plate` boxes at 0.951 / 0.940 / 0.939 on every successful workflow
> run, within tens of pixels of the labeled ground truth in the original
> 2001×2352 frame (`docs/detection-training-gap.md`, "On-device verification
> (2026-09-22)").

### Instance segmentation (RF-DETR-Seg)

RF-DETR-Seg adds a mask head to RF-DETR: the ONNX export has three outputs —
`dets [1, Q, 4]`, `labels [1, Q, C+1]` and `masks [1, Q, R/4, R/4]` (mask
logits on a quarter-resolution grid) — and the device decoder
(`RfDetrSegPostProcessor`) upsamples each kept query's mask to the source
frame and thresholds it. Six sizes ship (nano 312, small 384, medium 432,
large 504, xlarge 624, 2xlarge 768 native resolution); all six are **Apache
2.0** in rfdetr 1.10.1, so unlike RF-DETR detection — whose XL / 2XL
checkpoints are PML-licensed and excluded — every RF-DETR-Seg size is
available for training and import (spec `rfdetr-seg-support`, owner decision
D4). Models come from the Portal's **Instance Segmentation** training
(an instance-segmentation labeling job's manifest), from a `.pth` checkpoint
converted on import, or from an RF-DETR-Seg ONNX graph through Smart Import.

Every Seg model is packaged in one of two **Output modes**, chosen when it is
trained or imported and changeable when it is packaged:

- **instance** — stage type `rf_detr_instance_segmentation`: the detection
  result contract with one mask per object. Each entry of the `detections`
  block carries `mask_rle` (the mask as run-length counts at source
  resolution), `mask_area` (pixels) and `class_index`; a `mask.png` composite
  and the overlay with filled masks are written beside the capture; the HMI
  draws the masks, the result history and the Portal's Results viewer show
  them, and the device's results export can write an instance-segmentation
  manifest (`manifest_format=instance`) for re-labeling or re-training.
- **semantic** — stage type `rf_detr_semantic_segmentation`: all instances
  merged into one class-coloured mask, exactly the record a segmentation
  (anomaly-mask) model produces, for workflows and consumers that expect that
  shape.

Both modes use the top-level `detection` block (`layout: "rf_detr"` plus
`mask_threshold`, `output_mode`, `output_names`) and a `pixel_level_classes`
list of `background` + the class names, from which the mask colours come.
Instance mode keeps `task: "object_detection"`; semantic mode omits `task`.
The two examples are a `small` two-class model in each mode, generated from
and checked against the shared builder like the RF-DETR example above:

<!-- manifest: rf_detr_seg instance small -->
```json
{
  "runtime": "onnx",
  "runtime_artifact": "model.onnx",
  "model_graph": {
    "model_graph_type": "single_stage_model_graph",
    "stages": [{
      "type": "rf_detr_instance_segmentation",
      "input_shape": [1, 3, 384, 384],
      "output_shape": [1, 6, 8400],
      "image_width": 384,
      "image_height": 384,
      "image_range_scale": true,
      "normalize": true,
      "threshold": 0.5,
      "num_classes": 2
    }],
    "pixel_level_classes": {
      "names": ["background", "plate", "scratch"],
      "normal_ids": [0]
    }
  },
  "input_shape": [1, 3, 384, 384],
  "preprocessing": {"resize": [384, 384], "channel_order": "RGB"},
  "task": "object_detection",
  "detection": {
    "layout": "rf_detr",
    "num_classes": 2,
    "score_threshold": 0.5,
    "network_input": 384,
    "preserve_aspect": false,
    "top_k": 100,
    "mask_threshold": 0.5,
    "output_mode": "instance",
    "output_names": ["dets", "labels", "masks"],
    "class_names": ["plate", "scratch"]
  }
}
```

<!-- manifest: rf_detr_seg semantic small -->
```json
{
  "runtime": "onnx",
  "runtime_artifact": "model.onnx",
  "model_graph": {
    "model_graph_type": "single_stage_model_graph",
    "stages": [{
      "type": "rf_detr_semantic_segmentation",
      "input_shape": [1, 3, 384, 384],
      "output_shape": [1, 6, 8400],
      "image_width": 384,
      "image_height": 384,
      "image_range_scale": true,
      "normalize": true,
      "threshold": 0.5,
      "num_classes": 2
    }],
    "pixel_level_classes": {
      "names": ["background", "plate", "scratch"],
      "normal_ids": [0]
    }
  },
  "input_shape": [1, 3, 384, 384],
  "preprocessing": {"resize": [384, 384], "channel_order": "RGB"},
  "detection": {
    "layout": "rf_detr",
    "num_classes": 2,
    "score_threshold": 0.5,
    "network_input": 384,
    "preserve_aspect": false,
    "top_k": 100,
    "mask_threshold": 0.5,
    "output_mode": "semantic",
    "output_names": ["dets", "labels", "masks"],
    "class_names": ["plate", "scratch"]
  }
}
```

`top_k` is the size's query count (nano / small 100, medium / large 200,
xlarge / 2xlarge 300); `mask_threshold` binarises each upsampled mask;
`output_names` records the graph order so a three-class model (whose `labels`
tensor is `[1, Q, 4]`, the same shape as `dets`) decodes unambiguously. The
full device contract — decode rules, the instance record, the 4 MiB
Detection_List ceiling, the composite mask, the DB column, the run preview,
the export and the feature floor — is
[`docs/multi-runtime-inference.md` §24](docs/multi-runtime-inference.md#24-rf-detr-seg-instance-and-semantic-modes).
RF-DETR-Seg needs a LocalServer at or above the per-architecture Seg feature
floor; the Portal refuses to package or deploy a Seg workflow for an
architecture without one.

### Import via the portal (Smart Import)

1. Put your `model.onnx` in the UseCase account S3 — or use the **ONNX** compile
   target (Compilation page) to export a trained model to `model.onnx`.
2. Portal → **Smart Import (BYOM)**:
   - **Model Type**: Object Detection, **Instance Segmentation (RF-DETR-Seg)**
     or Classification
   - **Runtime / export format**: **ONNX Runtime**
   - **Detection architecture** (object detection only): **YOLO** or **RF-DETR**
   - Input image size (e.g. `640`; a Seg graph only at its size's native
     resolution), number of classes, class names (required for Instance
     Segmentation), and for Instance Segmentation the **Mask threshold** and
     **Output** (instance | semantic overlay)
   - **Convert & Import** — this writes a device-correct manifest
     (`runtime: onnx`, and for detection the `task`/`detection` fields including
     `layout`) and packages `model.onnx`.
3. Compile targets / publish as usual, then revise the device's deployment to
   add the model component ([Add Models or Workflows Later](#add-models-or-workflows-later)).

### Build requirement for GPU

On JetPack 5, 6, and 7, GPU (CUDA/TensorRT) needs a LocalServer image with the
GPU ONNX Runtime, which is compiled from source. Build Fleet builds of the JP5,
JP6, and JP7 targets always include it
([Step 4](#step-4-build-the-dda-localserver-component-build-fleet)).

Build Fleet does not offer a CPU-only ONNX Runtime image for the JetPack
targets; the manual build below is the path for that variant, and it publishes
the next version of the same LocalServer component
([4.4](#44-use-the-published-component)):

```bash
ONNXRUNTIME_GPU=0 ./gdk-component-build-and-publish.sh aarch64 6   # JP6; use 5 or 7 for JP5 or JP7
```

`build-custom.sh` defaults `ONNXRUNTIME_GPU=1` for JP5/JP6/JP7 (the source build adds
~1–2 h and is memory-heavy). For a fast CPU-only image, set `ONNXRUNTIME_GPU=0`.
The CPU images (x86_64, arm64 CPU) are CPU-only regardless. The engine auto-selects TensorRT → CUDA → CPU
providers at load, so the same package runs on either a GPU or CPU image.

The script publishes the next patch version of the component (the latest registered version + 1); `COMPONENT_VERSION_OVERRIDE=<N.N.N>` on the publish run (`SKIP_BUILD=1`) publishes at exactly that version instead, on the ECR + S3 publish path that every LocalServer takes (its artifacts exceed 2 GB) and the only path that honours the variable, which is the way to lift an account's component lineage above a feature floor that is a fixed literal, while a per-deployment floor (Layout Check, RF-DETR-Seg and Nibbler Inference, [13.4](docs/user-guide/13-deployments.md#134-revise-a-deployment)) is set to the published version instead; the script does not validate the value, so check that it is `N.N.N`, above the latest registered version and not yet published.

## Using LLMs (vLLM)

> **User guide:** [7.3 Manual import and LLM registration](docs/user-guide/07-models.md#73-manual-import-and-llm-registration)

DDA can serve **large language models** on-device alongside the vision stack
using a companion [vLLM](https://github.com/vllm-project/vllm) runtime. LLMs
are registered from a **Hugging Face model ID** (no labeling, training, or
compilation), packaged and published as a Greengrass model component, and
served through device text-generation APIs and the `llm_inference` workflow
node.

A workflow can also call a [Nibbler](https://github.com/HelgeMagnusKeck/Nibbler-App) server
that already runs on the device or on the local network, with the **Nibbler
Inference** node (`nibbler_inference`). That node needs no vLLM runtime and no
model component, and DDA does not install or load Nibbler; see
[Nibbler Inference: server address and API key](docs/user-guide/08-workflows.md#nibbler-inference-server-address-and-api-key).

**Hardware requirement**: vLLM runs on **JetPack 6 and JetPack 7 devices**
(`arm64_jp6`, e.g. AGX Orin; `arm64_jp7`, e.g. Jetson Thor). The JP6
LocalServer image installs `vllm==0.9.3+cu126` from the Jetson AI Lab index
**by default**; the JP7 image builds vLLM **`v0.11.2` from source by
default** (`install_vllm_gpu.sh`, Thor `sm_110`, against
`torch==2.9.0+cu130`) since no prebuilt Thor/cu130 wheel exists — see
[JetPack 7 (JP7) Devices](#76-jetpack-7-jp7-devices).
The deployment architecture gate rejects vLLM components targeted at JP5 or
CPU-only devices. The full stage-by-stage validation procedure lives in
[test/on-hardware/jp6_vllm_validation.md](test/on-hardware/jp6_vllm_validation.md).

**Greengrass network proxy**: on a device whose Greengrass nucleus is
configured with a network proxy (`networkProxy`), a vLLM model component needs
`127.0.0.1` in `networkProxy.noProxyAddresses` unless the device's LocalServer
has the `vllm_model_prep.py` that sends its requests without the proxy
settings;
[docs/multi-runtime-inference.md §23.5](docs/multi-runtime-inference.md#235-greengrass-network-proxy-the-model-component-needs-127001-exempted)
says how to tell on a device and what happens without the entry.

### Build requirement

Build Fleet's JP6 and JP7 builds include vLLM; there is nothing extra to enable
([Step 4](#step-4-build-the-dda-localserver-component-build-fleet)).

The JP7 build compiles vLLM from source (no prebuilt Thor/cu130 wheel exists).
If JP7 builds fail on the runtime limit, see
[JetPack 7 (JP7) Builds](#45-jetpack-7-jp7-builds).

Build Fleet does not offer a vLLM-free image, so that variant needs a manual
Docker build of the LocalServer backend image.
To build an explicitly vLLM-free JP6 or JP7 image, pass
`--build-arg VLLM_ENABLE=0`; the image then carries no vLLM install (on JP7
the torch/vLLM layers are skipped entirely), the app's capability probe runs
the pre-feature (vision-only) startup sequence, and the text-generation
routes are absent.

### Example: install the smoke-test model (`facebook/opt-125m`)

`facebook/opt-125m` is a tiny (~250 MB) model that exercises the full
register → publish → deploy → generate pipeline in minutes. Output quality is
poor — it's a plumbing smoke test, not a usable assistant.

1. **Register** — Portal → **Models** page → **Register LLM**:
   - **Model Name**: `opt125m-smoke`, **Model Version**: `1.0`
   - **Model Source**: Hugging Face model ID `facebook/opt-125m`
   - **Engine settings**: `gpu_memory_utilization` = `0.3`,
     `max_model_len` = `2048` (leave `dtype=auto`, `tensor_parallel_size=1`,
     `enforce_eager` at their defaults)
   - The model appears in the list with the **`LLM (vLLM)`** badge and is
     immediately publish-eligible.

   Alternatively, seed it from the CLI (also registers the larger
   `Qwen/Qwen2.5-7B-Instruct` validation model; idempotent):

   ```bash
   ./test/on-hardware/register_vllm_models.py \
     --portal-api "$PORTAL_API" --token "$TOKEN" --usecase-id "$USECASE_ID"
   ```

2. **Package + publish** — using the `training_id` returned at registration:

   ```bash
   curl -s -X POST "$PORTAL_API/api/v1/training/$TRAINING_ID/package" \
     -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"auto_triggered": true}'
   ```

   This packages for the `jetson-xavier-jp6` target and publishes the
   Greengrass component `model-vllm-opt125m-smoke` version `1.0.0`.

3. **Deploy** — Portal → **Deployments**: revise the JP6 device's deployment to
   add the `model-vllm-opt125m-smoke` component (see
   [Add Models or Workflows Later](#add-models-or-workflows-later)). The device downloads the weights
   from Hugging Face (internet access required) and loads the model without
   restarting LocalServer.

4. **Verify** — wait for READY, then generate:

   ```bash
   # serving state: "loading" then "ready"
   curl -s http://<device>:5000/text-generation/models

   # non-streaming generation
   curl -s -X POST "http://<device>:5000/text-generation/opt125m-smoke/generate" \
     -H "Content-Type: application/json" \
     -d '{"prompt": "The three primary colors are", "max_tokens": 64}'

   # token-by-token SSE streaming
   curl -sN -X POST "http://<device>:5000/text-generation/opt125m-smoke/generate-stream" \
     -H "Content-Type: application/json" \
     -d '{"prompt": "Count from one to ten:", "max_tokens": 64}'
   ```

The low `gpu_memory_utilization=0.3` leaves GPU headroom so vision models keep
serving alongside the LLM. For a realistic workload on a 64 GB Orin, use
`Qwen/Qwen2.5-7B-Instruct` with `gpu_memory_utilization=0.55` and
`max_model_len=8192`. If loading fails with CUDA OOM, lower
`gpu_memory_utilization` and/or `max_model_len`. Full triage tables per stage:
[test/on-hardware/jp6_vllm_validation.md](test/on-hardware/jp6_vllm_validation.md).

### LLMs and LocalServer restarts

Greengrass restarts every model component whenever the LocalServer component
restarts or is updated. An LLM is loaded once in that case: the backend waits
30 seconds after its start before it reloads staged LLMs, so that the LLM's own
component stops and starts it first. The mechanism is described in
[docs/multi-runtime-inference.md §23.4](docs/multi-runtime-inference.md#234-localserver-restarts-the-model-components-lifecycle-goes-first).

**Not fixed on JetPack 6.** When the LLM's own model component is restarted or
updated while LocalServer keeps running, the LLM ends `FAILED` with a reason
that starts with `preflight-refused:`, on a device that cannot hold the model
twice. Its component still reads RUNNING and the deployment COMPLETED;
`GET /text-generation/models` and the device's **Deployed models** page show
the state. On JetPack 6 the engine runs inside the backend process, which does
not give the engine's memory back when the model is unloaded. On JetPack 7 the
engine runs in a process of its own that exits at the unload. The same `FAILED`
state follows when LocalServer restarts on a build without the 30-second wait,
or is updated to one.

- **Tell the builds apart.** A backend with the wait logs this line when it
  starts (`docker logs <backend-container-name> 2>&1 | grep "vLLM reconciler"`):
  `vLLM reconciler: waiting 30 seconds for the model components' Shutdown and Startup before the staged-model scan`.
- **Workaround for a build without the wait.** Remove the LLM's component from
  the deployment, update or restart LocalServer, then add the component back
  ([Add Models or Workflows Later](#add-models-or-workflows-later)).
- **Recovery.** Restart the backend container:

  ```bash
  docker ps | grep backend
  docker restart <backend-container-name>
  ```

  The LLM then loads by itself. On a build with the wait, that load starts
  30 seconds after the backend starts. Do not restart the LLM's component to
  recover: with the LLM loaded, that restart is the case above that is not
  fixed.

  The container restart interrupts running workflows and unloads the vision
  models. The new backend does not load them when it starts. Each one reads
  `UNKNOWN`, which means not loaded, in `GET /feature-configurations` and on
  the **Deployed models** page until its load is requested:

  - **A workflow run that uses the model requests it,** and waits for the
    model to be READY before its pipeline starts. A continuous workflow that
    is running requests the load of its model itself, two minutes after the
    backend starts at the earliest. The exception is a workflow defined in
    the device's web UI with a digital input as its trigger: its run
    requests the load and does not wait for it. By the code that run fails,
    so for such a workflow, request the load with the start route and wait
    for READY before the next trigger.
  - **A call to the device API's start route requests it,** one model per
    call. The **Deployed models** page has no action for this. On a device
    with local login and no token authentication the call needs a bearer
    token (`-H "Authorization: Bearer <token>"`), and answers 401 without
    one. The API is plaintext there, but a call made on the device, against
    `http://localhost:5000`, keeps the token off the network. On a device
    with token authentication the device API listens on port 5443 with TLS
    and not on port 5000, so the call goes to `https://<device>:5443` and
    needs the token there. That listener serves the device's own
    certificate, which no public authority issued
    ([Connect to the device](docs/edge-mcp-server.md#connect-to-the-device)).
    A `curl` that does not trust that certificate stops before it sends the
    request, and `-s` hides its error. With `-k` it does not check the
    certificate, and the token goes to whichever host answers at that
    address. The model name is the ID that the **Deployed models** page
    shows:

    ```bash
    curl -s http://<device>:5000/feature-configurations/models/<model-name>/start
    ```

  What devices were seen to do, and what is not verified:

  - The wait was checked on a JetPack 6 device with three vision models and
    a 7B LLM. After a container restart there, the vision models read
    `UNKNOWN` for as long as they were watched, about 26 minutes at the
    longest, on builds with and without the wait. In that time no workflow
    run was started and the start route was not called, and the device's
    continuous workflow was paused. The vision models were READY again after
    the next LocalServer restart, which restarts every model component. Both
    times that restart was a deployment that changed LocalServer's version.
    That device had neither local login nor token authentication. With
    either, a LocalServer restart loads the vision models only on a
    LocalServer with the model-control listener
    ([Model Loading with Local Login or Token Authentication](#model-loading-with-local-login-or-token-authentication)).
  - A run's load request was seen on a JetPack 7 device, and the start route
    on a JetPack 6 device with no LLM deployed.
  - A continuous workflow's own request was seen after a backend restart on
    a JetPack 5 device on 2026-09-30, with the backend patched in place. On
    a JetPack 7 device and an amd64 device on 2026-10-02, continuous
    workflows waited for their model after a backend restart and resumed
    about 130 s after it. No JetPack 6 device is on record with either.
  - The digital-input run that does not wait, and its failure, are known
    from the code only.
  - **Not verified:** a run's load request, a continuous workflow's own
    request and the start route on a JetPack 6 device with an LLM loaded,
    which is the state this recovery leaves.
  - **Not verified,** because the check of the wait tried neither:
    requesting the LLM's load again, and restarting the LLM's component,
    while the LLM is `FAILED`.

  On a build without the wait, a LocalServer restart ends with the LLM
  `FAILED` again, so do not use one there to reload the vision models. On a
  device with local login or token authentication, a LocalServer restart
  reloads them only on a LocalServer with the model-control listener
  ([Model Loading with Local Login or Token Authentication](#model-loading-with-local-login-or-token-authentication)).
  The code paths and each observation are in
  [docs/multi-runtime-inference.md §23.4](docs/multi-runtime-inference.md#234-localserver-restarts-the-model-components-lifecycle-goes-first).

## Remote Device Access (SSH)

> **User guide:** [15.8 Remote Access and Debug](docs/user-guide/15-devices.md#158-remote-access-and-debug)

You can open an SSH session to an edge device from the portal (Device page →
**Remote Access** tab) using **AWS IoT Secure Tunneling** — no inbound ports,
public IP, or VPN required.

### How it works

1. **Enable** on the Remote Access tab adds the AWS-managed
   `aws.greengrass.SecureTunneling` component to the device's own
   device-level deployment and keeps its other components. On a device that
   gets its components from a thing group deployment, it creates a separate
   device-level deployment that holds only SecureTunneling (see
   [Thing Group Targets](#thing-group-targets)). Set the **SSH login user**
   (`ubuntu` on EC2, `ggc_user` for the Greengrass default, or your device
   user).
2. **Open SSH session** creates a short-lived tunnel and returns a **source
   access token**.
3. Locally, run the AWS IoT local proxy with that token and SSH to `localhost`:
   ```bash
   export AWSIOT_TUNNEL_ACCESS_TOKEN=<token>
   localproxy -r <region> -s 5555
   ssh -p 5555 <ssh-user>@localhost
   ```

Full steps (incl. local-proxy install and on-device log inspection) are in
[docs/connect-to-device.md](docs/connect-to-device.md).

### Security model (important)

Secure Tunneling reaches the device over an **outbound** WebSocket to AWS IoT —
there is **no inbound port** on the device. Because nothing listens for inbound
connections, **a security group / IP allowlist does not apply** and would give a
false sense of control. Access is instead gated by:

- **IAM** — only principals allowed to call `iotsecuretunneling:OpenTunnel`
  (the portal's Devices Lambda role, exercised by authenticated portal users)
  can open a tunnel.
- **Short-lived tunnel tokens** — each session token expires automatically
  (default 60 minutes).
- The device must have an SSH server and a valid login user; disable the
  component when not in use.

> IP-based allowlisting (a security group) only applies if a device is an EC2
> instance you SSH to **directly** by IP — a different path than Secure
> Tunneling. A future portal enhancement (see
> [docs/device-web-connect-spec.md](docs/device-web-connect-spec.md)) may add a
> browser terminal.

## Optional Datasets (Before Model Training)

Pre-labeled datasets let you train models without creating labeling jobs. Register them in **Data Management** → **Pre-Labeled Datasets**.

For detailed instructions on Cookie and Alien sample datasets, see [datasets/README.md](./datasets/README.md).

## Inference Results Upload (Optional)

The **Inference Uploader** component enables edge devices to automatically upload inference results to S3.

- Published once to the portal account with `./build-inference-uploader.sh`. This is a manual step: neither the portal deploy nor Build Fleet builds the component. The portal then shares it with UseCase accounts along with LocalServer.
- Enable it per UseCase (`enable_inference_uploader`, see [edge-cv-portal/INFERENCE_UPLOADER_CONFIG.md](edge-cv-portal/INFERENCE_UPLOADER_CONFIG.md)). The portal then adds it to deployments that contain LocalServer or a model.
- Configurable upload interval (10s to daily)
- Results organized as: `s3://bucket/{usecase-id}/{device-id}/{model-id}/YYYY/MM/DD/`

See [INFERENCE_UPLOADER_SETUP.md](INFERENCE_UPLOADER_SETUP.md) for detailed configuration.

## Edge Device Management

> **Video:** [Module 12: Edge Software](https://youtu.be/pInKqoADn2c) · **User guide:** [22. Device web UI](docs/user-guide/22-device-web-ui.md), [23. Quality Station HMI](docs/user-guide/23-station-hmi.md)

Devices are provisioned from the portal with **Add Device** (see [Step 7](#step-7-set-up-edge-devices-add-device)). The commands below inspect and troubleshoot a provisioned device and need a shell on it: a local console, SSH, or [Remote Device Access](#remote-device-access-ssh). A device set up with Add Device has no AWS CLI credentials configured, so run the `aws` commands from a workstation with credentials for the UseCase account.

### Directory Structure on Device

```
/aws_dda/
├── greengrass/v2/              # Greengrass installation
│   ├── config/
│   ├── logs/
│   └── packages/
├── dda_triton/
│   └── triton_model_repo/      # NVIDIA Triton model repository (compiled models)
├── image-capture/              # Captured images from camera
├── inference-results/          # Inference results
├── em_agent/                   # Edge Manager Agent
└── check-cloudwatch-logging.sh # Diagnostics script
```

### Common Device Operations

```bash
# Check Greengrass status
sudo systemctl status greengrass

# Restart Greengrass
sudo systemctl restart greengrass

# View Greengrass logs
tail -f /aws_dda/greengrass/v2/logs/aws.greengrass.Nucleus.log

# View LocalServer logs
tail -f /aws_dda/greengrass/v2/logs/aws.edgeml.dda.LocalServer.log

# Check deployments
aws greengrassv2 list-effective-deployments \
  --core-device-thing-name your-device-name \
  --region us-east-1
```

### Testing Inference (Without Camera - Folder Mode)

Copy test images to the device and run inference directly:

```bash
# Copy images to device
scp -i "device-key.pem" -r ./test-images/* ubuntu@device-ip:/aws_dda/image-capture/<folder-name>

# Test classification
curl -X POST http://localhost:5000/api/v1/inference \
  -F "image=@/aws_dda/image-capture/test-image.jpg" \
  -F "model_name=model-cookie-class"

# Test segmentation
curl -X POST http://localhost:5000/api/v1/inference \
  -F "image=@/aws_dda/image-capture/test-image.jpg" \
  -F "model_name=model-cookie-segmentation"
```

**Batch test all images:**

```bash
for image in /aws_dda/image-capture/*.jpg; do
  echo "Testing: $(basename $image)"
  curl -s -X POST http://localhost:5000/api/v1/inference \
    -F "image=@$image" \
    -F "model_name=model-cookie-class" | python3 -m json.tool
done
```

### Device Health Monitoring

```bash
# Check disk space
df -h /aws_dda/

# Check memory
free -h

# CloudWatch diagnostics
/aws_dda/check-cloudwatch-logging.sh us-east-1

# Search logs for errors
grep -i "error\|failed\|exception" /aws_dda/greengrass/v2/logs/*.log
```

Connectivity shows as the device **Status** on **Devices** ([7.5](#75-verify-the-device)).

## Troubleshooting

### Portal Deployment Issues

**`deploy-portal.sh` stops with `Deployment failed at step: <name>`**: the failed step's full output is in the log file the command printed (`edge-cv-portal/deploy-portal-<UTC-timestamp>.log`). Nothing is rolled back; fix the cause and re-run the same `./deploy-portal.sh` command — it re-runs every step, and the steps that already succeeded are safe to repeat.

**CDK Bootstrap Error** (`SSM parameter /cdk-bootstrap/hnb659fds/version not found`) — the account/region is not bootstrapped. Have an administrator run `edge-cv-portal/iam/setup-account.sh` (it bootstraps with the DDA execution policies), or run `./deploy-portal.sh --allow-admin-bootstrap`. For a plain bootstrap by hand, which gives the execution role `AdministratorAccess`, run it from `edge-cv-portal/`, which has no `cdk.json`:
```bash
cd edge-cv-portal
cdk bootstrap aws://YOUR_ACCOUNT_ID/YOUR_REGION
```
From `edge-cv-portal/infrastructure/` the CLI synthesizes the portal app before it bootstraps, which fails until `npm ci` has run there and the trusted UseCase account list is set.

**`ComputeStack requires a non-empty trustedUseCaseAccountIds list`** (from `deploy-auth.sh`, `deploy-infrastructure.sh` or a `cdk` command you run in `infrastructure/`): no trusted UseCase account list is set. Run `./deploy-portal.sh single-account`, which creates the SSM parameter on a first deploy, or set the list first: `aws ssm put-parameter --name /dda-portal/trusted-usecase-account-ids --type String --value <ACCOUNT_ID> --region <REGION>` (comma-separated for several accounts), or, for one run only, `export TRUSTED_USECASE_ACCOUNT_IDS=<ACCOUNT_ID>`. See [Trusted UseCase accounts](#12-deploy-the-portal-with-one-command).

**`exec /bin/sh: exec format error`** while `cdk deploy` builds a container image: the Docker daemon is not x86_64 and has no emulator for `linux/amd64`. See [Docker](#docker), "On an arm64 host". `deploy-portal.sh` checks this before it changes anything.

**The frontend build fails with `ERR_REQUIRE_ESM`** (`require() of ES Module .../std-env/dist/index.mjs`): Node.js is older than the build needs, see [Prerequisites](#prerequisites). `deploy-portal.sh` checks the version before it changes anything; `deploy-frontend.sh` run on its own does not. The stacks are deployed by then, so install a newer Node.js and run `./deploy-frontend.sh`.

**CloudWatch Logs Error** (`CloudWatch Logs role ARN must be set`):
Follow the API Gateway CloudWatch setup in Step 1.1.

**Frontend Not Accessible** (S3 "NoSuchKey" errors):
```bash
./deploy-frontend.sh  # Re-deploy frontend
```

### Edge Device Issues

**Device Provisioning Fails** (`DDAPortalComponentAccessPolicy does not exist`):
Create a UseCase in the portal first — it provisions this policy.

**Greengrass Won't Start:**
```bash
tail -f /aws_dda/greengrass/v2/logs/aws.greengrass.Nucleus.log
sudo systemctl restart greengrass
```

**S3 Access Denied** (`S3_HEAD_OBJECT_ACCESS_DENIED`):
Verify device role has `DDAPortalComponentAccessPolicy` attached:
```bash
aws iam list-attached-role-policies --role-name GreengrassV2TokenExchangeRole
```

**Deployment Fails — Can't Pull Docker Image from ECR** (`GET_ECR_CREDENTIAL_ERROR` / `Failed to get auth token for docker login`):

```
EcrException: User: .../GreengrassV2TokenExchangeRole is not authorized to perform:
  ecr:GetAuthorizationToken on resource: * because no identity-based policy allows the action
```

Docker-based components (e.g. `aws.edgeml.dda.LocalServer`) pull their image from
ECR, so the device token-exchange role needs ECR permissions. These are included
in the latest `DDAPortalComponentAccessPolicy` (and re-applied as the
`ECRComponentAccess` inline policy by `setup_station.sh`). If you provisioned the
device before this was added:

```bash
# Multi-account: refresh the managed policy by redeploying the UseCase Account
# stack, which owns DDAPortalComponentAccessPolicy. Run in the UseCase Account,
# in the region the UseCase stack was deployed to, with the same Portal Account
# ID and External ID as before (see below).
cd edge-cv-portal
./deploy-portal.sh usecase --region <region>

# Single-account (or to fix one device role directly): add the permissions to the device role:
aws iam put-role-policy --role-name GreengrassV2TokenExchangeRole \
  --policy-name ECRComponentAccess \
  --policy-document '{
    "Version": "2012-10-17",
    "Statement": [
      { "Sid": "AllowEcrAuthToken", "Effect": "Allow",
        "Action": ["ecr:GetAuthorizationToken"], "Resource": "*" },
      { "Sid": "AllowEcrImagePull", "Effect": "Allow",
        "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"],
        "Resource": "arn:aws:ecr:*:<ACCOUNT_ID>:repository/dda/*" }
    ]
  }'
```
`ecr:GetAuthorizationToken` does not support resource scoping and must use `"*"`.
No device restart is needed — the role change takes effect on the next deployment: revise the device's deployment ([Revise a Deployment](#revise-a-deployment)) and click **Update Deployment**.

`./deploy-portal.sh usecase` redeploys the whole `DDAPortalUseCaseAccountStack`. The Portal Account ID and External ID you enter go into the `DDAPortalAccessRole` trust policy, so reuse the values from the first run (both are in `edge-cv-portal/usecase-account-*-config.txt`; answer `Y` when the script offers to reuse its External ID). A different value, including the new External ID a blank answer generates, locks the portal out of the account. A single-account setup has no script that updates an existing `DDAPortalComponentAccessPolicy` (`deploy-account-role.sh` leaves it as is), so use `put-role-policy` there.

Pass the region the UseCase stack was deployed to with `--region <region>`: the config file does not record it, and without the flag the command uses `AWS_REGION` / `AWS_DEFAULT_REGION`, else your CLI default region. To find that region (read-only, in the UseCase Account; it needs no default region):

```bash
for r in $(aws ec2 describe-regions --region us-east-1 --query 'Regions[].RegionName' --output text); do
  aws cloudformation describe-stacks --stack-name DDAPortalUseCaseAccountStack --region "$r" \
    --query 'Stacks[0].StackName' --output text >/dev/null 2>&1 && echo "$r"
done
```

Without the config file, read both values from the role's trust policy in the UseCase Account, then pass them explicitly (never leave the External ID blank, which generates a new one):

```bash
aws iam get-role --role-name DDAPortalAccessRole --query 'Role.AssumeRolePolicyDocument'
# Principal.AWS                          -> arn:aws:iam::<Portal Account ID>:root
# Condition.StringEquals."sts:ExternalId" -> the External ID
./deploy-portal.sh usecase --region <region> --non-interactive \
    --portal-account-id <Portal Account ID> --external-id <External ID>
```

**Deployment Fails** (`COMPONENT_VERSION_REQUIREMENTS_NOT_MET`):
- Verify component exists in your account
- Check architecture matches (arm64 vs x86_64)

**Deployment Fails — Component Store Full** (`DISK_SPACE_CRITICAL` / `SizeLimitException`):

```
SizeLimitException: Component store size limit reached:
  12545441763 bytes existing, 3561542 bytes needed, 10000000000 bytes maximum allowed total
```

The Greengrass component store has hit its size cap (default 10 GB). This is
almost always caused by **old LocalServer versions piling up** — pre-ECR builds
embedded the full multi-GB Docker image tar in the artifact zip, and Greengrass
keeps an archived (`packages/artifacts/`) and unarchived
(`packages/artifacts-unarchived/`) copy of every version. A couple of those fill
the store. (The new deployment "bytes needed" is often tiny — e.g. ~3.5 MB for an
ECR-based component — which itself tells you the store is full of stale data.)

1. Find which versions are on disk and which one is currently deployed:
```bash
sudo du -sh /aws_dda/greengrass/v2/packages/artifacts/aws.edgeml.dda.LocalServer.*/* | sort -h
sudo du -sh /aws_dda/greengrass/v2/packages/artifacts-unarchived/aws.edgeml.dda.LocalServer.*/* | sort -h
# Currently-running version:
grep -i "Resolved component" /aws_dda/greengrass/v2/logs/greengrass.log | tail -3
```

2. Remove the OLD version directories from both `artifacts/` and
   `artifacts-unarchived/`. **Never delete the version that is currently
   deployed/running** (replace `<OLD_VERSION>` accordingly):
```bash
sudo systemctl stop greengrass
sudo rm -rf /aws_dda/greengrass/v2/packages/artifacts/aws.edgeml.dda.LocalServer.arm64/<OLD_VERSION>
sudo rm -rf /aws_dda/greengrass/v2/packages/artifacts-unarchived/aws.edgeml.dda.LocalServer.arm64/<OLD_VERSION>
sudo systemctl start greengrass
```
   Then revise the device's deployment and click **Update Deployment** ([Revise a Deployment](#revise-a-deployment)).

   Alternatively, raise the store cap via the nucleus configuration (then let
   Greengrass garbage-collect unreferenced versions):
```json
"aws.greengrass.Nucleus": {
  "configurationUpdate": { "merge": "{\"componentStoreMaxSizeBytes\":\"30000000000\"}" }
}
```

3. **Prevent recurrence:** publish the LocalServer component through the ECR/S3
   path so artifacts stay small (a few MB instead of multiple GB). Build Fleet
   builds do this automatically when the packaged artifact exceeds 2 GB. Build
   the device's variant with Build Fleet
   ([Step 4](#step-4-build-the-dda-localserver-component-build-fleet)) and move
   the device to the new version: revise its deployment and click
   **Update to latest** on the LocalServer row
   ([4.4 Use the Published Component](#44-use-the-published-component)). Build
   Fleet does not build the generic ARM64 variant; for it, the manual path is
   `./gdk-component-build-and-publish.sh aarch64 cpu`, which applies the same
   2 GB rule. ECR-based components also require the
   device token-exchange role to have `ecr:GetAuthorizationToken`,
   `ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer`, and `s3:GetObject` in the
   device's region.

**Inference Endpoint Not Responding:**
```bash
ps aux | grep LocalServer
tail -f /aws_dda/greengrass/v2/logs/aws.edgeml.dda.LocalServer.log
netstat -tlnp | grep 5000
```

**Docker Permission Errors:**
```bash
sudo usermod -aG docker ggc_user
sudo systemctl restart greengrass
```

**Frontend Not Accessible on Device** (port 3000):
```bash
docker ps | grep frontend
# Use SSH tunnel: ssh -i "key.pem" -L 3000:localhost:3000 ubuntu@device-ip
```

**GStreamer Pipeline Issues:**
```bash
export GST_DEBUG=3
v4l2-ctl --list-devices
gst-launch-1.0 v4l2src device=/dev/video0 ! autovideosink
```

### Model Loading (Triton Server)

The DDA backend packages the **NVIDIA Triton Inference Server** at
`/opt/tritonserver`. Compiled models are placed in the Triton model repository at
`/aws_dda/dda_triton/triton_model_repo/`. Before deploying a model (or when
debugging a pipeline crash), verify the model loads cleanly in Triton.

```bash
# Test Triton server directly to verify model loading.
cd /opt/tritonserver/bin
./tritonserver --model-repository /aws_dda/dda_triton/triton_model_repo/

# Expected output should show models in READY status:
# +-------------------------------------------+---------+--------+
# | Model                                     | Version | Status |
# +-------------------------------------------+---------+--------+
# | base_model-bd-dda-classification-arm64    | 1       | READY  |
# | marshal_model-bd-dda-classification-arm64 | 1       | READY  |
# | model-bd-dda-classification-arm64         | 1       | READY  |
# +-------------------------------------------+---------+--------+
```

If a model shows `UNAVAILABLE` instead of `READY`, fix the underlying model
error (often a Python syntax error in the model's `model.py`) before deploying
or running the pipeline — a model that fails to load in Triton will crash the
GStreamer inference pipeline (commonly with a `SIGSEGV`).

### Model Loading with Local Login or Token Authentication

**A LocalServer with the model-control listener loads the vision models
when their components start, with any sign-in setting.** A vision model
component's Startup and Shutdown run on the device, outside the backend's
container, and ask the backend to load and to unload the component's model.
Such a LocalServer serves those requests on its model-control listener at
`127.0.0.1:8903`, a loopback address that only the device itself reaches,
for the model components' own requests alone. The listener needs no
credential. It serves a request only when the request carries the header
`X-DDA-Model-Control: 1` and no `Origin` header, which a web page cannot
send it. The device's web UI, the device API and the Edge MCP server do not
use the listener, and their sign-in does not change. So with local login,
with token authentication and with neither, a vision model is loaded when
its model component starts: after a LocalServer restart or update, a reboot
of the device and the model's first deployment. The load of an LLM is not
affected. This rests on the code and its tests, and on the checks under
**Where it was shown** below.

- **How to tell that a device has it.** After each start of the backend,
  its log holds `model-control listener listening on 127.0.0.1:8903`. A
  model component's log holds
  `StartModel: using the model-control listener at localhost:8903`, and
  for its Shutdown the same line with `StopModel`. A script that used the
  device API instead logs one WARNING,
  `StartModel: not using the model-control listener at localhost:8903 (<reason>); using the device API at localhost:5000`,
  with the reason `the port is closed`, `the service there gave no HTTP
  answer` or `the service there did not answer as the listener`. A
  backend whose listener could not start, for example because another
  program holds the port, logs `[MODEL CONTROL SERVER STARTUP FAILED]` and
  runs on without it.
- **A new version of a model component** replaces the loaded model: the
  Shutdown of the old version unloads it through the listener before it
  removes the model's files, and the Startup of the new version loads the
  new files. This rests on the code and its tests, and a container check
  showed it with each setting for a change to a higher version: the model
  was READY again, with new Triton processes on the new version's files. A
  change to a lower version did not end READY. On a Jetson AGX Orin with
  JetPack 6 with local login on, Triton loaded the lower version, but the
  backend kept reporting the model `UNAVAILABLE`, and after the change back
  it did not load the model until a LocalServer restart. A reproduction in
  containers showed the same on a LocalServer without the listener, with
  sign-in off. The cause is in the model list of the SDK that the backend
  uses, which the listener does not change
  ([docs/multi-runtime-inference.md §23.4](docs/multi-runtime-inference.md#234-localserver-restarts-the-model-components-lifecycle-goes-first)).
- **The first model on a device that has never had one** still needs one
  restart, with any setting, as
  [ARM64 NVIDIA Devices](#77-arm64-nvidia-devices) describes.
- **Where it was shown.** Two devices ran it with local login on: an
  x86-64 workstation with NVIDIA GPUs and a Jetson AGX Orin with
  JetPack 6. On each, the update to a LocalServer with the listener ended
  with every vision model READY, about 12 seconds after the Startups began
  on the workstation and about two minutes on the Jetson. A LocalServer
  restart, restarts of a model component with its model loaded and with it
  unloaded, and a model component removed from the deployment and added
  again each ended READY too, and so did a LocalServer restart and a model
  component restart after local login was turned off again. Each model
  component's log named the listener, and no Startup sent a request to the
  device API. With the listener running, the device API still answered a
  request without a credential 401 on the workstation. A container check
  showed a backend start, a first deployment and restarts of a model
  component ending READY through the listener with neither setting, with
  local login, with token authentication (with a stand-in identity
  provider) and with both. Not shown on a device: token authentication, a
  reboot, a change of a model component to a higher version, and any
  LocalServer variant but `amd64Nvidia` and `arm64JP6`. Of a reboot, the
  container check showed the part that a LocalServer restart shares: a new
  backend process, then each model component's Startup.

**A LocalServer with the text-generation bridge answers a workflow's
VLM/LLM Inference node with any sign-in setting.** The node, and a score
run of [Workflow Tuning](docs/user-guide/09-workflow-tuning.md) that
executes on the device, ask the backend for a generation and hold no
credential. With local login, with token authentication and with both, the
backend of such a LocalServer hands each of these requests to the function
of the device API's generate route inside its own process. The request
passes the route's own checks, and no listener serves it. With neither
sign-in the node posts its request to the device API at `localhost:5000`,
as before. The device API's generate route,
`POST /text-generation/<model-name>/generate`, still asks for a credential
while a sign-in is on. For each generation that it hands over, the
backend's log holds one line,
`text generation for the workflow engine: model '<name>' answered <status> in <n> ms`.
A backend that could not set the bridge up logs
`[TEXT GENERATION BRIDGE SETUP FAILED]` and posts every request, as an
earlier LocalServer does. On an earlier LocalServer the run records an
error for the node where its answer would be:
`Text_Generation_API returned 401` with local login, and a refused
connection to `localhost:5000` with token authentication. This rests on
the code and its tests, and on two checks. A container check ran the
node's invoker inside the backend with neither sign-in, with local login,
with token authentication (with a stand-in identity provider) and with
both: without the bridge it got its answer with neither sign-in only, and
with the bridge with all four, while the generate route still answered a
request without a credential 401 with a sign-in on. On a Jetson AGX Orin
with JetPack 6 with local login on, a run of a workflow with a VLM/LLM
Inference node and a vLLM model recorded
`Text_Generation_API returned 401` on a LocalServer without the bridge.
On a LocalServer with it the run recorded the model's answer, the
backend's log held the line above with the status 200, and the generate
route still answered a request without a credential 401. With local
login turned off again the run recorded the model's answer and the node
posted to the device API. Not shown on a device: token authentication, a
score run of Workflow Tuning, a llama.cpp model, and any LocalServer
variant but `arm64JP6`.

**A LocalServer without the listener,** a version from before it or one
whose listener could not start, works as LocalServers did before it: the
model components' scripts send their requests to the device API at
`localhost:5000`. Where the listener could not start, a script first waits
up to 45 seconds for its port, and so does a model component's Shutdown at
a change back to a version without it. A container check showed both
cases. On a device with local login or token authentication a vision model
is then not loaded when its model component starts. After a LocalServer
restart or update, a reboot of the device, or the model's first
deployment, the model reads `UNKNOWN`, which means not loaded, in
`GET /feature-configurations` and on the device's **Deployed models** page
until its load is requested. The component's Startup still exits 0, so
neither the component nor the deployment reports a failure.

- **Cause.** The Startup sends its load request to `http://localhost:5000`
  without a credential. With local login and no token authentication the
  API answers it 401. With token authentication the API listens on port
  5443 with TLS and not on port 5000, so the Startup finds no listener and
  sends no request.
- **What loads the model.** A workflow run that uses it, a continuous workflow
  that is running, or a call to the device API's start route with a bearer
  token. [LLMs and LocalServer restarts](#llms-and-localserver-restarts)
  describes the three and shows the call. On a device with local login, the
  Edge MCP server's `edge_model_start` makes that call with the caller's
  credential, for a caller who may use the server's mutating tools
  ([Role gating](docs/edge-mcp-server.md#role-gating)).
- **A new version of a model component** replaces the model's files and not
  the loaded model: a model that was READY keeps reading READY from its
  earlier load. To load the new version, stop the model with
  `GET /feature-configurations/models/<model-name>/stop` and start it again
  with the start route, each with a credential. That the start then loads the
  new version follows from the code and was not run.

On record on devices, for a LocalServer without the listener, is the
outcome with local login: on a JetPack 5 device and a JetPack 6 device, the
models read `UNKNOWN` after a LocalServer restart and were READY again
after `edge_model_start`. The 401 itself is on record on an x86-64
workstation with NVIDIA GPUs and on a Jetson AGX Orin with JetPack 6: after
a LocalServer restart with local login on, each model component's Startup
had its start requests answered 401, recorded `last start answer HTTP 401`
as its load outcome, and left the model not loaded. Not on record on a
device: a device with token authentication, and with either setting a
LocalServer update, a reboot, a first deployment, a workflow's load
request, a new version of a model component and the load of an LLM. The
code paths and the record are in
[docs/multi-runtime-inference.md §23.4](docs/multi-runtime-inference.md#234-localserver-restarts-the-model-components-lifecycle-goes-first).

### GStreamer / Triton Inference Pipeline

DDA uses GStreamer pipelines for video processing and ML inference. The custom
`emltriton` (Triton inference) and `emlcapture` (result capture) plugins live in
`/usr/lib/panoramagst/`. Troubleshoot pipeline issues as follows:

```bash
# Install GStreamer tools if not available
sudo apt update
sudo apt install gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good

# Set GStreamer plugin path for DDA custom plugins
export GST_PLUGIN_PATH=/usr/lib/panoramagst/

# Enable GStreamer debug logging
export GST_DEBUG=3  # or GST_DEBUG=4 for more verbose output

# Confirm the DDA custom plugins are present and loadable
gst-inspect-1.0 | grep -E "emltriton|emlcapture"
gst-inspect-1.0 emltriton
gst-inspect-1.0 emlcapture

# Test the full DDA inference pipeline with a sample image
gst-launch-1.0 filesrc blocksize=-1 location="/aws_dda/bd-classification/test-anomaly-1.jpg" ! \
  jpegdec idct-method=2 ! \
  videoconvert ! \
  videoflip method=automatic ! \
  capsfilter caps=video/x-raw,format=RGB ! \
  emltriton model-repo=/aws_dda/dda_triton/triton_model_repo \
    server-path=/opt/tritonserver \
    model=model-bd-dda-classification-arm64 \
    metadata='{"sagemaker_edge_core_capture_data_disk_path": "/aws_dda/inference-results/test", "capture_id": "test-pipeline"}' \
    correlation-id=test-pipeline ! \
  jpegenc idct-method=2 quality=100 ! \
  emlcapture buffer-message-id=file-target_/aws_dda/inference-results/test-jpg \
    interval=0 \
    meta=triton_inference_output_overlay:file-target_/aws_dda/inference-results/test-overlay.jpg
```

**Debugging pipeline crashes (SIGSEGV)** — work from the simplest case up:

```bash
# 1. Verify the model loads in Triton first (see "Model Loading (Triton Server)" above).
cd /opt/tritonserver/bin
./tritonserver --model-repository /aws_dda/dda_triton/triton_model_repo/

# 2. Test a decode-only pipeline (no inference) to rule out the input image.
export GST_PLUGIN_PATH=/usr/lib/panoramagst/
gst-launch-1.0 filesrc location="/aws_dda/cookies/test-anomaly-3.jpg" ! \
  jpegdec ! videoconvert ! jpegenc ! filesink location="/tmp/test-output.jpg"

# 3. Run the full pipeline INSIDE the backend container (recommended), where the
#    Triton libs and plugin paths are already configured.
docker ps | grep backend
docker exec -it <backend-container-name> bash
# Inside the container:
export GST_PLUGIN_PATH=/usr/lib/panoramagst/
gst-launch-1.0 filesrc blocksize=-1 location="/aws_dda/cookies/test-anomaly-3.jpg" ! \
  emexifextract ! jpegdec idct-method=2 ! videoconvert ! videoflip method=automatic ! \
  capsfilter caps=video/x-raw,format=RGB ! \
  emltriton model-repo=/aws_dda/dda_triton/triton_model_repo \
    server-path=/opt/tritonserver model=model-rajat-segmentation \
    metadata='{"capture_id": "test-pipeline"}' correlation-id=test-pipeline ! \
  jpegenc idct-method=2 quality=100 ! \
  emlcapture buffer-message-id=file-target_/aws_dda/inference-results/test-jpg interval=0
```

**Common GStreamer / Triton issues:**
- **Segmentation fault**: usually a model that failed to load in Triton or a corrupted model file — verify the model is `READY` in Triton first.
- **Plugin not found**: ensure `GST_PLUGIN_PATH` includes `/usr/lib/panoramagst/`.
- **Model loading errors**: confirm the Triton server is running and the `model-repo`/`model` paths are correct.
- **Model syntax errors**: fix Python syntax errors in the model's `model.py` (these surface as `UNAVAILABLE` in Triton).
- **Permission errors**: check file permissions on input images and output directories.
- **Memory issues**: monitor system resources during pipeline execution.

### CloudWatch LogManager Issues

The portal auto-includes `aws.greengrass.LogManager` in deployments to upload device logs to CloudWatch. Logs are organized as:

```
CloudWatch Log Groups:
  /aws/greengrass/GreengrassSystemComponent/{region}/System     # Greengrass system logs
  /aws/greengrass/UserComponent/{region}/{component-name}       # Per-component logs

Log Streams (per device):
  /YYYY/MM/DD/thing/{thing-name}
```

**"Components detected but no logs yet"** in the portal:
- LogManager uploads every 5 minutes — wait for the first upload cycle
- Verify LogManager is installed: `ls /aws_dda/greengrass/v2/logs/aws.greengrass.LogManager.log`
- If no LogManager log file exists, revise the device's deployment (**Revise Deployment** → **Update Deployment**); LogManager is auto-included

**LogManager installed but no CloudWatch log groups:**
```bash
# Check LogManager config has uploadToCloudWatch enabled
grep -A 80 "aws.greengrass.LogManager" /aws_dda/greengrass/v2/config/effectiveConfig.yaml

# Check LogManager logs for errors
tail -30 /aws_dda/greengrass/v2/logs/aws.greengrass.LogManager.log

# Verify device role has CloudWatch Logs permissions
aws iam list-attached-role-policies --role-name GreengrassV2TokenExchangeRole
```

**LogManager running but portal still shows no logs:**
- The portal searches for log streams matching `/thing/{device-id}` — verify your device's thing name matches
- Check CloudWatch directly: `aws logs describe-log-groups --log-group-name-prefix "/aws/greengrass" --region us-east-1`
- Revise the device's deployment (**Revise Deployment** → **Update Deployment**) to ensure LogManager config includes all component names

### Training Issues

**"Caller is not subscribed to the marketplace offering"**: Subscribe to the DDA algorithm in the **UseCase Account** (not Portal Account):
1. Sign in to the UseCase Account console
2. Go to [AWS Marketplace - DDA Algorithm](https://aws.amazon.com/marketplace/pp/prodview-j72hhmlt6avp6)
3. Click **Continue to Subscribe** → **Accept Terms**
4. Wait a few minutes for activation, then retry

**"Manifest validation failed"**: Transform the manifest first using the portal's Transform Manifest button.

**"MaxRuntimeExceeded"**: Increase Max Runtime (recommend 14400-21600s for production datasets).

**Labeling job creation fails** (`UI template can't be accessed`):
```bash
cd edge-cv-portal
./deploy-account-role.sh  # Select Option 1 to update trust policy
```

### Build Issues

**Build Fleet build failed or interrupted:** open the build job on **Builds**.
Its detail page shows the status, the **Build log** (CloudWatch Logs group
`/dda/portal-builds`), the **Execution diagnostics** when the portal retained
them, and a **Build failed** or **Build interrupted** alert
([4.3 Monitor a Build](#43-monitor-a-build)). **Retry build** reruns an
`interrupted` job; for a `failed` job, fix the cause and submit a new build.

The rest of this section applies to manual builds with
`gdk-component-build-and-publish.sh` in a local working tree, for example for a
variant Build Fleet does not offer. Build Fleet runs each job on its own
ephemeral instance, or one job at a time on a dedicated server.

**Parallel builds/publishes clobber each other (wrong image published / staging
corruption).** Do **not** run two component builds or publishes at the same time
from the **same working tree**. The build tags a single shared local image
`flask-app:latest`, pushes to the shared `dda/flask-app` ECR repo (image tag
`<variant>-<version>`), and writes to shared staging dirs (`greengrass-build/`,
`custom-build/`, `.gdk/`). Running two at once races:

- A second build can overwrite `flask-app:latest` in between the first build
  finishing and its `docker tag flask-app:latest <ecr>:<variant>-<version>` step, so the
  **wrong image gets pushed** for that version.
- Concurrent runs overwrite each other's `greengrass-build/`/`custom-build/`
  staging and generated `gdk-config.json`.

Guidance:
- **`gdk-component-build-and-publish.sh`: run sequentially**
  — finish JP6, then JP5. It hardcodes `flask-app:latest` and the shared staging
  dirs, so parallel runs are unsafe even in separate checkouts.
- **Only** the raw backend image build can be parallelized, and only when each
  runs in a **separate working tree** (e.g. `git worktree add`) **and** uses a
  **distinct image name** so it doesn't touch `flask-app:latest`, e.g.:
  ```bash
  # in a second worktree, before building:
  sed -i 's/^    image: flask-app$/    image: flask-app-jp5/' src/docker-compose.yaml
  # copy the gitignored edgemlsdk staging into the worktree first:
  cp -r <main-tree>/src/backend/edgemlsdk src/backend/edgemlsdk
  ```
  Even then, the **publish** step still must be serialized: it pushes the local
  `flask-app:latest` image.

## Project Structure

```
defect-detection-application/
├── edge-cv-portal/              # Portal application
│   ├── infrastructure/          # AWS CDK stacks
│   ├── backend/                 # Lambda functions (Python)
│   │   ├── functions/           # Lambda handlers
│   │   └── layers/shared/       # Shared utilities
│   ├── frontend/                # React app (TypeScript)
│   │   ├── src/pages/           # Page components
│   │   ├── src/components/      # Shared components
│   │   └── src/services/        # API services
│   ├── iam/                     # Installer and CloudFormation execution IAM policies
│   ├── deploy-portal.sh         # One-command portal deploy (orchestrates the deploy-*.sh scripts)
│   ├── deploy-account-role.sh   # Account setup
│   ├── launch-arm64-build-server.sh  # Build server launcher
│   └── deploy-frontend.sh       # Frontend deployment
├── src/                         # DDA edge application
│   ├── backend/                 # Python Flask backend
│   ├── frontend/                # React web interface
│   └── edgemlsdk/               # ML inference SDK
├── station_install/             # Edge device installation
│   ├── setup_station.sh         # Device provisioning script
│   ├── launch-edge-device.sh    # EC2 edge device launcher
│   └── edge-device-iam-policy.json
├── datasets/                    # Sample datasets
├── build-custom.sh              # Custom build logic
├── gdk-component-build-and-publish.sh
├── publish-ecr-only.sh          # Publish already-built images (no rebuild)
└── setup-build-server.sh
```

## Documentation

**MCP servers and the Portal assistant.** [Agentic Operations](#agentic-operations)
compares the Portal assistant, the Portal MCP server and the edge MCP server,
with their defaults and switches. The full documentation is in the
[Administrator Guide: MCP server (AI assistants)](edge-cv-portal/ADMIN_GUIDE.md#mcp-server-ai-assistants)
and [Portal assistant](edge-cv-portal/ADMIN_GUIDE.md#portal-assistant) sections,
[docs/edge-mcp-server.md](docs/edge-mcp-server.md), and the user guide chapters
[24. MCP support](docs/user-guide/24-mcp-support.md) and
[25. The assistant](docs/user-guide/25-assistant.md).

| Document | Description |
|----------|-------------|
| [docs/user-guide/README.md](docs/user-guide/README.md) | User guide: one page per Portal section, the device web UI and the station HMI, with screenshots and every field explained |
| [edge-cv-portal/ADMIN_GUIDE.md](edge-cv-portal/ADMIN_GUIDE.md) | Portal administration guide |
| [docs/edge-mcp-server.md](docs/edge-mcp-server.md) | Edge MCP server: enabling, connecting, role gating and tools |
| [INFERENCE_UPLOADER_SETUP.md](INFERENCE_UPLOADER_SETUP.md) | Inference Uploader setup |
| [datasets/README.md](datasets/README.md) | Sample datasets guide |
| [Video Tutorials](#video-tutorials) | Video tutorial series: an overview and Modules 0-14 |

## Contributing

We welcome contributions! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

This project adheres to the [Amazon Open Source Code of Conduct](CODE_OF_CONDUCT.md).

## License

This project is licensed under the Apache License 2.0. See the [LICENSE](LICENSE) file for details.

## Support

- **GitHub Issues**: Report bugs and feature requests via [GitHub Issues](https://github.com/aws-samples/defect-detection-application/issues)
- **Discussions**: Join the community discussions for questions and support
