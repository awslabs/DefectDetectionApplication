/**
 * The Docker fallback of the ImagingLayer and VideoLayer bundling installs
 * the same x86_64 wheels as the local step, whatever the build host is.
 *
 * Both layers bundle with the host's `pip` first and fall back to the Lambda
 * python3.12 bundling image when that fails. Docker pulls that image in the
 * build host's architecture, so a fallback `pip install` without the target
 * flags installed the container's wheels. On an arm64 host with no pip on
 * PATH that put aarch64 Pillow, OpenCV and numpy into layers of x86_64
 * functions: the synth succeeded, under the same asset hash as the correct
 * layer, and the functions failed at import.
 *
 * This suite synthesizes the ComputeStack and the SyntheticDataStack with a
 * `pip` that records its arguments and fails, and a `docker` that records its
 * arguments and leaves a file in the output directory. It needs neither
 * Docker nor the network, and it reads the commands both steps ran.
 */
import * as cdk from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { ComputeStack } from '../lib/compute-stack';
import { StorageStack } from '../lib/storage-stack';
import { SyntheticDataStack } from '../lib/synthetic-data-stack';

const TRUSTED_USECASE_ACCOUNT = '111111111111';
const LAYERS_DIR = path.join(__dirname, '../../backend/layers');
const BUNDLING_IMAGE = 'public.ecr.aws/sam/build-python3.12';

/** The pip options that decide which wheels are installed. */
const WHEEL_TARGET_FLAGS = ['--platform', '--implementation', '--python-version'];

let stubDir: string;
let pipCalls: string[][];
let dockerCalls: string[][];

/** A stand-in tool that writes each invocation's arguments to `<name>-calls/<n>`. */
function writeStub(name: string, body: string[]): void {
  fs.mkdirSync(path.join(stubDir, `${name}-calls`));
  const script = [
    '#!/bin/bash',
    `calls="$(dirname "$0")/${name}-calls"`,
    'printf "%s\\n" "$@" > "$calls/$(ls "$calls" | wc -l | tr -d " ")"',
    ...body,
    '',
  ].join('\n');
  fs.writeFileSync(path.join(stubDir, name), script, { mode: 0o755 });
}

/** The recorded invocations of a stand-in tool, in order, one argument list each. */
function callsOf(name: string): string[][] {
  const dir = path.join(stubDir, `${name}-calls`);
  return fs
    .readdirSync(dir)
    .map(Number)
    .sort((a, b) => a - b)
    .map((n) => fs.readFileSync(path.join(dir, String(n)), 'utf8').trimEnd().split('\n'));
}

/** The value that follows `flag` in an argument list. */
function valueOf(args: string[], flag: string): string | undefined {
  const index = args.indexOf(flag);
  return index < 0 ? undefined : args[index + 1];
}

/** The local step's `pip install` for a layer: the call that names its requirements.txt. */
function localPipInstall(layer: string): string[] {
  const requirements = path.join(LAYERS_DIR, layer, 'requirements.txt');
  const calls = pipCalls.filter((args) => valueOf(args, '-r') === requirements);
  expect(calls).toHaveLength(1);
  return calls[0];
}

/** The `docker run` that bundled a layer: the call that mounts its source directory. */
function dockerRun(layer: string): string[] {
  const mount = `${path.join(LAYERS_DIR, layer)}:/asset-input`;
  const calls = dockerCalls.filter((args) => args.some((arg) => arg.startsWith(mount)));
  expect(calls).toHaveLength(1);
  return calls[0];
}

/** The words of the `pip install` a `docker run ... bash -c <script>` executed. */
function fallbackPipInstall(layer: string): string[] {
  const script = dockerRun(layer)[dockerRun(layer).length - 1];
  const install = script.split('&&')[0].trim().split(/\s+/);
  expect(install.slice(0, 2)).toEqual(['pip', 'install']);
  return install;
}

beforeAll(() => {
  stubDir = fs.mkdtempSync(path.join(os.tmpdir(), 'layer-fallback-'));
  // A pip that cannot install anything, as on a host without a usable pip.
  writeStub('pip', ['echo "pip: this host cannot install wheels" >&2', 'exit 1']);
  // `docker run -v <dir>:/asset-output ...`: leave a file where the container
  // would have installed the wheels, so the bundling counts as done.
  writeStub('docker', [
    'for arg in "$@"; do',
    '  case "$arg" in',
    '    *:/asset-output*) mkdir -p "${arg%%:/asset-output*}/python" && : > "${arg%%:/asset-output*}/python/bundled-by-docker" ;;',
    '  esac',
    'done',
    'exit 0',
  ]);

  const saved = {
    PATH: process.env.PATH,
    CDK_DOCKER: process.env.CDK_DOCKER,
    DDA_VIDEO_LAYER_CACHE: process.env.DDA_VIDEO_LAYER_CACHE,
  };
  // The local steps pass process.env to pip, so they find the stand-in first.
  process.env.PATH = `${stubDir}${path.delimiter}${saved.PATH ?? ''}`;
  // CDK starts the container runtime without an env of its own, so under jest
  // a PATH change does not reach it; it does read CDK_DOCKER for the command.
  process.env.CDK_DOCKER = path.join(stubDir, 'docker');
  // An empty cache: the video layer's local step has to run pip.
  process.env.DDA_VIDEO_LAYER_CACHE = path.join(stubDir, 'video-layer-cache');
  cdk.AssetStaging.clearAssetHashCache();
  try {
    const app = new cdk.App();
    const storage = new StorageStack(app, 'Storage');
    const deps = new cdk.Stack(app, 'Deps');
    const userPool = new cognito.UserPool(deps, 'Pool');
    new ComputeStack(app, 'Compute', {
      userPool,
      useCasesTable: storage.useCasesTable,
      userRolesTable: storage.userRolesTable,
      devicesTable: storage.devicesTable,
      auditLogTable: storage.auditLogTable,
      trainingJobsTable: storage.trainingJobsTable,
      labelingJobsTable: storage.labelingJobsTable,
      labelingTeamsTable: storage.labelingTeamsTable,
      labelingTasksTable: storage.labelingTasksTable,
      preLabeledDatasetsTable: storage.preLabeledDatasetsTable,
      modelsTable: storage.modelsTable,
      deploymentsTable: storage.deploymentsTable,
      settingsTable: storage.settingsTable,
      componentsTable: storage.componentsTable,
      sharedComponentsTable: storage.sharedComponentsTable,
      dataAccountsTable: storage.dataAccountsTable,
      workflowsTable: storage.workflowsTable,
      workflowVersionsTable: storage.workflowVersionsTable,
      testDatasetsTable: storage.testDatasetsTable,
      testRunsTable: storage.testRunsTable,
      workflowChatSessionsTable: storage.workflowChatSessionsTable,
      cameraRegistryTable: storage.cameraRegistryTable,
      deviceRegistrationsTable: storage.deviceRegistrationsTable,
      portalArtifactsBucket: storage.portalArtifactsBucket,
      trustedUseCaseAccountIds: [TRUSTED_USECASE_ACCOUNT],
    });
    new SyntheticDataStack(app, 'SyntheticData', {
      useCasesTable: storage.useCasesTable,
      userRolesTable: storage.userRolesTable,
      auditLogTable: storage.auditLogTable,
      settingsTable: storage.settingsTable,
      trainingJobsTable: storage.trainingJobsTable,
      trustedUseCaseAccountIds: [TRUSTED_USECASE_ACCOUNT],
      userPool,
      restApiId: 'testrestapiid',
      restApiRootResourceId: 'testrootresourceid',
      apiStageName: 'prod',
    });
    app.synth();
  } finally {
    process.env.PATH = saved.PATH;
    if (saved.CDK_DOCKER === undefined) delete process.env.CDK_DOCKER;
    else process.env.CDK_DOCKER = saved.CDK_DOCKER;
    if (saved.DDA_VIDEO_LAYER_CACHE === undefined) delete process.env.DDA_VIDEO_LAYER_CACHE;
    else process.env.DDA_VIDEO_LAYER_CACHE = saved.DDA_VIDEO_LAYER_CACHE;
    cdk.AssetStaging.clearAssetHashCache();
  }
  pipCalls = callsOf('pip');
  dockerCalls = callsOf('docker');
}, 300_000);

afterAll(() => {
  fs.rmSync(stubDir, { recursive: true, force: true });
});

describe('ImagingLayer and VideoLayer bundling when the host pip fails', () => {
  test.each(['imaging', 'video'])(
    'the %s layer falls back to the python3.12 bundling image, run in the host architecture',
    (layer) => {
      const run = dockerRun(layer);
      expect(run[0]).toBe('run');
      expect(run).toContain(BUNDLING_IMAGE);
      // No docker --platform: the container is not emulated, pip only
      // downloads and unpacks the wheels it is told to.
      expect(run.slice(0, run.indexOf(BUNDLING_IMAGE))).not.toContain('--platform');
    },
  );

  test.each([
    ['imaging', 'manylinux_2_28_x86_64'],
    ['video', 'manylinux2014_x86_64'],
  ])('the %s fallback installs %s wheels for CPython 3.12, wheels only', (layer, platform) => {
    const install = fallbackPipInstall(layer);
    expect(valueOf(install, '--platform')).toBe(platform);
    expect(valueOf(install, '--implementation')).toBe('cp');
    expect(valueOf(install, '--python-version')).toBe('3.12');
    expect(install).toContain('--only-binary=:all:');
    expect(valueOf(install, '-r')).toBe('requirements.txt');
    expect(valueOf(install, '-t')).toBe('/asset-output/python');
  });

  test.each(['imaging', 'video'])(
    'the %s fallback names the same wheels as the local step',
    (layer) => {
      const local = localPipInstall(layer);
      const fallback = fallbackPipInstall(layer);
      for (const flag of WHEEL_TARGET_FLAGS) {
        expect(valueOf(local, flag)).toBeDefined();
        expect([flag, valueOf(fallback, flag)]).toEqual([flag, valueOf(local, flag)]);
      }
      expect(local).toContain('--only-binary=:all:');
      expect(fallback).toContain('--only-binary=:all:');
    },
  );

  test('the video fallback still drops the OpenCV Haar cascades', () => {
    const script = dockerRun('video')[dockerRun('video').length - 1];
    expect(script).toMatch(/&& rm -rf \/asset-output\/python\/cv2\/data$/);
    expect(fallbackPipInstall('video')).toContain('--no-compile');
  });

  test('both stacks bundle the imaging layer once, with one set of options', () => {
    // ComputeStack's ImagingLayer and SyntheticDataStack's SyntheticImagingLayer
    // share one asset only while their bundling options are identical.
    expect(pipCalls.filter((args) => valueOf(args, '-r') === path.join(LAYERS_DIR, 'imaging', 'requirements.txt'))).toHaveLength(1);
    expect(dockerCalls.filter((args) => args.some((arg) => arg.startsWith(`${path.join(LAYERS_DIR, 'imaging')}:/asset-input`)))).toHaveLength(1);
  });
});
