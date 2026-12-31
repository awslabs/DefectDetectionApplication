/**
 * The llama.cpp model routes of the portal API (llamacpp-engine-support,
 * Requirements 10.1 and 10.7).
 *
 * lib/api-gateway-stack.ts registers three methods beside the vLLM model
 * routes, on the ModelImport Lambda with the Cognito authorizer:
 *
 *   POST /models/llamacpp
 *   GET  /models/llamacpp/engine-spec
 *   PUT  /models/llamacpp/{training_id}/engine-configuration
 *
 * (1) Each of the three is synthesized once, in the ComputeStack's nested
 *     ApiGateway stack, as a Lambda proxy method with COGNITO_USER_POOLS,
 *     and it carries the authorizer and the integration of the vLLM route
 *     it stands beside.
 * (2) Every template of the route inventory's stacks, nested stacks
 *     included, has fewer than 500 resources. That is CloudFormation's limit
 *     for one template, which the ApiGateway stack once reached when the
 *     vLLM routes were added (the note on the Lambda integrations in
 *     lib/api-gateway-stack.ts).
 *
 * One synth in beforeAll, of the route inventory's fixture
 * (scripts/generate-route-auth.ts), as route-auth-inventory.test.ts does.
 */
import * as cdk from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { API_STACK_INVENTORY, COGNITO_AUTHORIZATION, CollectedMethod } from '../lib/route-auth-inventory';
import { InventoryStacks, buildInventoryStacks, generateRouteAuthMarkdown } from '../scripts/generate-route-auth';

/** CloudFormation's limit of resources in one template. */
const TEMPLATE_RESOURCE_LIMIT = 500;
const COMPUTE_STACK = 'EdgeCVPortalComputeStack';
const API_NESTED_STACK = 'ApiGateway';

/** Each llama.cpp route with the vLLM route it stands beside. */
const LLAMACPP_ROUTES = [
  { httpMethod: 'POST', path: '/models/llamacpp', vllmPath: '/models/vllm' },
  { httpMethod: 'GET', path: '/models/llamacpp/engine-spec', vllmPath: '/models/vllm/engine-spec' },
  {
    httpMethod: 'PUT',
    path: '/models/llamacpp/{training_id}/engine-configuration',
    vllmPath: '/models/vllm/{training_id}/engine-configuration',
  },
];

let built: InventoryStacks | undefined;
let methods: CollectedMethod[] = [];
/** The resources of the ComputeStack's nested ApiGateway template, by logical id. */
let apiResources: Record<string, any> = {};
/** Resource count of every synthesized template, keyed by the construct path of its stack. */
const resourceCounts: Record<string, number> = {};

beforeAll(() => {
  built = buildInventoryStacks();
  ({ methods } = generateRouteAuthMarkdown(built));
  for (const entry of API_STACK_INVENTORY) {
    const stack = built.stacks[entry.stackName];
    const nested = stack.node
      .findAll()
      .filter((c): c is cdk.NestedStack => c !== stack && cdk.NestedStack.isNestedStack(c));
    for (const holder of [stack, ...nested]) {
      const resources = (Template.fromStack(holder).toJSON().Resources ?? {}) as Record<string, any>;
      resourceCounts[holder.node.path] = Object.keys(resources).length;
      if (entry.stackName === COMPUTE_STACK && holder.node.id === API_NESTED_STACK) {
        apiResources = resources;
      }
    }
  }
}, 600_000);

afterAll(() => {
  built?.dispose();
});

/** The synthesized methods of one verb and path, over every inventory stack. */
function synthesized(httpMethod: string, path: string): CollectedMethod[] {
  return methods.filter((m) => m.httpMethod === httpMethod && m.path === path);
}

describe('the llama.cpp model routes', () => {
  test.each(LLAMACPP_ROUTES)(
    '$httpMethod $path is one Lambda proxy method of the ApiGateway stack with COGNITO_USER_POOLS',
    ({ httpMethod, path }) => {
      const found = synthesized(httpMethod, path);
      expect(found).toHaveLength(1);
      expect(found[0]).toMatchObject({
        stackName: COMPUTE_STACK,
        nestedStackId: API_NESTED_STACK,
        authorizationType: COGNITO_AUTHORIZATION,
        integrationType: 'AWS_PROXY',
      });
    },
  );

  test.each(LLAMACPP_ROUTES)(
    '$httpMethod $path carries the authorizer and the integration of $vllmPath',
    ({ httpMethod, path, vllmPath }) => {
      const own = synthesized(httpMethod, path);
      const vllm = synthesized(httpMethod, vllmPath);
      expect([own.length, vllm.length]).toEqual([1, 1]);
      const ownProperties = apiResources[own[0].logicalId].Properties;
      const vllmProperties = apiResources[vllm[0].logicalId].Properties;
      // The authorizer is a Cognito authorizer of the same template, and the
      // one the vLLM route names.
      expect(apiResources[ownProperties.AuthorizerId.Ref]).toMatchObject({
        Type: 'AWS::ApiGateway::Authorizer',
        Properties: { Type: COGNITO_AUTHORIZATION },
      });
      expect(ownProperties.AuthorizerId).toEqual(vllmProperties.AuthorizerId);
      // The integration is the vLLM route's: the ModelImport Lambda.
      expect(ownProperties.Integration.Uri).toBeDefined();
      expect(ownProperties.Integration).toEqual(vllmProperties.Integration);
    },
  );
});

describe('the CloudFormation resource limit', () => {
  test('every template of the inventory stacks and of their nested stacks has fewer than 500 resources', () => {
    expect(Object.keys(resourceCounts)).toContain(`${COMPUTE_STACK}/${API_NESTED_STACK}`);
    for (const entry of API_STACK_INVENTORY) {
      expect(resourceCounts[entry.stackName]).toBeGreaterThan(0);
    }
    const atOrOverTheLimit = Object.entries(resourceCounts).filter(
      ([, count]) => count >= TEMPLATE_RESOURCE_LIMIT,
    );
    expect(atOrOverTheLimit).toEqual([]);
  });
});
