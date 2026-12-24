/**
 * Property-based tests for the deploy-screen architecture-compatibility
 * twin (device-arch-compatibility task 3.2).
 *
 * These assert the pure predicate in `archCompatibility.ts` matches the
 * backend `evaluate_vllm_arch_gate` semantics: exact-name membership,
 * fail-closed on a null device architecture, fail-closed on an empty
 * supported set, the all-devices conjunction, twin-equivalence with the
 * gate over client-classifiable gated components, and the non-gated
 * exemption. Every property runs a minimum of 100 examples.
 *
 * They also hold the frontend half of arm64-nvidia-support Property 4
 * (Requirements 7.2, 7.3, 7.4): a LocalServer or model component is
 * matched to a device by the architecture its name stands for, by exact
 * name, and a component for arm64_nvidia is incompatible with a device
 * that has no recorded architecture.
 */
import { describe, expect, it } from 'vitest';
import fc from 'fast-check';
import {
  classifyGatedComponent,
  componentSupportedArchs,
  inferComponentTargetArchs,
  isArchCompatible,
  isCompatibleWithAllDevices,
  isInferredArchCompatibleWithAllDevices,
} from './archCompatibility';
import {
  VLLM_TARGET_SUFFIX_TO_ARCH,
  VllmComponentManifest,
  evaluateVllmArchGate,
  vllmArchsForComponent,
} from './vllmArchGate';

const RUNS = { numRuns: 100 };

// The fixed DDA Target_Architecture set the gates match by exact name,
// plus some out-of-set noise so exactness is genuinely exercised.
const FIXED_ARCHS = [
  'x86_64',
  'x86_64_nvidia',
  'arm64_cpu',
  'arm64_jp5',
  'arm64_jp6',
  'arm64_jp7',
  'arm64_nvidia',
];
const archArb = fc.constantFrom(...FIXED_ARCHS, 'arm64', 'aarch64', 'amd64', '');
const supportedArb = fc.uniqueArray(archArb, { maxLength: 5 });
// A device arch is either a recorded value or null (no recorded arch).
const deviceArchArb = fc.option(archArb, { nil: null });

describe('archCompatibility twin', () => {
  // Feature: device-arch-compatibility, Property 1: Fail-closed on null device arch
  // Validates: Requirements 3.5, 5.1
  it('Property 1: a null device arch is never compatible', () => {
    fc.assert(
      fc.property(supportedArb, (supported) => {
        expect(isArchCompatible(null, supported)).toBe(false);
      }),
      RUNS
    );
  });

  // Feature: device-arch-compatibility, Property 2: Fail-closed on empty supported set
  // Validates: Requirements 5.1, 5.2
  it('Property 2: an empty supported set is never compatible', () => {
    fc.assert(
      fc.property(deviceArchArb, (deviceArch) => {
        expect(isArchCompatible(deviceArch, [])).toBe(false);
      }),
      RUNS
    );
  });

  // Feature: device-arch-compatibility, Property 3: Exact-name membership, no fallback
  // Validates: Requirements 5.1
  it('Property 3: compatible iff supported contains the arch by exact name', () => {
    fc.assert(
      fc.property(archArb, supportedArb, (deviceArch, supported) => {
        const expected = supported.includes(deviceArch);
        expect(isArchCompatible(deviceArch, supported)).toBe(expected);
      }),
      RUNS
    );
  });

  // Feature: device-arch-compatibility, Property 3: Exact-name membership, no fallback
  // Validates: Requirements 5.1
  it('Property 3b: no cross-arch coercion (arm64 does not satisfy arm64_jp6)', () => {
    // A device reporting a coarse "arm64"/"aarch64" is never satisfied by
    // a JetPack-specific supported set unless it matches by exact name.
    expect(isArchCompatible('arm64', ['arm64_jp6'])).toBe(false);
    expect(isArchCompatible('aarch64', ['arm64_jp5'])).toBe(false);
    expect(isArchCompatible('arm64_jp6', ['arm64'])).toBe(false);
    expect(isArchCompatible('arm64_jp6', ['arm64_jp6'])).toBe(true);
  });

  // Feature: device-arch-compatibility, Property 4: All-devices conjunction
  // Validates: Requirements 3.2, 5.4
  it('Property 4: compatible-with-all iff compatible with every device', () => {
    fc.assert(
      fc.property(
        supportedArb,
        fc.array(deviceArchArb, { maxLength: 6 }),
        (supported, deviceArchs) => {
          const expected = deviceArchs.every((a) =>
            isArchCompatible(a, supported)
          );
          expect(isCompatibleWithAllDevices(supported, deviceArchs)).toBe(
            expected
          );
        }
      ),
      RUNS
    );
  });

  // Feature: device-arch-compatibility, Property 4: All-devices conjunction
  // Validates: Requirements 3.2, 5.4
  it('Property 4b: an empty device list is compatible (no constraint)', () => {
    fc.assert(
      fc.property(supportedArb, (supported) => {
        expect(isCompatibleWithAllDevices(supported, [])).toBe(true);
      }),
      RUNS
    );
  });

  // Feature: device-arch-compatibility, Property 5: Twin equivalence with the backend gate
  // Validates: Requirements 5.1
  it('Property 5: incompatible (component,device) pairs match the backend gate', () => {
    const vllmNameArb = fc
      .string({ minLength: 1, maxLength: 6 })
      .map((s) => `model-vllm-${s}`);
    const deviceNameArb = fc.string({ minLength: 1, maxLength: 6 });
    fc.assert(
      fc.property(
        fc.dictionary(vllmNameArb, supportedArb, { maxKeys: 4 }),
        fc.dictionary(deviceNameArb, deviceArchArb, { maxKeys: 4 }),
        (supportedByComponent, deviceArchs) => {
          // Backend gate manifests: {component: {version, architectures}}.
          const manifests: Record<string, VllmComponentManifest> = {};
          for (const [name, supported] of Object.entries(supportedByComponent)) {
            manifests[name] = { version: null, architectures: supported };
          }
          const gateEntries = evaluateVllmArchGate(manifests, deviceArchs);
          const gatePairs = new Set(
            gateEntries.map((e) => `${e.component}\u0000${e.device}`)
          );

          // Client twin: the same (component, device) pairs marked
          // incompatible, restricted to client-classifiable components.
          const clientPairs = new Set<string>();
          for (const [name, supported] of Object.entries(supportedByComponent)) {
            expect(classifyGatedComponent(name)).toBe('vllm');
            const resolved = componentSupportedArchs(
              { component_name: name },
              { [name]: supported }
            );
            for (const [device, arch] of Object.entries(deviceArchs)) {
              if (!isArchCompatible(arch, resolved)) {
                clientPairs.add(`${name}\u0000${device}`);
              }
            }
          }
          expect([...clientPairs].sort()).toEqual([...gatePairs].sort());
        }
      ),
      RUNS
    );
  });

  // device-arch-compatibility Req 3.3: JetPack target inferred from the
  // component name so jp5 builds are hidden on a jp6 device.
  describe('inferComponentTargetArchs (name-based JetPack inference)', () => {
    it('infers the JetPack major from DDA name conventions', () => {
      expect(inferComponentTargetArchs('model-cookies-binary-jetson-xavier-jp5'))
        .toEqual(['arm64_jp5']);
      expect(inferComponentTargetArchs('model-cookies-binaryJP5-jetson-xavier-jp5'))
        .toEqual(['arm64_jp5']);
      expect(inferComponentTargetArchs('model-rf-detr-seg-nano-jetson-xavier-jp6'))
        .toEqual(['arm64_jp6']);
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64JP5'))
        .toEqual(['arm64_jp5']);
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64JP6'))
        .toEqual(['arm64_jp6']);
      // JetPack 4 is retired: its token still resolves to the retired id,
      // which no supported device records, so JP4-era components are
      // never offered to a supported device.
      expect(inferComponentTargetArchs('jp4mic730ai')).toEqual(['arm64_jp4']);
      expect(isArchCompatible('arm64_cpu', ['arm64_jp4'])).toBe(false);
      expect(inferComponentTargetArchs('model-cookies-binary-jetson-xavier'))
        .toEqual(['arm64_jp4']);
      // jetpack7-support Req 7.3: the JP7 token requires arm64_jp7.
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64JP7'))
        .toEqual(['arm64_jp7']);
      expect(inferComponentTargetArchs('model-x-jetson-thor-jp7'))
        .toEqual(['arm64_jp7']);
    });

    it('infers arm64_cpu for the generic arm64 CPU build names', () => {
      // The bare LocalServer name (and its legacy aarch64 alias) is the
      // generic arm64 CPU build, so it is never offered to a JetPack device.
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64'))
        .toEqual(['arm64_cpu']);
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.aarch64'))
        .toEqual(['arm64_cpu']);
      // Models published for the 'arm64-cpu' compile target.
      expect(inferComponentTargetArchs('model-cookies-binary-arm64-cpu'))
        .toEqual(['arm64_cpu']);
      const inferred = inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64');
      expect(isArchCompatible('arm64_cpu', inferred)).toBe(true);
      expect(isArchCompatible('arm64_jp6', inferred)).toBe(false);
    });
    it('returns [] for names with no JetPack or CPU token (kept, not hidden)', () => {
      expect(inferComponentTargetArchs('model-cookies-binary')).toEqual([]);
      expect(inferComponentTargetArchs('model-cookies-binary-x86-64-cpu'))
        .toEqual([]);
      expect(inferComponentTargetArchs('model-vllm-opt125m-smoke')).toEqual([]);
    });

    // arm64-nvidia-support Requirements 7.2, 7.3: the arm64 NVIDIA GPU
    // build for hosts without Jetson Linux.
    it('infers arm64_nvidia for the arm64 NVIDIA build names', () => {
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64Nvidia'))
        .toEqual(['arm64_nvidia']);
      // Models published for the 'arm64-cuda' and 'onnx-arm64-cuda' targets.
      expect(inferComponentTargetArchs('model-cookies-binary-arm64-cuda'))
        .toEqual(['arm64_nvidia']);
      expect(inferComponentTargetArchs('model-cookies-binary-onnx-arm64-cuda'))
        .toEqual(['arm64_nvidia']);
      // Matched case-insensitively, like every other name.
      expect(inferComponentTargetArchs('AWS.EDGEML.DDA.LOCALSERVER.ARM64NVIDIA'))
        .toEqual(['arm64_nvidia']);
      expect(inferComponentTargetArchs('model-x-ARM64-CUDA'))
        .toEqual(['arm64_nvidia']);
    });

    it('never reads the arm64 NVIDIA LocalServer as the CPU build, or the reverse', () => {
      // "…LocalServer.arm64Nvidia" starts with the bare CPU name.
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64Nvidia'))
        .not.toContain('arm64_cpu');
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64'))
        .toEqual(['arm64_cpu']);
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.aarch64'))
        .toEqual(['arm64_cpu']);
      expect(inferComponentTargetArchs('model-x-arm64-cpu')).toEqual(['arm64_cpu']);
    });

    it('reads the arm64 NVIDIA tokens only where the naming puts them', () => {
      // The x86 GPU build and its models carry no token this module reads,
      // as before: they are left to the coarse arm64/amd64 filter.
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.amd64Nvidia'))
        .toEqual([]);
      expect(inferComponentTargetArchs('model-cookies-binary-x86-64-cuda'))
        .toEqual([]);
      // The target suffix is the END of a published component's name: a
      // model whose own name holds the words is judged by its real suffix.
      expect(inferComponentTargetArchs('model-arm64-cuda-x86-64-cpu')).toEqual([]);
      expect(inferComponentTargetArchs('model-arm64-cuda-jetson-xavier-jp6'))
        .toEqual(['arm64_jp6']);
      // The LocalServer name is matched whole, like the CPU names.
      expect(inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64NvidiaTest'))
        .toEqual([]);
      expect(inferComponentTargetArchs('com.example.arm64Nvidia')).toEqual([]);
    });

    it('a jp5 build is incompatible with a jp6 device by exact name', () => {
      const inferred = inferComponentTargetArchs('model-x-jp5');
      expect(isArchCompatible('arm64_jp6', inferred)).toBe(false);
      expect(isArchCompatible('arm64_jp5', inferred)).toBe(true);
    });

    it('a jp7 build only matches a jp7 device by exact name (Req 7.3)', () => {
      const inferred = inferComponentTargetArchs(
        'aws.edgeml.dda.LocalServer.arm64JP7'
      );
      expect(isArchCompatible('arm64_jp7', inferred)).toBe(true);
      expect(isArchCompatible('arm64_jp5', inferred)).toBe(false);
      expect(isArchCompatible('arm64_jp6', inferred)).toBe(false);
      // And jp5/jp6 builds are incompatible with a jp7 device.
      expect(
        isArchCompatible('arm64_jp7', inferComponentTargetArchs('model-x-jp6'))
      ).toBe(false);
    });

    it('only ever returns fixed-set values or the retired arm64_jp4 id', () => {
      // arm64_jp4 is no longer in the fixed set, but a JP4 token still
      // resolves to it so JP4-era components match no supported device.
      const inferable = [...FIXED_ARCHS, 'arm64_jp4'];
      const majorArb = fc.constantFrom('4', '5', '6', '7');
      const prefixArb = fc.constantFrom('jp', 'JP', 'jetpack', 'JetPack');
      fc.assert(
        fc.property(
          fc.string({ maxLength: 8 }),
          prefixArb,
          majorArb,
          fc.string({ maxLength: 8 }),
          (pre, kw, major, post) => {
            const archs = inferComponentTargetArchs(`${pre}${kw}${major}${post}`);
            for (const a of archs) {
              expect(inferable).toContain(a);
            }
          }
        ),
        RUNS
      );
    });
  });

  // arm64-nvidia-support Property 4, the frontend half (Requirements 7.2,
  // 7.3, 7.4). No backend gate checks the architecture of a LocalServer or
  // of an ordinary model component: the deployment screen matches them to
  // a device by the architecture their name stands for, with
  // isInferredArchCompatibleWithAllDevices. For a recorded device that is
  // exact-name matching. A device with no recorded architecture is not
  // judged, as before, except by a component for arm64_nvidia, which is
  // incompatible with it.
  describe('name-inferred components (arm64-nvidia-support Property 4)', () => {
    const ARM64_NVIDIA = 'arm64_nvidia';

    // Every LocalServer variant the Portal builds or shares, with the
    // Target_Architecture its name stands for. null: the name carries no
    // token this module reads (the x86 builds), so the component is not
    // judged by name, as before.
    const LOCAL_SERVER_VARIANTS: ReadonlyArray<readonly [string, string | null]> = [
      ['aws.edgeml.dda.LocalServer.arm64', 'arm64_cpu'],
      ['aws.edgeml.dda.LocalServer.aarch64', 'arm64_cpu'],
      ['aws.edgeml.dda.LocalServer.arm64JP5', 'arm64_jp5'],
      ['aws.edgeml.dda.LocalServer.arm64JP6', 'arm64_jp6'],
      ['aws.edgeml.dda.LocalServer.arm64JP7', 'arm64_jp7'],
      ['aws.edgeml.dda.LocalServer.arm64Nvidia', ARM64_NVIDIA],
      ['aws.edgeml.dda.LocalServer.amd64', null],
      ['aws.edgeml.dda.LocalServer.amd64Nvidia', null],
    ];
    const variantArb = fc.constantFrom(...LOCAL_SERVER_VARIANTS);

    /**
     * The rule the deployment screen applied to name-inferred components
     * before arm64_nvidia existed, written out independently of the
     * module: only devices with a recorded architecture are judged.
     */
    function previousRule(inferred: string[], deviceArchs: (string | null)[]): boolean {
      const recorded = deviceArchs.filter((a): a is string => a !== null);
      return recorded.every((a) => inferred.includes(a));
    }

    it('each LocalServer name stands for exactly its own architecture', () => {
      for (const [name, arch] of LOCAL_SERVER_VARIANTS) {
        expect(inferComponentTargetArchs(name)).toEqual(arch === null ? [] : [arch]);
      }
    });

    // Validates: Requirements 7.2, 7.3, 7.4
    it('Property 4: a LocalServer variant is compatible with a recorded device only when the device records that variant', () => {
      fc.assert(
        fc.property(variantArb, deviceArchArb, ([name, arch], deviceArch) => {
          const inferred = inferComponentTargetArchs(name);
          const compatible = isInferredArchCompatibleWithAllDevices(inferred, [deviceArch]);
          if (arch === null) {
            // No token in the name: not judged by name.
            expect(compatible).toBe(true);
          } else if (deviceArch === null) {
            // No recorded architecture: not judged, except by the arm64
            // NVIDIA LocalServer, which is incompatible (Req 7.4).
            expect(compatible).toBe(arch !== ARM64_NVIDIA);
          } else {
            // Exact name, no fallback between architectures.
            expect(compatible).toBe(deviceArch === arch);
          }
        }),
        RUNS
      );
    });

    // Validates: Requirements 7.2, 7.4
    it('the arm64 NVIDIA LocalServer is compatible with arm64_nvidia devices and nothing else', () => {
      const inferred = inferComponentTargetArchs('aws.edgeml.dda.LocalServer.arm64Nvidia');
      expect(isInferredArchCompatibleWithAllDevices(inferred, [ARM64_NVIDIA])).toBe(true);
      for (const other of [...FIXED_ARCHS, 'arm64', 'aarch64', 'amd64', '']) {
        if (other !== ARM64_NVIDIA) {
          expect(isInferredArchCompatibleWithAllDevices(inferred, [other])).toBe(false);
          // One device of another architecture among arm64_nvidia devices
          // is enough to hide it.
          expect(
            isInferredArchCompatibleWithAllDevices(inferred, [ARM64_NVIDIA, other])
          ).toBe(false);
        }
      }
      // No recorded architecture: incompatible (Req 7.4), alone and beside
      // an arm64_nvidia device.
      expect(isInferredArchCompatibleWithAllDevices(inferred, [null])).toBe(false);
      expect(isInferredArchCompatibleWithAllDevices(inferred, [ARM64_NVIDIA, null])).toBe(false);
    });

    // Validates: Requirements 7.3
    it('every other LocalServer variant with an architecture in its name is incompatible with an arm64_nvidia device', () => {
      for (const [name, arch] of LOCAL_SERVER_VARIANTS) {
        if (arch === null || arch === ARM64_NVIDIA) continue;
        const inferred = inferComponentTargetArchs(name);
        expect(isInferredArchCompatibleWithAllDevices(inferred, [ARM64_NVIDIA])).toBe(false);
        // Unchanged: its own device, and a device with none recorded.
        expect(isInferredArchCompatibleWithAllDevices(inferred, [arch])).toBe(true);
        expect(isInferredArchCompatibleWithAllDevices(inferred, [null])).toBe(true);
      }
    });

    // Validates: Requirements 7.2, 7.4
    it('a model published for arm64-cuda or onnx-arm64-cuda is matched like the arm64 NVIDIA LocalServer', () => {
      // A sanitized model name with the target suffix appended last, as
      // greengrass_publish.py composes it. The alphabet has no 'j' and no
      // 'p', so the name holds no JetPack token of its own.
      const safeNameArb = fc.stringMatching(/^[a-ik-oq-z0-9]{1,12}$/);
      const targetSuffixArb = fc.constantFrom('arm64-cuda', 'onnx-arm64-cuda');
      fc.assert(
        fc.property(safeNameArb, targetSuffixArb, deviceArchArb, (safe, suffix, deviceArch) => {
          const inferred = inferComponentTargetArchs(`model-${safe}-${suffix}`);
          expect(inferred).toEqual([ARM64_NVIDIA]);
          expect(isInferredArchCompatibleWithAllDevices(inferred, [deviceArch])).toBe(
            deviceArch === ARM64_NVIDIA
          );
        }),
        RUNS
      );
    });

    // Validates: Requirements 7.3, 7.4
    it('for every other inferred architecture the verdict is the one of before; a set with arm64_nvidia also fails closed on a device with none recorded', () => {
      const inferableArb = fc.constantFrom(...FIXED_ARCHS, 'arm64_jp4');
      fc.assert(
        fc.property(
          fc.uniqueArray(inferableArb, { maxLength: 4 }),
          fc.array(deviceArchArb, { maxLength: 6 }),
          (inferred, deviceArchs) => {
            const verdict = isInferredArchCompatibleWithAllDevices(inferred, deviceArchs);
            if (inferred.length === 0) {
              // Nothing inferred: not judged by name, whatever the devices.
              expect(verdict).toBe(true);
            } else if (!inferred.includes(ARM64_NVIDIA)) {
              expect(verdict).toBe(previousRule(inferred, deviceArchs));
            } else {
              expect(verdict).toBe(
                deviceArchs.every((a) => a !== null && inferred.includes(a))
              );
            }
          }
        ),
        { numRuns: 300 }
      );
    });

    it('an empty device list is compatible (no constraint)', () => {
      for (const [name] of LOCAL_SERVER_VARIANTS) {
        expect(
          isInferredArchCompatibleWithAllDevices(inferComponentTargetArchs(name), [])
        ).toBe(true);
      }
    });
  });

  // Suffixed Per_JetPack_Component keying
  // (vllm-multi-arch-publish-conflict design step 13, task 8.2).
  // A published vLLM record now contributes one `vllmArchs` entry per
  // packaged target, keyed by the SUFFIXED per-JetPack name with a
  // disjoint single-arch set each. The exact-name membership and
  // fail-closed rules above apply to those keys unchanged.
  // Validates: Requirements 2.13, 2.14, 3.4, 3.5, 3.6, 3.7, 3.9
  describe('suffixed per-JetPack vllmArchs keys', () => {
    const SUFFIXES = Object.keys(VLLM_TARGET_SUFFIX_TO_ARCH);
    const baseNameArb = fc
      .string({ minLength: 1, maxLength: 8 })
      .map((s) => `model-vllm-${s.replace(/[^a-zA-Z0-9._-]/g, 'x')}`)
      // A generated base name must not itself end in a target suffix,
      // or the suffixed keys built from it would nest suffixes.
      .filter((n) => SUFFIXES.every((suf) => !n.endsWith(`-${suf}`)));
    // Non-empty subset of the closed per-JetPack suffix vocabulary.
    const suffixSubsetArb = fc.uniqueArray(fc.constantFrom(...SUFFIXES), {
      minLength: 1,
      maxLength: SUFFIXES.length,
    });

    it('each suffixed key resolves to its own disjoint single-arch set', () => {
      fc.assert(
        fc.property(baseNameArb, suffixSubsetArb, (baseName, suffixes) => {
          // The record's published_component write-back: a components
          // list with one per-JetPack entry per packaged target, plus
          // the record-wide union retained for legacy readers.
          const publishedComponent = {
            supported_architectures: suffixes.map(
              (s) => VLLM_TARGET_SUFFIX_TO_ARCH[s]
            ),
            components: suffixes.map((s) => ({
              component_name: `${baseName}-${s}`,
              supported_architectures: [VLLM_TARGET_SUFFIX_TO_ARCH[s]],
            })),
          };
          // vllmArchs as CreateDeployment.tsx builds it: keyed by the
          // exact suffixed name, resolved via vllmArchsForComponent.
          const vllmArchs: Record<string, string[]> = {};
          for (const s of suffixes) {
            const name = `${baseName}-${s}`;
            vllmArchs[name] = vllmArchsForComponent(name, publishedComponent);
          }

          for (const s of suffixes) {
            const name = `${baseName}-${s}`;
            const ownArch = VLLM_TARGET_SUFFIX_TO_ARCH[s];
            // Suffixed names are still classified/resolved as vLLM.
            expect(classifyGatedComponent(name)).toBe('vllm');
            const resolved = componentSupportedArchs(
              { component_name: name },
              vllmArchs
            );
            // Disjoint single-arch set: exactly the component's own arch.
            expect(resolved).toEqual([ownArch]);
            // Compatible with its own arch and no other fixed-set arch.
            expect(isArchCompatible(ownArch, resolved)).toBe(true);
            for (const other of FIXED_ARCHS) {
              if (other !== ownArch) {
                expect(isArchCompatible(other, resolved)).toBe(false);
              }
            }
            // Fail-closed rules apply to suffixed keys unchanged.
            expect(isArchCompatible(null, resolved)).toBe(false);
          }
        }),
        RUNS
      );
    });

    it('a suffixed key absent from vllmArchs fails closed (empty set)', () => {
      fc.assert(
        fc.property(
          baseNameArb,
          fc.constantFrom(...SUFFIXES),
          (baseName, suffix) => {
            const name = `${baseName}-${suffix}`;
            // Still-resolving / unresolvable record: no entry under the
            // exact suffixed key — no fallback to any other key.
            const resolved = componentSupportedArchs(
              { component_name: name },
              {}
            );
            expect(resolved).toEqual([]);
            expect(
              isArchCompatible(VLLM_TARGET_SUFFIX_TO_ARCH[suffix], resolved)
            ).toBe(false);
          }
        ),
        RUNS
      );
    });

    it('the arm64-cuda component is offered to an arm64_nvidia device only, by its components entry or by its suffix', () => {
      const base = 'model-vllm-qwen3-vl-8b-instruct';
      const cuda = `${base}-arm64-cuda`;
      const jp7 = `${base}-jetson-xavier-jp7`;
      expect(VLLM_TARGET_SUFFIX_TO_ARCH['arm64-cuda']).toBe('arm64_nvidia');
      const recordWide = { supported_architectures: ['arm64_jp7', 'arm64_nvidia'] };
      const withComponents = {
        ...recordWide,
        components: [
          { component_name: jp7, supported_architectures: ['arm64_jp7'] },
          { component_name: cuda, supported_architectures: ['arm64_nvidia'] },
        ],
      };
      // Rule 1 (the publish write-back) and rule 2 (the suffix) agree.
      for (const published of [withComponents, recordWide]) {
        const vllmArchs: Record<string, string[]> = {
          [cuda]: vllmArchsForComponent(cuda, published),
          [jp7]: vllmArchsForComponent(jp7, published),
        };
        const cudaArchs = componentSupportedArchs({ component_name: cuda }, vllmArchs);
        const jp7Archs = componentSupportedArchs({ component_name: jp7 }, vllmArchs);
        expect(cudaArchs).toEqual(['arm64_nvidia']);
        expect(jp7Archs).toEqual(['arm64_jp7']);
        expect(isArchCompatible('arm64_nvidia', cudaArchs)).toBe(true);
        expect(isArchCompatible('arm64_nvidia', jp7Archs)).toBe(false);
        expect(isArchCompatible('arm64_jp7', jp7Archs)).toBe(true);
        expect(isArchCompatible('arm64_jp7', cudaArchs)).toBe(false);
        // A gated component fails closed on a device with none recorded.
        expect(isArchCompatible(null, cudaArchs)).toBe(false);
      }
      // A record that was not packaged for arm64-cuda: the suffixed name
      // resolves to the empty set and no device takes it.
      expect(
        vllmArchsForComponent(cuda, { supported_architectures: ['arm64_jp7'] })
      ).toEqual([]);
    });

    it('JP7 component is offered and JP6 rejected for an arm64_jp7 device', () => {
      const base = 'model-vllm-qwen3-vl-8b-instruct';
      const publishedComponent = {
        supported_architectures: ['arm64_jp6', 'arm64_jp7'],
        components: [
          {
            component_name: `${base}-jetson-xavier-jp6`,
            supported_architectures: ['arm64_jp6'],
          },
          {
            component_name: `${base}-jetson-xavier-jp7`,
            supported_architectures: ['arm64_jp7'],
          },
        ],
      };
      const vllmArchs: Record<string, string[]> = {
        [`${base}-jetson-xavier-jp6`]: vllmArchsForComponent(
          `${base}-jetson-xavier-jp6`,
          publishedComponent
        ),
        [`${base}-jetson-xavier-jp7`]: vllmArchsForComponent(
          `${base}-jetson-xavier-jp7`,
          publishedComponent
        ),
      };
      const jp7 = componentSupportedArchs(
        { component_name: `${base}-jetson-xavier-jp7` },
        vllmArchs
      );
      const jp6 = componentSupportedArchs(
        { component_name: `${base}-jetson-xavier-jp6` },
        vllmArchs
      );
      expect(isArchCompatible('arm64_jp7', jp7)).toBe(true);
      expect(isArchCompatible('arm64_jp7', jp6)).toBe(false);
      expect(isArchCompatible('arm64_jp6', jp6)).toBe(true);
      expect(isArchCompatible('arm64_jp6', jp7)).toBe(false);
    });
  });

  // Feature: device-arch-compatibility, Property 6: Non-gated exemption
  // Validates: Requirements 3.6, 5.3
  it('Property 6: non-gated components are never classified as gated', () => {
    // Names that are neither model-vllm-* nor dda.plugin.*.
    const nonGatedArb = fc
      .string({ maxLength: 12 })
      .filter(
        (s) => !s.startsWith('model-vllm-') && !s.startsWith('dda.plugin.')
      );
    fc.assert(
      fc.property(nonGatedArb, (name) => {
        expect(classifyGatedComponent(name)).toBeNull();
      }),
      RUNS
    );
  });
});
