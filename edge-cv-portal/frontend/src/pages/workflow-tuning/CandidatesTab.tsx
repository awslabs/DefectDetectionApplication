/**
 * Candidates tab of the Tuning_Session workspace
 * (quality-prompt-tuning, task 8.3 — Requirements 5.1-5.7).
 *
 * The Baseline_Candidate (the Prompt_Set of the Tunable_Node in the latest
 * Workflow_Definition version) is listed first and read-only (Req 5.1);
 * every other Candidate can be created, named, edited, duplicated and
 * deleted, with `max_tokens` held inside the node type's catalog bounds
 * (Req 5.2, 5.7). While a Candidate is edited the editor shows the exact
 * user message the Invocation_Builder will send — the prompt followed by the
 * Verdict_Instruction — and the exact system text (Req 5.3), with the
 * non-blocking warnings for a token budget below 64 and for an answer format
 * that omits `is_anomalous` (Req 5.4, 5.5). The starter Candidate for
 * two-image inspection is inserted only when the user asks for it (Req 5.6).
 *
 * A Candidate of a `nibbler_inference` node has a fourth field, the
 * thinking level (`reasoning_effort`), with the levels the session's node
 * view names (nibbler-workflow-tuning, Requirements 4.9, 4.10 and 7.4).
 * For every other node type the fields, the request bodies and the texts
 * are unchanged.
 */
import { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Badge,
  Box,
  Button,
  Container,
  ColumnLayout,
  FormField,
  Header,
  Input,
  Modal,
  Select,
  SelectProps,
  SpaceBetween,
  Spinner,
  Textarea,
} from '@cloudscape-design/components';
import { apiService } from '../../services/api';
import { getErrorMessage } from '../../utils/errorHandling';
import {
  ANSWER_FORMAT_INSPECTION,
  NODE_TYPE_NIBBLER_INFERENCE,
  coerceParameterValue,
  isDeviceScoredNodeType,
  isInspectionFormat,
  isTruthyParameterValue,
} from './eligibility';
import {
  DEFAULT_MAX_TOKENS,
  STARTER_CANDIDATE,
  draftWarnings,
  projectMaxTokens,
  projectSystemText,
  projectUserMessage,
  thinkingDraftWarning,
} from './promptPreview';
import type {
  CandidatePreviewResponse,
  CandidatePreviewWarning,
  TuningCandidate,
  TuningCandidateBody,
  TuningNodeView,
} from './types';

/** Shown while the editor holds unsaved changes (Requirement 5.3). */
export const DRAFT_PREVIEW_NOTE =
  'Unsaved draft — this is the text the invocation builder will send for it. '
  + 'Save the candidate to have the portal render the preview from the '
  + 'builder itself.';

/** Requirement 5.1: the baseline may not be edited. */
export const BASELINE_READ_ONLY_NOTE =
  'The baseline is the prompt set deployed in the latest workflow version. It '
  + 'is read-only: duplicate it to iterate on it.';

/** Requirement 5.7's confirmation. */
export const DELETE_CANDIDATE_WARNING =
  'Deleting this candidate also deletes its score runs. Every other '
  + 'candidate, score run, sample and label is left unchanged.';

/** The prompt description of an inspection-format node that renders it. */
export const INSPECTION_RENDER_DESCRIPTION =
  'Placeholders are rendered per run against the trigger payload and the '
  + 'image size; the preview shows the template unrendered.';

/** `render_prompt` as the executor reads it: absent or blank is off. */
function renderPromptOn(parameters: Record<string, unknown> | undefined): boolean {
  const raw = parameters?.render_prompt;
  if (raw === null || raw === undefined) return false;
  if (typeof raw === 'string' && !raw.trim()) return false;
  return isTruthyParameterValue(coerceParameterValue(raw));
}

interface Draft {
  name: string;
  prompt: string;
  systemPrompt: string;
  maxTokens: string;
  /** The thinking level of a Nibbler node's Candidate; '' for other types. */
  reasoningEffort: string;
}

const EMPTY_DRAFT: Draft = {
  name: '',
  prompt: '',
  systemPrompt: '',
  maxTokens: '',
  reasoningEffort: '',
};

function draftOf(candidate: TuningCandidate): Draft {
  return {
    name: candidate.name || '',
    prompt: candidate.prompt || '',
    systemPrompt: candidate.systemPrompt || '',
    maxTokens:
      candidate.maxTokens === null || candidate.maxTokens === undefined
        ? ''
        : `${candidate.maxTokens}`,
    reasoningEffort: candidate.reasoningEffort || '',
  };
}

interface CandidatesTabProps {
  sessionId: string;
  node: TuningNodeView | null;
  candidates: TuningCandidate[];
  /** Reload the session so the list, baseline and runs stay in step. */
  onChanged: () => void | Promise<void>;
}

export default function CandidatesTab({
  sessionId,
  node,
  candidates,
  onChanged,
}: CandidatesTabProps) {
  const [activeId, setActiveId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [preview, setPreview] = useState<CandidatePreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<TuningCandidate | null>(null);

  const active = candidates.find((c) => c.candidateId === activeId) || null;
  const editingBaseline = !!active?.isBaseline;
  // An inspection-format node answers the inspection JSON: its projection,
  // warnings and preview texts follow that contract, and the anomaly-mode
  // starter template does not apply to it.
  const inspection = isInspectionFormat(node?.parameters);
  const answerFormat = inspection ? ANSWER_FORMAT_INSPECTION : undefined;
  // A Nibbler node's Candidate carries the thinking level as a fourth
  // field. Nothing below changes for another node type.
  const nibbler = node?.nodeType === NODE_TYPE_NIBBLER_INFERENCE;
  const reasoningEffortOptions: SelectProps.Option[] = (
    node?.reasoningEfforts ?? []
  ).map((level) => ({ label: level, value: level }));

  // Open the first editable Candidate (or the baseline) on arrival.
  useEffect(() => {
    if (activeId || creating || !candidates.length) return;
    const first = candidates.find((c) => !c.isBaseline) || candidates[0];
    setActiveId(first.candidateId);
    setDraft(draftOf(first));
    setDirty(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [candidates]);

  const loadPreview = useCallback(
    async (candidateId: string) => {
      setPreviewLoading(true);
      try {
        setPreview(
          await apiService.getTuningCandidatePreview(candidateId, sessionId)
        );
      } catch (err) {
        setPreview(null);
        setError(getErrorMessage(err, 'Failed to load the prompt preview'));
      } finally {
        setPreviewLoading(false);
      }
    },
    [sessionId]
  );

  // The authoritative preview comes from the route for the saved Candidate.
  useEffect(() => {
    if (!activeId || creating) {
      setPreview(null);
      return;
    }
    loadPreview(activeId);
  }, [activeId, creating, loadPreview]);

  const select = (candidate: TuningCandidate) => {
    setCreating(false);
    setActiveId(candidate.candidateId);
    setDraft(draftOf(candidate));
    setDirty(false);
    setError(null);
  };

  const startNew = () => {
    setCreating(true);
    setActiveId(null);
    setDraft({
      ...EMPTY_DRAFT,
      name: `Candidate ${candidates.length}`,
      // A new Candidate of a Nibbler node starts with the node's level.
      reasoningEffort: nibbler ? node?.promptSet?.reasoningEffort || '' : '',
    });
    setDirty(true);
    setPreview(null);
    setError(null);
  };

  /** Requirement 5.6: the starter is inserted only on this action. */
  const insertStarter = () => {
    // The starter asks for reasoning before the verdict, and a Nibbler
    // node's thinking counts toward max_tokens. For such a node the starter
    // keeps the node's own default budget, which the node view names. For
    // every other node type it writes the starter's budget, as before.
    const nodeDefault = nibbler ? node?.defaultMaxTokens : undefined;
    setDraft((current) => ({
      ...current,
      name: current.name || STARTER_CANDIDATE.name,
      prompt: STARTER_CANDIDATE.prompt,
      maxTokens: `${nodeDefault ?? STARTER_CANDIDATE.maxTokens}`,
    }));
    setDirty(true);
  };

  const bounds = node?.maxTokensBounds || { min: 1, max: null };
  const maxTokensValue = draft.maxTokens.trim()
    ? Number(draft.maxTokens.trim())
    : null;
  const maxTokensError = (() => {
    if (maxTokensValue === null) return null;
    if (!Number.isFinite(maxTokensValue) || !Number.isInteger(maxTokensValue)) {
      return 'max_tokens must be a whole number';
    }
    if (maxTokensValue < bounds.min) {
      return `max_tokens must be at least ${bounds.min} for this node type`;
    }
    if (bounds.max !== null && maxTokensValue > bounds.max) {
      return `max_tokens must be at most ${bounds.max} for this node type`;
    }
    return null;
  })();

  const save = async () => {
    if (maxTokensError) return;
    setSaving(true);
    try {
      const body: TuningCandidateBody = {
        name: draft.name.trim() || 'Candidate',
        prompt: draft.prompt,
        systemPrompt: draft.systemPrompt.trim() ? draft.systemPrompt : null,
        maxTokens: maxTokensValue,
        ...(nibbler ? { reasoningEffort: draft.reasoningEffort || null } : {}),
      };
      if (creating || !activeId) {
        const { candidate } = await apiService.createTuningCandidate(
          sessionId,
          body
        );
        setCreating(false);
        setActiveId(candidate.candidateId);
        setDraft(draftOf(candidate));
      } else {
        const { candidate } = await apiService.updateTuningCandidate(
          sessionId,
          activeId,
          body
        );
        setDraft(draftOf(candidate));
        await loadPreview(candidate.candidateId);
      }
      setDirty(false);
      setError(null);
      await onChanged();
    } catch (err) {
      setError(getErrorMessage(err, 'Failed to save the candidate'));
    } finally {
      setSaving(false);
    }
  };

  /** Requirement 5.2: duplication is a create with the source Prompt_Set. */
  const duplicate = async (candidate: TuningCandidate) => {
    setSaving(true);
    try {
      const { candidate: copy } = await apiService.createTuningCandidate(
        sessionId,
        {
          name: `${candidate.name} (copy)`,
          prompt: candidate.prompt,
          systemPrompt: candidate.systemPrompt,
          maxTokens: candidate.maxTokens,
          ...(nibbler
            ? { reasoningEffort: candidate.reasoningEffort ?? null }
            : {}),
        }
      );
      setCreating(false);
      setActiveId(copy.candidateId);
      setDraft(draftOf(copy));
      setDirty(false);
      setError(null);
      await onChanged();
    } catch (err) {
      setError(getErrorMessage(err, 'Failed to duplicate the candidate'));
    } finally {
      setSaving(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setSaving(true);
    try {
      await apiService.deleteTuningCandidate(
        sessionId,
        deleteTarget.candidateId
      );
      if (activeId === deleteTarget.candidateId) {
        setActiveId(null);
        setDraft(EMPTY_DRAFT);
        setPreview(null);
      }
      setDeleteTarget(null);
      setError(null);
      await onChanged();
    } catch (err) {
      setError(getErrorMessage(err, 'Failed to delete the candidate'));
    } finally {
      setSaving(false);
    }
  };

  // While the draft is unsaved the preview is projected from the builder's
  // own rules; once saved the route's answer replaces it (Requirement 5.3).
  const showDraftPreview = dirty || creating;
  const userMessage = showDraftPreview
    ? projectUserMessage(draft.prompt, answerFormat)
    : preview?.userMessage ?? '';
  const systemText = showDraftPreview
    ? projectSystemText(draft.systemPrompt)
    : preview?.systemText ?? null;
  // An empty max_tokens is the builder's default, or the node's own where
  // the node view names one (a Nibbler node).
  const defaultMaxTokens = node?.defaultMaxTokens ?? DEFAULT_MAX_TOKENS;
  const tokenBudget = showDraftPreview
    ? projectMaxTokens(maxTokensValue, defaultMaxTokens)
    : preview?.maxTokens ?? null;
  const thinkingLevel = showDraftPreview
    ? draft.reasoningEffort || null
    : preview?.reasoningEffort ?? null;
  const warnings: CandidatePreviewWarning[] = showDraftPreview
    ? [
        ...draftWarnings(
          draft.prompt,
          draft.systemPrompt.trim() ? draft.systemPrompt : null,
          maxTokensValue,
          answerFormat
        ),
        ...(nibbler
          ? thinkingDraftWarning(
              draft.reasoningEffort,
              maxTokensValue,
              defaultMaxTokens
            )
          : []),
      ]
    : preview?.warnings ?? [];
  // The request's blocks do not depend on the prompt, so the saved
  // preview's list also describes an unsaved draft.
  const attachments = preview?.attachments ?? [];

  return (
    <SpaceBetween size="l">
      {error && (
        <Alert type="error" dismissible onDismiss={() => setError(null)}>
          {error}
        </Alert>
      )}

      <ColumnLayout columns={2}>
        <Container
          header={
            <Header
              variant="h2"
              counter={`(${candidates.length})`}
              actions={
                <Button onClick={startNew} data-testid="new-candidate">
                  New candidate
                </Button>
              }
            >
              Candidates
            </Header>
          }
        >
          <SpaceBetween size="s">
            {!candidates.length && (
              <Box variant="p">This session has no candidate yet.</Box>
            )}
            {candidates.map((candidate) => (
              <Box key={candidate.candidateId}>
                <SpaceBetween direction="horizontal" size="xs">
                  <Button
                    variant={
                      candidate.candidateId === activeId ? 'primary' : 'link'
                    }
                    onClick={() => select(candidate)}
                    data-testid={`candidate-${candidate.candidateId}`}
                  >
                    {candidate.name}
                  </Button>
                  {candidate.isBaseline && (
                    <Badge color="grey">
                      {`Baseline · v${candidate.baselineVersion ?? '?'}`}
                    </Badge>
                  )}
                  <Button
                    variant="inline-link"
                    disabled={saving}
                    onClick={() => duplicate(candidate)}
                    data-testid={`duplicate-${candidate.candidateId}`}
                  >
                    Duplicate
                  </Button>
                  {!candidate.isBaseline && (
                    <Button
                      variant="inline-link"
                      disabled={saving}
                      onClick={() => setDeleteTarget(candidate)}
                      data-testid={`delete-${candidate.candidateId}`}
                    >
                      Delete
                    </Button>
                  )}
                </SpaceBetween>
              </Box>
            ))}
          </SpaceBetween>
        </Container>

        <Container
          header={
            <Header
              variant="h2"
              description={
                node
                  ? `Node ${node.nodeId} · ${node.nodeType} · ${node.model || 'default model'}`
                  : undefined
              }
              actions={
                <SpaceBetween direction="horizontal" size="xs">
                  {!inspection && (
                    <Button
                      onClick={insertStarter}
                      disabled={editingBaseline}
                      data-testid="insert-starter"
                    >
                      Insert starter template
                    </Button>
                  )}
                  <Button
                    variant="primary"
                    loading={saving}
                    disabled={editingBaseline || !dirty || !!maxTokensError}
                    onClick={save}
                    data-testid="save-candidate"
                  >
                    Save
                  </Button>
                </SpaceBetween>
              }
            >
              {creating ? 'New candidate' : active?.name || 'Editor'}
            </Header>
          }
        >
          <SpaceBetween size="m">
            {editingBaseline && (
              <Alert type="info" data-testid="baseline-read-only">
                {BASELINE_READ_ONLY_NOTE}
              </Alert>
            )}
            <FormField label="Name">
              <Input
                value={draft.name}
                readOnly={editingBaseline}
                onChange={({ detail }) => {
                  setDraft((c) => ({ ...c, name: detail.value }));
                  setDirty(true);
                }}
                data-testid="candidate-name"
              />
            </FormField>
            <FormField
              label={
                isDeviceScoredNodeType(node?.nodeType)
                  ? 'Prompt template'
                  : 'Prompt'
              }
              description={
                isDeviceScoredNodeType(node?.nodeType)
                  ? 'Placeholders are rendered against the run metadata on the device; the preview shows the template unrendered.'
                  : inspection && renderPromptOn(node?.parameters)
                    ? INSPECTION_RENDER_DESCRIPTION
                    : undefined
              }
            >
              <Textarea
                value={draft.prompt}
                readOnly={editingBaseline}
                rows={10}
                onChange={({ detail }) => {
                  setDraft((c) => ({ ...c, prompt: detail.value }));
                  setDirty(true);
                }}
                data-testid="candidate-prompt"
              />
            </FormField>
            <FormField
              label="System prompt"
              description="Optional; sent verbatim. Empty means no system text at all."
            >
              <Textarea
                value={draft.systemPrompt}
                readOnly={editingBaseline}
                rows={4}
                onChange={({ detail }) => {
                  setDraft((c) => ({ ...c, systemPrompt: detail.value }));
                  setDirty(true);
                }}
                data-testid="candidate-system-prompt"
              />
            </FormField>
            {nibbler && (
              <FormField
                label="Thinking (reasoning_effort)"
                description="How much the model thinks before it answers. Thinking counts toward max_tokens."
              >
                <Select
                  selectedOption={
                    draft.reasoningEffort
                      ? {
                          label: draft.reasoningEffort,
                          value: draft.reasoningEffort,
                        }
                      : null
                  }
                  options={reasoningEffortOptions}
                  disabled={editingBaseline}
                  onChange={({ detail }) => {
                    setDraft((c) => ({
                      ...c,
                      reasoningEffort: `${detail.selectedOption.value ?? ''}`,
                    }));
                    setDirty(true);
                  }}
                  placeholder="Select a thinking level"
                  data-testid="candidate-reasoning-effort"
                />
              </FormField>
            )}
            <FormField
              label="max_tokens"
              description={
                bounds.max === null
                  ? `At least ${bounds.min}; empty uses the node default.`
                  : `Between ${bounds.min} and ${bounds.max}; empty uses the node default.`
              }
              errorText={maxTokensError || undefined}
            >
              <Input
                value={draft.maxTokens}
                type="number"
                readOnly={editingBaseline}
                onChange={({ detail }) => {
                  setDraft((c) => ({ ...c, maxTokens: detail.value }));
                  setDirty(true);
                }}
                data-testid="candidate-max-tokens"
              />
            </FormField>
          </SpaceBetween>
        </Container>
      </ColumnLayout>

      {/* Requirements 5.3-5.5: the live preview and its warnings. */}
      <Container
        header={
          <Header
            variant="h2"
            description="Exactly what the invocation builder will send"
          >
            Preview
          </Header>
        }
      >
        <SpaceBetween size="m">
          {showDraftPreview && (
            <Alert type="info" data-testid="draft-preview-note">
              {DRAFT_PREVIEW_NOTE}
            </Alert>
          )}
          {previewLoading && !showDraftPreview && <Spinner />}
          {warnings.map((warning, index) => (
            <Alert
              key={`${warning.code}-${warning.field ?? index}`}
              type="warning"
              data-testid={`preview-warning-${warning.code}`}
            >
              {warning.message}
            </Alert>
          ))}
          <FormField label="Final user message">
            <Box variant="code" data-testid="preview-user-message">
              <pre style={{ whiteSpace: 'pre-wrap', margin: 0 }}>
                {userMessage}
              </pre>
            </Box>
          </FormField>
          {attachments.length > 0 && (
            <FormField
              label="Attached files, in request order"
              description="The prompt refers to the reference files by these labels."
            >
              <ul data-testid="preview-attachments" style={{ margin: 0 }}>
                {attachments.map((attachment, index) => (
                  <li key={`${index}-${attachment.label}`}>
                    {`${attachment.label} · ${attachment.kind} · ${attachment.format.toUpperCase()}`}
                  </li>
                ))}
              </ul>
            </FormField>
          )}
          <FormField label="System text">
            <Box variant="code" data-testid="preview-system-text">
              <pre style={{ whiteSpace: 'pre-wrap', margin: 0 }}>
                {systemText === null
                  ? 'No system text is sent.'
                  : systemText}
              </pre>
            </Box>
          </FormField>
          <ColumnLayout columns={nibbler ? 4 : 3} variant="text-grid">
            <div>
              <Box variant="awsui-key-label">max_tokens</Box>
              <Box variant="p" data-testid="preview-max-tokens">
                {tokenBudget === null ? '—' : `${tokenBudget}`}
              </Box>
            </div>
            {nibbler && (
              <div>
                <Box variant="awsui-key-label">Thinking (reasoning_effort)</Box>
                <Box variant="p" data-testid="preview-reasoning-effort">
                  {thinkingLevel === null ? '—' : thinkingLevel}
                </Box>
              </div>
            )}
            <div>
              <Box variant="awsui-key-label">Model</Box>
              <Box variant="p">{preview?.model || node?.model || '—'}</Box>
            </div>
            <div>
              <Box variant="awsui-key-label">Template rendered</Box>
              <Box variant="p" data-testid="preview-template-rendered">
                {preview?.templateRendered === false
                  ? inspection
                    ? 'No (rendered per sample when scored)'
                    : 'No (device renders it)'
                  : 'Yes'}
              </Box>
            </div>
          </ColumnLayout>
        </SpaceBetween>
      </Container>

      <Modal
        visible={!!deleteTarget}
        onDismiss={() => setDeleteTarget(null)}
        header="Delete candidate"
        footer={
          <SpaceBetween direction="horizontal" size="xs">
            <Button onClick={() => setDeleteTarget(null)}>Cancel</Button>
            <Button
              variant="primary"
              loading={saving}
              onClick={confirmDelete}
              data-testid="confirm-delete-candidate"
            >
              Delete
            </Button>
          </SpaceBetween>
        }
      >
        <SpaceBetween size="s">
          <Box variant="p">{`Delete "${deleteTarget?.name}"?`}</Box>
          <Alert type="warning">{DELETE_CANDIDATE_WARNING}</Alert>
        </SpaceBetween>
      </Modal>
    </SpaceBetween>
  );
}
