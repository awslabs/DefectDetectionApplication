/**
 * API service for making HTTP requests to the backend
 */
import { getConfig } from '../config';
import { UseCase, Device, User, UserRole, S3Bucket } from '../types';
import type { Capture } from '../components/ResultsViewer';
import type {
  NodeTypeDescriptor,
  TestDataset,
  TestDatasetCompletedFile,
  TestDatasetUploadInitiation,
  WorkflowDefinition,
  WorkflowGenerationResult,
  WorkflowSummary,
  WorkflowTestRun,
  WorkflowTestRunDetail,
  WorkflowValidationRun,
  WorkflowValidationStatus,
} from '../pages/workflows/types';
import type {
  CameraMutationResponse,
  CameraSourceMutationBody,
  DeviceCameraConflictsResponse,
  DeviceCamerasResponse,
  StaticImagePinStatusResponse,
  StaticImagePinSubmitResponse,
  StaticImageUploadUrlResponse,
  StaticVideoPinStatusResponse,
  StaticVideoPinSubmitResponse,
  StaticVideoUploadUrlResponse,
  StaticVideoValidationSubmitResponse,
} from '../pages/workflows/cameraReference';
import type { CameraBindingContext } from '../pages/deployments/cameraBindings';
import type {
  BuildBranchesResponse,
  BuildJob,
  BuildJobsPage,
  BuildLogsPage,
  SubmitBuildRequest,
  SubmitBuildResponse,
} from '../pages/builds/types';
import type {
  CreateSyntheticSessionBody,
  SyntheticApprovalBody,
  SyntheticGenerateBody,
  SyntheticGenerateResponse,
  SyntheticIntegrateResponse,
  SyntheticModelsResponse,
  SyntheticPromptTemplateResponse,
  SyntheticRetrainBody,
  SyntheticSession,
  SyntheticSessionDetailResponse,
  SyntheticSessionSummary,
} from '../pages/synthetic/types';
import type {
  CreateDebugSessionBody,
  CreateDebugSessionResponse,
  DebugConsoleLinkResponse,
  DebugErrorBody,
  DebugImageUrlResponse,
  DebugLogQuery,
  DebugLogResponse,
  DebugSession,
  ListDebugSessionsResponse,
  StopDebugSessionResponse,
} from '../pages/debug/types';
import type {
  ClipMediaResponse,
  ClipsQuery,
  CreateDashboardBody,
  Dashboard,
  DashboardClipsResponse,
  DashboardEventsResponse,
  DashboardNowResponse,
  DashboardSeriesResponse,
  DashboardWriteResponse,
  DeleteDashboardResponse,
  EventsQuery,
  GetDashboardResponse,
  ListDashboardsResponse,
  LiveFrameResponse,
  LiveLeaseResponse,
  PatchDashboardBody,
  SeriesQuery,
  TelemetryErrorBody,
  TelemetryRejections,
  TelemetrySchemasResponse,
  TelemetrySettingsResponse,
  TelemetrySettingsUpdate,
  TelemetrySettingsUpdateResponse,
  TelemetryTemplatesResponse,
} from '../pages/telemetry/types';
import type {
  ApplyCandidateBody,
  ApplyCandidateResponse,
  CancelScoreRunResponse,
  CandidatePreviewResponse,
  CreateTuningSessionBody,
  CreateTuningSessionResponse,
  DeleteTuningCandidateResponse,
  DeleteTuningSessionResponse,
  ListScoreRunOutcomesParams,
  ListTuningSamplesParams,
  ListTuningSamplesResponse,
  RefreshTuningSessionResponse,
  ScoreRunDiffResponse,
  ScoreRunOutcomesResponse,
  ScoreRunResponse,
  SetSelectionResponse,
  SetTuningLabelsBody,
  SetTuningLabelsResponse,
  StartScoreRunBody,
  StartScoreRunResponse,
  SyntheticNegativesResponse,
  TuningCandidateBody,
  TuningCandidateResponse,
  TuningOverviewResponse,
  TuningSessionResponse,
} from '../pages/workflow-tuning/types';
import { groupDetectionBaseModels } from '../utils/detectionBaseModels';
import { beginRequest, endRequest } from './loadingBus';
import { fetchAuthSession } from 'aws-amplify/auth';
import { redirectToLogin } from './sessionRedirect';

/**
 * Error thrown for API failures. Workflow Manager endpoints use the
 * structured error envelope {error: {code, message, details}}; `code`
 * and `details` are carried through so callers can act on them (e.g.
 * the deployment ids of a rejected workflow delete, Requirement 5.6).
 */
export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status?: number,
    public readonly code?: string,
    public readonly details?: Record<string, unknown>
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

/**
 * Typed refusal of the workflow debug routes (workflow-debug-mode design
 * §7.2, §12). The debug API answers the simple envelope
 * `{error, error_code, remedy?, ...detail keys}`, which `request` turns into
 * an `ApiError` whose `details` is the whole body; the debug methods re-throw
 * it as this class so callers can branch on `errorCode` (for example
 * `registry_enforcement_required`), show the `remedy`, and honour
 * `retryAfterMs` of a 429 `log_read_throttled`. The client never retries a
 * 429 by itself: the tail backs off and the download pauses (design §8).
 */
export class DebugApiError extends Error {
  readonly status: number | undefined;
  readonly errorCode: string | undefined;
  readonly remedy: string | undefined;
  readonly retryAfterMs: number | undefined;
  readonly body: Partial<DebugErrorBody>;

  constructor(message: string, status: number | undefined, body: Partial<DebugErrorBody>) {
    super(message);
    this.name = 'DebugApiError';
    this.status = status;
    this.body = body;
    this.errorCode = typeof body.error_code === 'string' ? body.error_code : undefined;
    this.remedy = typeof body.remedy === 'string' ? body.remedy : undefined;
    this.retryAfterMs =
      typeof body.retry_after_ms === 'number' && Number.isFinite(body.retry_after_ms)
        ? body.retry_after_ms
        : undefined;
  }

  /** True for a 429 `log_read_throttled` (design §10.1). */
  get isRateLimited(): boolean {
    return this.status === 429;
  }

  /**
   * Wraps the error `request` threw for a debug route. An `ApiError` carries
   * the parsed body in `details`; any other error is returned unchanged.
   */
  static from(err: unknown): unknown {
    if (err instanceof DebugApiError) return err;
    if (err instanceof ApiError) {
      const body = (err.details ?? {}) as Partial<DebugErrorBody>;
      return new DebugApiError(err.message, err.status, body);
    }
    return err;
  }
}

/** Type guard for the debug routes' typed refusal. */
export function isDebugApiError(err: unknown): err is DebugApiError {
  return err instanceof DebugApiError;
}

/**
 * Typed refusal of the workflow telemetry routes
 * (workflow-telemetry-dashboards design §11.2, §17). The telemetry API answers
 * the simple envelope `{error, error_code, remedy?, field?, ...detail keys}`
 * with lowercase codes (the Portal-wide 403 `INSUFFICIENT_PERMISSIONS` is the
 * one upper-case exception); `request` turns it into an `ApiError` whose
 * `details` is the whole body, and the telemetry methods re-throw it as this
 * class so the tiles can branch on `errorCode` (`registry_enforcement_required`,
 * `telemetry_disabled`, `live_viewing_limit`, `live_capacity_reached`,
 * `range_too_long`, `device_not_recorded`, …) and show the `remedy`.
 */
export class TelemetryApiError extends Error {
  readonly status: number | undefined;
  readonly errorCode: string | undefined;
  readonly remedy: string | undefined;
  readonly field: string | undefined;
  readonly reason: string | undefined;
  readonly body: Partial<TelemetryErrorBody>;

  constructor(message: string, status: number | undefined, body: Partial<TelemetryErrorBody>) {
    super(message);
    this.name = 'TelemetryApiError';
    this.status = status;
    this.body = body;
    this.errorCode = typeof body.error_code === 'string' ? body.error_code : undefined;
    this.remedy = typeof body.remedy === 'string' ? body.remedy : undefined;
    this.field = typeof body.field === 'string' ? body.field : undefined;
    this.reason = typeof body.reason === 'string' ? body.reason : undefined;
  }

  /** True for a 409 `registry_enforcement_required` (design §11.3). */
  get isEnforcementRequired(): boolean {
    return this.errorCode === 'registry_enforcement_required';
  }

  /**
   * Wraps the error `request` threw for a telemetry route. An `ApiError`
   * carries the parsed body in `details`; any other error is returned unchanged.
   */
  static from(err: unknown): unknown {
    if (err instanceof TelemetryApiError) return err;
    if (err instanceof ApiError) {
      const body = (err.details ?? {}) as Partial<TelemetryErrorBody>;
      return new TelemetryApiError(err.message, err.status, body);
    }
    return err;
  }
}

/** Type guard for the telemetry routes' typed refusal. */
export function isTelemetryApiError(err: unknown): err is TelemetryApiError {
  return err instanceof TelemetryApiError;
}

// Use-case bucket configuration API types (spec:
// portal-usecase-bucket-config, design §5.3, §5.5, §10.1).

/** Response of PUT /usecases/{id} with additional_s3_buckets_add / _remove. */
/**
 * The record of a reference file uploaded for a Bedrock Inference node
 * (workflow_reference_files.py): `line` is what the node's
 * `reference_payload_path` carries, `fileName` the name it was uploaded
 * under (shown in the editor only).
 */
export interface ReferenceFileRecord {
  schema: number;
  /** `{sha256}.{ext}` */
  name: string;
  /** `upload://{sha256}.{ext}` */
  line: string;
  sha256: string;
  ext: string;
  kind: 'image' | 'document';
  /** `jpeg` or `png` for an image, else the document format. */
  format: string;
  bytes: number;
  width?: number;
  height?: number;
  fileName: string;
  uploadedBy: string;
  uploadedAt: number;
}

/** The answer of POST /workflows/{id}/reference-files/upload-url. */
export interface ReferenceFileUploadUrlResponse {
  uploadUrl: string;
  /** Headers the PUT must send: the signed `x-amz-expected-bucket-owner`. */
  uploadHeaders: Record<string, string>;
  stagingKey: string;
  expiresInSeconds: number;
  maxBytes: number;
}

export interface UsecaseBucketUpdateResponse {
  message: string;
  added: string[];
  already_present: string[];
  removed: string[];
  not_present: string[];
  /** The computed allowed set after the write (configured + additional). */
  allowed_s3_buckets: string[];
  /** Registration_Report of every bucket attached by this request. */
  registration?: RegistrationReport;
}

// Registration_Report (spec: portal-authorization-and-iam-scoping, design
// I5 "The Attach_Step"): what the portal found when it attached a bucket.
/** One attached bucket's report. */
export interface BucketRegistration {
  /** The bucket carries dda-portal:managed=true. */
  tagged: boolean;
  /** ABAC is on for the bucket ('unknown' when it could not be read). */
  abac_enabled: boolean | 'unknown';
  /** The portal's role reached the bucket after the attach. */
  iam_reachable: boolean;
  /** What to do so the portal can use the bucket; null when nothing is needed. */
  remedy: string | null;
}
/** Bucket name → report, for every bucket a request attached ({} when none). */
export type RegistrationReport = Record<string, BucketRegistration>;

/** The bucket entry POST /s3-buckets answers with (201). */
export interface CreatedS3Bucket extends S3Bucket {
  portal_created: true;
  /** Tag keys written on the bucket (dda-portal:*). */
  tags: string[];
  abac: 'enabled' | 'failed';
  /** Registration_Report fields of the created bucket (design I5). */
  tagged?: boolean;
  abac_enabled?: boolean | 'unknown';
  iam_reachable?: boolean;
  remedy?: string | null;
  /** True when the bucket was also added to the given use case. */
  added_to_usecase: boolean;
  /** Present when `usecase_id` was given and the add did not happen. */
  add_error?: {
    error_code: 'usecase_not_found' | 'bucket_not_eligible' | 'usecase_update_failed';
    reason?: string;
    remedy: string;
  };
}

/** One entry of GET /users/me/usecases. */
export interface MyUsecaseEntry {
  usecase_id: string;
  name?: string;
  description?: string;
  owner?: string;
  /** The caller's role on this use case as the RBAC manager resolves it. */
  user_role: UserRole | null;
  created_at?: number;
  account_id?: string;
}

export interface MyUsecasesResponse {
  usecases: MyUsecaseEntry[];
  total_count: number;
  is_super_user: boolean;
}

// Code_Assistant API types (custom-node-code-assist).

/**
 * Runtime entry-point contract of the node type being edited. `plugin_source`
 * (custom-node-source-lifecycle 5.9) covers the non-Python files of a
 * Plugin_Scaffold: the complete replacement content of one file.
 */
export type CodeAssistContract =
  | 'process_frame'
  | 'process_frame_or_handle'
  | 'frame_hook'
  | 'produce_frame'
  | 'plugin_source';

/** Error material attached to a code-assist request (custom-node-source-lifecycle 5). */
export interface CodeAssistDiagnostics {
  kind: 'build' | 'simulation' | 'user';
  /** The failing Target_Architecture for build diagnostics. */
  architecture?: string;
  /** At most 16 KiB; the panel keeps the tail and flags truncation. */
  text: string;
  truncated?: boolean;
}

/** One `POST /code-assist` request body. */
export interface CodeAssistRequest {
  usecase_id: string;
  surface: 'workflow-builder' | 'node-designer';
  contract: CodeAssistContract;
  /** 1..4,000 chars with at least one non-whitespace character. */
  prompt: string;
  /** Present iff the editor holds a non-whitespace character (2.6, 2.10). */
  current_code?: string;
  context?: {
    nodeType?: string;
    parameters?: { name: string; param_type: string; description?: string }[];
    /** Source_Editor multi-file context (custom-node-source-lifecycle 5.6). */
    active_file?: string;
    files?: Record<string, string>;
    file_paths?: string[];
    kind?: 'scaffold' | 'generated' | 'imported';
  };
  diagnostics?: CodeAssistDiagnostics;
}

/** Successful code-assist result; nothing is persisted server-side. */
export interface CodeAssistResponse {
  code: string;
  notes: string;
  model_id: string;
  contract: CodeAssistContract;
  /** The Source_Tree file the code applies to (node-designer surface, 5.7). */
  target_file?: string;
}

// User admin types (portal-user-manager).

/**
 * One Cognito account as returned by `GET /api/v1/admin/users`
 * (portal-user-manager Requirement 2.1). `role` is the Portal_Role from
 * the `custom:role` attribute (default `Viewer`); `user_status` is the
 * Cognito status (e.g. CONFIRMED, FORCE_CHANGE_PASSWORD); `edge_capable`
 * is true when a credential verifier has been captured for the account,
 * making it usable for local edge login.
 */
export interface AdminAccount {
  username: string;
  email: string;
  email_verified: boolean;
  role: string;
  user_status: string;
  enabled: boolean;
  edge_capable: boolean;
}

/** Response of `GET /api/v1/admin/users` (user_admin.py). */
export interface AdminUsersResponse {
  users: AdminAccount[];
  total_count: number;
}

/**
 * One edge device row of `GET /api/v1/admin/edge-sync/devices`
 * (portal-user-manager Requirement 7.4): the devices table joined with
 * the `dda-portal-account-sync` sync-state table. `lastSyncStatus` /
 * `lastSyncAt` are absent for devices that have never been synced;
 * `failureReason` accompanies a `failed` status (e.g. "device
 * unreachable").
 */
export interface EdgeSyncDevice {
  device_id: string;
  lastSyncStatus?: 'pending' | 'in_progress' | 'success' | 'failed' | null;
  /** Epoch milliseconds of the last successful sync. */
  lastSyncAt?: number | null;
  pendingChanges?: boolean;
  failureReason?: string | null;
}

// Build infrastructure configuration types
// (portal-build-fleet-and-workflow-gates Requirement 9).

/**
 * Effective build infrastructure configuration as returned by
 * `GET /build-config`: stored values merged over the documented defaults
 * (arm64 m6g.4xlarge, x86_64 m6i.4xlarge, 100 GB, us-east-1, 4 h,
 * spot off, source_ref null = repository default branch).
 */
export interface BuildInfrastructureConfig {
  arm64_instance_type: string;
  x86_64_instance_type: string;
  volume_size_gb: number;
  region: string;
  max_runtime_hours: number;
  use_spot_for_ephemeral: boolean;
  /** null means "the repository's default branch". */
  source_ref: string | null;
  /**
   * Operator-controlled repository the submission form defaults to
   * (build-source-selection Req 1.5); the documented default is the
   * DDA repository.
   */
  default_repository: string;
  /**
   * Organization-wide default Ubuntu flavor applied when a launch
   * omits `ubuntu_flavor` (ubuntu-pro-build-servers Req 6.1, 6.2);
   * the documented default is `standard`.
   */
  ubuntu_flavor?: BuildServerUbuntuFlavor;
}

/**
 * One per-parameter rejection from `PUT /build-config`
 * (CONFIG_INVALID `details.errors`, Requirement 9.5): the failed
 * validation rule, the invalid parameter, and a user-readable message.
 */
export interface BuildConfigValidationError {
  rule: string;
  parameter?: string;
  message: string;
}

/** One applied change recorded by `PUT /build-config` (Requirement 9.4). */
export interface BuildConfigChange {
  parameter: string;
  prior_value: unknown;
  new_value: unknown;
}

/**
 * Partial configuration update for `PUT /build-config`. Values are sent
 * as entered (the backend validates and rejects atomically with
 * per-parameter errors); null reverts a field to its documented default.
 */
export type BuildInfrastructureConfigUpdate = Partial<
  Record<keyof BuildInfrastructureConfig, string | number | boolean | null>
>;

/** Response of `GET /api/v1/admin/edge-sync/devices` (user_admin.py). */
export interface EdgeSyncDevicesResponse {
  devices: EdgeSyncDevice[];
  count: number;
}

// Build fleet types (portal-build-fleet-and-workflow-gates).

/**
 * EC2 lifecycle state of a Dedicated_Build_Server — exactly the six
 * states of Requirement 6.1.
 */
export type BuildServerLifecycleState =
  | 'pending'
  | 'running'
  | 'stopping'
  | 'stopped'
  | 'shutting-down'
  | 'terminated';

/** CPU architecture of a Dedicated_Build_Server (Requirement 6.5). */
export type BuildServerArchitecture = 'arm64' | 'x86_64';

/**
 * Ubuntu LTS release of a Dedicated_Build_Server host: 22.04 is the
 * default (existing behavior); 24.04 (noble) is the JetPack 7 (JP7)
 * build host and is arm64 only (jetpack7-support design §10).
 */
export type BuildServerUbuntuVersion = '22.04' | '24.04';

/**
 * Ubuntu flavor of a Dedicated_Build_Server (ubuntu-pro-build-servers):
 * `pro` is Ubuntu Pro (extended security maintenance), `standard` the
 * regular Ubuntu server offering.
 */
export type BuildServerUbuntuFlavor = 'pro' | 'standard';

/**
 * Marker of an accepted fleet action that has not yet reached its
 * expected lifecycle state (build_fleet.py, Requirement 6.11). The
 * dispatcher reports the action failed when `deadline` (epoch ms)
 * passes before `expected_state` is observed.
 */
export interface BuildServerPendingAction {
  action: 'launch' | 'start' | 'stop' | 'terminate';
  requested_by: string;
  /** Epoch milliseconds. */
  requested_at: number;
  /** Epoch milliseconds; 10 minutes after the action was accepted. */
  deadline: number;
  expected_state: BuildServerLifecycleState;
}

/**
 * One Dedicated_Build_Server as returned by `GET /build-servers`
 * (build_fleet.py, Requirement 6.1): name, instance identifier,
 * instance type, CPU architecture, lifecycle state (reconciled live
 * against EC2), the running Build_Job when one exists, and the time of
 * the last state change.
 */
export interface BuildServer {
  server_id: string;
  name: string;
  instance_id: string;
  instance_type: string;
  cpu_architecture: BuildServerArchitecture;
  /**
   * Ubuntu release the server was launched with; absent on servers
   * launched before the JP7 (24.04) option existed — those are 22.04
   * hosts.
   */
  ubuntu_version?: BuildServerUbuntuVersion;
  /**
   * Effective Ubuntu flavor; the backend reports 'standard' for servers
   * launched before flavor selection existed (ubuntu-pro-build-servers
   * Req 3.3, 4.4).
   */
  ubuntu_flavor?: BuildServerUbuntuFlavor;
  lifecycle_state: BuildServerLifecycleState;
  /** Present iff a Build_Job is currently running on the server. */
  running_build_job_id?: string | null;
  /** Epoch milliseconds of the last lifecycle state change. */
  last_state_change_at?: number | null;
  pending_action?: BuildServerPendingAction | null;
  created_by?: string;
  created_at?: number;
  terminated_at?: number | null;
}

/** Response of `GET /build-servers` (build_fleet.py). */
export interface BuildServersResponse {
  servers: BuildServer[];
}

// vLLM model registration types (vllm-triton-inference).

/**
 * One validation finding from `POST /api/v1/models/vllm` (model_import.py,
 * Requirements 1.1/1.9/1.10/1.11): a 400 response carries the complete
 * finding list, each naming the offending field and value.
 */
export interface VllmRegistrationFinding {
  field: string;
  value: unknown;
  reason: string;
}

/** One engine setting of `GET /api/v1/models/vllm/engine-spec`. */
export interface VllmEngineSettingSpec {
  default: string | number | boolean | Record<string, number>;
  type: 'string' | 'number' | 'integer' | 'boolean' | 'object';
  accepted_values?: string[];
  /** Sub-keys an `object` setting accepts (e.g. `limit_mm_per_prompt`). */
  accepted_keys?: string[];
  range?: string;
  description: string;
}

/** Response of `GET /api/v1/models/vllm/engine-spec` (model_import.py). */
export interface VllmEngineSpec {
  description: string;
  settings: Record<string, VllmEngineSettingSpec>;
  source: {
    description: string;
    huggingface_model_id: { type: string; format: string; example: string };
    s3_model_artifact: { type: string; format: string; example: string };
  };
}

/**
 * The publish write-back map on a vLLM_Model_Record
 * (greengrass_publish.py task 4.2): carries the component identity and
 * the supported Target_Architecture set shown on the model detail view
 * (Requirement 3.8).
 */
export interface VllmPublishedComponent {
  component_name: string;
  component_version: string;
  supported_architectures: string[];
  runtime: string;
  component_arns: Record<string, string>;
  published_at: number;
}

// vLLM engine-configuration types (vllm-sizing-and-packaging-errors).

/**
 * The resolved Engine_Configuration stored on a vLLM_Model_Record
 * (dtype, gpu_memory_utilization, max_model_len, tensor_parallel_size,
 * enforce_eager). Returned on the model detail response (Requirement 1.2)
 * and by the engine-configuration update endpoint (Requirement 2.4).
 */
export type VllmEngineConfiguration = Record<
  string,
  string | number | boolean | Record<string, number>
>;

/**
 * One per-architecture finding of a preflight Fit_Check evaluation.
 *
 * The first five fields are the ORIGINAL contract and are unchanged in name
 * and type. Everything below them is the ADDITIVE term breakdown behind
 * `fits` that `vllm_fit_check.FitFinding` gained in
 * `jp6-vllm-kv-cache-oom-regression` (design Decision 2, File 7), declared
 * **optional** on purpose: findings serialized before that change omit the
 * fields entirely, and every existing consumer reads only `message` — which
 * already states each term with its number — so absence must keep rendering
 * exactly as today (Requirements 2.1, 2.3, 3.1).
 */
export interface VllmFitCheckFinding {
  arch: string;
  fits: boolean;
  budget_bytes: number;
  required_bytes: number;
  message: string;
  /** Estimated on-GPU weight size charged against the budget. */
  weights_bytes?: number;
  /** Estimated PyTorch activation/profiling peak — an ESTIMATE, not measured. */
  activation_bytes?: number;
  /** Serving-margin floor reserved for the KV cache. */
  kv_floor_bytes?: number;
  /** Memory co-resident consumers hold on the shared (unified) device. */
  co_tenancy_bytes?: number;
  /**
   * Ceiling on `gpu_memory_utilization` for this architecture; `null` when
   * no cap is known (the backend omits rather than invents one).
   */
  fraction_cap?: number | null;
  /** Effective `limit_mm_per_prompt.image` the activation term scales with. */
  images_per_prompt?: number;
  /** Which conditions failed: `'budget'` | `'co_tenancy'`. */
  failed_conditions?: string[];
  /** Soft warnings on a verdict: `'thin_margin'` | `'near_cap'`. */
  warnings?: string[];
}

/**
 * Non-blocking Fit_Check result carried on registration and
 * engine-configuration update responses (Requirements 3.4, 3.5).
 */
export interface VllmFitCheckResult {
  status: 'passed' | 'warnings' | 'unverified';
  estimate: {
    total_bytes: number;
    method: string;
    detail: string;
  } | null;
  findings: VllmFitCheckFinding[];
  message?: string;
}

/**
 * Response of `PUT /api/v1/models/vllm/{training_id}/engine-configuration`
 * (model_import.py update_vllm_engine_configuration): the complete updated
 * configuration, a re-package/publish notice, and a fit-check result
 * (Requirements 2.4, 3.5). A 400 rejection carries the finding list as
 * `details.findings` on the thrown ApiError (Requirement 2.2).
 */
export interface VllmEngineConfigurationUpdateResponse {
  training_id: string;
  engine_configuration: VllmEngineConfiguration;
  notice: string;
  fit_check: VllmFitCheckResult;
}

// llama.cpp model types (llamacpp-engine-support).

/** One engine setting of `GET /api/v1/models/llamacpp/engine-spec`. */
export interface LlamaCppEngineSettingSpec {
  /** `null` for a setting that has no value unless one is given. */
  default: number | null;
  type: 'integer';
  /** True for a setting that accepts `null` as well as an integer. */
  nullable?: boolean;
  range: string;
  description: string;
}

/** Response of `GET /api/v1/models/llamacpp/engine-spec` (model_import.py). */
export interface LlamaCppEngineSpec {
  description: string;
  settings: Record<string, LlamaCppEngineSettingSpec>;
  source: {
    description: string;
    huggingface_repo: { type: string; format: string; example: string };
    revision: { type: string; format: string; default: string };
    model_file: { type: string; format: string; example: string };
    mmproj_file: { type: string; format: string; example: string };
  };
}

/**
 * The Engine_Configuration of a llama.cpp record (`ctx_size`,
 * `image_min_tokens`, `image_max_tokens`, `cache_ram_mib`,
 * `target_gpu_memory_mib`). Every setting is an integer, and
 * `image_max_tokens` and `target_gpu_memory_mib` may be `null`. Returned on
 * the model detail response and by the engine-configuration update
 * (Requirements 10.6, 10.7). A form sends text that is not an integer as it
 * was typed, so that the API answers with the finding for that setting.
 */
export type LlamaCppEngineConfiguration = Record<string, number | string | null>;

/** One file of the Model_File_Set of a llama.cpp record (Requirement 10.4). */
export interface LlamaCppModelFile {
  /** `model` for a model file or a shard of a split model, `mmproj` for the vision projector. */
  role: string;
  path: string;
  size: number;
  sha256: string;
}

/**
 * The resolved source of a llama.cpp record (model_import.py
 * resolve_llamacpp_source, Requirements 10.2 to 10.4): the repository, the
 * revision as it was asked for, the commit it was resolved to, and the files
 * at that commit, the model files in shard order and then the projector.
 */
export interface LlamaCppModelSource {
  huggingface_repo: string;
  requested_revision: string;
  /** The commit id that `requested_revision` was resolved to. */
  revision: string;
  files: LlamaCppModelFile[];
}

/**
 * The summary of the GGUF headers of a llama.cpp record's model files
 * (llamacpp_fit_check.py): the sizes that the Fit_Check adds up. A value
 * that is not known is left out.
 */
export interface LlamaCppGgufSummary {
  architecture?: string;
  trained_context?: number;
  gpu_weights_bytes?: number;
  host_resident_bytes?: number;
  host_resident_small_bytes?: number;
  mmproj_bytes?: number;
  kv_bytes_per_token?: number;
  kv_source?: string;
}

/**
 * The finding of a llama.cpp Fit_Check (llamacpp_fit_check.py,
 * Requirement 11.3): whether the model fits the GPU it is sized for, with
 * the terms behind `fits`. `message` states every term with its number.
 */
export interface LlamaCppFitCheckFinding {
  /** `x86_64_nvidia`. */
  arch: string;
  /** `required_bytes <= budget_bytes`. */
  fits: boolean;
  /** `target_gpu_memory_mib` in bytes, times the GPU fraction cap. */
  budget_bytes: number;
  /** The GPU requirement: the sum of the four terms below. */
  required_bytes: number;
  gpu_weights_bytes: number;
  mmproj_bytes: number;
  /** The KV cache for `ctx_size` tokens. */
  kv_bytes: number;
  overhead_bytes: number;
  /** The host requirement, stated and not compared with anything. */
  host_required_bytes: number;
  /** `measured` | `upper-bound`. */
  kv_source: string;
  /** `'thin_margin'` on a finding that fits with less than 1 GiB spare. */
  warnings: string[];
  message: string;
}

/**
 * Fit_Check result of a llama.cpp record, with the top-level keys of
 * `VllmFitCheckResult`. Carried on the registration response, on the model
 * detail response and on the engine-configuration update response
 * (Requirements 10.9, 11.3, 11.4). `passed` and `warnings` hold one finding;
 * `unverified` holds none, and `message` says why.
 */
export interface LlamaCppFitCheckResult {
  status: 'passed' | 'warnings' | 'unverified';
  estimate: {
    /** The GPU requirement, or `null` when it could not be computed. */
    total_bytes: number | null;
    /** `gguf-headers`. */
    method: string;
    /** The files whose headers were read, or why none was. */
    detail: string;
  };
  findings: LlamaCppFitCheckFinding[];
  message: string;
}

/**
 * Response of `PUT /api/v1/models/llamacpp/{training_id}/engine-configuration`
 * (model_import.py update_llamacpp_engine_configuration): the complete
 * updated configuration, a re-package/publish notice, and the fit-check
 * result (Requirements 10.7, 10.9). A 400 rejection carries the finding list
 * as `details.findings` on the thrown ApiError.
 */
export interface LlamaCppEngineConfigurationUpdateResponse {
  training_id: string;
  engine_configuration: LlamaCppEngineConfiguration;
  notice: string;
  fit_check: LlamaCppFitCheckResult;
}

// Station Quick Setup types (station-quick-setup).

/** Lifecycle state of a Device_Registration (Setup_Status). */
export type SetupStatus =
  | 'pending'
  | 'in_progress'
  | 'completed'
  | 'expired'
  | 'failed';

/**
 * The portal-side record of a pending Station as returned by the
 * device-registration routes (station-quick-setup Requirements 1.1, 6.3).
 * Token material is never included — only the token expiry is surfaced.
 */
export interface DeviceRegistration {
  registration_id: string;
  usecase_id: string;
  device_name: string;
  device_group: string;
  status: SetupStatus;
  created_by: string;
  created_at: number;
  updated_at: number;
  /** Epoch seconds; <= creation/regeneration time + 90 min. */
  token_expires_at: number;
  /** Present when status is `failed`; truncated to <=1024 chars. */
  error_summary?: string;
}

/** Body of `POST /device-registrations` (Requirement 1.1). */
export interface RegisterDeviceInput {
  device_name: string;
  device_group: string;
  usecase_id: string;
}

/**
 * Response of `POST /device-registrations` and
 * `POST /device-registrations/{id}/command`: the persisted registration
 * plus the one-line Setup_Command embedding the Setup_Token and the token
 * expiry (station-quick-setup Requirements 2.1, 2.5).
 */
export interface RegistrationWithCommand {
  registration: DeviceRegistration;
  setup_command: string;
  token_expires_at: number;
}

/** Response of `GET /device-registrations` (Requirement 6.3). */
export interface DeviceRegistrationsResponse {
  registrations: DeviceRegistration[];
  count: number;
}

/** Response of `DELETE /devices/{id}` (devices.py delete_device). */
export interface DeleteDeviceResponse {
  deleted: boolean;
  device_id: string;
  usecase_id: string;
  delete_thing: boolean;
  thing_deleted: boolean;
  certificates_deactivated: string[];
  certificates_deleted: string[];
  shadows_deleted: string[];
  /** Portal rows removed per kind of record. */
  portal_records_deleted?: {
    device_record: number;
    camera_registry: number;
    account_sync: number;
    registrations: number;
  };
  /** Non-fatal clean-up problems (e.g. a certificate shared with another thing). */
  warnings: string[];
}

/**
 * Response of `GET /device-registrations/thing-groups`: existing IoT Thing
 * Group names from the Use_Case account for Device_Group selection
 * (station-quick-setup Requirement 1.7).
 */
export interface ThingGroupsResponse {
  thing_groups: string[];
  count: number;
}

// DDA labeling types (dda-data-labeling).

/** One Labeling_Team member (dda-data-labeling Requirement 3.8). */
export interface LabelingTeamMember {
  user_id: string;
  email: string;
  added_at?: number;
  added_by?: string;
}

/**
 * One Labeling_Team as returned by `GET /labeling-teams?usecase_id=`,
 * including the current member list with identities and emails
 * (dda-data-labeling Requirement 3.8).
 */
export interface LabelingTeam {
  team_id: string;
  usecase_id: string;
  team_name: string;
  members: LabelingTeamMember[];
  created_at?: number;
  created_by?: string;
}

/**
 * Per-member submitted/remaining counts on a DDA job detail
 * (dda-data-labeling Requirement 11.2).
 */
export interface LabelingMemberProgress {
  user_id: string;
  email?: string;
  submitted: number;
  remaining: number;
}

/**
 * A terminally failed notification recipient recorded on the job
 * (dda-data-labeling Requirement 6.4).
 */
export interface LabelingNotificationFailure {
  email: string;
  reason: string;
}

/**
 * One job row of `GET /labeler/jobs`: a job in which the caller holds at
 * least one unsubmitted Task_Assignment, with submitted/remaining counts
 * (dda-data-labeling Requirements 2.4, 7.10).
 */
export interface LabelerJobSummary {
  job_id: string;
  job_name: string;
  task_type: string;
  label_set: string[];
  submitted_count: number;
  remaining_count: number;
  withheld_count?: number;
  instructions?: string;
}

/** A classless-or-classed region/box of a Pre_Label or annotation. */
export interface DdaBoundingBox {
  /** Label_Set class; null for unclassified SAM proposals. */
  class: string | null;
  left: number;
  top: number;
  width: number;
  height: number;
  /**
   * Region_Score — optional worker-reported confidence carried on
   * grounded-sam preview result payloads for display beside the class name
   * (grounded-sam-prompt-tuning-preview Requirement 5.3). Absent on every
   * other payload; no existing consumer reads it.
   */
  score?: number;
}

/** RLE-encoded mask region keyed to a Label_Set class. */
export interface DdaMaskRegion {
  /** Label_Set class; null for unclassified SAM proposals. */
  class: string | null;
  /**
   * Run-length-encoded bitmap of the region as the backend's canonical
   * space-separated counts string (column-major, starting with the
   * zero-run) — e.g. "4 1 4". This is the shape the submit validator
   * requires and the SAM pre-label worker produces; the LLM auto-label
   * backend likewise writes and validates a string.
   */
  rle: string;
  /**
   * Region_Score — optional worker-reported confidence carried on
   * grounded-sam preview result payloads for display beside the class name
   * (grounded-sam-prompt-tuning-preview Requirement 5.3). Absent on every
   * other payload; no existing consumer reads it.
   */
  score?: number;
}

/**
 * One object instance of an InstanceSegmentation annotation
 * (rfdetr-seg-support Requirement 2.2): its mask as the canonical RLE
 * string at source resolution and the tight box derived from it. The box
 * is advisory on submissions — the server recomputes it from the RLE.
 */
export interface DdaInstance {
  /** Label_Set class; null for an unclassified sam proposal. */
  class: string | null;
  /** Canonical_RLE of the instance mask (space-separated counts). */
  rle: string;
  /** Tight bounding box derived from `rle`, in image pixels. */
  box?: { left: number; top: number; width: number; height: number };
}

/**
 * Modality-tagged annotation payload used for both Pre_Labels returned by
 * the labeler APIs and submissions sent to `POST /labeler/tasks/{id}/submit`
 * (dda-data-labeling Requirements 7.3–7.5, 7.7, 8.3).
 */
export interface DdaAnnotation {
  /**
   * The job's labeling modality ('Classification' | 'Segmentation' |
   * 'ObjectDetection' | 'InstanceSegmentation'). Required on submissions:
   * the server rejects any annotation whose modality does not match the
   * job's task type.
   */
  modality?: string;
  /** Binary_Classification selection: 'normal' | 'anomaly'. */
  label?: string;
  /** Object_Detection boxes (pixel coordinates within image bounds). */
  boxes?: DdaBoundingBox[];
  /** Semantic_Segmentation regions (RLE-encoded, label-indexed). */
  regions?: DdaMaskRegion[];
  /**
   * Instance_Segmentation instances, one RLE mask per object
   * (rfdetr-seg-support Requirement 2.2).
   */
  instances?: DdaInstance[];
  /**
   * Image bounds for ObjectDetection and InstanceSegmentation
   * submissions; the server validates every box / RLE against these
   * dimensions.
   */
  image_size?: { width: number; height: number };
  /** Image pixel dimensions the regions/boxes are expressed against. */
  image_width?: number;
  image_height?: number;
}

/**
 * Response of `GET /labeler/jobs/{jobId}/next`: the next presentable
 * unsubmitted Task_Assignment with a 15-minute presigned image URL,
 * Pre_Label (when available), instructions and example-image URLs, or a
 * completion payload when zero presentable tasks remain
 * (dda-data-labeling Requirements 7.1, 7.2, 7.11, 8.3, 12.6).
 */
export interface LabelerNextTaskResponse {
  /** True when the labeler has no presentable unsubmitted tasks left. */
  complete: boolean;
  /**
   * Task fields are flat on the payload (not nested under a `task`
   * object) — the shape is pinned by the backend's labeler API tests.
   * All are absent on the completion payload (`complete: true`).
   */
  task_id?: string;
  job_id?: string;
  image_url?: string;
  /** Epoch seconds when the presigned image URL expires. */
  image_url_expires_at?: number;
  prelabel?: DdaAnnotation;
  task_type?: string;
  label_set?: string[];
  instructions?: string;
  /** Presigned example-image URLs; kinds with none stored are omitted. */
  example_images?: { good?: string[]; bad?: string[] };
  submitted_count: number;
  remaining_count: number;
  withheld_count?: number;
}

// Labeling job cleanup, work stealing, and podium types
// (labeling-job-cleanup-work-stealing-and-podium).

/**
 * One ranked Winner_Podium entry of the Podium_Ranking: place 1-3, the
 * submitter's Submitted-task count, and their Final_Submission_Timestamp;
 * `email` is carried exactly when the submitter is a current member of the
 * job's Labeling_Team (labeling-job-cleanup-work-stealing-and-podium
 * Requirements 7.4, 7.5, 8.2).
 */
export interface PodiumEntry {
  place: 1 | 2 | 3;
  user_id: string;
  email?: string;
  submitted: number;
  /** Epoch seconds of the submitter's last submission within the job. */
  final_submitted_at: number;
}

/**
 * Response of `GET /labeler/jobs/{jobId}/pool`: the job's team-pool state
 * for the caller — the exact count of Stealable_Tasks (zero unless the job
 * is InProgress), the Job_Complete condition, and the `podium` list exactly
 * when Job_Complete holds (labeling-job-cleanup-work-stealing-and-podium
 * Requirements 6.1, 8.2).
 */
export interface LabelerJobPoolResponse {
  job_id: string;
  stealable_count: number;
  job_complete: boolean;
  podium?: PodiumEntry[];
}

/**
 * Response of `POST /labeler/jobs/{jobId}/steal`: the one Task_Assignment
 * transferred to the caller, the Donor it was taken from (a teammate's sub
 * or `UNASSIGNED`), and the count of Stealable_Tasks remaining after the
 * transfer (labeling-job-cleanup-work-stealing-and-podium Requirement 5.1).
 */
export interface StealTaskResponse {
  task_id: string;
  job_id: string;
  stolen_from: string;
  stealable_count: number;
}

/**
 * One per-image row of `GET /labeling/{id}/review`: the auto-labeled
 * result or failed status plus the current accept/reject decision
 * (dda-data-labeling Requirements 9.5, 9.6, 9.10).
 */
export interface ReviewItem {
  task_id: string;
  image_key: string;
  image_url?: string;
  status: 'succeeded' | 'failed';
  annotation?: DdaAnnotation;
  autolabel_error?: string;
  decision?: 'accepted' | 'rejected';
}

/** Response of `GET /labeling/{id}/review` (paginated). */
export interface ReviewResponse {
  job_id: string;
  items: ReviewItem[];
  count: number;
  next_token?: string;
  review_finalized?: boolean;
}

// Prompt_Tuning_Preview types (llm-autolabel-prompt-tuning).

/**
 * The single category assigned to a failed Preview_Result
 * (llm-autolabel-prompt-tuning Requirement 9.6). The first three are
 * produced by the shared invocation module the Auto_Labeler also uses;
 * the last three are produced by the executor's pre-invocation steps and
 * imply zero model invocations for that Sample_Image.
 */
export type PreviewFailureCategory =
  | 'model_error'
  | 'timeout'
  | 'unusable_model_output'
  | 'image_access_failure'
  | 'unsupported_image_content'
  | 'unreadable_example_image';

/**
 * One Few_Shot_Example reference in stored order: `position` is per
 * designation, matching the wizard's per-kind upload order, so the
 * attachment order is recoverable independently of list ordering
 * (llm-autolabel-prompt-tuning Requirement 6.4).
 */
export interface PreviewFewShotExample {
  /** `s3://bucket/key` inside the Use_Case data bucket. */
  ref: string;
  designation: 'good' | 'bad';
  position: number;
}

/**
 * Body of `POST /labeling-preview/runs`: one Preview_Run over 1..5
 * Sample_Images with one model, one modality and one Label_Set
 * (llm-autolabel-prompt-tuning Requirement 1.3). An `llm:` run additionally
 * carries one Detection_Prompt and one Few_Shot_Option value; a
 * `grounded-sam` run omits both and instead carries optional per-label
 * `prompt_overrides` (grounded-sam-prompt-tuning-preview Requirement 2.1).
 * A 400 enumerates every violated rule, a 403 carries
 * the fixed `{error: 'Not authorized'}` body, and a 409 indicates another
 * Preview_Run is already in flight for the caller and Use_Case.
 */
export interface StartPreviewRunRequest {
  usecase_id: string;
  dataset_prefix: string;
  /**
   * `llm:<model_identifier>` or `grounded-sam` — the families the
   * Preview_API accepts (grounded-sam-prompt-tuning-preview supersedes
   * the previous llm:-only rule).
   */
  model: string;
  /**
   * Sent character-for-character; 1..2000 characters after trimming.
   * Required for `llm:` runs; omitted by `grounded-sam` runs, whose family
   * has no detection-prompt input (grounded-sam-prompt-tuning-preview).
   */
  detection_prompt?: string;
  task_type:
    | 'Classification'
    | 'Segmentation'
    | 'ObjectDetection'
    | 'InstanceSegmentation';
  label_set: string[];
  /** 1..5 entries, each a bare object key or an `s3://` URI. */
  sample_images: string[];
  /**
   * Required for `llm:` runs; omitted by `grounded-sam` runs — the
   * Preview_API rejects a grounded-sam request carrying few-shot
   * enablement (grounded-sam-prompt-tuning-preview Requirement 3.4).
   */
  few_shot?: {
    enabled: boolean;
    /** At most 10 per designation; omitted refs are never read. */
    examples: PreviewFewShotExample[];
  };
  /**
   * Per-label Prompt_Override entries for a `grounded-sam` run, pruned
   * exactly as job creation prunes them: only entries non-empty after
   * trimming whose label is in the effective Label_Set, each value
   * character-for-character as entered
   * (grounded-sam-prompt-tuning-preview Requirement 2.1). Not sent for
   * `llm:` runs.
   */
  prompt_overrides?: Record<string, string>;
  /**
   * Downscale_Setting for every image of the run: one Max_Image_Edge value
   * from 512 | 768 | 1024 | 1280 | 1536 | 2048, or `null`/omitted for
   * Downscale_Off (llm-model-token-and-image-sizing Requirements 5.1, 5.3).
   */
  downscale_max_edge?: number | null;
  /**
   * Token_Budget_Selection, a whole number in [1, 128000]. Omitted when the
   * control is empty, so the Effective_Token_Budget resolves from the
   * Model_Token_Limits and the default of 10000 (Requirements 3.4, 3.10).
   */
  token_budget?: number;
}

/** 202 response of `POST /labeling-preview/runs`. */
export interface StartPreviewRunResponse {
  run_id: string;
  sample_count: number;
  status: 'Running';
}

/** Lifecycle state of a Preview_Run. */
export type PreviewRunStatus = 'Running' | 'Completed' | 'Failed';

/** Resolution state of one Sample_Image within a Preview_Run. */
export type PreviewSampleState = 'Pending' | 'Succeeded' | 'Failed';

/**
 * One per-Sample_Image entry of the run status response, in request order
 * for the life of the run (llm-autolabel-prompt-tuning Requirements 3.5,
 * 4.6). Failure category and reason are duplicated here so a failure
 * renders without fetching the payload; `result_url` is a presigned GET
 * for the result payload and is present only once the sample resolves.
 */
export interface PreviewResultEntry {
  index: number;
  sample_key: string;
  state: PreviewSampleState;
  result_url?: string;
  /** Lifetime of `result_url` in seconds. */
  result_url_expires_in?: number;
  failure_category?: PreviewFailureCategory;
  failure_reason?: string;
}

/**
 * Response of `GET /labeling-preview/runs/{runId}`: the run status plus
 * exactly one entry per requested Sample_Image. A 404 means the run id is
 * unknown or the run belongs to another user.
 */
export interface PreviewRunResponse {
  run_id: string;
  status: PreviewRunStatus;
  sample_count: number;
  /** Attached/omitted Few_Shot_Example counts actually applied (7.5). */
  few_shot: {
    enabled: boolean;
    attached: number;
    omitted: number;
  };
  /**
   * The Downscale_Setting applied to the run: a Max_Image_Edge value, or
   * `null` for Downscale_Off (llm-model-token-and-image-sizing Req 9.8).
   */
  downscale_max_edge?: number | null;
  /** The Effective_Token_Budget applied to every request of the run. */
  token_budget?: number;
  results: PreviewResultEntry[];
}

/**
 * The result payload fetched once per resolved sample from its
 * `result_url`. It is not a pipeline Pre_Label artifact: it lives under an
 * ephemeral `labeling-previews/` prefix and expires after one day
 * (llm-autolabel-prompt-tuning Requirements 1.6, 3.5). `raw_model_output`
 * is the model's text character-for-character and is present only for
 * `unusable_model_output` failures (9.3, 9.8).
 */
export interface PreviewResultPayload {
  sample_key: string;
  state: PreviewSampleState;
  prelabel?: DdaAnnotation;
  /**
   * Source_Dimensions — the space the Pre_Label geometry is expressed in, so
   * `PreviewResultCanvas` keeps reading these unchanged
   * (llm-model-token-and-image-sizing Requirement 7.7).
   */
  image_width?: number;
  image_height?: number;
  /** Source_Dimensions, named explicitly for the sizing display (Req 5.4). */
  source_width?: number;
  source_height?: number;
  /** Sent_Dimensions — the Downscaled_Image actually sent (Req 5.4, 5.10). */
  sent_width?: number;
  sent_height?: number;
  /** The applied Downscale_Setting, `null` for Downscale_Off (Req 5.10). */
  downscale_max_edge?: number | null;
  failure_category?: PreviewFailureCategory;
  failure_reason?: string;
  raw_model_output?: string;
}

// Asynchronous workflow generation types (workflow-manager-gaps).

/**
 * 202 response of `POST /workflows/generate`
 * (workflow_generator.submit_generation, workflow-manager-gaps
 * Requirements 1.1, 1.7, 1.8): the accepted Generation_Job and the
 * effective Chat_Session identifier. `session_id` is freshly minted when
 * the request carried none or an unresolvable one, so callers adopt it
 * for follow-up prompts.
 */
export interface WorkflowGenerationSubmission {
  job_id: string;
  session_id: string;
  usecase_id: string;
  status: 'pending';
}

/**
 * A Generation_Job that has not reached a terminal state: the status
 * endpoint returns only the job identity and state, never a partial
 * result (workflow-manager-gaps Requirement 2.8).
 */
export interface WorkflowGenerationJobInProgress {
  job_id: string;
  status: 'pending' | 'running';
}

/**
 * A succeeded Generation_Job: the synchronous endpoint's exact payload
 * (`WorkflowGenerationResult`) embedded field-for-field beside the job
 * identity (workflow-manager-gaps Requirement 2.2).
 */
export interface WorkflowGenerationJobSucceeded extends WorkflowGenerationResult {
  job_id: string;
  status: 'succeeded';
}

/**
 * Resolved states of `GET /workflows/generate/{job_id}`, discriminated
 * on `status`. The third state — a failed Generation_Job — never
 * resolves: the backend replays the originating Error_Envelope with its
 * original non-2xx HTTP status (workflow-manager-gaps Requirement 2.3),
 * so it surfaces as a thrown `ApiError` carrying that status, code,
 * message, and details (e.g. GENERATION_TIMEOUT, GENERATION_REJECTED,
 * GENERATION_VALIDATION_INCOMPLETE, GENERATION_ABNORMAL_TERMINATION).
 */
export type WorkflowGenerationJobStatus =
  | WorkflowGenerationJobInProgress
  | WorkflowGenerationJobSucceeded;

// Detection training types (portal-detection-training +
// rfdetr-training-and-transfer-learning). The backend's shapes live in
// detection_training.py / training.py; these mirror them field-for-field.

/**
 * Detector family: single-tensor + NMS (yolo), two-tensor top-k (rf_detr),
 * or three-tensor top-k with instance masks (rf_detr_seg; rfdetr-seg-support
 * Req 1.5, 12.1).
 */
export type DetectionArch = 'yolo' | 'rf_detr' | 'rf_detr_seg';

/** RF-DETR Apache-2.0 checkpoints (xlarge/2xlarge are PML-licensed, excluded). */
export type RfDetrSize = 'nano' | 'small' | 'medium' | 'large';

/** RF-DETR-Seg checkpoints: all six sizes (rfdetr-seg-support D4; backend RFDETR_SEG_SIZES). */
export type RfDetrSegSize = 'nano' | 'small' | 'medium' | 'large' | 'xlarge' | '2xlarge';

/**
 * How a Seg model's masks are packaged for the device (rfdetr-seg-support
 * D1): per-object instance masks or one semantic overlay. Backend
 * OUTPUT_MODES; the default is 'instance'.
 */
export type OutputMode = 'instance' | 'semantic';

/** Where a detection run's starting weights come from (Req 6). */
export type BaseModelKind = 'published' | 'training_job' | 'imported';

/**
 * `POST /training` `base_model`: `ref` is the published checkpoint name /
 * RF-DETR size for `published`, otherwise the training_id of the base
 * record in the same use case.
 */
export interface BaseModelRef {
  kind: BaseModelKind;
  ref: string;
}

/** Base_Model_Descriptor persisted as `detection.base_model` (Req 6.6). */
export interface BaseModelDescriptor {
  kind: BaseModelKind;
  ref: string | null;
  weights_s3?: string | null;
  member?: string | null;
  detection_arch: DetectionArch;
  class_names?: string[] | null;
}

/** YOLO `hyperparameters` (datasets/detection_training/train.py). */
export interface YoloHyperparameters {
  imgsz: number;
  base_weights: string;
  epochs: number;
  batch: number;
  patience: number;
  score_threshold: number;
  iou_threshold: number;
}

/** RF-DETR `hyperparameters` (train_rfdetr.py) — no imgsz, no IoU (NMS-free). */
export interface RfDetrHyperparameters {
  rfdetr_size: RfDetrSize;
  resolution: number;
  epochs: number;
  batch: number;
  grad_accum: number;
  lr: number;
  patience: number;
  score_threshold: number;
}

/**
 * RF-DETR-Seg `hyperparameters` (train_rfdetr_seg.py; backend
 * RFDETR_SEG_DEFAULTS) — the RF-DETR shape with the Seg size table and the
 * mask binarisation threshold; no imgsz, no IoU (rfdetr-seg-support Req 1.1).
 */
export interface RfDetrSegHyperparameters {
  rfdetr_seg_size: RfDetrSegSize;
  resolution: number;
  epochs: number;
  batch: number;
  grad_accum: number;
  lr: number;
  patience: number;
  score_threshold: number;
  mask_threshold: number;
}

export type DetectionHyperparameters = YoloHyperparameters | RfDetrHyperparameters | RfDetrSegHyperparameters;

/**
 * `metadata.fine_tunable` on an imported record (Req 7); null when the import
 * was ONNX / TorchScript / a bare state_dict. `class_names` is null for
 * checkpoints that carry no names (published RF-DETR COCO files), in which
 * case only `num_classes` (the head width) is known.
 */
export interface FineTunableCheckpoint {
  arch: DetectionArch;
  kind?: string;
  checkpoint_s3: string;
  class_names?: string[] | null;
  num_classes?: number | null;
}

/**
 * Detection_Record_Fields (`TrainingJobs.detection`) written by
 * training.py for an object_detection job. YOLO records carry
 * imgsz/base_weights/iou_threshold; RF-DETR records carry
 * rfdetr_size/resolution/grad_accum/lr/top_k. Records written before
 * RF-DETR existed carry no `detection_arch` and are YOLO.
 */
export interface DetectionRecordFields {
  detection_arch?: DetectionArch;
  network_input_width: number;
  network_input_height: number;
  class_names: string[];
  num_classes: number;
  score_threshold: number;
  preserve_aspect: boolean;
  epochs?: number;
  batch?: number;
  patience?: number;
  onnx_opset?: number;
  sourcedir_s3?: string;
  base_model?: BaseModelDescriptor;
  // YOLO
  imgsz?: number;
  base_weights?: string;
  iou_threshold?: number;
  // RF-DETR
  rfdetr_size?: RfDetrSize;
  resolution?: number;
  grad_accum?: number;
  lr?: number;
  top_k?: number;
  // RF-DETR-Seg (rfdetr-seg-support Req 5.5 / 7.3 / 8.3)
  rfdetr_seg_size?: RfDetrSegSize;
  mask_threshold?: number;
  output_mode?: OutputMode;
}

/**
 * `inspection_result.checkpoint` for a `.pt` / `.pth` source
 * (detector-checkpoint-import Requirement 2): what the Checkpoint_Probe read
 * from the file without unpickling it, and whether the portal can convert it
 * to ONNX. It is a pre-flight verdict only: convert re-classifies the source
 * server-side and never trusts what the page was shown (Requirement 4.1).
 */
export interface CheckpointAssessment {
  /** 'ultralytics_checkpoint' | 'rfdetr_checkpoint' | 'torchscript' | 'state_dict' | 'legacy_torch' | 'onnx' | 'unknown'. */
  kind: string;
  arch: DetectionArch | null;
  task: string | null;
  model_class: string | null;
  head_classes: string[];
  num_classes: number | null;
  /** In class-index order; null when the checkpoint stores no names. */
  class_names: string[] | null;
  /** YOLO `train_args.imgsz` / RF-DETR `args.resolution` (or the size's native resolution). */
  train_input_size: number | null;
  /** The library that saved the checkpoint: 'ultralytics' | 'rfdetr'. */
  framework: string | null;
  framework_version: string | null;
  /** RF-DETR only: the inferred size, when the probe could tell. */
  rfdetr_size?: RfDetrSize | null;
  /** 'object_detection' for yolo / rf_detr, 'instance_segmentation' for rf_detr_seg (rfdetr-seg-support Req 7.2). */
  model_type?: string | null;
  /** RF-DETR-Seg only: the inferred Seg size, when the probe could tell. */
  rfdetr_seg_size?: RfDetrSegSize | null;
  /** RF-DETR-Seg only: the size's query count (the device's top_k). */
  num_queries?: number | null;
  convertible: boolean;
  /** Every failed condition, in user-facing words (Requirement 2.4). */
  reasons: string[];
}

/** `conversion.status` of a Conversion_Record (Requirement 7). */
export type ConversionStatus = 'InProgress' | 'Finalizing' | 'Completed' | 'Failed';

/**
 * What the portal's own validator read from the converted ONNX (the graph
 * facts) plus the job's bounded, display-only claims (exporter, fleet-floor
 * runtime, Parity_Check maxima), kept on a Completed Conversion_Record.
 */
export interface ConversionOnnxSummary {
  ir_version?: number;
  opset?: number;
  input?: number[];
  outputs?: number[][];
  output_names?: string[];
  /** YOLO: anchor count of the [1, 4 + C, N] output. */
  anchors?: number;
  /** RF-DETR: query count. */
  top_k?: number;
  exporter?: string | null;
  fleet_floor_onnxruntime?: string | null;
  parity_max_abs?: { box_max_abs?: number | null; score_max_abs?: number | null };
  parity_runtimes?: string[];
  onnx_bytes?: number;
}

/** `TrainingJobs.conversion` on a Conversion_Record (Requirements 4.6, 7, 11.3). */
export interface ConversionDetails {
  status: ConversionStatus;
  job_name: string;
  /** The Export_Image, pinned by digest (`…/dda-detector-export@sha256:…`). */
  export_image?: string;
  source_s3?: string;
  source_sha256?: string;
  source_bytes?: number;
  source_framework?: string | null;
  source_framework_version?: string | null;
  started_at?: number;
  finalizing_at?: number;
  completed_at?: number;
  failed_at?: number;
  onnx_sha256?: string | null;
  onnx_summary?: ConversionOnnxSummary;
}

/** `POST /models/upload-url` (Requirement 3): a presigned PUT for a server-issued key. */
export interface ModelUploadUrlResponse {
  upload_url: string;
  model_s3_uri: string;
  expires_in: number;
}

/** `POST /models/convert`, packaged import: an ONNX source or the PyTorch/Neo path. */
export interface PackagedModelImportResponse {
  converted_model_s3_uri: string;
  model_name: string;
  model_type: string;
  input_shape: number[];
  model_info: {
    type: string;
    architecture_hints: string[];
    suggested_type?: string;
  };
  message: string;
  import_result?: {
    training_id: string;
    message: string;
  };
  training_id?: string;
  import_error?: string;
  conversion?: undefined;
}

/**
 * `POST /models/convert` for a detector checkpoint with ONNX output
 * (Requirement 4.2(e)): the Conversion_Job has started and the record exists;
 * the server validates, packages and publishes when the job finishes, so the
 * page must not call packaging itself (Requirement 10.5).
 */
export interface CheckpointConversionStarted {
  training_id: string;
  model_name: string;
  status: 'InProgress';
  conversion: { status: ConversionStatus; job_name: string };
  fine_tunable?: FineTunableCheckpoint | null;
}

export type ModelConvertResponse = PackagedModelImportResponse | CheckpointConversionStarted;

/** A `TrainingJobs` record as returned by `GET /training` (fields the portal reads). */
export interface TrainingJobRecord {
  training_id: string;
  usecase_id: string;
  model_name: string;
  model_version?: string;
  model_type?: string;
  status: string;
  /** 'imported' for Smart Import / Model Import records; absent for trained ones. */
  source?: string;
  /** 'onnx' for portal-trained detectors (no Neo step). */
  runtime?: string;
  artifact_s3?: string;
  instance_type?: string;
  dataset_manifest_s3?: string;
  hyperparameters?: Record<string, unknown>;
  metrics?: Record<string, number>;
  detection?: DetectionRecordFields;
  metadata?: { fine_tunable?: FineTunableCheckpoint | null; [key: string]: unknown };
  /** Present only on a Conversion_Record (detector-checkpoint-import). */
  conversion?: ConversionDetails;
  /** RF-DETR-Seg: the Output_Mode the last packaging built (rfdetr-seg-support Req 6.4). */
  packaged_output_mode?: OutputMode;
  created_at: number;
  [key: string]: unknown;
}

/** One published (COCO) checkpoint the arch's entry point can start from. */
export interface PublishedCheckpoint {
  /** `base_model.ref` / YOLO `base_weights` / RF-DETR `rfdetr_size`. */
  ref: string;
  label: string;
  /** RF-DETR: the size's native square resolution. */
  native_resolution?: number;
}

/** What the Base model control offers for one arch (Req 6.1). */
export interface DetectionBaseModels {
  arch: DetectionArch;
  published: PublishedCheckpoint[];
  /** Completed portal-trained detectors of the same arch, newest first. */
  trainedDetectors: TrainingJobRecord[];
  /** Imported records whose `metadata.fine_tunable.arch` matches. */
  fineTunableImports: TrainingJobRecord[];
}

/**
 * Silent_Refresh state — Feature: portal-session-expiry-return-to-page.
 *
 * The ID token the client sends is a copy in `localStorage` that `AuthContext`
 * writes once per page load, so it ages out (Cognito default 1 hour) while
 * Amplify still holds a renewable session. A 401 therefore usually means
 * "stale mirror", not "session over" — refresh it and retry rather than
 * bouncing the user to the login screen (bugfix.md defect B, Requirement 5.1).
 *
 * A module-level promise collapses concurrent refreshes: one expiry commonly
 * 401s several parallel requests at once, and all of them must share a single
 * refresh (Requirement 5.3, design Decision 6).
 */
let refreshInFlight: Promise<string | null> | null = null;

/**
 * Force Amplify to renew the session and re-mirror the ID token.
 *
 * At most one refresh is in flight at a time; concurrent callers await the
 * same promise and see the same result (Requirement 5.3).
 *
 * @returns the fresh ID token, or `null` when the session cannot be refreshed.
 */
async function refreshIdToken(): Promise<string | null> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const session = await fetchAuthSession({ forceRefresh: true });
        const idToken = session.tokens?.idToken?.toString();
        if (!idToken) return null;
        // Keep the existing mirror contract that `AuthContext` also writes.
        localStorage.setItem('idToken', idToken);
        return idToken;
      } catch {
        // Refresh failure is not an application error — the caller redirects.
        return null;
      }
    })().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

/**
 * The session is over: drop the stale mirror, record where the user was and
 * send them to `/login` (Requirements 1.1, 5.2).
 *
 * `redirectToLogin` owns the save and skips the navigation when the user is
 * already on `/login`, which is the guard the two 401 handlers used to spell
 * out inline.
 */
function abandonSession(): void {
  console.error('Authentication failed - token may be expired');
  localStorage.removeItem('idToken');
  redirectToLogin();
}

/**
 * The shared 401 handler for every portal API client (Requirement 1.3,
 * design Decisions 6 and 7).
 *
 * Performs a Silent_Refresh and, when it succeeds, re-issues the original
 * request exactly once with the fresh token. `reissue` is invoked at most
 * once and its response is never fed back through here, so a single retry is
 * structurally the maximum and no retry loop is possible (Requirement 5.4).
 *
 * @param reissue re-runs the original request with a fresh bearer token.
 * @returns the retried response, or `null` when the refresh failed — in which
 *          case the Attempted_Location has been recorded and the browser is
 *          already heading for `/login`.
 */
export async function handleUnauthorized(
  reissue: (freshToken: string) => Promise<Response>
): Promise<Response | null> {
  const freshToken = await refreshIdToken();
  if (freshToken === null) {
    abandonSession();
    return null;
  }

  const retried = await reissue(freshToken);
  if (retried.status === 401) {
    // A freshly refreshed token was rejected too: this really is over.
    abandonSession();
  }
  return retried;
}

class ApiService {
  private get baseUrl(): string {
    return getConfig().apiUrl;
  }

  private async request<T>(
    endpoint: string,
    options: RequestInit = {},
    // Observes the HTTP status of a successful answer before the body is
    // parsed, for the one route whose status carries meaning beyond "ok"
    // (the telemetry settings PUT answers 202 when the device shadows are
    // written later, workflow-telemetry-dashboards design §10.2).
    onStatus?: (status: number) => void
  ): Promise<T> {
    const token = localStorage.getItem('idToken');
    
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      ...(options.headers as Record<string, string>),
    };

    if (token) {
      headers['Authorization'] = `Bearer ${token}`;
    }

    // Track this request globally so the app-wide activity bar shows while any
    // API call is in flight. The retry below happens inside this same
    // begin/end span, so the accounting stays balanced (Requirement 5.5).
    beginRequest();
    try {
      const url = `${this.baseUrl}${endpoint}`;
      let response = await fetch(url, {
        ...options,
        headers,
      });

      // A 401 is usually a stale token mirror, not an ended session: refresh
      // once, retry once, and only redirect to /login when that fails
      // (Requirements 5.1-5.6). `handleUnauthorized` is reached only from the
      // first attempt, so at most one retry can happen.
      if (response.status === 401) {
        const retried = await handleUnauthorized((freshToken) =>
          fetch(url, {
            ...options,
            headers: { ...headers, Authorization: `Bearer ${freshToken}` },
          })
        );
        if (retried) {
          response = retried;
        }
      }

      if (!response.ok) {
        const error = await response.json().catch(() => ({ error: 'Request failed' }));
        // Structured error envelope: {error: {code, message, details}}
        if (error.error && typeof error.error === 'object') {
          throw new ApiError(
            error.error.message || `HTTP ${response.status}`,
            response.status,
            error.error.code,
            error.error.details
          );
        }
        // Simple error envelope {error: string, ...}: carry the HTTP
        // status so callers can branch on it (e.g. the delete-account
        // not-found path, portal-user-manager Requirement 14.11). The
        // full parsed body rides along as `details` so callers can read
        // sibling fields (e.g. the vLLM registration `findings` list).
        throw new ApiError(
          error.error || `HTTP ${response.status}`,
          response.status,
          undefined,
          error
        );
      }

      if (onStatus) onStatus(response.status);
      return response.json();
    } catch (err: any) {
      // Structured API errors carry code/details; re-throw untouched.
      if (err instanceof ApiError) {
        throw err;
      }
      // Handle Amplify/AWS errors that have a complex structure
      if (err && typeof err === 'object' && 'message' in err) {
        if (typeof err.message === 'string') {
          throw new Error(err.message);
        }
      }
      // Handle errors with nested structure
      if (err && typeof err === 'object' && 'errors' in err && Array.isArray(err.errors)) {
        const messages = err.errors.map((e: any) => e?.message || String(e)).join(', ');
        throw new Error(messages || 'Request failed');
      }
      // Re-throw if it's already an Error
      if (err instanceof Error) {
        throw err;
      }
      // Fallback
      throw new Error('Request failed');
    } finally {
      endRequest();
    }
  }

  // Auth endpoints
  async getCurrentUser(): Promise<{ user: User }> {
    return this.request<{ user: User }>('/auth/me');
  }

  // User admin endpoints (portal-user-manager) — PortalAdmin only.

  /**
   * All portal user accounts from the Cognito user pool
   * (`user_admin.py`, portal-user-manager Requirement 2.1).
   */
  async listAdminUsers(): Promise<AdminUsersResponse> {
    return this.request<AdminUsersResponse>('/admin/users');
  }

  /**
   * Create a new portal user account (`user_admin.py`, portal-user-manager
   * Requirement 12.1). Cognito emails the invitation with a temporary
   * password itself — the value never appears in the response (12.10).
   * `given_name` and `family_name` are the name attributes the user pool
   * requires; without them the account could not complete its first-login
   * password change. A 409 indicates the username already exists (12.5);
   * a 400 identifies the invalid email or missing field (12.6, 12.7).
   */
  async createAdminUser(body: {
    username: string;
    email: string;
    given_name: string;
    family_name: string;
    role: string;
  }): Promise<{ message: string }> {
    return this.request<{ message: string }>('/admin/users', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  /**
   * Set a new password on an account with the selected permanence
   * (`user_admin.py`, portal-user-manager Requirements 3.1, 3.2). A 400
   * response carries the violated Password_Policy rule verbatim (3.3).
   */
  async setAdminUserPassword(
    username: string,
    body: { password: string; permanent: boolean }
  ): Promise<{ message: string }> {
    return this.request<{ message: string }>(
      `/admin/users/${encodeURIComponent(username)}/password`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /**
   * Trigger the forgot-password flow: a temporary password is generated
   * and emailed to the account's registered address; the value is never
   * returned to the client (portal-user-manager Requirements 4.1, 4.3).
   * A 400 response indicates the account has no verified email (4.4).
   */
  async sendAdminForgotPassword(username: string): Promise<{ message: string }> {
    return this.request<{ message: string }>(
      `/admin/users/${encodeURIComponent(username)}/forgot-password`,
      { method: 'POST' }
    );
  }

  /**
   * Change an account's Portal_Role (`user_admin.py`, portal-user-manager
   * Requirement 5.1). A 409 response carries the rejection reason, e.g.
   * the last-PortalAdmin guard (5.3).
   */
  async setAdminUserRole(
    username: string,
    role: string
  ): Promise<{ message: string }> {
    return this.request<{ message: string }>(
      `/admin/users/${encodeURIComponent(username)}/role`,
      { method: 'PUT', body: JSON.stringify({ role }) }
    );
  }

  /**
   * Disable an account (`user_admin.py`, portal-user-manager Requirement
   * 13.2). An already-disabled account is a 200 no-op returning the
   * current state (13.6). A 409 response carries the rejection reason,
   * e.g. the last-PortalAdmin guard (5.3, 13.9); other failures are a 502
   * with the state unchanged (13.7).
   */
  async disableAdminUser(
    username: string
  ): Promise<{ message: string; enabled?: boolean }> {
    return this.request<{ message: string; enabled?: boolean }>(
      `/admin/users/${encodeURIComponent(username)}/disable`,
      { method: 'POST' }
    );
  }

  /**
   * Enable an account (`user_admin.py`, portal-user-manager Requirement
   * 13.3). An already-enabled account is a 200 no-op returning the
   * current state (13.6); other failures are a 502 with the state
   * unchanged (13.7).
   */
  async enableAdminUser(
    username: string
  ): Promise<{ message: string; enabled?: boolean }> {
    return this.request<{ message: string; enabled?: boolean }>(
      `/admin/users/${encodeURIComponent(username)}/enable`,
      { method: 'POST' }
    );
  }

  /**
   * Delete an account (`user_admin.py`, portal-user-manager Requirement
   * 14.2). A 409 carries the rejection reason, e.g. the last-PortalAdmin
   * guard (14.3); a 404 means the account no longer exists in the user
   * pool (14.11); a partial verifier-cleanup failure returns an error
   * stating the account was deleted but its verifier record was not
   * removed (14.10); other failures leave the account unchanged (14.6).
   */
  async deleteAdminUser(username: string): Promise<{ message: string }> {
    return this.request<{ message: string }>(
      `/admin/users/${encodeURIComponent(username)}`,
      { method: 'DELETE' }
    );
  }

  /**
   * Edge devices with their per-device account-sync state: last sync
   * status, last sync timestamp, and whether changes are pending
   * (`user_admin.py`, portal-user-manager Requirement 7.4).
   */
  async listEdgeSyncDevices(): Promise<EdgeSyncDevicesResponse> {
    return this.request<EdgeSyncDevicesResponse>('/admin/edge-sync/devices');
  }

  /**
   * Stage the selected accounts for sync to an edge device and trigger
   * an immediate sync attempt (`user_admin.py`, portal-user-manager
   * Requirement 7.1).
   */
  async syncEdgeDevice(
    deviceId: string,
    usernames: string[]
  ): Promise<{ message: string }> {
    return this.request<{ message: string }>(
      `/admin/edge-sync/devices/${encodeURIComponent(deviceId)}`,
      { method: 'POST', body: JSON.stringify({ usernames }) }
    );
  }

  // Build fleet endpoints (portal-build-fleet-and-workflow-gates).

  /**
   * The Dedicated_Build_Server fleet list with live EC2 lifecycle state
   * reconciliation (`build_fleet.py`, Requirement 6.1).
   */
  async listBuildServers(): Promise<BuildServersResponse> {
    return this.request<BuildServersResponse>('/build-servers');
  }

  /**
   * Launch a new Dedicated_Build_Server of the selected CPU architecture
   * (`build_fleet.py`, Requirement 6.5). PortalAdmin only (6.7); a 400
   * identifies the missing name or invalid architecture. An omitted
   * `ubuntu_version` means 22.04; 24.04 (the JP7 build host) is
   * accepted for arm64 only (jetpack7-support design §10). An omitted
   * `ubuntu_flavor` applies the configured organization default, else
   * standard Ubuntu (ubuntu-pro-build-servers Req 1.3, 6.1).
   */
  async launchBuildServer(body: {
    name: string;
    architecture: BuildServerArchitecture;
    ubuntu_version?: BuildServerUbuntuVersion;
    ubuntu_flavor?: BuildServerUbuntuFlavor;
  }): Promise<{ server: BuildServer }> {
    return this.request<{ server: BuildServer }>('/build-servers', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  /**
   * Start a stopped Dedicated_Build_Server (`build_fleet.py`,
   * Requirements 6.2, 6.10). PortalAdmin only (6.7); a 409 identifies
   * the server's current lifecycle state when start is not permitted.
   */
  async startBuildServer(serverId: string): Promise<{ server: BuildServer }> {
    return this.request<{ server: BuildServer }>(
      `/build-servers/${encodeURIComponent(serverId)}/start`,
      { method: 'POST' }
    );
  }

  /**
   * Stop a running Dedicated_Build_Server with no running Build_Job
   * (`build_fleet.py`, Requirements 6.3, 6.4, 6.10). PortalAdmin only
   * (6.7); a 409 identifies the current lifecycle state or the running
   * Build_Job when stop is not permitted.
   */
  async stopBuildServer(serverId: string): Promise<{ server: BuildServer }> {
    return this.request<{ server: BuildServer }>(
      `/build-servers/${encodeURIComponent(serverId)}/stop`,
      { method: 'POST' }
    );
  }

  /**
   * Terminate a Dedicated_Build_Server. The request body must echo the
   * server's exact name as `confirm` — anything else performs no
   * termination and leaves the server unchanged (`build_fleet.py`,
   * Requirements 6.6, 6.12). PortalAdmin only (6.7); a 409 identifies a
   * running Build_Job or a lifecycle state that forbids termination.
   */
  async terminateBuildServer(
    serverId: string,
    confirm: string
  ): Promise<{ server: BuildServer }> {
    return this.request<{ server: BuildServer }>(
      `/build-servers/${encodeURIComponent(serverId)}`,
      { method: 'DELETE', body: JSON.stringify({ confirm }) }
    );
  }

  // UseCase endpoints
  async listUseCases(): Promise<{ usecases: UseCase[]; count: number }> {
    return this.request<{ usecases: UseCase[]; count: number }>('/usecases');
  }

  // List S3 buckets in the current (portal) account - used by Onboard New Use Case
  async listS3Buckets(): Promise<{ buckets: S3Bucket[]; count: number }> {
    return this.request<{ buckets: S3Bucket[]; count: number }>('/s3-buckets');
  }

  // Create a new S3 bucket in the current (portal) account with default
  // settings. The server tags it for the portal (dda-portal:managed,
  // dda-portal:created-by and, with `usecase_id`, dda-portal:usecase-id),
  // enables ABAC and, when `usecase_id` is given, adds it to that use case's
  // additional buckets (spec: portal-usecase-bucket-config, design §5.5).
  // Without `usecase_id` only a PortalAdmin may call it (403 otherwise).
  async createS3Bucket(data: {
    name: string;
    region?: string;
    usecase_id?: string;
  }): Promise<{ bucket: CreatedS3Bucket }> {
    return this.request<{ bucket: CreatedS3Bucket }>('/s3-buckets', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Use-case bucket configuration (spec: portal-usecase-bucket-config,
  // design §5.3 / §10.1): allow one more bucket for the use case. The server
  // probes the bucket's eligibility (dda-portal:managed tag, unclaimed) and
  // refuses with a 400 `bucket_not_eligible` body carrying `reason` and
  // `remedy`; a name already in the list answers `already_present`.
  async allowBucketForUsecase(
    usecaseId: string,
    bucket: string
  ): Promise<UsecaseBucketUpdateResponse> {
    return this.request<UsecaseBucketUpdateResponse>(`/usecases/${usecaseId}`, {
      method: 'PUT',
      body: JSON.stringify({ additional_s3_buckets_add: [bucket] }),
    });
  }

  // Remove one allowed (additional) bucket from the use case. Configured
  // buckets (s3_bucket / data_s3_bucket) are not removable this way.
  async removeAllowedBucket(
    usecaseId: string,
    bucket: string
  ): Promise<UsecaseBucketUpdateResponse> {
    return this.request<UsecaseBucketUpdateResponse>(`/usecases/${usecaseId}`, {
      method: 'PUT',
      body: JSON.stringify({ additional_s3_buckets_remove: [bucket] }),
    });
  }

  // The caller's accessible use cases with the role held on each, resolved
  // server-side through the RBAC manager (so it is authoritative in both
  // registry-enforcement modes, unlike the JWT role claim).
  async getMyUsecases(): Promise<MyUsecasesResponse> {
    return this.request<MyUsecasesResponse>('/users/me/usecases');
  }

  // Dataset endpoints
  async listDatasets(params: {
    usecase_id: string;
    prefix?: string;
    max_depth?: number;
  }): Promise<{
    datasets: Array<{
      prefix: string;
      image_count: number;
      last_modified: string | null;
      has_subdirectories: boolean;
    }>;
    bucket: string;
    base_prefix: string;
  }> {
    const queryParams = new URLSearchParams({
      usecase_id: params.usecase_id,
      ...(params.prefix && { prefix: params.prefix }),
      ...(params.max_depth && { max_depth: params.max_depth.toString() }),
    });
    return this.request(`/datasets?${queryParams}`);
  }

  async countImages(params: {
    usecase_id: string;
    prefix: string;
  }): Promise<{
    prefix: string;
    image_count: number;
    sample_images: Array<{
      key: string;
      size: number;
      last_modified: string;
    }>;
    bucket: string;
  }> {
    return this.request('/datasets/count', {
      method: 'POST',
      body: JSON.stringify(params),
    });
  }

  async getImagePreview(params: {
    usecase_id: string;
    prefix: string;
    limit?: number;
    offset?: number;
    /**
     * Comma-separated extensions restricting the listing (e.g.
     * 'jpg,jpeg,png'), matched case-insensitively against the object key
     * suffix. When omitted the backend's default six-extension set
     * applies unchanged, and `total_found` / `has_more` / paging span
     * exactly the filtered set (llm-autolabel-prompt-tuning
     * Requirements 2.1, 2.7).
     */
    extensions?: string;
  }): Promise<{
    prefix: string;
    bucket: string;
    total_found: number;
    offset: number;
    limit: number;
    has_more: boolean;
    images: Array<{
      key: string;
      filename: string;
      size: number;
      last_modified: string;
      presigned_url: string;
    }>;
    expires_in_seconds: number;
  }> {
    const queryParams = new URLSearchParams({
      usecase_id: params.usecase_id,
      prefix: params.prefix,
      ...(params.limit && { limit: params.limit.toString() }),
      ...(params.offset !== undefined && { offset: params.offset.toString() }),
      ...(params.extensions && { extensions: params.extensions }),
    });
    return this.request(`/datasets/preview?${queryParams}`);
  }

  // Captures endpoint (inference-results Results_Viewer)
  // Mirrors getImagePreview: presigned-URL pattern against the inference-results
  // bucket, returning parsed capture metadata (detection typing + Detections_Block)
  // and presigned URLs for the source / overlay / mask artifacts.
  // Two request shapes on the one route (rfdetr-seg-support Requirement 11.1):
  // the page (no `key`) is always the light form; `key` (a capture's
  // `jsonl_key` under the same prefix) selects the per-capture detail, whose
  // entries carry `mask_rle` when `include_masks` is set. Same envelope.
  async getCaptures(params: {
    usecase_id: string;
    prefix: string;
    device_id?: string;
    limit?: number;
    key?: string;
    include_masks?: boolean;
  }): Promise<{
    captures: Capture[];
    bucket: string;
    prefix: string;
    total_found: number;
    expires_in_seconds: number;
  }> {
    const queryParams = new URLSearchParams({
      usecase_id: params.usecase_id,
      prefix: params.prefix,
      ...(params.device_id && { device_id: params.device_id }),
      ...(params.limit && { limit: params.limit.toString() }),
      ...(params.key && { key: params.key }),
      ...(params.include_masks && { include_masks: '1' }),
    });
    return this.request(`/captures?${queryParams}`);
  }

  async getUseCase(id: string): Promise<{ usecase: UseCase }> {
    return this.request<{ usecase: UseCase }>(`/usecases/${id}`);
  }

  async createUseCase(data: Partial<UseCase>): Promise<{
    usecase: UseCase;
    message: string;
    registration?: RegistrationReport;
  }> {
    return this.request<{ usecase: UseCase; message: string; registration?: RegistrationReport }>('/usecases', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async verifyRole(roleArn: string, externalId?: string): Promise<{
    status: string;
    account_id?: string;
    assumed_role?: string;
    error?: string;
  }> {
    return this.request('/usecases/verify-role', {
      method: 'POST',
      body: JSON.stringify({ role_arn: roleArn, external_id: externalId }),
    });
  }

  async updateUseCase(
    id: string,
    data: Partial<UseCase>
  ): Promise<{ message: string; registration?: RegistrationReport }> {
    return this.request<{ message: string; registration?: RegistrationReport }>(`/usecases/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    });
  }

  async deleteUseCase(id: string): Promise<{ message: string }> {
    return this.request<{ message: string }>(`/usecases/${id}`, {
      method: 'DELETE',
    });
  }

  // Shared Components endpoints
  async provisionSharedComponents(usecaseId: string, componentVersion?: string): Promise<{
    usecase_id: string;
    components: Array<{
      component_name: string;
      component_version?: string;
      component_arn?: string;
      platform: string;
      status: string;
      error?: string;
    }>;
    policy_updated: boolean;
    message: string;
  }> {
    return this.request('/shared-components/provision', {
      method: 'POST',
      body: JSON.stringify({
        usecase_id: usecaseId,
        ...(componentVersion && { component_version: componentVersion }),
      }),
    });
  }

  async listAvailableSharedComponents(): Promise<{
    components: Array<{
      component_name: string;
      description: string;
      platform: string;
      platforms: string[];
      source: string;
      latest_version: string;
    }>;
    count: number;
  }> {
    return this.request('/shared-components/available');
  }

  async listSharedComponents(usecaseId: string): Promise<{
    usecase_id: string;
    components: Array<{
      component_name: string;
      component_version: string;
      component_arn: string;
      platform: string;
      status: string;
      update_available?: boolean;
      latest_version?: string;
    }>;
    count: number;
    latest_version: string;
  }> {
    return this.request(`/shared-components?usecase_id=${usecaseId}`);
  }

  async getSharedComponentsStatus(): Promise<{
    usecases: Array<{
      usecase_id: string;
      usecase_name: string;
      account_id: string;
      needs_update: boolean;
      shared_components_provisioned: boolean;
      components: Array<{
        component_name: string;
        current_version: string;
        latest_version: string;
        update_available: boolean;
        status: string;
      }>;
    }>;
    total_usecases: number;
    usecases_needing_update: number;
    latest_version: string;
  }> {
    return this.request('/shared-components/status');
  }

  async updateAllSharedComponents(params?: {
    version?: string;
    usecase_ids?: string[];
  }): Promise<{
    message: string;
    target_version: string;
    results: Array<{
      usecase_id: string;
      usecase_name: string;
      status: string;
      error?: string;
      components?: Array<{
        component_name: string;
        status: string;
        error?: string;
      }>;
    }>;
    success_count: number;
    failed_count: number;
  }> {
    return this.request('/shared-components/update-all', {
      method: 'POST',
      body: JSON.stringify(params || {}),
    });
  }

  // Device endpoints
  async listDevices(usecaseId: string): Promise<{ devices: Device[]; count: number }> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<{ devices: Device[]; count: number }>(`/devices?usecase_id=${usecaseId}`);
  }

  async getDevice(id: string, usecaseId: string): Promise<{ device: Device }> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<{ device: Device }>(`/devices/${id}?usecase_id=${usecaseId}`);
  }

  /**
   * Record portal-managed device attributes on the Devices table: the
   * Test_Device flag and/or the DDA Target_Architecture the deployment
   * architecture gates check. UseCaseAdmin (node-designer:manage) only —
   * the backend enforces the permission.
   */
  async updateDeviceFlags(
    deviceId: string,
    usecaseId: string,
    updates: { test_device?: boolean; target_architecture?: string | null }
  ): Promise<{
    device_id: string;
    usecase_id: string;
    test_device: boolean;
    target_architecture: string | null;
  }> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request(`/devices/${deviceId}`, {
      method: 'PUT',
      body: JSON.stringify({ usecase_id: usecaseId, ...updates }),
    });
  }

  /**
   * Remove a DDA-managed device (manage_devices: Operator and above; the
   * backend enforces it). Deletes the device's Greengrass core device record
   * and the portal's records for it. With `deleteThing`, the device's AWS IoT
   * thing, certificates and shadows are deleted first, so it can no longer
   * connect and must be set up again to come back.
   */
  async deleteDevice(
    deviceId: string,
    usecaseId: string,
    options: { deleteThing?: boolean } = {}
  ): Promise<DeleteDeviceResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    const params = new URLSearchParams({ usecase_id: usecaseId });
    if (options.deleteThing) {
      params.set('delete_thing', 'true');
    }
    return this.request<DeleteDeviceResponse>(`/devices/${deviceId}?${params}`, {
      method: 'DELETE',
    });
  }

  /**
   * The device's Camera_Registry entries with computed staleness and the
   * device's IoT connectivity status (camera-registry-sync Requirements
   * 1.3, 7.1). Devices that never completed a synchronization return
   * `state: "never-synced"` rather than a bare empty list.
   */
  async getDeviceCameras(deviceId: string, usecaseId: string): Promise<DeviceCamerasResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<DeviceCamerasResponse>(
      `/devices/${deviceId}/cameras?usecase_id=${usecaseId}`
    );
  }

  /**
   * The device's recorded camera-sync conflict events, newest first
   * (camera-registry-sync Requirement 6.3).
   */
  async getDeviceCameraConflicts(
    deviceId: string,
    usecaseId: string
  ): Promise<DeviceCameraConflictsResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<DeviceCameraConflictsResponse>(
      `/devices/${deviceId}/cameras/conflicts?usecase_id=${usecaseId}`
    );
  }

  /** Create a portal-managed Camera_Source (Operator, Requirement 5.1). */
  async createDeviceCamera(
    deviceId: string,
    usecaseId: string,
    body: CameraSourceMutationBody
  ): Promise<CameraMutationResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<CameraMutationResponse>(
      `/devices/${deviceId}/cameras?usecase_id=${usecaseId}`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /** Update a portal-managed Camera_Source (Operator, Requirement 5.1). */
  async updateDeviceCamera(
    deviceId: string,
    cameraSourceId: string,
    usecaseId: string,
    body: CameraSourceMutationBody
  ): Promise<CameraMutationResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<CameraMutationResponse>(
      `/devices/${deviceId}/cameras/${encodeURIComponent(cameraSourceId)}?usecase_id=${usecaseId}`,
      { method: 'PUT', body: JSON.stringify(body) }
    );
  }

  /** Pending-delete a portal-managed Camera_Source (Operator). */
  async deleteDeviceCamera(
    deviceId: string,
    cameraSourceId: string,
    usecaseId: string
  ): Promise<CameraMutationResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<CameraMutationResponse>(
      `/devices/${deviceId}/cameras/${encodeURIComponent(cameraSourceId)}?usecase_id=${usecaseId}`,
      { method: 'DELETE' }
    );
  }

  /**
   * Re-issue a conflict's overridden portal version as a new pending
   * change (Operator, Requirement 6.4).
   */
  async reapplyCameraConflict(
    deviceId: string,
    conflictId: string,
    usecaseId: string
  ): Promise<CameraMutationResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<CameraMutationResponse>(
      `/devices/${deviceId}/cameras/conflicts/${encodeURIComponent(conflictId)}/reapply?usecase_id=${usecaseId}`,
      { method: 'POST' }
    );
  }

  /**
   * On-demand refresh: pulls the device's registry shadow through the
   * same reducer as the ingest path and returns the refreshed inventory.
   */
  async refreshDeviceCameras(
    deviceId: string,
    usecaseId: string
  ): Promise<DeviceCamerasResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<DeviceCamerasResponse>(
      `/devices/${deviceId}/cameras/refresh?usecase_id=${usecaseId}`,
      { method: 'POST' }
    );
  }

  // Static-image pin provisioning (cloud-static-camera-provisioning
  // task 9.1 — Portal_Pin_API routes in camera_registry.py)

  /**
   * Presigned PUT + staging key for a static-image pin upload (Operator,
   * cloud-static-camera-provisioning Req 1.1 upload path). The staged
   * object is validated and copied server-side by the pin submit route.
   */
  async getStaticImageUploadUrl(
    deviceId: string,
    usecaseId: string
  ): Promise<StaticImageUploadUrlResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<StaticImageUploadUrlResponse>(
      `/devices/${deviceId}/cameras/static-image/upload-url?usecase_id=${usecaseId}`,
      { method: 'POST' }
    );
  }

  /**
   * Submit a staged upload as a pin (or replace) Pin_Request for the
   * device's Static_Image_Camera (Operator, Reqs 1.1-1.5, 7.1).
   */
  async pinStaticImage(
    deviceId: string,
    usecaseId: string,
    body: { stagingKey: string; fileName: string }
  ): Promise<StaticImagePinSubmitResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<StaticImagePinSubmitResponse>(
      `/devices/${deviceId}/cameras/static-image/pin?usecase_id=${usecaseId}`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /**
   * Create a removal Pin_Request for the device's Pinned_Image
   * (Operator, Req 7.2).
   */
  async removeStaticImagePin(
    deviceId: string,
    usecaseId: string
  ): Promise<StaticImagePinSubmitResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<StaticImagePinSubmitResponse>(
      `/devices/${deviceId}/cameras/static-image/pin?usecase_id=${usecaseId}`,
      { method: 'DELETE' }
    );
  }

  /**
   * The device's static-camera provisioning status: latest Pin_Request,
   * device-reported pinned state, history, and connectivity while
   * pending (Viewer, Reqs 1.7, 1.10, 4.4-4.8, 5.7).
   */
  async getStaticImagePinStatus(
    deviceId: string,
    usecaseId: string
  ): Promise<StaticImagePinStatusResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<StaticImagePinStatusResponse>(
      `/devices/${deviceId}/cameras/static-image?usecase_id=${usecaseId}`
    );
  }

  // Static-video pin provisioning (static-camera-video-loop —
  // Portal_Video_Pin_API routes served by the CameraVideoPinHandler)

  /**
   * Presigned PUT + staging key for a static-video pin upload (Operator).
   * The staged object is validated (decoded) and copied server-side by
   * the video pin submit route.
   */
  async getStaticVideoUploadUrl(
    deviceId: string,
    usecaseId: string
  ): Promise<StaticVideoUploadUrlResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<StaticVideoUploadUrlResponse>(
      `/devices/${deviceId}/cameras/static-video/upload-url?usecase_id=${usecaseId}`,
      { method: 'POST' }
    );
  }

  /**
   * Submit a staged upload to pin (or replace) the device's
   * Static_Video_Camera video (Operator). The Portal validates the video
   * asynchronously, decoding its first and last frames (up to a minute):
   * the response (202) only accepts the submission; poll
   * `getStaticVideoPinStatus` for `validation` and then `latest`.
   */
  async pinStaticVideo(
    deviceId: string,
    usecaseId: string,
    body: { stagingKey: string; fileName: string }
  ): Promise<StaticVideoValidationSubmitResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<StaticVideoValidationSubmitResponse>(
      `/devices/${deviceId}/cameras/static-video/pin?usecase_id=${usecaseId}`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /** Create a removal Video_Pin_Request for the device's Pinned_Video (Operator). */
  async removeStaticVideoPin(
    deviceId: string,
    usecaseId: string
  ): Promise<StaticVideoPinSubmitResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<StaticVideoPinSubmitResponse>(
      `/devices/${deviceId}/cameras/static-video/pin?usecase_id=${usecaseId}`,
      { method: 'DELETE' }
    );
  }

  /**
   * The device's static-video provisioning status: the latest submission's
   * validation, the latest Video_Pin_Request, device-reported state,
   * history, and connectivity while pending (Viewer).
   */
  async getStaticVideoPinStatus(
    deviceId: string,
    usecaseId: string
  ): Promise<StaticVideoPinStatusResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<StaticVideoPinStatusResponse>(
      `/devices/${deviceId}/cameras/static-video?usecase_id=${usecaseId}`
    );
  }

  // Device Logs endpoints
  async getDeviceLogGroups(deviceId: string, usecaseId: string): Promise<{
    device_id: string;
    log_groups: Array<{
      log_group_name: string;
      component_type: 'system' | 'user';
      component_name: string;
      creation_time?: number;
      stored_bytes: number;
      retention_days?: number;
    }>;
    count: number;
  }> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request(`/devices/${deviceId}/logs?usecase_id=${usecaseId}`);
  }

  async getDeviceLogs(
    deviceId: string,
    componentName: string,
    usecaseId: string,
    params?: {
      start_time?: number;
      end_time?: number;
      limit?: number;
      next_token?: string;
      filter_pattern?: string;
    }
  ): Promise<{
    device_id: string;
    component_name: string;
    log_group_name: string;
    logs: Array<{
      timestamp: number;
      message: string;
      log_stream_name: string;
      ingestion_time?: number;
    }>;
    count: number;
    start_time: number;
    end_time: number;
    next_token?: string;
  }> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    const queryParams = new URLSearchParams({ usecase_id: usecaseId });
    if (params?.start_time) queryParams.set('start_time', params.start_time.toString());
    if (params?.end_time) queryParams.set('end_time', params.end_time.toString());
    if (params?.limit) queryParams.set('limit', params.limit.toString());
    if (params?.next_token) queryParams.set('next_token', params.next_token);
    if (params?.filter_pattern) queryParams.set('filter_pattern', params.filter_pattern);
    
    return this.request(`/devices/${deviceId}/logs/${encodeURIComponent(componentName)}?${queryParams}`);
  }

  async analyzeLogs(
    deviceId: string,
    usecaseId: string,
    params?: {
      hours?: number;
    }
  ): Promise<{
    analysis: {
      device_id: string;
      analysis_timestamp: string;
      issues_detected: number;
      critical_count: number;
      high_count: number;
      medium_count: number;
      low_count: number;
      issues: Array<{
        issue_id: string;
        title: string;
        severity: 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW';
        likely_causes: string[];
        recommended_actions: string[];
        prevention_tips: string[];
      }>;
      next_steps: string[];
    };
  }> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    const queryParams = new URLSearchParams({ usecase_id: usecaseId });
    if (params?.hours) queryParams.set('hours', params.hours.toString());
    
    return this.request(
      `/devices/${deviceId}/logs/analyze?${queryParams}`,
      { method: 'POST' }
    );
  }

  // SSH tunnel (AWS IoT Secure Tunneling) endpoints
  async getSshTunnelStatus(deviceId: string, usecaseId: string): Promise<{
    device_id: string;
    enabled: boolean;
    component_version?: string | null;
    device_arch?: string | null;
    // Max SecureTunneling version deployable to this arch (e.g. '1.1.3' on
    // JP5, where >= 2.0.0 is GLIBC-incompatible); null when uncapped.
    secure_tunneling_max_version?: string | null;
  }> {
    return this.request(`/devices/${deviceId}/ssh-tunnel?usecase_id=${usecaseId}`);
  }

  async setSshTunnel(deviceId: string, usecaseId: string, enabled: boolean, osUser?: string): Promise<{
    device_id: string;
    enabled: boolean;
    os_user?: string | null;
    deployment_id?: string;
    message: string;
  }> {
    return this.request(`/devices/${deviceId}/ssh-tunnel?usecase_id=${usecaseId}`, {
      method: 'POST',
      body: JSON.stringify({ enabled, osUser }),
    });
  }

  async openSshTunnel(deviceId: string, usecaseId: string, lifetimeMinutes?: number): Promise<{
    device_id: string;
    tunnel_id: string;
    region: string;
    source_access_token: string;
    lifetime_minutes: number;
    message: string;
  }> {
    const qs = new URLSearchParams({ usecase_id: usecaseId });
    if (lifetimeMinutes) qs.set('lifetime_minutes', String(lifetimeMinutes));
    return this.request(`/devices/${deviceId}/ssh-tunnel/open?${qs}`, { method: 'POST' });
  }

  // Device registration endpoints (station-quick-setup)

  /**
   * Register a new device from the portal, returning the created
   * Device_Registration together with the one-line Setup_Command and its
   * token expiry (station-quick-setup Requirement 1.1). Requires the
   * manage-devices permission — the backend enforces it. A 400 identifies
   * each missing/invalid field (1.2, 1.9); a 409 identifies a conflicting
   * device name (1.3).
   */
  async registerDevice(
    input: RegisterDeviceInput
  ): Promise<RegistrationWithCommand> {
    return this.request<RegistrationWithCommand>('/device-registrations', {
      method: 'POST',
      body: JSON.stringify(input),
    });
  }

  /**
   * List the Device_Registrations for a Use_Case with their Setup_Status
   * and token expiry, never token material (station-quick-setup
   * Requirement 6.3).
   */
  async listDeviceRegistrations(
    usecaseId: string
  ): Promise<DeviceRegistrationsResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<DeviceRegistrationsResponse>(
      `/device-registrations?usecase_id=${encodeURIComponent(usecaseId)}`
    );
  }

  /**
   * List the existing IoT Thing Group names in the Use_Case account for
   * Device_Group selection (station-quick-setup Requirement 1.7).
   */
  async listThingGroups(usecaseId: string): Promise<ThingGroupsResponse> {
    if (!usecaseId) {
      throw new Error('usecase_id is required');
    }
    return this.request<ThingGroupsResponse>(
      `/device-registrations/thing-groups?usecase_id=${encodeURIComponent(usecaseId)}`
    );
  }

  /**
   * Regenerate the Setup_Command for a Device_Registration, invalidating
   * any prior Setup_Token and returning an updated command (station-quick-
   * setup Requirements 2.5, 6.4). A 4xx indicates the registration is
   * already `completed` (2.8).
   */
  async regenerateSetupCommand(
    registrationId: string
  ): Promise<RegistrationWithCommand> {
    return this.request<RegistrationWithCommand>(
      `/device-registrations/${encodeURIComponent(registrationId)}/command`,
      { method: 'POST' }
    );
  }

  /**
   * Delete a non-completed Device_Registration, invalidating its
   * Setup_Token (station-quick-setup Requirement 6.6). A 4xx indicates the
   * registration is `completed` and cannot be deleted (6.9).
   */
  async deleteDeviceRegistration(
    registrationId: string
  ): Promise<{ message: string }> {
    return this.request<{ message: string }>(
      `/device-registrations/${encodeURIComponent(registrationId)}`,
      { method: 'DELETE' }
    );
  }

  // Training endpoints
  async listTrainingJobs(usecaseId?: string): Promise<{ jobs: any[]; count: number }> {
    const query = usecaseId ? `?usecase_id=${usecaseId}` : '';
    return this.request<{ jobs: any[]; count: number }>(`/training${query}`);
  }

  async getTrainingJob(id: string): Promise<any> {
    return this.request<any>(`/training/${id}`);
  }

  // Workteams endpoints
  async listWorkteams(usecaseId: string): Promise<{
    workteams: Array<{
      name: string;
      arn: string;
      description: string;
      member_count: number;
    }>;
    count: number;
  }> {
    const queryParams = new URLSearchParams({ usecase_id: usecaseId });
    return this.request(`/workteams?${queryParams}`);
  }

  // Labeling endpoints
  async listLabelingJobs(params: {
    usecase_id: string;
    status?: string;
  }): Promise<{
    jobs: Array<{
      job_id: string;
      job_name: string;
      status: string;
      task_type: string;
      image_count: number;
      labeled_objects?: number;
      progress_percent?: number;
      created_at: number;
      updated_at: number;
    }>;
    count: number;
  }> {
    const queryParams = new URLSearchParams({
      usecase_id: params.usecase_id,
      ...(params.status && { status: params.status }),
    });
    return this.request(`/labeling?${queryParams}`);
  }

  async createLabelingJob(data: {
    usecase_id: string;
    job_name: string;
    dataset_prefix: string;
    task_type: string;
    /**
     * Mandatory Labeling_Backend discriminator (dda-data-labeling
     * Requirement 1.1): 'GroundTruth' submits through the existing
     * SageMaker flow unchanged; 'DDA' creates a portal-native job.
     */
    labeling_backend: 'DDA' | 'GroundTruth';
    // Ground Truth fields (labeling_backend='GroundTruth').
    label_categories?: string[];
    workforce_arn?: string;
    instructions?: string;
    num_workers_per_object?: number;
    task_time_limit?: number;
    mask_prefix?: string;
    enable_automated_labeling?: boolean;
    // DDA fields (labeling_backend='DDA', dda-data-labeling
    // Requirements 4.1-4.4, 8.1, 9.2).
    label_set?: string[];
    team_id?: string;
    example_images?: { good: string[]; bad: string[] };
    auto_label?: {
      enabled: boolean;
      model?: string;
      detection_prompt?: string;
      /**
       * Downscale_Setting persisted with the job for the `llm:` family
       * only: `null` is Downscale_Off, an integer is one Max_Image_Edge
       * value (llm-model-token-and-image-sizing Requirements 5.2, 5.7,
       * 10.4).
       */
      downscale_max_edge?: number | null;
      /**
       * Token_Budget_Selection persisted with the job for the `llm:`
       * family only; omitted when the control is empty so the
       * Effective_Token_Budget resolves from the Model_Token_Limits and
       * the default (Requirements 3.6, 3.10).
       */
      token_budget?: number;
      /**
       * Per-label Grounding DINO text prompt overrides for the
       * `grounded-sam` family only: keys are a subset of the submitted
       * label_set, values transmitted character-for-character as
       * entered, and the key is omitted entirely when no override
       * survives trimming (grounded-sam-autolabel Requirements 2.3,
       * 2.4).
       */
      prompt_overrides?: Record<string, string>;
    };
    /**
     * Few_Shot_Option for the `llm:` auto-label family
     * (llm-autolabel-prompt-tuning Requirements 6.4, 6.9, 10.6). Persisted
     * as `auto_label.few_shot`; `enabled: false` is the outcome for a
     * non-`llm:` selection and omitting the field keeps the pre-feature
     * job record byte-identical.
     */
    few_shot?: { enabled: boolean; examples?: PreviewFewShotExample[] };
    skip_verification?: boolean;
    bedrock_model_id?: string;
    per_label_prompts?: Record<string, string>;
  }): Promise<{
    job_id: string;
    sagemaker_job_name?: string;
    status: string;
    message: string;
  }> {
    return this.request('/labeling', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async getLabelingJob(jobId: string): Promise<{
    job: {
      job_id: string;
      usecase_id: string;
      job_name: string;
      sagemaker_job_name: string;
      status: string;
      task_type: string;
      dataset_prefix: string;
      image_count: number;
      label_categories: string[];
      labeled_objects?: number;
      human_labeled?: number;
      machine_labeled?: number;
      failed_objects?: number;
      progress_percent?: number;
      manifest_s3_uri: string;
      output_s3_uri: string;
      output_manifest_s3_uri?: string;
      workforce_arn: string;
      created_at: number;
      created_by: string;
      updated_at: number;
      completed_at?: number;
      failure_reason?: string;
      console_url?: string;
      worker_portal_url?: string;
      // DDA job fields (labeling_backend='DDA', dda-data-labeling
      // Requirements 5.4, 6.4, 6.6, 11.1, 11.2, 11.10).
      labeling_backend?: 'DDA' | 'GroundTruth';
      label_set?: string[];
      team_id?: string;
      submitted_count?: number;
      member_progress?: LabelingMemberProgress[];
      unassigned_count?: number;
      blocked?: boolean;
      notifications_skipped?: boolean;
      notification_failures?: LabelingNotificationFailure[];
      skip_verification?: boolean;
      review_ready?: boolean;
      /**
       * Set once a Skip_Verification job's admin review has been
       * finalized; a truthy value makes the job ineligible for the
       * re-run pre-labels action
       * (grounded-sam-prompt-guardrails-and-prelabel-retry
       * Requirements 7.1, 7.2).
       */
      review_finalized?: boolean;
      stopped_at?: number;
      // Pre-label progress counts over active tasks (llm-auto-labeling
      // Requirements 10.1, 10.3).
      prelabel_available_count?: number;
      prelabel_failed_count?: number;
      /**
       * Failure_Reason_Summary: the distinct `prelabel_error` values
       * among the job's active Failed pre-label tasks, each with its
       * occurrence count, ordered by descending count and capped at 5
       * distinct reasons; present only when at least one Failed
       * pre-label task exists
       * (grounded-sam-prompt-guardrails-and-prelabel-retry
       * Requirements 4.1, 4.2).
       */
      prelabel_failure_reasons?: { reason: string; count: number }[];
      // Auto-label configuration persisted on the job item and returned
      // as-is; `detection_prompt` is present only for the `llm:` family
      // (llm-auto-labeling Requirement 10.1).
      auto_label?: {
        enabled?: boolean;
        model?: string;
        detection_prompt?: string;
        /**
         * Per-label Grounding DINO text prompt overrides persisted for
         * the `grounded-sam` family only: keys are a subset of the
         * job's label_set, values held verbatim as entered; absent for
         * every other family and for override-free grounded-sam jobs
         * (grounded-sam-autolabel Requirements 2.3, 2.4).
         */
        prompt_overrides?: Record<string, string>;
      };
    };
  }> {
    return this.request(`/labeling/${jobId}`);
  }

  async getLabelingJobManifest(jobId: string): Promise<{
    manifest_uri: string;
    job_id: string;
  }> {
    return this.request(`/labeling/${jobId}/manifest`);
  }

  // DDA labeling endpoints (dda-data-labeling).

  /**
   * List the Labeling_Teams scoped to a Use_Case with each team's member
   * identities and emails (dda-data-labeling Requirement 3.8).
   */
  async listLabelingTeams(usecaseId: string): Promise<{
    teams: LabelingTeam[];
    count: number;
  }> {
    const queryParams = new URLSearchParams({ usecase_id: usecaseId });
    return this.request(`/labeling-teams?${queryParams}`);
  }

  /**
   * Create a Labeling_Team scoped to a Use_Case (dda-data-labeling
   * Requirements 3.1, 3.2). A 4xx indicates a name validation failure.
   */
  async createLabelingTeam(data: {
    usecase_id: string;
    team_name: string;
  }): Promise<{ team: LabelingTeam; message?: string }> {
    return this.request('/labeling-teams', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  /**
   * Add a Data_Labeler user to a Labeling_Team (dda-data-labeling
   * Requirements 3.3–3.5). A 4xx indicates a missing Data_Labeler role or
   * duplicate membership.
   */
  async addTeamMember(
    teamId: string,
    userId: string
  ): Promise<{ message: string }> {
    return this.request(
      `/labeling-teams/${encodeURIComponent(teamId)}/members`,
      {
        method: 'POST',
        body: JSON.stringify({ user_id: userId }),
      }
    );
  }

  /**
   * Remove a member from a Labeling_Team; the member's unsubmitted
   * Task_Assignments in InProgress jobs are reassigned server-side
   * (dda-data-labeling Requirements 3.6, 5.3, 5.4).
   */
  async removeTeamMember(
    teamId: string,
    userId: string
  ): Promise<{ message: string }> {
    return this.request(
      `/labeling-teams/${encodeURIComponent(teamId)}/members/${encodeURIComponent(userId)}`,
      { method: 'DELETE' }
    );
  }

  /**
   * Delete a Labeling_Team (dda-data-labeling Requirement 3.1). A 409
   * indicates the team is referenced by an InProgress labeling job and
   * cannot be deleted yet.
   */
  async deleteLabelingTeam(teamId: string): Promise<{ message: string }> {
    return this.request(`/labeling-teams/${encodeURIComponent(teamId)}`, {
      method: 'DELETE',
    });
  }

  /**
   * Stop an InProgress DDA Labeling_Job, retaining submitted annotations
   * (dda-data-labeling Requirements 11.4, 11.5, 11.9). A 4xx indicates the
   * job is not InProgress; a 5xx indicates the job was not stopped.
   */
  async stopLabelingJob(jobId: string): Promise<{
    job_id: string;
    status: string;
    stopped_at?: number;
    message?: string;
  }> {
    return this.request(`/labeling/${encodeURIComponent(jobId)}/stop`, {
      method: 'POST',
    });
  }

  /**
   * Request deletion of a resting DDA Labeling_Job (status Completed,
   * Failed, Stopped, DeleteFailed, or Deleting as the idempotent
   * re-trigger); the 202 answer carries `status: 'Deleting'` and the async
   * cleanup removes the job's task assignments and pre-label/annotation
   * artifacts while retaining the dataset images and any generated
   * training manifest (labeling-job-cleanup-work-stealing-and-podium
   * Requirements 1.1, 1.5, 4.4). A 400 indicates a Ground Truth job or a
   * job that must be stopped first; a 404 indicates the job does not
   * exist.
   */
  async deleteLabelingJob(jobId: string): Promise<{
    job_id: string;
    status: string;
    message?: string;
  }> {
    return this.request(`/labeling/${encodeURIComponent(jobId)}`, {
      method: 'DELETE',
    });
  }

  /**
   * Re-run Pre_Label generation for a DDA Labeling_Job's Failed
   * pre-label tasks, optionally replacing a grounded-sam job's
   * `prompt_overrides` in the same request; the body field is omitted
   * for a pure retry (grounded-sam-prompt-guardrails-and-prelabel-retry
   * Requirements 5.1, 7.5). A 4xx indicates an ineligible job or a
   * prompt-guardrail violation; a 202 carries the retried task count.
   */
  async rerunPrelabels(
    jobId: string,
    body?: { prompt_overrides?: Record<string, string> }
  ): Promise<{
    job_id: string;
    retried_count: number;
    message?: string;
  }> {
    return this.request(
      `/labeling/${encodeURIComponent(jobId)}/rerun-prelabels`,
      {
        method: 'POST',
        ...(body !== undefined && { body: JSON.stringify(body) }),
      }
    );
  }

  /**
   * List the jobs in which the caller holds at least one unsubmitted
   * Task_Assignment, with submitted/remaining counts (dda-data-labeling
   * Requirements 2.4, 7.10). Empty list when none exist.
   */
  async getLabelerJobs(): Promise<{
    jobs: LabelerJobSummary[];
    count: number;
  }> {
    return this.request('/labeler/jobs');
  }

  /**
   * Fetch the caller's next presentable unsubmitted Task_Assignment for a
   * job — presigned image URL, Pre_Label when available, instructions and
   * example-image URLs — or the completion payload when none remain
   * (dda-data-labeling Requirements 7.1, 7.2, 8.3, 12.6).
   */
  async getNextTask(jobId: string): Promise<LabelerNextTaskResponse> {
    return this.request(`/labeler/jobs/${encodeURIComponent(jobId)}/next`);
  }

  /**
   * Fetch the job's team-pool state for the caller: the count of
   * Stealable_Tasks, the Job_Complete condition, and the Winner_Podium
   * entries exactly when the job is complete
   * (labeling-job-cleanup-work-stealing-and-podium Requirements 6.1, 8.2).
   * A 403 indicates the caller is not a current member of the job's
   * Labeling_Team or the job is missing or Ground Truth.
   */
  async getLabelerJobPool(jobId: string): Promise<LabelerJobPoolResponse> {
    return this.request(`/labeler/jobs/${encodeURIComponent(jobId)}/pool`);
  }

  /**
   * Take exactly one Stealable_Task from a teammate (or the UNASSIGNED
   * pool) in an InProgress team job; the transferred task is then served
   * through the existing next-task flow
   * (labeling-job-cleanup-work-stealing-and-podium Requirements 5.1, 6.3).
   * A 409 indicates no stealable tasks remain or the job is not
   * InProgress; a 403 indicates the caller is not a current member of the
   * job's Labeling_Team or the job is missing or Ground Truth.
   */
  async stealTask(jobId: string): Promise<StealTaskResponse> {
    return this.request(`/labeler/jobs/${encodeURIComponent(jobId)}/steal`, {
      method: 'POST',
    });
  }

  /**
   * Submit the annotation for a Task_Assignment, marking it submitted
   * (dda-data-labeling Requirements 7.7–7.9, 11.8). A 4xx indicates an
   * incomplete annotation or a Stopped job; a 5xx means the annotation was
   * not saved and the task remains unsubmitted.
   */
  async submitTask(
    taskId: string,
    jobId: string,
    annotation: DdaAnnotation
  ): Promise<{
    message: string;
    submitted_count?: number;
    remaining_count?: number;
  }> {
    // job_id is required in the body: task ids are only unique within a
    // job (both are table keys), so the route cannot resolve the task
    // without it.
    return this.request(`/labeler/tasks/${encodeURIComponent(taskId)}/submit`, {
      method: 'POST',
      body: JSON.stringify({ job_id: jobId, annotation }),
    });
  }

  /**
   * Record that a Task_Assignment's image could not be retrieved or
   * rendered; the task is withheld from labeling (dda-data-labeling
   * Requirement 7.12).
   */
  async reportPresentationFailure(
    taskId: string,
    jobId: string,
    reason: string
  ): Promise<{ message: string }> {
    return this.request(
      `/labeler/tasks/${encodeURIComponent(taskId)}/presentation-failure`,
      {
        method: 'POST',
        body: JSON.stringify({ job_id: jobId, reason }),
      }
    );
  }

  /**
   * Fetch a fresh 15-minute presigned URL for a task's image after the
   * prior URL expires; client-side annotation state is untouched
   * (dda-data-labeling Requirement 12.7).
   */
  async refreshTaskImageUrl(
    taskId: string,
    jobId?: string
  ): Promise<{
    image_url: string;
    image_url_expires_at?: number;
  }> {
    // job_id disambiguates when the caller has same-numbered tasks in
    // more than one job (task ids are only unique within a job).
    const query = jobId ? `?job_id=${encodeURIComponent(jobId)}` : '';
    return this.request(
      `/labeler/tasks/${encodeURIComponent(taskId)}/image-url${query}`
    );
  }

  /**
   * Fetch the paginated Admin_Review results for a Skip_Verification_Mode
   * job: every dataset image with its auto-labeled result or failed status
   * and current decision (dda-data-labeling Requirement 9.5).
   */
  async getReview(
    jobId: string,
    nextToken?: string
  ): Promise<ReviewResponse> {
    const query = nextToken
      ? `?next_token=${encodeURIComponent(nextToken)}`
      : '';
    return this.request(
      `/labeling/${encodeURIComponent(jobId)}/review${query}`
    );
  }

  /**
   * Batch-save accept/reject decisions for Admin_Review results; decisions
   * remain mutable until the review is finalized (dda-data-labeling
   * Requirement 9.6).
   */
  async saveReviewDecisions(
    jobId: string,
    decisions: Record<string, 'accepted' | 'rejected'>
  ): Promise<{ message: string }> {
    return this.request(
      `/labeling/${encodeURIComponent(jobId)}/review/decisions`,
      {
        method: 'POST',
        body: JSON.stringify({ decisions }),
      }
    );
  }

  /**
   * Finalize the Admin_Review, triggering manifest generation over exactly
   * the accepted results (dda-data-labeling Requirements 9.7–9.9). A 4xx
   * indicates undecided results or zero accepted results.
   */
  async finalizeReview(jobId: string): Promise<{
    job_id: string;
    status?: string;
    message?: string;
  }> {
    return this.request(
      `/labeling/${encodeURIComponent(jobId)}/review/finalize`,
      { method: 'POST' }
    );
  }

  // Prompt_Tuning_Preview endpoints (llm-autolabel-prompt-tuning).
  // A Preview_Run is asynchronous: this route starts it and returns its
  // identifier, and the caller short-polls getPreviewRun for progressive
  // per-sample results.

  /**
   * Start a Preview_Run over the selected Sample_Images with the currently
   * configured model, Detection_Prompt, modality, Label_Set and
   * Few_Shot_Option (llm-autolabel-prompt-tuning Requirement 1.3). No
   * Labeling_Job, Task_Assignment or pipeline Pre_Label is created (1.6).
   * A 400 enumerates every violated validation rule, a 403 carries the
   * fixed `{error: 'Not authorized'}` body whether or not the Use_Case or
   * referenced objects exist, and a 409 indicates a Preview_Run is already
   * in progress for this user and Use_Case.
   */
  async startPreviewRun(
    body: StartPreviewRunRequest
  ): Promise<StartPreviewRunResponse> {
    return this.request<StartPreviewRunResponse>('/labeling-preview/runs', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  /**
   * Poll a Preview_Run: its status plus exactly one entry per requested
   * Sample_Image in request order, each carrying its state and — once
   * resolved — the failure category and reason plus a presigned
   * `result_url` for its `PreviewResultPayload`
   * (llm-autolabel-prompt-tuning Requirements 3.5, 4.6, 9.6). A 404 means
   * the run id is unknown or the run belongs to another user.
   */
  async getPreviewRun(runId: string): Promise<PreviewRunResponse> {
    return this.request<PreviewRunResponse>(
      `/labeling-preview/runs/${encodeURIComponent(runId)}`
    );
  }

  async transformManifest(data: {
    usecase_id: string;
    source_manifest_uri: string;
    output_manifest_uri?: string;
    task_type?: 'classification' | 'segmentation';
  }): Promise<{
    message: string;
    transformed_manifest_uri: string;
    stats: {
      total_entries: number;
      transformed: number;
      skipped: number;
      errors: string[];
    };
    detected_attributes: {
      label_attr: string;
      metadata_attr: string;
    };
    dda_attributes: {
      label: string;
      metadata: string;
    };
    sample_entry: any;
  }> {
    return this.request('/training/transform-manifest', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async createTrainingJob(data: {
    usecase_id: string;
    model_source?: string;
    model_name: string;
    model_version: string;
    model_type: string;
    dataset_manifest_s3: string;
    instance_type: string;
    max_runtime_seconds?: number;
    hyperparameters?: Record<string, any> | DetectionHyperparameters;
    auto_compile?: boolean;
    compilation_targets?: string[];
    // object_detection only (rfdetr-training-and-transfer-learning Req 3.2 / 6.3):
    /** Detector family; the backend defaults a missing value to 'yolo'. */
    detection_arch?: DetectionArch;
    /** Starting weights; omitted = the arch's published checkpoint. */
    base_model?: BaseModelRef;
    /** Optional override of the manifest's class-map order (base-model prefill). */
    class_names?: string[];
    /** instance_segmentation only (rfdetr-seg-support Req 5.5): how the masks are packaged; default 'instance'. */
    output_mode?: OutputMode;
  }): Promise<{ training_job_id: string; message: string }> {
    return this.request<{ training_job_id: string; message: string }>('/training', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  /**
   * What the Create Training "Base model" control offers for one detector
   * family (Req 6.1): the arch's published checkpoints, the use case's
   * Completed portal-trained detectors of that arch, and its imported
   * records marked fine-tunable for that arch. A thin client-side filter
   * over `GET /training` — imported models are `TrainingJobs` records too
   * (`source='imported'`), and `resolve_base_model` looks every non-published
   * `ref` up in that table, so no other list is needed and no new Lambda.
   */
  async listDetectionBaseModels(usecaseId: string, arch: DetectionArch): Promise<DetectionBaseModels> {
    const { jobs } = await this.listTrainingJobs(usecaseId);
    return groupDetectionBaseModels((jobs || []) as TrainingJobRecord[], arch);
  }

  async getTrainingLogs(id: string, nextToken?: string): Promise<{ 
    training_id: string;
    training_job_name: string;
    logs: Array<{
      timestamp: number;
      message: string;
      ingestionTime?: number;
    }>;
    nextForwardToken?: string;
    nextBackwardToken?: string;
    message?: string;
  }> {
    const query = nextToken ? `?nextToken=${nextToken}` : '';
    return this.request(`/training/${id}/logs${query}`);
  }

  async downloadTrainingLogs(id: string): Promise<string> {
    const token = localStorage.getItem('idToken');
    const headers: Record<string, string> = {};
    
    if (token) {
      headers['Authorization'] = `Bearer ${token}`;
    }

    const response = await fetch(`${this.baseUrl}/training/${id}/logs/download`, {
      headers,
    });

    if (!response.ok) {
      throw new Error(`Failed to download logs: ${response.statusText}`);
    }

    return response.text();
  }

  async stopTrainingJob(id: string): Promise<{ message: string }> {
    return this.request<{ message: string }>(`/training/${id}/stop`, {
      method: 'POST',
    });
  }

  // Compilation endpoints
  async startCompilation(trainingId: string, targets: string[]): Promise<{
    training_id: string;
    compilation_jobs: Array<{
      target: string;
      compilation_job_name: string;
      compilation_job_arn: string;
      status: string;
    }>;
    message: string;
  }> {
    return this.request(`/training/${trainingId}/compile`, {
      method: 'POST',
      body: JSON.stringify({ targets }),
    });
  }

  async getCompilationStatus(trainingId: string): Promise<{
    training_id: string;
    compilation_jobs: Array<{
      target: string;
      compilation_job_name: string;
      compilation_job_arn: string;
      status: string;
      compiled_model_s3?: string;
      failure_reason?: string;
      error?: string;
    }>;
  }> {
    return this.request(`/training/${trainingId}/compile`);
  }

  // Packaging endpoints
  async startPackaging(
    trainingId: string,
    targets?: string[],
    autoTriggered?: boolean,
    options?: {
      signal?: AbortSignal;
      /**
       * RF-DETR-Seg only (rfdetr-seg-support Req 6.4): re-package with this
       * Output_Mode instead of the record's. Sent as `output_mode` only when
       * given, so every other caller's body is unchanged.
       */
      outputMode?: OutputMode;
    }
  ): Promise<{
    training_id: string;
    packaged_components: Array<{
      target: string;
      component_package_s3?: string;
      status: string;
      error?: string;
    }>;
    message: string;
    component_creation_triggered?: boolean;
  }> {
    // auto_triggered chains packaging -> greengrass publish (component creation).
    const body: { targets?: string[]; auto_triggered?: boolean; output_mode?: OutputMode } = {
      targets,
      auto_triggered: autoTriggered,
    };
    if (options?.outputMode !== undefined) body.output_mode = options.outputMode;
    return this.request(`/training/${trainingId}/package`, {
      method: 'POST',
      body: JSON.stringify(body),
      // Client-side abort/timeout support only; the request body is unchanged.
      signal: options?.signal,
    });
  }

  // Greengrass publish endpoints
  async publishGreengrassComponent(
    trainingId: string,
    componentName: string,
    componentVersion: string,
    friendlyName?: string,
    targets?: string[],
    options?: { signal?: AbortSignal }
  ): Promise<{
    training_id: string;
    component_name: string;
    component_version: string;
    published_components: Array<{
      target: string;
      platform: string;
      component_name: string;
      component_version: string;
      component_arn?: string;
      status: string;
      error?: string;
    }>;
    message: string;
  }> {
    return this.request(`/training/${trainingId}/publish`, {
      method: 'POST',
      body: JSON.stringify({
        component_name: componentName,
        component_version: componentVersion,
        friendly_name: friendlyName,
        targets,
      }),
      // Client-side abort/timeout support only; the request body is unchanged.
      signal: options?.signal,
    });
  }

  // Pre-labeled datasets endpoints
  async listPreLabeledDatasets(usecaseId: string): Promise<{
    datasets: Array<{
      dataset_id: string;
      usecase_id: string;
      name: string;
      description?: string;
      manifest_s3_uri: string;
      image_count: number;
      label_attribute: string;
      label_stats: Record<string, number>;
      task_type: string;
      created_at: number;
      created_by: string;
      updated_at: number;
    }>;
    count: number;
  }> {
    const queryParams = new URLSearchParams({ usecase_id: usecaseId });
    return this.request(`/datasets/pre-labeled?${queryParams}`);
  }

  async getPreLabeledDataset(datasetId: string): Promise<{
    dataset: {
      dataset_id: string;
      usecase_id: string;
      name: string;
      description?: string;
      manifest_s3_uri: string;
      image_count: number;
      label_attribute: string;
      label_stats: Record<string, number>;
      task_type: string;
      created_at: number;
      created_by: string;
      updated_at: number;
    };
  }> {
    return this.request(`/datasets/pre-labeled/${datasetId}`);
  }

  async createPreLabeledDataset(data: {
    usecase_id: string;
    name: string;
    description?: string;
    manifest_s3_uri: string;
    task_type: string;
    label_attribute: string;
    image_count: number;
    label_stats: Record<string, number>;
    created_by: string;
  }): Promise<{
    dataset_id: string;
    message: string;
  }> {
    return this.request('/datasets/pre-labeled', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async deletePreLabeledDataset(datasetId: string): Promise<{ message: string }> {
    return this.request<{ message: string }>(`/datasets/pre-labeled/${datasetId}`, {
      method: 'DELETE',
    });
  }

  async validateManifest(data: {
    usecase_id: string;
    manifest_s3_uri: string;
  }): Promise<{
    valid: boolean;
    errors: string[];
    warnings: string[];
    stats: {
      total_images: number;
      task_type: string;
      label_distribution: Record<string, number>;
      sample_entries: any[];
    };
  }> {
    return this.request('/datasets/validate-manifest', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async browseS3Bucket(usecaseId: string, prefix: string = ''): Promise<{
    bucket: string;
    current_prefix: string;
    breadcrumbs: Array<{ name: string; prefix: string }>;
    folders: Array<{
      name: string;
      prefix: string;
      type: 'folder';
    }>;
    files: Array<{
      name: string;
      key: string;
      size: number;
      size_mb: number;
      last_modified: string;
      type: 'file' | 'manifest' | 'image';
      s3_uri: string;
    }>;
    folder_count: number;
    file_count: number;
  }> {
    const queryParams = new URLSearchParams({
      usecase_id: usecaseId,
      prefix: prefix,
    });
    return this.request(`/datasets/pre-labeled/browse?${queryParams}`);
  }

  // Component endpoints
  async listComponents(params: {
    usecase_id: string;
    scope?: 'PRIVATE' | 'PUBLIC';
    search?: string;
    sort_by?: 'component_name' | 'creation_timestamp';
    sort_order?: 'asc' | 'desc';
  }): Promise<{
    components: Array<{
      arn: string;
      component_name: string;
      latest_version: {
        arn: string;
        componentName: string;
        componentVersion: string;
        creationTimestamp: string;
        description?: string;
        status: string;
        platforms: Array<{
          name?: string;
          attributes?: Record<string, string>;
        }>;
      };
      description: string;
      publisher: string;
      creation_timestamp: string;
      status: string;
      platforms: Array<{
        name?: string;
        attributes?: Record<string, string>;
      }>;
      tags: Record<string, string>;
      component_type: string;
      deployment_info: {
        total_deployments: number;
        active_deployments: number;
        deployed_devices: string[];
        device_count: number;
      };
    }>;
    total_count: number;
  }> {
    const queryParams = new URLSearchParams({
      usecase_id: params.usecase_id,
      ...(params.scope && { scope: params.scope }),
      ...(params.search && { search: params.search }),
      ...(params.sort_by && { sort_by: params.sort_by }),
      ...(params.sort_order && { sort_order: params.sort_order }),
    });
    return this.request(`/components?${queryParams}`);
  }

  async getComponent(arn: string, usecaseId: string): Promise<{
    arn: string;
    component_name: string;
    description: string;
    publisher: string;
    creation_timestamp: string;
    status: string;
    platforms: Array<{
      name?: string;
      attributes?: Record<string, string>;
    }>;
    tags: Record<string, string>;
    component_type: string;
    versions: Array<{
      arn: string;
      componentName: string;
      componentVersion: string;
      creationTimestamp: string;
      description?: string;
      status: string;
      platforms: Array<{
        name?: string;
        attributes?: Record<string, string>;
      }>;
    }>;
    deployment_info: {
      total_deployments: number;
      active_deployments: number;
      deployed_devices: string[];
      device_count: number;
    };
    recipe: {
      RecipeFormatVersion: string;
      ComponentName: string;
      ComponentVersion: string;
      ComponentType: string;
      ComponentPublisher?: string;
      ComponentConfiguration?: {
        DefaultConfiguration?: Record<string, any>;
      };
      ComponentDependencies?: Record<string, {
        VersionRequirement: string;
        DependencyType: string;
      }>;
      Manifests?: Array<{
        Platform: {
          name?: string;
          attributes?: Record<string, string>;
        };
        Lifecycle?: Record<string, {
          Script?: string;
          Timeout?: number;
          requiresPrivilege?: boolean;
          runWith?: {
            posixUser?: string;
            windowsUser?: string;
          };
        }>;
        Artifacts?: Array<{
          Uri: string;
          Digest?: string;
          Algorithm?: string;
          Unarchive?: string;
          Permission?: {
            Read?: string;
            Execute?: string;
          };
        }>;
      }>;
      Lifecycle?: Record<string, any>;
    };
  }> {
    const queryParams = new URLSearchParams({ usecase_id: usecaseId });
    return this.request(`/components/${encodeURIComponent(arn)}?${queryParams}`);
  }

  async deleteComponent(arn: string, usecaseId: string): Promise<{ message: string }> {
    const queryParams = new URLSearchParams({ usecase_id: usecaseId });
    return this.request<{ message: string }>(`/components/${encodeURIComponent(arn)}?${queryParams}`, {
      method: 'DELETE',
    });
  }

  // Deployment endpoints
  async listDeployments(usecaseId: string): Promise<{
    deployments: Array<{
      deployment_id: string;
      deployment_name: string;
      target_arn: string;
      revision_id: string;
      deployment_status: string;
      is_latest_for_target: boolean;
      creation_timestamp: string;
      usecase_id: string;
    }>;
    count: number;
  }> {
    return this.request(`/deployments?usecase_id=${usecaseId}`);
  }

  async getDeployment(deploymentId: string, usecaseId: string): Promise<{
    deployment: {
      deployment_id: string;
      deployment_name: string;
      target_arn: string;
      revision_id: string;
      deployment_status: string;
      iot_job_id: string;
      iot_job_arn: string;
      is_latest_for_target: boolean;
      creation_timestamp: string;
      components: Array<{
        component_name: string;
        component_version: string;
        configuration_update: Record<string, unknown>;
      }>;
      deployment_policies: Record<string, unknown>;
      tags: Record<string, string>;
      usecase_id: string;
    };
  }> {
    return this.request(`/deployments/${deploymentId}?usecase_id=${usecaseId}`);
  }

  async getTargetDeployment(params: {
    usecase_id: string;
    target_device?: string;
    target_thing_group?: string;
  }): Promise<{
    existing_deployment: null | {
      deployment_id: string;
      deployment_name: string;
      target_arn: string;
      deployment_status: string;
      revision_id: string;
      creation_timestamp: string;
      components: Array<{
        component_name: string;
        component_version: string;
      }>;
    };
    group_member_conflicts?: Array<{
      device: string;
      deployment_id: string;
      deployment_name: string;
      deployment_status: string;
    }>;
  }> {
    const qs = new URLSearchParams({ usecase_id: params.usecase_id });
    if (params.target_device) qs.set('target_device', params.target_device);
    if (params.target_thing_group) qs.set('target_thing_group', params.target_thing_group);
    return this.request(`/deployments?${qs.toString()}`);
  }

  async createDeployment(data: {
    usecase_id: string;
    deployment_name?: string;
    components: Array<{
      component_name: string;
      component_version: string;
    }>;
    target_devices?: string[];
    target_thing_group?: string;
    rollout_config?: {
      auto_rollback?: boolean;
      timeout_seconds?: number;
    };
    /**
     * SPECIFIC acknowledgement of de-selected components that stay
     * installed as resolved dependencies of components still selected
     * (deployment-preflight-validation 2.14). Additive and optional: the
     * pre-submit closure validation refuses the first submit with 409
     * PREFLIGHT_ACKNOWLEDGEMENT_REQUIRED and proceeds on a re-submit
     * naming EXACTLY the components of that finding. A blanket or stale
     * acknowledgement does not match, and it never clears a 409
     * PREFLIGHT_VALIDATION_FAILED blocking finding.
     */
    acknowledged_retained_components?: string[];
  }): Promise<{
    deployment_id: string;
    iot_job_id: string;
    iot_job_arn: string;
    message: string;
    components?: Array<{
      component_name: string;
      component_version: string;
    }>;
    auto_included?: Array<{
      component_name: string;
      component_version: string;
      reason: string;
    }>;
    is_revision?: boolean;
    superseded_deployment_id?: string | null;
  }> {
    return this.request('/deployments', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async cancelDeployment(deploymentId: string, usecaseId: string): Promise<{
    message: string;
    deployment_id: string;
  }> {
    return this.request(`/deployments/${deploymentId}?usecase_id=${usecaseId}`, {
      method: 'DELETE',
    });
  }

  /**
   * Deploy-time Camera_Binding context for the CreateDeployment binding
   * matrix (camera-registry-sync Requirements 8.1, 8.5, 8.9): for each
   * Camera_Input_Node of the workflow version and each target device,
   * the device's registered Camera_Sources as binding options with
   * hint-matching pre-selection. `binding_required: false` skips the
   * matrix step entirely.
   */
  async getCameraBindingContext(params: {
    usecase_id: string;
    workflow_id: string;
    workflow_version?: number;
    target_devices?: string[];
    target_thing_group?: string;
  }): Promise<CameraBindingContext> {
    const qs = new URLSearchParams({
      view: 'binding-context',
      usecase_id: params.usecase_id,
      workflow_id: params.workflow_id,
    });
    if (params.workflow_version !== undefined) {
      qs.set('workflow_version', String(params.workflow_version));
    }
    if (params.target_devices && params.target_devices.length > 0) {
      qs.set('target_devices', params.target_devices.join(','));
    }
    if (params.target_thing_group) {
      qs.set('target_thing_group', params.target_thing_group);
    }
    return this.request(`/deployments?${qs.toString()}`);
  }

  /**
   * Deploy a packaged Workflow_Component (component_type: workflow) with
   * optional deploy-time Camera_Bindings and confirmed warning ids
   * (camera-registry-sync Requirements 8.2, 8.5, 9.3). Rejections carry
   * structured codes: 409 CAMERA_BINDINGS_INVALID {errors, warnings},
   * 409 CAMERA_WARNINGS_UNCONFIRMED {warnings}, 503 REGISTRY_UNAVAILABLE,
   * and 502 BINDING_DELIVERY_FAILED.
   */
  async createWorkflowDeployment(data: {
    usecase_id: string;
    workflow_id: string;
    workflow_version?: number;
    target_devices?: string[];
    target_thing_group?: string;
    deployment_name?: string;
    rollout_config?: {
      auto_rollback?: boolean;
      timeout_seconds?: number;
    };
    camera_bindings?: Record<
      string,
      Record<string, { cameraSourceId: string } | { override: Record<string, unknown> }>
    >;
    confirmed_warnings?: string[];
    /**
     * SPECIFIC acknowledgement of de-selected components retained as
     * resolved dependencies (deployment-preflight-validation 2.14) — the
     * same additive field the generic submit path carries. See
     * `createDeployment` above.
     */
    acknowledged_retained_components?: string[];
  }): Promise<{
    deployment_id: string;
    iot_job_id: string;
    iot_job_arn: string;
    workflow_id: string;
    workflow_version: number;
    component_name: string;
    component_version: string;
    target_arn: string;
    target_devices: string[];
    target_thing_group?: string | null;
    is_revision: boolean;
    superseded_deployment_id?: string | null;
    camera_bindings_delivered: boolean;
    message: string;
  }> {
    return this.request('/deployments', {
      method: 'POST',
      body: JSON.stringify({ component_type: 'workflow', ...data }),
    });
  }

  async createDeploymentFromComponent(data: {
    usecase_id: string;
    component_arn: string;
    component_version: string;
    target_devices?: string[];
    target_groups?: string[];
    rollout_strategy: 'all-at-once' | 'canary' | 'percentage';
    rollout_config?: {
      canarySize?: number;
      canaryPercentage?: number;
      failureThreshold?: number;
    };
  }): Promise<{
    deployment_id: string;
    message: string;
  }> {
    return this.request('/deployments', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Data Management endpoints
  async listDataBuckets(usecaseId: string): Promise<{
    buckets: Array<{
      name: string;
      creation_date?: string;
      region: string;
      tags?: Record<string, string>;
      is_configured?: boolean;
      // Use-case bucket configuration (design §5.6): `allowed` marks the
      // buckets in the use case's allowed set (configured + additional);
      // `portal_created` the ones the portal created.
      allowed?: boolean;
      portal_created?: boolean;
      // Present on an entry the portal's role could not read
      // (GetBucketLocation denied): ABAC off, with what to do about it
      // (portal-authorization-and-iam-scoping, design I5).
      abac_enabled?: boolean;
      remedy?: string;
    }>;
    current_data_bucket: string | null;
    target_account?: string;
    has_data_account_role?: boolean;
    message?: string;
  }> {
    return this.request(`/usecases/${usecaseId}/data/buckets`);
  }

  async createDataBucket(usecaseId: string, data: {
    bucket_name: string;
    region?: string;
    enable_versioning?: boolean;
    encryption?: string;
  }): Promise<{
    bucket_name: string;
    region: string;
    arn: string;
    created: boolean;
    versioning_enabled: boolean;
    encryption: string;
  }> {
    return this.request(`/usecases/${usecaseId}/data/buckets`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async listDataFolders(usecaseId: string, params: {
    bucket?: string;
    prefix?: string;
  }): Promise<{
    bucket: string;
    prefix: string;
    folders: Array<{ name: string; path: string }>;
    files: Array<{
      name: string;
      key: string;
      size: number;
      last_modified: string;
    }>;
    is_truncated: boolean;
  }> {
    const queryParams = new URLSearchParams();
    if (params.bucket) queryParams.set('bucket', params.bucket);
    if (params.prefix) queryParams.set('prefix', params.prefix);
    const query = queryParams.toString() ? `?${queryParams}` : '';
    return this.request(`/usecases/${usecaseId}/data/folders${query}`);
  }

  async createDataFolder(usecaseId: string, data: {
    bucket?: string;
    folder_path: string;
  }): Promise<{
    bucket: string;
    folder_path: string;
    created: boolean;
  }> {
    return this.request(`/usecases/${usecaseId}/data/folders`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async getUploadUrl(usecaseId: string, data: {
    bucket?: string;
    key: string;
    content_type?: string;
    expires_in?: number;
  }): Promise<{
    upload_url: string;
    bucket: string;
    key: string;
    expires_in: number;
  }> {
    return this.request(`/usecases/${usecaseId}/data/upload-url`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async getBatchUploadUrls(usecaseId: string, data: {
    bucket?: string;
    prefix?: string;
    files: Array<{ filename: string; content_type?: string }>;
    expires_in?: number;
  }): Promise<{
    bucket: string;
    prefix: string;
    uploads: Array<{
      filename: string;
      key: string;
      upload_url: string;
      content_type: string;
      error?: string;
    }>;
    expires_in: number;
  }> {
    return this.request(`/usecases/${usecaseId}/data/batch-upload-urls`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async configureDataAccount(usecaseId: string, data: {
    data_account_id?: string;
    data_account_role_arn?: string;
    data_account_external_id?: string;
    data_s3_bucket?: string;
    data_s3_prefix?: string;
  }): Promise<{
    message: string;
    usecase_id: string;
    /** Registration_Report of a changed data_s3_bucket ({} otherwise). */
    registration?: RegistrationReport;
  }> {
    return this.request(`/usecases/${usecaseId}/data/configure`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // User Roles / Team Management endpoints
  async listUsecaseUsers(usecaseId: string): Promise<{
    users: Array<{
      user_id: string;
      roles: Array<{
        usecase_id: string;
        role: string;
        assigned_at?: number;
        assigned_by?: string;
      }>;
    }>;
    total_count: number;
  }> {
    return this.request(`/users?usecase_id=${usecaseId}`);
  }

  async assignUserRole(data: {
    user_id: string;
    usecase_id: string;
    role: string;
  }): Promise<{
    message: string;
    user_id: string;
    usecase_id: string;
    role: string;
  }> {
    return this.request('/users/assign-role', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async removeUserRole(userId: string, usecaseId: string): Promise<{
    message: string;
    user_id: string;
    usecase_id: string;
  }> {
    return this.request(`/users/${userId}/roles/${usecaseId}`, {
      method: 'DELETE',
    });
  }

  // Model Import (BYOM) endpoints
  async getModelFormatSpec(): Promise<{
    description: string;
    format: string;
    framework: string;
    required_structure: Record<string, {
      description: string;
      required_fields?: Record<string, string>;
      example?: string;
      notes?: string;
    }>;
    validation_rules: string[];
    supported_compilation_targets: string[];
  }> {
    return this.request('/models/format-spec');
  }

  // Model Registry endpoints
  async listModels(params: {
    usecase_id: string;
    stage?: 'candidate' | 'staging' | 'production';
    source?: 'trained' | 'imported' | 'marketplace';
  }): Promise<{
    models: Array<{
      model_id: string;
      usecase_id: string;
      name: string;
      version: string;
      stage: 'candidate' | 'staging' | 'production';
      source: string;
      training_job_id: string;
      model_type: string;
      metrics: Record<string, number>;
      artifact_s3?: string;
      component_arns: Record<string, string>;
      deployed_devices: string[];
      created_by: string;
      created_at: number;
      updated_at: number;
      description?: string;
      compilation_status?: string;
      packaging_status?: string;
    }>;
    count: number;
    usecase_id: string;
  }> {
    const queryParams = new URLSearchParams({
      usecase_id: params.usecase_id,
      ...(params.stage && { stage: params.stage }),
      ...(params.source && { source: params.source }),
    });
    return this.request(`/models?${queryParams}`);
  }

  async getModel(modelId: string): Promise<{
    model: {
      model_id: string;
      usecase_id: string;
      name: string;
      version: string;
      stage: 'candidate' | 'staging' | 'production';
      source: string;
      training_job_id: string;
      training_job_name?: string;
      model_type: string;
      description?: string;
      metrics: Record<string, number>;
      artifact_s3?: string;
      component_arns: Record<string, string>;
      deployed_devices: string[];
      created_by: string;
      created_at: number;
      updated_at: number;
      completed_at?: number;
      promoted_at?: number;
      promoted_by?: string;
      compilation_status?: string;
      compilation_jobs?: Array<{
        target: string;
        status: string;
        compiled_model_s3?: string;
      }>;
      packaging_status?: string;
      packaged_components?: Array<{
        target: string;
        status: string;
        component_package_s3?: string;
        supported_architectures?: string[];
      }>;
      published_component?: VllmPublishedComponent;
      // Stored Engine_Configuration, present for vLLM records
      // (models.py get_model, Requirement 1.2) and for llama.cpp records
      // (llamacpp-engine-support, Requirement 10.9) only.
      engine_configuration?:
        | VllmEngineConfiguration
        | LlamaCppEngineConfiguration
        | null;
      // Present for llama.cpp records only (llamacpp-engine-support,
      // Requirements 10.9, 11.3): the resolved source, the summary of the
      // GGUF headers (`null` when they were not read) and the Fit_Check
      // evaluated from the stored configuration and that summary.
      model_source?: LlamaCppModelSource | null;
      gguf_summary?: LlamaCppGgufSummary | null;
      fit_check?: LlamaCppFitCheckResult;
      validation_result?: Record<string, unknown>;
      hyperparameters?: Record<string, unknown>;
      instance_type?: string;
      dataset_manifest_s3?: string;
    };
  }> {
    return this.request(`/models/${modelId}`);
  }

  async updateModelStage(modelId: string, stage: 'candidate' | 'staging' | 'production'): Promise<{
    model_id: string;
    previous_stage: string;
    stage: string;
    message: string;
  }> {
    return this.request(`/models/${modelId}/stage`, {
      method: 'PUT',
      body: JSON.stringify({ stage }),
    });
  }

  async deleteModel(modelId: string): Promise<{
    model_id: string;
    message: string;
  }> {
    return this.request(`/models/${modelId}`, {
      method: 'DELETE',
    });
  }

  async validateModel(data: {
    usecase_id: string;
    model_s3_uri: string;
  }): Promise<{
    valid: boolean;
    model_s3_uri?: string;
    metadata?: {
      image_width: number;
      image_height: number;
      input_shape: number[];
      model_type: string;
      pt_file: string;
      framework: string;
      framework_version: string;
    };
    files_found?: string[];
    warnings?: string[];
    error?: string;
    details?: string[];
  }> {
    return this.request('/models/validate', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async importModel(data: {
    usecase_id: string;
    model_name: string;
    model_version: string;
    model_s3_uri: string;
    description?: string;
    auto_compile?: boolean;
    compilation_targets?: string[];
  }): Promise<{
    training_id: string;
    model_name: string;
    model_version: string;
    status: string;
    source: string;
    validation_result: {
      valid: boolean;
      metadata: {
        image_width: number;
        image_height: number;
        input_shape: number[];
        model_type: string;
        pt_file: string;
        framework: string;
        framework_version: string;
      };
      files_found: string[];
      warnings: string[];
    };
    message: string;
    auto_compile_triggered: boolean;
  }> {
    return this.request('/models/import', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // vLLM model registration endpoints (vllm-triton-inference)

  /**
   * Register a vLLM_Model_Record (Requirements 1.1, 1.2). Exactly one of
   * `huggingface_model_id` / `s3_model_artifact` must be supplied (the API
   * enforces the XOR); a 400 rejection carries the complete finding list
   * as `details.findings` on the thrown ApiError.
   */
  async registerVllmModel(data: {
    usecase_id: string;
    model_name: string;
    model_version: string;
    huggingface_model_id?: string;
    s3_model_artifact?: string;
    engine_configuration?: VllmEngineConfiguration;
    description?: string;
  }): Promise<{
    training_id: string;
    publish_eligible: boolean;
    labeling_steps: number;
    training_steps: number;
  }> {
    return this.request('/models/vllm', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  /** Documented vLLM engine settings, defaults, and accepted ranges. */
  async getVllmEngineSpec(): Promise<VllmEngineSpec> {
    return this.request('/models/vllm/engine-spec');
  }

  /**
   * Update the stored Engine_Configuration of a registered vLLM model
   * (vllm-sizing-and-packaging-errors, Requirements 2.1–2.4). Supplied
   * settings are validated against the registration rules and overlaid
   * onto the stored configuration; a 400 rejection carries the per-field
   * finding list as `details.findings` on the thrown ApiError. The change
   * takes effect only after the model is packaged and published again.
   */
  async updateVllmEngineConfiguration(
    trainingId: string,
    engineConfiguration: VllmEngineConfiguration
  ): Promise<VllmEngineConfigurationUpdateResponse> {
    return this.request(`/models/vllm/${trainingId}/engine-configuration`, {
      method: 'PUT',
      body: JSON.stringify({ engine_configuration: engineConfiguration }),
    });
  }

  // llama.cpp model registration endpoints (llamacpp-engine-support)

  /**
   * Register a llama.cpp model from the GGUF files of a public Hugging Face
   * repository (Requirements 10.1 to 10.6). `huggingface_repo` and
   * `model_file` are required by the API; `model_file` is the model file, or
   * the first shard of a split model. A 400 rejection carries the complete
   * finding list, each `{field, value, reason}` as for vLLM, as
   * `details.findings` on the thrown ApiError; one field can have several
   * findings. A 503 means that Hugging Face could not be asked, and that no
   * model was registered.
   */
  async registerLlamaCppModel(data: {
    usecase_id: string;
    model_name: string;
    model_version: string;
    huggingface_repo?: string;
    revision?: string;
    model_file?: string;
    mmproj_file?: string;
    engine_configuration?: LlamaCppEngineConfiguration;
    description?: string;
  }): Promise<{
    training_id: string;
    publish_eligible: boolean;
    model_source: LlamaCppModelSource;
    fit_check: LlamaCppFitCheckResult;
  }> {
    return this.request('/models/llamacpp', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  /** Documented llama.cpp engine settings, defaults, and accepted ranges. */
  async getLlamaCppEngineSpec(): Promise<LlamaCppEngineSpec> {
    return this.request('/models/llamacpp/engine-spec');
  }

  /**
   * Update the stored Engine_Configuration of a registered llama.cpp model
   * (Requirement 10.7). Supplied settings are validated against the
   * registration rules and overlaid onto the stored configuration; a 400
   * rejection carries the per-field finding list as `details.findings` on
   * the thrown ApiError. The change takes effect only after the model is
   * packaged and published again.
   */
  async updateLlamaCppEngineConfiguration(
    trainingId: string,
    engineConfiguration: LlamaCppEngineConfiguration
  ): Promise<LlamaCppEngineConfigurationUpdateResponse> {
    return this.request(`/models/llamacpp/${trainingId}/engine-configuration`, {
      method: 'PUT',
      body: JSON.stringify({ engine_configuration: engineConfiguration }),
    });
  }

  // Model Converter endpoints (Smart Import)
  async getSupportedModelTypes(): Promise<{
    model_types: Record<string, {
      description: string;
      output_format: string;
    }>;
    common_dimensions: Record<string, number[]>;
    supported_frameworks: string[];
    framework_versions: string[];
  }> {
    return this.request('/models/types');
  }

  async inspectModel(data: {
    usecase_id: string;
    model_s3_uri: string;
  }): Promise<{
    model_s3_uri: string;
    inspection_result: {
      type: string;
      is_state_dict?: boolean;
      is_jit?: boolean;
      is_full_model?: boolean;
      layers?: string[];
      total_layers?: number;
      input_channels?: number;
      num_classes?: number;
      architecture_hints: string[];
      suggested_type?: string;
      error?: string;
      // ONNX auto-detected attributes (from graph input/output shapes).
      detection_arch?: string;
      input_width?: number | null;
      input_height?: number | null;
      num_outputs?: number;
      input_shapes?: (number | null)[][];
      output_shapes?: (number | null)[][];
      // .pt / .pth sources (detector-checkpoint-import Requirement 2): the
      // pre-flight block, the class names in index order, and whether the
      // file is a training checkpoint the portal keeps for fine-tuning.
      class_names?: string[] | null;
      checkpoint?: CheckpointAssessment;
      fine_tunable?: boolean;
    };
    supported_model_types: Record<string, {
      description: string;
      output_format: string;
    }>;
  }> {
    return this.request('/models/inspect', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  /**
   * Presigned PUT for uploading a model file from the browser
   * (detector-checkpoint-import Requirement 3). The server issues the key
   * (`model-uploads/<uuid>/<name>` in the use case's own bucket); PUT the
   * file to `upload_url`, then inspect and convert `model_s3_uri`.
   */
  async getModelUploadUrl(data: {
    usecase_id: string;
    file_name: string;
    size_bytes: number;
  }): Promise<ModelUploadUrlResponse> {
    return this.request('/models/upload-url', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async convertModel(data: {
    usecase_id: string;
    model_s3_uri: string;
    model_name: string;
    model_type: string;
    image_width: number;
    image_height: number;
    num_classes?: number;
    class_names?: string[];
    auto_import?: boolean;
    // 'pytorch' (legacy .pt/DLR) or 'onnx' (pluggable ONNX Runtime engine).
    export_format?: string;
    // Object-detection decode thresholds (only used for object_detection).
    score_threshold?: number;
    iou_threshold?: number;
    // Object-detection decoder family: 'yolo' (single tensor + NMS) or
    // 'rf_detr' (DETR-family, two tensors, NMS-free top-k). Only used when
    // model_type === 'object_detection'; a checkpoint conversion with
    // model_type === 'instance_segmentation' sends 'rf_detr_seg'.
    detection_arch?: string;
    // Detection resize geometry: letterbox (true) vs squash (false). Must match
    // how the model was trained — a mismatch silently degrades detections.
    preserve_aspect?: boolean;
    // instance_segmentation only (rfdetr-seg-support Req 7.3 / 8.4): the mask
    // binarisation threshold and how the masks are packaged.
    mask_threshold?: number;
    output_mode?: OutputMode;
  }): Promise<ModelConvertResponse> {
    // A detector checkpoint with export_format 'onnx' starts a conversion and
    // answers with the record id and `conversion`; everything else answers
    // with the packaged import, as before.
    return this.request('/models/convert', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Audit Logs endpoints
  async getAuditLogs(params?: {
    usecase_id?: string;
    action?: string;
    user_id?: string;
    start_time?: number;
    end_time?: number;
    limit?: number;
    next_token?: string;
    channel?: 'api' | 'mcp' | 'assistant';
    mcp_tool?: string;
  }): Promise<{
    logs: Array<{
      event_id: string;
      timestamp: number;
      user_id: string;
      usecase_id?: string;
      action: string;
      resource_type: string;
      resource_id: string;
      result: string;
      details?: Record<string, any>;
      channel?: string;
      mcp_tool?: string;
    }>;
    count: number;
    scanned_count: number;
    next_token?: string;
    available_actions: string[];
    is_admin?: boolean;
  }> {
    const queryParams = new URLSearchParams();
    if (params?.usecase_id) queryParams.set('usecase_id', params.usecase_id);
    if (params?.action) queryParams.set('action', params.action);
    if (params?.user_id) queryParams.set('user_id', params.user_id);
    if (params?.start_time) queryParams.set('start_time', params.start_time.toString());
    if (params?.end_time) queryParams.set('end_time', params.end_time.toString());
    if (params?.limit) queryParams.set('limit', params.limit.toString());
    if (params?.next_token) queryParams.set('next_token', params.next_token);
    if (params?.channel) queryParams.set('channel', params.channel);
    if (params?.mcp_tool) queryParams.set('mcp_tool', params.mcp_tool);
    
    const query = queryParams.toString() ? `?${queryParams}` : '';
    return this.request(`/audit-logs${query}`);
  }

  // Data Accounts endpoints
  // The list returns `role_arn`, `external_id`, `created_by` and the message
  // of `connection_test` to a PortalAdmin only. Any other caller gets the
  // other fields below, with `connection_test` as its `status` alone.
  async listDataAccounts(): Promise<{
    data_accounts: Array<{
      data_account_id: string;
      name: string;
      description?: string;
      role_arn?: string;
      external_id?: string;
      region: string;
      status: string;
      created_at: number;
      created_by?: string;
      updated_at: number;
      connection_test?: {
        status: string;
        message?: string;
      };
      last_tested_at?: number;
    }>;
    count: number;
  }> {
    return this.request('/data-accounts');
  }

  async getDataAccount(accountId: string): Promise<{
    data_account: {
      data_account_id: string;
      name: string;
      description?: string;
      role_arn: string;
      external_id: string;
      region: string;
      status: string;
      created_at: number;
      created_by: string;
      updated_at: number;
      connection_test?: {
        status: string;
        message: string;
      };
      last_tested_at?: number;
    };
  }> {
    return this.request(`/data-accounts/${accountId}`);
  }

  async createDataAccount(data: {
    data_account_id: string;
    name: string;
    description?: string;
    role_arn: string;
    external_id: string;
    region: string;
  }): Promise<{
    data_account_id: string;
    message: string;
  }> {
    return this.request('/data-accounts', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  async updateDataAccount(accountId: string, data: {
    name?: string;
    description?: string;
    role_arn?: string;
    external_id?: string;
    region?: string;
  }): Promise<{
    data_account_id: string;
    message: string;
  }> {
    return this.request(`/data-accounts/${accountId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    });
  }

  async deleteDataAccount(accountId: string): Promise<{
    message: string;
  }> {
    return this.request(`/data-accounts/${accountId}`, {
      method: 'DELETE',
    });
  }

  async testDataAccountConnection(accountId: string): Promise<{
    result: {
      status: string;
      message: string;
      error?: string;
    };
  }> {
    return this.request(`/data-accounts/${accountId}/test`, {
      method: 'POST',
    });
  }

  // Bedrock_Configuration endpoints (workflow-manager Requirement 10.6).
  // No dedicated settings route exists in API Gateway, so the configuration
  // rides the PortalAdmin-only /data-accounts/{id} routes with the reserved
  // id 'bedrock-configuration' (handled by the data_accounts Lambda).
  async getBedrockConfiguration(): Promise<{
    bedrock_configuration: {
      model_id: string;
      region: string;
      max_tokens: number;
      // null means "unset": the sampling parameter is omitted at invocation.
      temperature: number | null;
      top_p: number | null;
      timeout_seconds: number;
    };
    defaults: Record<string, string | number | null>;
    max_timeout_seconds: number;
  }> {
    return this.request('/data-accounts/bedrock-configuration');
  }

  // Invokable model options (inference profiles + on-demand foundation
  // models) for the settings-page model dropdown. An empty list with a
  // 'permissions' hint means the backend lacks the bedrock list
  // permissions and the UI should fall back to free-text entry.
  // `image_limit` is the model's Model_Image_Limit resolved from the
  // backend's configuration (default 20), used by the labeling-job
  // wizard's few-shot attach/omit hint (llm-autolabel-prompt-tuning
  // Requirements 7.1, 7.5). `token_limit` is the Effective_Token_Budget the
  // backend resolves for the model with no selection applied — the value the
  // wizard pre-fills into the Token_Budget_Selection control
  // (llm-model-token-and-image-sizing Requirements 1.6, 3.1).
  // `default_max_tokens` is the max tokens a request to the model carries
  // when the Bedrock configuration stores none; the settings form shows it
  // for the selected model.
  async getBedrockModels(): Promise<{
    models: {
      id: string;
      label: string;
      image_limit?: number;
      token_limit?: number;
      default_max_tokens?: number;
      // Image_Input_Capability tri-state (llm-model-picker-search-and-image-filter
      // Requirement 1.4): true = the model accepts image input, false = the
      // model is positively known text-only, absent = unknown capability —
      // consumers must never exclude a model whose field is absent.
      image_input?: boolean;
    }[];
    region: string;
    permissions?: string;
  }> {
    return this.request('/data-accounts/bedrock-configuration/models');
  }

  // Model_Token_Limits endpoints (llm-model-token-and-image-sizing
  // Requirement 4). The mapping is a settings item independent of the
  // Bedrock_Configuration, riding the same reserved 'bedrock-configuration'
  // data-accounts route. `source` reports whether the persisted settings item
  // or the deploy-time environment bootstrap is currently effective.
  async getModelTokenLimits(): Promise<{
    model_token_limits: Record<string, number>;
    default: number;
    ceiling: number;
    source: 'settings' | 'environment';
  }> {
    return this.request('/data-accounts/bedrock-configuration/token-limits');
  }

  // PortalAdmin-only. The submitted mapping REPLACES the persisted one in its
  // entirety — an omitted model identifier is dropped, and an empty mapping is
  // a valid state that resolves every model to the default (Req 4.1, 4.8).
  async updateModelTokenLimits(mapping: Record<string, number>): Promise<{
    message: string;
    model_token_limits: Record<string, number>;
  }> {
    return this.request('/data-accounts/bedrock-configuration/token-limits', {
      method: 'PUT',
      body: JSON.stringify({ model_token_limits: mapping }),
    });
  }

  async updateBedrockConfiguration(config: {
    model_id?: string;
    region?: string;
    max_tokens?: number;
    // An explicit null unsets the sampling parameter (the backend merges
    // provided keys, so omitting the key keeps the current value).
    temperature?: number | null;
    top_p?: number | null;
    timeout_seconds?: number;
  }): Promise<{
    message: string;
    bedrock_configuration: {
      model_id: string;
      region: string;
      max_tokens: number;
      temperature: number | null;
      top_p: number | null;
      timeout_seconds: number;
    };
  }> {
    return this.request('/data-accounts/bedrock-configuration', {
      method: 'PUT',
      body: JSON.stringify(config),
    });
  }

  // Auto-labeling configuration endpoints (Settings → Auto-Labeling). Like
  // the Bedrock_Configuration, they ride the PortalAdmin-only
  // /data-accounts/{id} routes, with the reserved id 'autolabel-configuration'
  // (handled by the data_accounts Lambda). `images_per_run` is the saved
  // number of images the auto-label worker labels per run; null means nothing
  // is saved and the worker uses `default_images_per_run`.
  async getAutoLabelingConfiguration(): Promise<{
    images_per_run: number | null;
    default_images_per_run: number;
    min_images_per_run: number;
    max_images_per_run: number;
  }> {
    return this.request('/data-accounts/autolabel-configuration');
  }

  // PortalAdmin-only. A whole number within the bounds is saved; null clears
  // the saved value, so the worker uses the default again.
  async updateAutoLabelingConfiguration(config: { images_per_run: number | null }): Promise<{
    message: string;
    images_per_run: number | null;
  }> {
    return this.request('/data-accounts/autolabel-configuration', {
      method: 'PUT',
      body: JSON.stringify(config),
    });
  }

  // Build infrastructure configuration endpoints (build_config.py,
  // portal-build-fleet-and-workflow-gates Requirement 9). GET returns the
  // effective configuration with documented defaults applied per field
  // (builds:read); PUT is PortalAdmin-only and applies a partial update
  // atomically — an invalid update is rejected in full with code
  // CONFIG_INVALID and per-parameter errors in details.errors
  // (Requirements 9.1, 9.5).
  async getBuildConfig(): Promise<{ config: BuildInfrastructureConfig }> {
    return this.request('/build-config');
  }

  async updateBuildConfig(config: BuildInfrastructureConfigUpdate): Promise<{
    config: BuildInfrastructureConfig;
    changes: BuildConfigChange[];
  }> {
    return this.request('/build-config', {
      method: 'PUT',
      body: JSON.stringify({ config }),
    });
  }

  // Component Configuration endpoints
  async getComponentConfigurationSchema(componentName: string): Promise<{
    component_name: string;
    displayName: string;
    description: string;
    parameters: Record<string, {
      name: string;
      type: 'string' | 'number' | 'boolean' | 'select';
      default: any;
      description: string;
      required: boolean;
      validation?: { min?: number; max?: number };
      options?: Array<{ label: string; value: any }>;
      envVar?: string;
    }>;
  }> {
    const queryParams = new URLSearchParams({ component_name: componentName });
    return this.request(`/components/schema?${queryParams}`);
  }

  async configureComponent(data: {
    component_name: string;
    usecase_id: string;
    configuration: Record<string, any>;
    target_devices: string[];
    deployment_name?: string;
  }): Promise<{
    status: string;
    deployment_id: string;
    component_name: string;
    configuration: Record<string, any>;
    environment_variables: Record<string, string>;
    target_devices: string[];
    message: string;
  }> {
    return this.request('/components/configure', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Workflow Manager endpoints
  // Node type catalog for the Workflow_Builder Node_Palette (camelCase
  // wire form of workflow_core.catalog, Requirement 2.8).
  async getWorkflowNodeCatalog(
    usecaseId?: string
  ): Promise<{ nodeTypes: NodeTypeDescriptor[] }> {
    // With usecase_id the Use_Case's registered Custom_Node_Types are
    // merged in (test/prod backed only); without it the endpoint serves
    // the built-in catalog unchanged.
    const query = usecaseId
      ? `?usecase_id=${encodeURIComponent(usecaseId)}`
      : '';
    return this.request(`/workflows/node-catalog${query}`);
  }

  // Workflow_Store API (workflows.py): CRUD, versioning, duplication
  // (Requirements 5.1, 5.2, 5.4, 5.5, 5.7).
  async listWorkflows(usecaseId?: string): Promise<{ workflows: WorkflowSummary[]; count: number }> {
    const query = usecaseId ? `?usecase_id=${encodeURIComponent(usecaseId)}` : '';
    return this.request(`/workflows${query}`);
  }

  // Create a workflow as version 1 (Requirement 5.1).
  async createWorkflow(data: {
    usecase_id: string;
    name: string;
    definition: WorkflowDefinition;
    description?: string;
  }): Promise<{ workflow: WorkflowSummary; version: number }> {
    return this.request('/workflows', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Open/load a stored definition, latest version by default (Requirement 5.4).
  async getWorkflow(
    workflowId: string,
    version?: number
  ): Promise<{
    workflow: WorkflowSummary;
    version: number;
    validation_status?: WorkflowValidationStatus;
    definition: WorkflowDefinition;
  }> {
    const query = version !== undefined ? `?version=${version}` : '';
    return this.request(`/workflows/${encodeURIComponent(workflowId)}${query}`);
  }

  // Save changes as a new version; prior versions are retained (Requirement 5.2).
  async updateWorkflow(
    workflowId: string,
    data: { definition: WorkflowDefinition; name?: string; description?: string }
  ): Promise<{ workflow: WorkflowSummary; version: number }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    });
  }

  // Metadata-only rename of a workflow's display name (workflows.py
  // rename_workflow, workflow-manager-gaps Requirements 5.1, 5.2, 5.7).
  // No definition is sent and no new version is allocated: only `name`
  // and `updated_at` change on the workflow record. Rejections raise
  // ApiError with the structured envelope: 400 INVALID_NAME
  // (empty/whitespace-only or > 128 characters), the existing 403 RBAC
  // envelope, or the uniform 404 (Requirements 5.3-5.5).
  async renameWorkflow(
    workflowId: string,
    name: string
  ): Promise<{ workflow: WorkflowSummary }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/name`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    });
  }

  // Delete a workflow and its versions; rejected with 409 and the
  // referencing deployment ids when active deployments exist (5.5, 5.6).
  async deleteWorkflow(workflowId: string): Promise<{ workflow_id: string; message: string }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}`, {
      method: 'DELETE',
    });
  }

  // Duplicate under a new name (Requirement 5.7).
  async duplicateWorkflow(
    workflowId: string,
    data: { name?: string; description?: string } = {}
  ): Promise<{ workflow: WorkflowSummary; version: number }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/duplicate`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Version history, newest first (Requirement 5.2).
  async listWorkflowVersions(workflowId: string): Promise<{
    workflow_id: string;
    latest_version: number;
    versions: Array<{
      version: number;
      created_at?: number;
      created_by?: string;
      validation_status?: WorkflowValidationStatus;
      component_arn?: string | null;
    }>;
    count: number;
  }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/versions`);
  }

  // Reference files of Bedrock Inference nodes (workflow_reference_files.py).
  // A presigned SigV4 PUT to a staging key for the named file; the caller
  // PUTs the bytes with `uploadHeaders`, then completes the upload.
  async getReferenceFileUploadUrl(
    workflowId: string,
    fileName: string
  ): Promise<ReferenceFileUploadUrlResponse> {
    return this.request(
      `/workflows/${encodeURIComponent(workflowId)}/reference-files/upload-url`,
      { method: 'POST', body: JSON.stringify({ fileName }) }
    );
  }

  // Checks a staged upload's content and stores it with the workflow:
  // `created` is false when the same file was already stored.
  async completeReferenceFileUpload(
    workflowId: string,
    body: { stagingKey: string; fileName: string }
  ): Promise<{ file: ReferenceFileRecord; created: boolean }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/reference-files`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  // The workflow's uploaded reference files, oldest first.
  async listReferenceFiles(workflowId: string): Promise<{ files: ReferenceFileRecord[] }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/reference-files`);
  }

  // Run all backend Workflow_Validator checks on a stored version and
  // return the complete findings list (Requirements 4.8, 4.9).
  async validateWorkflow(workflowId: string, version?: number): Promise<WorkflowValidationRun> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/validate`, {
      method: 'POST',
      body: JSON.stringify(version !== undefined ? { version } : {}),
    });
  }

  // Compile, assemble, upload, and register a Workflow_Component
  // (dda.workflow.{id}) for the selected target architectures so the
  // workflow becomes deployable from the Create Deployment screen
  // (workflow_packaging.py, POST /workflows/{id}/package,
  // Requirements 7.1-7.5, 11.5, 13.3). `version` defaults to the
  // workflow's latest version. Gate rejections (unsupported/LLM arch,
  // plugin lifecycle/arch, packaging failure) raise ApiError with the
  // structured envelope.
  async packageWorkflow(
    workflowId: string,
    data: { architectures: string[]; version?: number }
  ): Promise<{
    workflow_id: string;
    version: number;
    component_name: string;
    component_version: string;
    component_arn: string;
    architectures: string[];
    artifacts: Record<string, string>;
  }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/package`, {
      method: 'POST',
      body: JSON.stringify(
        data.version !== undefined
          ? { architectures: data.architectures, version: data.version }
          : { architectures: data.architectures }
      ),
    });
  }

  // Prompt-based workflow generation via the configured Bedrock model,
  // asynchronous submit/poll transport (workflow_generator.py
  // submit_generation, workflow-manager-gaps Requirements 1.1, 1.7, 1.8).
  // Accepted submissions return 202 with the Generation_Job id to poll
  // via getWorkflowGenerationJob; the generation itself (Bedrock
  // invocation, Generation_Gate, session persistence) runs in a
  // background worker. `session_id` continues an existing chat session;
  // `current_definition` is the canvas snapshot so follow-up prompts
  // modify rather than regenerate. Synchronous rejections (missing
  // fields, INVALID_TEMPERATURE, RBAC, USECASE_NOT_FOUND,
  // GENERATION_NOT_STARTED) raise ApiError with the structured envelope
  // and create no job (Requirements 1.3, 1.4).
  // `temperature` (0..1) overrides the configured model temperature for
  // this invocation only; omitted = use the configured value.
  async generateWorkflow(data: {
    usecase_id: string;
    prompt: string;
    session_id?: string;
    current_definition?: WorkflowDefinition;
    temperature?: number;
  }): Promise<WorkflowGenerationSubmission> {
    return this.request('/workflows/generate', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Poll one Generation_Job (workflow_generator.get_generation_job,
  // workflow-manager-gaps Requirements 2.1, 2.2, 2.8). Resolves with the
  // in-progress state ({job_id, status}) or, on success, the job identity
  // plus the synchronous endpoint's exact WorkflowGenerationResult
  // payload. A failed job rejects with an ApiError replaying the
  // originating Error_Envelope and HTTP status verbatim (Requirement
  // 2.3); an unknown, removed, or inaccessible job id rejects with the
  // uniform 404 JOB_NOT_FOUND envelope (Requirements 2.4, 2.10).
  async getWorkflowGenerationJob(jobId: string): Promise<WorkflowGenerationJobStatus> {
    return this.request(`/workflows/generate/${encodeURIComponent(jobId)}`);
  }

  // Code_Assistant endpoint (custom-node-code-assist): synchronous,
  // stateless code generation for one custom Python node module.
  // Failures surface as ApiError with the envelope's code/details so
  // describeCodeAssistError can categorize them (Requirements 5.1-5.3).
  async codeAssist(request: CodeAssistRequest): Promise<CodeAssistResponse> {
    return this.request('/code-assist', {
      method: 'POST',
      body: JSON.stringify(request),
    });
  }

  // Workflow_Test_Runner endpoints (workflow_testing.py, Requirement 12)
  // Test_Datasets scoped to the Use_Case (Requirement 12.2).
  async listTestDatasets(usecaseId?: string): Promise<{ datasets: TestDataset[]; count: number }> {
    const query = usecaseId ? `?usecase_id=${encodeURIComponent(usecaseId)}` : '';
    return this.request(`/test-datasets${query}`);
  }

  // Initiate a dataset upload: declares the file set and returns presigned
  // multipart upload URLs. No dataset record is written until finalize
  // verifies the uploaded content (Requirements 12.3, 12.11).
  async createTestDataset(data: {
    usecase_id: string;
    name: string;
    description?: string;
    files: Array<{ name: string; size: number; content_type?: string }>;
  }): Promise<TestDatasetUploadInitiation> {
    return this.request('/test-datasets', {
      method: 'POST',
      body: JSON.stringify({ action: 'initiate', ...data }),
    });
  }

  // Finalize a dataset upload: completes the multipart uploads and commits
  // the Test_Dataset record after server-side verification (12.3, 12.11).
  async finalizeTestDataset(data: {
    usecase_id: string;
    dataset_id: string;
    name: string;
    description?: string;
    files: TestDatasetCompletedFile[];
  }): Promise<{ dataset: TestDataset }> {
    return this.request('/test-datasets', {
      method: 'POST',
      body: JSON.stringify({ action: 'finalize', ...data }),
    });
  }

  // Start a test run of a stored workflow version against a Test_Dataset
  // (Requirement 12.4; latest version when omitted). `simulated_inference`
  // configures the outcome injected for simulation-stubbed model
  // inference nodes — the model itself is not executed in the cloud
  // sandbox (Requirement 12.6); the backend defaults it when omitted.
  async startTestRun(
    workflowId: string,
    data: {
      dataset_id: string;
      version?: number;
      simulated_inference?: { is_anomalous: boolean; confidence: number };
    }
  ): Promise<{ test_run: WorkflowTestRun }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/test-runs`, {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Test runs of one workflow, newest first.
  async listTestRuns(
    workflowId: string
  ): Promise<{ test_runs: WorkflowTestRun[]; count: number }> {
    return this.request(`/workflows/${encodeURIComponent(workflowId)}/test-runs`);
  }

  // Test run status plus the per-node results {nodeId, status, outputs,
  // stubActivity, error} produced so far (Requirements 12.7, 12.10).
  async getTestRun(testRunId: string): Promise<WorkflowTestRunDetail> {
    return this.request(`/test-runs/${encodeURIComponent(testRunId)}`);
  }

  // Build fleet endpoints (portal-build-fleet-and-workflow-gates).

  /**
   * Submit a build request: one Build_Job is created per selected
   * Build_Target in request order (Req 1.1, 1.2, 1.3, 2.1).
   */
  async submitBuild(data: SubmitBuildRequest): Promise<SubmitBuildResponse> {
    return this.request('/builds', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  /**
   * Branches of the selected repository with its default branch
   * identified, for the submission form's branch dropdown
   * (build-source-selection Req 3.1). Failures carry a distinct error
   * code per condition (REPOSITORY_NOT_FOUND, REPOSITORY_FORBIDDEN,
   * DISCOVERY_RATE_LIMITED, DISCOVERY_TIMEOUT, DISCOVERY_UPSTREAM_ERROR,
   * REPOSITORY_EMPTY) in the standard envelope; the form falls back to
   * manual ref entry. The configured default repository comes from the
   * existing getBuildConfig() read (`default_repository`, Req 1.5).
   */
  async listBuildBranches(repository: string): Promise<BuildBranchesResponse> {
    const query = new URLSearchParams({ repository });
    return this.request(`/build-branches?${query.toString()}`);
  }

  /**
   * One page of the 90-day Build_Job history, most recent first
   * (Req 4.7). Pass the returned nextToken to fetch the next page.
   */
  async listBuilds(params?: {
    limit?: number;
    nextToken?: string;
  }): Promise<BuildJobsPage> {
    const query = new URLSearchParams();
    if (params?.limit) query.set('limit', String(params.limit));
    if (params?.nextToken) query.set('nextToken', params.nextToken);
    const qs = query.toString();
    return this.request(`/builds${qs ? `?${qs}` : ''}`);
  }

  /** Build_Job detail (Req 4.3). */
  async getBuild(buildJobId: string): Promise<{ job: BuildJob }> {
    return this.request(`/builds/${encodeURIComponent(buildJobId)}`);
  }

  /**
   * One CloudWatch Logs page of the job's build log (Req 4.4).
   * CloudWatch returns the same nextToken when the page is exhausted;
   * keep polling that token for new output of a running build.
   */
  async getBuildLogs(
    buildJobId: string,
    params?: { limit?: number; nextToken?: string }
  ): Promise<BuildLogsPage> {
    const query = new URLSearchParams();
    if (params?.limit) query.set('limit', String(params.limit));
    if (params?.nextToken) query.set('nextToken', params.nextToken);
    const qs = query.toString();
    return this.request(
      `/builds/${encodeURIComponent(buildJobId)}/logs${qs ? `?${qs}` : ''}`
    );
  }

  /**
   * Cancel a queued or running Build_Job (Req 4.5, 4.6); terminal jobs
   * are rejected with 409 (Req 4.8).
   */
  async cancelBuild(buildJobId: string): Promise<{ job: BuildJob }> {
    return this.request(`/builds/${encodeURIComponent(buildJobId)}/cancel`, {
      method: 'POST',
    });
  }

  /**
   * Retry an interrupted Build_Job: creates a new Build_Job with the
   * same Build_Target and execution mode plus a retry_of reference
   * (Req 3.6).
   */
  async retryBuild(buildJobId: string): Promise<{ job: BuildJob }> {
    return this.request(`/builds/${encodeURIComponent(buildJobId)}/retry`, {
      method: 'POST',
    });
  }

  // Synthetic defect data generation endpoints
  // (synthetic-defect-data-generation, synthetic_data.py). All routes are
  // RBAC-gated server-side to Data_Scientist_Access (Req 9.1, 9.2).

  /**
   * The Model_Catalog available in the portal region with capability
   * flags (Req 1.1). When empty, `guidance` identifies the Bedrock
   * model-access configuration needed (Req 1.3).
   */
  async listSyntheticModels(usecaseId: string): Promise<SyntheticModelsResponse> {
    const query = new URLSearchParams({ usecase_id: usecaseId });
    return this.request(`/synthetic/models?${query.toString()}`);
  }

  /**
   * The stored Prompt_Template for the Use_Case/Object_Type/Defect_Type
   * key, or the default template (with `is_default: true`) when none is
   * stored (Req 2.2, 2.3).
   */
  async getSyntheticPromptTemplate(params: {
    usecase_id: string;
    object_type: string;
    defect_type: string;
  }): Promise<SyntheticPromptTemplateResponse> {
    const query = new URLSearchParams(params);
    return this.request(`/synthetic/prompt-templates?${query.toString()}`);
  }

  /** Persist an edited Prompt_Template for the key (Req 2.1, 2.4). */
  async putSyntheticPromptTemplate(body: {
    usecase_id: string;
    object_type: string;
    defect_type: string;
    template_text: string;
  }): Promise<SyntheticPromptTemplateResponse> {
    return this.request('/synthetic/prompt-templates', {
      method: 'PUT',
      body: JSON.stringify(body),
    });
  }

  /** Create a Generation_Session (persisted + audited, Req 10.1, 9.4). */
  async createSyntheticSession(
    body: CreateSyntheticSessionBody
  ): Promise<{ session: SyntheticSession }> {
    return this.request('/synthetic/sessions', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  /** Generation_Sessions of a Use_Case with status + creation time (Req 10.4). */
  async listSyntheticSessions(
    usecaseId: string
  ): Promise<{ sessions: SyntheticSessionSummary[]; count: number }> {
    const query = new URLSearchParams({ usecase_id: usecaseId });
    return this.request(`/synthetic/sessions?${query.toString()}`);
  }

  /**
   * Full session state: META plus previews with presigned thumbnail URLs
   * and per-preview resolved prompt text (Req 10.2, 5.2, 5.6).
   */
  async getSyntheticSession(
    sessionId: string
  ): Promise<SyntheticSessionDetailResponse> {
    return this.request(`/synthetic/sessions/${encodeURIComponent(sessionId)}`);
  }

  /** Update model selection, sources/classification, params (Req 1.2, 3.2-3.4). */
  async patchSyntheticSession(
    sessionId: string,
    body: Partial<CreateSyntheticSessionBody>
  ): Promise<{ session: SyntheticSession }> {
    return this.request(`/synthetic/sessions/${encodeURIComponent(sessionId)}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    });
  }

  /**
   * Start (or re-start with an edited prompt) asynchronous preview
   * generation; returns 202 with the task count (Req 5.1, 5.3). A 400
   * carries `unresolved_placeholders` when the template has placeholder
   * variables missing from the context (Req 2.6).
   */
  async generateSyntheticPreviews(
    sessionId: string,
    body: SyntheticGenerateBody = {}
  ): Promise<SyntheticGenerateResponse> {
    return this.request(
      `/synthetic/sessions/${encodeURIComponent(sessionId)}/generate`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /** Set the approval state for listed preview ids or all (Req 6.1, 6.2). */
  async setSyntheticPreviewApproval(
    sessionId: string,
    body: SyntheticApprovalBody
  ): Promise<{ updated: number; approval_state: string }> {
    return this.request(
      `/synthetic/sessions/${encodeURIComponent(sessionId)}/previews/approval`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /**
   * Integrate the approved previews: upload, auto-annotate, and append to
   * the Data_Manifest; returns the manifest URI and appended record count
   * (Req 6.3-6.6, 7.1-7.8). Any failure leaves the manifest untouched.
   */
  async integrateSyntheticSession(
    sessionId: string,
    body: { target_dataset_prefix?: string; target_manifest_key?: string } = {}
  ): Promise<SyntheticIntegrateResponse> {
    return this.request(
      `/synthetic/sessions/${encodeURIComponent(sessionId)}/integrate`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /**
   * Create a training job through the existing Training_Subsystem with
   * dataset_manifest_s3 pre-populated from the integration result and the
   * originating generation_session_id recorded (Req 8.1-8.3).
   */
  async retrainSyntheticSession(
    sessionId: string,
    body: SyntheticRetrainBody
  ): Promise<{ training_job_id: string; message: string }> {
    return this.request(
      `/synthetic/sessions/${encodeURIComponent(sessionId)}/retrain`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  // Workflow Tuning — VLM/LLM Anomaly Tuning endpoints
  // (quality-prompt-tuning, workflow_tuning.py). Every route resolves the
  // workflow and calls authorize_workflow_access first: `workflow:read` for
  // GETs, `workflow:edit` for mutations, `workflow:save` for apply
  // (Requirements 9.1, 9.2). A caller without read access receives the
  // uniform 404, so hiding the section in the UI is convenience only.

  /**
   * Workflows of the Use_Case with at least one Tunable_Node in their
   * latest version, each node's type, model and Sample_Store count, plus
   * `sampleExportEnabled` so the overview can explain an empty store
   * (Requirements 1.2, 1.6). `workflowId` narrows the listing to one
   * workflow (the designer toolbar's preselection, Requirement 1.3).
   */
  async listTuningWorkflows(
    usecaseId: string,
    workflowId?: string
  ): Promise<TuningOverviewResponse> {
    const query = new URLSearchParams({ usecase_id: usecaseId });
    if (workflowId) {
      query.set('workflow_id', workflowId);
    }
    return this.request<TuningOverviewResponse>(
      `/workflow-tuning/anomaly/workflows?${query.toString()}`
    );
  }

  /**
   * Create-or-get the Tuning_Session of a `(workflowId, nodeId)` pair: at
   * most one exists per pair (Requirement 10.2). A new session snapshots
   * the Baseline_Candidate from the latest version (Requirement 5.1) and
   * indexes the Sample_Store once (Requirement 3.1); `created` says which
   * happened. A node that is not a Tunable_Node in the latest version is a
   * 400 `NODE_NOT_TUNABLE`.
   */
  async createTuningSession(
    body: CreateTuningSessionBody
  ): Promise<CreateTuningSessionResponse> {
    return this.request<CreateTuningSessionResponse>(
      '/workflow-tuning/anomaly/sessions',
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /**
   * The session with its Candidates (each carrying its latest Score_Run),
   * Label counts, baseline version and last refresh summary.
   */
  async getTuningSession(sessionId: string): Promise<TuningSessionResponse> {
    return this.request<TuningSessionResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}`
    );
  }

  /**
   * Additive re-index of the Sample_Store: new samples are added, existing
   * samples and their Labels are left untouched (Requirement 3.4).
   */
  async refreshTuningSession(
    sessionId: string
  ): Promise<RefreshTuningSessionResponse> {
    return this.request<RefreshTuningSessionResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}/refresh`,
      { method: 'POST' }
    );
  }

  /**
   * Delete the session and everything it owns, including its Score_Run
   * outcome objects; the exported Tuning_Samples stay in the Sample_Store
   * (Requirements 10.2, 10.5).
   */
  async deleteTuningSession(
    sessionId: string
  ): Promise<DeleteTuningSessionResponse> {
    return this.request<DeleteTuningSessionResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}`,
      { method: 'DELETE' }
    );
  }

  /**
   * A filtered page of Tuning_Samples with presigned image URLs valid for
   * `expiresInSeconds` (at most 30 minutes — Requirements 4.4, 4.8).
   * Booleans are sent only when set, so an unset filter never narrows the
   * page.
   */
  async listTuningSamples(
    sessionId: string,
    params: ListTuningSamplesParams = {}
  ): Promise<ListTuningSamplesResponse> {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null || value === '') {
        continue;
      }
      query.set(key, typeof value === 'boolean' ? String(value) : `${value}`);
    }
    const suffix = query.toString() ? `?${query.toString()}` : '';
    return this.request<ListTuningSamplesResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}/samples${suffix}`
    );
  }

  /**
   * Set (or, with `label: null`, clear) the Label of one or many samples;
   * each change is persisted immediately (Requirements 4.2, 4.3).
   */
  async setTuningSampleLabels(
    sessionId: string,
    body: SetTuningLabelsBody
  ): Promise<SetTuningLabelsResponse> {
    return this.request<SetTuningLabelsResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}/samples/labels`,
      { method: 'PUT', body: JSON.stringify(body) }
    );
  }

  /**
   * Toggle Synthetic_Negatives: enabling creates one NOK sample per
   * (OK-labelled sample × sibling node with a Reference_Image of the same
   * execution), disabling removes them and leaves every indexed sample and
   * Label unchanged (Requirements 4.5, 4.6).
   */
  async setTuningSyntheticNegatives(
    sessionId: string,
    enabled: boolean
  ): Promise<SyntheticNegativesResponse> {
    return this.request<SyntheticNegativesResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}/synthetic-negatives`,
      { method: 'PUT', body: JSON.stringify({ enabled }) }
    );
  }

  /** Create a Candidate; duplication is this call with the source's
   *  Prompt_Set (Requirement 5.2). */
  async createTuningCandidate(
    sessionId: string,
    body: TuningCandidateBody
  ): Promise<TuningCandidateResponse> {
    return this.request<TuningCandidateResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}/candidates`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /** Edit a Candidate. The Baseline_Candidate is read-only: a 409
   *  `BASELINE_READ_ONLY` (Requirements 5.1, 5.2). */
  async updateTuningCandidate(
    sessionId: string,
    candidateId: string,
    body: TuningCandidateBody
  ): Promise<TuningCandidateResponse> {
    return this.request<TuningCandidateResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}`
      + `/candidates/${encodeURIComponent(candidateId)}`,
      { method: 'PUT', body: JSON.stringify(body) }
    );
  }

  /** Delete a Candidate and its Score_Runs, leaving every other Candidate,
   *  Score_Run, sample and Label unchanged (Requirement 5.7). */
  async deleteTuningCandidate(
    sessionId: string,
    candidateId: string
  ): Promise<DeleteTuningCandidateResponse> {
    return this.request<DeleteTuningCandidateResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}`
      + `/candidates/${encodeURIComponent(candidateId)}`,
      { method: 'DELETE' }
    );
  }

  /**
   * The exact user message (prompt plus the appended Verdict_Instruction)
   * and system text the Invocation_Builder will send for a Candidate, with
   * the non-blocking parser-hostile-settings warnings (Requirements
   * 5.3-5.5). The route carries no session in its path, so the session is
   * named explicitly.
   */
  async getTuningCandidatePreview(
    candidateId: string,
    sessionId: string
  ): Promise<CandidatePreviewResponse> {
    const query = new URLSearchParams({ session_id: sessionId });
    return this.request<CandidatePreviewResponse>(
      `/workflow-tuning/anomaly/candidates/${encodeURIComponent(candidateId)}`
      + `/preview?${query.toString()}`
    );
  }

  /**
   * Start a Score_Run for a Candidate: 202 with the invocation count it
   * will issue. A second run in the session is a 409 naming the
   * in-progress one; repeats outside 1..3 and more than 600 planned
   * invocations are 400s; a VLM run needs an eligible device
   * (Requirements 6.6, 6.9, 6.10, 6.13).
   */
  async startTuningScoreRun(
    sessionId: string,
    body: StartScoreRunBody
  ): Promise<StartScoreRunResponse> {
    return this.request<StartScoreRunResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}/score-runs`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /** A Score_Run's progress and running Score_Summary (Requirement 6.8). */
  async getTuningScoreRun(runId: string): Promise<ScoreRunResponse> {
    return this.request<ScoreRunResponse>(
      `/workflow-tuning/anomaly/score-runs/${encodeURIComponent(runId)}`
    );
  }

  /**
   * A page of Sample_Outcomes with their samples, filterable by category
   * and sortable by confidence, each carrying the raw answer and the parse
   * failure reason (Requirements 7.2, 7.4).
   */
  async listTuningScoreRunOutcomes(
    runId: string,
    params: ListScoreRunOutcomesParams = {}
  ): Promise<ScoreRunOutcomesResponse> {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null || value === '') {
        continue;
      }
      query.set(key, `${value}`);
    }
    const suffix = query.toString() ? `?${query.toString()}` : '';
    return this.request<ScoreRunOutcomesResponse>(
      `/workflow-tuning/anomaly/score-runs/${encodeURIComponent(runId)}/outcomes${suffix}`
    );
  }

  /** Cancel a running Score_Run, keeping every outcome it already produced
   *  (Requirement 6.11). */
  async cancelTuningScoreRun(runId: string): Promise<CancelScoreRunResponse> {
    return this.request<CancelScoreRunResponse>(
      `/workflow-tuning/anomaly/score-runs/${encodeURIComponent(runId)}/cancel`,
      { method: 'POST' }
    );
  }

  /** The samples on which two Score_Runs of the same session produced
   *  different categories (Requirement 7.3). */
  async diffTuningScoreRuns(
    runId: string,
    otherRunId: string
  ): Promise<ScoreRunDiffResponse> {
    return this.request<ScoreRunDiffResponse>(
      `/workflow-tuning/anomaly/score-runs/${encodeURIComponent(runId)}`
      + `/diff/${encodeURIComponent(otherRunId)}`
    );
  }

  /**
   * Select the Candidate to apply (`null` clears the selection); the
   * response carries the selection's latest run and its false-pass count
   * so the UI can show it prominently (Requirements 7.5, 7.6).
   */
  async setTuningSelection(
    sessionId: string,
    candidateId: string | null
  ): Promise<SetSelectionResponse> {
    return this.request<SetSelectionResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}/selection`,
      { method: 'PUT', body: JSON.stringify({ candidateId }) }
    );
  }

  /**
   * Apply the selected Candidate as a new Workflow_Definition version,
   * changing exactly the three Prompt_Set parameters through the designer
   * save path (`workflow:save`, Requirement 8). Requires a completed
   * Score_Run on the selection (409 otherwise); nothing is validated,
   * packaged or deployed.
   */
  async applyTuningCandidate(
    sessionId: string,
    body: ApplyCandidateBody = {}
  ): Promise<ApplyCandidateResponse> {
    return this.request<ApplyCandidateResponse>(
      `/workflow-tuning/anomaly/sessions/${encodeURIComponent(sessionId)}/apply`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  // Manifest Validator endpoints
  async manifestValidator(data: {
    action: 'validate' | 'transform' | 'fix_timestamps' | 'validate_and_transform';
    manifestPath: string;
    usecaseId: string;
    outputPath?: string;
  }): Promise<any> {
    return this.request('/manifest-validator', {
      method: 'POST',
      body: JSON.stringify(data),
    });
  }

  // Workflow debug mode (workflow-debug-mode design §7.2; workflow_debug_api.py).
  // Every route carries the Cognito authorizer and resolves the use case
  // (from the path or the stored session) before `has_permission`:
  // MANAGE_DEVICES to start and stop, VIEW_DEVICE_LOGS to read, PortalAdmin
  // for the console link. Refusals arrive as `DebugApiError` (the simple
  // `{error, error_code, remedy?}` envelope); a 429 is not retried here.

  /** The debug routes' `request`: the same path, the typed refusal. */
  private async debugRequest<T>(endpoint: string, options: RequestInit = {}): Promise<T> {
    try {
      return await this.request<T>(endpoint, options);
    } catch (err) {
      throw DebugApiError.from(err);
    }
  }

  /**
   * Start a session for one device or every registered device of the
   * workflow (`POST /debug/usecases/{usecase_id}/sessions`, 201). Refusals:
   * 400 `invalid_session` | `device_not_recorded` | `no_target_devices`,
   * 409 `debug_session_limit` | `debug_session_exists` |
   * `registry_enforcement_required` | `debug_images_unavailable`,
   * 502 `debug_sink_unavailable`; each carries a `remedy` where one exists.
   */
  async createDebugSession(
    usecaseId: string,
    body: CreateDebugSessionBody
  ): Promise<CreateDebugSessionResponse> {
    return this.debugRequest<CreateDebugSessionResponse>(
      `/debug/usecases/${encodeURIComponent(usecaseId)}/sessions`,
      { method: 'POST', body: JSON.stringify(body) }
    );
  }

  /**
   * The use case's sessions, newest `expiresAt` first, 50 per page
   * (`GET /debug/usecases/{usecase_id}/sessions?state=&next=`). The state
   * filter applies to the page, so a filtered page may be short.
   */
  async listDebugSessions(
    usecaseId: string,
    params: { state?: 'pending' | 'active' | 'stopped' | 'expired'; next?: string } = {}
  ): Promise<ListDebugSessionsResponse> {
    const query = new URLSearchParams();
    if (params.state) query.set('state', params.state);
    if (params.next) query.set('next', params.next);
    const suffix = query.toString() ? `?${query.toString()}` : '';
    return this.debugRequest<ListDebugSessionsResponse>(
      `/debug/usecases/${encodeURIComponent(usecaseId)}/sessions${suffix}`
    );
  }

  /** One session with each device's `reported` state (`GET /debug/sessions/{id}`). */
  async getDebugSession(sessionId: string): Promise<DebugSession> {
    return this.debugRequest<DebugSession>(`/debug/sessions/${encodeURIComponent(sessionId)}`);
  }

  /**
   * Stop a live session (`DELETE /debug/sessions/{id}`): the shadow entry is
   * removed on every device, the session becomes `stopped`. 409
   * `debug_session_not_live` when it is not pending or active.
   */
  async stopDebugSession(sessionId: string): Promise<StopDebugSessionResponse> {
    return this.debugRequest<StopDebugSessionResponse>(
      `/debug/sessions/${encodeURIComponent(sessionId)}`,
      { method: 'DELETE' }
    );
  }

  /**
   * One page of the Pair's debug log (`GET /debug/usecases/{usecase_id}/log`).
   * Every query parameter of design §7.2 is serialized when given;
   * `from`/`to` bound the write time and `next` is only valid within the same
   * window. A 429 `log_read_throttled` surfaces as a `DebugApiError` carrying
   * `retryAfterMs`; a 400 `invalid_token` means "repeat the window without a
   * token" (design §8 step 4).
   */
  async getDebugLog(usecaseId: string, query: DebugLogQuery): Promise<DebugLogResponse> {
    const params = new URLSearchParams();
    params.set('device_id', query.device_id);
    params.set('workflow_id', query.workflow_id);
    const numeric: Array<keyof DebugLogQuery> = ['from', 'to', 'limit', 'ts_from', 'ts_to'];
    for (const key of numeric) {
      const value = query[key];
      if (typeof value === 'number' && Number.isFinite(value)) {
        params.set(key, String(Math.trunc(value)));
      }
    }
    const textual: Array<keyof DebugLogQuery> = ['next', 'execution_id', 'node_id', 'level', 'type'];
    for (const key of textual) {
      const value = query[key];
      if (typeof value === 'string' && value !== '') {
        params.set(key, value);
      }
    }
    return this.debugRequest<DebugLogResponse>(
      `/debug/usecases/${encodeURIComponent(usecaseId)}/log?${params.toString()}`
    );
  }

  /**
   * A 120 s presigned GET of a run's image
   * (`GET /debug/sessions/{id}/images/{execution_id}?device_id=`). 409
   * `registry_enforcement_required` while registry enforcement is off, 404
   * `image_not_found` when the device uploaded none. `deviceId` is optional
   * for a single-device session.
   */
  async getDebugImageUrl(
    sessionId: string,
    executionId: string,
    deviceId?: string
  ): Promise<DebugImageUrlResponse> {
    const suffix = deviceId ? `?device_id=${encodeURIComponent(deviceId)}` : '';
    return this.debugRequest<DebugImageUrlResponse>(
      `/debug/sessions/${encodeURIComponent(sessionId)}/images/${encodeURIComponent(executionId)}${suffix}`
    );
  }

  /**
   * The CloudWatch console deep link of a device's stream
   * (`GET /debug/sessions/{id}/console-link?device_id=`), PortalAdmin only
   * (403 `INSUFFICIENT_PERMISSIONS` otherwise).
   */
  async getDebugConsoleLink(sessionId: string, deviceId?: string): Promise<DebugConsoleLinkResponse> {
    const suffix = deviceId ? `?device_id=${encodeURIComponent(deviceId)}` : '';
    return this.debugRequest<DebugConsoleLinkResponse>(
      `/debug/sessions/${encodeURIComponent(sessionId)}/console-link${suffix}`
    );
  }

  // Workflow telemetry dashboards (workflow-telemetry-dashboards design
  // §8.3, §8.4, §9, §10.1, §11.2; telemetry_api.py). Every route carries the
  // Cognito authorizer and resolves the use case (path, query, body or the
  // stored Dashboard) before `has_permission`: dashboards:read to read,
  // dashboards:manage to create and change, telemetry:manage for the
  // settings and rejections, PortalAdmin for the account-wide rejections.
  // Refusals arrive as `TelemetryApiError` (the simple `{error, error_code,
  // remedy?}` envelope). Epoch milliseconds everywhere a time is sent.

  /** The telemetry routes' `request`: the same path, the typed refusal. */
  private async telemetryRequest<T>(
    endpoint: string,
    options: RequestInit = {},
    onStatus?: (status: number) => void
  ): Promise<T> {
    try {
      return await this.request<T>(endpoint, options, onStatus);
    } catch (err) {
      throw TelemetryApiError.from(err);
    }
  }

  private telemetryDashboardPath(dashboardId: string, suffix = ''): string {
    return `/telemetry/dashboards/${encodeURIComponent(dashboardId)}${suffix}`;
  }

  /** Serializes the given query parameters; integers truncated, empties dropped. */
  private static telemetryQuery(params: Record<string, string | number | string[] | undefined | null>): string {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null) continue;
      if (Array.isArray(value)) {
        const joined = value.filter((v) => typeof v === 'string' && v !== '').join(',');
        if (joined) query.set(key, joined);
      } else if (typeof value === 'number') {
        if (Number.isFinite(value)) query.set(key, String(Math.trunc(value)));
      } else if (value !== '') {
        query.set(key, value);
      }
    }
    const text = query.toString();
    return text ? `?${text}` : '';
  }

  /**
   * The schema registry, the measure catalog, the three templates, the Now
   * poll period and the cadence table (`GET /telemetry/schemas`; any
   * authenticated user, design §8.1, §15.2 decision Q4).
   */
  async getTelemetrySchemas(): Promise<TelemetrySchemasResponse> {
    return this.telemetryRequest<TelemetrySchemasResponse>('/telemetry/schemas');
  }

  /** The use case's settings and readiness checklist (`GET …/settings`; telemetry:manage, design §10.1). */
  async getTelemetrySettings(usecaseId: string): Promise<TelemetrySettingsResponse> {
    return this.telemetryRequest<TelemetrySettingsResponse>(
      `/telemetry/usecases/${encodeURIComponent(usecaseId)}/settings`
    );
  }

  /**
   * Write the settings and the devices' control shadows (`PUT …/settings`).
   * Answers 200 with the per-device shadow results, or 202 (`status: 202`,
   * `pending_devices`, `message`) above 40 devices, when the maintenance
   * function finishes the shadow writes within 5 minutes (design §10.2).
   * Refusals: 400 `invalid_settings` (`field`), `region_not_supported`,
   * `usecase_role_invalid`, `media_location_not_writable`, `bucket_not_allowed`.
   */
  async putTelemetrySettings(
    usecaseId: string,
    body: TelemetrySettingsUpdate
  ): Promise<TelemetrySettingsUpdateResponse> {
    let status = 200;
    const answer = await this.telemetryRequest<TelemetrySettingsUpdateResponse>(
      `/telemetry/usecases/${encodeURIComponent(usecaseId)}/settings`,
      { method: 'PUT', body: JSON.stringify(body) },
      (s) => {
        status = s;
      }
    );
    return { ...answer, status };
  }

  /**
   * The templates with their availability for a workflow on devices
   * (`GET …/templates?workflow_id=&device_ids=`; dashboards:manage, design §8.2).
   */
  async getTelemetryTemplates(
    usecaseId: string,
    params: { workflow_id?: string; device_ids?: string[] } = {}
  ): Promise<TelemetryTemplatesResponse> {
    const query = ApiService.telemetryQuery({ workflow_id: params.workflow_id, device_ids: params.device_ids });
    return this.telemetryRequest<TelemetryTemplatesResponse>(
      `/telemetry/usecases/${encodeURIComponent(usecaseId)}/templates${query}`
    );
  }

  /**
   * The rejection counters and samples of the last hour: the use case's
   * (`GET /telemetry/usecases/{id}/rejections`; telemetry:manage) or, with
   * `accountId`, the account-wide ones (`GET /telemetry/rejections?account_id=`;
   * PortalAdmin only, design §9.1).
   */
  async getTelemetryRejections(scope: { usecaseId: string } | { accountId: string }): Promise<TelemetryRejections> {
    if ('usecaseId' in scope) {
      return this.telemetryRequest<TelemetryRejections>(
        `/telemetry/usecases/${encodeURIComponent(scope.usecaseId)}/rejections`
      );
    }
    return this.telemetryRequest<TelemetryRejections>(
      `/telemetry/rejections${ApiService.telemetryQuery({ account_id: scope.accountId })}`
    );
  }

  /** The use case's dashboards, newest first (`GET /telemetry/dashboards?usecase_id=`; dashboards:read). */
  async listDashboards(usecaseId: string): Promise<ListDashboardsResponse> {
    return this.telemetryRequest<ListDashboardsResponse>(
      `/telemetry/dashboards${ApiService.telemetryQuery({ usecase_id: usecaseId })}`
    );
  }

  /**
   * Create a dashboard (`POST /telemetry/dashboards`, 201 `{dashboard, devices}`;
   * dashboards:manage). Refusals: 400 `invalid_dashboard` (`field`),
   * `device_not_recorded` (with the Device_Record_Remedy), 409
   * `dashboard_name_taken`, `dashboard_limit_reached`, `dashboard_conflict`.
   */
  async createDashboard(body: CreateDashboardBody): Promise<DashboardWriteResponse> {
    return this.telemetryRequest<DashboardWriteResponse>('/telemetry/dashboards', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  }

  /**
   * One dashboard (`GET /telemetry/dashboards/{id}`; dashboards:read). The
   * route answers `{dashboard}`, the wrapper of the create and patch answers;
   * the record is returned unwrapped, and an answer without it is an error
   * the page shows instead of a record it cannot render.
   */
  async getDashboard(dashboardId: string): Promise<Dashboard> {
    const answer = await this.telemetryRequest<GetDashboardResponse>(this.telemetryDashboardPath(dashboardId));
    if (!answer || typeof answer !== 'object' || !answer.dashboard || typeof answer.dashboard !== 'object') {
      throw new Error('The dashboard answer carries no dashboard record');
    }
    return answer.dashboard;
  }

  /** Rename or re-device a dashboard (`PATCH /telemetry/dashboards/{id}`; dashboards:manage). */
  async patchDashboard(dashboardId: string, body: PatchDashboardBody): Promise<DashboardWriteResponse> {
    return this.telemetryRequest<DashboardWriteResponse>(this.telemetryDashboardPath(dashboardId), {
      method: 'PATCH',
      body: JSON.stringify(body),
    });
  }

  /** Delete a dashboard (`DELETE /telemetry/dashboards/{id}`; dashboards:manage). */
  async deleteDashboard(dashboardId: string): Promise<DeleteDashboardResponse> {
    return this.telemetryRequest<DeleteDashboardResponse>(this.telemetryDashboardPath(dashboardId), {
      method: 'DELETE',
    });
  }

  /** The Now and Health answer (`GET …/{id}/now`; dashboards:read, design §9.1). */
  async getDashboardNow(dashboardId: string): Promise<DashboardNowResponse> {
    return this.telemetryRequest<DashboardNowResponse>(this.telemetryDashboardPath(dashboardId, '/now'));
  }

  /**
   * The chart series (`GET …/{id}/series?from=&to=[&device_id=][&measures=]`,
   * design §8.3). `from` and `to` are epoch milliseconds; `device_id` and
   * `measures` are the per-Device drill-down and test parameters: the pages
   * make exactly one request per Dashboard per refresh with neither.
   * Refusals: 400 `invalid_range`, `range_too_long` (400 days),
   * `invalid_device`, `invalid_measure`.
   */
  async getDashboardSeries(dashboardId: string, query: SeriesQuery): Promise<DashboardSeriesResponse> {
    const params = ApiService.telemetryQuery({
      from: query.from,
      to: query.to,
      device_id: query.device_id,
      measures: query.measures,
    });
    return this.telemetryRequest<DashboardSeriesResponse>(this.telemetryDashboardPath(dashboardId, `/series${params}`));
  }

  /**
   * The Events list, newest first, 50 per page (`GET …/{id}/events`, design
   * §8.4); `from`/`to` default to the last 24 hours (at most 30 days).
   */
  async getDashboardEvents(dashboardId: string, query: EventsQuery = {}): Promise<DashboardEventsResponse> {
    const params = ApiService.telemetryQuery({
      from: query.from,
      to: query.to,
      type: query.type,
      device_id: query.device_id,
      cursor: query.cursor,
    });
    return this.telemetryRequest<DashboardEventsResponse>(this.telemetryDashboardPath(dashboardId, `/events${params}`));
  }

  /** The clip gallery page, newest first, 25 per page (`GET …/{id}/clips`, design §9.2). */
  async getDashboardClips(dashboardId: string, query: ClipsQuery = {}): Promise<DashboardClipsResponse> {
    const params = ApiService.telemetryQuery({
      from: query.from,
      to: query.to,
      reason: query.reason,
      device_id: query.device_id,
      cursor: query.cursor,
    });
    return this.telemetryRequest<DashboardClipsResponse>(this.telemetryDashboardPath(dashboardId, `/clips${params}`));
  }

  /**
   * Three presigned URLs of a clip, valid 15 minutes (`GET …/clips/{clip_ref}/media`;
   * dashboards:read and the registry-enforcement guard). 409
   * `registry_enforcement_required` while enforcement is off, 409
   * `clip_media_unavailable`, 404 `clip_not_found`.
   */
  async getClipMedia(dashboardId: string, clipRef: string): Promise<ClipMediaResponse> {
    return this.telemetryRequest<ClipMediaResponse>(
      this.telemetryDashboardPath(dashboardId, `/clips/${encodeURIComponent(clipRef)}/media`)
    );
  }

  /**
   * Take or renew the viewer's live slot for a device (`POST …/{id}/live-lease
   * {device_id}`, design §9.3). 409 `telemetry_disabled` | `live_unavailable`
   * | `live_viewing_limit` | `registry_enforcement_required`, 429
   * `live_capacity_reached` (`reason` usecase_slots | device_live_limit),
   * 502 `live_lease_failed`.
   */
  async acquireLiveLease(dashboardId: string, deviceId: string): Promise<LiveLeaseResponse> {
    return this.telemetryRequest<LiveLeaseResponse>(this.telemetryDashboardPath(dashboardId, '/live-lease'), {
      method: 'POST',
      body: JSON.stringify({ device_id: deviceId }),
    });
  }

  /**
   * The newest live frame (`GET …/{id}/live?device_id=&have=`, design §9.3).
   * `have` is the previous answer's `frame_token`; the answer is `frame: null`
   * with the echoed token when nothing newer exists, so the tile keeps its image.
   */
  async getLiveFrame(dashboardId: string, deviceId: string, have?: string | null): Promise<LiveFrameResponse> {
    const params = ApiService.telemetryQuery({ device_id: deviceId, have: have ?? undefined });
    return this.telemetryRequest<LiveFrameResponse>(this.telemetryDashboardPath(dashboardId, `/live${params}`));
  }
}

export const apiService = new ApiService();
export default apiService;
