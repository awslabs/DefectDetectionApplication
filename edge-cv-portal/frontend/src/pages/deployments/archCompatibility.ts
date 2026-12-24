/**
 * Shared architecture-compatibility twin for the deployment screen
 * (device-arch-compatibility, tasks 3.1/4.x, Requirements 3, 4, 5).
 *
 * A pure, UI-free module (mirroring `vllmArchGate.ts`) that unifies the
 * gated-component `Target_Architecture` compatibility contract the
 * Create/Revise Deployment screen predicts client-side. The predicate is
 * intentionally identical in shape to the authoritative backend gate
 * `evaluate_vllm_arch_gate` in
 * edge-cv-portal/backend/functions/deployments.py — exact-name
 * `Set.has` membership, no cross-architecture fallback, fail closed on a
 * null device architecture or an empty supported set (Requirement 5.1).
 * The backend gate remains the sole enforcement point; this twin only
 * predicts its verdict so incompatible components can be hidden/labeled
 * before submit.
 *
 * Kept free of React/UI imports so the fast-check property test
 * (task 3.2) can exercise it directly.
 *
 * vLLM keying note (vllm-multi-arch-publish-conflict design step 13): a
 * published vLLM model is now ONE Per_JetPack_Component per packaged
 * target, so the `vllmArchs` entries this module reads are keyed by the
 * SUFFIXED per-JetPack component name (`model-vllm-{safe}-jetson-xavier-jp7`)
 * and each entry holds that component's own single architecture, resolved
 * by `vllmArchsForComponent` in `vllmArchGate.ts`. No production change is
 * needed here: `componentSupportedArchs` already keys `vllmArchs` by the
 * exact component name, and `inferComponentTargetArchs` already matches the
 * `jp5`/`jp6`/`jp7` token a suffixed name carries (Requirement 2.13).
 *
 * Compiled-ONNX per-JetPack note (onnx-jetson-publish-packaging design
 * step 7, Requirements 2.11, 3.13): per-JetPack ONNX model components
 * (`model-{safe}-onnx-jetson-xavier-jp{N}`, published from the
 * `onnx-jetson-xavier-jp{N}` targets in `packaging.ONNX_ARCH_TO_TARGET`)
 * are NON-gated components — `classifyGatedComponent` returns null for
 * them (no `model-vllm-` prefix, not a plugin) — resolved by the
 * JetPack-token inference below to their singleton arch
 * (`arm64_jp{N}`). No production change was needed here: the
 * `jp5`/`jp6`/`jp7` regex already covers the `-jp{N}` suffix these names
 * carry. The contract is pinned by the fast-check property suite in
 * `onnxComponentArch.property.test.ts` and the
 * `CreateDeployment.archFilter.test.tsx` JP7 ONNX cases.
 *
 * arm64 NVIDIA note (arm64-nvidia-support Requirements 7.2 to 7.4): the
 * LocalServer `aws.edgeml.dda.LocalServer.arm64Nvidia` and the model
 * components published for its targets (`model-{safe}-arm64-cuda`,
 * `model-{safe}-onnx-arm64-cuda`) are NON-gated too, and no backend gate
 * checks their architecture. `inferComponentTargetArchs` resolves them to
 * `arm64_nvidia`, and `isInferredArchCompatibleWithAllDevices` is the
 * rule the deployment screen applies to every name-inferred component:
 * with no backend gate for them, it is where these components are
 * matched to a device. The vLLM twin `model-vllm-{safe}-arm64-cuda` is
 * gated and resolved through `vllmArchGate.ts`.
 */
import { architectureLabel, isPluginComponent } from './pluginComponents';
import { isVllmModelComponent } from './vllmArchGate';

/** The client-side gated classes the deploy-screen arch filter covers. */
export type GatedKind = 'vllm' | 'plugin';

/** Lower-cased bare LocalServer names of the generic arm64 CPU build. */
const ARM64_CPU_LOCAL_SERVER_NAMES = new Set([
  'aws.edgeml.dda.localserver.arm64',
  'aws.edgeml.dda.localserver.aarch64',
]);
/** Component-name suffix greengrass_publish.py gives 'arm64-cpu' publishes. */
const ARM64_CPU_TARGET_SUFFIX = '-arm64-cpu';
/** Component-name suffix of the retired JetPack 4 'jetson-xavier' target. */
const RETIRED_JP4_TARGET_SUFFIX = '-jetson-xavier';
/**
 * The Target_Architecture of arm64 hosts with an NVIDIA GPU and no Jetson
 * Linux, served by `aws.edgeml.dda.LocalServer.arm64Nvidia`.
 */
const ARM64_NVIDIA_ARCH = 'arm64_nvidia';
/** Lower-cased LocalServer name of the arm64 NVIDIA GPU build. */
const ARM64_NVIDIA_LOCAL_SERVER_NAME = 'aws.edgeml.dda.localserver.arm64nvidia';
/**
 * Component-name suffix greengrass_publish.py gives 'arm64-cuda' publishes.
 * The compiled-ONNX target 'onnx-arm64-cuda' ends in it as well.
 */
const ARM64_NVIDIA_TARGET_SUFFIX = '-arm64-cuda';

/**
 * Infer the DDA Target_Architecture(s) a component targets from its
 * component name: the JetPack token of the DDA naming convention
 * (`*-jp5`, `*JP6`, `arm64JP5`, `LocalServer.arm64JP6`, …), the arm64
 * NVIDIA GPU naming (`LocalServer.arm64Nvidia`, `*-arm64-cuda`), or the
 * generic arm64 CPU naming (the bare `LocalServer.arm64`, `*-arm64-cpu`).
 *
 * This covers ordinary (non-gated) model and LocalServer components,
 * which the backend deployment gate does NOT arch-check but which still
 * only run on the matching JetPack major: a `-jp5` build must not be
 * offered for a jp6 device (device-arch-compatibility Req 3). Returns
 * the inferred fixed-set arch(es), or `[]` when the name carries no
 * JetPack, NVIDIA or CPU token (arch cannot be judged from the name — the
 * component is left to the coarse arm64/amd64 filter and kept).
 *
 * Matched case-insensitively; the `jpN` token is bounded by a non-digit
 * (or string end) so `jp5` does not match inside `jp513`-style strings
 * only via its leading major — the JetPack MAJOR is what gates.
 */
export function inferComponentTargetArchs(componentName: string): string[] {
  const name = String(componentName).toLowerCase();
  const archs = new Set<string>();
  // Match a jetpack major token: jp4/jp5/jp6/jp7 or jetpack4/5/6/7, where
  // the digit is the major and is not immediately followed by another digit
  // (so "jp6" and "jp6.2" match major 6; "arm64jp5" matches major 5;
  // "arm64JP7" matches major 7 — jetpack7-support Req 7.3). JetPack 4 is
  // retired: its token still resolves (to `arm64_jp4`, which no supported
  // device records), so a JP4-era component is never offered to a
  // supported device instead of slipping through the coarse arm64 filter.
  // Keep the token set in sync with JP_TOKEN_RE in the backend's
  // test_vllm_multi_arch_publish_properties.py.
  const re = /(?:jp|jetpack)(4|5|6|7)(?![0-9])/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(name)) !== null) {
    archs.add(`arm64_jp${m[1]}`);
  }
  // The legacy bare 'jetson-xavier' compile target was JetPack 4 only.
  if (name.endsWith(RETIRED_JP4_TARGET_SUFFIX)) {
    archs.add('arm64_jp4');
  }
  // The arm64 NVIDIA GPU build for hosts without Jetson Linux
  // (arm64-nvidia-support Requirements 7.2, 7.3): its LocalServer name and
  // models published for the 'arm64-cuda' and 'onnx-arm64-cuda' targets.
  // "…LocalServer.arm64Nvidia" starts with the bare CPU name, so it is
  // tested before that name; the CPU names below are matched whole, and
  // the two builds are never confused.
  if (name === ARM64_NVIDIA_LOCAL_SERVER_NAME || name.endsWith(ARM64_NVIDIA_TARGET_SUFFIX)) {
    archs.add(ARM64_NVIDIA_ARCH);
  }
  // The generic arm64 CPU build: the bare LocalServer name (and its legacy
  // aarch64 alias) and models published for the 'arm64-cpu' compile target.
  if (ARM64_CPU_LOCAL_SERVER_NAMES.has(name) || name.endsWith(ARM64_CPU_TARGET_SUFFIX)) {
    archs.add('arm64_cpu');
  }
  return [...archs];
}

/**
 * True iff a NON-gated component whose Target_Architecture(s) were
 * inferred from its name (`inferComponentTargetArchs`) may be offered for
 * EVERY selected device.
 *
 * - An empty inferred set is not judged by name: true (the component is
 *   left to the coarse arm64/amd64 filter).
 * - A device with a recorded Target_Architecture is compatible only when
 *   that architecture is in the inferred set, by exact name.
 * - A device with NO recorded Target_Architecture cannot be judged by
 *   name and does not hide the component. That is the rule this screen
 *   has always applied to name-inferred components, and it is unchanged
 *   for every architecture but one: a component that targets
 *   `arm64_nvidia` (the arm64 NVIDIA LocalServer and the models published
 *   for it) is incompatible with such a device until its architecture is
 *   recorded (arm64-nvidia-support Requirement 7.4).
 */
export function isInferredArchCompatibleWithAllDevices(
  inferred: string[],
  deviceArchs: (string | null)[]
): boolean {
  if (inferred.length === 0) {
    return true;
  }
  const targets = new Set(inferred);
  const failsClosedOnUnrecorded = targets.has(ARM64_NVIDIA_ARCH);
  return deviceArchs.every((arch) =>
    arch === null ? !failsClosedOnUnrecorded : targets.has(arch)
  );
}

/**
 * A component as far as the arch filter is concerned. Structurally a
 * subset of `CreateDeployment.tsx`'s `ComponentInfo` so callers can pass
 * their component records directly without a shared import.
 */
export interface ArchGatedComponent {
  component_name: string;
  /** Plugin_Component supported Target_Architectures (components.py). */
  supported_architectures?: string[];
}

/**
 * Which gated class a component belongs to for client-side arch
 * filtering, or null when it is not client-side gateable.
 *
 * `model-vllm-*` → 'vllm'; `dda.plugin.*` → 'plugin'. Everything else —
 * including LLM-bearing workflow components, whose
 * has_llm_inference/packaged_architectures discriminators are not
 * exposed to the client — returns null and stays backend-authoritative
 * (Requirements 3.6, 5.3).
 */
export function classifyGatedComponent(
  componentName: string
): GatedKind | null {
  if (isVllmModelComponent(componentName)) {
    return 'vllm';
  }
  if (isPluginComponent(componentName)) {
    return 'plugin';
  }
  return null;
}

/**
 * The component's Supported_Architecture_Set. For plugins the listing's
 * `supported_architectures`; for vLLM the set resolved by component name
 * (see the catalog resolution effect). An unresolvable/undefined set
 * yields `[]` so the component fails closed (Requirement 5.2). A
 * non-gated component also yields `[]` (it is never arch-filtered, so
 * the set is never consulted).
 */
export function componentSupportedArchs(
  component: ArchGatedComponent,
  vllmArchs: Record<string, string[]>
): string[] {
  const kind = classifyGatedComponent(component.component_name);
  if (kind === 'plugin') {
    return component.supported_architectures ?? [];
  }
  if (kind === 'vllm') {
    return vllmArchs[component.component_name] ?? [];
  }
  return [];
}

/**
 * Exact-name membership of a device's recorded Target_Architecture in a
 * component's Supported_Architecture_Set. A null device architecture and
 * an empty supported set are both incompatible (fail closed) — the same
 * predicate as the backend `evaluate_vllm_arch_gate` `device_arch in
 * supported` check (Requirement 5.1).
 */
export function isArchCompatible(
  deviceArch: string | null,
  supported: string[]
): boolean {
  if (deviceArch === null) {
    return false;
  }
  return new Set(supported).has(deviceArch);
}

/**
 * True iff the component is compatible with EVERY selected device
 * architecture (Requirement 3.2). An empty device list yields true (no
 * constraint applies yet — Requirement 5.4).
 */
export function isCompatibleWithAllDevices(
  supported: string[],
  deviceArchs: (string | null)[]
): boolean {
  return deviceArchs.every((arch) => isArchCompatible(arch, supported));
}

/**
 * Human-readable exclusion reason for a gated component: the selected
 * device Target_Architecture(s) that caused the exclusion and the
 * component's Supported_Architecture_Set (Requirement 3.4), reusing the
 * `describeVllmArchEntry` / `describeArchUnsupported` phrasing and the
 * shared `architectureLabel`.
 */
export function describeArchIncompatibility(
  component: ArchGatedComponent,
  deviceArchs: Record<string, string | null>,
  supported: string[]
): string {
  const supportedLabel =
    supported.length > 0
      ? supported.map(architectureLabel).join(', ')
      : 'no supported architectures recorded';

  const offending = Object.keys(deviceArchs)
    .sort()
    .filter((device) => !isArchCompatible(deviceArchs[device], supported))
    .map((device) => {
      const arch = deviceArchs[device];
      return arch
        ? `"${device}" (recorded architecture ${architectureLabel(arch)})`
        : `"${device}" (no recorded architecture)`;
    });

  const devicePart =
    offending.length > 0 ? offending.join(', ') : 'the selected device(s)';

  return (
    `${component.component_name} is not supported by ${devicePart} ` +
    `(supported: ${supportedLabel})`
  );
}
