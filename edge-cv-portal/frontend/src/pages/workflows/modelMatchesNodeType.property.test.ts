/**
 * **Feature: llamacpp-engine-support, Property 20: LLM records and workflow nodes**
 *
 * For any node type and any model type of a registered model, the workflow
 * designer offers the model for the node exactly when the workflow validator
 * accepts it there. A node other than `llm_inference` never offers a `vllm`
 * or a `llamacpp` record. `llm_inference` offers `vllm` records only. For a
 * record of any other type, or of none, the answer is the one from before
 * llama.cpp records existed.
 *
 * **Validates: Requirements 10.14, 14.1**
 *
 * This is the designer's half of the property: `modelMatchesNodeType`, the
 * filter of the node configuration panel's model select. The validator's
 * half is the backend test
 * `edge-cv-portal/backend/tests/test_property_llm_node_model_types.py`.
 * Each of the two tests states the table below in its own code, so the rule
 * is not checked against the module that implements it, and neither test
 * reads the other's copy.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { modelMatchesNodeType } from './NodeConfigPanel';

// --------------------------------------------------------------------------
// The rule, as the design states it
// --------------------------------------------------------------------------

/** The kinds of node: the LLM node, and every other node that names a model. */
type NodeKind = 'llm_inference' | 'every other node';

/** The kinds of model type a record can carry. */
type RecordKind = 'vllm' | 'llamacpp' | 'any other type' | 'none';

/** The table: whether a node accepts a record as its model. */
const ACCEPTED: Record<NodeKind, Record<RecordKind, boolean>> = {
  llm_inference: {
    vllm: true,
    llamacpp: false,
    'any other type': false,
    none: false,
  },
  'every other node': {
    vllm: false,
    llamacpp: false,
    'any other type': true,
    none: true,
  },
};

function nodeKind(typeId: string): NodeKind {
  return typeId === 'llm_inference' ? 'llm_inference' : 'every other node';
}

// --------------------------------------------------------------------------
// Generators
// --------------------------------------------------------------------------

/** The model types of the Portal's vision records. */
const VISION_MODEL_TYPES = [
  'classification',
  'classification-robust',
  'segmentation',
  'segmentation-robust',
  'object_detection',
  'instance_segmentation',
  'anomaly_detection',
];

/**
 * A node type: the LLM node, the vision node, or any other one, because a
 * use case's own node type may declare a model_ref parameter too.
 */
const nodeTypeArb: fc.Arbitrary<string> = fc.oneof(
  fc.constant('llm_inference'),
  fc.constant('model_inference'),
  fc.string().filter((typeId) => typeId !== 'llm_inference')
);

/**
 * A model type that is not an LLM type: a vision type, or any other text,
 * which holds the near misses of the two LLM types.
 */
const otherModelTypeArb: fc.Arbitrary<string> = fc.oneof(
  fc.constantFrom(...VISION_MODEL_TYPES),
  fc.string().filter((modelType) => modelType !== 'vllm' && modelType !== 'llamacpp')
);

/** A record from before records had a type, as the model list returns it. */
const noModelTypeArb: fc.Arbitrary<null | undefined> = fc.constantFrom(null, undefined);

// --------------------------------------------------------------------------
// Property
// --------------------------------------------------------------------------

describe('Property 20: LLM records and workflow nodes', () => {
  it('offers a record for a node exactly where the table accepts the pair', () => {
    fc.assert(
      fc.property(
        nodeTypeArb,
        otherModelTypeArb,
        noModelTypeArb,
        (typeId, otherModelType, noModelType) => {
          // The node's whole row of the table.
          const row = ACCEPTED[nodeKind(typeId)];

          expect(modelMatchesNodeType(typeId, 'vllm')).toBe(row.vllm);
          expect(modelMatchesNodeType(typeId, 'llamacpp')).toBe(row.llamacpp);
          expect(modelMatchesNodeType(typeId, otherModelType)).toBe(row['any other type']);
          expect(modelMatchesNodeType(typeId, noModelType)).toBe(row.none);
        }
      ),
      { numRuns: 100 }
    );
  });
});
