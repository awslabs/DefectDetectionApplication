/**
 * Component tests for the engine choice of the Register LLM form
 * (llamacpp-engine-support, Requirements 10.8 and 15.1):
 *
 * - the form opens with vLLM chosen, and the vLLM branch shows and sends
 *   what it did before the engine choice;
 * - choosing llama.cpp shows the repository ID, the optional revision, the
 *   model file with its hint for a split model and the optional projector
 *   file, with the settings of the llama.cpp engine specification, which is
 *   asked for once, when llama.cpp is first chosen;
 * - the llama.cpp branch sends the four source fields and the settings,
 *   with `null` for an empty setting that may be null;
 * - each finding of a rejected registration is shown next to its field,
 *   and the message of a 503 in the page's alert;
 * - the three llama.cpp calls of the API client reach their routes. The
 *   pages are tested against a mocked client, so this is where the routes
 *   and the bodies of the calls are held.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import RegisterLlm, { engineSettingText, toLlamaCppEngineJsonValue } from './RegisterLlm';
import { getConfig } from '../config';
// Type-only import: erased at runtime, so the module mock below still applies.
import type { LlamaCppEngineSpec } from '../services/api';

// ------------------------------------------------------------------ mocks

const {
  listUseCases,
  getVllmEngineSpec,
  registerVllmModel,
  getLlamaCppEngineSpec,
  registerLlamaCppModel,
  navigate,
} = vi.hoisted(() => ({
  listUseCases: vi.fn(),
  getVllmEngineSpec: vi.fn(),
  registerVllmModel: vi.fn(),
  getLlamaCppEngineSpec: vi.fn(),
  registerLlamaCppModel: vi.fn(),
  navigate: vi.fn(),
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
      listUseCases,
      getVllmEngineSpec,
      registerVllmModel,
      getLlamaCppEngineSpec,
      registerLlamaCppModel,
    },
  };
});

vi.mock('react-router-dom', () => ({
  useNavigate: () => navigate,
}));

// The real API client, which one case below loads, refreshes a session
// through Amplify on a 401 alone.
vi.mock('aws-amplify/auth', () => ({ fetchAuthSession: vi.fn() }));

// The bucket notice belongs to a refused S3 artifact of the vLLM branch and
// carries its own API calls.
vi.mock('../components/BucketNotAllowedNotice', () => ({
  default: () => <div data-testid="bucket-notice" />,
}));

// -------------------------------------------------------------- fixtures

const USE_CASES = [
  { usecase_id: 'usecase-1', name: 'Line 1', account_id: '123456789012' },
];

/** The vLLM engine specification: one setting of every kind of input. */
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
      range: '(0.0, 1.0]',
      description: 'Fraction of GPU memory vLLM may use',
    },
    max_model_len: {
      default: 4096,
      type: 'integer',
      range: '>= 1',
      description: 'Maximum sequence length',
    },
    enforce_eager: {
      default: true,
      type: 'boolean',
      description: 'Disable CUDA graphs',
    },
    limit_mm_per_prompt: {
      default: { image: 1 },
      type: 'object',
      accepted_keys: ['image', 'video'],
      description: 'Multimodal items per prompt',
    },
  },
  source: {
    description: '',
    huggingface_model_id: { type: 'string', format: '', example: '' },
    s3_model_artifact: { type: 'string', format: '', example: '' },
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

const VLLM_TITLE = 'Register LLM (vLLM)';
const VLLM_DESCRIPTION =
  'Register a large language model served on-device through the Triton vLLM backend. Registered LLMs skip labeling and training and are publish-eligible immediately.';
const LLAMACPP_TITLE = 'Register LLM (llama.cpp)';

const VLLM_FIELDS = ['Model Source', 'Hugging Face Model ID'];
const LLAMACPP_FIELDS = [
  'Hugging Face Repository ID',
  'Revision (optional)',
  'Model File',
  'Projector File (optional)',
];

const FAILED_VALIDATION = 'Registration failed validation. Fix the highlighted fields and retry.';

// --------------------------------------------------------------- helpers

const body = () => createWrapper(document.body);

function findFormField(label: string) {
  return body()
    .findAllFormFields()
    .find((ff) => ff.findLabel()?.getElement().textContent?.trim() === label);
}

/** A form field of the page, located by its rendered label. */
function formField(label: string) {
  const field = findFormField(label);
  expect(field, `form field '${label}' should render`).toBeDefined();
  return field!;
}

function fieldInput(label: string): HTMLInputElement {
  const input = formField(label).getElement().querySelector('input');
  expect(input, `form field '${label}' should carry an input`).not.toBeNull();
  return input as HTMLInputElement;
}

function setField(label: string, value: string) {
  fireEvent.change(fieldInput(label), { target: { value } });
}

/**
 * The error text of a form field. Not for the callback of a `waitFor`: the
 * wrapper marks the field while it searches, each mark wakes `waitFor`
 * again, and an expectation that never holds would spin instead of failing.
 * Wait for the text with `findByText` first.
 */
function fieldError(label: string): string | null {
  return formField(label).findError()?.getElement().textContent ?? null;
}

function fieldConstraint(label: string): string | null {
  return formField(label).findConstraint()?.getElement().textContent ?? null;
}

function engineRadio(value: 'vllm' | 'llamacpp'): HTMLInputElement {
  const input = formField('Engine').findControl()!.findRadioGroup()!.findInputByValue(value);
  expect(input, `the engine choice '${value}' should render`).not.toBeNull();
  return input!.getElement();
}

function chooseEngine(value: 'vllm' | 'llamacpp') {
  fireEvent.click(engineRadio(value));
}

/** Choose llama.cpp and wait for the settings of its engine specification. */
async function chooseLlamaCpp() {
  chooseEngine('llamacpp');
  await waitFor(() => expect(findFormField('ctx size')).toBeDefined());
}

function title(): string {
  return body().findContainer()!.findHeader()!.findHeader()!.findHeadingText().getElement()
    .textContent as string;
}

function description(): string {
  return body().findContainer()!.findHeader()!.findHeader()!.findDescription()!.getElement()
    .textContent as string;
}

/** Fill in what every registration needs: the use case and the name. */
function fillCommonFields() {
  const select = formField('Use Case').findControl()!.findSelect()!;
  select.openDropdown();
  select.selectOptionByValue('usecase-1');
  setField('Model Name', 'plant-qa-llm');
}

function register() {
  fireEvent.click(screen.getByRole('button', { name: 'Register LLM' }));
}

/** Render the form and wait for its load: the use cases and the vLLM settings. */
async function renderForm() {
  render(<RegisterLlm />);
  await waitFor(() => expect(findFormField('gpu memory utilization')).toBeDefined());
}

/** A 400 of the API with a list of findings, as `request` throws it. */
async function rejection(findings: Array<{ field: string; value: unknown; reason: string }>) {
  const { ApiError } = await import('../services/api');
  const error = 'llama.cpp model registration validation failed';
  return new ApiError(error, 400, undefined, { error, findings });
}

/**
 * The page goes to the model's detail page two seconds after a
 * registration. Let those two seconds pass, and more.
 */
async function passNavigationDelay() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3000);
  });
}

beforeEach(() => {
  listUseCases.mockResolvedValue({ usecases: USE_CASES });
  getVllmEngineSpec.mockResolvedValue(VLLM_ENGINE_SPEC);
  getLlamaCppEngineSpec.mockResolvedValue(LLAMACPP_ENGINE_SPEC);
  // The page's navigation timer is a fake one, so that no test leaves it
  // running. shouldAdvanceTime keeps waitFor and promise resolution working.
  vi.useFakeTimers({ shouldAdvanceTime: true });
  // jsdom has no window.scrollTo; the form calls it to show its alert.
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

// ------------------------------------------------------------------ tests

describe('RegisterLlm — the engine choice (Requirement 10.8)', () => {
  it('offers the two engines and opens with vLLM chosen and the vLLM form', async () => {
    await renderForm();

    const labels = formField('Engine')
      .findControl()!
      .findRadioGroup()!
      .findButtons()
      .map((button) => button.findLabel().getElement().textContent);
    expect(labels).toEqual([
      'vLLM (JetPack 6, JetPack 7 and arm64 NVIDIA)',
      'llama.cpp (x86 NVIDIA)',
    ]);
    expect(engineRadio('vllm').checked).toBe(true);
    expect(engineRadio('llamacpp').checked).toBe(false);

    expect(title()).toBe(VLLM_TITLE);
    expect(description()).toBe(VLLM_DESCRIPTION);
    for (const label of VLLM_FIELDS) {
      expect(findFormField(label), `'${label}' is shown`).toBeDefined();
    }
    for (const label of LLAMACPP_FIELDS) {
      expect(findFormField(label), `'${label}' is not shown`).toBeUndefined();
    }
    // The page loads as before: the llama.cpp specification is not asked for.
    expect(getVllmEngineSpec).toHaveBeenCalledTimes(1);
    expect(getLlamaCppEngineSpec).not.toHaveBeenCalled();
  });

  it('shows the llama.cpp fields when llama.cpp is chosen, and asks for its engine specification once', async () => {
    await renderForm();
    await chooseLlamaCpp();

    expect(engineRadio('llamacpp').checked).toBe(true);
    expect(title()).toBe(LLAMACPP_TITLE);
    expect(description()).toContain('llama.cpp');
    expect(description()).not.toContain('vLLM');
    for (const label of LLAMACPP_FIELDS) {
      expect(findFormField(label), `'${label}' is shown`).toBeDefined();
    }
    for (const label of VLLM_FIELDS) {
      expect(findFormField(label), `'${label}' is not shown`).toBeUndefined();
    }
    // The hint of the model file: the first shard of a split model.
    expect(fieldConstraint('Model File')).toBe(
      'For a split model, enter its first shard (the file that ends in -00001-of-000NN.gguf); the other shards are found from it'
    );
    expect(fieldConstraint('Revision (optional)')).toBe('Default: main');

    // What was typed for an engine is kept while the other one is chosen,
    // and the specification is asked for the first time only.
    setField('Hugging Face Repository ID', 'example-org/example-model-GGUF');
    chooseEngine('vllm');
    expect(title()).toBe(VLLM_TITLE);
    expect(findFormField('Hugging Face Repository ID')).toBeUndefined();
    expect(findFormField('gpu memory utilization')).toBeDefined();
    expect(findFormField('ctx size')).toBeUndefined();
    chooseEngine('llamacpp');
    expect(fieldInput('Hugging Face Repository ID').value).toBe(
      'example-org/example-model-GGUF'
    );
    expect(findFormField('ctx size')).toBeDefined();
    expect(findFormField('gpu memory utilization')).toBeUndefined();
    expect(getLlamaCppEngineSpec).toHaveBeenCalledTimes(1);
    expect(getVllmEngineSpec).toHaveBeenCalledTimes(1);
  });

  it('renders the settings of the llama.cpp engine specification, with "not set" for a default of null', async () => {
    await renderForm();
    await chooseLlamaCpp();

    expect(fieldInput('ctx size').value).toBe('32768');
    expect(fieldConstraint('ctx size')).toBe('Accepted range: 2048 to 1048576 (default: 32768)');
    expect(fieldInput('ctx size').placeholder).toBe('');
    expect(fieldInput('image min tokens').value).toBe('1024');
    expect(fieldInput('cache ram mib').value).toBe('2048');

    // A setting that may be null starts empty, and its input says so.
    expect(fieldInput('image max tokens').value).toBe('');
    expect(fieldInput('image max tokens').placeholder).toBe('not set');
    expect(fieldConstraint('image max tokens')).toBe(
      'Accepted range: null, or image_min_tokens to 16384 (default: not set). Leave the field empty for null.'
    );
    expect(fieldInput('target gpu memory mib').value).toBe('');
    expect(fieldConstraint('target gpu memory mib')).toBe(
      'Accepted range: null, or 1024 to 1048576 (default: not set). Leave the field empty for null.'
    );
    expect(
      formField('target gpu memory mib').findDescription()?.getElement().textContent
    ).toBe('Memory of the GPU the model is sized for, in MiB');
  });
});

describe('RegisterLlm — the vLLM branch is the form of before (Requirement 15.1)', () => {
  it('sends the vLLM registration with the source and the typed settings', async () => {
    registerVllmModel.mockResolvedValue({
      training_id: 'training-vllm',
      publish_eligible: true,
      labeling_steps: 0,
      training_steps: 0,
    });
    await renderForm();
    fillCommonFields();
    setField('Hugging Face Model ID', 'example-org/example-model');
    setField('max model len', '8192');
    register();

    await waitFor(() => expect(registerVllmModel).toHaveBeenCalledTimes(1));
    expect(registerVllmModel).toHaveBeenCalledWith({
      usecase_id: 'usecase-1',
      model_name: 'plant-qa-llm',
      model_version: '1.0',
      huggingface_model_id: 'example-org/example-model',
      engine_configuration: {
        dtype: 'auto',
        gpu_memory_utilization: 0.5,
        max_model_len: 8192,
        enforce_eager: true,
        limit_mm_per_prompt: { image: 1 },
      },
    });
    expect(registerLlamaCppModel).not.toHaveBeenCalled();
    expect(
      await screen.findByText(
        'LLM registered successfully and is eligible for publish. Model ID: training-vllm'
      )
    ).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
    await passNavigationDelay();
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith('/models/training-vllm');
  });

  it('shows the findings of a rejected vLLM registration at the vLLM fields', async () => {
    const { ApiError } = await import('../services/api');
    const SOURCE_REASON =
      'exactly one source is required: provide either huggingface_model_id or s3_model_artifact';
    const LEN_REASON = 'max_model_len must be an integer >= 1';
    registerVllmModel.mockRejectedValue(
      new ApiError('vLLM model registration validation failed', 400, undefined, {
        error: 'vLLM model registration validation failed',
        findings: [
          {
            field: 'huggingface_model_id | s3_model_artifact',
            value: null,
            reason: SOURCE_REASON,
          },
          { field: 'engine_configuration.max_model_len', value: 0, reason: LEN_REASON },
        ],
      })
    );
    await renderForm();
    fillCommonFields();
    setField('max model len', '0');
    register();

    await screen.findByText(SOURCE_REASON);
    expect(fieldError('Model Source')).toBe(SOURCE_REASON);
    // No source was typed, so none is sent, and the setting is sent as typed.
    expect(registerVllmModel).toHaveBeenCalledWith({
      usecase_id: 'usecase-1',
      model_name: 'plant-qa-llm',
      model_version: '1.0',
      engine_configuration: {
        dtype: 'auto',
        gpu_memory_utilization: 0.5,
        max_model_len: 0,
        enforce_eager: true,
        limit_mm_per_prompt: { image: 1 },
      },
    });
    expect(fieldError('max model len')).toBe(LEN_REASON);
    expect(fieldError('Model Name')).toBeNull();
    expect(body().findExpandableSection()!.findExpandedContent()).not.toBeNull();
    expect(screen.getByText(FAILED_VALIDATION)).toBeInTheDocument();
    await passNavigationDelay();
    expect(navigate).not.toHaveBeenCalled();
  });
});

describe('RegisterLlm — the llama.cpp branch (Requirements 10.1, 10.8)', () => {
  it('sends the four source fields and the settings, with null for an empty setting that may be null', async () => {
    registerLlamaCppModel.mockResolvedValue({
      training_id: 'training-llamacpp',
      publish_eligible: true,
      model_source: {},
      fit_check: {},
    });
    await renderForm();
    await chooseLlamaCpp();
    fillCommonFields();
    setField('Hugging Face Repository ID', ' example-org/example-model-GGUF ');
    setField('Revision (optional)', 'v1.0');
    setField('Model File', 'example-model-Q4_K_M-00001-of-00003.gguf');
    setField('Projector File (optional)', 'mmproj-example-model-Q8_0.gguf');
    setField('Description', 'A GGUF model');
    register();

    await waitFor(() => expect(registerLlamaCppModel).toHaveBeenCalledTimes(1));
    expect(registerLlamaCppModel).toHaveBeenCalledWith({
      usecase_id: 'usecase-1',
      model_name: 'plant-qa-llm',
      model_version: '1.0',
      huggingface_repo: 'example-org/example-model-GGUF',
      revision: 'v1.0',
      model_file: 'example-model-Q4_K_M-00001-of-00003.gguf',
      mmproj_file: 'mmproj-example-model-Q8_0.gguf',
      engine_configuration: {
        ctx_size: 32768,
        image_min_tokens: 1024,
        image_max_tokens: null,
        cache_ram_mib: 2048,
        target_gpu_memory_mib: null,
      },
      description: 'A GGUF model',
    });
    expect(registerVllmModel).not.toHaveBeenCalled();
    expect(
      await screen.findByText('LLM registered successfully. Model ID: training-llamacpp')
    ).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
    await passNavigationDelay();
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith('/models/training-llamacpp');
  });

  it('leaves out an empty optional field, and sends each setting as it was typed', async () => {
    registerLlamaCppModel.mockResolvedValue({ training_id: 'training-llamacpp' });
    await renderForm();
    await chooseLlamaCpp();
    fillCommonFields();
    setField('Hugging Face Repository ID', 'example-org/example-model-GGUF');
    setField('Model File', 'example-model-Q4_K_M.gguf');
    setField('ctx size', '65536');
    setField('image min tokens', 'many');
    setField('image max tokens', '4096');
    setField('cache ram mib', '');
    setField('target gpu memory mib', ' 24576 ');
    register();

    await waitFor(() => expect(registerLlamaCppModel).toHaveBeenCalledTimes(1));
    // No revision, no projector file and no description: the API applies
    // its defaults to a key that is absent. An integer is sent as one. Text
    // that is not an integer, and the empty input of a setting that may not
    // be null, are sent as they are, for the API to answer with a finding.
    expect(registerLlamaCppModel).toHaveBeenCalledWith({
      usecase_id: 'usecase-1',
      model_name: 'plant-qa-llm',
      model_version: '1.0',
      huggingface_repo: 'example-org/example-model-GGUF',
      model_file: 'example-model-Q4_K_M.gguf',
      engine_configuration: {
        ctx_size: 65536,
        image_min_tokens: 'many',
        image_max_tokens: 4096,
        cache_ram_mib: '',
        target_gpu_memory_mib: 24576,
      },
    });
  });

  it('registers without settings when the engine specification is unavailable', async () => {
    getLlamaCppEngineSpec.mockRejectedValue(new Error('unavailable'));
    registerLlamaCppModel.mockResolvedValue({ training_id: 'training-llamacpp' });
    await renderForm();
    chooseEngine('llamacpp');

    expect(
      await screen.findByText('Failed to load the llama.cpp engine settings specification')
    ).toBeInTheDocument();
    expect(findFormField('ctx size')).toBeUndefined();
    fillCommonFields();
    setField('Hugging Face Repository ID', 'example-org/example-model-GGUF');
    setField('Model File', 'example-model-Q4_K_M.gguf');
    register();

    await waitFor(() => expect(registerLlamaCppModel).toHaveBeenCalledTimes(1));
    expect(registerLlamaCppModel).toHaveBeenCalledWith({
      usecase_id: 'usecase-1',
      model_name: 'plant-qa-llm',
      model_version: '1.0',
      huggingface_repo: 'example-org/example-model-GGUF',
      model_file: 'example-model-Q4_K_M.gguf',
    });
  });

  it('shows each returned finding next to its field', async () => {
    const NAME_REASON =
      'the name derived from model_name for component and directory names must start with a letter or a digit';
    const PRIVATE_REASON =
      'the repository example-org/example-model-GGUF is private on Hugging Face; a llama.cpp model is registered only from a public repository that is not gated';
    const GATED_REASON =
      'the repository example-org/example-model-GGUF is gated on Hugging Face; a llama.cpp model is registered only from a public repository that is not gated';
    const REVISION_REASON = 'revision must not contain ".."';
    const SHARD_2_REASON =
      'the shard example-model-Q4_K_M-00002-of-00003.gguf of the split model is not in example-org/example-model-GGUF at the revision main';
    const SHARD_3_REASON =
      'the shard example-model-Q4_K_M-00003-of-00003.gguf of the split model is not in example-org/example-model-GGUF at the revision main';
    const MMPROJ_REASON = 'mmproj_file must end in .gguf';
    const CTX_REASON =
      'with a vision projector, ctx_size must be at least image_min_tokens plus 1024, which is 2048';
    registerLlamaCppModel.mockRejectedValue(
      await rejection([
        { field: 'model_name', value: '-plant', reason: NAME_REASON },
        { field: 'huggingface_repo', value: 'x', reason: PRIVATE_REASON },
        { field: 'huggingface_repo', value: 'x', reason: GATED_REASON },
        { field: 'revision', value: '..', reason: REVISION_REASON },
        { field: 'model_file', value: 'x', reason: SHARD_2_REASON },
        { field: 'model_file', value: 'x', reason: SHARD_3_REASON },
        { field: 'mmproj_file', value: 'x', reason: MMPROJ_REASON },
        { field: 'engine_configuration.ctx_size', value: 1024, reason: CTX_REASON },
      ])
    );
    await renderForm();
    await chooseLlamaCpp();
    fillCommonFields();
    register();

    await screen.findByText(NAME_REASON);
    expect(fieldError('Model Name')).toBe(NAME_REASON);
    // The required source fields were left empty: they are not sent, and
    // the API answers with the findings.
    expect(registerLlamaCppModel).toHaveBeenCalledWith({
      usecase_id: 'usecase-1',
      model_name: 'plant-qa-llm',
      model_version: '1.0',
      engine_configuration: {
        ctx_size: 32768,
        image_min_tokens: 1024,
        image_max_tokens: null,
        cache_ram_mib: 2048,
        target_gpu_memory_mib: null,
      },
    });
    expect(fieldError('Revision (optional)')).toBe(REVISION_REASON);
    expect(fieldError('Projector File (optional)')).toBe(MMPROJ_REASON);
    expect(fieldError('ctx size')).toBe(CTX_REASON);
    // A field with two findings shows both reasons, one line for each.
    const repository = formField('Hugging Face Repository ID').findError()!.getElement();
    expect(repository.textContent).toBe(PRIVATE_REASON + GATED_REASON);
    expect(repository.querySelectorAll('br')).toHaveLength(1);
    const modelFile = formField('Model File').findError()!.getElement();
    expect(modelFile.textContent).toBe(SHARD_2_REASON + SHARD_3_REASON);
    expect(modelFile.querySelectorAll('br')).toHaveLength(1);
    // The fields without a finding have no error, the settings section is
    // open, and the alert points at the fields.
    expect(fieldError('Use Case')).toBeNull();
    expect(fieldError('Model Version')).toBeNull();
    expect(fieldError('Description')).toBeNull();
    expect(fieldError('cache ram mib')).toBeNull();
    expect(body().findExpandableSection()!.findExpandedContent()).not.toBeNull();
    expect(screen.getByText(FAILED_VALIDATION)).toBeInTheDocument();
    expect(screen.queryByText(/LLM registered successfully/)).toBeNull();
    await passNavigationDelay();
    expect(navigate).not.toHaveBeenCalled();

    // Typing in a field takes its finding away, and no other.
    setField('Model Name', 'plant-qa-llm-2');
    expect(fieldError('Model Name')).toBeNull();
    setField('ctx size', '4096');
    expect(fieldError('ctx size')).toBeNull();
    expect(fieldError('Revision (optional)')).toBe(REVISION_REASON);

    // The findings belong to the engine they were returned for.
    chooseEngine('vllm');
    expect(fieldError('Model Name')).toBeNull();
    chooseEngine('llamacpp');
    expect(fieldError('Revision (optional)')).toBeNull();
    expect(fieldError('Projector File (optional)')).toBeNull();
  });

  it('shows a finding on the use case, the version and the description at their fields', async () => {
    registerLlamaCppModel.mockRejectedValue(
      await rejection([
        { field: 'usecase_id', value: 7, reason: 'usecase_id must be a non-empty string' },
        { field: 'model_version', value: 7, reason: 'model_version must be a non-empty string' },
        { field: 'description', value: 7, reason: 'description must be a string' },
      ])
    );
    await renderForm();
    await chooseLlamaCpp();
    fillCommonFields();
    register();

    await screen.findByText('usecase_id must be a non-empty string');
    expect(fieldError('Use Case')).toBe('usecase_id must be a non-empty string');
    expect(fieldError('Model Version')).toBe('model_version must be a non-empty string');
    expect(fieldError('Description')).toBe('description must be a string');
    expect(screen.getByText(FAILED_VALIDATION)).toBeInTheDocument();
  });

  it('names a finding in the alert when the form has no field for it', async () => {
    const CTX_REASON = "ctx_size 32768 is more than the model's trained context of 8192 tokens";
    getLlamaCppEngineSpec.mockRejectedValue(new Error('unavailable'));
    registerLlamaCppModel.mockRejectedValue(
      await rejection([
        { field: 'model_file', value: 'x', reason: 'model_file must end in .gguf' },
        { field: 'engine_configuration.ctx_size', value: 32768, reason: CTX_REASON },
      ])
    );
    await renderForm();
    chooseEngine('llamacpp');
    await screen.findByText('Failed to load the llama.cpp engine settings specification');
    fillCommonFields();
    setField('Model File', 'example-model-Q4_K_M.bin');
    register();

    // Without the engine specification the form shows no setting, so the
    // finding on one is named in the alert. The other is at its field.
    expect(
      await screen.findByText(
        `Registration failed validation: engine_configuration.ctx_size: ${CTX_REASON}`
      )
    ).toBeInTheDocument();
    expect(fieldError('Model File')).toBe('model_file must end in .gguf');
  });

  it('shows the message of a 503 in the alert, and highlights no field', async () => {
    const { ApiError } = await import('../services/api');
    const MESSAGE =
      'Hugging Face could not be reached. No model was registered; try again later.';
    registerLlamaCppModel.mockRejectedValue(
      new ApiError(MESSAGE, 503, undefined, { error: MESSAGE })
    );
    await renderForm();
    await chooseLlamaCpp();
    fillCommonFields();
    setField('Hugging Face Repository ID', 'example-org/example-model-GGUF');
    setField('Model File', 'example-model-Q4_K_M.gguf');
    register();

    expect(await screen.findByText(MESSAGE)).toBeInTheDocument();
    for (const label of ['Model Name', ...LLAMACPP_FIELDS]) {
      expect(fieldError(label), `'${label}' has no error`).toBeNull();
    }
    expect(screen.queryByTestId('bucket-notice')).toBeNull();
    await passNavigationDelay();
    expect(navigate).not.toHaveBeenCalled();
  });
});

describe('the llama.cpp calls of the API client', () => {
  it('reach the three llama.cpp routes with their methods and bodies', async () => {
    const { apiService } =
      await vi.importActual<typeof import('../services/api')>('../services/api');
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => ({
      ok: true,
      status: 200,
      json: async () => ({}),
    }));
    vi.stubGlobal('fetch', fetchMock);
    const registration = {
      usecase_id: 'usecase-1',
      model_name: 'plant-qa-llm',
      model_version: '1.0',
      huggingface_repo: 'example-org/example-model-GGUF',
      revision: 'main',
      model_file: 'example-model-Q4_K_M.gguf',
      mmproj_file: 'mmproj-example-model-Q8_0.gguf',
      engine_configuration: { ctx_size: 65536, target_gpu_memory_mib: null },
      description: 'A GGUF model',
    };

    await apiService.registerLlamaCppModel(registration);
    await apiService.getLlamaCppEngineSpec();
    await apiService.updateLlamaCppEngineConfiguration('training-1', {
      ctx_size: 65536,
      target_gpu_memory_mib: null,
    });

    const calls = fetchMock.mock.calls.map(([input, init]) => ({
      route: String(input).slice(getConfig().apiUrl.length),
      method: init?.method ?? 'GET',
      body: typeof init?.body === 'string' ? JSON.parse(init.body) : undefined,
    }));
    expect(calls).toEqual([
      { route: '/models/llamacpp', method: 'POST', body: registration },
      { route: '/models/llamacpp/engine-spec', method: 'GET', body: undefined },
      {
        route: '/models/llamacpp/training-1/engine-configuration',
        method: 'PUT',
        // The settings are wrapped, as the vLLM call sends them.
        body: { engine_configuration: { ctx_size: 65536, target_gpu_memory_mib: null } },
      },
    ]);
    for (const [input] of fetchMock.mock.calls) {
      expect(String(input).startsWith(getConfig().apiUrl)).toBe(true);
    }
  });
});

describe('the values of a llama.cpp setting', () => {
  it('sends an integer as an integer, and other text as it was typed', () => {
    expect(toLlamaCppEngineJsonValue(false, '32768')).toBe(32768);
    expect(toLlamaCppEngineJsonValue(true, ' 24576 ')).toBe(24576);
    expect(toLlamaCppEngineJsonValue(false, '0')).toBe(0);
    expect(toLlamaCppEngineJsonValue(false, '24 GB')).toBe('24 GB');
    expect(toLlamaCppEngineJsonValue(true, '1.5')).toBe('1.5');
    expect(toLlamaCppEngineJsonValue(true, 'null')).toBe('null');
  });

  it('sends null for an empty input of a setting that may be null, and of no other', () => {
    expect(toLlamaCppEngineJsonValue(true, '')).toBeNull();
    expect(toLlamaCppEngineJsonValue(true, '   ')).toBeNull();
    expect(toLlamaCppEngineJsonValue(false, '')).toBe('');
    expect(toLlamaCppEngineJsonValue(false, '   ')).toBe('   ');
  });

  it('reads "not set" for null and renders every other value as before', () => {
    expect(engineSettingText(null)).toBe('not set');
    expect(engineSettingText(0)).toBe('0');
    expect(engineSettingText(32768)).toBe('32768');
    expect(engineSettingText('auto')).toBe('auto');
    expect(engineSettingText(false)).toBe('false');
    expect(engineSettingText({ image: 1 })).toBe('{"image":1}');
  });
});
