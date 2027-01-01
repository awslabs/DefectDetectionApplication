---
inclusion: always
---

# Greengrass Component Builds (JP5 / JP6 / JP7)

## CRITICAL: never run two component build variants at the same time

JP5, JP6, and JP7 (and any other target) builds **must run strictly one variant at a time**.
Running two builds of the same platform and checkout/variant concurrently **corrupts the model versioning** (the builds on each variant
share the `NEXT_PATCH` version resolution plus the working directories and
docker image tags — `greengrass-build/`, `custom-build/`, and the shared
`edgemlsdk` / `flask-app` / `react-webapp` image tags — so concurrent runs
clobber each other and produce wrong/duplicate model versions).

**If two builds are ever running at once with the same architecture and jetpack: STOP BOTH immediately, then restart
one at a time.** Do not let a second build start until the first has fully
finished.

## How to build

`gdk component build` builds the single component named in `gdk-config.json`.
The gdk config schema allows exactly ONE entry under `component`, so the file
holds one target at a time. To build multiple targets, build them
**sequentially**, swapping the component name in `gdk-config.json` between runs
(JP7 = `aws.edgeml.dda.LocalServer.arm64JP7`, JP6 =
`aws.edgeml.dda.LocalServer.arm64JP6`, JP5 =
`aws.edgeml.dda.LocalServer.arm64JP5`). Every entry follows the same structure
with the custom build command `bash build-custom.sh <component-name>
NEXT_PATCH`. The target (JP5 vs JP6 vs JP7) is derived from the component name
by `build-custom.sh`. `run_jp_builds.sh` automates the swap (e.g.
`TARGETS="7" ./run_jp_builds.sh`).

The published version defaults to the latest registered version + 1
(`NEXT_PATCH`); `COMPONENT_VERSION_OVERRIDE=<N.N.N>` on the publish run
(`SKIP_BUILD=1`) of `gdk-component-build-and-publish.sh` publishes at that
version on the ECR + S3 path (the only path that honours it, and the one every
LocalServer takes, its artifacts exceeding 2 GB) to lift an account's lineage
above a floor that is a fixed literal, while a per-deployment floor (Layout
Check, RF-DETR-Seg, Nibbler Inference) is set to the published version
instead; the script does not validate the value (`N.N.N`, above the latest
registered version, not yet published).

- Build only (no AWS creds needed): `gdk component build`.
- `gdk-config.json` is a build artifact excluded from commits; swapping it per
  target is fine, but restore it when done.
- Each target runs a full GPU `onnxruntime` source build by default
  (`ONNXRUNTIME_GPU=1` for JP5/JP6/JP7), so a single target takes ~1–2h.
- Capture each target's output to its own log: `.gdk_build_jp7.log` /
  `.gdk_build_jp6.log` / `.gdk_build_jp5.log`.

## Before dispatching any build

Check that no build is already running:

```
pgrep -af "gdk component build"
pgrep -af "build-custom.sh"
```

If either returns a process, do **not** start another build — wait for it to
finish (or stop it) first.

**Address the security preservation gate BEFORE starting the build.** The gate
runs late in the build (after the ~1h compile), so a stale baseline wastes the
whole build. Pre-build check:

1. See whether any preservation-tracked file changed since the last green
   build: `git status`/`git diff` against `src/docker-compose.yaml`, the
   backend/frontend/edgemlsdk Dockerfiles, `src/backend/requirements.txt`,
   the recipe variants, and `station_install/setup_station.sh`.
2. If any did, rebaseline the affected hashes NOW (see "Security preservation
   gate" section below) and run the preservation suite in the flask-app
   container to confirm it passes — before kicking off the build.
3. Move `edge-cv-portal/infrastructure/cdk.out` aside (`mv cdk.out
   cdk.out.bak-$(date +%Y%m%dT%H%M%SZ)`) — the cdk.out drift guard fails the
   gate if unbaselined copies exist.
4. **Do NOT run a portal deploy (deploy-portal.sh / deploy-infrastructure.sh /
   deploy-frontend.sh) while a component build is running.** Portal deploys
   regenerate `cdk.out` mid-build and the security gate (which runs AFTER the
   ~1h compile) fails on the drift guard, wasting the whole build. Sequence
   them: portal deploy fully finishes → move cdk.out aside → start the build.
5. **ALWAYS run the guard suite and confirm it is green before starting the
   build — never assume it.** This takes seconds and saves the whole build
   when a baseline is stale (a portal deploy having regenerated `cdk.out` is
   the classic cause):
   ```
   python3 -m pytest \
     test/backend-test/security/preservation/test_preservation_out_of_scope_guard.py \
     test/backend-test/security/preservation/test_preservation_secrets_out_of_scope_guard.py \
     -p no:cacheprovider --noconftest -q
   ```
   If the cdk.out drift guards fail, either move `cdk.out` aside (step 3) or
   add the new copies' sha256 entries to
   `test/backend-test/security/preservation/cdk_out_baseline.json` and
   `.../secrets_cdk_out_baseline.json`, re-run the guards, and only start the
   build once they pass. When practical, run the full preservation suite in
   the flask-app container too (see "Security preservation gate" below).
6. Only then start the build.

## CRITICAL: test new on-device edge features on real hardware before committing

Any change that runs **on the edge device** (the LocalServer backend/frontend
under `src/`, the workflow engine, Triton/model handling, GStreamer pipelines,
camera sync, Greengrass IPC usage, output bindings, the on-device `docker-compose`,
recipes, or host scripts) **must be verified on a real device before it is
committed** — not only in unit tests or the flask-app container.

Rationale: edge behavior depends on hardware/runtime specifics that host and
container tests do not reproduce (Jetson GPU/TensorRT/CUDA, JetPack GLIBC,
Greengrass IPC/Nucleus, native `awscrt`/`aws-c-event-stream`, real cameras and
OPC UA/network peers, model load timing). Several production incidents got
through green unit tests and only surfaced on device (e.g. the `awscrt`
"Continuation ref count has gone negative" abort, the Triton model-load race,
the SecureTunneling GLIBC incompatibility, negative-coordinate graph clipping).

Required before committing an on-device change:

1. Build the affected component and deploy (or hot-patch) it to a real device
   of the matching arch (JP5 and/or JP6 — test on every arch the change
   touches; do not assume JP5 behavior implies JP6 or vice versa).
2. Exercise the actual feature end-to-end on the device (run the workflow, hit
   the endpoint, drive the camera/inference/output path — whatever the change
   affects) and confirm it works AND that the backend stays healthy (no crash,
   no container restart, no crash-loop) for a sustained period, not just at
   startup.
3. Only then commit, and state in the commit/PR what was verified on which
   device(s).

For fast iteration you may hot-patch the running container to validate before a
full rebuild, but the change is not "done" until it has been verified on device
from a real built+deployed component. Unit tests and container runs are
necessary but **not sufficient** to call an edge feature working.

## Device access in tracked files: placeholders, never the values

The repository is public. What is pushed stays readable in its history, in
its pull requests and in its forks, also after a later commit takes it out
of the file. A session that works on a device writes down the commands it
ran, and the route to the device, its login name and its password are part
of them. So:

- **Do not write a device's route, login name or password into a tracked
  file.** The route is the host name or address, and the port, by which a
  device is reached; `localhost` and the port of a local tunnel are none.
  This holds for a spec's notes (`tasks.md`, `design.md`, `bugfix.md`), a
  document, a comment, a test and a script, and in the same way for a
  commit message and for the text of a pull request or an issue.
- **Write the command with placeholders:** `<host>`, `<port>`, `<user>` and
  `<password>`, for example
  `sshpass -p <password> ssh -p <port> <user>@<host>`. Keep the command
  itself: it is what the next reader needs. In the running text of a
  Markdown file, put a placeholder into a code span. GitHub shows nothing
  for `<host>` outside one.
- **Say where the values are kept, not what they are.** They are kept
  outside the repository, by the person who runs the lab. A note says so in
  words, for example "route and login: in the operator's record of the lab
  devices, outside the repository". Do not copy a value from there into a
  file of the repository, and do not paste the output of a command that
  shows one. If you do not know where the values are, ask the user.
- **Name a device by its kind:** "the JetPack 6 devkit", "the amd64
  station". That is what "state in the commit/PR what was verified on which
  device(s)" above asks for, not an address.
- **A script, a test or a harness takes the values when it runs,** from a
  variable, a file or the environment, and never from a default that is
  written into it. For SSH with a password that is `sshpass -e`, with
  `SSHPASS` set in the shell that runs the command, or `sshpass -f <file>`.
  A key is better than a password where the device takes one. The
  on-hardware harness reads a device's address from the operator's own
  `test/on-hardware/harness/devices.yaml`, which Git ignores, and takes a
  credential as a reference, `env:VAR_NAME` or `file:~/path`
  (`devices.yaml.example`).
- **Where a test or an example needs a value that parses, take a made-up
  one that is reserved for documentation,** and never one of the lab, also
  not a private address of its network:
  - an address from `192.0.2.0/24`, `198.51.100.0/24` or `203.0.113.0/24`,
    or from `2001:db8::/32`;
  - a host name under `example.com`, `example.org` or `example.net`, or one
    that ends in `.example`, `.invalid` or `.test`;
  - a login name and a password that say what they are, such as
    `made-up-login` and `made-up-0000`.

  Do not copy an address or a host name from another file of the
  repository into a new test or example.
- **A check fails on the pull request** when a tracked file holds a literal
  in one of five forms: behind `sshpass -p`, as the value of `SSHPASS`, on
  the standard input of `sudo -S`, on the standard input of `chpasswd`, and
  as one word in a code span behind `sudo` or `sudo password` in a note. It
  is the step "Tracked credentials check" of the job "Run the suites that
  need no image", which runs `.github/scripts/check_tracked_credentials.py`;
  the top of the script lists the forms, what passes, and how to write a
  line that fails without holding a password. A placeholder, a variable,
  and a read from a file or from the environment pass. Any other text in
  the place fails, a word such as `PASSWORD` or `changeme` included. Do NOT
  weaken the check, and do not write a value in another way to get past it.
- **Run the check on what you have staged, before you commit.** The step
  judges one tree, the merge of the pull request with `main`. It does not
  judge the commits one by one, and a value in any commit that is pushed is
  on GitHub. The check needs no package, reads the files from Git and not
  from the working tree, and prints the place of a finding, never the
  value:
  ```
  python3 .github/scripts/check_tracked_credentials.py "$(git write-tree)"
  ```
  Before a push, run it on every commit that the push adds, which are the
  commits that no branch of `origin` holds yet:
  ```
  (for commit in $(git rev-list HEAD --not --remotes=origin); do
    python3 .github/scripts/check_tracked_credentials.py "$commit" || exit 1
  done)
  ```
  The loop stops at the first commit that fails and ends with status 1
  then, so a `git push` that is chained behind it with `&&` does not run.
  The brackets keep `exit 1` from ending your shell. With `break` in its
  place the loop would end with status 0 whatever a run found.

  The script comes with `main`, as the placeholders in the notes do. A
  branch that does not have the script is older than both. Take `main`
  into the branch first, and run the commands after that.
- **When the check fails, or when you find a value in your own work:**
  1. Search the whole file, and every other file you changed, for the same
     value, and take it out everywhere. The check names one place. It does
     not see the value in a sentence, and a note often repeats it on the
     same line or on the next, for example as the password for `sudo`.
  2. If the commit that holds it is not pushed yet, take it out of that
     commit, not in a later commit. For the last commit that is
     `git commit --amend`. For an earlier commit, make the unpushed
     commits anew without the value. A commit that only takes the value
     out, pushed together with the commit that holds it, puts the value on
     GitHub while the check passes. If the commit is pushed, the last
     point of this section says what to do.
  3. Run the check again, on every commit that the push adds.

  If the check names a line that your work did not touch, the branch is
  older than the placeholder that `main` has in that line. Take `main` into
  the branch, and do not edit the line by hand. The commits that you made
  before that, and have not pushed yet, still hold the old line, so the
  loop fails on them. Run the check on each of those commits by itself
  instead. For each place that it names, the commit's own difference says
  whether the commit wrote the line. This lists the lines that the commit
  wrote in the file, and prints no text of them:
  ```
  git diff --no-color -U0 <commit>~1 <commit> -- :/<file> | grep -o '^@@ [-+,0-9 ]*@@'
  ```
  `<file>` is the path as the check prints it. With `:/` before it, Git
  reads the path from the root of the repository, whatever directory you
  are in. Each line of the output ends in `+<first>,<count> @@`, or in
  `+<first> @@` where the count is one: the commit wrote `<count>` lines
  from line `<first>` on. If the named line is one of them, the finding is
  the commit's own, and step 2 above holds for it, also when the check
  names as many places on the commit before it, `<commit>~1`. A commit
  that writes a new value over the old one names the same number. If the
  named line is not one of them, or nothing is printed, the commit did not
  write it: the line was pushed before the commit was made, so leave the
  commit as it is. Nothing printed means that only if `<file>` names a
  text file of the commit. Nothing is printed also for a path that names
  no file, a mistyped one for example: `git cat-file -e <commit>:<file>`
  prints an error for such a path, and nothing for a file of the commit.
  And nothing is printed for a file that Git takes for binary, whatever
  the commit wrote: Git lists no lines of such a file. The number of
  places is a first look only: a commit that names more places than the
  commit before it holds a value of its own, and the same number says
  nothing. The last commit of the push has to pass.
- **The check knows forms, not values.** It does not see a password in a
  sentence, in a URL or in the option of another program, and it sees no
  host name, address, port or login name at all. Keeping those out is this
  rule. The check only catches what slips past it in the five forms.
- **If a value has been pushed, tell the user:** which file and which
  commit, without repeating the value. It counts as known from then on.
  Taking it out of the file does not take it out of the history, and a
  pushed commit is not rewritten without the user's word, so the password
  has to be changed on every device that takes it. Take the value out of
  the files with a new commit that writes the placeholder. That needs no
  rewrite, and it is what the step judges.

## Security preservation gate: update baselines when you intentionally change a tracked file

The backend build runs a **security preservation gate**
(`test/backend-test/security/preservation/`) that pins the sha256 (or line
count) of security-relevant, "out-of-scope" files against golden baselines in
`test/backend-test/security/baselines/`. Any intentional edit to a tracked
file changes its hash and **fails the build gate** with e.g.:

```
preservation golden 'docker_baseline_out_of_scope.json' changed (F(X) != F'(X))
ERROR: backend unit tests / security audit gate failed
```

This is by design — it forces a conscious baseline update. When the change is
**intended**, recompute the affected hash(es) and update the golden; do NOT
weaken or delete the test.

Files/baselines this commonly affects:
- `src/docker-compose.yaml`, `src/backend/Dockerfile`, `src/frontend/Dockerfile`,
  `src/edgemlsdk/Dockerfile` -> `baselines/docker_baseline_out_of_scope.json`
  (sha256 per file).
- `src/backend/requirements.txt` -> `baselines/dependency_baseline_requirements.txt`
  (dependency list + line count).
- Dockerfile content baselines -> `baselines/docker_baseline_backend_Dockerfile.jp5_masked.txt`
  / `...jp6_masked.txt`.

How to fix (intended change):
1. Recompute the hash of each changed file exactly as the test does — a plain
   file sha256: `sha256sum <path>` (e.g. `sha256sum src/docker-compose.yaml`).
2. Update the matching value in the golden JSON/txt under
   `test/backend-test/security/baselines/` (edit just the changed entry; leave
   the others alone).
3. Re-run the preservation suite in the flask-app container before rebuilding:
   ```
   docker run --rm -v "$(pwd)":/work/repo -w /work/repo \
     -e PYTHONPATH=/work/repo/src/backend:/work/repo/test/backend-test \
     flask-app:latest bash -lc \
     'python3 -m pip install --no-cache-dir --quiet pytest sarge testfixtures hypothesis; \
      python3 -m pytest test/backend-test/security/preservation -q -p no:cacheprovider'
   ```
   `python3` is the backend's interpreter in every backend image (3.10 on JP6,
   3.11 on the others). Do not name `python3.11`: a JP6 image has one too,
   without the backend's packages.

   Mount the checkout at `/work/repo`, not at `/repo`. Every backend image
   keeps its own copy of the backend in `/`. A tree with an `__init__.py` in
   its root (any commit from before that file was deleted) makes pytest 8 and
   later put the parent of the mount point first on `sys.path`. At `/repo`
   that parent is `/`, and tests then import the image's backend instead of
   the checkout's. From that deletion on, `test/backend-test/conftest.py`
   also fails such a run ("backend code was imported from outside the
   checkout") and names the files. That check does not run under
   `--noconftest`.

   Older specs, test docstrings and run plans carry in-container test commands
   that mount at `/repo` or pick the interpreter with
   `command -v python3.11 || command -v python3.10`. This command replaces
   them. Do not copy those.
4. Commit the baseline update alongside the change that caused it, and say in
   the commit which file's hash was rebaselined and why.

Do this proactively: whenever a change touches any preservation-tracked file
above, update its baseline in the same commit so the build gate never fails on
an intended edit.

## Build script baselines: update the baseline when you intentionally change a pinned script

`test/backend-test/build_save_pkgs` pins five scripts against baselines in
`test/backend-test/build_save_pkgs/baselines/`:
- `scripts/portal-build-agent.sh`, `publish-ecr-only.sh`,
  `com.dda.InferenceUploader/build-and-publish.sh`, `src/edgemlsdk/build.sh`
  -> one file each, named after the script's path with `/` replaced by `_`
  plus `.sha256.txt` (e.g. `scripts_portal-build-agent.sh.sha256.txt`). Each
  records the sha256 of the whole script, on one line.
- `build-custom.sh` -> `build_custom_save_masked.txt`, which records the
  script's text without its image save block (around `save_image_tar`). Only
  a change outside that block makes this baseline stale.

The directory also holds the records of the pinned packages of the five
LocalServer backend images: `src_backend_pip_constraints_<image>.sha256.txt`
for the Python lists and `src_backend_apt_snapshot_<image>.sha256.txt` for
the snapshot timestamps and the list of system packages (`jp5`, `jp6`,
`jp7`, `amd64`, `amd64nvidia`). They have their own rules, under "Pinned
Python packages" and "Pinned system packages" below.

A change to one of these scripts must update its baseline **in the same
commit**, although the suite's code and its failure message call the
baselines frozen. The gate in `build-custom.sh` does not run this suite, so
no build fails on a stale baseline here. When the change is **intended**:
1. For a sha256 baseline, write the script's new hash as its one line:
   `sha256sum <script> | cut -d' ' -f1 > <baseline>`.
2. For `build_custom_save_masked.txt`, delete the file and run the suite
   (step 3) once. The suite writes the file anew.
3. Run the suite. It needs pytest and Hypothesis, and no image:
   ```
   python3 -m pytest test/backend-test/build_save_pkgs \
     -p no:cacheprovider --noconftest -q
   ```
   It fails while a baseline does not match its script. The message names the
   baseline file, not the script, and the sha256 test stops at the first
   baseline that does not match.
4. Commit the baseline with the script, and say in the commit which baseline
   was updated and why. Do NOT weaken or delete the test.

## Pinned Python packages: name a list on every pip command, change versions in the lists

Lists in `src/backend/pip_constraints/<image>/` fix the version of every
Python package that pip installs into the LocalServer backend images that
the Build Fleet builds (README.md, section 4.8). Five images have a
directory of their own, and ARM64_NVIDIA takes the lists of JP7:

- `jp5/`, `amd64/` and `amd64nvidia/` hold one list each,
  `requirements-py311.txt`, which says what the finished image holds.
- `jp6/`: `requirements-py310.txt` and `requirements-py311.txt` say what the
  finished image holds for its two interpreters, and
  `py310-before-vllm.constraints` says what the Python 3.10 pip steps before
  the vLLM layer install. `requirements-rainier-engine-py310.txt` says what
  the Engine venv holds: the virtual environment of the Rainier-VL engine,
  `/opt/dda/rainier/venv`, which installs from the two hash locks of
  `src/backend/rainier_engine_env/jp6/`.
- `jp7/`: `requirements-py311.txt` says what the finished image holds,
  `py311-before-vllm.constraints` what the pip steps before the vLLM layer
  install, and `py311-vllm-layer.constraints` what the image holds at the end
  of the vLLM layer. `requirements-rainier-engine-py312.txt` says what the
  Engine venv holds, as its counterpart does in `jp6/`: here the venv is
  made from Ubuntu's Python 3.12 and installs from the two hash locks of
  `src/backend/rainier_engine_env/jp7/`.
- ARM64_NVIDIA (`aws.edgeml.dda.LocalServer.arm64Nvidia`) has no directory.
  `Dockerfile.jp7` builds that image as well, so it takes the `jp7/` lists,
  the two `jp7/` files of "Pinned system packages" below, and both checks.

The rules:

- **Every pip command of a backend Dockerfile names its list** with
  `PIP_CONSTRAINT=/pip_constraints/<image>/<list>` in front of the command.
  In `Dockerfile.jp5`, `Dockerfile` and `Dockerfile.x86_64_nvidia` that is
  the image's one list. In `Dockerfile.jp6` a `python3.11` command names
  `requirements-py311.txt`; a command of the Engine venv,
  `/opt/dda/rainier/venv/bin/`, names `requirements-rainier-engine-py310.txt`
  and no other; any other names `py310-before-vllm.constraints` before the
  vLLM layer and `requirements-py310.txt` from that layer on. In
  `Dockerfile.jp7` a command of the Engine venv names
  `requirements-rainier-engine-py312.txt` and no other; any other names
  `py311-before-vllm.constraints` before the vLLM layer,
  `py311-vllm-layer.constraints` on the vLLM layer and
  `requirements-py311.txt` after it. A script that calls pip gets the
  variable on the command that runs it. The MCP venv's install names none: it
  has its own lock. Do not set the variable with `ENV` or `ARG`, and add no
  step that writes into a list. `test_pip_constraints_jp6.py` (JP6) and
  `test_pip_constraints_variants.py` (the other four images) in
  `test/backend-test/build_save_pkgs` fail otherwise. They need no image:
  ```
  python3 -m pytest test/backend-test/build_save_pkgs \
    -p no:cacheprovider --noconftest -q
  ```
- **A version changes in the lists**, in every list of the image that holds
  the package, and also where `requirements.txt` or a pip command names it
  exactly. Do not add a version to a pip command to get around a list. Each
  image but ARM64_NVIDIA has lists of its own: change those of the image
  that the change is for. README.md, section 4.8, says how to change one
  version and how to take newer versions of everything.
- **The build's last Python step, `check_pip_constraints.py`, fails the image
  build** when the image holds anything other than what its
  `requirements-py310.txt` or `requirements-py311.txt` lists. In
  `Dockerfile.jp6` and `Dockerfile.jp7` the step runs it once more for the
  Engine venv, under the venv's interpreter,
  `/opt/dda/rainier/venv/bin/python`, against the venv's list,
  `requirements-rainier-engine-py310.txt` in the first and
  `requirements-rainier-engine-py312.txt` in the second, without an option.
  Each line it prints names one package. Correct the lists or the step that
  installed the package. Do NOT weaken or skip the check.
- **The JP7 lists name `vllm` without the local label of its version, and
  only `Dockerfile.jp7` gives the check the option `--day-not-compared`.**
  The JP7 build compiles vLLM, and the label of the wheel's version holds
  the day of the build, which no list can name. The lists hold the part
  before the `+`. The option holds the commit of the source and the CUDA
  build and leaves out the day alone; `VLLM_VERSION` and `TORCH_SPEC` of the
  Dockerfile hold the tag of the source and the `torch` it is compiled
  against; nothing holds the day. Do not write the whole version into a
  list: pip then refuses the wheel of any other day, at the end of the vLLM
  layer, about two hours into the build. Do not give the option to another
  package or in another Dockerfile. A change of the vLLM source or of
  `TORCH_SPEC` changes the option and the line of `vllm` in the three lists
  of the image's interpreter together (README.md, section 4.8, "The version
  of vLLM in the JP7 image"). The list of the Engine venv does not name
  `vllm`.
- **`Dockerfile.jp7` builds two images under one set of lists: JP7 and
  ARM64_NVIDIA.** `build-custom.sh` gives the ARM64_NVIDIA build four build
  arguments of its own. They name the GPUs that ONNX Runtime and vLLM are
  compiled for and the target's own line of ONNX Runtime wheels, and they
  switch on two steps that read the compiled GPU code. They add and remove
  no package. A change to a file of `pip_constraints/jp7` or of
  `apt_snapshot/jp7` is a change to both images. Do not add a step that
  installs a package for one of the two alone: a check then fails in one of
  the two builds, in the build that installs the package while the list
  does not name it, and in the other build once the list does.
- **In the two x86 images a line of `setuptools`, `wheel` or `packaging`
  also decides a build tool.** `Dockerfile` and `Dockerfile.x86_64_nvidia`
  run no `get-pip.py`. The pip that their Python brings hands the list on to
  the installs of build tools, so these three lines are the tools that build
  `pycairo`, `PyGObject` and `Jetson.GPIO` from source. In the JetPack
  images the build tools are not held.
- **`src/backend/Dockerfile` also builds the generic ARM64 component, which
  has no list.** In a build for another architecture than amd64 or another
  Ubuntu release than 22.04, the step after the copy of the list empties the
  image's copy of it, and both checks are skipped. Keep that step, and keep
  the checks behind `use_apt_snapshot.sh ... applies`. `build-custom.sh`
  gives the AMD64 build the Ubuntu release of the machine that builds, so
  read the log of an AMD64 build for the `OK` line of each check: the lines
  `not used` and `skipped` mean that the build held nothing.
- **Keep the names of the lists.** A `requirements-py3*.txt` is named so
  that GitHub's dependency graph, and with it Dependabot, reads it. A list of
  the Engine venv, `requirements-rainier-engine-py3*.txt`, keeps a name that
  the graph reads as well, because it says what a finished environment holds.
  A list that ends in `.constraints` is named so that it does not: every
  package it names is in the list of the finished image as well, and the
  versions that only it holds are replaced before the image is finished, so
  its alerts would be doubles or would name versions that the image does not
  ship.
- **A change of a list writes the record of its directory anew in the same
  commit.**
  `test/backend-test/build_save_pkgs/baselines/src_backend_pip_constraints_<image>.sha256.txt`
  holds the sha256 of each list of the image, one line for each, as
  `sha256sum` prints it. From the repository root, for JP6:
  ```
  image=jp6
  sha256sum src/backend/pip_constraints/$image/* \
    > test/backend-test/build_save_pkgs/baselines/src_backend_pip_constraints_$image.sha256.txt
  ```
  Then run the suite above. It fails while a list differs from its line of
  the record, while a list has no line there and while the record is
  missing: the suite never writes these records, unlike the script baselines
  of that directory. It also fails while a list for the steps before or in
  the vLLM layer and the list of the finished image hold a package at two
  versions, unless the header of the first list names the package, and
  while a package that the header names has one version in both. Say in the
  commit which version changed and why. Do NOT weaken or delete these tests,
  and do NOT write a record anew for a change of a list that you did not
  make yourself.
- **`.github/dependabot.yml` tells Dependabot to open no pull request
  against a list. A new directory of lists gets a line in its entry.** The
  entry names the five directories of lists. It switches version updates
  off there (`open-pull-requests-limit: 0`) and ignores every package at
  every version (`ignore`), which Dependabot applies to security updates as
  well. It does not reach the alerts: they are switched on in the
  repository's settings, and an alert for a line of a list stays open until
  the line changes. Before the file had that entry, Dependabot opened pull
  requests against the lists, and one of them may still be open. The next
  rule holds for it.
- **A Dependabot pull request against a list is a notice. Do not merge it
  and do not push to its branch.** It changes the package's line in the lists
  that Dependabot reads and nothing else, so its check "Run the suites that
  need no image" fails at the record. That failing check is what keeps the
  pull request out of `main`: an app, `avm-dependabot-auto-merge`, approves
  some of Dependabot's pull requests in this repository and merges those
  about seven days after they were opened, with no person involved, and no
  file of the repository configures it. A version changes together with a
  build and a check on a device. Make the change in a pull request of your
  own, or close Dependabot's with a comment that says what holds the
  version. README.md, section 4.8, "What holds a version", names what holds
  the versions that cannot move at present.
- **An edit of a backend Dockerfile updates its baselines in the same
  commit**, and the commit names them.
  - `Dockerfile.jp5`, `Dockerfile.jp6`, `Dockerfile.jp7`: delete the masked
    copy and run its test once, which writes the file anew, then write the
    new sha256. For JP6:
    ```
    image=jp6
    rm test/backend-test/security/baselines/docker_baseline_backend_Dockerfile.${image}_masked.txt
    python3 -m pytest \
      test/backend-test/security/preservation/test_preservation_docker_masked_bytes.py \
      -p no:cacheprovider --noconftest -q
    sha256sum src/backend/Dockerfile.$image | cut -d' ' -f1 \
      > test/backend-test/backend_jammy_pkgs/baselines/backend_Dockerfile.$image.sha256.txt
    ```
    Run the test a second time to see it pass.
  - `Dockerfile.x86_64_nvidia`: write the new sha256.
    ```
    sha256sum src/backend/Dockerfile.x86_64_nvidia | cut -d' ' -f1 \
      > test/backend-test/backend_jammy_pkgs/baselines/backend_Dockerfile.x86_64_nvidia.sha256.txt
    ```
  - `Dockerfile`: write its new sha256 (`sha256sum src/backend/Dockerfile`)
    as the value of `src/backend/Dockerfile` in
    `test/backend-test/security/baselines/docker_baseline_out_of_scope.json`,
    then delete the copy without the libssl step and run its test once,
    which writes the file anew:
    ```
    rm test/backend-test/backend_jammy_pkgs/baselines/backend_Dockerfile_libssl_masked.txt
    python3 -m pytest \
      "test/backend-test/backend_jammy_pkgs/test_preservation_baseline.py::TestFrozenGoldens::test_backend_dockerfile_libssl_masked_golden" \
      -p no:cacheprovider --noconftest -q
    ```
  No workflow and no build gate reads the baselines of
  `test/backend-test/backend_jammy_pkgs`: run that directory by hand.
- **An edit under `src/backend/edge_ml1_p_camera_management/` reruns the
  installs of every image at its next build.** Every backend Dockerfile
  copies that directory before its first pip step, so every pip step and
  every apt step after that copy runs again. The lists and the snapshot keep
  the versions as they are, but each image is built anew from that copy on,
  which takes about two and a half hours for JP7. Do not edit there for a
  change that only one image needs.

## Pinned system packages: the timestamps and the list change together

Two files in `src/backend/apt_snapshot/<image>/` fix the system packages of
each LocalServer backend image that the Build Fleet builds (README.md,
section 4.9): `snapshots` names the timestamps at which the
image's apt steps read Ubuntu's snapshot service, and `dpkg-packages.list`
says what the finished image holds. `src/backend/apt_snapshot/use_apt_snapshot.sh`
points the apt sources of an image at the service and puts them back, and
`src/backend/check_dpkg_packages.py` compares the finished image with the
list. Five images have a directory of their own. ARM64_NVIDIA has none:
`Dockerfile.jp7` builds that image as well, and it takes the two files of
`jp7/` (see "Pinned Python packages" above).

- **Every apt step of a backend Dockerfile stands between the first call of
  `use_apt_snapshot.sh` and its `restore`.** That holds for a new apt step,
  a new apt source and a new script with an apt or dpkg call. After a line
  that adds a PPA, call the script again before the next `apt-get update`.
  The script stops the build at a source of any other host than Ubuntu's
  archive, a PPA or NVIDIA's repositories, because the service does not hold
  it. Do not edit the install scripts for the snapshot: the rewritten
  sources reach their apt calls. `test_apt_snapshot.py` in
  `test/backend-test/build_save_pkgs` fails otherwise. It needs no image:
  ```
  python3 -m pytest test/backend-test/build_save_pkgs \
    -p no:cacheprovider --noconftest -q
  ```
- **Never add an option that switches off a check of apt**: no
  `trusted=yes`, no `--allow-unauthenticated`, no `allow-insecure`, and no
  `Verify-Peer` or `Verify-Host` anywhere but in the two commands of
  `use_apt_snapshot.sh` that fetch `ca-certificates` in an image without CA
  certificates (README.md, section 4.9, "The one fetch without the check of
  the server's TLS certificate"). Do not widen those two commands to another
  host, another package or another step. `test_use_apt_snapshot_script.py`
  fails otherwise.
- **The timestamps and the list change together, with their record, in one
  commit.**
  `test/backend-test/build_save_pkgs/baselines/src_backend_apt_snapshot_<image>.sha256.txt`
  holds the sha256 of the two files, as `sha256sum` prints it. From the
  repository root, for JP6:
  ```
  image=jp6
  sha256sum src/backend/apt_snapshot/$image/* \
    > test/backend-test/build_save_pkgs/baselines/src_backend_apt_snapshot_$image.sha256.txt
  ```
  Then run the suite above. It fails while a file differs from its line of
  the record, while a file has no line there and while the record is
  missing: the suite never writes these records. A new timestamp without
  the list that belongs to it fails the image build at the check, after
  every install has run. README.md, section 4.9, "The refresh", says how
  both are made anew: it takes two builds of each image and a check on a
  device. Do NOT write a record anew for a change that you did not make
  yourself.
- **`check_dpkg_packages.py` fails the image build** when the image holds
  anything other than what `dpkg-packages.list` says. Each line it prints
  names one package. Correct the timestamps and the list, or the step that
  installed the package. Do NOT weaken or skip the check, and do not put `*`
  in the place of a version to make it pass: `*` stands on `panorama` and
  `openssl`, whose version is the day of a build, and on nothing else.
- **Keep the names of the two files, and put no Python file into a
  directory of lists.** `snapshots` and `dpkg-packages.list` are named so
  that GitHub's dependency graph and Dependabot do not read them. A
  directory of `src/backend` that holds a `.py` file counts as a backend
  package, which every backend Dockerfile has to copy.
- **Each backend Dockerfile names its base image by digest.** A tag moves
  to a newer image, and apt cannot install from a snapshot that is older
  than the packages of the base image. In `src/backend/Dockerfile` keep the
  form `${OS/22.04/22.04@sha256:<digest>}`: it holds the base for Ubuntu
  22.04 and leaves any other release at its tag. A new digest goes together
  with a timestamp that is not older than the new base image, and with the
  baselines of the Dockerfile, as under "Pinned Python packages" above.

## Build contexts: the ignore files keep Python bytecode out, and nothing else

A build sends three directories of the checkout to Docker as build contexts:
`src/edgemlsdk` for the SDK builder image (`src/edgemlsdk/build.sh`), and
`src/backend` and `src/frontend` for the backend image and the web UI image
(`src/docker-compose.yaml`). `src/backend/.dockerignore` and
`src/edgemlsdk/.dockerignore` keep `__pycache__` directories and `*.pyc`
files out of the first two.

Tests that run on a checkout leave bytecode beside the Python sources, and
the gate at the end of every build is one of them. Git ignores it, so the
checkout of a build server keeps it. Without the ignore files the next
build's `COPY` of a directory takes it into the image. Its layer is then
another layer than the one kept from the build before, and that step and
every step after it run again: all installs, at the newest versions of that
day wherever no version is named.

- **Keep both files and their lines, and give no Dockerfile an ignore file
  of its own.** Docker reads a `Dockerfile.jp6.dockerignore` beside the
  Dockerfile in place of the context's `.dockerignore`.
- **Keep `**/` in front of each pattern.** A line as `.gitignore` has it
  (`__pycache__/`, `*.pyc`) matches in the root of a build context only.
- **Add no line for anything else.** What an ignore file keeps out is
  missing in the image, and no build step reports it. The one other line,
  in the backend's file, keeps out the copy of the SDK builder's
  `.dockerignore` that `build-custom.sh` stages in the backend's context
  with the rest of `src/edgemlsdk`, so that no image holds it.
- **A new build context that holds Python sources gets a `.dockerignore`
  with the two bytecode lines.** `src/frontend` has none: it holds no Python
  source.
- **The ignore files do not clean a checkout.** The bytecode stays where
  the tests wrote it. Only the image builds leave it out.
- `test/backend-test/build_save_pkgs/test_build_context_ignore.py` fails
  otherwise. It needs no image:
  ```
  python3 -m pytest test/backend-test/build_save_pkgs \
    -p no:cacheprovider --noconftest -q
  ```
