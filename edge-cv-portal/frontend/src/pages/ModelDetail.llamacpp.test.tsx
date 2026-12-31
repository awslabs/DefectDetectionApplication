/**
 * Component tests for a llama.cpp record on the Model Detail page
 * (llamacpp-engine-support, Requirements 10.9 and 15.1):
 *
 * - the page shows the engine, the repository, the requested revision, the
 *   resolved commit, the file table and every stored engine setting, and
 *   none of the sections that are vLLM's alone;
 * - the Engine Configuration section shows one Fit_Check alert when the
 *   page loads, taken from `fit_check` of the detail response: a success
 *   alert with the finding's message for `passed`, the warning alert with
 *   the message of the finding that does not fit for `warnings`, and the
 *   info alert with `message` for `unverified`. The alert is the message
 *   and no table of terms;
 * - the editor calls the llama.cpp engine endpoints, sends `null` for an
 *   empty setting that may be null, and the Fit_Check of the save response
 *   takes the place of the loaded one;
 * - a vLLM record shows no alert when the page loads, and its editor
 *   still calls the vLLM endpoints.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import ModelDetail from './ModelDetail';
// Type-only imports: erased at runtime, so the module mock below still applies.
import type {
  LlamaCppEngineConfiguration,
  LlamaCppEngineSpec,
  LlamaCppFitCheckFinding,
  LlamaCppFitCheckResult,
  LlamaCppGgufSummary,
  LlamaCppModelSource,
} from '../services/api';

// ------------------------------------------------------------------ mocks

const {
  getModel,
  getTrainingJob,
  getVllmEngineSpec,
  updateVllmEngineConfiguration,
  getLlamaCppEngineSpec,
  updateLlamaCppEngineConfiguration,
} = vi.hoisted(() => ({
  getModel: vi.fn(),
  getTrainingJob: vi.fn(),
  getVllmEngineSpec: vi.fn(),
  updateVllmEngineConfiguration: vi.fn(),
  getLlamaCppEngineSpec: vi.fn(),
  updateLlamaCppEngineConfiguration: vi.fn(),
}));

vi.mock('../services/api', () => {
  class ApiError extends Error {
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
  return {
    ApiError,
    apiService: {
      getModel,
      getTrainingJob,
      getVllmEngineSpec,
      updateVllmEngineConfiguration,
      getLlamaCppEngineSpec,
      updateLlamaCppEngineConfiguration,
    },
  };
});

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: {
      user_id: 'user-1',
      email: 'user@example.com',
      username: 'tester',
      role: 'DataScientist',
      is_super_user: false,
    },
  }),
}));

vi.mock('react-router-dom', () => ({
  useParams: () => ({ modelId: 'model-123' }),
  useNavigate: () => vi.fn(),
}));

// Stub the tabs/sections that carry their own API calls and polling. The
// stubs are observable, so a test can say that a section is not mounted.
vi.mock('../components/CompilationTab', () => ({
  default: () => <div data-testid="compilation-tab" />,
}));
vi.mock('../components/vllm-publish/VllmPackagePublishSection', () => ({
  default: () => <div data-testid="vllm-publish-stub" />,
}));

// -------------------------------------------------------------- fixtures

const GIB = 1024 ** 3;

/** The resolved source of the record: a split model and its projector. */
const MODEL_SOURCE: LlamaCppModelSource = {
  huggingface_repo: 'example-org/example-model-GGUF',
  requested_revision: 'main',
  revision: 'c'.repeat(40),
  files: [
    {
      role: 'model',
      path: 'example-model-Q4_K_M-00001-of-00002.gguf',
      size: 5 * GIB,
      sha256: 'a'.repeat(64),
    },
    {
      role: 'model',
      path: 'example-model-Q4_K_M-00002-of-00002.gguf',
      size: 3 * GIB,
      sha256: 'b'.repeat(64),
    },
    {
      role: 'mmproj',
      path: 'mmproj-example-model-Q8_0.gguf',
      size: GIB / 2,
      sha256: 'd'.repeat(64),
    },
  ],
};

const GGUF_SUMMARY: LlamaCppGgufSummary = {
  architecture: 'example-arch',
  trained_context: 131072,
  gpu_weights_bytes: 18 * GIB,
  host_resident_bytes: GIB / 2,
  host_resident_small_bytes: GIB / 2,
  mmproj_bytes: GIB / 2,
  kv_bytes_per_token: 25600,
  kv_source: 'upper-bound',
};

/** Stored Engine_Configuration: two settings have no value. */
const ENGINE_CONFIGURATION: LlamaCppEngineConfiguration = {
  ctx_size: 32768,
  image_min_tokens: 1024,
  image_max_tokens: null,
  cache_ram_mib: 2048,
  target_gpu_memory_mib: null,
};

// The terms of the requirement, as the backend adds them up: 18 GiB of
// weights, 0.5 GiB of projector, 25,600 bytes for each of 32,768 tokens and
// 1.5 GiB of overhead are 20.78 GiB.
const REQUIRED_BYTES = 22313697280;
const TERMS =
  '20.78 GiB of GPU memory: 18.00 GiB of weights on the GPU + 0.50 GiB for ' +
  'the vision projector + 0.78 GiB of KV cache (32768 tokens of context at ' +
  "25600 bytes per token, an upper bound from the model's metadata) + " +
  '1.50 GiB of runtime overhead';
const HOST_TERMS =
  '6.50 GiB of host memory: 2.00 GiB of baseline + 2.00 GiB for context ' +
  'checkpoints + 2.00 GiB of prompt cache (cache_ram_mib 2048) + 0.50 GiB ' +
  'of tensors that stay in host memory';

const PASSED_MESSAGE =
  `x86_64_nvidia: the model fits a GPU of 24576 MiB. It needs ${TERMS}. ` +
  'The budget is 22.80 GiB, 95% of the 24576 MiB of target_gpu_memory_mib, ' +
  `which leaves 2.02 GiB spare. On the host the model needs ${HOST_TERMS}; ` +
  'a device compares that with its own memory.';
const WARNINGS_MESSAGE =
  `x86_64_nvidia: the model does not fit a GPU of 16384 MiB. It needs ${TERMS}. ` +
  'The budget is 15.20 GiB, 95% of the 16384 MiB of target_gpu_memory_mib, ' +
  'which is 5.58 GiB less than the model needs. On the host the model needs ' +
  `${HOST_TERMS}; a device compares that with its own memory.`;
const UNVERIFIED_MESSAGE =
  'The fit of the model could not be verified: target_gpu_memory_mib is not ' +
  'set, so there is no GPU memory to compare the requirement with. The model ' +
  `needs ${TERMS}. On the host it needs ${HOST_TERMS}.`;

const ESTIMATE = {
  total_bytes: REQUIRED_BYTES,
  method: 'gguf-headers',
  detail:
    'GGUF headers read: example-model-Q4_K_M-00001-of-00002.gguf, ' +
    'example-model-Q4_K_M-00002-of-00002.gguf',
};

function finding(fits: boolean, budgetBytes: number, message: string): LlamaCppFitCheckFinding {
  return {
    arch: 'x86_64_nvidia',
    fits,
    budget_bytes: budgetBytes,
    required_bytes: REQUIRED_BYTES,
    gpu_weights_bytes: 18 * GIB,
    mmproj_bytes: GIB / 2,
    kv_bytes: 838860800,
    overhead_bytes: 1610612736,
    host_required_bytes: 6979321856,
    kv_source: 'upper-bound',
    warnings: [],
    message,
  };
}

const PASSED: LlamaCppFitCheckResult = {
  status: 'passed',
  estimate: ESTIMATE,
  findings: [finding(true, 24481313587, PASSED_MESSAGE)],
  message: PASSED_MESSAGE,
};
const WARNINGS: LlamaCppFitCheckResult = {
  status: 'warnings',
  estimate: ESTIMATE,
  findings: [finding(false, 16320875724, WARNINGS_MESSAGE)],
  message: WARNINGS_MESSAGE,
};
const UNVERIFIED: LlamaCppFitCheckResult = {
  status: 'unverified',
  estimate: ESTIMATE,
  findings: [],
  message: UNVERIFIED_MESSAGE,
};

/** The byte counts of a finding and its tokens: none belongs in an alert. */
const RAW_TERMS = [
  String(REQUIRED_BYTES),
  '24481313587',
  '16320875724',
  String(18 * GIB),
  '838860800',
  '1610612736',
  '6979321856',
  'upper-bound',
  'gguf-headers',
  'thin_margin',
];

/** The detail response of a llama.cpp record (models.py get_model). */
function llamaCppRecord(overrides: Record<string, unknown> = {}) {
  return {
    model_id: 'model-123',
    usecase_id: 'usecase-1',
    name: 'My GGUF LLM',
    version: '1.0',
    stage: 'candidate',
    source: 'llamacpp',
    training_job_id: 'model-123',
    model_type: 'llamacpp',
    metrics: {},
    component_arns: {},
    deployed_devices: [],
    created_by: 'tester',
    created_at: 1700000000000,
    updated_at: 1700000000000,
    engine_configuration: ENGINE_CONFIGURATION,
    model_source: MODEL_SOURCE,
    gguf_summary: GGUF_SUMMARY,
    fit_check: UNVERIFIED,
    ...overrides,
  };
}

/** A vLLM record: its detail response carries no Fit_Check. */
const vllmRecord = {
  model_id: 'model-123',
  usecase_id: 'usecase-1',
  name: 'My LLM',
  version: '1.0',
  stage: 'candidate',
  source: 'vllm',
  training_job_id: 'training-456',
  model_type: 'vllm',
  metrics: {},
  component_arns: {},
  deployed_devices: [],
  created_by: 'tester',
  created_at: 1700000000000,
  updated_at: 1700000000000,
  engine_configuration: {
    dtype: 'bfloat16',
    gpu_memory_utilization: 0.35,
    max_model_len: 8192,
  },
};

/** The llama.cpp engine specification, as model_import.py answers it. */
const LLAMACPP_ENGINE_SPEC: LlamaCppEngineSpec = {
  description: 'llama.cpp engine configuration settings',
  settings: {
    ctx_size: {
      default: 32768,
      type: 'integer',
      range: '2048 to 1048576',
      description: 'Context length the engine serves, in tokens',
    },
    image_min_tokens: {
      default: 1024,
      type: 'integer',
      range: '64 to 8192',
      description: 'Fewest tokens an image is given',
    },
    image_max_tokens: {
      default: null,
      type: 'integer',
      nullable: true,
      range: 'null, or image_min_tokens to 16384',
      description: 'Most tokens an image is given',
    },
    cache_ram_mib: {
      default: 2048,
      type: 'integer',
      range: '0 to 65536',
      description: "Host memory the engine's prompt cache may use, in MiB",
    },
    target_gpu_memory_mib: {
      default: null,
      type: 'integer',
      nullable: true,
      range: 'null, or 1024 to 1048576',
      description: 'Memory of the GPU the model is sized for, in MiB',
    },
  },
  source: {
    description: 'GGUF files in a public Hugging Face repository',
    huggingface_repo: { type: 'string', format: '{organization}/{name}', example: '' },
    revision: { type: 'string', format: '', default: 'main' },
    model_file: { type: 'string', format: '', example: '' },
    mmproj_file: { type: 'string', format: '', example: '' },
  },
};

const VLLM_ENGINE_SPEC = {
  description: 'Documented vLLM engine settings',
  settings: {
    dtype: {
      default: 'auto',
      type: 'string',
      accepted_values: ['auto', 'float16', 'bfloat16', 'float32'],
      description: 'Model weight data type',
    },
    gpu_memory_utilization: {
      default: 0.5,
      type: 'number',
      range: '(0, 1]',
      description: 'Fraction of GPU memory vLLM may use',
    },
    max_model_len: {
      default: 4096,
      type: 'integer',
      description: 'Maximum sequence length',
    },
  },
  source: {
    description: '',
    huggingface_model_id: { type: 'string', format: '', example: '' },
    s3_model_artifact: { type: 'string', format: '', example: '' },
  },
};

const NOTICE =
  'Engine configuration updated. The change takes effect only after the model is packaged and published again.';

// --------------------------------------------------------------- helpers

/** The Cloudscape Container whose header holds `title`. */
function section(title: string): HTMLElement {
  const container = createWrapper(document.body)
    .findAllContainers()
    .find((c) => c.findHeader()?.getElement().textContent?.includes(title));
  expect(container, `the section '${title}' should render`).toBeDefined();
  return container!.getElement();
}

function hasSection(title: string): boolean {
  return createWrapper(document.body)
    .findAllContainers()
    .some((c) => c.findHeader()?.getElement().textContent?.includes(title));
}

/**
 * The Fit_Check alerts of the Engine Configuration section: each with its
 * type, its header and its content. The section has two other alerts, which
 * are left out: the notice of a save, by its text, and the error of the
 * edit form, by its type.
 */
function fitCheckAlerts() {
  return createWrapper(section('Engine Configuration'))
    .findAllAlerts()
    .map((alert) => ({
      type: /type-(success|warning|info|error)/.exec(
        alert.findRootElement().getElement().className
      )?.[1],
      header: alert.findHeader()?.getElement().textContent ?? null,
      text: alert.findContent().getElement().textContent ?? '',
      wrapper: alert,
    }))
    .filter((alert) => alert.type !== 'error' && alert.text !== NOTICE);
}

/** A form field in the edit form, located by its rendered label. */
function engineFormField(label: string) {
  const field = createWrapper(document.body)
    .findAllFormFields()
    .find((ff) => ff.findLabel()?.getElement().textContent?.trim() === label);
  expect(field, `form field '${label}' should render`).toBeDefined();
  return field!;
}

function engineFieldInput(label: string): HTMLInputElement {
  const input = engineFormField(label).getElement().querySelector('input');
  expect(input, `form field '${label}' should carry an input`).not.toBeNull();
  return input as HTMLInputElement;
}

async function renderDetail(model: Record<string, unknown>) {
  getModel.mockResolvedValue({ model });
  render(<ModelDetail />);
  await screen.findByText('Model Information');
}

/** Open the inline edit form and wait for its fields. */
async function openEditForm(firstLabel = 'ctx size') {
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
  await screen.findByText(firstLabel);
}

function saveEdit() {
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
}

beforeEach(() => {
  getLlamaCppEngineSpec.mockResolvedValue(LLAMACPP_ENGINE_SPEC);
  getVllmEngineSpec.mockResolvedValue(VLLM_ENGINE_SPEC);
});

afterEach(() => {
  vi.clearAllMocks();
});

// ------------------------------------------------------------------ tests

describe('ModelDetail — a llama.cpp record (Requirement 10.9)', () => {
  it('names the engine in the type badge and shows the repository, the revisions and the file table', async () => {
    await renderDetail(llamaCppRecord());

    const information = within(section('Model Information'));
    expect(information.getByText('LLM (llama.cpp)')).toBeInTheDocument();
    expect(information.queryByText('LLM (vLLM)')).toBeNull();

    const source = within(section('Model Source'));
    expect(source.getByText('Engine')).toBeInTheDocument();
    expect(source.getByText('llama.cpp')).toBeInTheDocument();
    expect(source.getByText('Repository')).toBeInTheDocument();
    expect(source.getByText('example-org/example-model-GGUF')).toBeInTheDocument();
    expect(source.getByText('Requested revision')).toBeInTheDocument();
    expect(source.getByText('main')).toBeInTheDocument();
    expect(source.getByText('Resolved commit')).toBeInTheDocument();
    expect(source.getByText('c'.repeat(40))).toBeInTheDocument();

    // One row for each file, in the stored order: role, path, size, SHA-256.
    const table = createWrapper(section('Model Source')).findTable()!;
    expect(
      table.findColumnHeaders().map((header) => header.getElement().textContent?.trim())
    ).toEqual(['Role', 'Path', 'Size', 'SHA-256']);
    const rows = table.findRows().map((_row, index) =>
      [1, 2, 3, 4].map(
        (column) => table.findBodyCell(index + 1, column)!.getElement().textContent
      )
    );
    expect(rows).toEqual([
      [
        'model',
        'example-model-Q4_K_M-00001-of-00002.gguf',
        '5.00 GiB (5,368,709,120 bytes)',
        'a'.repeat(64),
      ],
      [
        'model',
        'example-model-Q4_K_M-00002-of-00002.gguf',
        '3.00 GiB (3,221,225,472 bytes)',
        'b'.repeat(64),
      ],
      [
        'mmproj',
        'mmproj-example-model-Q8_0.gguf',
        '512.00 MiB (536,870,912 bytes)',
        'd'.repeat(64),
      ],
    ]);
  });

  it('shows every stored engine setting, and "not set" for one that is null', async () => {
    await renderDetail(llamaCppRecord());

    const pairs = createWrapper(section('Engine Configuration'))
      .findKeyValuePairs()!
      .findItems()
      .map((item) => [
        item.findLabel()!.getElement().textContent,
        item.findValue()!.getElement().textContent,
      ]);
    expect(pairs).toEqual([
      ['ctx_size', '32768'],
      ['image_min_tokens', '1024'],
      ['image_max_tokens', 'not set'],
      ['cache_ram_mib', '2048'],
      ['target_gpu_memory_mib', 'not set'],
    ]);
  });

  it('mounts none of the sections that are for a vLLM or a vision record', async () => {
    await renderDetail(llamaCppRecord());

    // The package and publish section and Supported Architectures stay
    // limited to vLLM records, and no training job is loaded.
    expect(hasSection('Supported Architectures')).toBe(false);
    expect(screen.queryByTestId('vllm-publish-stub')).toBeNull();
    expect(screen.queryByTestId('compilation-tab')).toBeNull();
    expect(getTrainingJob).not.toHaveBeenCalled();
    // The engine specification is asked for by the editor, not by the load.
    expect(getLlamaCppEngineSpec).not.toHaveBeenCalled();
    expect(getVllmEngineSpec).not.toHaveBeenCalled();
  });

  it('shows the record without its source when the detail response carries none', async () => {
    await renderDetail(llamaCppRecord({ model_source: null, gguf_summary: null }));

    const source = within(section('Model Source'));
    expect(source.getByText('llama.cpp')).toBeInTheDocument();
    expect(source.getAllByText('N/A')).toHaveLength(3);
    expect(source.getByText('No files are stored on this model record')).toBeInTheDocument();
  });
});

describe('ModelDetail — the Fit_Check alert of a llama.cpp record when the page loads', () => {
  it('shows a success alert with the message of the finding for passed', async () => {
    await renderDetail(
      llamaCppRecord({
        engine_configuration: { ...ENGINE_CONFIGURATION, target_gpu_memory_mib: 24576 },
        fit_check: PASSED,
      })
    );

    const alerts = fitCheckAlerts();
    expect(alerts).toHaveLength(1);
    expect(alerts[0].type).toBe('success');
    expect(alerts[0].header).toBeNull();
    expect(alerts[0].text).toBe(PASSED_MESSAGE);
    expect(screen.queryByText('Fit check warnings')).toBeNull();
  });

  it('shows the warning alert with the message of the finding that does not fit for warnings', async () => {
    await renderDetail(
      llamaCppRecord({
        engine_configuration: { ...ENGINE_CONFIGURATION, target_gpu_memory_mib: 16384 },
        fit_check: WARNINGS,
      })
    );

    const alerts = fitCheckAlerts();
    expect(alerts).toHaveLength(1);
    expect(alerts[0].type).toBe('warning');
    expect(alerts[0].header).toBe('Fit check warnings');
    expect(alerts[0].text).toBe(WARNINGS_MESSAGE);
  });

  it('shows the info alert with the message of the result for unverified', async () => {
    await renderDetail(llamaCppRecord({ fit_check: UNVERIFIED }));

    const alerts = fitCheckAlerts();
    expect(alerts).toHaveLength(1);
    expect(alerts[0].type).toBe('info');
    expect(alerts[0].header).toBeNull();
    expect(alerts[0].text).toBe(UNVERIFIED_MESSAGE);
  });

  it.each([
    ['passed', PASSED],
    ['warnings', WARNINGS],
    ['unverified', UNVERIFIED],
  ])('shows the message and no table of terms for %s', async (_status, fitCheck) => {
    await renderDetail(llamaCppRecord({ fit_check: fitCheck }));

    const [alert] = fitCheckAlerts();
    for (const raw of RAW_TERMS) {
      expect(alert.text, `'${raw}' is not rendered`).not.toContain(raw);
    }
    expect(alert.wrapper.getElement().querySelector('table')).toBeNull();
  });

  it('hides the alert once it is dismissed', async () => {
    await renderDetail(llamaCppRecord({ fit_check: UNVERIFIED }));

    fitCheckAlerts()[0].wrapper.findDismissButton()!.click();

    await waitFor(() => expect(fitCheckAlerts()).toHaveLength(0));
  });

  it('shows no alert for a llama.cpp record whose detail response has no Fit_Check', async () => {
    await renderDetail(llamaCppRecord({ fit_check: undefined }));

    expect(hasSection('Engine Configuration')).toBe(true);
    expect(fitCheckAlerts()).toHaveLength(0);
  });
});

describe('ModelDetail — the engine configuration editor of a llama.cpp record', () => {
  it('edits against the llama.cpp endpoints, and the Fit_Check of the save takes the place of the loaded one', async () => {
    updateLlamaCppEngineConfiguration.mockResolvedValue({
      training_id: 'model-123',
      engine_configuration: { ...ENGINE_CONFIGURATION, target_gpu_memory_mib: 24576 },
      notice: NOTICE,
      fit_check: PASSED,
    });
    await renderDetail(llamaCppRecord({ fit_check: UNVERIFIED }));
    await openEditForm();

    // The record's own engine specification is asked for, and the loaded
    // alert stays while the form is open.
    expect(getLlamaCppEngineSpec).toHaveBeenCalledTimes(1);
    expect(getVllmEngineSpec).not.toHaveBeenCalled();
    expect(fitCheckAlerts().map((alert) => alert.text)).toEqual([UNVERIFIED_MESSAGE]);

    // The form is pre-filled with the stored values; a setting that is null
    // has an empty input that reads "not set".
    expect(engineFieldInput('ctx size').value).toBe('32768');
    expect(engineFieldInput('image min tokens').value).toBe('1024');
    expect(engineFieldInput('cache ram mib').value).toBe('2048');
    expect(engineFieldInput('image max tokens').value).toBe('');
    expect(engineFieldInput('target gpu memory mib').value).toBe('');
    expect(engineFieldInput('target gpu memory mib').placeholder).toBe('not set');
    expect(engineFieldInput('ctx size').placeholder).toBe('');
    expect(
      engineFormField('target gpu memory mib').findConstraint()?.getElement().textContent
    ).toBe(
      'Accepted range: null, or 1024 to 1048576 (default: not set). Leave the field empty for null.'
    );
    expect(engineFormField('ctx size').findConstraint()?.getElement().textContent).toBe(
      'Accepted range: 2048 to 1048576 (default: 32768)'
    );

    fireEvent.change(engineFieldInput('target gpu memory mib'), {
      target: { value: '24576' },
    });
    saveEdit();

    // Integers are sent as integers, and the setting that is still empty
    // as null, against the record's id.
    await waitFor(() =>
      expect(updateLlamaCppEngineConfiguration).toHaveBeenCalledWith('model-123', {
        ctx_size: 32768,
        image_min_tokens: 1024,
        image_max_tokens: null,
        cache_ram_mib: 2048,
        target_gpu_memory_mib: 24576,
      })
    );
    expect(updateVllmEngineConfiguration).not.toHaveBeenCalled();

    // The notice, and one Fit_Check alert: the one of the save.
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
    const alerts = fitCheckAlerts();
    expect(alerts).toHaveLength(1);
    expect(alerts[0].type).toBe('success');
    expect(alerts[0].text).toBe(PASSED_MESSAGE);

    // The display reflects the complete updated configuration.
    const display = within(section('Engine Configuration'));
    expect(display.getByText('24576')).toBeInTheDocument();
    expect(display.getAllByText('not set')).toHaveLength(1);
  });

  it('sends null for a setting that is emptied, and shows the unverified alert of the save', async () => {
    updateLlamaCppEngineConfiguration.mockResolvedValue({
      training_id: 'model-123',
      engine_configuration: ENGINE_CONFIGURATION,
      notice: NOTICE,
      fit_check: UNVERIFIED,
    });
    await renderDetail(
      llamaCppRecord({
        engine_configuration: {
          ...ENGINE_CONFIGURATION,
          image_max_tokens: 4096,
          target_gpu_memory_mib: 24576,
        },
        fit_check: PASSED,
      })
    );
    expect(fitCheckAlerts().map((alert) => alert.type)).toEqual(['success']);
    await openEditForm();
    expect(engineFieldInput('target gpu memory mib').value).toBe('24576');

    fireEvent.change(engineFieldInput('target gpu memory mib'), { target: { value: '' } });
    fireEvent.change(engineFieldInput('image max tokens'), { target: { value: '  ' } });
    fireEvent.change(engineFieldInput('ctx size'), { target: { value: '65536' } });
    saveEdit();

    await waitFor(() =>
      expect(updateLlamaCppEngineConfiguration).toHaveBeenCalledWith('model-123', {
        ctx_size: 65536,
        image_min_tokens: 1024,
        image_max_tokens: null,
        cache_ram_mib: 2048,
        target_gpu_memory_mib: null,
      })
    );
    await screen.findByText(NOTICE);
    const alerts = fitCheckAlerts();
    expect(alerts).toHaveLength(1);
    expect(alerts[0].type).toBe('info');
    expect(alerts[0].text).toBe(UNVERIFIED_MESSAGE);
  });

  it('shows the alert of a save after the loaded one was dismissed', async () => {
    updateLlamaCppEngineConfiguration.mockResolvedValue({
      training_id: 'model-123',
      engine_configuration: { ...ENGINE_CONFIGURATION, target_gpu_memory_mib: 16384 },
      notice: NOTICE,
      fit_check: WARNINGS,
    });
    await renderDetail(llamaCppRecord({ fit_check: UNVERIFIED }));
    fitCheckAlerts()[0].wrapper.findDismissButton()!.click();
    await waitFor(() => expect(fitCheckAlerts()).toHaveLength(0));

    await openEditForm();
    fireEvent.change(engineFieldInput('target gpu memory mib'), {
      target: { value: '16384' },
    });
    saveEdit();

    await screen.findByText('Fit check warnings');
    const alerts = fitCheckAlerts();
    expect(alerts).toHaveLength(1);
    expect(alerts[0].type).toBe('warning');
    expect(alerts[0].text).toBe(WARNINGS_MESSAGE);
  });

  it('renders the findings of a 400 next to their settings, and keeps the loaded alert', async () => {
    const { ApiError } = await import('../services/api');
    const CTX_REASON = "ctx_size 262144 is more than the model's trained context of 131072 tokens";
    const TARGET_REASON = 'target_gpu_memory_mib must be null or an integer from 1024 to 1048576';
    updateLlamaCppEngineConfiguration.mockRejectedValue(
      new ApiError('Engine configuration update validation failed', 400, undefined, {
        error: 'Engine configuration update validation failed',
        findings: [
          { field: 'engine_configuration.ctx_size', value: 262144, reason: CTX_REASON },
          {
            field: 'engine_configuration.target_gpu_memory_mib',
            value: '24 GB',
            reason: TARGET_REASON,
          },
        ],
      })
    );
    await renderDetail(llamaCppRecord({ fit_check: UNVERIFIED }));
    await openEditForm();

    fireEvent.change(engineFieldInput('ctx size'), { target: { value: '262144' } });
    fireEvent.change(engineFieldInput('cache ram mib'), { target: { value: '' } });
    fireEvent.change(engineFieldInput('target gpu memory mib'), {
      target: { value: '24 GB' },
    });
    saveEdit();

    // Text that is not an integer, and the empty input of a setting that
    // may not be null, are sent as they are, so that the API answers with
    // the finding for the setting.
    await waitFor(() =>
      expect(updateLlamaCppEngineConfiguration).toHaveBeenCalledWith('model-123', {
        ctx_size: 262144,
        image_min_tokens: 1024,
        image_max_tokens: null,
        cache_ram_mib: '',
        target_gpu_memory_mib: '24 GB',
      })
    );
    // (The wait is on the text: the form field wrapper marks the field
    // while it searches, which would wake a `waitFor` again and again.)
    await screen.findByText(CTX_REASON);
    expect(engineFormField('ctx size').findError()?.getElement().textContent).toBe(CTX_REASON);
    expect(
      engineFormField('target gpu memory mib').findError()?.getElement().textContent
    ).toBe(TARGET_REASON);
    expect(engineFormField('image min tokens').findError()).toBeNull();
    expect(
      screen.getByText('The update failed validation. Fix the highlighted fields and retry.')
    ).toBeInTheDocument();

    // The record's Fit_Check is still the loaded one, and the stored values
    // show again after the edit is cancelled.
    expect(fitCheckAlerts().map((alert) => alert.text)).toEqual([UNVERIFIED_MESSAGE]);
    fireEvent.click(
      within(section('Engine Configuration')).getByRole('button', { name: 'Cancel' })
    );
    expect(within(section('Engine Configuration')).getByText('32768')).toBeInTheDocument();
  });

  it('still sends null for a stored null when the engine specification is unavailable', async () => {
    getLlamaCppEngineSpec.mockRejectedValue(new Error('unavailable'));
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
    updateLlamaCppEngineConfiguration.mockResolvedValue({
      training_id: 'model-123',
      engine_configuration: { ...ENGINE_CONFIGURATION, cache_ram_mib: 4096 },
      notice: NOTICE,
      fit_check: UNVERIFIED,
    });
    await renderDetail(llamaCppRecord());
    // Without the specification the stored settings render as plain inputs.
    await openEditForm('ctx size');
    expect(engineFieldInput('image max tokens').placeholder).toBe('not set');
    expect(engineFormField('ctx size').findConstraint()).toBeNull();

    fireEvent.change(engineFieldInput('cache ram mib'), { target: { value: '4096' } });
    saveEdit();

    await waitFor(() =>
      expect(updateLlamaCppEngineConfiguration).toHaveBeenCalledWith('model-123', {
        ctx_size: 32768,
        image_min_tokens: 1024,
        image_max_tokens: null,
        cache_ram_mib: 4096,
        target_gpu_memory_mib: null,
      })
    );
    consoleError.mockRestore();
  });
});

describe('ModelDetail — a vLLM record is rendered as before (Requirement 15.1)', () => {
  it('shows no Fit_Check alert when the page loads, and no llama.cpp section', async () => {
    await renderDetail(vllmRecord);

    expect(hasSection('Engine Configuration')).toBe(true);
    expect(createWrapper(section('Engine Configuration')).findAllAlerts()).toHaveLength(0);
    expect(within(section('Model Information')).getByText('LLM (vLLM)')).toBeInTheDocument();
    expect(screen.queryByText('LLM (llama.cpp)')).toBeNull();
    expect(hasSection('Model Source')).toBe(false);
    expect(hasSection('Supported Architectures')).toBe(true);
    expect(screen.getByTestId('vllm-publish-stub')).toBeInTheDocument();
    expect(getLlamaCppEngineSpec).not.toHaveBeenCalled();
  });

  it('shows no alert on load even when a vLLM detail response carried a Fit_Check', async () => {
    // The backend adds `fit_check` for llama.cpp records only. Should a
    // vLLM detail ever carry one, the vLLM alert is still the save's alone.
    await renderDetail({ ...vllmRecord, fit_check: WARNINGS });

    expect(createWrapper(section('Engine Configuration')).findAllAlerts()).toHaveLength(0);
    expect(screen.queryByText('Fit check warnings')).toBeNull();
  });

  it('edits against the vLLM endpoints and shows its alert after the save alone', async () => {
    const FIT_MESSAGE = 'arm64_jp6: the model does not fit the budget.';
    updateVllmEngineConfiguration.mockResolvedValue({
      training_id: 'training-456',
      engine_configuration: { ...vllmRecord.engine_configuration, max_model_len: 16384 },
      notice: NOTICE,
      fit_check: {
        status: 'warnings',
        estimate: { total_bytes: 15300000000, method: 'safetensors_index', detail: '' },
        findings: [
          {
            arch: 'arm64_jp6',
            fits: false,
            budget_bytes: 27381323366,
            required_bytes: 16373741824,
            message: FIT_MESSAGE,
          },
        ],
      },
    });
    await renderDetail(vllmRecord);
    await openEditForm('gpu memory utilization');
    expect(getVllmEngineSpec).toHaveBeenCalledTimes(1);
    expect(getLlamaCppEngineSpec).not.toHaveBeenCalled();
    // No vLLM setting may be null: no input reads "not set".
    expect(engineFieldInput('max model len').placeholder).toBe('');
    expect(
      engineFormField('gpu memory utilization').findConstraint()?.getElement().textContent
    ).toBe('Accepted range: (0, 1] (default: 0.5)');

    fireEvent.change(engineFieldInput('max model len'), { target: { value: '16384' } });
    saveEdit();

    await waitFor(() =>
      expect(updateVllmEngineConfiguration).toHaveBeenCalledWith('training-456', {
        dtype: 'bfloat16',
        gpu_memory_utilization: 0.35,
        max_model_len: 16384,
      })
    );
    expect(updateLlamaCppEngineConfiguration).not.toHaveBeenCalled();
    await screen.findByText('Fit check warnings');
    const alerts = fitCheckAlerts();
    expect(alerts).toHaveLength(1);
    expect(alerts[0].type).toBe('warning');
    expect(alerts[0].text).toBe(FIT_MESSAGE);

    // Starting the next edit clears the vLLM alert, as before.
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    await screen.findByText('gpu memory utilization');
    expect(createWrapper(section('Engine Configuration')).findAllAlerts()).toHaveLength(0);
  });
});
