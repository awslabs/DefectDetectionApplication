/**
 * Component tests for the Create/Revise Deployment screen's
 * Target_Architecture gated-component filtering
 * (device-arch-compatibility task 4.4, Requirements 3.3-3.6, 4.1-4.3).
 *
 * Covers:
 * - an incompatible gated component is excluded from the addable options
 *   and listed in the "Incompatible with the selected device(s)" section
 *   with an explainable reason (Req 3.3, 3.4);
 * - a selected device with no recorded architecture surfaces the warning
 *   alert and hides gated components, failing closed (Req 3.5);
 * - a non-gated component is never hidden by the architecture gate
 *   (Req 3.6);
 * - no device selected / a thing-group target applies no gated filtering
 *   (Req 3.7, 5.4);
 * - revise mode surfaces a now-incompatible pre-loaded component without
 *   dropping it from the selected set (Req 4.1-4.3);
 * - a record published as per-JetPack suffixed vLLM components
 *   (published_component.components) offers only the twin matching the
 *   device's architecture (vllm-multi-arch-publish-conflict Req 2.13,
 *   2.14);
 * - the arm64 NVIDIA LocalServer and the models published for it are
 *   offered for a device recorded as arm64_nvidia only, and hidden with
 *   the reason for every other device, one with no recorded architecture
 *   included (arm64-nvidia-support Req 7.2-7.4).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';

import CreateDeployment from './CreateDeployment';

const escapeRegExp = (value: string) => value.replace(/[\\^$.*+?()[\]{}|]/g, '\\$&');

const { apiMocks, routerState } = vi.hoisted(() => ({
  apiMocks: {
    listUseCases: vi.fn(),
    listComponents: vi.fn(),
    listDevices: vi.fn(),
    getTargetDeployment: vi.fn(),
    getModel: vi.fn(),
  },
  routerState: { search: '' },
}));

vi.mock('../services/api', () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  const apiService = new Proxy(apiMocks as Record<string, unknown>, {
    get(target, prop: string) {
      if (prop in target) return target[prop];
      // Any other API call the page happens to make resolves to an empty
      // object so effects settle without error.
      return (..._args: unknown[]) => Promise.resolve({});
    },
  });
  return { apiService, ApiError };
});

vi.mock('../contexts/UsecaseContext', () => ({
  useUsecase: () => ({
    selectedUsecaseId: 'uc-1',
    setSelectedUsecaseId: vi.fn(),
  }),
}));

vi.mock('react-router-dom', () => ({
  useNavigate: () => vi.fn(),
  useSearchParams: () => [new URLSearchParams(routerState.search), vi.fn()],
}));

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

// One non-gated component (arch-agnostic), one vLLM gated component whose
// backing record supports only arm64_jp6, and one plugin gated component
// supporting only arm64_jp5.
const PRIVATE_COMPONENTS = [
  {
    arn: 'arn:infra',
    component_name: 'com.dda.infra',
    latest_version: { componentVersion: '1.0.0' },
    description: 'Infra',
    platforms: [],
  },
  {
    arn: 'arn:vllm',
    component_name: 'model-vllm-llama',
    model_name: 'Llama Model',
    training_job_id: 'tj-1',
    latest_version: { componentVersion: '1.0.0' },
    platforms: [],
  },
  {
    arn: 'arn:plugin',
    component_name: 'dda.plugin.edgefilter',
    is_plugin_component: true,
    lifecycle_state: 'prod',
    supported_architectures: ['arm64_jp5'],
    latest_version: { componentVersion: '2.0.0' },
    platforms: [],
  },
];

function device(overrides: Record<string, unknown> = {}) {
  return {
    device_id: 'jp5-device',
    platform: 'linux',
    architecture: 'aarch64',
    target_architecture: 'arm64_jp5',
    status: 'HEALTHY',
    installed_components: [],
    ...overrides,
  };
}

beforeEach(() => {
  routerState.search = '';
  apiMocks.listUseCases.mockResolvedValue({
    usecases: [{ usecase_id: 'uc-1', name: 'UC1' }],
    count: 1,
  });
  apiMocks.listComponents.mockImplementation(
    (params: { scope?: string }) =>
      Promise.resolve({
        components: params.scope === 'PUBLIC' ? [] : PRIVATE_COMPONENTS,
      })
  );
  apiMocks.listDevices.mockResolvedValue({ devices: [device()], count: 1 });
  apiMocks.getTargetDeployment.mockResolvedValue({ existing_deployment: null });
  // The backing vLLM record supports only arm64_jp6.
  apiMocks.getModel.mockResolvedValue({
    model: { published_component: { supported_architectures: ['arm64_jp6'] } },
  });
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('CreateDeployment — gated-component architecture filter', () => {
  it('excludes an incompatible gated component and lists it with a reason (Req 3.3, 3.4)', async () => {
    // Select the jp5 device via the URL revise path.
    routerState.search = 'target_device=jp5-device';
    render(<CreateDeployment />);

    // Once the vLLM supported set resolves, the model-vllm component
    // (supports only arm64_jp6) is excluded from the options and moved to
    // the incompatible grouping with an explainable reason.
    await waitFor(() => {
      expect(
        screen.getByText(/Incompatible with the selected device\(s\) \(1\)/)
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText(/model-vllm-llama is not supported by/)
    ).toBeInTheDocument();
    // Portal Components retains only the non-gated component (the vLLM one
    // is filtered out); the recommended tab no longer offers the model.
    expect(screen.getByText('Portal Components (1)')).toBeInTheDocument();
    expect(screen.queryByText('Llama Model')).toBeNull();
    // The compatible plugin (supports arm64_jp5) stays in its tab.
    expect(screen.getByText('Node Plugins (1)')).toBeInTheDocument();
  });

  it('warns and hides gated components for a device with no recorded architecture (Req 3.5)', async () => {
    apiMocks.listDevices.mockResolvedValue({
      devices: [device({ target_architecture: null })],
      count: 1,
    });
    routerState.search = 'target_device=jp5-device';
    render(<CreateDeployment />);

    await waitFor(() => {
      expect(
        screen.getByText('Selected device(s) have no recorded architecture')
      ).toBeInTheDocument();
    });
    // The device is named and the gated plugin is hidden (fails closed).
    expect(
      screen.getByText(
        (_c, node) => node?.tagName === 'LI' && node.textContent === 'jp5-device'
      )
    ).toBeInTheDocument();
    expect(screen.getByText('Node Plugins (0)')).toBeInTheDocument();
    expect(
      screen.getByText(/dda\.plugin\.edgefilter is not supported by/)
    ).toBeInTheDocument();
  });

  it('never hides a non-gated component by the architecture gate (Req 3.6)', async () => {
    routerState.search = 'target_device=jp5-device';
    render(<CreateDeployment />);

    // The non-gated com.dda.infra stays available regardless of the gate;
    // only the gated vLLM component is removed once resolution settles.
    await waitFor(() => {
      expect(screen.getByText('Portal Components (1)')).toBeInTheDocument();
    });
    // com.dda.infra is not in the incompatible grouping.
    expect(screen.queryByText(/com\.dda\.infra is not supported/)).toBeNull();
  });

  it('applies no gated filtering for a thing-group target (Req 3.7)', async () => {
    routerState.search = 'target_thing_group=line-a';
    render(<CreateDeployment />);

    // Wait for the catalog to load (plugins tab reflects the full set).
    await waitFor(() => {
      expect(screen.getByText('Node Plugins (1)')).toBeInTheDocument();
    });
    // No device architecture is resolvable for a group, so nothing is
    // hidden and no incompatible grouping is shown.
    expect(
      screen.queryByText(/Incompatible with the selected device/)
    ).toBeNull();
    expect(
      screen.queryByText('Selected device(s) have no recorded architecture')
    ).toBeNull();
  });

  it('applies no gated filtering when no device is selected (Req 5.4)', async () => {
    routerState.search = '';
    render(<CreateDeployment />);

    await waitFor(() => {
      expect(screen.getByText('Node Plugins (1)')).toBeInTheDocument();
    });
    expect(
      screen.queryByText(/Incompatible with the selected device/)
    ).toBeNull();
  });

  it('hides a regular jp5 model component on a jp6 device by name inference (Req 3.3)', async () => {
    // A non-gated model component whose JetPack target is encoded in its
    // name; the backend does not arch-gate it, so only name inference
    // catches the jp5-vs-jp6 mismatch.
    apiMocks.listComponents.mockImplementation((params: { scope?: string }) =>
      Promise.resolve({
        components:
          params.scope === 'PUBLIC'
            ? []
            : [
                {
                  arn: 'arn:model-jp5',
                  component_name: 'model-cookies-binary-jetson-xavier-jp5',
                  model_name: 'cookies-binary',
                  latest_version: { componentVersion: '8.0.0' },
                  platforms: [],
                },
                {
                  arn: 'arn:model-jp6',
                  component_name: 'model-cookies-binary-jetson-xavier-jp6',
                  model_name: 'cookies-binary',
                  latest_version: { componentVersion: '9.0.0' },
                  platforms: [],
                },
              ],
      })
    );
    // jp6 device
    apiMocks.listDevices.mockResolvedValue({
      devices: [device({ target_architecture: 'arm64_jp6' })],
      count: 1,
    });
    routerState.search = 'target_device=jp5-device';
    render(<CreateDeployment />);

    // The jp5 build is excluded and explained; the jp6 build stays offered.
    await waitFor(() => {
      expect(
        screen.getByText(
          /model-cookies-binary-jetson-xavier-jp5 is not supported by/
        )
      ).toBeInTheDocument();
    });
    // Portal Components retains only the jp6 build.
    expect(screen.getByText('Portal Components (1)')).toBeInTheDocument();
    expect(
      screen.queryByText(/model-cookies-binary-jetson-xavier-jp6 is not supported/)
    ).toBeNull();
  });

  // onnx-jetson-publish-packaging task 5.3 (Property 7, Requirement 2.12):
  // a per-JetPack compiled-ONNX model component is offered for a device of
  // exactly its architecture and filtered/labeled incompatible for a device
  // of any other RECORDED architecture. A device with no recorded
  // architecture gets the warning + fail-open contract instead (see the
  // third case below).
  describe('per-JetPack ONNX model components (onnx-jetson-publish-packaging Req 2.12)', () => {
    const ONNX_JP7_COMPONENTS = [
      {
        arn: 'arn:model-onnx-jp7',
        component_name: 'model-x-onnx-jetson-xavier-jp7',
        model_name: 'x',
        latest_version: { componentVersion: '1.0.0' },
        platforms: [],
      },
    ];

    beforeEach(() => {
      apiMocks.listComponents.mockImplementation(
        (params: { scope?: string }) =>
          Promise.resolve({
            components: params.scope === 'PUBLIC' ? [] : ONNX_JP7_COMPONENTS,
          })
      );
      routerState.search = 'target_device=jp5-device';
    });

    it('offers a jp7 ONNX component for an arm64_jp7 thing', async () => {
      apiMocks.listDevices.mockResolvedValue({
        devices: [device({ target_architecture: 'arm64_jp7' })],
        count: 1,
      });
      render(<CreateDeployment />);

      // The component stays offered in Portal Components; nothing is
      // filtered and no incompatible grouping appears.
      await waitFor(() => {
        expect(screen.getByText('Portal Components (1)')).toBeInTheDocument();
      });
      expect(
        screen.queryByText(/model-x-onnx-jetson-xavier-jp7 is not supported/)
      ).toBeNull();
      expect(
        screen.queryByText(/Incompatible with the selected device/)
      ).toBeNull();
    });

    it('filters and labels a jp7 ONNX component incompatible for an arm64_jp6 thing', async () => {
      apiMocks.listDevices.mockResolvedValue({
        devices: [device({ target_architecture: 'arm64_jp6' })],
        count: 1,
      });
      render(<CreateDeployment />);

      // The jp7 build is excluded from the offer and explained.
      await waitFor(() => {
        expect(
          screen.getByText(/model-x-onnx-jetson-xavier-jp7 is not supported by/)
        ).toBeInTheDocument();
      });
      expect(screen.getByText('Portal Components (0)')).toBeInTheDocument();
    });

    it('shows the no-recorded-architecture warning and keeps the jp7 ONNX component offered (fail-open, Req 2.12 scope)', async () => {
      // Requirement 2.12 scopes incompatibility labeling to devices with a
      // RECORDED architecture. For a device with no recorded architecture,
      // name-inferred (non-gated) components — the ONNX per-JetPack builds
      // exactly like the Neo jp5/jp6 builds — deliberately fail OPEN: the
      // arch gate cannot judge them, so the dedicated "Selected device(s)
      // have no recorded architecture" warning is the user-facing guard
      // (matching the archIncompatReason comment in CreateDeployment.tsx).
      // This is pre-existing behavior shared by ALL name-inferred
      // components; only gated components (plugins/vLLM) fail closed here.
      apiMocks.listDevices.mockResolvedValue({
        devices: [device({ target_architecture: null })],
        count: 1,
      });
      render(<CreateDeployment />);

      // The no-arch warning shows...
      await waitFor(() => {
        expect(
          screen.getByText('Selected device(s) have no recorded architecture')
        ).toBeInTheDocument();
      });
      // ...and the ONNX component remains offered, not labeled incompatible.
      expect(screen.getByText('Portal Components (1)')).toBeInTheDocument();
      expect(
        screen.queryByText(/model-x-onnx-jetson-xavier-jp7 is not supported/)
      ).toBeNull();
    });
  });

  it('surfaces a now-incompatible pre-loaded component in revise mode without dropping it (Req 4.1-4.3)', async () => {
    // Revise an existing deployment on the jp5 device whose components
    // include the vLLM component that now supports only arm64_jp6.
    apiMocks.getTargetDeployment.mockResolvedValue({
      existing_deployment: {
        deployment_id: 'dep-1',
        deployment_name: 'Existing',
        target_arn: 'arn:aws:iot:::thing/jp5-device',
        deployment_status: 'ACTIVE',
        revision_id: 'r1',
        creation_timestamp: '2024-01-01T00:00:00Z',
        components: [
          { component_name: 'model-vllm-llama', component_version: '1.0.0' },
        ],
      },
    });
    routerState.search = 'target_device=jp5-device';
    render(<CreateDeployment />);

    // The pre-loaded component is kept in the selected set (revise banner
    // shows) and flagged as incompatible with a reason — not removed. The
    // reason appears both in the in-table warning indicator (revise
    // surfacing) and in the incompatible grouping.
    await waitFor(() => {
      expect(
        screen.getAllByText(/model-vllm-llama is not supported by/).length
      ).toBeGreaterThan(0);
    });
    // The component row (technical name) is still present in the selected
    // components table, i.e. it was not dropped.
    const technicalNameCells = screen.getAllByText('model-vllm-llama');
    expect(technicalNameCells.length).toBeGreaterThan(0);
    // A Remove action is available — the user retains control.
    expect(screen.getAllByText('Remove').length).toBeGreaterThan(0);
  });

  it('offers the suffixed JP7 per-JetPack vLLM component and filters out the JP6 twin on an arm64_jp7 device (Req 2.13, 2.14)', async () => {
    // vllm-multi-arch-publish-conflict: one publish now registers ONE
    // Per_JetPack_Component per packaged target and writes back a
    // `published_component.components` list alongside the record-wide
    // union. The deploy screen must resolve each suffixed component to
    // its OWN architecture via vllmArchsForComponent — not the
    // record-wide union that previously hid nothing (or everything).
    apiMocks.listComponents.mockImplementation((params: { scope?: string }) =>
      Promise.resolve({
        components:
          params.scope === 'PUBLIC'
            ? []
            : [
                {
                  arn: 'arn:vllm-jp6',
                  component_name: 'model-vllm-llama-jetson-xavier-jp6',
                  model_name: 'Llama Model JP6',
                  training_job_id: 'tj-1',
                  latest_version: { componentVersion: '2.0.0' },
                  platforms: [],
                },
                {
                  arn: 'arn:vllm-jp7',
                  component_name: 'model-vllm-llama-jetson-xavier-jp7',
                  model_name: 'Llama Model JP7',
                  training_job_id: 'tj-1',
                  latest_version: { componentVersion: '2.0.0' },
                  platforms: [],
                },
              ],
      })
    );
    // The backing record's publish write-back: the record-wide
    // supported_architectures union kept for legacy readers, plus one
    // `components` entry per Per_JetPack_Component (design step 7).
    apiMocks.getModel.mockResolvedValue({
      model: {
        published_component: {
          component_name: 'model-vllm-llama',
          component_version: '2.0.0',
          supported_architectures: ['arm64_jp6', 'arm64_jp7'],
          components: [
            {
              component_name: 'model-vllm-llama-jetson-xavier-jp6',
              component_version: '2.0.0',
              target: 'jetson-xavier-jp6',
              architecture: 'arm64_jp6',
              supported_architectures: ['arm64_jp6'],
              component_arn:
                'arn:aws:greengrass:us-east-1:123456789012:components:model-vllm-llama-jetson-xavier-jp6:versions:2.0.0',
            },
            {
              component_name: 'model-vllm-llama-jetson-xavier-jp7',
              component_version: '2.0.0',
              target: 'jetson-xavier-jp7',
              architecture: 'arm64_jp7',
              supported_architectures: ['arm64_jp7'],
              component_arn:
                'arn:aws:greengrass:us-east-1:123456789012:components:model-vllm-llama-jetson-xavier-jp7:versions:2.0.0',
            },
          ],
        },
      },
    });
    // An arm64_jp7 device (e.g. jetson-thor1).
    apiMocks.listDevices.mockResolvedValue({
      devices: [
        device({ device_id: 'jp7-device', target_architecture: 'arm64_jp7' }),
      ],
      count: 1,
    });
    routerState.search = 'target_device=jp7-device';
    render(<CreateDeployment />);

    // The JP6 twin resolves to its own ['arm64_jp6'] (rule 1: matching
    // components[] entry) and is filtered out with a reason.
    await waitFor(() => {
      expect(
        screen.getByText(
          /model-vllm-llama-jetson-xavier-jp6 is not supported by/
        )
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText(/Incompatible with the selected device\(s\) \(1\)/)
    ).toBeInTheDocument();
    // The JP7 twin resolves to ['arm64_jp7'] and stays offered — it is
    // NOT in the incompatible grouping and its model remains available.
    expect(
      screen.queryByText(/model-vllm-llama-jetson-xavier-jp7 is not supported/)
    ).toBeNull();
    expect(screen.getByText('Portal Components (1)')).toBeInTheDocument();
    expect(screen.getAllByText('Llama Model JP7').length).toBeGreaterThan(0);
    expect(screen.queryByText('Llama Model JP6')).toBeNull();
  });

  // arm64-nvidia-support Requirements 7.2 to 7.4 (Property 4, the frontend
  // half): the arm64 NVIDIA LocalServer and the model components published
  // for it (`-arm64-cuda`, `-onnx-arm64-cuda`) are offered for a device
  // recorded as arm64_nvidia and for no other device. No backend gate checks
  // these components, so the deployment screen is where they are matched.
  // A device with no recorded architecture hides them too (Req 7.4), which
  // is the one case where a name-inferred component fails closed.
  describe('arm64 NVIDIA components (arm64-nvidia-support Req 7.2-7.4)', () => {
    const LOCAL_SERVER_NVIDIA = 'aws.edgeml.dda.LocalServer.arm64Nvidia';
    const LOCAL_SERVER_JP7 = 'aws.edgeml.dda.LocalServer.arm64JP7';
    const LOCAL_SERVER_CPU = 'aws.edgeml.dda.LocalServer.arm64';

    const ARM64_COMPONENTS = [
      {
        arn: 'arn:ls-nvidia',
        component_name: LOCAL_SERVER_NVIDIA,
        latest_version: { componentVersion: '1.0.0' },
        platforms: [],
      },
      {
        arn: 'arn:ls-jp7',
        component_name: LOCAL_SERVER_JP7,
        latest_version: { componentVersion: '1.0.0' },
        platforms: [],
      },
      {
        arn: 'arn:ls-cpu',
        component_name: LOCAL_SERVER_CPU,
        latest_version: { componentVersion: '1.0.0' },
        platforms: [],
      },
      {
        arn: 'arn:model-cuda',
        component_name: 'model-x-arm64-cuda',
        model_name: 'x for arm64 NVIDIA',
        latest_version: { componentVersion: '1.0.0' },
        platforms: [],
      },
      {
        arn: 'arn:model-onnx-cuda',
        component_name: 'model-x-onnx-arm64-cuda',
        model_name: 'x ONNX for arm64 NVIDIA',
        latest_version: { componentVersion: '1.0.0' },
        platforms: [],
      },
      {
        arn: 'arn:model-onnx-jp7',
        component_name: 'model-x-onnx-jetson-xavier-jp7',
        model_name: 'x ONNX for JetPack 7',
        latest_version: { componentVersion: '1.0.0' },
        platforms: [],
      },
    ];

    function selectDevice(targetArchitecture: string | null) {
      apiMocks.listDevices.mockResolvedValue({
        devices: [
          device({
            device_id: 'spark-device',
            target_architecture: targetArchitecture,
          }),
        ],
        count: 1,
      });
      routerState.search = 'target_device=spark-device';
    }

    /** The exclusion reason of one component, as the grouping lists it. */
    function exclusionReason(componentName: string): HTMLElement | null {
      const escaped = componentName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      return screen.queryByText(
        (_c, node) =>
          node?.tagName === 'LI' &&
          new RegExp(`^${escaped} is not supported by `).test(
            node.textContent ?? ''
          )
      );
    }

    beforeEach(() => {
      apiMocks.listComponents.mockImplementation(
        (params: { scope?: string }) =>
          Promise.resolve({
            components: params.scope === 'PUBLIC' ? [] : ARM64_COMPONENTS,
          })
      );
    });

    it('offers the arm64Nvidia LocalServer and its models to an arm64_nvidia device and hides the JetPack 7 and CPU builds (Req 7.2, 7.3)', async () => {
      selectDevice('arm64_nvidia');
      render(<CreateDeployment />);

      // Three of the six components are for arm64_nvidia.
      await waitFor(() => {
        expect(screen.getByText('Portal Components (3)')).toBeInTheDocument();
      });
      expect(
        screen.getByText(/Incompatible with the selected device\(s\) \(3\)/)
      ).toBeInTheDocument();

      // Offered: the LocalServer (always recommended) and both models.
      expect(screen.getByText(LOCAL_SERVER_NVIDIA)).toBeInTheDocument();
      expect(screen.getByText('x for arm64 NVIDIA')).toBeInTheDocument();
      expect(screen.getByText('x ONNX for arm64 NVIDIA')).toBeInTheDocument();
      expect(exclusionReason(LOCAL_SERVER_NVIDIA)).toBeNull();
      expect(exclusionReason('model-x-arm64-cuda')).toBeNull();
      expect(exclusionReason('model-x-onnx-arm64-cuda')).toBeNull();

      // Hidden, each with a reason that names the recorded architecture
      // and the build's own: the JetPack 7 LocalServer, the CPU
      // LocalServer and the JetPack 7 model.
      expect(screen.queryByText(LOCAL_SERVER_JP7)).toBeNull();
      expect(screen.queryByText(LOCAL_SERVER_CPU)).toBeNull();
      expect(screen.queryByText('x ONNX for JetPack 7')).toBeNull();
      expect(exclusionReason(LOCAL_SERVER_JP7)?.textContent).toBe(
        `${LOCAL_SERVER_JP7} is not supported by "spark-device" ` +
          '(recorded architecture arm64 (NVIDIA GPU)) ' +
          '(supported: arm64 JetPack 7)'
      );
      expect(exclusionReason(LOCAL_SERVER_CPU)?.textContent).toBe(
        `${LOCAL_SERVER_CPU} is not supported by "spark-device" ` +
          '(recorded architecture arm64 (NVIDIA GPU)) (supported: arm64 CPU)'
      );
      expect(
        exclusionReason('model-x-onnx-jetson-xavier-jp7')
      ).toBeInTheDocument();

      // The architecture is recorded: no warning about a missing one.
      expect(
        screen.queryByText('Selected device(s) have no recorded architecture')
      ).toBeNull();
    });

    it.each([
      ['arm64_jp7', 'arm64 JetPack 7'],
      ['arm64_jp6', 'arm64 JetPack 6'],
      ['arm64_jp5', 'arm64 JetPack 5'],
      ['arm64_cpu', 'arm64 CPU'],
      ['x86_64_nvidia', 'x86_64 (NVIDIA GPU)'],
      ['x86_64', 'x86_64'],
    ])(
      'hides the arm64Nvidia LocalServer and its models for a device recorded as %s, with the reason (Req 7.2)',
      async (recorded, label) => {
        selectDevice(recorded);
        render(<CreateDeployment />);

        await waitFor(() => {
          expect(exclusionReason(LOCAL_SERVER_NVIDIA)).toBeInTheDocument();
        });
        expect(exclusionReason(LOCAL_SERVER_NVIDIA)?.textContent).toBe(
          `${LOCAL_SERVER_NVIDIA} is not supported by "spark-device" ` +
            `(recorded architecture ${label}) (supported: arm64 (NVIDIA GPU))`
        );
        expect(exclusionReason('model-x-arm64-cuda')).toBeInTheDocument();
        expect(exclusionReason('model-x-onnx-arm64-cuda')).toBeInTheDocument();
        // None of the three is offered.
        expect(screen.queryByText(LOCAL_SERVER_NVIDIA)).toBeNull();
        expect(screen.queryByText('x for arm64 NVIDIA')).toBeNull();
        expect(screen.queryByText('x ONNX for arm64 NVIDIA')).toBeNull();
      }
    );

    it('offers the JetPack 7 builds to an arm64_jp7 device as before', async () => {
      selectDevice('arm64_jp7');
      render(<CreateDeployment />);

      // The JetPack 7 LocalServer and the JetPack 7 model stay offered.
      await waitFor(() => {
        expect(screen.getByText('Portal Components (2)')).toBeInTheDocument();
      });
      expect(screen.getByText(LOCAL_SERVER_JP7)).toBeInTheDocument();
      expect(screen.getByText('x ONNX for JetPack 7')).toBeInTheDocument();
      expect(exclusionReason(LOCAL_SERVER_JP7)).toBeNull();
      expect(exclusionReason('model-x-onnx-jetson-xavier-jp7')).toBeNull();
      expect(
        screen.getByText(/Incompatible with the selected device\(s\) \(4\)/)
      ).toBeInTheDocument();
    });

    it('hides the arm64Nvidia LocalServer and its models for a device with no recorded architecture, says why, and keeps the other builds offered (Req 7.4)', async () => {
      selectDevice(null);
      render(<CreateDeployment />);

      // The warning names the device and states that the arm64 NVIDIA
      // LocalServer and its models wait for the architecture.
      await waitFor(() => {
        expect(
          screen.getByText('Selected device(s) have no recorded architecture')
        ).toBeInTheDocument();
      });
      expect(
        screen.getByText(
          (_c, node) => node?.tagName === 'LI' && node.textContent === 'spark-device'
        )
      ).toBeInTheDocument();
      const warning = screen.getByText(
        /The following selected device\(s\) have no recorded DDA Target Architecture\./
      );
      expect(warning.textContent).toContain(
        `the arm64 NVIDIA LocalServer (${LOCAL_SERVER_NVIDIA}) and the model ` +
          'components published for it are hidden for these devices and ' +
          'cannot be deployed until their architecture is recorded.'
      );

      // Hidden, each with the reason: the three arm64_nvidia components.
      expect(exclusionReason(LOCAL_SERVER_NVIDIA)?.textContent).toBe(
        `${LOCAL_SERVER_NVIDIA} is not supported by "spark-device" ` +
          '(no recorded architecture) (supported: arm64 (NVIDIA GPU))'
      );
      expect(exclusionReason('model-x-arm64-cuda')).toBeInTheDocument();
      expect(exclusionReason('model-x-onnx-arm64-cuda')).toBeInTheDocument();
      expect(
        screen.getByText(/Incompatible with the selected device\(s\) \(3\)/)
      ).toBeInTheDocument();
      expect(screen.queryByText(LOCAL_SERVER_NVIDIA)).toBeNull();
      expect(screen.queryByText('x for arm64 NVIDIA')).toBeNull();
      expect(screen.queryByText('x ONNX for arm64 NVIDIA')).toBeNull();

      // Unchanged: a device with no recorded architecture is not judged
      // for the JetPack and CPU builds, which stay offered.
      expect(screen.getByText('Portal Components (3)')).toBeInTheDocument();
      expect(screen.getByText(LOCAL_SERVER_JP7)).toBeInTheDocument();
      expect(screen.getByText(LOCAL_SERVER_CPU)).toBeInTheDocument();
      expect(screen.getByText('x ONNX for JetPack 7')).toBeInTheDocument();
      expect(exclusionReason(LOCAL_SERVER_JP7)).toBeNull();
      expect(exclusionReason(LOCAL_SERVER_CPU)).toBeNull();
      expect(exclusionReason('model-x-onnx-jetson-xavier-jp7')).toBeNull();
    });

    it('applies no architecture filtering to the arm64Nvidia components for a thing-group target', async () => {
      routerState.search = 'target_thing_group=line-a';
      render(<CreateDeployment />);

      await waitFor(() => {
        expect(screen.getByText('Portal Components (6)')).toBeInTheDocument();
      });
      expect(
        screen.queryByText(/Incompatible with the selected device/)
      ).toBeNull();
    });

    it('flags a pre-loaded arm64Nvidia LocalServer on a device with no recorded architecture without dropping it (Req 7.4, revise mode)', async () => {
      apiMocks.getTargetDeployment.mockResolvedValue({
        existing_deployment: {
          deployment_id: 'dep-2',
          deployment_name: 'Existing',
          target_arn: 'arn:aws:iot:::thing/spark-device',
          deployment_status: 'ACTIVE',
          revision_id: 'r1',
          creation_timestamp: '2026-12-01T00:00:00Z',
          components: [
            { component_name: LOCAL_SERVER_NVIDIA, component_version: '1.0.0' },
            { component_name: LOCAL_SERVER_JP7, component_version: '1.0.0' },
          ],
        },
      });
      selectDevice(null);
      render(<CreateDeployment />);

      // The reason is shown twice for the arm64Nvidia LocalServer: in the
      // exclusion grouping and beside its row of the selected components.
      await waitFor(() => {
        expect(exclusionReason(LOCAL_SERVER_NVIDIA)).toBeInTheDocument();
      });
      const reasons = screen.getAllByText(
        new RegExp(
          `^${escapeRegExp(LOCAL_SERVER_NVIDIA)} is not supported by `
        )
      );
      expect(reasons.filter((node) => node.tagName !== 'LI')).toHaveLength(1);
      // The row is kept and can be removed by the user.
      expect(screen.getAllByText(LOCAL_SERVER_NVIDIA).length).toBeGreaterThan(0);
      expect(screen.getAllByText('Remove').length).toBeGreaterThan(0);
      // The JetPack 7 LocalServer is not judged for this device: no reason
      // in the grouping and none beside its row.
      expect(
        screen.queryByText(
          new RegExp(
            `^${escapeRegExp(LOCAL_SERVER_JP7)} is not supported by `
          )
        )
      ).toBeNull();
    });

    it('offers the suffixed arm64-cuda vLLM component to an arm64_nvidia device only, by its target suffix (Req 9.4)', async () => {
      // The record carries the record-wide set and no per-target
      // `components` list, so each suffixed name resolves through the
      // closed suffix vocabulary (vllmArchsForComponent rule 2): a name
      // ending in -arm64-cuda serves arm64_nvidia and nothing else.
      apiMocks.listComponents.mockImplementation((params: { scope?: string }) =>
        Promise.resolve({
          components:
            params.scope === 'PUBLIC'
              ? []
              : [
                  {
                    arn: 'arn:vllm-cuda',
                    component_name: 'model-vllm-llama-arm64-cuda',
                    model_name: 'Llama Model arm64 NVIDIA',
                    training_job_id: 'tj-1',
                    latest_version: { componentVersion: '2.0.0' },
                    platforms: [],
                  },
                  {
                    arn: 'arn:vllm-jp7',
                    component_name: 'model-vllm-llama-jetson-xavier-jp7',
                    model_name: 'Llama Model JP7',
                    training_job_id: 'tj-1',
                    latest_version: { componentVersion: '2.0.0' },
                    platforms: [],
                  },
                ],
        })
      );
      apiMocks.getModel.mockResolvedValue({
        model: {
          published_component: {
            component_name: 'model-vllm-llama',
            component_version: '2.0.0',
            supported_architectures: ['arm64_jp7', 'arm64_nvidia'],
          },
        },
      });
      selectDevice('arm64_nvidia');
      const first = render(<CreateDeployment />);

      await waitFor(() => {
        expect(
          exclusionReason('model-vllm-llama-jetson-xavier-jp7')
        ).toBeInTheDocument();
      });
      expect(exclusionReason('model-vllm-llama-arm64-cuda')).toBeNull();
      expect(screen.getByText('Portal Components (1)')).toBeInTheDocument();
      expect(
        screen.getAllByText('Llama Model arm64 NVIDIA').length
      ).toBeGreaterThan(0);
      expect(screen.queryByText('Llama Model JP7')).toBeNull();
      first.unmount();

      // The same record on an arm64_jp7 device: the twins swap.
      selectDevice('arm64_jp7');
      render(<CreateDeployment />);
      await waitFor(() => {
        expect(exclusionReason('model-vllm-llama-arm64-cuda')).toBeInTheDocument();
      });
      expect(exclusionReason('model-vllm-llama-arm64-cuda')?.textContent).toBe(
        'model-vllm-llama-arm64-cuda is not supported by "spark-device" ' +
          '(recorded architecture arm64 JetPack 7) ' +
          '(supported: arm64 (NVIDIA GPU))'
      );
      expect(exclusionReason('model-vllm-llama-jetson-xavier-jp7')).toBeNull();
      expect(screen.getByText('Portal Components (1)')).toBeInTheDocument();
      expect(screen.getAllByText('Llama Model JP7').length).toBeGreaterThan(0);
      expect(screen.queryByText('Llama Model arm64 NVIDIA')).toBeNull();
    });
  });
});
