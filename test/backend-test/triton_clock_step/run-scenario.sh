#!/bin/bash
# Copyright 2026 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# run-scenario.sh <image> <output file> [VAR=value ...]
#
# Runs harness.py once in a container of the LocalServer backend image
# <image> (README.md), with the clock library compiled and preloaded there,
# and writes what it printed to <output file>, with a last line "exit=<status
# of the harness>". The VAR=value pairs are the harness's variables.
#
# PYTHON_BACKEND_DIR, when set, names a directory with a libtriton_python.so
# and a triton_python_backend_stub that replace the image's own for this run.
#
# BACKEND_SRC, when set, names a LocalServer backend source tree (src/backend
# of a checkout). It is mounted read-only, and a run with AUTO_RELOAD=1 takes
# the backend from it and not from the image.
#
# The container has no network, writes no core file and is removed at the end.
# It is also removed when the time limit ends the run (LIMIT_S seconds,
# default 300): an image without the fix can hang instead of ending, with the
# stub process busy, and the output file then ends with "exit=docker-137".
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ $# -ge 2 ] || { echo "usage: run-scenario.sh <image> <output file> [VAR=value ...]" >&2; exit 64; }
image=$1
out=$2
shift 2
mounts=(-v "$here":/work:ro)
if [ -n "${PYTHON_BACKEND_DIR:-}" ]; then
    for f in libtriton_python.so triton_python_backend_stub; do
        [ -f "$PYTHON_BACKEND_DIR/$f" ] || { echo "run-scenario.sh: $PYTHON_BACKEND_DIR/$f is missing" >&2; exit 64; }
        mounts+=(-v "$PYTHON_BACKEND_DIR/$f:/opt/tritonserver/backends/python/$f:ro")
    done
fi
envs=()
for pair in "$@"; do envs+=(-e "$pair"); done
if [ -n "${BACKEND_SRC:-}" ]; then
    [ -f "$BACKEND_SRC/dda_triton/triton_edge_client.py" ] || { echo "run-scenario.sh: $BACKEND_SRC is no backend source tree" >&2; exit 64; }
    mounts+=(-v "$BACKEND_SRC":/backend-src:ro)
    envs+=(-e BACKEND_DIR=/backend-src)
fi
# The limit is enforced with SIGKILL on the docker client: SIGTERM would be
# passed on to the container's first process, which does not act on it. The
# container outlives the client, so it is removed by its name afterwards.
name="triton-clock-step-$$-$RANDOM"
timeout -s KILL "${LIMIT_S:-300}" docker run --rm --name "$name" --network none --shm-size 512m --ulimit core=0 -w /tmp \
    "${mounts[@]}" "${envs[@]}" \
    -e LD_LIBRARY_PATH=/opt/tritonserver/lib:/usr/local/cuda/lib64 \
    --entrypoint bash "$image" -c '
        gcc -O2 -fPIC -shared -o /tmp/libclockstep.so /work/clockstep.c -ldl || { echo "exit=compile"; exit 0; }
        LD_PRELOAD=/tmp/libclockstep.so CLOCKSTEP_SO=/tmp/libclockstep.so \
            stdbuf -oL -eL python3 -u /work/harness.py /work/models 2>&1
        echo "exit=$?"' > "$out" 2>&1 < /dev/null
rc=$?
if [ $rc -ne 0 ]; then
    docker rm -f "$name" > /dev/null 2>&1
    echo "exit=docker-$rc" >> "$out"
fi
exit 0
