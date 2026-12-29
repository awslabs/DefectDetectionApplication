/**
 * Example-level tests for the per-deployment LocalServer floor helpers of
 * `lib/context-helpers.ts` (car-assembly-check tasks 12.2 and 12.5; design §7,
 * DD9): the env-then-SSM context defaults and the floor-map parser, for the
 * Layout_Check key, the RF-DETR-Seg key and the Nibbler Inference key, and the
 * warning of a parameter read that failed. Zero CDK imports, zero synth cost;
 * the template consequences are pinned by layout-check-infra.test.ts,
 * rfdetr-seg-infra.test.ts and nibbler-inference-floor-infra.test.ts, the real
 * app's reads by floor-ssm-parameters.test.ts.
 */
import {
  LAYOUT_CHECK_FLOOR_SSM_PARAMETER,
  MIN_VERSIONS_FLOOR_ARCHES,
  NIBBLER_INFERENCE_FLOOR_SSM_PARAMETER,
  RFDETR_SEG_FLOOR_SSM_PARAMETER,
  layoutCheckFloorDefault,
  minVersionsFloorDefault,
  nibblerInferenceFloorDefault,
  parseLayoutCheckFloor,
  parseMinVersionsFloor,
  parseNibblerInferenceFloor,
  rfDetrSegFloorDefault,
  ssmReadFailure,
} from '../lib/context-helpers';

const ssmReturning = (value: string) => {
  const reads: string[] = [];
  const read = (name: string) => {
    reads.push(name);
    return value;
  };
  return { read, reads };
};
const ssmFailing = () => {
  throw new Error('ParameterNotFound');
};
/** What `execFileSync('aws', ...)` throws when the CLI exits with an error: its stderr on the error. */
const cliError = (stderr: string) =>
  Object.assign(new Error(`Command failed: aws ssm get-parameter\n${stderr}`), { status: 254, stderr });
const cliFailing = (stderr: string) => () => {
  throw cliError(stderr);
};
const ACCESS_DENIED =
  '\nAn error occurred (AccessDeniedException) when calling the GetParameter operation: User: ' +
  'arn:aws:sts::111111111111:assumed-role/DDAInstaller/deploy is not authorized to perform: ssm:GetParameter ' +
  'on resource: arn:aws:ssm:us-east-1:111111111111:parameter/dda-portal/a-floor because no identity-based ' +
  'policy allows the ssm:GetParameter action\n';
const PARAMETER_NOT_FOUND = '\nAn error occurred (ParameterNotFound) when calling the GetParameter operation: \n';

const DEFAULTS = [
  {
    name: 'layoutCheckFloorDefault',
    fn: layoutCheckFloorDefault,
    envVar: 'LAYOUT_CHECK_FLOOR',
    parameter: LAYOUT_CHECK_FLOOR_SSM_PARAMETER,
    contextKey: 'layoutCheckMinLocalServerVersions',
    withoutIt: 'the Portal gets no Layout Check floor and refuses every workflow with a layout_check node',
  },
  {
    name: 'rfDetrSegFloorDefault',
    fn: rfDetrSegFloorDefault,
    envVar: 'RFDETR_SEG_FLOOR',
    parameter: RFDETR_SEG_FLOOR_SSM_PARAMETER,
    contextKey: 'rfdetrSegMinLocalServerVersions',
    withoutIt: 'the Portal gets the RF-DETR-Seg floor committed in lib/compute-stack.ts, whatever the parameter holds',
  },
  {
    name: 'nibblerInferenceFloorDefault',
    fn: nibblerInferenceFloorDefault,
    envVar: 'NIBBLER_INFERENCE_FLOOR',
    parameter: NIBBLER_INFERENCE_FLOOR_SSM_PARAMETER,
    contextKey: 'nibblerInferenceMinLocalServerVersions',
    withoutIt: 'the Portal gets no Nibbler Inference floor and refuses every workflow with a nibbler_inference node',
  },
];

/** The Lambda variable each floor ends up in, by the shell variable of its default. */
const LAMBDA_VARIABLES: Record<string, string> = {
  LAYOUT_CHECK_FLOOR: 'WORKFLOW_LAYOUT_CHECK_MIN_LOCAL_SERVER_VERSIONS',
  RFDETR_SEG_FLOOR: 'WORKFLOW_RFDETR_SEG_MIN_LOCAL_SERVER_VERSIONS',
  NIBBLER_INFERENCE_FLOOR: 'WORKFLOW_NIBBLER_INFERENCE_MIN_LOCAL_SERVER_VERSIONS',
};

describe('the floor SSM parameters', () => {
  test('carry the documented names', () => {
    expect(LAYOUT_CHECK_FLOOR_SSM_PARAMETER).toBe('/dda-portal/layout-check-min-local-server-versions');
    expect(RFDETR_SEG_FLOOR_SSM_PARAMETER).toBe('/dda-portal/rfdetr-seg-min-local-server-versions');
    expect(NIBBLER_INFERENCE_FLOOR_SSM_PARAMETER).toBe('/dda-portal/nibbler-inference-min-local-server-versions');
  });

  test('the accepted arch ids are the workflow_core ones', () => {
    expect(MIN_VERSIONS_FLOOR_ARCHES).toEqual([
      'arm64_cpu',
      'arm64_jp5',
      'arm64_jp6',
      'arm64_jp7',
      'arm64_nvidia',
      'x86_64',
      'x86_64_nvidia',
    ]);
  });
});

describe.each(DEFAULTS)('$name (env, then SSM)', ({ fn, envVar, parameter, contextKey, withoutIt }) => {
  const VALUE = '{"arm64_jp5":"1.0.4"}';
  const OTHER = '{"arm64_jp5":"1.0.9"}';

  test(`env ${envVar} wins and SSM is not read`, () => {
    const ssm = ssmReturning(OTHER);
    expect(fn({ [envVar]: ` ${VALUE} ` }, ssm.read)).toBe(VALUE);
    expect(ssm.reads).toEqual([]);
  });

  test('otherwise the SSM parameter, trimmed', () => {
    const ssm = ssmReturning(`${OTHER}\n`);
    expect(fn({}, ssm.read)).toBe(OTHER);
    expect(ssm.reads).toEqual([parameter]);
  });

  test('a blank env value falls through to SSM', () => {
    const ssm = ssmReturning(OTHER);
    expect(fn({ [envVar]: '   ' }, ssm.read)).toBe(OTHER);
  });

  test('SSM failure, "None" and blank give no default', () => {
    expect(fn({}, ssmFailing)).toBeUndefined();
    expect(fn({}, ssmReturning('None').read)).toBeUndefined();
    expect(fn({}, ssmReturning('  ').read)).toBeUndefined();
  });

  test('the Lambda variable name is not read', () => {
    const lambdaVar = LAMBDA_VARIABLES[envVar];
    expect(lambdaVar).toMatch(/^WORKFLOW_[A-Z_]+_MIN_LOCAL_SERVER_VERSIONS$/);
    expect(fn({ [lambdaVar]: VALUE }, ssmFailing)).toBeUndefined();
  });

  test('is the generic helper with its own variable and parameter', () => {
    const ssm = ssmReturning(OTHER);
    expect(fn({}, ssm.read)).toBe(minVersionsFloorDefault(envVar, parameter, {}, ssm.read));
  });

  test('a denied read gives no default and one warning: the parameter, the reason, what happens instead', () => {
    const warnings: string[] = [];
    expect(fn({}, cliFailing(ACCESS_DENIED), (message) => warnings.push(message))).toBeUndefined();
    expect(warnings).toHaveLength(1);
    const [warning] = warnings;
    expect(warning).toContain(`Could not read the SSM parameter ${parameter}: An error occurred (AccessDeniedException)`);
    expect(warning).toContain('is not authorized to perform: ssm:GetParameter');
    expect(warning).toContain(`unless the CDK context sets ${contextKey} (-c or cdk.json), ${withoutIt}.`);
    expect(warning).toContain(`The shell variable ${envVar} sets the floor without the parameter.`);
    expect(warning).toContain('iam/portal-installer-policy.json');
    expect(warning).toContain('iam/setup-account.sh portal');
    expect(warning).not.toContain('\n');
  });

  test('a parameter that does not exist is not reported', () => {
    const warnings: string[] = [];
    expect(fn({}, cliFailing(PARAMETER_NOT_FOUND), (message) => warnings.push(message))).toBeUndefined();
    expect(fn({}, ssmFailing, (message) => warnings.push(message))).toBeUndefined();
    expect(warnings).toEqual([]);
  });

  test('a value, "None" and blank are not reported, and SSM is not read behind the shell variable', () => {
    const warnings: string[] = [];
    const warn = (message: string) => warnings.push(message);
    expect(fn({}, ssmReturning(OTHER).read, warn)).toBe(OTHER);
    expect(fn({}, ssmReturning('None').read, warn)).toBeUndefined();
    expect(fn({}, ssmReturning('  ').read, warn)).toBeUndefined();
    expect(fn({ [envVar]: VALUE }, cliFailing(ACCESS_DENIED), warn)).toBe(VALUE);
    expect(warnings).toEqual([]);
  });

  test('a failed read without a warn function is still no default', () => {
    expect(fn({}, cliFailing(ACCESS_DENIED))).toBeUndefined();
  });
});

describe('ssmReadFailure', () => {
  test('a parameter that does not exist is no failure', () => {
    expect(ssmReadFailure(cliError(PARAMETER_NOT_FOUND))).toBeUndefined();
    expect(ssmReadFailure(new Error('ParameterNotFound'))).toBeUndefined();
  });

  test('a denied read is the error of the CLI on one line', () => {
    const reason = ssmReadFailure(cliError(ACCESS_DENIED));
    expect(reason).toBe(ACCESS_DENIED.trim());
    expect(reason).not.toContain('\n');
  });

  test('several lines become one, and a closing period goes', () => {
    const stderr = 'Unable to locate credentials.\n  You can configure credentials by running "aws configure".\n';
    expect(ssmReadFailure(cliError(stderr))).toBe(
      'Unable to locate credentials. You can configure credentials by running "aws configure"',
    );
  });

  test('without output of the CLI the reason is the message of the error', () => {
    const missingCli = Object.assign(new Error('spawnSync aws ENOENT'), { code: 'ENOENT' });
    expect(ssmReadFailure(missingCli)).toBe('spawnSync aws ENOENT');
    expect(ssmReadFailure(Object.assign(new Error('Command failed: aws'), { stderr: '  \n' }))).toBe(
      'Command failed: aws',
    );
    expect(ssmReadFailure('the read failed')).toBe('the read failed');
  });

  test('an error that starts with "aws: [ERROR]:", as newer versions of the CLI print it', () => {
    const noCredentials =
      'aws: [ERROR]: An error occurred (NoCredentials): Unable to locate credentials. ' +
      'You can configure credentials by running "aws login".\n';
    expect(ssmReadFailure(cliError(noCredentials))).toBe(noCredentials.trim().slice(0, -1));
    expect(ssmReadFailure(cliError(`aws: [ERROR]: ${PARAMETER_NOT_FOUND.trim()}\n`))).toBeUndefined();
  });

  test('a long output is cut', () => {
    const reason = ssmReadFailure(cliError('x'.repeat(5000)));
    expect(reason).toBe(`${'x'.repeat(600)}...`);
  });

  test('minVersionsFloorDefault hands the reason to its reporter', () => {
    const reasons: string[] = [];
    expect(
      minVersionsFloorDefault('A_FLOOR', '/dda-portal/a-floor', {}, cliFailing(ACCESS_DENIED), (reason) =>
        reasons.push(reason),
      ),
    ).toBeUndefined();
    expect(reasons).toEqual([ACCESS_DENIED.trim()]);
  });
});

describe('parseLayoutCheckFloor', () => {
  test('absent, null and blank resolve to {}', () => {
    for (const value of [undefined, null, '', '  ']) {
      expect(parseLayoutCheckFloor(value)).toEqual({});
    }
  });

  test("'{}' is {}", () => {
    expect(parseLayoutCheckFloor('{}')).toEqual({});
  });

  test('a valid map round-trips as a string and as an object', () => {
    const floor = { arm64_jp5: '1.0.4', x86_64: '1.0.60' };
    expect(parseLayoutCheckFloor(JSON.stringify(floor))).toEqual(floor);
    expect(parseLayoutCheckFloor(floor)).toEqual(floor);
  });

  test.each([['nonsense'], ['[]'], ['{"arm64_jp9": "1.0.0"}'], ['{"arm64_jp5": "1.0"}'], [{ arm64_jp5: 4 }], [42]])(
    '%p throws naming the key and the parameter',
    (value) => {
      expect(() => parseLayoutCheckFloor(value)).toThrow(/layoutCheckMinLocalServerVersions/);
      expect(() => parseLayoutCheckFloor(value)).toThrow(LAYOUT_CHECK_FLOOR_SSM_PARAMETER);
    },
  );

  test('the message names the offending entry', () => {
    expect(() => parseLayoutCheckFloor('{"arm64_jp9": "1.0.0"}')).toThrow(/arm64_jp9: "1\.0\.0"/);
    expect(() => parseLayoutCheckFloor('{"arm64_jp5": "1.0"}')).toThrow(/arm64_jp5: "1\.0"/);
  });
});

describe('parseNibblerInferenceFloor', () => {
  test('absent, null and blank resolve to {}', () => {
    for (const value of [undefined, null, '', '  ']) {
      expect(parseNibblerInferenceFloor(value)).toEqual({});
    }
  });

  test("'{}' is {}", () => {
    expect(parseNibblerInferenceFloor('{}')).toEqual({});
  });

  test('a valid map round-trips as a string and as an object', () => {
    const floor = { arm64_nvidia: '1.0.3', x86_64: '1.0.60' };
    expect(parseNibblerInferenceFloor(JSON.stringify(floor))).toEqual(floor);
    expect(parseNibblerInferenceFloor(floor)).toEqual(floor);
  });

  test.each([
    ['nonsense'],
    ['[]'],
    ['{"arm64_jp9": "1.0.0"}'],
    ['{"arm64_nvidia": "1.0"}'],
    [{ arm64_nvidia: 4 }],
    [42],
  ])('%p throws naming the key and the parameter', (value) => {
    expect(() => parseNibblerInferenceFloor(value)).toThrow(/nibblerInferenceMinLocalServerVersions/);
    expect(() => parseNibblerInferenceFloor(value)).toThrow(NIBBLER_INFERENCE_FLOOR_SSM_PARAMETER);
  });

  test('the message names the offending entry', () => {
    expect(() => parseNibblerInferenceFloor('{"arm64_jp9": "1.0.0"}')).toThrow(/arm64_jp9: "1\.0\.0"/);
    expect(() => parseNibblerInferenceFloor('{"arm64_nvidia": "1.0"}')).toThrow(/arm64_nvidia: "1\.0"/);
  });
});

describe('parseMinVersionsFloor with the Seg key', () => {
  const parseSeg = (value: unknown) =>
    parseMinVersionsFloor('rfdetrSegMinLocalServerVersions', RFDETR_SEG_FLOOR_SSM_PARAMETER, value);

  test('absent, null and blank are undefined (the committed default applies)', () => {
    for (const value of [undefined, null, '', '  ']) {
      expect(parseSeg(value)).toBeUndefined();
    }
  });

  test("'{}' is a configured empty map", () => {
    expect(parseSeg('{}')).toEqual({});
    expect(parseSeg({})).toEqual({});
  });

  test('a valid map round-trips as a string and as an object', () => {
    const floor = { arm64_jp5: '1.0.4' };
    expect(parseSeg(JSON.stringify(floor))).toEqual(floor);
    expect(parseSeg(floor)).toEqual(floor);
  });

  test.each([['nonsense'], ['[]'], ['{"arm64_jp9": "1.0.0"}'], ['{"arm64_jp5": "1.0"}']])(
    '%p throws naming the key and the parameter',
    (value) => {
      expect(() => parseSeg(value)).toThrow(/rfdetrSegMinLocalServerVersions/);
      expect(() => parseSeg(value)).toThrow(RFDETR_SEG_FLOOR_SSM_PARAMETER);
    },
  );
});
