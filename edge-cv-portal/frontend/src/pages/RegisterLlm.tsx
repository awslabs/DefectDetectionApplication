/**
 * Register LLM form — vllm-triton-inference task 15.1, and the llama.cpp
 * engine of llamacpp-engine-support.
 *
 * An engine radio group chooses what is registered; vLLM is chosen when
 * the page opens.
 *
 * vLLM registers a vLLM_Model_Record through POST /api/v1/models/vllm
 * (Requirements 1.1, 1.2):
 * - source radio (Hugging Face ID / S3 artifact) keeps the two source
 *   inputs mutually exclusive in the UI, matching the API's XOR rule;
 * - engine settings render as an optional expandable section pre-filled
 *   with the documented defaults from GET /models/vllm/engine-spec;
 * - a 400 rejection carries a finding list `{field, value, reason}` that
 *   is surfaced per field.
 *
 * llama.cpp registers the GGUF files of a public Hugging Face repository
 * through POST /api/v1/models/llamacpp (llamacpp-engine-support,
 * Requirements 10.1, 10.8):
 * - the repository ID, an optional revision, the model file (the first
 *   shard of a split model) and an optional vision projector file;
 * - the same settings section, from GET /models/llamacpp/engine-spec,
 *   which is asked for when llama.cpp is first chosen; a setting that may
 *   be null is sent as null when its input is empty;
 * - each finding of a 400 rejection is shown next to its field.
 */
import { Fragment, useState, useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Container,
  ExpandableSection,
  Form,
  FormField,
  Header,
  Input,
  RadioGroup,
  Select,
  SelectProps,
  SpaceBetween,
} from '@cloudscape-design/components';
import {
  apiService,
  ApiError,
  LlamaCppEngineConfiguration,
  LlamaCppEngineSpec,
  VllmEngineConfiguration,
  VllmEngineSettingSpec,
  VllmEngineSpec,
  VllmRegistrationFinding,
} from '../services/api';
import { getErrorMessage, scrollToTop } from '../utils/errorHandling';
import { bucketErrorCode } from '../utils/bucketErrors';
import BucketNotAllowedNotice from '../components/BucketNotAllowedNotice';

type SourceType = 'huggingface' | 's3';

/** The engine that serves a registered LLM on the device. */
type EngineType = 'vllm' | 'llamacpp';

/** The API's XOR finding names both source fields at once. */
const SOURCE_XOR_FIELD = 'huggingface_model_id | s3_model_artifact';

/**
 * The fields of the llama.cpp form outside the settings section. A finding
 * on one of them is shown at its field.
 */
const LLAMACPP_FORM_FIELDS = [
  'usecase_id',
  'model_name',
  'model_version',
  'description',
  'huggingface_repo',
  'revision',
  'model_file',
  'mmproj_file',
];

/**
 * What a settings section reads of an engine specification. The vLLM and
 * the llama.cpp specification both fit it: a llama.cpp setting may have no
 * default (`null`), and such a setting is marked `nullable`.
 */
export interface EngineSettingsSpec {
  settings: Record<
    string,
    Omit<VllmEngineSettingSpec, 'default'> & {
      default: VllmEngineSettingSpec['default'] | null;
      nullable?: boolean;
    }
  >;
}

/** Said under the input of a setting that may be null. */
export const NULLABLE_SETTING_HINT = '. Leave the field empty for null.';

/**
 * Render one engine value for display in a text input / constraint hint.
 * `object`-typed settings (e.g. `limit_mm_per_prompt`) must be shown as
 * JSON — `String({image: 1})` yields "[object Object]", which is neither
 * readable nor re-authorable.
 */
export function engineDisplayValue(
  value: string | number | boolean | Record<string, number> | null | undefined
): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

/**
 * Convert one engine form value (kept as a string / boolean in the UI)
 * into the JSON value the API expects. Non-numeric strings are passed
 * through untouched so the backend produces its per-field finding.
 *
 * `object` settings are parsed from the authored JSON text: the API
 * validates a real object (`limit_mm_per_prompt` is rejected outright when
 * it arrives as a string), so anything that is not a JSON object — bad
 * syntax, an array, a scalar — passes through unparsed to keep producing
 * the backend's per-field finding rather than a silent client-side pass.
 */
export function toEngineJsonValue(
  specType: string,
  value: string | boolean
): string | number | boolean | Record<string, number> {
  if (typeof value === 'boolean') return value;
  if (specType === 'integer') {
    return /^-?\d+$/.test(value.trim()) ? parseInt(value.trim(), 10) : value;
  }
  if (specType === 'number') {
    const parsed = Number(value.trim());
    return value.trim() !== '' && !Number.isNaN(parsed) ? parsed : value;
  }
  if (specType === 'object') {
    try {
      const parsed = JSON.parse(value.trim());
      if (parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)) {
        return parsed as Record<string, number>;
      }
    } catch {
      // Unparseable text falls through untouched (backend finding).
    }
    return value;
  }
  return value;
}

/**
 * Render one engine value where it is read and not edited. A llama.cpp
 * setting may be `null`, which means that it has no value: that reads
 * "not set". Every other value reads as `engineDisplayValue` renders it.
 */
export function engineSettingText(
  value: string | number | boolean | Record<string, number> | null
): string {
  return value === null ? 'not set' : engineDisplayValue(value);
}

/**
 * Convert one llama.cpp engine form value into the JSON value the API
 * expects. Every llama.cpp setting is an integer, converted by the rule of
 * `toEngineJsonValue`: text that is not an integer is passed through
 * untouched so the backend produces its per-field finding. A setting that
 * may be null (`nullable` in the engine specification) is sent as `null`
 * when its input is empty.
 */
export function toLlamaCppEngineJsonValue(
  nullable: boolean,
  value: string | boolean
): number | string | null {
  const text = String(value);
  if (nullable && text.trim() === '') return null;
  const converted = toEngineJsonValue('integer', text);
  return typeof converted === 'number' ? converted : text;
}

export default function RegisterLlm() {
  const navigate = useNavigate();

  // Form state
  const [useCases, setUseCases] = useState<any[]>([]);
  const [selectedUseCase, setSelectedUseCase] = useState<SelectProps.Option | null>(null);
  const [modelName, setModelName] = useState('');
  const [modelVersion, setModelVersion] = useState('1.0');
  const [description, setDescription] = useState('');

  // The engine that serves the model: vLLM when the page opens
  // (llamacpp-engine-support, Requirement 10.8)
  const [engine, setEngine] = useState<EngineType>('vllm');

  // Source XOR state: one radio choice, one visible input (1.1)
  const [sourceType, setSourceType] = useState<SourceType>('huggingface');
  const [hfModelId, setHfModelId] = useState('');
  const [s3Artifact, setS3Artifact] = useState('');

  // Source of a llama.cpp model: GGUF files in a Hugging Face repository
  const [llamaCppRepo, setLlamaCppRepo] = useState('');
  const [llamaCppRevision, setLlamaCppRevision] = useState('');
  const [llamaCppModelFile, setLlamaCppModelFile] = useState('');
  const [llamaCppMmprojFile, setLlamaCppMmprojFile] = useState('');

  // Engine settings, pre-filled from the engine-spec endpoint (1.2)
  const [engineSpec, setEngineSpec] = useState<VllmEngineSpec | null>(null);
  const [engineValues, setEngineValues] = useState<Record<string, string | boolean>>({});
  const [engineExpanded, setEngineExpanded] = useState(false);

  // llama.cpp engine settings, pre-filled from the llama.cpp engine-spec
  // endpoint, which is asked once, when llama.cpp is first chosen
  const [llamaCppSpec, setLlamaCppSpec] = useState<LlamaCppEngineSpec | null>(null);
  const [llamaCppValues, setLlamaCppValues] = useState<Record<string, string | boolean>>({});
  const llamaCppSpecRequested = useRef(false);

  // The settings section shows and edits the settings of the chosen engine
  const activeSpec: EngineSettingsSpec | null =
    engine === 'llamacpp' ? llamaCppSpec : engineSpec;
  const activeValues = engine === 'llamacpp' ? llamaCppValues : engineValues;
  const setActiveValues = engine === 'llamacpp' ? setLlamaCppValues : setEngineValues;

  // Submission state
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  // A refused `s3_model_artifact` bucket (`bucket_not_allowed`,
  // `invalid_s3_uri`): the notice with the allow action (spec:
  // portal-usecase-bucket-config, design §10.2).
  const [bucketError, setBucketError] = useState<unknown>(null);

  useEffect(() => {
    const load = async () => {
      try {
        const response = await apiService.listUseCases();
        setUseCases(response.usecases || []);
      } catch (err) {
        console.error('Failed to load use cases:', err);
        setError('Failed to load use cases');
      }
      try {
        const spec = await apiService.getVllmEngineSpec();
        setEngineSpec(spec);
        // Pre-fill every engine setting with its documented default
        const defaults: Record<string, string | boolean> = {};
        Object.entries(spec.settings).forEach(([key, setting]) => {
          defaults[key] =
            setting.type === 'boolean'
              ? Boolean(setting.default)
              : engineDisplayValue(setting.default);
        });
        setEngineValues(defaults);
      } catch (err) {
        console.error('Failed to load vLLM engine spec:', err);
        setError('Failed to load the vLLM engine settings specification');
      }
    };
    load();
  }, []);

  const clearFieldError = (field: string) => {
    setFieldErrors((prev) => {
      if (!(field in prev)) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
  };

  // Switching the source clears the other input and both source errors,
  // keeping the two inputs mutually exclusive in the UI (API XOR, 1.1)
  const handleSourceChange = (value: SourceType) => {
    setSourceType(value);
    if (value === 'huggingface') {
      setS3Artifact('');
    } else {
      setHfModelId('');
    }
    clearFieldError('huggingface_model_id');
    clearFieldError('s3_model_artifact');
    clearFieldError(SOURCE_XOR_FIELD);
  };

  const loadLlamaCppSpec = async () => {
    try {
      const spec = await apiService.getLlamaCppEngineSpec();
      setLlamaCppSpec(spec);
      // Pre-fill every engine setting with its documented default; a
      // setting whose default is null starts with an empty input
      const defaults: Record<string, string | boolean> = {};
      Object.entries(spec.settings).forEach(([key, setting]) => {
        defaults[key] = engineDisplayValue(setting.default);
      });
      setLlamaCppValues(defaults);
    } catch (err) {
      console.error('Failed to load llama.cpp engine spec:', err);
      setError('Failed to load the llama.cpp engine settings specification');
    }
  };

  // Switching the engine keeps what was typed for each engine. The
  // findings of a rejected registration belong to the engine it was sent
  // for, so they are cleared.
  const handleEngineChange = (value: EngineType) => {
    setEngine(value);
    setFieldErrors({});
    if (value === 'llamacpp' && !llamaCppSpecRequested.current) {
      llamaCppSpecRequested.current = true;
      loadLlamaCppSpec();
    }
  };

  const handleSubmit = async () => {
    if (!selectedUseCase?.value || !modelName.trim() || !modelVersion.trim()) {
      setError('Please select a use case and fill in the model name and version');
      scrollToTop();
      return;
    }

    setSubmitting(true);
    setError(null);
    setBucketError(null);
    setFieldErrors({});

    try {
      if (engine === 'llamacpp') {
        // Every llama.cpp setting is an integer; one that may be null is
        // sent as null when its input is empty
        const llamaCppConfiguration: LlamaCppEngineConfiguration = {};
        if (llamaCppSpec) {
          Object.entries(llamaCppValues).forEach(([key, value]) => {
            const setting = llamaCppSpec.settings[key];
            if (setting) {
              llamaCppConfiguration[key] = toLlamaCppEngineJsonValue(
                Boolean(setting.nullable),
                value
              );
            }
          });
        }
        // An empty field is left out: the API names a required one that is
        // missing in a finding, and applies the default of an optional one
        const result = await apiService.registerLlamaCppModel({
          usecase_id: selectedUseCase.value,
          model_name: modelName.trim(),
          model_version: modelVersion.trim(),
          ...(llamaCppRepo.trim() ? { huggingface_repo: llamaCppRepo.trim() } : {}),
          ...(llamaCppRevision.trim() ? { revision: llamaCppRevision.trim() } : {}),
          ...(llamaCppModelFile.trim() ? { model_file: llamaCppModelFile.trim() } : {}),
          ...(llamaCppMmprojFile.trim()
            ? { mmproj_file: llamaCppMmprojFile.trim() }
            : {}),
          ...(Object.keys(llamaCppConfiguration).length > 0
            ? { engine_configuration: llamaCppConfiguration }
            : {}),
          ...(description.trim() ? { description: description.trim() } : {}),
        });

        setSuccess(`LLM registered successfully. Model ID: ${result.training_id}`);
        setTimeout(() => navigate(`/models/${result.training_id}`), 2000);
        return;
      }

      const engineConfiguration: VllmEngineConfiguration = {};
      if (engineSpec) {
        Object.entries(engineValues).forEach(([key, value]) => {
          const setting = engineSpec.settings[key];
          if (setting) {
            engineConfiguration[key] = toEngineJsonValue(setting.type, value);
          }
        });
      }

      const result = await apiService.registerVllmModel({
        usecase_id: selectedUseCase.value,
        model_name: modelName.trim(),
        model_version: modelVersion.trim(),
        // Exactly one source, matching the API's XOR (1.1)
        ...(sourceType === 'huggingface' && hfModelId.trim()
          ? { huggingface_model_id: hfModelId.trim() }
          : {}),
        ...(sourceType === 's3' && s3Artifact.trim()
          ? { s3_model_artifact: s3Artifact.trim() }
          : {}),
        ...(Object.keys(engineConfiguration).length > 0
          ? { engine_configuration: engineConfiguration }
          : {}),
        ...(description.trim() ? { description: description.trim() } : {}),
      });

      setSuccess(
        `LLM registered successfully and is eligible for publish. Model ID: ${result.training_id}`
      );
      setTimeout(() => navigate(`/models/${result.training_id}`), 2000);
    } catch (err) {
      console.error(
        `${engine === 'llamacpp' ? 'llama.cpp' : 'vLLM'} registration error:`,
        err
      );
      // Surface the API's validation findings per field (1.1, 1.2). A
      // llama.cpp finding has the same shape (10.8).
      const findings =
        err instanceof ApiError && Array.isArray(err.details?.findings)
          ? (err.details.findings as VllmRegistrationFinding[])
          : [];
      if (findings.length > 0) {
        const perField: Record<string, string> = {};
        findings.forEach((finding) => {
          // One field of a llama.cpp registration can have several
          // findings (two missing shards of a split model): each reason
          // gets a line of its own
          perField[finding.field] =
            finding.field in perField
              ? `${perField[finding.field]}\n${finding.reason}`
              : finding.reason;
        });
        setFieldErrors(perField);
        if (
          Object.keys(perField).some((field) =>
            field.startsWith('engine_configuration')
          )
        ) {
          setEngineExpanded(true);
        }
        // A llama.cpp finding on a field that the form does not show (a
        // setting, while the engine specification is unavailable) is named
        // in the page's alert, so that no finding is lost
        const unshown =
          engine === 'llamacpp'
            ? findings.filter((finding) => !llamaCppFieldShown(finding.field))
            : [];
        setError(
          unshown.length > 0
            ? `Registration failed validation: ${unshown
                .map((finding) => `${finding.field}: ${finding.reason}`)
                .join('; ')}`
            : 'Registration failed validation. Fix the highlighted fields and retry.'
        );
      } else if (bucketErrorCode(err)) {
        setBucketError(err);
      } else {
        setError(getErrorMessage(err, 'Failed to register the LLM'));
      }
      scrollToTop();
    } finally {
      setSubmitting(false);
    }
  };

  const engineFieldError = (key: string) => fieldErrors[`engine_configuration.${key}`];

  // Whether the llama.cpp form shows the field that a finding names: a
  // field of the form, or a setting of the loaded engine specification
  const llamaCppFieldShown = (field: string) => {
    if (LLAMACPP_FORM_FIELDS.includes(field)) return true;
    if (!llamaCppSpec) return false;
    return (
      field === 'engine_configuration' ||
      (field.startsWith('engine_configuration.') &&
        field.slice('engine_configuration.'.length) in llamaCppSpec.settings)
    );
  };

  // The findings of one field, one line for each reason
  const fieldErrorText = (field: string) => {
    const reasons = (fieldErrors[field] || '').split('\n');
    if (reasons.length < 2) return fieldErrors[field];
    return reasons.map((reason, index) => (
      <Fragment key={index}>
        {index > 0 && <br />}
        {reason}
      </Fragment>
    ));
  };

  const renderEngineField = (key: string) => {
    if (!activeSpec) return null;
    const setting = activeSpec.settings[key];
    const value = activeValues[key];
    const label = key.replace(/_/g, ' ');
    const onChange = (next: string | boolean) => {
      setActiveValues((prev) => ({ ...prev, [key]: next }));
      clearFieldError(`engine_configuration.${key}`);
    };

    if (setting.type === 'boolean') {
      return (
        <FormField
          key={key}
          label={label}
          description={setting.description}
          errorText={engineFieldError(key)}
        >
          <Checkbox
            checked={Boolean(value)}
            onChange={({ detail }) => onChange(detail.checked)}
          >
            Enabled (default: {String(setting.default)})
          </Checkbox>
        </FormField>
      );
    }

    if (setting.accepted_values && setting.accepted_values.length > 0) {
      return (
        <FormField
          key={key}
          label={label}
          description={setting.description}
          constraintText={`Accepted values: ${setting.accepted_values.join(', ')} (default: ${setting.default})`}
          errorText={engineFieldError(key)}
        >
          <Select
            selectedOption={{ label: String(value), value: String(value) }}
            onChange={({ detail }) => onChange(detail.selectedOption.value || '')}
            options={setting.accepted_values.map((v) => ({ label: v, value: v }))}
          />
        </FormField>
      );
    }

    return (
      <FormField
        key={key}
        label={label}
        description={setting.description}
        constraintText={
          setting.range
            ? `Accepted range: ${setting.range} (default: ${engineSettingText(setting.default)})${
                setting.nullable ? NULLABLE_SETTING_HINT : ''
              }`
            : `Default: ${engineSettingText(setting.default)}`
        }
        errorText={engineFieldError(key)}
      >
        <Input
          value={String(value ?? '')}
          onChange={({ detail }) => onChange(detail.value)}
          placeholder={setting.nullable ? 'not set' : undefined}
          inputMode={
            setting.type === 'integer'
              ? 'numeric'
              : setting.type === 'object'
                ? 'text'
                : 'decimal'
          }
        />
      </FormField>
    );
  };

  return (
    <SpaceBetween size="l">
      {error && (
        <Alert type="error" dismissible onDismiss={() => setError(null)}>
          {error}
        </Alert>
      )}
      {bucketError !== null && (
        <BucketNotAllowedNotice
          err={bucketError}
          usecaseId={selectedUseCase?.value}
          onAllowed={() => setBucketError(null)}
        />
      )}
      {success && <Alert type="success">{success}</Alert>}

      <Container
        header={
          <Header
            variant="h1"
            description={
              engine === 'llamacpp'
                ? 'Register a large language model from GGUF files in a public Hugging Face repository, served on-device by the llama.cpp engine. Registered LLMs skip labeling and training.'
                : 'Register a large language model served on-device through the Triton vLLM backend. Registered LLMs skip labeling and training and are publish-eligible immediately.'
            }
          >
            {engine === 'llamacpp' ? 'Register LLM (llama.cpp)' : 'Register LLM (vLLM)'}
          </Header>
        }
      >
        <Form
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              <Button onClick={() => navigate('/models')}>Cancel</Button>
              <Button
                variant="primary"
                onClick={handleSubmit}
                loading={submitting}
                disabled={
                  submitting ||
                  !selectedUseCase?.value ||
                  !modelName.trim() ||
                  !modelVersion.trim()
                }
              >
                Register LLM
              </Button>
            </SpaceBetween>
          }
        >
          <SpaceBetween size="l">
            <FormField
              label="Engine"
              description="The inference engine that serves the model on the device"
            >
              <RadioGroup
                value={engine}
                onChange={({ detail }) => handleEngineChange(detail.value as EngineType)}
                items={[
                  {
                    value: 'vllm',
                    label: 'vLLM (JetPack 6, JetPack 7 and arm64 NVIDIA)',
                  },
                  {
                    value: 'llamacpp',
                    label: 'llama.cpp (x86 NVIDIA)',
                  },
                ]}
              />
            </FormField>

            <FormField
              label="Use Case"
              description="Select the use case to register the LLM into"
              errorText={fieldErrorText('usecase_id')}
            >
              <Select
                selectedOption={selectedUseCase}
                onChange={({ detail }) => {
                  setSelectedUseCase(detail.selectedOption);
                  clearFieldError('usecase_id');
                }}
                options={useCases.map((uc) => ({
                  label: uc.name,
                  value: uc.usecase_id,
                  description: `Account: ${uc.account_id}`,
                }))}
                placeholder="Select a use case"
                filteringType="auto"
              />
            </FormField>

            <FormField
              label="Model Name"
              description="A descriptive name for the LLM"
              constraintText="Use alphanumeric characters and hyphens"
              errorText={fieldErrorText('model_name')}
            >
              <Input
                value={modelName}
                onChange={({ detail }) => {
                  setModelName(detail.value);
                  clearFieldError('model_name');
                }}
                placeholder="plant-qa-llm"
              />
            </FormField>

            <FormField
              label="Model Version"
              description="Version identifier for the model"
              errorText={fieldErrorText('model_version')}
            >
              <Input
                value={modelVersion}
                onChange={({ detail }) => {
                  setModelVersion(detail.value);
                  clearFieldError('model_version');
                }}
                placeholder="1.0"
              />
            </FormField>

            {engine === 'llamacpp' ? (
              <>
                <FormField
                  label="Hugging Face Repository ID"
                  description="A public repository on the Hugging Face Hub that is not gated and holds the model's GGUF files"
                  constraintText="Format: {organization}/{name}"
                  errorText={fieldErrorText('huggingface_repo')}
                >
                  <Input
                    value={llamaCppRepo}
                    onChange={({ detail }) => {
                      setLlamaCppRepo(detail.value);
                      clearFieldError('huggingface_repo');
                    }}
                    placeholder="example-org/example-model-GGUF"
                  />
                </FormField>

                <FormField
                  label="Revision (optional)"
                  description="A branch, a tag or a commit id. It is resolved to a commit id at registration, and the model is fixed to that commit."
                  constraintText="Default: main"
                  errorText={fieldErrorText('revision')}
                >
                  <Input
                    value={llamaCppRevision}
                    onChange={({ detail }) => {
                      setLlamaCppRevision(detail.value);
                      clearFieldError('revision');
                    }}
                    placeholder="main"
                  />
                </FormField>

                <FormField
                  label="Model File"
                  description="The path of the model's .gguf file in the repository"
                  constraintText="For a split model, enter its first shard (the file that ends in -00001-of-000NN.gguf); the other shards are found from it"
                  errorText={fieldErrorText('model_file')}
                >
                  <Input
                    value={llamaCppModelFile}
                    onChange={({ detail }) => {
                      setLlamaCppModelFile(detail.value);
                      clearFieldError('model_file');
                    }}
                    placeholder="example-model-Q4_K_M.gguf"
                  />
                </FormField>

                <FormField
                  label="Projector File (optional)"
                  description="The path of the .gguf file of the vision projector, for a model that is given images"
                  errorText={fieldErrorText('mmproj_file')}
                >
                  <Input
                    value={llamaCppMmprojFile}
                    onChange={({ detail }) => {
                      setLlamaCppMmprojFile(detail.value);
                      clearFieldError('mmproj_file');
                    }}
                    placeholder="mmproj-example-model-Q8_0.gguf"
                  />
                </FormField>
              </>
            ) : (
              <>
                <FormField
                  label="Model Source"
                  description="Exactly one source must be provided"
                  errorText={fieldErrors[SOURCE_XOR_FIELD]}
                >
                  <RadioGroup
                    value={sourceType}
                    onChange={({ detail }) => handleSourceChange(detail.value as SourceType)}
                    items={[
                      {
                        value: 'huggingface',
                        label: 'Hugging Face model ID',
                        description: 'A model identifier on the Hugging Face Hub',
                      },
                      {
                        value: 's3',
                        label: 'S3 model artifact',
                        description: 'An archive of LLM weights and tokenizer files in S3',
                      },
                    ]}
                  />
                </FormField>

                {sourceType === 'huggingface' ? (
                  <FormField
                    label="Hugging Face Model ID"
                    constraintText="Format: {organization}/{model_name} (e.g. facebook/opt-125m)"
                    errorText={fieldErrors['huggingface_model_id']}
                  >
                    <Input
                      value={hfModelId}
                      onChange={({ detail }) => {
                        setHfModelId(detail.value);
                        clearFieldError('huggingface_model_id');
                        clearFieldError(SOURCE_XOR_FIELD);
                      }}
                      placeholder="facebook/opt-125m"
                    />
                  </FormField>
                ) : (
                  <FormField
                    label="S3 Model Artifact"
                    constraintText="Format: s3:// URI ending in .tar.gz, readable from the use case account"
                    errorText={fieldErrors['s3_model_artifact']}
                  >
                    <Input
                      value={s3Artifact}
                      onChange={({ detail }) => {
                        setS3Artifact(detail.value);
                        clearFieldError('s3_model_artifact');
                        clearFieldError(SOURCE_XOR_FIELD);
                      }}
                      placeholder="s3://my-bucket/models/llm.tar.gz"
                    />
                  </FormField>
                )}
              </>
            )}

            <FormField
              label="Description"
              description="Optional description of the model"
              errorText={fieldErrorText('description')}
            >
              <Input
                value={description}
                onChange={({ detail }) => {
                  setDescription(detail.value);
                  clearFieldError('description');
                }}
                placeholder="On-device LLM for defect triage"
              />
            </FormField>

            <ExpandableSection
              headerText="Engine settings (optional)"
              headerDescription="Pre-filled with the documented defaults; omitted settings receive their defaults at registration time"
              expanded={engineExpanded}
              onChange={({ detail }) => setEngineExpanded(detail.expanded)}
            >
              {activeSpec ? (
                <SpaceBetween size="m">
                  {fieldErrors['engine_configuration'] && (
                    <Alert type="error">{fieldErrors['engine_configuration']}</Alert>
                  )}
                  {Object.keys(activeSpec.settings).map((key) => renderEngineField(key))}
                </SpaceBetween>
              ) : (
                <Box color="text-status-inactive">
                  Engine settings specification is unavailable; the documented defaults
                  will be applied at registration time.
                </Box>
              )}
            </ExpandableSection>
          </SpaceBetween>
        </Form>
      </Container>
    </SpaceBetween>
  );
}
