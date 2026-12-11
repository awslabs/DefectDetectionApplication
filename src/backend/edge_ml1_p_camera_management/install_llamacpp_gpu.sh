#!/bin/bash
#
# Copyright 2026 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Build llama.cpp's llama-server from the official repository, with its CUDA
# backend, and install it with its libraries under /opt/dda/llama.cpp. Runs
# inside the image build: Dockerfile.x86_64_nvidia calls it unless the build
# argument LLAMACPP_ENABLE is 0.
#
# Usage: install_llamacpp_gpu.sh <target>
#
# llamacpp.manifest beside this script pins, per target, the release tag, the
# commit that tag must resolve to, and the CUDA architecture list. The script
#   1. reads the target's row and checks the tag and the commit;
#   2. checks the prerequisites (nvcc, cmake 3.18 or later, git) before any
#      long work;
#   3. fetches the tag into a temporary directory and stops unless HEAD is the
#      manifest commit;
#   4. configures and builds the llama-server target only;
#   5. installs llama-server and every shared library the build produced into
#      bin/ under the prefix, writes BUILD_INFO there, and deletes the source
#      and build trees;
#   6. runs six gates: runpath, version, cuda-backend, cuda-architectures,
#      video and shared-libraries. A failed gate stops the image build and
#      names itself.
#
# The source is built as released, with no patches. The prebuilt UI download
# is off, and the layer installs no Python distribution.
#
# Optional env (override the defaults):
#   LLAMACPP_SOURCE_REPO_URL  repository to fetch the tag from
#                             (default https://github.com/ggml-org/llama.cpp.git)
#   CUDA_HOME                 CUDA toolkit root (default /usr/local/cuda)
#   LLAMACPP_BUILD_JOBS       parallel build jobs (default: nproc)
#   LLAMACPP_PREFIX           install prefix (default /opt/dda/llama.cpp). The
#                             image build never sets it; the tests run the
#                             script into a temporary directory with it.

set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo "Usage: ${0##*/} <target>   (a target listed in llamacpp.manifest, e.g. x86_64_nvidia)" >&2
    exit 1
fi
TARGET="$1"

# ── Environment contract (defaults, env-var overridable) ───────────────────
LLAMACPP_SOURCE_REPO_URL="${LLAMACPP_SOURCE_REPO_URL:-https://github.com/ggml-org/llama.cpp.git}"
CUDA_HOME="${CUDA_HOME:-/usr/local/cuda}"
LLAMACPP_BUILD_JOBS="${LLAMACPP_BUILD_JOBS:-$(nproc)}"
LLAMACPP_PREFIX="${LLAMACPP_PREFIX:-/opt/dda/llama.cpp}"

# ── 1. The target's manifest row ───────────────────────────────────────────
# Checked first: a bad row fails before anything is run or fetched.
MANIFEST="${SCRIPT_DIR}/llamacpp.manifest"
ROW=$(awk -v t="${TARGET}" '!/^[[:space:]]*(#|$)/ && $1 == t {print; exit}' "${MANIFEST}")
if [ -z "${ROW}" ]; then
    echo "ERROR: llamacpp.manifest has no row for target '${TARGET}'" >&2
    exit 1
fi
read -r _ TAG COMMIT ARCHS <<< "${ROW}"
if ! [[ "${TAG}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "ERROR: llamacpp.manifest: tag '${TAG}' for ${TARGET} is not a release tag (vX.Y.Z)" >&2
    exit 1
fi
if ! [[ "${COMMIT}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "ERROR: llamacpp.manifest: commit '${COMMIT}' for ${TARGET} is not a 40-hex commit id" >&2
    exit 1
fi

echo "=========================================================="
echo " Building llama.cpp llama-server"
echo "   target            : ${TARGET}"
echo "   release tag       : ${TAG}"
echo "   commit            : ${COMMIT}"
echo "   CUDA architectures: ${ARCHS}"
echo "   CUDA home         : ${CUDA_HOME}"
echo "   build jobs        : ${LLAMACPP_BUILD_JOBS}"
echo "=========================================================="

# ── 2. Prerequisites, before any long work ─────────────────────────────────
# Each check exits non-zero naming the missing prerequisite.

# nvcc of the CUDA toolkit. Its release line goes into BUILD_INFO.
if ! NVCC_VERSION=$("${CUDA_HOME}/bin/nvcc" --version 2>&1); then
    echo "ERROR: missing prerequisite: nvcc ('${CUDA_HOME}/bin/nvcc --version' failed; a CUDA devel base image provides it)" >&2
    exit 1
fi
CUDA_TOOLKIT=$(printf '%s\n' "${NVCC_VERSION}" | sed -n '/release/{p;q}')
echo "CUDA toolkit: ${CUDA_TOOLKIT}"

# cmake 3.18 or later, the minimum of llama.cpp's CUDA backend.
CMAKE_VERSION=$(cmake --version 2>/dev/null | sed -n '1s/^cmake version //p')
CMAKE_MAJOR=0
CMAKE_MINOR=0
if [[ "${CMAKE_VERSION}" =~ ^([0-9]+)\.([0-9]+) ]]; then
    CMAKE_MAJOR="${BASH_REMATCH[1]}"
    CMAKE_MINOR="${BASH_REMATCH[2]}"
fi
if [ "${CMAKE_MAJOR}" -lt 3 ] || { [ "${CMAKE_MAJOR}" -eq 3 ] && [ "${CMAKE_MINOR}" -lt 18 ]; }; then
    echo "ERROR: missing prerequisite: cmake 3.18 or later (found: ${CMAKE_VERSION:-no cmake on PATH})" >&2
    exit 1
fi
echo "cmake ${CMAKE_VERSION} found"

# git, installed with ca-certificates through apt when the image lacks it.
if ! command -v git >/dev/null 2>&1; then
    echo "git not found; installing git and ca-certificates through apt"
    if ! { apt-get update -y && apt-get install -y --no-install-recommends git ca-certificates; }; then
        echo "ERROR: missing prerequisite: git (apt-get could not install git and ca-certificates)" >&2
        exit 1
    fi
    if ! command -v git >/dev/null 2>&1; then
        echo "ERROR: missing prerequisite: git (still not on PATH after the apt install)" >&2
        exit 1
    fi
fi

# ── 3. Source: the release tag, which must resolve to the manifest commit ──
SRC_DIR=$(mktemp -d "${TMPDIR:-/tmp}/llamacpp-src.XXXXXX")
cd "${SRC_DIR}"
echo "Fetching llama.cpp ${TAG} from ${LLAMACPP_SOURCE_REPO_URL}"
git init -q
git remote add origin "${LLAMACPP_SOURCE_REPO_URL}"
git fetch --depth 1 origin "refs/tags/${TAG}:refs/tags/${TAG}"
git checkout -q --detach "${TAG}"
HEAD_COMMIT=$(git rev-parse HEAD)
if [ "${HEAD_COMMIT}" != "${COMMIT}" ]; then
    echo "ERROR: llama.cpp source: tag ${TAG} checked out ${HEAD_COMMIT}, expected ${COMMIT} (llamacpp.manifest)" >&2
    exit 1
fi
echo "llama.cpp source: tag ${TAG} is commit ${HEAD_COMMIT}, as llamacpp.manifest pins"

# ── 4. Configure and build the llama-server target only ────────────────────
# The four GGML_* options, LLAMA_BUILD_TESTS=OFF and the linker flag are those
# of llama.cpp's official .devops/cuda.Dockerfile. GGML_BACKEND_DL=ON keeps the
# CUDA backend in a library loaded at run time, so llama-server starts on a
# build host without an NVIDIA driver and the version gate can run. With both
# UI options off the server is built without an embedded UI and nothing is
# downloaded.
#
# The binaries are copied out of the build tree, not installed by CMake, so
# CMAKE_BUILD_WITH_INSTALL_RPATH links them with the install RUNPATH from the
# start: $ORIGIN, the directory of each file. llama-server and its libraries
# then find each other in that directory and nowhere else. CMake's default
# would name the build tree under /tmp, followed by an empty entry that the
# loader reads as the current directory.
ENGINE_RUNPATH="\$ORIGIN"
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
    -DGGML_NATIVE=OFF -DGGML_CUDA=ON -DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON \
    -DCMAKE_CUDA_ARCHITECTURES="${ARCHS}" \
    -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
    -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF \
    -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON -DCMAKE_INSTALL_RPATH="${ENGINE_RUNPATH}" \
    -DCMAKE_EXE_LINKER_FLAGS=-Wl,--allow-shlib-undefined
cmake --build build --config Release -j "${LLAMACPP_BUILD_JOBS}" --target llama-server

# ── 5. Install and record ──────────────────────────────────────────────────
# Any cache type is accepted: CMake can store a -D value as UNINITIALIZED
# before the project gives it a type.
CACHE_ARCHS=$(sed -n 's/^CMAKE_CUDA_ARCHITECTURES:[A-Z]*=//p' build/CMakeCache.txt)
CACHE_VIDEO=$(sed -n 's/^MTMD_VIDEO:[A-Z]*=//p' build/CMakeCache.txt)

# The executable and every shared library the build produced, side by side as
# in the official image. -P keeps the .so -> .so.N -> .so.N.M links.
mkdir -p "${LLAMACPP_PREFIX}/bin"
cp -P build/bin/llama-server "${LLAMACPP_PREFIX}/bin/"
find build -name '*.so*' -exec cp -P {} "${LLAMACPP_PREFIX}/bin/" \;

CXX_COMPILER=$("${CXX:-c++}" --version | sed -n '1p')
{
    echo "LLAMACPP_TAG=${TAG}"
    echo "LLAMACPP_COMMIT=${COMMIT}"
    echo "CMAKE_CUDA_ARCHITECTURES=${CACHE_ARCHS}"
    echo "MTMD_VIDEO=${CACHE_VIDEO}"
    echo "CUDA_TOOLKIT=${CUDA_TOOLKIT}"
    echo "CXX_COMPILER=${CXX_COMPILER}"
} > "${LLAMACPP_PREFIX}/BUILD_INFO"
echo "${LLAMACPP_PREFIX}/BUILD_INFO:"
cat "${LLAMACPP_PREFIX}/BUILD_INFO"

cd /
rm -rf "${SRC_DIR}"

# ── 6. Gates ───────────────────────────────────────────────────────────────
# Each gate prints "llama.cpp gate <name> passed" or stops the image build
# with "ERROR: llama.cpp gate <name> failed: <detail>".
#
# llama-server and ldd run with the build's own environment. Nothing is added
# to LD_LIBRARY_PATH: the RUNPATH that the runpath gate checks is how the
# binaries find the libraries beside them.

# runpath: the dynamic section of llama-server and of each installed library
# has one search path, RUNPATH $ORIGIN. Any other entry fails the gate: a
# build-tree path, an empty entry (the current directory to the loader),
# another directory, a second RUNPATH or an RPATH. readelf comes with
# binutils, whose linker the build has just used.
BAD_SEARCH_PATHS=""
for LIB_FILE in "${LLAMACPP_PREFIX}/bin/llama-server" "${LLAMACPP_PREFIX}"/bin/*.so*; do
    if ! DYNAMIC_SECTION=$(readelf -d "${LIB_FILE}" 2>&1); then
        BAD_SEARCH_PATHS="${BAD_SEARCH_PATHS} ${LIB_FILE}: readelf failed: ${DYNAMIC_SECTION//$'\n'/ };"
        continue
    fi
    SEARCH_PATHS=$(printf '%s\n' "${DYNAMIC_SECTION}" \
        | sed -n -E 's/^.*\((RPATH|RUNPATH)\) +Library r[a-z]*path: \[(.*)\]$/\1 [\2]/p')
    if [ "${SEARCH_PATHS}" != "RUNPATH [${ENGINE_RUNPATH}]" ]; then
        BAD_SEARCH_PATHS="${BAD_SEARCH_PATHS} ${LIB_FILE}: ${SEARCH_PATHS:-no RUNPATH};"
    fi
done
if [ -n "${BAD_SEARCH_PATHS}" ]; then
    echo "ERROR: llama.cpp gate runpath failed: expected RUNPATH [${ENGINE_RUNPATH}] and nothing else, got:${BAD_SEARCH_PATHS//$'\n'/, }" >&2
    exit 1
fi
echo "llama.cpp gate runpath passed"

# version: the installed llama-server reports the manifest's short commit.
SHORT_COMMIT="${COMMIT:0:7}"
if ! VERSION_OUTPUT=$("${LLAMACPP_PREFIX}/bin/llama-server" --version 2>&1); then
    echo "ERROR: llama.cpp gate version failed: 'llama-server --version' exited non-zero; expected commit ${SHORT_COMMIT}, output: ${VERSION_OUTPUT}" >&2
    exit 1
fi
if [[ "${VERSION_OUTPUT}" != *"${SHORT_COMMIT}"* ]]; then
    echo "ERROR: llama.cpp gate version failed: expected commit ${SHORT_COMMIT} in the output of 'llama-server --version', got: ${VERSION_OUTPUT}" >&2
    exit 1
fi
echo "llama.cpp gate version passed"

# cuda-backend: without the CUDA backend library the server has no GPU device.
if [ ! -f "${LLAMACPP_PREFIX}/bin/libggml-cuda.so" ]; then
    echo "ERROR: llama.cpp gate cuda-backend failed: ${LLAMACPP_PREFIX}/bin/libggml-cuda.so is missing" >&2
    exit 1
fi
echo "llama.cpp gate cuda-backend passed"

# cuda-architectures: the build cache holds the manifest list, entry for entry.
if [ "${CACHE_ARCHS}" != "${ARCHS}" ]; then
    echo "ERROR: llama.cpp gate cuda-architectures failed: the build cache has CMAKE_CUDA_ARCHITECTURES '${CACHE_ARCHS}', llamacpp.manifest lists '${ARCHS}'" >&2
    exit 1
fi
echo "llama.cpp gate cuda-architectures passed"

# video: video input is compiled in.
if [ "${CACHE_VIDEO}" != "ON" ]; then
    echo "ERROR: llama.cpp gate video failed: the build cache has MTMD_VIDEO '${CACHE_VIDEO}', expected ON" >&2
    exit 1
fi
echo "llama.cpp gate video passed"

# shared-libraries: ldd resolves every library of the executable and of each
# installed library, except libcuda.so.1 and libnvidia-*, which the NVIDIA
# Container Toolkit injects at run time.
UNRESOLVED=""
for LIB_FILE in "${LLAMACPP_PREFIX}/bin/llama-server" "${LLAMACPP_PREFIX}"/bin/*.so*; do
    for LIB in $(ldd "${LIB_FILE}" 2>&1 \
            | grep '=> not found' \
            | grep -Ev '^[[:space:]]*(libcuda\.so\.1|libnvidia-[^[:space:]]*) => not found' \
            | awk '{print $1}'); do
        UNRESOLVED="${UNRESOLVED} ${LIB_FILE}: ${LIB};"
    done
done
if [ -n "${UNRESOLVED}" ]; then
    echo "ERROR: llama.cpp gate shared-libraries failed: not found:${UNRESOLVED}" >&2
    exit 1
fi
echo "llama.cpp gate shared-libraries passed"

echo "llama.cpp ${TAG} (${SHORT_COMMIT}) installed under ${LLAMACPP_PREFIX}"
