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
# Build FFmpeg's ffmpeg and ffprobe programs from the official repository and
# install them under /opt/dda/llama.cpp/ffmpeg/bin, for the llama.cpp engine
# alone: its video input runs both, and it finds them there because the
# runtime puts that directory first on the engine's PATH. Runs inside the
# image build: Dockerfile.x86_64_nvidia calls it unless the build argument
# LLAMACPP_ENABLE is 0.
#
# Usage: install_ffmpeg_for_llamacpp.sh <target>
#
# ffmpeg.manifest beside this script pins, per target, the release tag and the
# commit that tag must resolve to. The script
#   1. reads the target's row and checks the tag and the commit;
#   2. installs nasm, and git with ca-certificates, through apt when the image
#      lacks them, and stops when one is still missing;
#   3. fetches the tag into a temporary directory and stops unless HEAD is the
#      manifest commit;
#   4. configures without documentation, ffplay, debug symbols and network
#      support, and builds with make;
#   5. copies ffmpeg and ffprobe into ffmpeg/bin under the prefix, appends the
#      tag and the commit to BUILD_INFO there, and deletes the source tree;
#   6. removes nasm again when step 2 installed it, and the package lists
#      that step 2 fetched;
#   7. runs one gate, ffmpeg: both installed programs run, report the
#      manifest's release and list no network protocol. A failed gate stops
#      the image build and names itself.
#
# The source is built as released, with no patches, and with none of the
# configure options that change FFmpeg's licence, so the two programs are
# under the LGPL, version 2.1 or later. Nothing but the two programs is
# installed, and no program of the system is replaced: the ffmpeg that the
# image's packages put on PATH stays as it is. A nasm that the script
# installs serves the build alone and is removed before the script ends, so
# the layer adds no system package to an image that holds git before it, as
# the amd64Nvidia image does. The layer installs no Python distribution.
#
# Optional env (override the defaults):
#   FFMPEG_SOURCE_REPO_URL  repository to fetch the tag from
#                           (default https://github.com/FFmpeg/FFmpeg.git)
#   FFMPEG_BUILD_JOBS       parallel build jobs (default: nproc)
#   LLAMACPP_PREFIX         prefix of the llama.cpp engine (default
#                           /opt/dda/llama.cpp). The image build never sets
#                           it; the tests run the script into a temporary
#                           directory with it.

set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo "Usage: ${0##*/} <target>   (a target listed in ffmpeg.manifest, e.g. x86_64_nvidia)" >&2
    exit 1
fi
TARGET="$1"

# ── Environment contract (defaults, env-var overridable) ───────────────────
FFMPEG_SOURCE_REPO_URL="${FFMPEG_SOURCE_REPO_URL:-https://github.com/FFmpeg/FFmpeg.git}"
FFMPEG_BUILD_JOBS="${FFMPEG_BUILD_JOBS:-$(nproc)}"
LLAMACPP_PREFIX="${LLAMACPP_PREFIX:-/opt/dda/llama.cpp}"
FFMPEG_BIN_DIR="${LLAMACPP_PREFIX}/ffmpeg/bin"

# ── 1. The target's manifest row ───────────────────────────────────────────
# Checked first: a bad row fails before anything is run or fetched.
MANIFEST="${SCRIPT_DIR}/ffmpeg.manifest"
ROW=$(awk -v t="${TARGET}" '!/^[[:space:]]*(#|$)/ && $1 == t {print; exit}' "${MANIFEST}")
if [ -z "${ROW}" ]; then
    echo "ERROR: ffmpeg.manifest has no row for target '${TARGET}'" >&2
    exit 1
fi
read -r _ TAG COMMIT _ <<< "${ROW}"
if ! [[ "${TAG}" =~ ^n[0-9]+\.[0-9]+(\.[0-9]+)?$ ]]; then
    echo "ERROR: ffmpeg.manifest: tag '${TAG}' for ${TARGET} is not a release tag (nX.Y or nX.Y.Z)" >&2
    exit 1
fi
if ! [[ "${COMMIT}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "ERROR: ffmpeg.manifest: commit '${COMMIT}' for ${TARGET} is not a 40-hex commit id" >&2
    exit 1
fi
# The release the tag names: the tag without its leading n.
RELEASE="${TAG#n}"

echo "=========================================================="
echo " Building FFmpeg's ffmpeg and ffprobe for the llama.cpp engine"
echo "   target     : ${TARGET}"
echo "   release tag: ${TAG}"
echo "   commit     : ${COMMIT}"
echo "   build jobs : ${FFMPEG_BUILD_JOBS}"
echo "=========================================================="

# ── 2. Prerequisites, before any long work ─────────────────────────────────
# nasm assembles FFmpeg's x86 routines and git fetches the source. Each comes
# from the image's package repositories when the image lacks it, after one
# apt-get update of this script's own: the package lists of an earlier layer
# can be older than the repositories. Each check exits non-zero naming the
# missing prerequisite. make and the compiler come with the image's
# build-essential.
#
# The update writes its package lists into a directory of this script's own,
# and every apt-get call of this script reads them there (Dir::State::lists).
# The image's own lists, in /var/lib/apt/lists, are neither read nor written.
# Step 6 removes the directory, so the layer holds no package list that this
# script fetched.
APT_LISTS_DIR=""
apt_install() {
    if [ -z "${APT_LISTS_DIR}" ]; then
        APT_LISTS_DIR=$(mktemp -d "${TMPDIR:-/tmp}/ffmpeg-apt-lists.XXXXXX") || return 1
        # apt fetches as a user of its own, which has to enter the directory.
        chmod 755 "${APT_LISTS_DIR}" || return 1
        apt-get -o Dir::State::lists="${APT_LISTS_DIR}/" update -y || return 1
    fi
    apt-get -o Dir::State::lists="${APT_LISTS_DIR}/" install -y --no-install-recommends "$@"
}

# NASM_INSTALLED says that the nasm of this build is this script's own: step
# 6 removes that one, and never a nasm that the image had before.
NASM_INSTALLED=0
if ! command -v nasm >/dev/null 2>&1; then
    echo "nasm not found; installing nasm through apt"
    if ! apt_install nasm; then
        echo "ERROR: missing prerequisite: nasm (apt-get could not install nasm)" >&2
        exit 1
    fi
    if ! command -v nasm >/dev/null 2>&1; then
        echo "ERROR: missing prerequisite: nasm (still not on PATH after the apt install)" >&2
        exit 1
    fi
    NASM_INSTALLED=1
fi

# git, installed with ca-certificates, as for the engine. Both stay when this
# script installs them, as they stay after the engine's script.
if ! command -v git >/dev/null 2>&1; then
    echo "git not found; installing git and ca-certificates through apt"
    if ! apt_install git ca-certificates; then
        echo "ERROR: missing prerequisite: git (apt-get could not install git and ca-certificates)" >&2
        exit 1
    fi
    if ! command -v git >/dev/null 2>&1; then
        echo "ERROR: missing prerequisite: git (still not on PATH after the apt install)" >&2
        exit 1
    fi
fi

# ── 3. Source: the release tag, which must resolve to the manifest commit ──
SRC_DIR=$(mktemp -d "${TMPDIR:-/tmp}/ffmpeg-src.XXXXXX")
cd "${SRC_DIR}"
echo "Fetching FFmpeg ${TAG} from ${FFMPEG_SOURCE_REPO_URL}"
git init -q
git remote add origin "${FFMPEG_SOURCE_REPO_URL}"
git fetch --depth 1 origin "refs/tags/${TAG}:refs/tags/${TAG}"
git checkout -q --detach "${TAG}"
HEAD_COMMIT=$(git rev-parse HEAD)
if [ "${HEAD_COMMIT}" != "${COMMIT}" ]; then
    echo "ERROR: FFmpeg source: tag ${TAG} checked out ${HEAD_COMMIT}, expected ${COMMIT} (ffmpeg.manifest)" >&2
    exit 1
fi
echo "FFmpeg source: tag ${TAG} is commit ${HEAD_COMMIT}, as ffmpeg.manifest pins"

# ── 4. Configure and build ─────────────────────────────────────────────────
# Without documentation, ffplay and debug symbols: the engine runs ffprobe and
# ffmpeg and nothing else of FFmpeg. Without network support: the engine
# gives the two programs their input on a pipe and reads their output from
# one, and they need nothing else. No option that changes the licence is
# given, so configure reports the LGPL, version 2.1 or later. No shared
# libraries are asked for either: configure builds FFmpeg's libraries as
# static ones by default and links the two programs with them, so the
# programs need no library path, which the engine's environment does not
# carry.
./configure --disable-doc --disable-ffplay --disable-debug --disable-network
make -j "${FFMPEG_BUILD_JOBS}"

# ── 5. Install and record ──────────────────────────────────────────────────
# The two programs are copied out of the build tree, and nothing else is
# installed: no make install runs, so nothing lands outside the prefix. The
# directories and the copies get their modes from the build's umask, 0755,
# which lets the engine's user, who owns neither, read and run them.
mkdir -p "${FFMPEG_BIN_DIR}"
cp ffmpeg ffprobe "${FFMPEG_BIN_DIR}/"

# Appended: the engine's layer has written the file before this one.
{
    echo "FFMPEG_TAG=${TAG}"
    echo "FFMPEG_COMMIT=${COMMIT}"
} >> "${LLAMACPP_PREFIX}/BUILD_INFO"
echo "${LLAMACPP_PREFIX}/BUILD_INFO:"
cat "${LLAMACPP_PREFIX}/BUILD_INFO"

cd /
rm -rf "${SRC_DIR}"

# ── 6. Remove what step 2 installed for the build, and what it fetched ─────
# nasm served the build alone: the two programs do not need it, and no later
# step of the image does. A nasm that step 2 installed goes in the layer that
# installed it, purged, so that dpkg's status file names it no more. A nasm
# that the image had before stays. The package lists that step 2 fetched go
# with their directory. Both go before the gate, which then runs the two
# programs in the image as this layer leaves it.
if [ "${NASM_INSTALLED}" = "1" ]; then
    echo "Removing nasm, which this script installed for the build"
    if ! apt-get -o Dir::State::lists="${APT_LISTS_DIR}/" purge -y nasm; then
        echo "ERROR: could not remove nasm, which this script installed for the build (apt-get purge failed)" >&2
        exit 1
    fi
fi
if [ -n "${APT_LISTS_DIR}" ]; then
    rm -rf "${APT_LISTS_DIR}"
    echo "Removed the package lists that this script fetched"
fi

# ── 7. Gate ────────────────────────────────────────────────────────────────
# ffmpeg: both installed programs run with -version and report the manifest's
# release, and neither lists a network protocol. The gate prints
# "llama.cpp gate ffmpeg passed" or stops the image build with
# "ERROR: llama.cpp gate ffmpeg failed: <detail>".
#
# The release: the first line of -version reads "<program> version <release>
# ...", with an n before the release in a build from a git tag. The release
# must end there: one with a further digit or a further number is another
# release.
RELEASE_PATTERN="version n?${RELEASE//./[.]}"'($|[^0-9.]|[.]($|[^0-9]))'
# The protocols: -protocols prints the protocols that a program was built
# with, each name alone on an indented line under "Input:" or "Output:". The
# build has no network support, and the gate holds it to having no network
# protocol. Those are the protocols that FFmpeg's configure builds only with
# network support, and the protocols of external network libraries. The list
# names them as of the release in ffmpeg.manifest: when that row changes,
# compare it with the new release's configure and libavformat/protocols.c.
# prompeg is not in the list: configure builds it without network support
# too, where it can open nothing, because it writes through udp URLs alone.
# A program that lists no protocol fails the gate as well: its list was not
# read.
NETWORK_PROTOCOLS=(
    amqp ffrtmpcrypt ffrtmphttp ftp gopher gophers http httpproxy https
    icecast ipfs ipns mmsh mmst rist rtmp rtmpe rtmps rtmpt rtmpte rtmpts
    rtp sctp sftp smb srt srtp tcp tls udp udplite unix zmq
)
PROTOCOL_LINE='^[[:space:]]+([^[:space:]]+)[[:space:]]*$'
for PROGRAM in ffmpeg ffprobe; do
    PROGRAM_PATH="${FFMPEG_BIN_DIR}/${PROGRAM}"
    if ! VERSION_OUTPUT=$("${PROGRAM_PATH}" -version 2>&1); then
        echo "ERROR: llama.cpp gate ffmpeg failed: '${PROGRAM_PATH} -version' exited non-zero; expected release ${RELEASE}, output: ${VERSION_OUTPUT}" >&2
        exit 1
    fi
    VERSION_LINE="${VERSION_OUTPUT%%$'\n'*}"
    if ! [[ "${VERSION_LINE}" =~ ${RELEASE_PATTERN} ]]; then
        echo "ERROR: llama.cpp gate ffmpeg failed: expected release ${RELEASE} in the first line of '${PROGRAM_PATH} -version', got: ${VERSION_LINE}" >&2
        exit 1
    fi
    echo "${VERSION_LINE}"
    if ! PROTOCOLS_OUTPUT=$("${PROGRAM_PATH}" -hide_banner -protocols 2>&1); then
        echo "ERROR: llama.cpp gate ffmpeg failed: '${PROGRAM_PATH} -hide_banner -protocols' exited non-zero; output: ${PROTOCOLS_OUTPUT}" >&2
        exit 1
    fi
    LISTED=" "
    while IFS= read -r LINE; do
        if [[ "${LINE}" =~ ${PROTOCOL_LINE} ]]; then
            LISTED="${LISTED}${BASH_REMATCH[1]} "
        fi
    done <<< "${PROTOCOLS_OUTPUT}"
    if [ "${LISTED}" = " " ]; then
        echo "ERROR: llama.cpp gate ffmpeg failed: '${PROGRAM_PATH} -hide_banner -protocols' lists no protocol; output: ${PROTOCOLS_OUTPUT}" >&2
        exit 1
    fi
    FOUND=""
    for NAME in "${NETWORK_PROTOCOLS[@]}"; do
        case "${LISTED}" in
            *" ${NAME} "*) FOUND="${FOUND} ${NAME}" ;;
        esac
    done
    if [ -n "${FOUND}" ]; then
        echo "ERROR: llama.cpp gate ffmpeg failed: '${PROGRAM_PATH} -hide_banner -protocols' lists the network protocols:${FOUND}; the build must have none" >&2
        exit 1
    fi
    echo "${PROGRAM} lists no network protocol; its protocols:${LISTED% }"
done
echo "llama.cpp gate ffmpeg passed"

echo "FFmpeg ${TAG} (${COMMIT:0:7}) installed under ${FFMPEG_BIN_DIR}"
