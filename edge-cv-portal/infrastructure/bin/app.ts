#!/usr/bin/env node
import 'source-map-support/register';
import { execFileSync } from 'child_process';
import * as cdk from 'aws-cdk-lib';
import { AuthStack } from '../lib/auth-stack';
import { StorageStack } from '../lib/storage-stack';
import { ComputeStack } from '../lib/compute-stack';
import { TestRunnerStack } from '../lib/test-runner-stack';
import { NodeDesignerStack } from '../lib/node-designer-stack';
import { BuildFleetStack } from '../lib/build-fleet-stack';
import { SyntheticDataStack } from '../lib/synthetic-data-stack';
import { WorkflowDebugStack } from '../lib/workflow-debug-stack';
import { TelemetryStack } from '../lib/telemetry-stack';
import { FrontendStack } from '../lib/frontend-stack';
import { McpStack, mcpBackendHandlers } from '../lib/mcp-stack';
import { AssistantStack } from '../lib/assistant-stack';
import { tagExecPolicyManagedResources } from '../lib/managed-tag';
import { applyDdaPermissionsBoundary } from '../lib/permissions-boundary';
import {
  PORTAL_API_AUTHORIZER_NAME,
  SHARED_AUTHORIZER_CONTEXT_KEY,
  detectorExportImageDefault,
  enforcementRefusalMessage,
  layoutCheckFloorDefault,
  nibblerInferenceFloorDefault,
  rfDetrSegFloorDefault,
  legacyRolesAcknowledged,
  assistantEnabled,
  mcpMutatingToolsEnabled,
  mcpServerEnabled,
  normalizeCloudFrontDomain,
  sharedAuthorizerIdIfGiven,
} from '../lib/context-helpers';

// One SSM String parameter, read synchronously via the AWS CLI (the same
// mechanism as the trusted-account fallback below). Throws on any failure,
// with what the CLI printed in the error's `stderr`; callers treat that as
// "no value", and the floor defaults report a failure other than a missing
// parameter.
function readSsmParameter(name: string): string {
  const region =
    process.env.CDK_DEFAULT_REGION ||
    process.env.AWS_REGION ||
    process.env.AWS_DEFAULT_REGION ||
    'us-east-1';
  return execFileSync(
    'aws',
    ['ssm', 'get-parameter', '--name', name, '--query', 'Parameter.Value', '--output', 'text',
      '--region', region],
    { encoding: 'utf-8', stdio: ['ignore', 'pipe', 'pipe'] }
  ).trim();
}

// Default for `-c detectorExportImage` (detector-checkpoint-import): env
// DETECTOR_EXPORT_IMAGE, then SSM /dda-portal/detector-export-image. Context
// given to the App constructor is only a default: a -c or cdk.json value
// always wins, so an explicit (even blank) -c behaves exactly as before. It
// stops routine flag-less deploys from resetting the configured Export_Image.
// The per-deployment LocalServer feature floors (car-assembly-check design
// §7, DD9) take the same kind of default: env LAYOUT_CHECK_FLOOR / RFDETR_SEG_FLOOR /
// NIBBLER_INFERENCE_FLOOR, then SSM
// /dda-portal/layout-check-min-local-server-versions /
// /dda-portal/rfdetr-seg-min-local-server-versions /
// /dda-portal/nibbler-inference-min-local-server-versions. Only defined values
// enter the default context. A floor parameter that cannot be read, for another
// reason than not existing, is reported with a warning that names it, and the
// deploy goes on with the floor's default (iam/portal-installer-policy.json
// allows the three reads).
const defaultContext: Record<string, string> = {};
const detectorExportImageFallback = detectorExportImageDefault(process.env, readSsmParameter);
if (detectorExportImageFallback) defaultContext.detectorExportImage = detectorExportImageFallback;
const warnFloorRead = (message: string) => console.warn(message);
const layoutCheckFloorFallback = layoutCheckFloorDefault(process.env, readSsmParameter, warnFloorRead);
if (layoutCheckFloorFallback !== undefined) {
  defaultContext.layoutCheckMinLocalServerVersions = layoutCheckFloorFallback;
}
const rfDetrSegFloorFallback = rfDetrSegFloorDefault(process.env, readSsmParameter, warnFloorRead);
if (rfDetrSegFloorFallback !== undefined) {
  defaultContext.rfdetrSegMinLocalServerVersions = rfDetrSegFloorFallback;
}
const nibblerInferenceFloorFallback = nibblerInferenceFloorDefault(process.env, readSsmParameter, warnFloorRead);
if (nibblerInferenceFloorFallback !== undefined) {
  defaultContext.nibblerInferenceMinLocalServerVersions = nibblerInferenceFloorFallback;
}
const app = new cdk.App(Object.keys(defaultContext).length > 0 ? { context: defaultContext } : undefined);

// Portal_Identity enforcement must be stated, never defaulted by omission
// (portal-authorization-and-iam-scoping, design I7 D7-A): an absent or
// unrecognized `portalRegistryEnforced` resolves to off, so without the
// fresh-install acknowledgement `allowLegacyRoles` the app refuses to
// synthesize, before any stack exists. The CLI synthesizes the whole app even
// when it deploys one named stack, so this covers every deploy path; the
// deploy scripts pass the deployed value or, on a fresh install, the
// acknowledgement.
const registryEnforcedContext = app.node.tryGetContext('portalRegistryEnforced');
if (!legacyRolesAcknowledged(registryEnforcedContext, app.node.tryGetContext('allowLegacyRoles'))) {
  throw new Error(enforcementRefusalMessage(registryEnforcedContext));
}

const env = {
  account: process.env.CDK_DEFAULT_ACCOUNT,
  region: process.env.CDK_DEFAULT_REGION || 'us-east-1',
};

// Authentication Stack
const authStack = new AuthStack(app, 'EdgeCVPortalAuthStack', {
  env,
  description: 'Authentication and authorization infrastructure for Edge CV Portal',
  ssoEnabled: process.env.SSO_ENABLED === 'true',
  ssoMetadataUrl: process.env.SSO_METADATA_URL,
  ssoProviderName: process.env.SSO_PROVIDER_NAME || 'CustomerSSO',
  domainPrefix: process.env.COGNITO_DOMAIN_PREFIX,
});

// Storage Stack (DynamoDB tables)
const storageStack = new StorageStack(app, 'EdgeCVPortalStorageStack', {
  env,
  description: 'Data storage infrastructure for Edge CV Portal',
});

// Test Runner Stack (Workflow_Test_Runner: Step Functions state machine +
// Fargate sandbox in an isolated subnet). The sandbox container image tag is
// configurable via `-c testSandboxImageTag=<tag>` (default: latest).
const testRunnerStack = new TestRunnerStack(app, 'EdgeCVPortalTestRunnerStack', {
  env,
  description: 'Workflow test-runner infrastructure (Step Functions + Fargate sandbox) for Edge CV Portal',
  testRunsTable: storageStack.testRunsTable,
  portalArtifactsBucket: storageStack.portalArtifactsBucket,
});

// Compute Stack (Lambda functions, API Gateway)
// Note: cloudFrontDomain is optional and can be set after initial deployment
// to enable automatic CORS configuration on Data Account buckets
// Normalized to the bare domain (portal-deploy-flag-hardening Req 3.1): the
// consumers prepend the scheme themselves, so the `https://`-prefixed context
// spelling corrupted live config with `https://https://…` on 2026-09-07.
const cloudFrontDomain = normalizeCloudFrontDomain(
  app.node.tryGetContext('cloudFrontDomain'),
);
// Trusted UseCase account IDs that portal Lambdas may assume DDAPortalAccessRole
// into. Resolved (in priority order) from:
//   1. CDK context   `-c trustedUseCaseAccountIds=<id>,<id>`
//   2. env           `TRUSTED_USECASE_ACCOUNT_IDS` (forwarded by deploy-portal.sh)
//   3. SSM parameter `/dda-portal/trusted-usecase-account-ids`
// A comma-separated string; absence from all three yields an empty list, which
// the ComputeStack constructor rejects at synth time (safe default — no
// wildcard/self-account fallback). The env and SSM sources make the one-command
// deploy flow and the ComputeStack error's advertised SSM fallback actually work
// without editing the orchestrated deploy scripts.
function resolveTrustedUseCaseAccountIds(): string {
  const fromContext = app.node.tryGetContext('trustedUseCaseAccountIds');
  if (fromContext) {
    return String(fromContext);
  }
  const fromEnv = process.env.TRUSTED_USECASE_ACCOUNT_IDS;
  if (fromEnv && fromEnv.trim().length > 0) {
    return fromEnv;
  }
  // SSM fallback: the parameter the ComputeStack error message advertises.
  // Read synchronously via the AWS CLI (already required by the deploy scripts);
  // any failure (parameter absent, CLI/creds unavailable) leaves the list empty
  // so the ComputeStack surfaces its explicit, actionable error.
  try {
    const region =
      process.env.CDK_DEFAULT_REGION ||
      process.env.AWS_REGION ||
      process.env.AWS_DEFAULT_REGION ||
      'us-east-1';
    const value = execFileSync(
      'aws',
      [
        'ssm',
        'get-parameter',
        '--name',
        '/dda-portal/trusted-usecase-account-ids',
        '--query',
        'Parameter.Value',
        '--output',
        'text',
        '--region',
        region,
      ],
      { encoding: 'utf-8', stdio: ['ignore', 'pipe', 'ignore'] }
    ).trim();
    if (value && value !== 'None') {
      return value;
    }
  } catch {
    // fall through to empty
  }
  return '';
}
const trustedUseCaseAccountIds: string[] = resolveTrustedUseCaseAccountIds()
  .split(',')
  .map((id: string) => id.trim())
  .filter((id: string) => id.length > 0);
// Optional allowlist of data buckets for the portal Lambda roles' S3 data
// plane. Comma-separated bucket names or ARNs via CDK context
// (`-c dataBucketAllowlist=bucket-a,bucket-b`). Read only under the
// 'tag-objects-only' and 'allowlist' data-plane scopings (dataPlaneGrant in
// lib/context-helpers.ts); the deployed 'tag' scoping conditions the data
// plane on the bucket's dda-portal:managed tag and ignores it. Every stack
// whose roles carry the data plane (compute, node designer, synthetic data)
// receives it, because the other two scopings throw on an empty list.
const dataBucketAllowlist: string[] = (app.node.tryGetContext('dataBucketAllowlist') || '')
  .split(',')
  .map((b: string) => b.trim())
  .filter((b: string) => b.length > 0);
const computeStack = new ComputeStack(app, 'EdgeCVPortalComputeStack', {
  env,
  description: 'Compute and API infrastructure for Edge CV Portal',
  // The rendered template is near CloudFormation's hard 1 MB limit; emitting
  // it without JSON indentation keeps it well under (CDK's recommended fix).
  suppressTemplateIndentation: true,
  userPool: authStack.userPool,
  userPoolClientId: authStack.userPoolClient.userPoolClientId,
  useCasesTable: storageStack.useCasesTable,
  userRolesTable: storageStack.userRolesTable,
  devicesTable: storageStack.devicesTable,
  auditLogTable: storageStack.auditLogTable,
  trainingJobsTable: storageStack.trainingJobsTable,
  labelingJobsTable: storageStack.labelingJobsTable,
  labelingTeamsTable: storageStack.labelingTeamsTable,
  labelingTasksTable: storageStack.labelingTasksTable,
  preLabeledDatasetsTable: storageStack.preLabeledDatasetsTable,
  modelsTable: storageStack.modelsTable,
  deploymentsTable: storageStack.deploymentsTable,
  settingsTable: storageStack.settingsTable,
  componentsTable: storageStack.componentsTable,
  sharedComponentsTable: storageStack.sharedComponentsTable,
  dataAccountsTable: storageStack.dataAccountsTable,
  workflowsTable: storageStack.workflowsTable,
  workflowVersionsTable: storageStack.workflowVersionsTable,
  testDatasetsTable: storageStack.testDatasetsTable,
  testRunsTable: storageStack.testRunsTable,
  workflowChatSessionsTable: storageStack.workflowChatSessionsTable,
  cameraRegistryTable: storageStack.cameraRegistryTable,
  deviceRegistrationsTable: storageStack.deviceRegistrationsTable,
  portalArtifactsBucket: storageStack.portalArtifactsBucket,
  testRunStateMachine: testRunnerStack.stateMachine,
  cloudFrontDomain,
  trustedUseCaseAccountIds,
  dataBucketAllowlist,
});

// Node Designer Stack (custom-node-designer: PluginRecords/CustomNodeTypes/
// ModuleIndexCache/SimulationRuns/NodeGenSessions tables, the plugin-artifact
// KMS signing key, per-architecture plugin CodeBuild projects + the
// repository-fetch project, EventBridge build-result delivery, the seven
// Node_Designer Lambda handlers, and their API routes registered against the
// ComputeStack API in a nested stack. The per-arch build image tag suffix is
// configurable via `-c pluginBuildImageTag=<suffix>`.
const nodeDesignerStack = new NodeDesignerStack(app, 'EdgeCVPortalNodeDesignerStack', {
  env,
  description: 'Custom node designer infrastructure (plugin builds, signing, simulator data, API) for Edge CV Portal',
  portalArtifactsBucket: storageStack.portalArtifactsBucket,
  useCasesTable: storageStack.useCasesTable,
  userRolesTable: storageStack.userRolesTable,
  auditLogTable: storageStack.auditLogTable,
  settingsTable: storageStack.settingsTable,
  workflowsTable: storageStack.workflowsTable,
  workflowVersionsTable: storageStack.workflowVersionsTable,
  testDatasetsTable: storageStack.testDatasetsTable,
  trustedUseCaseAccountIds,
  dataBucketAllowlist,
  userPool: authStack.userPool,
  restApiId: computeStack.api.restApiId,
  restApiRootResourceId: computeStack.api.restApiRootResourceId,
  // Must match ApiGatewayStack deployOptions.stageName.
  apiStageName: 'v1',
});

// Build Fleet Stack (portal-build-fleet-and-workflow-gates: BuildJobs/
// BuildServers tables, the five build Lambdas, the 1-minute dispatcher
// schedule + build event rules, the /dda/portal-builds log group, the
// dda-portal-build-alerts SNS topic, the extended dda-build-role instance
// profile, and the /builds, /build-servers, /build-config routes registered
// against the ComputeStack API. The bootstrap repo URL is configurable via
// `-c buildRepoUrl=<url>`.
const buildFleetStack = new BuildFleetStack(app, 'EdgeCVPortalBuildFleetStack', {
  env,
  description: 'Portal build fleet infrastructure (build jobs, dedicated/ephemeral build compute, dispatcher, API) for Edge CV Portal',
  userRolesTable: storageStack.userRolesTable,
  auditLogTable: storageStack.auditLogTable,
  settingsTable: storageStack.settingsTable,
  userPool: authStack.userPool,
  restApiId: computeStack.api.restApiId,
  restApiRootResourceId: computeStack.api.restApiRootResourceId,
  // Must match ApiGatewayStack deployOptions.stageName.
  apiStageName: 'v1',
});

// Synthetic Data Stack (synthetic-defect-data-generation: SyntheticSessions/
// PromptTemplates tables, the SyntheticDataHandler Lambda (API + async
// generation worker) with the shared/JWT/imaging layers, and the
// /synthetic/... routes registered against the ComputeStack API).
const syntheticDataStack = new SyntheticDataStack(app, 'EdgeCVPortalSyntheticDataStack', {
  env,
  description: 'Synthetic defect data generation infrastructure (sessions, prompt templates, generation Lambda, API) for Edge CV Portal',
  useCasesTable: storageStack.useCasesTable,
  userRolesTable: storageStack.userRolesTable,
  auditLogTable: storageStack.auditLogTable,
  settingsTable: storageStack.settingsTable,
  trainingJobsTable: storageStack.trainingJobsTable,
  trustedUseCaseAccountIds,
  dataBucketAllowlist,
  userPool: authStack.userPool,
  restApiId: computeStack.api.restApiId,
  restApiRootResourceId: computeStack.api.restApiRootResourceId,
  // Must match ApiGatewayStack deployOptions.stageName.
  apiStageName: 'v1',
});

// Portal_MCP_Server (mcp-servers design §1): one Lambda behind its own HTTP
// API, dispatching to the handler functions of the four stacks above, with an
// MCP app client and resource server on the existing user pool. Default on;
// only `-c deployMcpServer=false` omits it, and deploy-infrastructure.sh
// refuses that while the stack is still deployed (D33). Optional context:
// mcpMutatingToolsEnabled (default false), mcpRedirectUris and
// mcpAllowedOrigins (comma-separated), mcpBuildSha.
function contextList(key: string): string[] {
  return String(app.node.tryGetContext(key) ?? '')
    .split(',')
    .map((value: string) => value.trim())
    .filter((value: string) => value.length > 0);
}
function resolveMcpBuildSha(): string {
  const fromContext = app.node.tryGetContext('mcpBuildSha');
  if (fromContext) {
    return String(fromContext);
  }
  try {
    return execFileSync('git', ['rev-parse', '--short=12', 'HEAD'], {
      encoding: 'utf-8',
      stdio: ['ignore', 'pipe', 'ignore'],
    }).trim() || 'unknown';
  } catch {
    return 'unknown';
  }
}
if (mcpServerEnabled(app.node.tryGetContext('deployMcpServer'))) {
  new McpStack(app, 'EdgeCVPortalMcpStack', {
    env,
    description: 'Portal_MCP_Server (Model Context Protocol endpoint, HTTP API, MCP app client) for Edge CV Portal',
    userPool: authStack.userPool,
    // AuthStack declares userPoolDomain optional but always assigns it
    // (auth-stack.ts constructor); the assertion stays at this one call site.
    userPoolDomain: authStack.userPoolDomain!,
    userRolesTable: storageStack.userRolesTable,
    auditLogTable: storageStack.auditLogTable,
    usecasesTable: storageStack.useCasesTable,
    backendHandlers: mcpBackendHandlers({
      computeHandlers: computeStack.mcpBackendHandlers,
      nodeDesigner: nodeDesignerStack,
      buildFleet: buildFleetStack,
      syntheticData: syntheticDataStack,
    }),
    ssoIdentityProviderName: authStack.identityProvider?.providerName,
    mcpMutatingToolsEnabled: mcpMutatingToolsEnabled(
      app.node.tryGetContext('mcpMutatingToolsEnabled'),
    ),
    mcpRedirectUris: contextList('mcpRedirectUris'),
    mcpAllowedOrigins: contextList('mcpAllowedOrigins'),
    mcpBuildSha: resolveMcpBuildSha(),
  });
}

// The workflow debug and telemetry stacks below register their routes on the
// ComputeStack API without a Cognito authorizer of their own: API Gateway
// allows 10 authorizers per REST API (a quota only AWS Support raises), the
// API already carries one per route-registering stack, and the first deploy
// of a stack that created its own rolled back on that limit. Every one of
// their methods attaches to the API's existing authorizer instead, whose id
// is the CDK context value `sharedAuthorizerId` (deploy-infrastructure.sh
// resolves it from the deployed API; an --exclusively deploy passes it by
// hand). The value is read ONCE here and the two stacks are instantiated
// only when it is present, so every other stack synthesizes and deploys
// exactly as before without it: deploy-auth.sh, deploy-frontend.sh and
// deploy_portal_fixes.sh pass no such context, and a fresh install has no
// API to look the id up on until the ComputeStack exists. A present but
// blank or malformed value is still refused by the two stack constructors.
const sharedAuthorizerId = sharedAuthorizerIdIfGiven(
  app.node.tryGetContext(SHARED_AUTHORIZER_CONTEXT_KEY),
);
if (sharedAuthorizerId === undefined) {
  console.warn(
    `⚠  CDK context ${SHARED_AUTHORIZER_CONTEXT_KEY} is not set: skipping ` +
      'EdgeCVPortalWorkflowDebugStack and EdgeCVPortalTelemetryStack (their routes attach to ' +
      `the portal API's existing Cognito authorizer ${PORTAL_API_AUTHORIZER_NAME} by id; the API ` +
      'Gateway quota of 10 authorizers per REST API leaves no room for one of their own). Every ' +
      'other stack synthesizes as usual. To include them, run ./deploy-infrastructure.sh (it ' +
      'resolves the id from the deployed API) or deploy them alone with ' +
      '`npx cdk deploy EdgeCVPortalWorkflowDebugStack EdgeCVPortalTelemetryStack --exclusively ' +
      `-c ${SHARED_AUTHORIZER_CONTEXT_KEY}=<id>\`, where <id> is ` +
      `\`aws apigateway get-authorizers --rest-api-id <ApiId> --query "items[?name=='${PORTAL_API_AUTHORIZER_NAME}'].id" --output text\`.`,
  );
} else {
  // Workflow Debug Stack (workflow-debug-mode: the debug sessions table, the
  // ingest/API/maintenance Lambdas with their own shared/JWT/workflow_core
  // layers, the per-account ingest aliases with their on-failure queue, the
  // Portal-account dda_dbg_ingest_portal rule, the 5-minute maintenance
  // schedule, the alarms, and the /debug/... routes registered against the
  // ComputeStack API). Deployment values: -c debugLogRetentionDays,
  // debugMaxSessionsPerUsecase, debugMaxDevicesPerSession,
  // debugMaxMessagesPerSecond, debugMaxBytesPerSecond, debugIngestConcurrency,
  // debugGetLogEventsPerSecond, debugFilterLogEventsPerSecond.
  new WorkflowDebugStack(app, 'EdgeCVPortalWorkflowDebugStack', {
    env,
    description: 'Workflow debug mode infrastructure (debug sessions, ingest, log API, maintenance) for Edge CV Portal',
    useCasesTable: storageStack.useCasesTable,
    userRolesTable: storageStack.userRolesTable,
    devicesTable: storageStack.devicesTable,
    deploymentsTable: storageStack.deploymentsTable,
    auditLogTable: storageStack.auditLogTable,
    settingsTable: storageStack.settingsTable,
    workflowsTable: storageStack.workflowsTable,
    workflowVersionsTable: storageStack.workflowVersionsTable,
    portalArtifactsBucket: storageStack.portalArtifactsBucket,
    userPool: authStack.userPool,
    trustedUseCaseAccountIds,
    dataBucketAllowlist,
    restApiId: computeStack.api.restApiId,
    restApiRootResourceId: computeStack.api.restApiRootResourceId,
    // Must match ApiGatewayStack deployOptions.stageName.
    apiStageName: 'v1',
    sharedAuthorizerId,
  });

  // Workflow telemetry dashboards (workflow-telemetry-dashboards design §2.2):
  // a self-contained stack (the four telemetry tables, the lake bucket and its
  // two Firehose streams, the ingest/roll-up/API/maintenance functions with
  // their own layers, the per-account ingest aliases with their on-failure
  // queue, the Portal-account dda_tel_ingest_portal rule, the 5-minute
  // maintenance schedule, the alarms, and the /telemetry/... routes registered
  // against the ComputeStack API). Deployment values: -c telemetryNowPollSeconds,
  // telemetryLiveMaxLeases, telemetryLiveMaxViewMinutes, telemetryClipRetentionDays,
  // telemetryLakeRetentionDays, telemetryIngestConcurrency.
  new TelemetryStack(app, 'EdgeCVPortalTelemetryStack', {
    env,
    description: 'Workflow telemetry dashboards infrastructure (summaries, events, aggregates, lake, dashboards API) for Edge CV Portal',
    useCasesTable: storageStack.useCasesTable,
    userRolesTable: storageStack.userRolesTable,
    devicesTable: storageStack.devicesTable,
    auditLogTable: storageStack.auditLogTable,
    settingsTable: storageStack.settingsTable,
    workflowsTable: storageStack.workflowsTable,
    workflowVersionsTable: storageStack.workflowVersionsTable,
    portalArtifactsBucket: storageStack.portalArtifactsBucket,
    userPool: authStack.userPool,
    trustedUseCaseAccountIds,
    dataBucketAllowlist,
    restApiId: computeStack.api.restApiId,
    restApiRootResourceId: computeStack.api.restApiRootResourceId,
    // Must match ApiGatewayStack deployOptions.stageName.
    apiStageName: 'v1',
    sharedAuthorizerId,
  });
}

// Frontend Stack (CloudFront, S3)
// Portal assistant (portal-ai-assistant design §10): its own Regional REST
// API, two Lambdas and one table, dispatching to the same handler functions
// as the MCP server. Default on; only `-c deployAssistant=false` omits it,
// and deploy-infrastructure.sh refuses that while the stack is still
// deployed (scripts/portal-assistant-stack.sh). Optional context:
// assistantSupportEmail, assistantDocumentationUrl.
if (assistantEnabled(app.node.tryGetContext('deployAssistant'))) {
  new AssistantStack(app, 'EdgeCVPortalAssistantStack', {
    env,
    description: 'Portal assistant (in-Portal AI assistant over the MCP tool catalog) for Edge CV Portal',
    userPool: authStack.userPool,
    userRolesTable: storageStack.userRolesTable,
    auditLogTable: storageStack.auditLogTable,
    usecasesTable: storageStack.useCasesTable,
    settingsTable: storageStack.settingsTable,
    backendHandlers: mcpBackendHandlers({
      computeHandlers: computeStack.mcpBackendHandlers,
      nodeDesigner: nodeDesignerStack,
      buildFleet: buildFleetStack,
      syntheticData: syntheticDataStack,
    }),
    supportEmail: app.node.tryGetContext('assistantSupportEmail'),
    documentationUrl: app.node.tryGetContext('assistantDocumentationUrl'),
  });
}

const frontendStack = new FrontendStack(app, 'EdgeCVPortalFrontendStack', {
  env,
  description: 'Frontend hosting infrastructure for Edge CV Portal',
  apiUrl: computeStack.apiUrl,
  userPoolId: authStack.userPool.userPoolId,
  userPoolClientId: authStack.userPoolClient.userPoolClientId,
});

// The execution policies let a deploy manage KMS keys and network resources
// only when they carry dda-portal:managed=true (lib/managed-tag.ts), so every
// stack creates them with it.
tagExecPolicyManagedResources(app);

// In an account bootstrapped with the DDA permissions boundary
// (iam/setup-account.sh), every role must carry it; the deploy scripts pass
// -c ddaPermissionsBoundary=<name> (scripts/portal-permissions-boundary.sh).
applyDdaPermissionsBoundary(app);

app.synth();
