/**
 * The suffix of the portal's account-wide names (CDK context `nameSuffix`,
 * lib/context-helpers.ts nameSuffix), for a portal in a second region of the
 * same account.
 *
 * - The helper: absent, blank and `none` are no suffix; anything else must
 *   be `-` plus lowercase letters and digits in hyphen-joined groups, at most
 *   31 characters.
 * - FrontendStack and BuildFleetStack: the bucket, the build role and its
 *   instance profile keep their names without the suffix and end in it with
 *   one, and the build handlers get the profile name either way. The
 *   ComputeStack role is checked in permissions-boundary.test.ts, which
 *   synthesizes that stack with the suffix anyway.
 * - The policies in iam/: the execution policy and the boundary allow the
 *   suffixed roles and instance profile, the installer may publish to the
 *   suffixed frontend bucket and read whether the names are taken
 *   (scripts/portal-name-suffix.sh), and none of them matches a name that
 *   merely starts like a portal name.
 */
import * as cdk from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as fs from 'fs';
import * as path from 'path';
import { BuildFleetStack } from '../lib/build-fleet-stack';
import { NAME_SUFFIX_CONTEXT_KEY, NAME_SUFFIX_MAX_LENGTH, nameSuffix } from '../lib/context-helpers';
import { FrontendStack } from '../lib/frontend-stack';

const ACCOUNT = '111111111111';
const REGION = 'us-west-2';
const SUFFIX = '-us-west-2';
const IAM_DIR = path.join(__dirname, '..', '..', 'iam');

describe('nameSuffix', () => {
  test('absent, blank and none are no suffix', () => {
    for (const value of [undefined, null, '', '   ', 'none', ' none ']) {
      expect({ value, suffix: nameSuffix(value) }).toEqual({ value, suffix: '' });
    }
  });

  test('a region-style suffix is kept, trimmed', () => {
    for (const value of ['-us-west-2', '-eu-central-1', '-ap-southeast-2', '-2', '-dr', ' -eu-west-1 ']) {
      expect(nameSuffix(value)).toBe(value.trim());
    }
    const longest = '-' + 'a'.repeat(NAME_SUFFIX_MAX_LENGTH - 1);
    expect(nameSuffix(longest)).toBe(longest);
  });

  test('anything else is refused, naming the context key', () => {
    for (const value of ['us-west-2', '-US-WEST-2', '--x', '-x-', '-x--y', '-x_y', '-x.y', '-x y', '-',
      '-' + 'a'.repeat(NAME_SUFFIX_MAX_LENGTH), true, 2]) {
      expect(() => nameSuffix(value)).toThrow(new RegExp(`^${NAME_SUFFIX_CONTEXT_KEY} must be a hyphen`));
    }
  });

  test('the longest suffix still makes a valid frontend bucket name', () => {
    const bucket = `dda-portal-frontend-${ACCOUNT}-${'a'.repeat(NAME_SUFFIX_MAX_LENGTH - 1)}`;
    expect(bucket.length).toBe(63);
  });
});

const resourcesOfType = (template: Template, type: string) => Object.values<any>(template.findResources(type));

describe('FrontendStack bucket name', () => {
  const synth = (context: Record<string, string>) => {
    const app = new cdk.App({ context });
    const stack = new FrontendStack(app, 'Frontend', {
      env: { account: ACCOUNT, region: REGION },
      apiUrl: 'https://api.example.invalid/v1/',
      userPoolId: 'pool',
      userPoolClientId: 'client',
    });
    return Template.fromStack(stack);
  };

  test('without a suffix it is dda-portal-frontend-<account>, as before', () => {
    const buckets = resourcesOfType(synth({}), 'AWS::S3::Bucket');
    expect(buckets.map((b) => b.Properties.BucketName)).toEqual([`dda-portal-frontend-${ACCOUNT}`]);
  });

  test('with a suffix it ends in the suffix', () => {
    const buckets = resourcesOfType(synth({ [NAME_SUFFIX_CONTEXT_KEY]: SUFFIX }), 'AWS::S3::Bucket');
    expect(buckets.map((b) => b.Properties.BucketName)).toEqual([`dda-portal-frontend-${ACCOUNT}${SUFFIX}`]);
  });

  test('none is no suffix', () => {
    const buckets = resourcesOfType(synth({ [NAME_SUFFIX_CONTEXT_KEY]: 'none' }), 'AWS::S3::Bucket');
    expect(buckets.map((b) => b.Properties.BucketName)).toEqual([`dda-portal-frontend-${ACCOUNT}`]);
  });

  test('a malformed suffix fails the synth', () => {
    expect(() => synth({ [NAME_SUFFIX_CONTEXT_KEY]: 'us-west-2' })).toThrow(/nameSuffix must be a hyphen/);
  });
});

describe('BuildFleetStack build role and instance profile', () => {
  const synth = (context: Record<string, string>) => {
    const app = new cdk.App({ context });
    const deps = new cdk.Stack(app, 'Deps');
    const table = (id: string) =>
      new dynamodb.Table(deps, id, { partitionKey: { name: 'pk', type: dynamodb.AttributeType.STRING } });
    const stack = new BuildFleetStack(app, 'BuildFleet', {
      userRolesTable: table('UserRoles'),
      auditLogTable: table('AuditLog'),
      settingsTable: table('Settings'),
      userPool: new cognito.UserPool(deps, 'Pool'),
      restApiId: 'testrestapi',
      restApiRootResourceId: 'testrootresource',
      apiStageName: 'v1',
    });
    return Template.fromStack(stack);
  };
  let classic: Template;
  let suffixed: Template;

  beforeAll(() => {
    classic = synth({});
    suffixed = synth({ [NAME_SUFFIX_CONTEXT_KEY]: SUFFIX });
  }, 300_000);

  const names = (template: Template) => ({
    roles: resourcesOfType(template, 'AWS::IAM::Role')
      .map((r) => r.Properties.RoleName).filter((n) => n !== undefined),
    profiles: resourcesOfType(template, 'AWS::IAM::InstanceProfile').map((p) => p.Properties.InstanceProfileName),
    handlerProfileNames: [...new Set(resourcesOfType(template, 'AWS::Lambda::Function')
      .map((f) => f.Properties.Environment?.Variables?.BUILD_INSTANCE_PROFILE_NAME)
      .filter((n) => n !== undefined))],
    handlers: resourcesOfType(template, 'AWS::Lambda::Function')
      .filter((f) => f.Properties.Environment?.Variables?.BUILD_INSTANCE_PROFILE_NAME !== undefined).length,
  });

  test('without a suffix the role and the instance profile are dda-build-role, as before', () => {
    expect(names(classic)).toEqual({
      roles: ['dda-build-role'], profiles: ['dda-build-role'], handlerProfileNames: ['dda-build-role'], handlers: 5,
    });
  });

  test('with a suffix both end in it, and the five handlers get that name', () => {
    expect(names(suffixed)).toEqual({
      roles: [`dda-build-role${SUFFIX}`],
      profiles: [`dda-build-role${SUFFIX}`],
      handlerProfileNames: [`dda-build-role${SUFFIX}`],
      handlers: 5,
    });
  });

  test('the suffix changes nothing else in the template', () => {
    const scrub = (template: Template) =>
      JSON.stringify(template.toJSON()).split(`dda-build-role${SUFFIX}`).join('dda-build-role');
    expect(scrub(suffixed)).toBe(scrub(classic));
  });
});

type Statement = { Sid?: string; Effect: string; Action: string | string[]; Resource: string | string[] };
const asArray = <T>(v: T | T[]): T[] => (Array.isArray(v) ? v : [v]);
const matches = (pattern: string, value: string, ignoreCase = false): boolean =>
  new RegExp('^' + pattern.replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '$',
    ignoreCase ? 'i' : '').test(value);
const policy = (file: string): Statement[] => JSON.parse(fs.readFileSync(path.join(IAM_DIR, file), 'utf-8')
  .replace(/ACCOUNT_ID/g, ACCOUNT).replace(/REGION/g, REGION)).Statement;
/** The policy allows `action` on `arn` (Allow statements only; the conditions are not evaluated). */
const allows = (statements: Statement[], action: string, arn: string): boolean =>
  statements.some((s) => s.Effect === 'Allow' && asArray(s.Action).some((a) => matches(a, action, true))
    && asArray(s.Resource).some((r) => matches(r, arn)));

describe('the iam/ policies and the suffixed names', () => {
  const role = (name: string) => `arn:aws:iam::${ACCOUNT}:role/${name}`;
  const profile = (name: string) => `arn:aws:iam::${ACCOUNT}:instance-profile/${name}`;
  const station = role(`DDAStationProvisioningRole${SUFFIX}`);
  const buildRole = role(`dda-build-role${SUFFIX}`);
  const buildProfile = profile(`dda-build-role${SUFFIX}`);

  test('the Portal execution policy may create and change the suffixed roles and instance profile, and pass the build role', () => {
    const exec = policy('portal-cfn-execution-iam-policy.json');
    for (const arn of [station, buildRole, role('DDAStationProvisioningRole'), role('dda-build-role')]) {
      for (const action of ['iam:CreateRole', 'iam:DeleteRole', 'iam:PutRolePolicy', 'iam:AttachRolePolicy',
        'iam:PutRolePermissionsBoundary', 'iam:TagRole']) {
        expect({ action, arn, allowed: allows(exec, action, arn) }).toEqual({ action, arn, allowed: true });
      }
    }
    for (const arn of [buildProfile, profile('dda-build-role')]) {
      for (const action of ['iam:CreateInstanceProfile', 'iam:AddRoleToInstanceProfile', 'iam:DeleteInstanceProfile']) {
        expect({ action, arn, allowed: allows(exec, action, arn) }).toEqual({ action, arn, allowed: true });
      }
    }
    expect(allows(exec, 'iam:PassRole', buildRole)).toBe(true);
  });

  test('the boundary lets the portal roles change the suffixed roles and pass the build role', () => {
    const boundary = policy('portal-permissions-boundary-policy.json');
    for (const arn of [station, buildRole]) {
      expect({ arn, allowed: allows(boundary, 'iam:CreateRole', arn) }).toEqual({ arn, allowed: true });
    }
    expect(allows(boundary, 'iam:CreateInstanceProfile', buildProfile)).toBe(true);
    expect(allows(boundary, 'iam:PassRole', buildRole)).toBe(true);
    expect(allows(boundary, 'sts:AssumeRole', station)).toBe(true);
  });

  test('no policy matches a name that only starts like a portal name', () => {
    const files = ['portal-cfn-execution-iam-policy.json', 'portal-permissions-boundary-policy.json'];
    for (const file of files) {
      const statements = policy(file);
      for (const arn of [role('DDAStationProvisioningRoleX'), role('dda-build-roleX'), role('dda-build-roles'),
        profile('dda-build-roleX')]) {
        for (const action of ['iam:CreateRole', 'iam:PutRolePolicy', 'iam:CreateInstanceProfile']) {
          expect({ file, action, arn, allowed: allows(statements, action, arn) })
            .toEqual({ file, action, arn, allowed: false });
        }
      }
    }
  });

  test('the installer may publish the suffixed frontend bucket and read whether the names are taken', () => {
    const installer = policy('portal-installer-policy.json');
    const bucket = `arn:aws:s3:::dda-portal-frontend-${ACCOUNT}${SUFFIX}`;
    for (const [action, arn] of [
      ['s3:ListBucket', bucket], ['s3:PutObject', `${bucket}/index.html`], ['s3:DeleteObject', `${bucket}/old.js`],
      ['s3:ListBucket', `arn:aws:s3:::dda-portal-frontend-${ACCOUNT}`],
      ['iam:GetRole', role('DDAStationProvisioningRole')], ['iam:GetRole', role('dda-build-role')],
      ['iam:GetInstanceProfile', profile('dda-build-role')],
    ]) {
      expect({ action, arn, allowed: allows(installer, action, arn) }).toEqual({ action, arn, allowed: true });
    }
    // Another account's frontend bucket stays out of reach.
    expect(allows(installer, 's3:PutObject', 'arn:aws:s3:::dda-portal-frontend-222222222222/index.html')).toBe(false);
    expect(allows(installer, 's3:PutObject', `arn:aws:s3:::dda-portal-frontend-${ACCOUNT}2/index.html`)).toBe(false);
  });
});
