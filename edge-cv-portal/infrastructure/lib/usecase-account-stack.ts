import * as cdk from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as iot from 'aws-cdk-lib/aws-iot';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';

/**
 * The SQL of the workflow debug ingest rules (workflow-debug-mode design
 * §6.1): the device payload base64-encoded, the topic, the publishing
 * identity and the delivery stamps. The Portal-account copy in
 * workflow-debug-stack.ts uses the identical text.
 */
const DEBUG_RULE_SQL =
  "SELECT encode(*, 'base64') AS p, topic() AS t, principal() AS pr, clientid() AS c, timestamp() AS r, newuuid() AS m FROM 'dda/debug/+/+/+'";

/**
 * The SQL of the workflow telemetry ingest rules (workflow-telemetry-dashboards
 * design §6.1): the same shape as the debug rule's over the telemetry root.
 * The Portal-account copy in telemetry-stack.ts uses the identical text.
 */
const TELEMETRY_RULE_SQL =
  "SELECT encode(*, 'base64') AS p, topic() AS t, principal() AS pr, clientid() AS c, timestamp() AS r, newuuid() AS m FROM 'dda/telemetry/+/+/+'";

/** Sid of the unconditional live-frame sweep grant on DDAPortalAccessRole (dashboards design §14.2). */
export const TELEMETRY_LIVE_FRAME_EXPIRY_SID = 'TelemetryLiveFrameExpiry';

/** Sids of the statements addTelemetrySharedStatements adds exactly once. */
export const TELEMETRY_MEDIA_RETENTION_READ_SID = 'TelemetryMediaRetentionRead';
export const TELEMETRY_CONVENTION_RULE_READ_SID = 'TelemetryConventionRuleRead';

/**
 * The read-only statements the telemetry and debug Portal functions need on
 * DDAPortalAccessRole in every topology (workflow-telemetry-dashboards design
 * §14.2; workflow-debug-mode design §9), written identically by both
 * specifications: `TelemetryMediaRetentionRead` (s3:GetLifecycleConfiguration
 * and s3:GetBucketVersioning on the default Results_Bucket, which
 * InferenceResultsAccess does not grant and the tag-conditioned S3BucketAccess
 * grants only on tagged buckets) and `TelemetryConventionRuleRead`
 * (iot:GetTopicRule on the two convention rules). Idempotent: whichever
 * specification lands first adds the statements, the second finds them
 * present by Sid and adds nothing, so calling it twice is safe.
 */
export function addTelemetrySharedStatements(role: iam.Role, account: string): void {
  const existing = new Set<string>();
  const defaultPolicy = role.node.tryFindChild('DefaultPolicy') as iam.Policy | undefined;
  if (defaultPolicy) {
    const document = defaultPolicy.document.toJSON() as { Statement?: Array<{ Sid?: string }> };
    for (const statement of document?.Statement ?? []) {
      if (statement.Sid) existing.add(statement.Sid);
    }
  }
  if (!existing.has(TELEMETRY_MEDIA_RETENTION_READ_SID)) {
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: TELEMETRY_MEDIA_RETENTION_READ_SID,
        effect: iam.Effect.ALLOW,
        actions: ['s3:GetLifecycleConfiguration', 's3:GetBucketVersioning'],
        resources: [`arn:aws:s3:::dda-inference-results-${account}`],
      })
    );
  }
  if (!existing.has(TELEMETRY_CONVENTION_RULE_READ_SID)) {
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: TELEMETRY_CONVENTION_RULE_READ_SID,
        effect: iam.Effect.ALLOW,
        actions: ['iot:GetTopicRule'],
        resources: [
          `arn:aws:iot:*:${account}:rule/dda_tel_ingest`,
          `arn:aws:iot:*:${account}:rule/dda_dbg_ingest`,
        ],
      })
    );
  }
}

/**
 * Stack version - increment when making changes
 * Follow semver: MAJOR.MINOR.PATCH
 * - MAJOR: Breaking changes (role renames, permission removals)
 * - MINOR: New features (new permissions, new resources)
 * - PATCH: Bug fixes
 */
const STACK_VERSION = '1.7.0';

export interface UseCaseAccountStackProps extends cdk.StackProps {
  /**
   * AWS Account ID of the Portal Account that will assume this role.
   * If not provided, allows same-account access.
   */
  portalAccountId?: string;

  /**
   * External ID for additional security when assuming the role.
   * Required for cross-account access.
   */
  externalId?: string;

  /**
   * Enable cross-account EventBridge forwarding for SageMaker events.
   * When enabled, SageMaker training/compilation job state changes are forwarded
   * to the Portal Account's default event bus.
   * Default: true
   */
  enableEventBridgeForwarding?: boolean;

  /**
   * Name of the GDK component bucket in the Portal Account.
   * This bucket stores shared Greengrass component artifacts.
   * Format: dda-component-{region}-{portalAccountId}
   */
  componentBucketName?: string;

  /**
   * S3 bucket name for model artifacts in this UseCase Account.
   * This is the bucket where trained models and Greengrass component packages are stored.
   * Greengrass devices need access to download model components from this bucket.
   * The policy ALWAYS includes dda-* and *-dda-* patterns, plus this specific bucket if provided.
   */
  modelArtifactsBucket?: string;

  /**
   * AWS Account ID of the Data Account (if using separate data storage).
   * When provided, the SageMaker execution role will be granted permissions
   * to access S3 buckets in the Data Account for cross-account labeling and training.
   */
  dataAccountId?: string;

  /**
   * List of S3 bucket names in the Data Account that SageMaker should access.
   * Required when dataAccountId is provided.
   * Example: ['dda-cookie-bucket', 'dda-training-data']
   */
  dataAccountBuckets?: string[];
}

/**
 * Stack to deploy in UseCase Accounts to grant Defect Detection Application (DDA) access.
 * 
 * This stack creates an IAM role with all necessary permissions for:
 * - SageMaker training and compilation
 * - S3 data access
 * - Greengrass component management
 * - IoT device management
 * - CloudWatch logs access
 * 
 * Deploy this stack in each UseCase Account that needs to be managed by the DDA Portal.
 */
export class UseCaseAccountStack extends cdk.Stack {
  public readonly role: iam.Role;
  public readonly roleArn: string;
  public readonly groundTruthRole: iam.Role;
  public readonly greengrassDevicePolicy: iam.ManagedPolicy;

  constructor(scope: Construct, id: string, props: UseCaseAccountStackProps) {
    super(scope, id, props);

    const portalAccountId = props.portalAccountId || cdk.Stack.of(this).account;
    const externalId = props.externalId;
    const region = cdk.Stack.of(this).region;
    const dataAccountId = props.dataAccountId;
    const dataAccountBuckets = props.dataAccountBuckets || [];
    
    // Component bucket name - defaults to Portal Account's GDK bucket
    const componentBucketName = props.componentBucketName || `dda-component-${region}-${portalAccountId}`;
    
    // Model artifacts bucket - optional specific bucket
    const modelArtifactsBucket = props.modelArtifactsBucket;

    // Build S3 resources list for model artifacts access
    // Always include dda-* and *-dda-* patterns, plus specific bucket if provided
    const modelArtifactResources = [
      'arn:aws:s3:::dda-*',
      'arn:aws:s3:::dda-*/*',
      'arn:aws:s3:::*-dda-*',
      'arn:aws:s3:::*-dda-*/*',
    ];
    
    // Add specific bucket if provided (in case it doesn't match the patterns)
    if (modelArtifactsBucket) {
      modelArtifactResources.push(`arn:aws:s3:::${modelArtifactsBucket}`);
      modelArtifactResources.push(`arn:aws:s3:::${modelArtifactsBucket}/*`);
    }

    // Create a managed policy for Greengrass devices to access component artifacts
    // This policy should be attached to GreengrassV2TokenExchangeRole during device provisioning
    // Uses pattern-based access to cover all DDA buckets without needing to specify each one
    this.greengrassDevicePolicy = new iam.ManagedPolicy(this, 'DDAGreengrassDevicePolicy', {
      managedPolicyName: 'DDAPortalComponentAccessPolicy',
      description: 'Allows Greengrass devices to download DDA component artifacts from Portal and UseCase S3 buckets, and pull Docker component images from ECR',
      statements: [
        // Access to Portal Account's component bucket (for DDA LocalServer)
        new iam.PolicyStatement({
          sid: 'AllowPortalComponentBucketAccess',
          effect: iam.Effect.ALLOW,
          actions: ['s3:GetObject', 's3:GetBucketLocation'],
          resources: [
            `arn:aws:s3:::${componentBucketName}`,
            `arn:aws:s3:::${componentBucketName}/*`,
          ],
        }),
        // Access to DDA buckets (model artifacts, assets, etc.)
        // Covers: dda-assset-bucket, dda-data-bucket, my-dda-bucket, etc.
        // Plus any specific bucket provided via modelArtifactsBucket prop
        new iam.PolicyStatement({
          sid: 'AllowDDABucketPatternAccess',
          effect: iam.Effect.ALLOW,
          actions: ['s3:GetObject', 's3:GetBucketLocation', 's3:HeadObject'],
          resources: modelArtifactResources,
        }),
      ],
    });

    // Inference results upload permissions for Greengrass devices
    // The target bucket is configurable per deployment via InferenceUploader component config
    this.greengrassDevicePolicy.addStatements(
      new iam.PolicyStatement({
        sid: 'AllowInferenceResultsUpload',
        effect: iam.Effect.ALLOW,
        actions: [
          's3:PutObject',
          's3:PutObjectTagging',
          's3:GetObject',
          's3:GetBucketLocation',
        ],
        resources: [
          'arn:aws:s3:::dda-inference-results-*',
          'arn:aws:s3:::dda-inference-results-*/*',
        ],
      })
    );

    // ECR access for Greengrass devices to pull Docker-based components
    // (e.g. aws.edgeml.dda.LocalServer images published to ECR).
    // ecr:GetAuthorizationToken does NOT support resource-level scoping and must
    // use "*"; the image-pull actions are scoped to this account's ECR repos.
    this.greengrassDevicePolicy.addStatements(
      new iam.PolicyStatement({
        sid: 'AllowEcrAuthToken',
        effect: iam.Effect.ALLOW,
        actions: ['ecr:GetAuthorizationToken'],
        resources: ['*'],
      }),
      new iam.PolicyStatement({
        sid: 'AllowEcrImagePull',
        effect: iam.Effect.ALLOW,
        actions: [
          'ecr:BatchGetImage',
          'ecr:GetDownloadUrlForLayer',
          'ecr:BatchCheckLayerAvailability',
        ],
        resources: [
          `arn:aws:ecr:*:${cdk.Aws.ACCOUNT_ID}:repository/dda/*`,
        ],
      })
    );

    // Bedrock for the workflow engine's bedrock_inference nodes, which call
    // Bedrock from the device under the token exchange role: the statement
    // the single-account policy (deploy-account-role.sh) and the Quick Setup
    // inline policy BedrockInferenceAccess (token_exchange_role.py) carry.
    // Foundation-model ARNs carry no account; a cross-Region inference
    // profile id (us., global.) resolves to an inference profile in this
    // account and to the foundation model in every Region it routes to.
    this.greengrassDevicePolicy.addStatements(
      new iam.PolicyStatement({
        sid: 'AllowBedrockInference',
        effect: iam.Effect.ALLOW,
        actions: ['bedrock:InvokeModel'],
        resources: [
          'arn:aws:bedrock:*::foundation-model/*',
          `arn:aws:bedrock:*:${cdk.Aws.ACCOUNT_ID}:inference-profile/*`,
        ],
      })
    );

    // Create SageMaker Execution Role
    // This role is used by SageMaker for training, compilation, and Ground Truth labeling jobs
    this.groundTruthRole = new iam.Role(this, 'DDASageMakerExecutionRole', {
      roleName: 'DDASageMakerExecutionRole',
      description: 'Execution role for SageMaker training, compilation, and labeling jobs',
      assumedBy: new iam.ServicePrincipal('sagemaker.amazonaws.com'),
    });

    // Ground Truth S3 access - tag-conditioned for flexibility
    // Ground Truth input/output buckets have customer-chosen names, so the
    // wildcard resource is gated by the 'dda-portal:managed' = 'true' tag:
    // operators MUST tag every Ground Truth input/output bucket with
    // dda-portal:managed=true for this role to access it.
    this.groundTruthRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          's3:GetObject',
          's3:PutObject',
          's3:DeleteObject',
          's3:ListBucket',
          's3:GetBucketLocation',
          's3:GetBucketCors',
          's3:PutBucketCors',
        ],
        resources: [
          'arn:aws:s3:::*',
          'arn:aws:s3:::*/*',
        ],
        conditions: {
          StringEquals: {
            'aws:ResourceTag/dda-portal:managed': 'true',
          },
        },
      })
    );

    // SageMaker-managed buckets (always allowed, unconditional) - mirrors the
    // S3SageMakerAccess sid on the DDAPortalAccessRole. SageMaker's own
    // sagemaker-* buckets are not customer-tagged, so they are allowlisted
    // by prefix rather than by the dda-portal:managed tag condition above.
    this.groundTruthRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          's3:GetObject',
          's3:PutObject',
          's3:DeleteObject',
          's3:ListBucket',
          's3:GetBucketLocation',
          's3:GetBucketCors',
          's3:PutBucketCors',
        ],
        resources: [
          'arn:aws:s3:::sagemaker-*',
          'arn:aws:s3:::sagemaker-*/*',
        ],
      })
    );

    // SageMaker job metrics and logs. PutMetricData has no resource-level
    // permissions. SageMaker writes training, compilation, labeling and
    // processing job logs under /aws/sagemaker/, the pattern the
    // DDAPortalAccessRole CloudWatchLogs statement also uses.
    this.groundTruthRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: ['cloudwatch:PutMetricData'],
        resources: ['*'],
      })
    );
    this.groundTruthRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: ['logs:CreateLogGroup', 'logs:CreateLogStream', 'logs:PutLogEvents', 'logs:DescribeLogStreams'],
        resources: [`arn:aws:logs:*:${this.account}:log-group:/aws/sagemaker/*`],
      })
    );

    // SageMaker job and model actions, scoped by resource type. Job and model
    // names come from the use case and model, not from a fixed prefix (a dda-*
    // prefix broke compilation status reads; see compute-stack.ts:395-404).
    this.groundTruthRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'sagemaker:CreateTrainingJob', 'sagemaker:DescribeTrainingJob', 'sagemaker:StopTrainingJob',
          'sagemaker:CreateCompilationJob', 'sagemaker:DescribeCompilationJob', 'sagemaker:StopCompilationJob',
          'sagemaker:DescribeLabelingJob',
          'sagemaker:CreateModel', 'sagemaker:DescribeModel', 'sagemaker:DeleteModel',
        ],
        resources: [
          `arn:aws:sagemaker:*:${this.account}:training-job/*`,
          `arn:aws:sagemaker:*:${this.account}:compilation-job/*`,
          `arn:aws:sagemaker:*:${this.account}:labeling-job/*`,
          `arn:aws:sagemaker:*:${this.account}:model/*`,
        ],
      })
    );
    this.groundTruthRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'sagemaker:ListTrainingJobs', 'sagemaker:ListCompilationJobs',
          'sagemaker:ListLabelingJobs', 'sagemaker:ListModels',
        ],
        // nosec: iam-resource-wildcard. The List* actions have no resource-level
        // permissions; every job and model action is scoped by type above.
        resources: ['*'],
      })
    );

    // Ground Truth ECR access for custom containers
    this.groundTruthRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'ecr:GetAuthorizationToken',
          'ecr:BatchCheckLayerAvailability',
          'ecr:GetDownloadUrlForLayer',
          'ecr:BatchGetImage',
        ],
        resources: ['*'],
      })
    );

    // Cross-Account S3 Access for Data Account
    // This enables Ground Truth labeling jobs and SageMaker training to read data
    // from a separate Data Account's S3 buckets
    if (dataAccountId && dataAccountBuckets.length > 0) {
      // Build resource ARNs for Data Account buckets
      const dataAccountBucketArns: string[] = [];
      const dataAccountObjectArns: string[] = [];
      
      for (const bucketName of dataAccountBuckets) {
        dataAccountBucketArns.push(`arn:aws:s3:::${bucketName}`);
        dataAccountObjectArns.push(`arn:aws:s3:::${bucketName}/*`);
      }

      // Read access to Data Account buckets for training data and images
      this.groundTruthRole.addToPolicy(
        new iam.PolicyStatement({
          sid: 'CrossAccountDataBucketRead',
          effect: iam.Effect.ALLOW,
          actions: [
            's3:GetObject',
            's3:GetObjectVersion',
            's3:GetObjectTagging',
            's3:ListBucket',
            's3:GetBucketLocation',
          ],
          resources: [...dataAccountBucketArns, ...dataAccountObjectArns],
        })
      );

      // Write access to Data Account buckets for labeling output
      // Ground Truth needs to write annotation results back to S3
      this.groundTruthRole.addToPolicy(
        new iam.PolicyStatement({
          sid: 'CrossAccountDataBucketWrite',
          effect: iam.Effect.ALLOW,
          actions: [
            's3:PutObject',
            's3:PutObjectTagging',
          ],
          resources: dataAccountObjectArns,
        })
      );

      new cdk.CfnOutput(this, 'DataAccountId', {
        value: dataAccountId,
        description: 'Data Account ID for cross-account S3 access',
      });

      new cdk.CfnOutput(this, 'DataAccountBuckets', {
        value: dataAccountBuckets.join(','),
        description: 'Data Account S3 buckets accessible by SageMaker',
      });
    }

    // Create the cross-account (or same-account) role
    this.role = new iam.Role(this, 'DDAPortalAccessRole', {
      roleName: 'DDAPortalAccessRole',
      description: 'Role for Defect Detection Application (DDA) to access UseCase Account resources',
      assumedBy: new iam.AccountPrincipal(portalAccountId),
      externalIds: externalId ? [externalId] : undefined,
      maxSessionDuration: cdk.Duration.hours(12),
    });

    // SageMaker Training permissions
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'SageMakerTraining',
        effect: iam.Effect.ALLOW,
        actions: [
          'sagemaker:CreateTrainingJob',
          'sagemaker:DescribeTrainingJob',
          'sagemaker:StopTrainingJob',
          'sagemaker:ListTrainingJobs',
          'sagemaker:AddTags',
        ],
        resources: [`arn:aws:sagemaker:*:${this.account}:training-job/*`],
      })
    );

    // SageMaker Compilation permissions
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'SageMakerCompilation',
        effect: iam.Effect.ALLOW,
        actions: [
          'sagemaker:CreateCompilationJob',
          'sagemaker:DescribeCompilationJob',
          'sagemaker:ListCompilationJobs',
          'sagemaker:StopCompilationJob',
        ],
        resources: [`arn:aws:sagemaker:*:${this.account}:compilation-job/*`],
      })
    );

    // SageMaker Algorithm access (AWS Marketplace)
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'SageMakerAlgorithm',
        effect: iam.Effect.ALLOW,
        actions: ['sagemaker:DescribeAlgorithm'],
        resources: [
          'arn:aws:sagemaker:*:865070037744:algorithm/computer-vision-defect-detection',
        ],
      })
    );

    // Ground Truth Labeling permissions
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'GroundTruthLabelingV2',
        effect: iam.Effect.ALLOW,
        actions: [
          'sagemaker:AddTags',
          'sagemaker:CreateLabelingJob',
          'sagemaker:DescribeLabelingJob',
          'sagemaker:ListLabelingJobs',
          'sagemaker:StopLabelingJob',
          'sagemaker:ListWorkteams',
        ],
        resources: [`arn:aws:sagemaker:*:${this.account}:labeling-job/*`],
      })
    );

    // Ground Truth Workteam permissions (ListWorkteams requires wildcard resource)
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'GroundTruthWorkteams',
        effect: iam.Effect.ALLOW,
        actions: ['sagemaker:ListWorkteams', 'sagemaker:DescribeWorkteam'],
        // nosec: iam-resource-wildcard — sagemaker:ListWorkteams does not
        // support resource-level permissions; sagemaker:DescribeWorkteam is
        // bundled here to describe the workteam(s) returned by that list call.
        // NOT one of the I1–I17 scanner findings; left on '*'.
        resources: ['*'],
      })
    );

    // S3 Data Access - Tag-based access for flexibility
    // Buckets must be tagged with 'dda-portal:managed' = 'true'
    // Resource Groups Tagging API - used to find buckets and Greengrass components with dda-portal:managed tag
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'ResourceTaggingAccess',
        effect: iam.Effect.ALLOW,
        actions: [
          'tag:GetResources',
          'tag:GetTagKeys',
          'tag:GetTagValues',
          'resourcegroupstaggingapi:GetResources',
          'resourcegroupstaggingapi:GetTagKeys',
          'resourcegroupstaggingapi:GetTagValues',
        ],
        resources: ['*'],
      })
    );

    // Bucket-level operations
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'S3BucketAccess',
        effect: iam.Effect.ALLOW,
        actions: [
          's3:ListBucket',
          's3:GetBucketLocation',
          's3:GetBucketVersioning',
          's3:GetBucketTagging',
          's3:CreateBucket',
          's3:PutBucketVersioning',
          's3:PutBucketEncryption',
          's3:PutBucketTagging',
        ],
        resources: ['arn:aws:s3:::*'],
        conditions: {
          StringEquals: {
            'aws:ResourceTag/dda-portal:managed': 'true',
          },
        },
      })
    );

    // Object-level operations
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'S3ObjectAccess',
        effect: iam.Effect.ALLOW,
        actions: [
          's3:GetObject',
          's3:PutObject',
          's3:DeleteObject',
        ],
        resources: ['arn:aws:s3:::*/*'],
        conditions: {
          StringEquals: {
            'aws:ResourceTag/dda-portal:managed': 'true',
          },
        },
      })
    );

    // SageMaker-managed buckets (always allowed)
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'S3SageMakerAccess',
        effect: iam.Effect.ALLOW,
        actions: [
          's3:GetObject',
          's3:PutObject',
          's3:DeleteObject',
          's3:ListBucket',
          's3:GetBucketLocation',
        ],
        resources: [
          'arn:aws:s3:::sagemaker-*',
          'arn:aws:s3:::sagemaker-*/*',
        ],
      })
    );

    // CloudWatch Logs
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'CloudWatchLogs',
        effect: iam.Effect.ALLOW,
        actions: [
          'logs:CreateLogGroup',
          'logs:CreateLogStream',
          'logs:PutLogEvents',
          'logs:GetLogEvents',
          'logs:DescribeLogStreams',
          'logs:FilterLogEvents',
        ],
        resources: [
          `arn:aws:logs:*:${this.account}:log-group:/aws/sagemaker/*`,
          `arn:aws:logs:*:${this.account}:log-group:/aws/lambda/*`,
        ],
      })
    );

    // CloudWatch Logs for Greengrass components
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'CloudWatchLogsGreengrass',
        effect: iam.Effect.ALLOW,
        actions: [
          'logs:DescribeLogGroups',
          'logs:DescribeLogStreams',
          'logs:GetLogEvents',
          'logs:FilterLogEvents',
        ],
        resources: ['*'], // DescribeLogGroups requires wildcard resource
      })
    );

    // Inference Results S3 Access
    // Allow portal to read inference results uploaded by devices
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'InferenceResultsAccess',
        effect: iam.Effect.ALLOW,
        actions: [
          's3:GetObject',
          's3:ListBucket',
          's3:GetBucketLocation',
        ],
        resources: [
          `arn:aws:s3:::dda-inference-results-${this.account}`,
          `arn:aws:s3:::dda-inference-results-${this.account}/*`,
        ],
      })
    );

    // Greengrass Components
    // Allows creating model components and shared components (dda-LocalServer)
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'GreengrassComponents',
        effect: iam.Effect.ALLOW,
        actions: [
          'greengrass:CreateComponentVersion',
          'greengrass:DescribeComponent',
          'greengrass:DeleteComponent',
          'greengrass:ListComponents',
          'greengrass:ListComponentVersions',
          'greengrass:GetComponent',
          'greengrass:GetComponentVersionArtifact',
          'greengrass:TagResource',
          'greengrass:UntagResource',
          'greengrass:ListTagsForResource',
        ],
        resources: [`arn:aws:greengrass:*:${this.account}:components:*`],
      })
    );

    // Greengrass Deployments - use wildcard to cover all deployment ARN patterns
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'GreengrassDeploymentsV4',
        effect: iam.Effect.ALLOW,
        actions: [
          'greengrass:CreateDeployment',
          'greengrass:GetDeployment',
          'greengrass:ListDeployments',
          'greengrass:CancelDeployment',
          'greengrass:TagResource',
          'greengrass:UntagResource',
        ],
        // nosec: iam-resource-wildcard — Greengrass v2 deployment actions have
        // limited resource-level support (deployment ARNs are not known at
        // policy-authoring time and CreateDeployment/ListDeployments do not
        // scope to a specific deployment). The grant is already bounded by an
        // aws:ResourceAccount Condition below. NOT one of the I1–I17 scanner
        // findings.
        resources: ['*'],
        conditions: {
          StringEquals: {
            'aws:ResourceAccount': this.account,
          },
        },
      })
    );

    // Greengrass Core Devices
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'GreengrassCoreDevices',
        effect: iam.Effect.ALLOW,
        actions: [
          'greengrass:ListCoreDevices',
          'greengrass:GetCoreDevice',
          'greengrass:ListInstalledComponents',
          'greengrass:ListEffectiveDeployments',
          'greengrass:ListTagsForResource',
        ],
        // nosec: iam-resource-wildcard — Greengrass v2 core-device actions have
        // limited resource-level support (ListCoreDevices is an account-scoped
        // list op; GetCoreDevice/ListInstalledComponents target devices whose
        // ARNs are not known at policy-authoring time). NOT one of the I1–I17
        // scanner findings; left on '*'.
        resources: ['*'],
      })
    );

    // IoT Things
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IoTThings',
        effect: iam.Effect.ALLOW,
        actions: [
          'iot:DescribeThing',
          'iot:ListThings',
          'iot:UpdateThing',
          'iot:ListThingGroupsForThing',
          'iot:AddThingToThingGroup',
          'iot:RemoveThingFromThingGroup',
          'iot:ListTagsForResource',
        ],
        resources: [`arn:aws:iot:*:${this.account}:thing/*`],
      })
    );

    // IoT Thing Groups
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IoTThingGroups',
        effect: iam.Effect.ALLOW,
        actions: [
          'iot:CreateThingGroup',
          'iot:DescribeThingGroup',
          'iot:UpdateThingGroup',
          'iot:DeleteThingGroup',
          'iot:ListThingGroups',
          'iot:ListThingsInThingGroup',
          'iot:AddThingToThingGroup',
          'iot:RemoveThingFromThingGroup',
          'iot:ListTagsForResource',
          'iot:TagResource',
          'iot:UntagResource',
        ],
        resources: [`arn:aws:iot:*:${this.account}:thinggroup/*`],
      })
    );

    // IoT Shadows
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IoTShadows',
        effect: iam.Effect.ALLOW,
        actions: [
          'iot:GetThingShadow',
          'iot:UpdateThingShadow',
          'iot:DeleteThingShadow',
        ],
        resources: [`arn:aws:iot:*:${this.account}:thing/*`],
      })
    );

    // IoT shadow size quota (static-camera-video-loop task 10): the Portal's
    // deployment path reads this account's "Maximum size of a JSON state
    // document" quota and carries it into ShadowManager's
    // shadowDocumentSizeLimitBytes. Read-only, scoped to that one quota.
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IoTShadowSizeQuotaRead',
        effect: iam.Effect.ALLOW,
        actions: ['servicequotas:GetServiceQuota'],
        resources: [`arn:aws:servicequotas:*:${this.account}:iotcore/L-A295A064`],
      })
    );

    // Device removal (DELETE /devices/{id}, the portal's devices.py): delete
    // a DDA-managed Greengrass core device. Conditioned on the
    // dda-portal:managed tag the portal's device list filters on, so core
    // devices outside DDA cannot be deleted through this role.
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'GreengrassCoreDeviceRemoval',
        effect: iam.Effect.ALLOW,
        actions: ['greengrass:DeleteCoreDevice'],
        resources: [`arn:aws:greengrass:*:${this.account}:coreDevices:*`],
        conditions: {
          StringEquals: { 'aws:ResourceTag/dda-portal:managed': 'true' },
        },
      })
    );

    // Device removal with delete_thing=true: take the device's AWS IoT
    // identity apart. Its certificates are deactivated, detached, and
    // deleted unless another thing shares them; its shadows are deleted
    // (DeleteThingShadow is granted above); then the thing is deleted.
    // DetachThingPrincipal and ListPrincipalThings authorize against the
    // certificate ARN.
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IoTThingRemoval',
        effect: iam.Effect.ALLOW,
        actions: [
          'iot:ListThingPrincipals',
          'iot:ListPrincipalThings',
          'iot:DetachThingPrincipal',
          'iot:UpdateCertificate',
          'iot:DeleteCertificate',
          'iot:ListNamedShadowsForThing',
          'iot:DeleteThing',
        ],
        resources: [
          `arn:aws:iot:*:${this.account}:thing/*`,
          `arn:aws:iot:*:${this.account}:cert/*`,
        ],
      })
    );

    // IoT Jobs - Greengrass CreateDeployment requires these as dependent actions.
    // iot:CreateJob needs both job/* and thing/* resources since the job targets a thing.
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IoTJobs',
        effect: iam.Effect.ALLOW,
        actions: [
          'iot:CreateJob',
          'iot:DescribeJob',
          // greengrass:ListEffectiveDeployments reads each job execution.
          'iot:DescribeJobExecution',
          'iot:UpdateJob',
          'iot:CancelJob',
          'iot:ListJobs',
        ],
        resources: [
          `arn:aws:iot:*:${this.account}:job/*`,
          `arn:aws:iot:*:${this.account}:thing/*`,
          `arn:aws:iot:*:${this.account}:thinggroup/*`,
        ],
      })
    );

    // IoT Endpoint - required for Greengrass CreateDeployment targeting individual things
    // Without this, Greengrass cannot call IoT Core services for the target thing
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IoTEndpoint',
        effect: iam.Effect.ALLOW,
        actions: [
          'iot:DescribeEndpoint',
        ],
        resources: ['*'],
      })
    );

    // IAM PassRole for SageMaker and Greengrass
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'IAMPassRole',
        effect: iam.Effect.ALLOW,
        actions: ['iam:PassRole'],
        resources: [
          `arn:aws:iam::${this.account}:role/*SageMaker*`,
          `arn:aws:iam::${this.account}:role/*Greengrass*`,
          `arn:aws:iam::${this.account}:role/*GroundTruth*`,
          `arn:aws:iam::${this.account}:role/DDASageMakerExecutionRole`,
        ],
        conditions: {
          StringEquals: {
            'iam:PassedToService': ['sagemaker.amazonaws.com', 'greengrass.amazonaws.com'],
          },
        },
      })
    );

    // ECR Access for container images
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'ECRAccess',
        effect: iam.Effect.ALLOW,
        actions: [
          'ecr:GetAuthorizationToken',
          'ecr:BatchCheckLayerAvailability',
          'ecr:GetDownloadUrlForLayer',
          'ecr:BatchGetImage',
        ],
        resources: ['*'],
      })
    );

    // Portal-managed stream camera credentials (rtsp-rtmp-stream-cameras,
    // Requirements 5.3, 5.8, 5.9, 6.6). The Camera_Registry keeps one secret
    // per device and camera source under a dedicated prefix in this account,
    // and withdraws, restores, or schedules deletion of it. Write-only:
    // GetSecretValue is deliberately NOT granted, so the Portal can never
    // read a credential back. Devices read their own secrets through the
    // DDAStreamCameraCredentialRead policy the Portal writes on their
    // token-exchange role (statement below).
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'StreamCameraCredentialWrite',
        effect: iam.Effect.ALLOW,
        actions: [
          'secretsmanager:CreateSecret',
          'secretsmanager:PutSecretValue',
          'secretsmanager:UpdateSecretVersionStage',
          'secretsmanager:DescribeSecret',
          'secretsmanager:DeleteSecret',
          'secretsmanager:RestoreSecret',
          'secretsmanager:TagResource',
        ],
        resources: [
          `arn:aws:secretsmanager:*:${this.account}:secret:dda-portal/stream-camera-credentials/*`,
        ],
      })
    );

    // The inline policies the Portal owns on the devices' token-exchange
    // role: DDAStreamCameraCredentialRead (each thing reads only its own
    // stream camera secrets, through ${credentials-iot:ThingName},
    // Requirement 6.7) and DDAWorkflowTuningSampleAccess
    // (quality-prompt-tuning). Both are written get-then-put, idempotently.
    // Station Quick Setup also writes the setup_station.sh inline policies
    // through this grant (backend/functions/token_exchange_role.py).
    // Inline policies on that one role only: no attach, create, or PassRole.
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: 'DeviceRoleInlinePolicyGrants',
        effect: iam.Effect.ALLOW,
        actions: ['iam:GetRolePolicy', 'iam:PutRolePolicy'],
        resources: [`arn:aws:iam::${this.account}:role/GreengrassV2TokenExchangeRole`],
      })
    );

    this.roleArn = this.role.roleArn;

    // Camera registry shadow-report forwarding (camera-registry-sync)
    // The Edge_Sync_Agent reports each device's Camera_Source inventory into
    // the dda-camera-registry named shadow. This IoT topic rule forwards
    // every shadow /update/documents event to the Portal account's
    // dda-portal-camera-shadow-reports SQS queue (the portal side carries the
    // matching cross-account queue policy), where the Portal_Sync_Service
    // Lambda ingests it into the Camera_Registry.
    const cameraShadowReportQueueName = 'dda-portal-camera-shadow-reports';
    const cameraShadowReportQueueArn = `arn:aws:sqs:${region}:${portalAccountId}:${cameraShadowReportQueueName}`;
    const cameraShadowReportQueueUrl = `https://sqs.${region}.amazonaws.com/${portalAccountId}/${cameraShadowReportQueueName}`;

    // Only create the fixed-name camera-shadow rule/role when this use-case
    // account is NOT the portal account. In the single-account topology the
    // ComputeStack provisions the equivalent rule
    // (dda_camera_registry_shadow_documents_portal), and creating these
    // fixed-name copies there would collide. Deploy-time condition (not a
    // synth-time if): keeps the synthesized IAM statements identical for the
    // security preservation baselines and stays correct even when the synth
    // environment does not resolve the account.
    const cameraShadowCrossAccountCondition = new cdk.CfnCondition(
      this, 'CameraShadowCrossAccountCondition', {
        expression: cdk.Fn.conditionNot(
          cdk.Fn.conditionEquals(portalAccountId, cdk.Aws.ACCOUNT_ID)
        ),
      }
    );

    const cameraShadowRuleRole = new iam.Role(this, 'CameraShadowRuleRole', {
      roleName: 'DDACameraShadowRuleRole',
      description: 'Role for the dda-camera-registry shadow IoT topic rule to deliver shadow documents events to the DDA Portal shadow-report queue',
      assumedBy: new iam.ServicePrincipal('iot.amazonaws.com'),
    });

    cameraShadowRuleRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'SendCameraShadowReports',
        effect: iam.Effect.ALLOW,
        actions: ['sqs:SendMessage'],
        resources: [cameraShadowReportQueueArn],
      })
    );

    const cameraRegistryShadowRule = new iot.CfnTopicRule(this, 'CameraRegistryShadowRule', {
      ruleName: 'dda_camera_registry_shadow_documents',
      topicRulePayload: {
        // topic(3) is the thing name in $aws/things/{thing}/shadow/...
        sql: "SELECT *, topic(3) AS thing_name FROM '$aws/things/+/shadow/name/dda-camera-registry/update/documents'",
        awsIotSqlVersion: '2016-03-23',
        ruleDisabled: false,
        description: 'Forward dda-camera-registry shadow documents events to the DDA Portal camera shadow-report queue',
        actions: [
          {
            sqs: {
              queueUrl: cameraShadowReportQueueUrl,
              roleArn: cameraShadowRuleRole.roleArn,
              useBase64: false,
            },
          },
        ],
      },
    });

    // Attach the cross-account condition to exactly the three fixed-name
    // resources; the CameraShadowReportQueueArn output below stays
    // unconditional (its value is a plain derived string, not a resource
    // reference).
    (cameraShadowRuleRole.node.defaultChild as iam.CfnRole)
      .cfnOptions.condition = cameraShadowCrossAccountCondition;
    (cameraShadowRuleRole.node.findChild('DefaultPolicy').node.defaultChild as iam.CfnPolicy)
      .cfnOptions.condition = cameraShadowCrossAccountCondition;
    cameraRegistryShadowRule.cfnOptions.condition = cameraShadowCrossAccountCondition;

    new cdk.CfnOutput(this, 'CameraShadowReportQueueArn', {
      value: cameraShadowReportQueueArn,
      description: 'Portal SQS queue receiving dda-camera-registry shadow documents events',
    });

    // Workflow debug mode (workflow-debug-mode design §6.1, §9): the
    // cross-account copy of the debug ingest rule. Devices of a use case in
    // this account publish their debug records on dda/debug/+/+/+; the rule
    // invokes the Portal account's ingest function through the alias named
    // after this account (acct-<this account>), which the Portal's resource
    // policy authorizes for iot.amazonaws.com of this account. The Lambda
    // action carries no role (it is authorized by that alias policy); the
    // only role is the error action's, writing rule errors to a log group in
    // this account. Deploy-time condition like the camera-shadow block: in
    // the single-account topology the Portal's WorkflowDebugStack provisions
    // the equivalent rule (dda_dbg_ingest_portal) and these fixed-name copies
    // would collide; the synthesized IAM statements stay identical for the
    // security preservation baselines.
    const debugCrossAccountCondition = new cdk.CfnCondition(
      this, 'DebugCrossAccountCondition', {
        expression: cdk.Fn.conditionNot(
          cdk.Fn.conditionEquals(portalAccountId, cdk.Aws.ACCOUNT_ID)
        ),
      }
    );

    const debugRuleErrorLogGroup = new logs.LogGroup(this, 'DebugRuleErrorLogGroup', {
      logGroupName: '/dda/workflow-debug/rule-errors',
      retention: logs.RetentionDays.TWO_WEEKS,
      removalPolicy: cdk.RemovalPolicy.RETAIN,
    });

    const debugRuleErrorRole = new iam.Role(this, 'DebugRuleErrorRole', {
      roleName: 'DDADebugRuleErrorRole',
      description: 'Error-action role of the dda_dbg_ingest IoT topic rule (writes rule errors to CloudWatch Logs in this account)',
      assumedBy: new iam.ServicePrincipal('iot.amazonaws.com', {
        conditions: {
          StringEquals: { 'aws:SourceAccount': this.account },
          ArnLike: { 'aws:SourceArn': `arn:aws:iot:${region}:${this.account}:rule/dda_dbg_*` },
        },
      }),
    });

    debugRuleErrorRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'WriteDebugRuleErrors',
        effect: iam.Effect.ALLOW,
        actions: ['logs:CreateLogStream', 'logs:DescribeLogStreams', 'logs:PutLogEvents'],
        resources: [`arn:aws:logs:${region}:${this.account}:log-group:/dda/workflow-debug/rule-errors:*`],
      })
    );

    const debugIngestRule = new iot.CfnTopicRule(this, 'DebugIngestRule', {
      ruleName: 'dda_dbg_ingest',
      topicRulePayload: {
        sql: DEBUG_RULE_SQL,
        awsIotSqlVersion: '2016-03-23',
        ruleDisabled: false,
        description: 'Deliver dda/debug records of this account\'s devices to the DDA Portal workflow debug ingest alias',
        actions: [
          {
            lambda: {
              functionArn: `arn:aws:lambda:${region}:${portalAccountId}:function:dda-portal-workflow-debug-ingest:acct-${this.account}`,
            },
          },
        ],
        errorAction: {
          cloudwatchLogs: {
            logGroupName: debugRuleErrorLogGroup.logGroupName,
            roleArn: debugRuleErrorRole.roleArn,
          },
        },
      },
    });

    // Attach the cross-account condition to exactly the four fixed-name
    // debug resources.
    (debugRuleErrorRole.node.defaultChild as iam.CfnRole)
      .cfnOptions.condition = debugCrossAccountCondition;
    (debugRuleErrorRole.node.findChild('DefaultPolicy').node.defaultChild as iam.CfnPolicy)
      .cfnOptions.condition = debugCrossAccountCondition;
    (debugRuleErrorLogGroup.node.defaultChild as logs.CfnLogGroup)
      .cfnOptions.condition = debugCrossAccountCondition;
    debugIngestRule.cfnOptions.condition = debugCrossAccountCondition;

    // Workflow telemetry dashboards (workflow-telemetry-dashboards design
    // §6.1, §14.2): the cross-account copy of the telemetry ingest rule.
    // Devices of a use case in this account publish their summaries, events
    // and live-frame notices on dda/telemetry/+/+/+; the rule invokes the
    // Portal account's telemetry ingest function through the alias named
    // after this account (acct-<this account>). The Lambda action carries no
    // role (the alias resource policy authorizes iot.amazonaws.com of this
    // account); the only role is the error action's, writing rule errors to a
    // log group in this account. Deploy-time condition like the two blocks
    // above: in the single-account topology the Portal's TelemetryStack
    // provisions the equivalent rule (dda_tel_ingest_portal).
    const telemetryCrossAccountCondition = new cdk.CfnCondition(
      this, 'TelemetryCrossAccountCondition', {
        expression: cdk.Fn.conditionNot(
          cdk.Fn.conditionEquals(portalAccountId, cdk.Aws.ACCOUNT_ID)
        ),
      }
    );

    const telemetryRuleErrorLogGroup = new logs.LogGroup(this, 'TelemetryRuleErrorLogGroup', {
      logGroupName: '/dda/telemetry/rule-errors',
      retention: logs.RetentionDays.TWO_WEEKS,
      removalPolicy: cdk.RemovalPolicy.RETAIN,
    });

    const telemetryRuleErrorRole = new iam.Role(this, 'TelemetryRuleErrorRole', {
      roleName: 'DDATelemetryRuleErrorRole',
      description: 'Error-action role of the dda_tel_ingest IoT topic rule (writes rule errors to CloudWatch Logs in this account)',
      assumedBy: new iam.ServicePrincipal('iot.amazonaws.com', {
        conditions: {
          StringEquals: { 'aws:SourceAccount': this.account },
          ArnLike: { 'aws:SourceArn': `arn:aws:iot:${region}:${this.account}:rule/dda_tel_*` },
        },
      }),
    });

    telemetryRuleErrorRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'WriteTelemetryRuleErrors',
        effect: iam.Effect.ALLOW,
        actions: ['logs:CreateLogStream', 'logs:DescribeLogStreams', 'logs:PutLogEvents'],
        resources: [`arn:aws:logs:${region}:${this.account}:log-group:/dda/telemetry/rule-errors:*`],
      })
    );

    const telemetryIngestRule = new iot.CfnTopicRule(this, 'TelemetryIngestRule', {
      ruleName: 'dda_tel_ingest',
      topicRulePayload: {
        sql: TELEMETRY_RULE_SQL,
        awsIotSqlVersion: '2016-03-23',
        ruleDisabled: false,
        description: 'Deliver dda/telemetry messages of this account\'s devices to the DDA Portal workflow telemetry ingest alias',
        actions: [
          {
            lambda: {
              functionArn: `arn:aws:lambda:${region}:${portalAccountId}:function:dda-portal-telemetry-ingest:acct-${this.account}`,
            },
          },
        ],
        errorAction: {
          cloudwatchLogs: {
            logGroupName: telemetryRuleErrorLogGroup.logGroupName,
            roleArn: telemetryRuleErrorRole.roleArn,
          },
        },
      },
    });

    // Attach the cross-account condition to exactly the four fixed-name
    // telemetry resources.
    (telemetryRuleErrorRole.node.defaultChild as iam.CfnRole)
      .cfnOptions.condition = telemetryCrossAccountCondition;
    (telemetryRuleErrorRole.node.findChild('DefaultPolicy').node.defaultChild as iam.CfnPolicy)
      .cfnOptions.condition = telemetryCrossAccountCondition;
    (telemetryRuleErrorLogGroup.node.defaultChild as logs.CfnLogGroup)
      .cfnOptions.condition = telemetryCrossAccountCondition;
    telemetryIngestRule.cfnOptions.condition = telemetryCrossAccountCondition;

    // The live-frame sweep of the telemetry maintenance function (dashboards
    // design §12.4, §14.2): deletes frames older than 23 h under
    // dda-telemetry/live/ of the default Results_Bucket, through the
    // live-expiry session policy. Unconditional, like the shared statements.
    this.role.addToPolicy(
      new iam.PolicyStatement({
        sid: TELEMETRY_LIVE_FRAME_EXPIRY_SID,
        effect: iam.Effect.ALLOW,
        actions: ['s3:DeleteObject'],
        resources: [`arn:aws:s3:::dda-inference-results-${this.account}/dda-telemetry/live/*`],
      })
    );

    // The read-only statements the telemetry and debug Portal functions need
    // on this role in every topology (workflow-telemetry-dashboards design
    // §14.2; workflow-debug-mode §9): the images readiness check reads the
    // default Results_Bucket's lifecycle configuration and versioning, and
    // the readiness checklist reads the two convention rules.
    addTelemetrySharedStatements(this.role, this.account);

    // Cross-Account EventBridge Forwarding
    // Forward SageMaker events to Portal Account for real-time status updates
    const enableEventBridgeForwarding = props.enableEventBridgeForwarding !== false;
    
    if (enableEventBridgeForwarding && portalAccountId !== cdk.Stack.of(this).account) {
      // Create IAM role for EventBridge to send events cross-account
      const eventBridgeRole = new iam.Role(this, 'EventBridgeCrossAccountRole', {
        roleName: 'DDAEventBridgeCrossAccountRole',
        description: 'Role for EventBridge to forward SageMaker events to Portal Account',
        assumedBy: new iam.ServicePrincipal('events.amazonaws.com'),
      });

      // Allow putting events to Portal Account's default event bus
      eventBridgeRole.addToPolicy(
        new iam.PolicyStatement({
          effect: iam.Effect.ALLOW,
          actions: ['events:PutEvents'],
          resources: [`arn:aws:events:*:${portalAccountId}:event-bus/default`],
        })
      );

      // Target: Portal Account's default event bus
      const portalEventBus = events.EventBus.fromEventBusArn(
        this,
        'PortalEventBus',
        `arn:aws:events:${cdk.Stack.of(this).region}:${portalAccountId}:event-bus/default`
      );

      // Rule 1: Forward SageMaker Training Job State Changes
      const trainingStateChangeRule = new events.Rule(this, 'ForwardTrainingStateChange', {
        ruleName: 'dda-forward-training-state-change',
        description: 'Forward SageMaker training job state changes to Portal Account',
        eventPattern: {
          source: ['aws.sagemaker'],
          detailType: ['SageMaker Training Job State Change'],
          detail: {
            TrainingJobStatus: ['Completed', 'Failed', 'Stopped'],
          },
        },
      });

      trainingStateChangeRule.addTarget(
        new targets.EventBus(portalEventBus, {
          role: eventBridgeRole,
        })
      );

      // Rule 2: Forward SageMaker Compilation Job State Changes
      const compilationStateChangeRule = new events.Rule(this, 'ForwardCompilationStateChange', {
        ruleName: 'dda-forward-compilation-state-change',
        description: 'Forward SageMaker compilation job state changes to Portal Account',
        eventPattern: {
          source: ['aws.sagemaker'],
          detailType: ['SageMaker Compilation Job State Change'],
          detail: {
            CompilationJobStatus: ['COMPLETED', 'FAILED', 'STOPPED'],
          },
        },
      });

      compilationStateChangeRule.addTarget(
        new targets.EventBus(portalEventBus, {
          role: eventBridgeRole,
        })
      );

      new cdk.CfnOutput(this, 'EventBridgeForwardingEnabled', {
        value: 'true',
        description: 'Cross-account EventBridge forwarding is enabled',
      });
    }

    // Outputs
    new cdk.CfnOutput(this, 'RoleArn', {
      value: this.role.roleArn,
      description: 'ARN of the DDA Portal access role',
      exportName: 'DDAPortalAccessRoleArn',
    });

    new cdk.CfnOutput(this, 'RoleName', {
      value: this.role.roleName,
      description: 'Name of the DDA Portal access role',
    });

    if (externalId) {
      new cdk.CfnOutput(this, 'ExternalId', {
        value: externalId,
        description: 'External ID for assuming the role',
      });
    }

    new cdk.CfnOutput(this, 'PortalAccountId', {
      value: portalAccountId,
      description: 'Portal Account ID that can assume this role',
    });

    new cdk.CfnOutput(this, 'SageMakerExecutionRoleArn', {
      value: this.groundTruthRole.roleArn,
      description: 'ARN of the SageMaker execution role',
      exportName: 'DDASageMakerExecutionRoleArn',
    });

    new cdk.CfnOutput(this, 'GreengrassDevicePolicyArn', {
      value: this.greengrassDevicePolicy.managedPolicyArn,
      description: 'ARN of the policy to attach to GreengrassV2TokenExchangeRole during device provisioning',
      exportName: 'DDAGreengrassDevicePolicyArn',
    });

    new cdk.CfnOutput(this, 'ComponentBucketName', {
      value: componentBucketName,
      description: 'Portal Account S3 bucket containing shared component artifacts',
    });

    new cdk.CfnOutput(this, 'ModelArtifactsBucketAccess', {
      value: modelArtifactsBucket 
        ? `${modelArtifactsBucket} + dda-* and *-dda-* patterns`
        : 'dda-* and *-dda-* patterns',
      description: 'S3 buckets Greengrass devices can access for model artifacts',
    });

    // Stack version for upgrade tracking
    new cdk.CfnOutput(this, 'StackVersion', {
      value: STACK_VERSION,
      description: 'Version of the UseCase Account stack',
      exportName: 'DDAUseCaseStackVersion',
    });
  }
}
