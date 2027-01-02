/**
 * Type definitions for Edge CV Portal
 */

// Type-only: the llama.cpp types live beside the vLLM ones in the API client.
import type {
  LlamaCppFitCheckResult,
  LlamaCppGgufSummary,
  LlamaCppModelSource,
} from '../services/api';

export interface User {
  user_id: string;
  email: string;
  username: string;
  role: UserRole;
  is_super_user: boolean;
  use_cases?: UseCase[];
}

export type UserRole = 'PortalAdmin' | 'UseCaseAdmin' | 'DataScientist' | 'Operator' | 'Viewer' | 'DataLabeler';

export interface S3Bucket {
  name: string;
  creation_date?: string | null;
  region?: string;
  // Use-case bucket configuration (spec: portal-usecase-bucket-config,
  // design §5.5 / §10.1). Advisory marking from GET /s3-buckets: `eligible`
  // is true when the bucket carries the dda-portal:managed=true tag the
  // server requires before a use case can configure or allow it;
  // `portal_created` when the portal created it. Tag discovery is regional,
  // so the server decides again when the use case is created.
  eligible?: boolean;
  portal_created?: boolean;
}

export interface UseCase {
  usecase_id: string;
  name: string;
  description?: string;
  account_id: string;
  s3_bucket: string;
  s3_prefix?: string;
  cross_account_role_arn: string;
  sagemaker_execution_role_arn: string;
  external_id: string;
  owner: string;
  cost_center?: string;
  default_device_group?: string;
  created_at: number;
  updated_at: number;
  tags?: Record<string, string>;
  // Data Account fields (optional - for separate data storage)
  data_account_id?: string;
  data_account_role_arn?: string;
  data_account_external_id?: string;
  data_s3_bucket?: string;
  data_s3_prefix?: string;
  // Use-case bucket configuration (spec: portal-usecase-bucket-config,
  // design §5.1 / §10.1). `additional_s3_buckets` is the stored list a
  // UseCaseAdmin allows next to the configured buckets; `allowed_s3_buckets`
  // is the computed union GET /usecases/{id} returns (configured + additional,
  // the portal's own buckets excluded). Every S3 access the portal performs
  // for the use case is bound to this set.
  additional_s3_buckets?: string[];
  allowed_s3_buckets?: string[];
  // VLM/LLM Anomaly Tuning Sample_Export settings (spec:
  // quality-prompt-tuning, Requirements 2.1, 2.9). Absent ⇒ export
  // disabled / the 30-day default retention.
  tuning_sample_export?: boolean;
  tuning_sample_retention_days?: number;
  // Shared components provisioning
  shared_components_provisioned?: boolean;
  shared_components?: {
    components: Array<{
      component_name: string;
      version?: string;
      platform?: string;
      status: 'shared' | 'failed' | 'already_exists';
      error?: string;
      message?: string;
    }>;
    status?: string;
    message?: string;
  };
}

/**
 * Per-model entry of the `dda-model-status` reported shadow document
 * (spec: model-gpu-fallback-visibility, design Decision 4). The document
 * comes from a device and may be partial — every field is optional.
 */
export interface ModelProviderStatus {
  status?: string | null;
  runtime?: string | null;
  gpuRequested?: boolean | null;
  gpuActive?: boolean | null;
}

/**
 * Reported `dda-model-status` shadow document, attached by the portal
 * backend to the single-device GET as the additive `model_status` field.
 * Null/absent means "no information" (Decision 6) — the portal renders
 * exactly as before this field existed.
 */
export interface DeviceModelStatus {
  models?: Record<string, ModelProviderStatus | null> | null;
  gpuDegraded?: boolean | null;
  gpuChainModels?: number | null;
  gpuActiveModels?: number | null;
  updatedAt?: string | null;
  /** Set while the device reports a Standstill: a power transition of its
   *  GPU that does not end, during which its models that need the GPU are
   *  unavailable, until the device is rebooted. `since` is the UTC time at
   *  which the transition was first read, and `runtimeStatus` is the GPU's
   *  power status, `suspending` or `resuming`. Null/absent: the device
   *  reports none (spec: rainier-vl-engine-support, design DD19). */
  gpuStandstill?: {
    since?: string | null;
    runtimeStatus?: string | null;
  } | null;
}

export interface Device {
  device_id: string;
  usecase_id: string;
  thing_name: string;
  thing_arn?: string;
  thing_type?: string;
  status: string;
  last_status_update?: string;
  last_heartbeat?: number;
  greengrass_version?: string;
  platform?: string;
  architecture?: string;
  /** UseCaseAdmin-designated Test_Device flag (Devices table). */
  test_device?: boolean;
  /** Portal-recorded DDA Target_Architecture (Devices table), checked by
   *  the deployment architecture gates. Null/absent fails closed. */
  target_architecture?: string | null;
  /** Reported `dda-model-status` shadow document (additive; null/absent =
   *  no information — spec: model-gpu-fallback-visibility). */
  model_status?: DeviceModelStatus | null;
  attributes?: Record<string, string>;
  tags?: Record<string, string>;
  installed_components?: InstalledComponent[];
  deployments?: DeviceDeployment[];
  // Legacy fields for backward compatibility
  components?: ComponentInfo[];
  storage_used?: number;
  storage_total?: number;
  camera_status?: string;
  metadata?: Record<string, any>;
  created_at?: number;
  updated_at?: number;
}

export interface InstalledComponent {
  componentName: string;
  componentVersion: string;
  lifecycleState: string;
  lifecycleStateDetails?: string;
  isRoot: boolean;
  lastStatusChangeTimestamp?: string;
  lastInstallationSource?: string;
  lastReportedTimestamp?: string;
}

export interface DeviceDeployment {
  deploymentId: string;
  deploymentName?: string;
  iotJobId?: string;
  iotJobArn?: string;
  targetArn?: string;
  coreDeviceExecutionStatus: string;
  reason?: string;
  creationTimestamp?: string;
  modifiedTimestamp?: string;
}

export interface ComponentInfo {
  name: string;
  version: string;
  status: string;
}

export interface ApiResponse<T> {
  data?: T;
  error?: string;
  message?: string;
}

export interface Model {
  model_id: string;
  usecase_id: string;
  name: string;
  version: string;
  stage: 'candidate' | 'staging' | 'production';
  training_job_id: string;
  dataset_manifest_id: string;
  metrics: Record<string, number>;
  component_arns: Record<string, string>; // target -> arn
  deployed_devices: string[];
  created_by: string;
  created_at: number;
  promoted_at?: number;
  promoted_by?: string;
  // Present for llama.cpp records only (llamacpp-engine-support): the
  // resolved source, the summary of the GGUF headers (null when they were
  // not read) and the Fit_Check evaluated from them.
  model_source?: LlamaCppModelSource | null;
  gguf_summary?: LlamaCppGgufSummary | null;
  fit_check?: LlamaCppFitCheckResult;
}

export interface CompilationJob {
  target: string;
  compilation_job_name: string;
  compilation_job_arn: string;
  // 'ERROR' is a transient poll fault: the job's true status is unknown and it
  // will be re-polled. It is not a terminal state.
  // Uppercase values come verbatim from SageMaker Neo (STARTING/STOPPING
  // included) and the event writer's normalization; mixed-case values come
  // from the training-job API ('Stopping' included) and start time.
  status: 'InProgress' | 'Completed' | 'Failed' | 'Stopping' | 'Stopped' | 'STARTING' | 'INPROGRESS' | 'COMPLETED' | 'FAILED' | 'STOPPING' | 'STOPPED' | 'ERROR';
  compiled_model_s3?: string;
  failure_reason?: string;
  error?: string;
  // False when the start call itself failed and no live job exists to poll.
  job_started?: boolean;
  // Last status-lookup (describe) failure recorded by the poller; distinct
  // from `error` / `failure_reason`, which carry the originating reason.
  poll_error?: string;
  // Name of the step that failed when the job never started
  // (e.g. 'start_onnx_export_job').
  failed_step?: string;
  created_at?: number;
  completed_at?: number;
}

export interface PackagedComponent {
  target: string;
  component_package_s3?: string;
  status: 'packaged' | 'failed';
  error?: string;
}

export interface GreengrassComponent {
  component_name: string;
  component_version: string;
  component_arn: string;
  target_architecture: string;
  status: 'creating' | 'active' | 'failed';
  created_at: number;
  deployment_count: number;
}

// Shape written by the publish handler (greengrass_publish.publish_component)
// onto the training job's `published_components` field — one entry per target,
// all sharing the version of the most recent publish.
export interface PublishedComponent {
  target: string;
  platform?: string;
  component_name: string;
  component_version: string;
  component_arn?: string;
  status: 'published' | 'failed';
  error?: string;
}

export type CompilationStatus = 'not-started' | 'in-progress' | 'completed' | 'failed' | 'partial';

export interface TrainingJob {
  training_id: string;
  usecase_id: string;
  model_name: string;
  model_version: string;
  dataset_manifest_s3: string;
  algorithm_uri: string;
  hyperparameters: Record<string, any>;
  instance_type: string;
  training_job_arn: string;
  status: 'Pending' | 'InProgress' | 'Completed' | 'Failed' | 'Stopped';
  progress?: number;
  metrics: Record<string, number>;
  artifact_s3: string;
  created_by: string;
  created_at: number;
  completed_at?: number;
  logs_url?: string;
  compilation_jobs?: CompilationJob[];
  compilation_status?: CompilationStatus;
  packaged_components?: PackagedComponent[];
  greengrass_components?: GreengrassComponent[];
  published_components?: PublishedComponent[];
  /** 'classification' | 'segmentation' | '*-robust' | 'object_detection' | 'instance_segmentation' | 'vllm' ... */
  model_type?: string;
  /** Absent for SageMaker-trained records (defaults to 'trained'); 'imported' | 'vllm' otherwise. */
  source?: 'trained' | 'imported' | 'vllm' | string;
  /** 'onnx' for portal-trained Object Detection / Instance Segmentation jobs (no Neo compilation). */
  runtime?: string;
  /** Detection_Record_Fields written by training.py for object_detection / instance_segmentation jobs. */
  detection?: {
    detection_arch?: string;
    network_input_width?: number;
    network_input_height?: number;
    class_names?: string[];
    num_classes?: number;
    score_threshold?: number;
    iou_threshold?: number;
    preserve_aspect?: boolean;
    // RF-DETR-Seg (rfdetr-seg-support Req 5.5)
    rfdetr_seg_size?: string;
    mask_threshold?: number;
    output_mode?: 'instance' | 'semantic' | string;
    [key: string]: unknown;
  };
  /**
   * Imported records (Smart Import / Model Import): the validator's metadata
   * (`framework` 'PYTORCH' | 'ONNX', `pt_file` / `model_file`, input shape)
   * plus `fine_tunable` (rfdetr-training-and-transfer-learning Req 7): the
   * kept training checkpoint when the import was an ultralytics `.pt` or an
   * RF-DETR `.pth`, `null` for ONNX / TorchScript / state_dict imports.
   */
  metadata?: {
    framework?: string;
    pt_file?: string;
    model_file?: string;
    model_type?: string;
    fine_tunable?: {
      arch: 'yolo' | 'rf_detr' | 'rf_detr_seg' | string;
      kind?: string;
      checkpoint_s3?: string;
      class_names?: string[] | null;
      num_classes?: number | null;
    } | null;
    [key: string]: unknown;
  };
}

export interface LabelingJob {
  job_id: string;
  usecase_id: string;
  name: string;
  manifest_s3: string;
  output_s3: string;
  task_type: 'ObjectDetection' | 'Classification' | 'Segmentation' | 'InstanceSegmentation';
  images_count: number;
  labeled_count: number;
  status: 'pending' | 'in_progress' | 'completed' | 'failed';
  progress_percent: number;
  ground_truth_job_arn: string;
  workforce_type: string;
  created_by: string;
  created_at: number;
  completed_at?: number;
  output_manifest_s3_uri?: string;
  console_url?: string;
  worker_portal_url?: string;
}

export interface S3Dataset {
  prefix: string;
  image_count: number;
  last_modified: number;
}

export interface Deployment {
  deployment_id: string;
  usecase_id: string;
  component_arn: string;
  component_version: string;
  target_devices: string[];
  target_groups: string[];
  rollout_strategy: 'all-at-once' | 'canary' | 'percentage';
  rollout_config?: RolloutConfig;
  status: 'pending' | 'in_progress' | 'completed' | 'failed' | 'rolled_back';
  device_statuses: Record<string, string>;
  greengrass_deployment_id: string;
  created_by: string;
  created_at: number;
  completed_at?: number;
}

export interface RolloutConfig {
  canarySize?: number;
  canaryPercentage?: number;
  failureThreshold?: number;
}

export interface Config {
  apiUrl: string;
  userPoolId: string;
  userPoolClientId: string;
  region: string;
}

// Greengrass Component Types
export interface Component {
  arn: string;
  component_name: string;
  latest_version: ComponentVersion;
  description: string;
  publisher: string;
  creation_timestamp: string;
  status: string;
  platforms: ComponentPlatform[];
  tags: Record<string, string>;
  component_type: string;
  deployment_info: ComponentDeploymentInfo;
  model_name?: string;
  training_job_id?: string;
  created_by_portal?: boolean;
}

export interface ComponentVersion {
  arn: string;
  componentName: string;
  componentVersion: string;
  creationTimestamp: string;
  description?: string;
  status: string;
  platforms: ComponentPlatform[];
}

export interface ComponentPlatform {
  name?: string;
  attributes?: Record<string, string>;
}

export interface ComponentDeploymentInfo {
  total_deployments: number;
  active_deployments: number;
  deployed_devices: string[];
  device_count: number;
}

export interface ComponentDetails {
  arn: string;
  component_name: string;
  description: string;
  publisher: string;
  creation_timestamp: string;
  status: string;
  platforms: ComponentPlatform[];
  tags: Record<string, string>;
  component_type: string;
  deployment_info: ComponentDeploymentInfo;
  versions: ComponentVersion[];
  recipe: ComponentRecipe;
  model_name?: string;
  training_job_id?: string;
  created_by_portal?: boolean;
}

export interface ComponentRecipe {
  RecipeFormatVersion: string;
  ComponentName: string;
  ComponentVersion: string;
  ComponentType: string;
  ComponentPublisher?: string;
  ComponentConfiguration?: {
    DefaultConfiguration?: Record<string, any>;
  };
  ComponentDependencies?: Record<string, ComponentDependency>;
  Manifests?: ComponentManifest[];
  Lifecycle?: Record<string, any>;
}

export interface ComponentDependency {
  VersionRequirement: string;
  DependencyType: string;
}

export interface ComponentManifest {
  Platform: ComponentPlatform;
  Lifecycle?: Record<string, ComponentLifecycleStep>;
  Artifacts?: ComponentArtifact[];
}

export interface ComponentLifecycleStep {
  Script?: string;
  Timeout?: number;
  requiresPrivilege?: boolean;
  runWith?: {
    posixUser?: string;
    windowsUser?: string;
  };
}

export interface ComponentArtifact {
  Uri: string;
  Digest?: string;
  Algorithm?: string;
  Unarchive?: string;
  Permission?: {
    Read?: string;
    Execute?: string;
  };
}
