/**
 * Tests for the DeviceDetail "Deployed models" panel — the portal display
 * leg of model-gpu-fallback-visibility (Property 4 fix checking, design
 * fix-check case 8), driven by the additive `model_status` field the
 * backend reads from the device's `dda-model-status` shadow.
 *
 * Covers:
 * - degraded shadow -> warning alert + red "CPU fallback" badge;
 * - healthy GPU model -> green "GPU" badge (no alert);
 * - CPU-by-design entry -> neutral "CPU" badge;
 * - `model_status` absent/null -> panel NOT rendered, today's DOM (the
 *   task-2 deferred absence-DOM leg lands here).
 *
 * Validates: Requirements 2.5, 3.4
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import DeviceDetail from './DeviceDetail';

const { getDevice } = vi.hoisted(() => ({
  getDevice: vi.fn(),
}));

vi.mock('../services/api', () => {
  const apiService = new Proxy(
    { getDevice },
    {
      get(target, prop) {
        if (prop in target) {
          return target[prop as keyof typeof target];
        }
        return (..._args: unknown[]) => Promise.resolve({});
      },
    }
  );
  return { apiService };
});

vi.mock('react-router-dom', () => ({
  useParams: () => ({ deviceId: 'jetson-thor1' }),
  useNavigate: () => vi.fn(),
  useSearchParams: () => [new URLSearchParams('usecase_id=usecase-1'), vi.fn()],
}));

// The camera/logs/remote-access/results tabs pull heavy dependencies; stub
// them — this test exercises only the Overview tab.
vi.mock('../components/DeviceCamerasTab', () => ({ default: () => null }));
vi.mock('../components/LogsDiagnosticsTab', () => ({ default: () => null }));
vi.mock('../components/RemoteAccessTab', () => ({ default: () => null }));
vi.mock('../components/ResultsTab', () => ({ default: () => null }));

const baseDevice = {
  device_id: 'jetson-thor1',
  usecase_id: 'usecase-1',
  thing_name: 'jetson-thor1',
  status: 'HEALTHY',
  installed_components: [
    {
      componentName: 'aws.edgeml.dda.LocalServer.arm64JP7',
      componentVersion: '1.0.34',
      lifecycleState: 'RUNNING',
      isRoot: true,
    },
  ],
  test_device: false,
  target_architecture: 'arm64_jp7',
};

// The Aug 14-15 incident shape: every GPU-chain model fell back to CPU.
const degradedStatus = {
  models: {
    yolo_test: {
      status: 'READY',
      runtime: 'onnx',
      gpuRequested: true,
      gpuActive: false,
    },
  },
  gpuDegraded: true,
  gpuChainModels: 1,
  gpuActiveModels: 0,
  updatedAt: '2026-08-16T12:00:00Z',
};

// Healthy GPU model plus a CPU-by-design model — not degraded.
const healthyStatus = {
  models: {
    yolo_test: {
      status: 'READY',
      runtime: 'onnx',
      gpuRequested: true,
      gpuActive: true,
    },
    ocr_cpu: {
      status: 'READY',
      runtime: 'onnx',
      gpuRequested: false,
      gpuActive: false,
    },
  },
  gpuDegraded: false,
  gpuChainModels: 1,
  gpuActiveModels: 1,
  updatedAt: '2026-08-16T12:00:00Z',
};

const wrapper = () => createWrapper(document.body);

async function renderPage(device: Record<string, unknown> = baseDevice) {
  getDevice.mockResolvedValue({ device });
  const rendered = render(<DeviceDetail />);
  await act(async () => {});
  return rendered;
}

afterEach(() => {
  vi.clearAllMocks();
});

describe('DeviceDetail — Deployed models panel (model_status)', () => {
  it('renders the degraded warning alert and a red "CPU fallback" badge', async () => {
    await renderPage({ ...baseDevice, model_status: degradedStatus });

    // Panel present with the model row.
    expect(screen.getByText('Deployed models')).not.toBeNull();
    expect(screen.getByText('yolo_test')).not.toBeNull();

    // Device-level degraded alert, type warning, with the spec text. The
    // page also carries an Alert inside the (closed) restart-Greengrass
    // modal, so scope to the alert carrying the degraded header.
    const alert = wrapper()
      .findAllAlerts()
      .find((a) =>
        (a.getElement().textContent ?? '').includes('GPU inference degraded')
      );
    expect(alert).not.toBeUndefined();
    const alertText = alert!.getElement().textContent ?? '';
    expect(alertText).toContain('GPU inference degraded');
    expect(alertText).toContain(
      '1 GPU-chain models loaded, none has an active GPU provider'
    );
    expect(alertText).toContain('models are serving on CPU fallback');
    expect(alert!.getElement().innerHTML).toContain('warning');

    // Red "CPU fallback" badge on the fallen-back model.
    const badge = screen.getByText('CPU fallback');
    expect(badge.className).toContain('red');
  });

  it('renders a green "GPU" badge for a healthy model and a neutral "CPU" badge for a CPU-by-design model, without the alert', async () => {
    await renderPage({ ...baseDevice, model_status: healthyStatus });

    expect(screen.getByText('Deployed models')).not.toBeNull();

    // Healthy GPU-chain model: green "GPU" badge.
    const gpuBadge = screen.getByText('GPU');
    expect(gpuBadge.className).toContain('green');

    // CPU-by-design model: neutral (grey) "CPU" badge — never flagged.
    const cpuBadge = screen.getByText('CPU');
    expect(cpuBadge.className).toContain('grey');
    expect(screen.queryByText('CPU fallback')).toBeNull();

    // No degraded alert on a healthy device (the restart-modal alert is
    // unrelated; assert no alert carries the degraded header).
    expect(screen.queryByText('GPU inference degraded')).toBeNull();
    expect(
      wrapper()
        .findAllAlerts()
        .some((a) =>
          (a.getElement().textContent ?? '').includes('GPU inference degraded')
        )
    ).toBe(false);
  });

  it('does not render the panel when model_status is absent (today\'s DOM)', async () => {
    await renderPage(baseDevice);

    // No panel, no alert, no badges — the deferred task-2 absence leg.
    expect(screen.queryByText('Deployed models')).toBeNull();
    expect(screen.queryByText('GPU inference degraded')).toBeNull();
    expect(screen.queryByText('CPU fallback')).toBeNull();
    // The rest of the Overview tab renders exactly as today.
    expect(screen.getByText('Device Information')).not.toBeNull();
    expect(screen.getAllByText('jetson-thor1').length).toBeGreaterThan(0);
  });

  it('does not render the panel when model_status is null (the backend no-shadow response)', async () => {
    await renderPage({ ...baseDevice, model_status: null });

    expect(screen.queryByText('Deployed models')).toBeNull();
    expect(screen.getByText('Device Information')).not.toBeNull();
  });

  it('does not render the panel when the models map is empty', async () => {
    await renderPage({
      ...baseDevice,
      model_status: { ...healthyStatus, models: {} },
    });

    expect(screen.queryByText('Deployed models')).toBeNull();
    expect(screen.getByText('Device Information')).not.toBeNull();
  });
});

/**
 * The alert of a Standstill that the same `model_status` document reports
 * in its key `gpuStandstill` (spec: rainier-vl-engine-support, design
 * DD19): a power transition of the device's GPU that does not end.
 *
 * Covers:
 * - `models: {}` with the key -> the alert, and no "Deployed models" panel;
 * - a model with the key -> the alert above the panel, outside it;
 * - the key `null` or absent -> no alert.
 *
 * Validates: Requirement 19.11
 */

// The Standstill began half an hour before the document's `updatedAt`. The
// device writes the time in UTC, to the second.
const standstillSince = new Date(
  Date.parse(healthyStatus.updatedAt) - 30 * 60 * 1000
)
  .toISOString()
  .replace('.000Z', 'Z');

// What a device reports during a Standstill: the key, and `UNAVAILABLE`
// for each model that needs the GPU. A CPU-by-design model stays `READY`.
const gpuStandstill = {
  since: standstillSince,
  runtimeStatus: 'suspending',
};

const standstillStatus = {
  models: {
    yolo_test: {
      status: 'UNAVAILABLE',
      runtime: 'onnx',
      gpuRequested: true,
      gpuActive: true,
    },
    ocr_cpu: {
      status: 'READY',
      runtime: 'onnx',
      gpuRequested: false,
      gpuActive: false,
    },
  },
  gpuDegraded: false,
  gpuChainModels: 1,
  gpuActiveModels: 1,
  gpuStandstill,
  updatedAt: healthyStatus.updatedAt,
};

// A device that holds no Triton model reports an empty `models` map.
const standstillWithoutModels = {
  models: {},
  gpuDegraded: false,
  gpuChainModels: 0,
  gpuActiveModels: 0,
  gpuStandstill,
  updatedAt: healthyStatus.updatedAt,
};

const STANDSTILL_HEADER = 'GPU power standstill';

// The alert's text: the power status, since when, the reboot that ends the
// Standstill, and what is unavailable until then. The page writes a time
// in the browser's locale.
const standstillText = (status: string, since: string) =>
  `The device reports that its GPU's power status has read ${status} since ` +
  `${new Date(since).toLocaleString()}. That is a power transition of the ` +
  'GPU that does not end, which a backend restart does not end: reboot the ' +
  'device. Until the device is rebooted, its models that need the GPU are ' +
  'unavailable.';

const standstillAlert = () =>
  wrapper()
    .findAllAlerts()
    .find((a) => a.findHeader()?.getElement().textContent === STANDSTILL_HEADER);

const containerWithHeader = (text: string) =>
  wrapper()
    .findAllContainers()
    .find((c) => (c.findHeader()?.getElement().textContent ?? '').includes(text));

// True where `later` stands behind `earlier` in the document.
const follows = (earlier: Element, later: Element) =>
  (earlier.compareDocumentPosition(later) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;

describe('DeviceDetail — GPU power standstill alert (model_status.gpuStandstill)', () => {
  it('shows the alert, and no panel of deployed models, for a device that reports no model', async () => {
    await renderPage({ ...baseDevice, model_status: standstillWithoutModels });

    const alert = standstillAlert();
    expect(alert).not.toBeUndefined();
    // The time is the Standstill's, not the document's `updatedAt`.
    expect(alert!.findContent().getElement().textContent).toBe(
      standstillText('suspending', gpuStandstill.since)
    );
    expect(alert!.getElement().innerHTML).toContain('type-error');

    // The panel does not render for an empty `models` map.
    expect(screen.queryByText('Deployed models')).toBeNull();
    expect(containerWithHeader('Deployed models')).toBeUndefined();
    expect(screen.getByText('Device Information')).not.toBeNull();
  });

  it('shows the alert above the panel of deployed models, and outside it', async () => {
    await renderPage({ ...baseDevice, model_status: standstillStatus });

    const alert = standstillAlert();
    expect(alert).not.toBeUndefined();
    expect(alert!.findContent().getElement().textContent).toBe(
      standstillText('suspending', gpuStandstill.since)
    );

    // The panel renders with its rows, as the device reports them.
    const panel = containerWithHeader('Deployed models');
    expect(panel).not.toBeUndefined();
    expect(screen.getByText('yolo_test')).not.toBeNull();
    expect(screen.getByText('UNAVAILABLE')).not.toBeNull();

    // The alert stands between the device information and the panel, and
    // is no part of the panel.
    const information = containerWithHeader('Device Information');
    expect(information).not.toBeUndefined();
    const alertElement = alert!.getElement();
    const panelElement = panel!.getElement();
    expect(follows(information!.getElement(), alertElement)).toBe(true);
    expect(follows(alertElement, panelElement)).toBe(true);
    expect(panelElement.contains(alertElement)).toBe(false);
  });

  it('names the power status that the device reports', async () => {
    await renderPage({
      ...baseDevice,
      model_status: {
        ...standstillStatus,
        gpuStandstill: { ...gpuStandstill, runtimeStatus: 'resuming' },
      },
    });

    expect(standstillAlert()!.findContent().getElement().textContent).toBe(
      standstillText('resuming', gpuStandstill.since)
    );
  });

  it('shows no alert when gpuStandstill is null', async () => {
    await renderPage({
      ...baseDevice,
      model_status: { ...healthyStatus, gpuStandstill: null },
    });

    expect(standstillAlert()).toBeUndefined();
    expect(screen.queryByText(STANDSTILL_HEADER)).toBeNull();
    // The panel is as without the key.
    expect(screen.getByText('Deployed models')).not.toBeNull();
    expect(screen.getByText('yolo_test')).not.toBeNull();
  });

  it('shows no alert when gpuStandstill is absent', async () => {
    await renderPage({ ...baseDevice, model_status: healthyStatus });

    expect(standstillAlert()).toBeUndefined();
    expect(screen.queryByText(STANDSTILL_HEADER)).toBeNull();
    expect(screen.getByText('Deployed models')).not.toBeNull();
    expect(screen.getByText('yolo_test')).not.toBeNull();
  });

  it('shows the alert for a key that lacks its fields, without them', async () => {
    await renderPage({
      ...baseDevice,
      model_status: { ...standstillWithoutModels, gpuStandstill: {} },
    });

    expect(standstillAlert()!.findContent().getElement().textContent).toBe(
      "The device reports that its GPU's power status has read a transition. " +
        'That is a power transition of the GPU that does not end, which a ' +
        'backend restart does not end: reboot the device. Until the device ' +
        'is rebooted, its models that need the GPU are unavailable.'
    );
  });
});
