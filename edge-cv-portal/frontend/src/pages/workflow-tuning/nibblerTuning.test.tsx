/**
 * The workflow tuning pages for a Nibbler Inference node
 * (nibbler-workflow-tuning, tasks 8.3 and 8.4 — Requirements 4.9, 7.1, 7.3,
 * 7.4, 7.5, 7.9 and 9.5).
 *
 * For a `nibbler_inference` node: the type label of the overview; the
 * Candidates tab's `Prompt template` label, its thinking field with the
 * levels the node view names, `reasoningEffort` in the bodies of save and
 * duplicate, the thinking level and the thinking warning in the preview,
 * and the starter template, which keeps the node's default token budget;
 * the Score runs tab's device picker and its texts; the Apply tab's texts,
 * which name four settings.
 *
 * For a `bedrock_inference` node and an `llm_inference` node, as the
 * unchanged side: no thinking field, request bodies without
 * `reasoningEffort`, the starter template's 512 tokens, and the texts those
 * pages had before the feature.
 *
 * No AWS and no network: `apiService` and `useNavigate` are mocked.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { nodeTypeLabel } from './AnomalyTuningOverview';
import ApplyTab, {
  NIBBLER_NOT_DEPLOYED_NOTE,
  NOT_DEPLOYED_NOTE,
} from './ApplyTab';
import CandidatesTab from './CandidatesTab';
import ScoreRunsTab, {
  NIBBLER_DEVICE_DESCRIPTION,
  NIBBLER_SCORE_RUN_DESCRIPTION,
} from './ScoreRunsTab';
import {
  DEFAULT_MAX_TOKENS,
  INSTRUCTION_SEPARATOR,
  STARTER_CANDIDATE,
  VERDICT_INSTRUCTION,
  projectMaxTokens,
  thinkingDraftWarning,
} from './promptPreview';
import type {
  CandidatePreviewResponse,
  LabelCounts,
  ScoreRunView,
  ScoreSummary,
  TuningCandidate,
  TuningNodeView,
  TuningSession,
} from './types';

const {
  navigateMock,
  getTuningCandidatePreview,
  createTuningCandidate,
  updateTuningCandidate,
  deleteTuningCandidate,
  startTuningScoreRun,
  getTuningScoreRun,
  cancelTuningScoreRun,
  applyTuningCandidate,
  ApiErrorClass,
} = vi.hoisted(() => {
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
    navigateMock: vi.fn(),
    getTuningCandidatePreview: vi.fn(),
    createTuningCandidate: vi.fn(),
    updateTuningCandidate: vi.fn(),
    deleteTuningCandidate: vi.fn(),
    startTuningScoreRun: vi.fn(),
    getTuningScoreRun: vi.fn(),
    cancelTuningScoreRun: vi.fn(),
    applyTuningCandidate: vi.fn(),
    ApiErrorClass: ApiError,
  };
});

vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router-dom')>();
  return { ...actual, useNavigate: () => navigateMock };
});

vi.mock('../../services/api', () => ({
  ApiError: ApiErrorClass,
  apiService: {
    getTuningCandidatePreview,
    createTuningCandidate,
    updateTuningCandidate,
    deleteTuningCandidate,
    startTuningScoreRun,
    getTuningScoreRun,
    cancelTuningScoreRun,
    applyTuningCandidate,
  },
}));

// ------------------------------------------------------------------ fixtures

/** The thinking warning as the Portal's preview route words it. */
function thinkingWarningMessage(level: string, budget: number): string {
  return (
    `reasoning_effort is ${level} and max_tokens is ${budget}: thinking `
    + 'counts toward max_tokens, so the budget can be used up before the '
    + 'verdict is complete. Raise max_tokens to at least 1024, the node\'s '
    + 'default, or set reasoning_effort to off.'
  );
}

const LEVELS = ['off', 'low', 'high', 'xhigh'];

/** A Nibbler node as the session routes describe it. */
const NIBBLER_NODE: TuningNodeView = {
  nodeId: 'nibbler_1',
  nodeType: 'nibbler_inference',
  model: 'qwen4-35b-a3b-nibbler',
  parameters: { anomaly_mode: true },
  promptSet: {
    prompt: 'Inspect the part.',
    systemPrompt: null,
    maxTokens: null,
    reasoningEffort: 'low',
  },
  maxTokensBounds: { min: 1, max: null },
  reasoningEfforts: LEVELS,
  defaultMaxTokens: 1024,
};

const BEDROCK_NODE: TuningNodeView = {
  nodeId: 'bedrock_1',
  nodeType: 'bedrock_inference',
  model: 'anthropic.claude-3-5-sonnet',
  parameters: { anomaly_mode: true },
  promptSet: { prompt: 'Inspect the part.', systemPrompt: null, maxTokens: 256 },
  maxTokensBounds: { min: 1, max: 4096 },
};

const VLM_NODE: TuningNodeView = {
  ...BEDROCK_NODE,
  nodeId: 'llm_1',
  nodeType: 'llm_inference',
  model: 'local-vlm',
};

function summary(patch: Partial<ScoreSummary> = {}): ScoreSummary {
  return {
    samples: 10,
    invocations: 10,
    correct: 9,
    falsePass: 0,
    falseFail: 1,
    parseFailure: 0,
    invocationError: 0,
    accuracy: 0.9,
    unstable: 0,
    meanOutputTokens: 40,
    maxOutputTokens: 60,
    meanLatencyMs: 800,
    ...patch,
  };
}

function run(patch: Partial<ScoreRunView> = {}): ScoreRunView {
  return {
    runId: 'run-1',
    sessionId: 'ts-1',
    candidateId: 'cand-1',
    candidateName: 'Candidate 1',
    status: 'completed',
    mode: 'device',
    repeats: 1,
    plannedInvocations: 10,
    plannedSampleCount: 10,
    done: 10,
    cursor: 10,
    cancelRequested: false,
    deviceThingName: 'edge-01',
    jobId: 'job-1',
    reportedJob: null,
    startedAt: 1_700_000_000,
    startedBy: 'alice',
    lastProgressAt: 1_700_000_100,
    finishedAt: 1_700_000_200,
    summary: summary(),
    error: null,
    ...patch,
  };
}

/** A Candidate of another node type: it has no `reasoningEffort`. */
function candidate(patch: Partial<TuningCandidate> = {}): TuningCandidate {
  return {
    candidateId: 'cand-1',
    name: 'Candidate 1',
    prompt: 'Compare the two images.',
    systemPrompt: null,
    maxTokens: 512,
    isBaseline: false,
    latestRun: null,
    ...patch,
  };
}

/** A Candidate of a Nibbler node: the API returns its thinking level. */
function nibblerCandidate(patch: Partial<TuningCandidate> = {}): TuningCandidate {
  return candidate({ maxTokens: 2048, reasoningEffort: 'high', ...patch });
}

const NIBBLER_BASELINE = nibblerCandidate({
  candidateId: 'baseline',
  name: 'Baseline (deployed)',
  prompt: 'Inspect the part.',
  maxTokens: null,
  reasoningEffort: 'low',
  isBaseline: true,
  baselineVersion: 4,
});

function preview(
  patch: Partial<CandidatePreviewResponse> = {}
): CandidatePreviewResponse {
  return {
    candidateId: 'cand-1',
    sessionId: 'ts-1',
    nodeType: 'nibbler_inference',
    userMessage: `Compare the two images.${INSTRUCTION_SEPARATOR}${VERDICT_INSTRUCTION}`,
    systemText: null,
    maxTokens: 2048,
    model: 'qwen4-35b-a3b-nibbler',
    reasoningEffort: 'high',
    templateRendered: false,
    warnings: [],
    ...patch,
  };
}

function counts(): LabelCounts {
  return {
    OK: 6,
    NOK: 4,
    EXCLUDE: 0,
    unlabelled: 0,
    synthetic: 0,
    duplicates: 0,
    total: 10,
  };
}

function session(patch: Partial<TuningSession> = {}): TuningSession {
  return {
    sessionId: 'ts-1',
    usecaseId: 'uc-1',
    workflowId: 'wf-1',
    nodeId: 'nibbler_1',
    nodeType: 'nibbler_inference',
    baselineVersion: 4,
    baselineCandidateId: 'baseline',
    baselineFingerprint: 'fp-base',
    selectedCandidateId: 'cand-1',
    syntheticNegativesEnabled: false,
    lastRefresh: null,
    latestTuningResult: null,
    ...patch,
  };
}

async function renderCandidates(
  node: TuningNodeView,
  candidates: TuningCandidate[]
) {
  render(
    <CandidatesTab
      sessionId="ts-1"
      node={node}
      candidates={candidates}
      onChanged={vi.fn()}
    />
  );
  await waitFor(() => expect(getTuningCandidatePreview).toHaveBeenCalled());
}

function renderScoreRuns(node: TuningNodeView) {
  render(
    <ScoreRunsTab
      sessionId="ts-1"
      node={node}
      candidates={[candidate()]}
      labelCounts={counts()}
      devicesSeen={['edge-01', 'edge-02']}
      onChanged={vi.fn()}
    />
  );
}

function renderApply(nodeType: string, nodeId: string) {
  render(
    <ApplyTab
      sessionId="ts-1"
      session={session({ nodeType, nodeId })}
      candidates={[candidate({ latestRun: run() })]}
      nodeStillTunable
      latestVersion={4}
      onChanged={vi.fn()}
    />
  );
}

function typeInto(testId: string, value: string) {
  const field = screen.getByTestId(testId);
  const input =
    field.querySelector('textarea') ?? (field.querySelector('input') as HTMLElement);
  fireEvent.change(input, { target: { value } });
}

function selectOf(testId: string) {
  const root = screen.getByTestId(testId);
  return createWrapper(root.parentElement as HTMLElement).findSelect()!;
}

function chooseOption(testId: string, value: string) {
  const select = selectOf(testId);
  select.openDropdown();
  select.selectOptionByValue(value);
}

function normalized(text: string | null | undefined): string {
  return (text ?? '').replace(/\s+/g, ' ').trim();
}

beforeEach(() => {
  vi.clearAllMocks();
  getTuningCandidatePreview.mockResolvedValue(preview());
  updateTuningCandidate.mockImplementation(async (_s, _c, body) => ({
    candidate: nibblerCandidate(body as Partial<TuningCandidate>),
  }));
  createTuningCandidate.mockImplementation(async (_s, body) => ({
    candidate: nibblerCandidate({
      candidateId: 'cand-new',
      ...(body as Partial<TuningCandidate>),
    }),
  }));
  startTuningScoreRun.mockResolvedValue({ run: run({ status: 'running', done: 0 }) });
  getTuningScoreRun.mockResolvedValue({
    run: run(),
    session: {},
    candidate: null,
  });
});

afterEach(() => {
  cleanup();
});

// --------------------------------------------------------------- Requirement 7.1

describe('Requirement 7.1: the type label of the overview', () => {
  it('names a Nibbler node, and keeps the labels of the other types', () => {
    expect(nodeTypeLabel('nibbler_inference')).toBe('Nibbler (local server)');
    expect(nodeTypeLabel('bedrock_inference')).toBe('Bedrock (cloud VLM)');
    expect(nodeTypeLabel('llm_inference')).toBe('VLM on device');
  });

  it('falls back to the type id for an unknown type', () => {
    expect(nodeTypeLabel('some_other_node')).toBe('some_other_node');
    expect(nodeTypeLabel('Nibbler_Inference')).toBe('Nibbler_Inference');
  });
});

// --------------------------------------------------- Requirements 4.9, 4.10, 7.4

describe('Requirement 4.9: the thinking warning of a draft', () => {
  it('has the code, the field and the wording of the preview route', () => {
    expect(thinkingDraftWarning('high', 512, 1024)).toEqual([
      {
        code: 'reasoning_effort_shares_max_tokens',
        field: 'maxTokens',
        message: thinkingWarningMessage('high', 512),
      },
    ]);
  });

  it('shows below the node default for every level that thinks, and not at it', () => {
    for (const level of ['low', 'high', 'xhigh']) {
      expect(thinkingDraftWarning(level, 1023, 1024)).toHaveLength(1);
      expect(thinkingDraftWarning(level, 1024, 1024)).toEqual([]);
      expect(thinkingDraftWarning(level, 4096, 1024)).toEqual([]);
    }
  });

  it('does not show for the level off, or for an empty max_tokens', () => {
    expect(thinkingDraftWarning('off', 16, 1024)).toEqual([]);
    expect(thinkingDraftWarning('high', null, 1024)).toEqual([]);
    expect(thinkingDraftWarning('', 16, 1024)).toEqual([]);
    expect(thinkingDraftWarning(null, 16, 1024)).toEqual([]);
  });

  it('projects an empty max_tokens to the default it is given', () => {
    expect(projectMaxTokens(null, 1024)).toBe(1024);
    expect(projectMaxTokens(300, 1024)).toBe(300);
    // The second argument defaults to the builder's own default, as before.
    expect(projectMaxTokens(null)).toBe(DEFAULT_MAX_TOKENS);
    expect(DEFAULT_MAX_TOKENS).toBe(256);
  });
});

describe('Requirement 7.4: the Candidates tab of a Nibbler node', () => {
  it('labels the prompt as a template that the device renders', async () => {
    await renderCandidates(NIBBLER_NODE, [NIBBLER_BASELINE, nibblerCandidate()]);
    expect(screen.getByText('Prompt template')).toBeTruthy();
    expect(
      screen.getByText(
        'Placeholders are rendered against the run metadata on the device; the preview shows the template unrendered.'
      )
    ).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByText('No (device renders it)')).toBeTruthy()
    );
    expect(
      screen.getByText('Node nibbler_1 · nibbler_inference · qwen4-35b-a3b-nibbler')
    ).toBeTruthy();
  });

  it('offers the thinking levels the node view names, with the candidate\'s own selected', async () => {
    await renderCandidates(NIBBLER_NODE, [NIBBLER_BASELINE, nibblerCandidate()]);
    expect(screen.getAllByText('Thinking (reasoning_effort)').length).toBeGreaterThan(0);
    const select = selectOf('candidate-reasoning-effort');
    expect(select.isDisabled()).toBe(false);
    expect(normalized(select.findTrigger().getElement().textContent)).toBe('high');
    select.openDropdown();
    expect(
      select
        .findDropdown()
        .findOptions()
        .map((option) => normalized(option.getElement().textContent))
    ).toEqual(LEVELS);
  });

  it('takes the levels from the node view, not from a list of its own', async () => {
    await renderCandidates(
      { ...NIBBLER_NODE, reasoningEfforts: ['off', 'high'] },
      [nibblerCandidate()]
    );
    const select = selectOf('candidate-reasoning-effort');
    select.openDropdown();
    expect(
      select
        .findDropdown()
        .findOptions()
        .map((option) => normalized(option.getElement().textContent))
    ).toEqual(['off', 'high']);
  });

  it('shows the baseline\'s level and does not let it change', async () => {
    await renderCandidates(NIBBLER_NODE, [NIBBLER_BASELINE, nibblerCandidate()]);
    fireEvent.click(screen.getByTestId('candidate-baseline'));
    await waitFor(() => expect(screen.getByTestId('baseline-read-only')).toBeTruthy());
    const select = selectOf('candidate-reasoning-effort');
    expect(select.isDisabled()).toBe(true);
    expect(normalized(select.findTrigger().getElement().textContent)).toBe('low');
  });

  it('sends reasoningEffort when a candidate is saved', async () => {
    await renderCandidates(NIBBLER_NODE, [NIBBLER_BASELINE, nibblerCandidate()]);
    chooseOption('candidate-reasoning-effort', 'xhigh');
    fireEvent.click(screen.getByTestId('save-candidate'));
    await waitFor(() =>
      expect(updateTuningCandidate).toHaveBeenCalledWith('ts-1', 'cand-1', {
        name: 'Candidate 1',
        prompt: 'Compare the two images.',
        systemPrompt: null,
        maxTokens: 2048,
        reasoningEffort: 'xhigh',
      })
    );
  });

  it('starts a new candidate with the node\'s level and sends it', async () => {
    await renderCandidates(NIBBLER_NODE, [NIBBLER_BASELINE, nibblerCandidate()]);
    fireEvent.click(screen.getByTestId('new-candidate'));
    await waitFor(() =>
      expect(
        normalized(
          selectOf('candidate-reasoning-effort').findTrigger().getElement().textContent
        )
      ).toBe('low')
    );
    typeInto('candidate-prompt', 'Look for cracks.');
    fireEvent.click(screen.getByTestId('save-candidate'));
    await waitFor(() =>
      expect(createTuningCandidate).toHaveBeenCalledWith('ts-1', {
        name: 'Candidate 2',
        prompt: 'Look for cracks.',
        systemPrompt: null,
        maxTokens: null,
        reasoningEffort: 'low',
      })
    );
  });

  it('sends reasoningEffort when a candidate is duplicated', async () => {
    await renderCandidates(NIBBLER_NODE, [
      NIBBLER_BASELINE,
      nibblerCandidate({ reasoningEffort: 'off' }),
    ]);
    fireEvent.click(screen.getByTestId('duplicate-cand-1'));
    await waitFor(() =>
      expect(createTuningCandidate).toHaveBeenCalledWith('ts-1', {
        name: 'Candidate 1 (copy)',
        prompt: 'Compare the two images.',
        systemPrompt: null,
        maxTokens: 2048,
        reasoningEffort: 'off',
      })
    );
  });

  it('shows the saved candidate\'s level and warning as the route returns them', async () => {
    getTuningCandidatePreview.mockResolvedValue(
      preview({
        maxTokens: 512,
        reasoningEffort: 'xhigh',
        warnings: [
          {
            code: 'reasoning_effort_shares_max_tokens',
            field: 'maxTokens',
            message: thinkingWarningMessage('xhigh', 512),
          },
        ],
      })
    );
    await renderCandidates(NIBBLER_NODE, [nibblerCandidate({ maxTokens: 512 })]);
    await waitFor(() =>
      expect(screen.getByTestId('preview-reasoning-effort').textContent).toBe('xhigh')
    );
    expect(screen.getByTestId('preview-max-tokens').textContent).toBe('512');
    expect(
      screen.getByTestId('preview-warning-reasoning_effort_shares_max_tokens').textContent
    ).toBe(thinkingWarningMessage('xhigh', 512));
    expect(screen.queryByTestId('draft-preview-note')).toBeNull();
  });

  it('shows the draft\'s level, and the warning only below the node default', async () => {
    await renderCandidates(NIBBLER_NODE, [nibblerCandidate()]);
    typeInto('candidate-max-tokens', '512');
    await waitFor(() =>
      expect(
        screen.getByTestId('preview-warning-reasoning_effort_shares_max_tokens').textContent
      ).toBe(thinkingWarningMessage('high', 512))
    );
    expect(screen.getByTestId('preview-reasoning-effort').textContent).toBe('high');
    expect(screen.getByTestId('draft-preview-note')).toBeTruthy();

    typeInto('candidate-max-tokens', '1024');
    await waitFor(() =>
      expect(
        screen.queryByTestId('preview-warning-reasoning_effort_shares_max_tokens')
      ).toBeNull()
    );

    typeInto('candidate-max-tokens', '512');
    chooseOption('candidate-reasoning-effort', 'off');
    await waitFor(() =>
      expect(screen.getByTestId('preview-reasoning-effort').textContent).toBe('off')
    );
    expect(
      screen.queryByTestId('preview-warning-reasoning_effort_shares_max_tokens')
    ).toBeNull();
  });

  it('projects an empty max_tokens of a draft to the node default, 1024', async () => {
    await renderCandidates(NIBBLER_NODE, [nibblerCandidate()]);
    typeInto('candidate-max-tokens', '');
    await waitFor(() =>
      expect(screen.getByTestId('preview-max-tokens').textContent).toBe('1024')
    );
    expect(
      screen.queryByTestId('preview-warning-reasoning_effort_shares_max_tokens')
    ).toBeNull();
    expect(screen.getByText('At least 1; empty uses the node default.')).toBeTruthy();
  });
});

// --------------------------------------------------------------- Requirement 7.9

describe('Requirement 7.9: the starter template on a Nibbler node', () => {
  /** A Nibbler node whose own level is `high`, so that a new candidate thinks. */
  const THINKING_NODE: TuningNodeView = {
    ...NIBBLER_NODE,
    promptSet: { ...NIBBLER_NODE.promptSet, reasoningEffort: 'high' },
  };

  async function insertStarterIntoANewCandidate(node: TuningNodeView) {
    await renderCandidates(node, [NIBBLER_BASELINE, nibblerCandidate()]);
    fireEvent.click(screen.getByTestId('new-candidate'));
    fireEvent.click(screen.getByTestId('insert-starter'));
    await waitFor(() =>
      expect(
        screen.getByTestId('candidate-prompt').querySelector('textarea')!.value
      ).toBe(STARTER_CANDIDATE.prompt)
    );
  }

  function maxTokensField(): string {
    return screen.getByTestId('candidate-max-tokens').querySelector('input')!.value;
  }

  it('keeps the node\'s default budget, 1024, and shows no thinking warning at the level high', async () => {
    await insertStarterIntoANewCandidate(THINKING_NODE);
    expect(maxTokensField()).toBe('1024');
    expect(screen.getByTestId('preview-max-tokens').textContent).toBe('1024');
    expect(screen.getByTestId('preview-reasoning-effort').textContent).toBe('high');
    expect(
      screen.queryByTestId('preview-warning-reasoning_effort_shares_max_tokens')
    ).toBeNull();
  });

  it('writes the default that the node view names, not a number of its own', async () => {
    await insertStarterIntoANewCandidate({ ...THINKING_NODE, defaultMaxTokens: 2048 });
    expect(maxTokensField()).toBe('2048');
    expect(screen.getByTestId('preview-max-tokens').textContent).toBe('2048');
  });

  it('saves the starter with the node\'s default budget', async () => {
    await insertStarterIntoANewCandidate(THINKING_NODE);
    fireEvent.click(screen.getByTestId('save-candidate'));
    await waitFor(() =>
      expect(createTuningCandidate).toHaveBeenCalledWith('ts-1', {
        name: 'Candidate 2',
        prompt: STARTER_CANDIDATE.prompt,
        systemPrompt: null,
        maxTokens: 1024,
        reasoningEffort: 'high',
      })
    );
  });

  it('writes the starter\'s own 512 when the node view names no default', async () => {
    await insertStarterIntoANewCandidate({ ...THINKING_NODE, defaultMaxTokens: undefined });
    expect(maxTokensField()).toBe('512');
  });
});

// --------------------------------------------------------------- Requirement 7.3

describe('Requirement 7.3: the Score runs tab of a Nibbler node', () => {
  it('says where the run executes and when it stops by itself', () => {
    renderScoreRuns(NIBBLER_NODE);
    expect(screen.getByText(NIBBLER_SCORE_RUN_DESCRIPTION)).toBeTruthy();
    expect(NIBBLER_SCORE_RUN_DESCRIPTION).toContain(
      'executed by the selected device against the Nibbler server that device reaches'
    );
    expect(NIBBLER_SCORE_RUN_DESCRIPTION).toContain(
      'The server has to be running with the node\'s model loaded.'
    );
    expect(NIBBLER_SCORE_RUN_DESCRIPTION).toContain(
      'A run stops when the server cannot be reached five times in a row'
    );
  });

  it('says that the run uses the node as it is deployed on that device', () => {
    renderScoreRuns(NIBBLER_NODE);
    expect(screen.getByText(NIBBLER_SCORE_RUN_DESCRIPTION)).toBeTruthy();
    expect(NIBBLER_SCORE_RUN_DESCRIPTION).toContain(
      'The run uses the server address, the model and the key file of the node as it is '
        + 'deployed on that device, not those of the latest workflow version.'
    );
  });

  it('shows the device picker with its Nibbler wording and sends the chosen device', async () => {
    renderScoreRuns(NIBBLER_NODE);
    fireEvent.click(screen.getByTestId('start-score-run'));
    await waitFor(() => expect(screen.getByTestId('run-device')).toBeTruthy());
    expect(NIBBLER_DEVICE_DESCRIPTION).toBe(
      'A Nibbler node is scored on a device that exported samples for it and reports the workflow.'
    );
    expect(screen.getByText(NIBBLER_DEVICE_DESCRIPTION)).toBeTruthy();
    expect(screen.getByTestId('run-device-note').textContent).toBe(
      'Pick the device that will execute the run.'
    );
    chooseOption('run-device', 'edge-02');
    await waitFor(() =>
      expect(screen.getByTestId('run-device-note').textContent).toBe(
        'The run will be executed on device edge-02.'
      )
    );
    fireEvent.click(screen.getByTestId('confirm-start-run'));
    await waitFor(() =>
      expect(startTuningScoreRun).toHaveBeenCalledWith('ts-1', {
        candidateId: 'cand-1',
        repeats: 1,
        deviceThingName: 'edge-02',
      })
    );
  });
});

// --------------------------------------------------------------- Requirement 8.1

describe('Requirement 8.1: the Apply tab of a Nibbler session', () => {
  // The note stands on the tab and in the confirmation, which jsdom renders
  // with the tab: two places.
  it('names the four settings in its note', () => {
    renderApply('nibbler_inference', 'nibbler_1');
    expect(NIBBLER_NOT_DEPLOYED_NOTE).toBe(
      'Applying saves a new workflow version with exactly the prompt template, '
      + 'system prompt, max_tokens and reasoning_effort of the candidate. It '
      + 'does not validate, package or deploy anything: deploy the new version '
      + 'from the Deployments page when you are ready.'
    );
    expect(screen.getAllByText(NIBBLER_NOT_DEPLOYED_NOTE).length).toBe(2);
    expect(screen.queryByText(NOT_DEPLOYED_NOTE)).toBeNull();
  });

  it('names the four settings in the confirmation', async () => {
    renderApply('nibbler_inference', 'nibbler_1');
    fireEvent.click(screen.getByTestId('open-apply-confirmation'));
    await waitFor(() =>
      expect(
        screen.getByText(
          'Version 5 will carry the prompt template, system prompt, max_tokens '
          + 'and reasoning_effort of "Candidate 1" on node nibbler_1. Every '
          + 'other node, parameter and connection stays byte-identical.'
        )
      ).toBeTruthy()
    );
    expect(screen.getAllByText(NIBBLER_NOT_DEPLOYED_NOTE).length).toBe(2);
    expect(screen.queryByText(NOT_DEPLOYED_NOTE)).toBeNull();
  });
});

// ------------------------------------------------------------------- Property 11

// Feature: nibbler-workflow-tuning, Property 11: Nothing changes for the other node types
describe('Property 11: Nothing changes for the other node types', () => {
  const OTHER_NODES: Array<[string, TuningNodeView, string]> = [
    ['a Bedrock node', BEDROCK_NODE, 'Prompt'],
    ['a VLM node', VLM_NODE, 'Prompt template'],
  ];

  for (const [name, node, promptLabel] of OTHER_NODES) {
    it(`${name}: no thinking field, and the prompt label it has`, async () => {
      getTuningCandidatePreview.mockResolvedValue(
        preview({ nodeType: node.nodeType, maxTokens: 512, reasoningEffort: undefined })
      );
      await renderCandidates(node, [candidate()]);
      expect(screen.queryByTestId('candidate-reasoning-effort')).toBeNull();
      expect(screen.queryByTestId('preview-reasoning-effort')).toBeNull();
      expect(screen.queryByText('Thinking (reasoning_effort)')).toBeNull();
      expect(screen.getByText(promptLabel)).toBeTruthy();
    });

    it(`${name}: save sends a body without reasoningEffort`, async () => {
      await renderCandidates(node, [candidate()]);
      typeInto('candidate-prompt', 'Look for cracks.');
      fireEvent.click(screen.getByTestId('save-candidate'));
      await waitFor(() =>
        expect(updateTuningCandidate).toHaveBeenCalledWith('ts-1', 'cand-1', {
          name: 'Candidate 1',
          prompt: 'Look for cracks.',
          systemPrompt: null,
          maxTokens: 512,
        })
      );
      expect(
        Object.keys(updateTuningCandidate.mock.calls[0][2] as object)
      ).not.toContain('reasoningEffort');
    });

    it(`${name}: duplicate and create send bodies without reasoningEffort`, async () => {
      await renderCandidates(node, [candidate()]);
      fireEvent.click(screen.getByTestId('duplicate-cand-1'));
      await waitFor(() =>
        expect(createTuningCandidate).toHaveBeenCalledWith('ts-1', {
          name: 'Candidate 1 (copy)',
          prompt: 'Compare the two images.',
          systemPrompt: null,
          maxTokens: 512,
        })
      );
      fireEvent.click(screen.getByTestId('new-candidate'));
      typeInto('candidate-prompt', 'A new prompt.');
      fireEvent.click(screen.getByTestId('save-candidate'));
      await waitFor(() => expect(createTuningCandidate).toHaveBeenCalledTimes(2));
      expect(createTuningCandidate.mock.calls[1][1]).toEqual({
        name: 'Candidate 1',
        prompt: 'A new prompt.',
        systemPrompt: null,
        maxTokens: null,
      });
    });

    it(`${name}: a draft with a small budget gets no thinking warning and projects 256 for an empty one`, async () => {
      await renderCandidates(node, [candidate()]);
      typeInto('candidate-max-tokens', '100');
      await waitFor(() =>
        expect(screen.getByTestId('preview-max-tokens').textContent).toBe('100')
      );
      expect(
        screen.queryByTestId('preview-warning-reasoning_effort_shares_max_tokens')
      ).toBeNull();
      typeInto('candidate-max-tokens', '');
      await waitFor(() =>
        expect(screen.getByTestId('preview-max-tokens').textContent).toBe('256')
      );
    });

    it(`${name}: the starter template sets max_tokens to 512, as before`, async () => {
      await renderCandidates(node, [candidate()]);
      fireEvent.click(screen.getByTestId('insert-starter'));
      await waitFor(() =>
        expect(
          screen.getByTestId('candidate-prompt').querySelector('textarea')!.value
        ).toBe(STARTER_CANDIDATE.prompt)
      );
      expect(STARTER_CANDIDATE.maxTokens).toBe(512);
      expect(
        screen.getByTestId('candidate-max-tokens').querySelector('input')!.value
      ).toBe('512');
      expect(screen.getByTestId('preview-max-tokens').textContent).toBe('512');
    });

    it(`${name}: a node view that names a default budget does not change the starter`, async () => {
      await renderCandidates({ ...node, defaultMaxTokens: 1024 }, [candidate()]);
      fireEvent.click(screen.getByTestId('insert-starter'));
      await waitFor(() =>
        expect(
          screen.getByTestId('candidate-prompt').querySelector('textarea')!.value
        ).toBe(STARTER_CANDIDATE.prompt)
      );
      expect(
        screen.getByTestId('candidate-max-tokens').querySelector('input')!.value
      ).toBe('512');
    });

    it(`${name}: the Apply tab names three settings`, async () => {
      renderApply(node.nodeType, node.nodeId);
      expect(NOT_DEPLOYED_NOTE).toBe(
        'Applying saves a new workflow version with exactly the prompt, system '
        + 'prompt and max_tokens of the candidate. It does not validate, package or '
        + 'deploy anything: deploy the new version from the Deployments page when '
        + 'you are ready.'
      );
      expect(screen.getAllByText(NOT_DEPLOYED_NOTE).length).toBe(2);
      expect(screen.queryByText(NIBBLER_NOT_DEPLOYED_NOTE)).toBeNull();
      fireEvent.click(screen.getByTestId('open-apply-confirmation'));
      await waitFor(() =>
        expect(
          screen.getByText(
            'Version 5 will carry the prompt, system prompt and max_tokens of '
            + `"Candidate 1" on node ${node.nodeId}. Every other node, parameter `
            + 'and connection stays byte-identical.'
          )
        ).toBeTruthy()
      );
    });
  }

  it('a Bedrock node: the Score runs tab has no device picker and its own text', async () => {
    renderScoreRuns(BEDROCK_NODE);
    expect(
      screen.getByText(
        'This node runs on Bedrock: the portal replays the candidate through the same invocation builder the executor uses.'
      )
    ).toBeTruthy();
    expect(screen.queryByText(NIBBLER_SCORE_RUN_DESCRIPTION)).toBeNull();
    expect(screen.queryByText(/as it is deployed on that device/)).toBeNull();
    fireEvent.click(screen.getByTestId('start-score-run'));
    await waitFor(() => expect(screen.getByTestId('planned-invocations')).toBeTruthy());
    expect(screen.queryByTestId('run-device')).toBeNull();
    fireEvent.click(screen.getByTestId('confirm-start-run'));
    await waitFor(() =>
      expect(startTuningScoreRun).toHaveBeenCalledWith('ts-1', {
        candidateId: 'cand-1',
        repeats: 1,
      })
    );
  });

  it('a VLM node: the Score runs tab keeps its texts', async () => {
    renderScoreRuns(VLM_NODE);
    expect(
      screen.getByText(
        'This node runs on the device: a score run is executed by the device that exported the samples.'
      )
    ).toBeTruthy();
    expect(screen.queryByText(NIBBLER_SCORE_RUN_DESCRIPTION)).toBeNull();
    expect(screen.queryByText(/as it is deployed on that device/)).toBeNull();
    fireEvent.click(screen.getByTestId('start-score-run'));
    await waitFor(() => expect(screen.getByTestId('run-device')).toBeTruthy());
    expect(
      screen.getByText(
        'A VLM node is scored on a device that exported samples for it and reports the workflow.'
      )
    ).toBeTruthy();
    expect(screen.queryByText(NIBBLER_DEVICE_DESCRIPTION)).toBeNull();
  });
});
