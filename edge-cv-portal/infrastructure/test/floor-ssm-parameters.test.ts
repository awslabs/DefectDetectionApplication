/**
 * The LocalServer floor parameters under the installer policy.
 *
 * bin/app.ts reads each per-deployment floor from an SSM parameter at synth,
 * with the deployer's credentials, when neither the CDK context nor the
 * floor's shell variable gives it. A least-privilege deployer has exactly
 * iam/portal-installer-policy.json. While that policy did not allow the
 * reads, a floor stored only in SSM was ignored without a word: the Portal
 * got no Layout Check floor and refused every layout_check workflow, and it
 * got the committed RF-DETR-Seg floor instead of the stored one. The Nibbler
 * Inference floor is the third floor with such a parameter and, like the
 * Layout Check floor, has no default.
 *
 * - Static: the installer policy allows ssm:GetParameter on every floor
 *   parameter of lib/context-helpers.ts (each exported *_FLOOR_SSM_PARAMETER)
 *   in the account and region it is filled in for, and in no other.
 * - The real app, run through the CDK CLI as every deploy script runs it,
 *   with a stand-in `aws` first on PATH. The stand-in answers
 *   `ssm get-parameter` from a file of stored parameters and refuses what a
 *   policy document does not allow, with the CLI's error text and exit
 *   status. It opens no connection. Three runs:
 *   1. the installer policy, every floor stored: no read the app makes is
 *      denied, and both floor handlers carry the stored floors;
 *   2. the installer policy as it was before it named the floor parameters:
 *      the synth still succeeds, one warning per floor names the parameter
 *      and the CLI's error, and the handlers carry the defaults;
 *   3. the installer policy, nothing stored: no warning, the defaults.
 *
 * The CLI is asked for EdgeCVPortalAuthStack alone (--exclusively), so it
 * bundles no asset of the other stacks. The app still synthesizes every
 * stack, and the test reads the ComputeStack template from the cloud
 * assembly. Environment isolation follows
 * portal-app-without-shared-authorizer.test.ts.
 */
import { spawn } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as helpers from '../lib/context-helpers';

const INFRA_DIR = path.join(__dirname, '..');
const INSTALLER_POLICY = path.join(INFRA_DIR, '..', 'iam', 'portal-installer-policy.json');
const ACCOUNT = '111111111111';
const REGION = 'us-east-1';

const LAYOUT_PARAMETER = helpers.LAYOUT_CHECK_FLOOR_SSM_PARAMETER;
const SEG_PARAMETER = helpers.RFDETR_SEG_FLOOR_SSM_PARAMETER;
const NIBBLER_PARAMETER = helpers.NIBBLER_INFERENCE_FLOOR_SSM_PARAMETER;
const LAYOUT_VARIABLE = 'WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS';
const SEG_VARIABLE = 'WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS';
const NIBBLER_VARIABLE = 'WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS';
const FLOOR_HANDLERS = ['workflow_packaging.handler', 'deployments.handler'];

/** Every floor parameter the app can read: the exported *_FLOOR_SSM_PARAMETER constants. */
const FLOOR_PARAMETERS: string[] = Object.entries(helpers)
  .filter(([name, value]) => /_FLOOR_SSM_PARAMETER$/.test(name) && typeof value === 'string')
  .map(([, value]) => value as string)
  .sort();

/** What the stand-in holds for each floor parameter in the first run. */
const STORED_LAYOUT = { x86_64: '1.0.60' };
const STORED_SEG = { arm64_jp6: '1.0.90' };
const STORED_NIBBLER = { arm64_nvidia: '1.0.3' };
const storedFloors = (): Record<string, string> => {
  const stored: Record<string, string> = {};
  for (const parameter of FLOOR_PARAMETERS) stored[parameter] = JSON.stringify({ arm64_jp6: '1.0.1' });
  stored[LAYOUT_PARAMETER] = JSON.stringify(STORED_LAYOUT);
  stored[SEG_PARAMETER] = JSON.stringify(STORED_SEG);
  stored[NIBBLER_PARAMETER] = JSON.stringify(STORED_NIBBLER);
  return stored;
};

type Statement = { Sid?: string; Effect: string; Action: string | string[]; Resource: string | string[] };
const asArray = <T>(v: T | T[]): T[] => (Array.isArray(v) ? v : [v]);
const matches = (pattern: string, value: string, ignoreCase = false): boolean =>
  new RegExp('^' + pattern.replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '$',
    ignoreCase ? 'i' : '').test(value);
/** The policy allows `action` on `arn` (Allow statements only; the conditions are not evaluated). */
const allows = (statements: Statement[], action: string, arn: string): boolean =>
  statements.some((s) => s.Effect === 'Allow' && asArray(s.Action).some((a) => matches(a, action, true))
    && asArray(s.Resource).some((r) => matches(r, arn)));
const parameterArn = (parameter: string, region = REGION, account = ACCOUNT) =>
  `arn:aws:ssm:${region}:${account}:parameter${parameter}`;

/** The installer policy, filled in as iam/setup-account.sh fills it in. */
const installerPolicy = (): Statement[] => JSON.parse(fs.readFileSync(INSTALLER_POLICY, 'utf-8')
  .replace(/ACCOUNT_ID/g, ACCOUNT).replace(/REGION/g, REGION)).Statement;
/** The same policy without the floor parameters: what an installer created from an earlier version holds. */
const earlierInstallerPolicy = (): Statement[] => installerPolicy()
  .map((s) => ({
    ...s,
    Resource: asArray(s.Resource).filter((r) => !FLOOR_PARAMETERS.some((p) => r.endsWith(`:parameter${p}`))),
  }))
  .filter((s) => s.Resource.length > 0);

describe('the installer policy and the floor parameters', () => {
  test('the app reads the Layout Check and the RF-DETR-Seg floor parameter', () => {
    expect(FLOOR_PARAMETERS).toEqual(expect.arrayContaining([LAYOUT_PARAMETER, SEG_PARAMETER]));
  });

  test('the app reads the Nibbler Inference floor parameter too', () => {
    expect(FLOOR_PARAMETERS).toContain(NIBBLER_PARAMETER);
  });

  test.each(FLOOR_PARAMETERS)('the policy allows ssm:GetParameter on %s', (parameter) => {
    expect(allows(installerPolicy(), 'ssm:GetParameter', parameterArn(parameter))).toBe(true);
  });

  test('in its own account and region only', () => {
    for (const parameter of FLOOR_PARAMETERS) {
      for (const arn of [parameterArn(parameter, REGION, '222222222222'), parameterArn(parameter, 'eu-west-1')]) {
        expect({ arn, allowed: allows(installerPolicy(), 'ssm:GetParameter', arn) }).toEqual({ arn, allowed: false });
      }
    }
  });
});

// The stand-in for the AWS CLI. FAKE_AWS_POLICY is a policy document, the
// caller's only permissions: an Allow statement without a Condition allows,
// and nothing else does. FAKE_AWS_PARAMETERS is a JSON object of what SSM
// stores, and FAKE_AWS_LOG gets one line per call. The error texts follow
// the CLI's "An error occurred (<code>) when calling the GetParameter
// operation" form, which newer versions start with "aws: [ERROR]:", and 254
// is the exit status of version 2 of the CLI for an error of the service.
const FAKE_AWS = String.raw`
const fs = require('fs');
const args = process.argv.slice(2);
const log = (line) => fs.appendFileSync(process.env.FAKE_AWS_LOG, line + '\n');
const option = (name) => (args.indexOf(name) >= 0 ? args[args.indexOf(name) + 1] : undefined);
if (args[0] !== 'ssm' || args[1] !== 'get-parameter') {
  log('UNSUPPORTED ' + args.join(' '));
  process.stderr.write('stand-in aws: only ssm get-parameter is answered\n');
  process.exit(2);
}
const name = option('--name');
const arn = 'arn:aws:ssm:' + option('--region') + ':${ACCOUNT}:parameter' + name;
const asArray = (v) => (Array.isArray(v) ? v : [v]);
const matches = (pattern, value) =>
  new RegExp('^' + pattern.replace(/[.+^$\{}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '$').test(value);
const statements = JSON.parse(fs.readFileSync(process.env.FAKE_AWS_POLICY, 'utf-8')).Statement;
const allowed = statements.some((s) => s.Effect === 'Allow' && !s.Condition
  && asArray(s.Action).some((a) => matches(a.toLowerCase(), 'ssm:getparameter'))
  && asArray(s.Resource).some((r) => matches(r, arn)));
if (!allowed) {
  log('DENIED ' + name);
  process.stderr.write('\nAn error occurred (AccessDeniedException) when calling the GetParameter operation: '
    + 'User: arn:aws:sts::${ACCOUNT}:assumed-role/DDAInstaller/deploy is not authorized to perform: '
    + 'ssm:GetParameter on resource: ' + arn + ' because no identity-based policy allows the '
    + 'ssm:GetParameter action\n');
  process.exit(254);
}
const stored = JSON.parse(fs.readFileSync(process.env.FAKE_AWS_PARAMETERS, 'utf-8'));
if (!(name in stored)) {
  log('NOTFOUND ' + name);
  process.stderr.write('\nAn error occurred (ParameterNotFound) when calling the GetParameter operation: \n');
  process.exit(254);
}
log('READ ' + name);
process.stdout.write(stored[name] + '\n');
`;

/**
 * The canonical fixture context of the IAM synth gate, minus
 * `sharedAuthorizerId` (portal-app-without-shared-authorizer.test.ts). The
 * trusted list comes from the context, so the app reads no parameter for it.
 */
const FIXTURE_CONTEXT = [
  '--context', 'portalAccountId=111111111111',
  '--context', 'externalId=fixture-eid',
  '--context', 'trustedUseCaseAccountIds=222222222222,333333333333',
  '--context', 'portalRegistryEnforced=false',
];

interface Run {
  status: number | null;
  stderr: string;
  /** The stand-in's log: `READ|DENIED|NOTFOUND <parameter>` per call. */
  calls: string[];
  /** handler -> floor variable -> the parsed map. */
  floors: Record<string, Record<string, unknown>>;
}

let workdir: string;
let binDir: string;

function synthesize(name: string, policy: Statement[], stored: Record<string, string>): Promise<Run> {
  const dir = path.join(workdir, name);
  fs.mkdirSync(dir);
  const policyFile = path.join(dir, 'policy.json');
  const storedFile = path.join(dir, 'stored.json');
  const logFile = path.join(dir, 'aws.log');
  const outdir = path.join(dir, 'cdk.out');
  fs.writeFileSync(policyFile, JSON.stringify({ Version: '2012-10-17', Statement: policy }));
  fs.writeFileSync(storedFile, JSON.stringify(stored));
  fs.writeFileSync(logFile, '');

  const env: NodeJS.ProcessEnv = { ...process.env };
  for (const key of [
    'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN',
    'AWS_PROFILE', 'AWS_DEFAULT_PROFILE',
    'AWS_CONTAINER_CREDENTIALS_RELATIVE_URI', 'AWS_CONTAINER_CREDENTIALS_FULL_URI',
    'AWS_WEB_IDENTITY_TOKEN_FILE', 'AWS_ROLE_ARN',
    'DETECTOR_EXPORT_IMAGE', 'TRUSTED_USECASE_ACCOUNT_IDS',
  ]) {
    delete env[key];
  }
  // No floor comes from the shell, so each one falls through to its parameter.
  for (const key of Object.keys(env)) {
    if (/_FLOOR$/.test(key)) delete env[key];
  }
  env.CDK_DEFAULT_ACCOUNT = ACCOUNT;
  env.CDK_DEFAULT_REGION = REGION;
  env.AWS_SHARED_CREDENTIALS_FILE = path.join(dir, 'no-such-credentials');
  env.AWS_CONFIG_FILE = path.join(dir, 'no-such-config');
  env.AWS_EC2_METADATA_DISABLED = 'true';
  env.PATH = `${binDir}${path.delimiter}${env.PATH ?? ''}`;
  env.FAKE_AWS_POLICY = policyFile;
  env.FAKE_AWS_PARAMETERS = storedFile;
  env.FAKE_AWS_LOG = logFile;

  const readFloors = (): Run['floors'] => {
    const floors: Run['floors'] = {};
    const templatePath = path.join(outdir, 'EdgeCVPortalComputeStack.template.json');
    if (!fs.existsSync(templatePath)) return floors;
    const template = JSON.parse(fs.readFileSync(templatePath, 'utf8')) as {
      Resources: Record<string, { Type: string; Properties: any }>;
    };
    for (const resource of Object.values(template.Resources)) {
      if (resource.Type !== 'AWS::Lambda::Function') continue;
      if (!FLOOR_HANDLERS.includes(resource.Properties.Handler)) continue;
      const variables = resource.Properties.Environment?.Variables ?? {};
      floors[resource.Properties.Handler] = {
        [LAYOUT_VARIABLE]: JSON.parse(variables[LAYOUT_VARIABLE]),
        [SEG_VARIABLE]: JSON.parse(variables[SEG_VARIABLE]),
        [NIBBLER_VARIABLE]: JSON.parse(variables[NIBBLER_VARIABLE]),
      };
    }
    return floors;
  };

  // The CLI the deploy scripts run (`npx cdk ...`), resolved from this package.
  const cdkBin = require.resolve('aws-cdk/bin/cdk');
  return new Promise<Run>((resolve, reject) => {
    const child = spawn(
      process.execPath,
      [cdkBin, 'synth', 'EdgeCVPortalAuthStack', '--exclusively', '--quiet', '--output', outdir, ...FIXTURE_CONTEXT],
      { cwd: INFRA_DIR, env, stdio: ['ignore', 'ignore', 'pipe'] },
    );
    let stderr = '';
    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (chunk: string) => {
      stderr += chunk;
    });
    child.on('error', reject);
    child.on('close', (status) => {
      resolve({
        status,
        stderr,
        calls: fs.readFileSync(logFile, 'utf8').split('\n').filter((line) => line.length > 0),
        floors: status === 0 ? readFloors() : {},
      });
    });
  });
}

/** The lines of a synth's stderr that report a failed read of `parameter`. */
const warningsAbout = (run: Run, parameter: string): string[] =>
  run.stderr.split('\n').filter((line) => line.includes(`Could not read the SSM parameter ${parameter}`));

function expectSynthSucceeded(run: Run): void {
  if (run.status !== 0) {
    throw new Error(`cdk synth exited ${run.status}\n--- stderr ---\n${run.stderr.slice(-4000)}`);
  }
  expect(Object.keys(run.floors).sort()).toEqual([...FLOOR_HANDLERS].sort());
}

let stored: Run;
let earlier: Run;
let nothingStored: Run;

beforeAll(async () => {
  workdir = fs.mkdtempSync(path.join(os.tmpdir(), 'floor-ssm-parameters-'));
  binDir = path.join(workdir, 'bin');
  fs.mkdirSync(binDir);
  const script = path.join(binDir, 'fake-aws.js');
  fs.writeFileSync(script, FAKE_AWS);
  fs.writeFileSync(path.join(binDir, 'aws'), `#!/bin/sh\nexec "${process.execPath}" "${script}" "$@"\n`, { mode: 0o755 });

  // Each run has its own policy, parameters, log and output folder.
  [stored, earlier, nothingStored] = await Promise.all([
    synthesize('stored', installerPolicy(), storedFloors()),
    synthesize('earlier-policy', earlierInstallerPolicy(), storedFloors()),
    synthesize('nothing-stored', installerPolicy(), {}),
  ]);
}, 900_000);

afterAll(() => {
  if (workdir) fs.rmSync(workdir, { recursive: true, force: true });
});

describe('a deploy with exactly the installer policy, the floors stored in SSM', () => {
  test('the synth succeeds', () => {
    expectSynthSucceeded(stored);
  });

  test('the app reads every floor parameter, and no read it makes is denied', () => {
    for (const parameter of FLOOR_PARAMETERS) {
      expect(stored.calls).toContain(`READ ${parameter}`);
    }
    expect(stored.calls.filter((call) => !/^(READ|NOTFOUND) /.test(call))).toEqual([]);
  });

  test('both floor handlers carry the stored floors', () => {
    for (const handler of FLOOR_HANDLERS) {
      expect({ handler, ...stored.floors[handler] }).toEqual({
        handler,
        [LAYOUT_VARIABLE]: STORED_LAYOUT,
        [SEG_VARIABLE]: STORED_SEG,
        [NIBBLER_VARIABLE]: STORED_NIBBLER,
      });
    }
  });

  test('nothing is reported', () => {
    expect(stored.stderr).not.toContain('Could not read the SSM parameter');
  });
});

describe('a deploy whose installer policy predates the floor parameters', () => {
  test('the synth still succeeds', () => {
    expectSynthSucceeded(earlier);
  });

  test('every floor read is denied', () => {
    for (const parameter of FLOOR_PARAMETERS) {
      expect(earlier.calls).toContain(`DENIED ${parameter}`);
    }
  });

  test.each(FLOOR_PARAMETERS)('one warning names %s and the error of the CLI', (parameter) => {
    const warnings = warningsAbout(earlier, parameter);
    expect(warnings).toHaveLength(1);
    const [warning] = warnings;
    expect(warning).toContain('AccessDeniedException');
    expect(warning).toContain(`is not authorized to perform: ssm:GetParameter on resource: ${parameterArn(parameter)}`);
    expect(warning).toContain('iam/portal-installer-policy.json');
    expect(warning).toContain('iam/setup-account.sh portal');
  });

  test('the warnings name what the Portal gets instead', () => {
    const [layout] = warningsAbout(earlier, LAYOUT_PARAMETER);
    expect(layout).toContain('layoutCheckMinLocalServerVersions');
    expect(layout).toContain('LAYOUT_CHECK_FLOOR');
    expect(layout).toContain('no Layout Check floor');
    const [seg] = warningsAbout(earlier, SEG_PARAMETER);
    expect(seg).toContain('rfdetrSegMinLocalServerVersions');
    expect(seg).toContain('RFDETR_SEG_FLOOR');
    expect(seg).toContain('the RF-DETR-Seg floor committed in lib/compute-stack.ts');
    const [nibbler] = warningsAbout(earlier, NIBBLER_PARAMETER);
    expect(nibbler).toContain('nibblerInferenceMinLocalServerVersions');
    expect(nibbler).toContain('NIBBLER_INFERENCE_FLOOR');
    expect(nibbler).toContain('no Nibbler Inference floor');
  });

  test('the handlers carry the defaults: no Layout Check floor, the committed RF-DETR-Seg floor', () => {
    for (const handler of FLOOR_HANDLERS) {
      expect(earlier.floors[handler][LAYOUT_VARIABLE]).toEqual({});
      expect(earlier.floors[handler][SEG_VARIABLE]).toEqual(nothingStored.floors[handler][SEG_VARIABLE]);
      expect(earlier.floors[handler][SEG_VARIABLE]).not.toEqual(STORED_SEG);
    }
  });

  test('and no Nibbler Inference floor', () => {
    for (const handler of FLOOR_HANDLERS) {
      expect(earlier.floors[handler][NIBBLER_VARIABLE]).toEqual({});
    }
  });
});

describe('a deploy with the installer policy and no floor stored', () => {
  test('the synth succeeds', () => {
    expectSynthSucceeded(nothingStored);
  });

  test('every floor read is answered "not found", and none is reported', () => {
    for (const parameter of FLOOR_PARAMETERS) {
      expect(nothingStored.calls).toContain(`NOTFOUND ${parameter}`);
    }
    expect(nothingStored.stderr).not.toContain('Could not read the SSM parameter');
  });

  test('the handlers carry the defaults', () => {
    for (const handler of FLOOR_HANDLERS) {
      expect(nothingStored.floors[handler][LAYOUT_VARIABLE]).toEqual({});
      expect(nothingStored.floors[handler][NIBBLER_VARIABLE]).toEqual({});
      expect(Object.keys(nothingStored.floors[handler][SEG_VARIABLE] as object).length).toBeGreaterThan(0);
    }
  });
});
