# scripts/build-target-derivation.sh
# Copyright 2025 Amazon Web Services, Inc.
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
# Sourceable build-target derivation helper (specs: jetpack7-support,
# arm64-nvidia-support).
#
# This file is the single source of truth for the component-name -> build
# target derivation used by build-custom.sh. It is extracted into its own
# sourceable file so the derivation is testable (property tests source this
# file and call the functions directly) without running a build.
#
#   source scripts/build-target-derivation.sh
#   derive_build_target "$COMPONENT_NAME"   # sets/exports the target vars
#   resolve_onnxruntime_gpu                 # sets/exports ONNXRUNTIME_GPU
#
# Derivation table (token containment on the component name; first match in
# the chain wins, preserving the original build-custom.sh if/elif precedence):
#
#   token       | flags             | JETPACK_ARG | BACKEND_DOCKERFILE       | ORT GPU default
#   ------------+-------------------+-------------+--------------------------+----------------
#   JP6         | IS_JP6=1          | "6"         | Dockerfile.jp6           | 1
#   JP5         | IS_JP5=1          | "5"         | Dockerfile.jp5           | 1
#   JP7         | IS_JP7=1          | "7"         | Dockerfile.jp7           | 1
#   arm64Nvidia | IS_ARM64_NVIDIA=1 | "7"         | Dockerfile.jp7           | 1
#   Nvidia      | IS_X86_NVIDIA=1   | ""          | Dockerfile.x86_64_nvidia | 1
#   (none)      | all 0             | ""          | Dockerfile               | 0 (forced)
#
# The (none) row serves aws.edgeml.dda.LocalServer.amd64 and the generic
# arm64 CPU component aws.edgeml.dda.LocalServer.arm64.
#
# JP5/JP6/Nvidia rows and the no-token default row are byte-for-byte the
# semantics previously inlined in build-custom.sh; JP7 and arm64Nvidia are the
# added rows. arm64Nvidia is tested before Nvidia because its name contains
# that token too.
#
# The arm64Nvidia row (aws.edgeml.dda.LocalServer.arm64Nvidia: arm64 hosts with
# an NVIDIA GPU on stock Ubuntu 24.04, no Jetson Linux) builds from the JetPack
# 7 image inputs, hence JETPACK_ARG "7" and Dockerfile.jp7 although the device
# has no JetPack. It alone also sets:
#
#   ORT_CUDA_ARCHITECTURES   the CUDA architectures of the GPU onnxruntime
#                            build, in CMake's form (e.g. "121")
#   VLLM_CUDA_ARCHITECTURES  the same for the vLLM build, in torch's form
#                            (e.g. "12.1")
#   ORT_WHEEL_LINE           "arm64nvidia": the target's own onnxruntime wheel
#                            line (scripts/onnxruntime-wheels-arm64nvidia.manifest)
#
# All three are empty for every other target, which then builds for the
# architectures and stages the wheel it did before this row existed.

# The CUDA compute capabilities the arm64Nvidia image carries GPU code for
# (space-separated, <major>.<minor> as `nvidia-smi --query-gpu=compute_cap`
# prints them). The onnxruntime and vLLM builds take their CUDA architectures
# from this list, and the image build stops when a compiled library lacks code
# for one of them. A GPU of another capability cannot run the image's
# onnxruntime (its kernels fail at the first inference), so the quick setup's
# detect_arch.sh, which ships to devices, carries a copy of this list and
# classifies only such GPUs as arm64_nvidia;
# test/backend-test/build_save_pkgs/test_build_target_derivation.py fails when
# the two lists differ. To support another GPU generation, add its capability
# here and there, and rebuild.
ARM64_NVIDIA_COMPUTE_CAPS="12.1"

# arm64_nvidia_cuda_architectures FORM
#   The list above in the form a build takes it, entries joined with ";":
#     cmake -> "121"   (CMAKE_CUDA_ARCHITECTURES, the onnxruntime build)
#     torch -> "12.1"  (TORCH_CUDA_ARCH_LIST, the vLLM build)
#   rc 2 (and a message on stderr) for another form or a malformed entry.
arm64_nvidia_cuda_architectures() {
  local form="$1" cap out=""
  for cap in $ARM64_NVIDIA_COMPUTE_CAPS; do
    case "$cap" in
      *[!0-9.]*|.*|*.|*.*.*) echo "arm64_nvidia_cuda_architectures: malformed compute capability '$cap'" >&2; return 2 ;;
      *.*) ;;
      *) echo "arm64_nvidia_cuda_architectures: malformed compute capability '$cap'" >&2; return 2 ;;
    esac
    case "$form" in
      cmake) out="${out:+$out;}${cap%%.*}${cap#*.}" ;;
      torch) out="${out:+$out;}$cap" ;;
      *) echo "arm64_nvidia_cuda_architectures: unknown form '$form' (cmake or torch)" >&2; return 2 ;;
    esac
  done
  [ -n "$out" ] || { echo "arm64_nvidia_cuda_architectures: ARM64_NVIDIA_COMPUTE_CAPS is empty" >&2; return 2; }
  printf '%s\n' "$out"
}

# Determine the JetPack target from the component name.
# JP5 components are named with "JP5" (e.g. aws.edgeml.dda.LocalServer.arm64JP5),
# JP6 components with "JP6" (e.g. aws.edgeml.dda.LocalServer.arm64JP6),
# JP7 components with "JP7" (e.g. aws.edgeml.dda.LocalServer.arm64JP7).
# arm64 NVIDIA components are named with "arm64Nvidia"
# (aws.edgeml.dda.LocalServer.arm64Nvidia): arm64 hosts with an NVIDIA GPU of a
# supported compute capability on stock Ubuntu 24.04 — the JetPack 7 image
# inputs, with the GPU code built for ARM64_NVIDIA_COMPUTE_CAPS.
# x86 NVIDIA components are named with "Nvidia"
# (e.g. aws.edgeml.dda.LocalServer.amd64Nvidia): x86_64 hosts with the NVIDIA
# GPU runtime — CUDA-based backend image + GPU onnxruntime, no JetPack.
#
# Also selects the backend Dockerfile: JP5 uses an L4T r35.x base, JP6 an
# L4T r36.x base, JP7 and arm64 NVIDIA a CUDA 13.0 Ubuntu 24.04 arm64 base
# (Thor / L4T r38.x, and non-Jetson arm64 GPU hosts), x86 NVIDIA a CUDA x86
# base (Dockerfile.x86_64_nvidia), and everything else the default CPU-only
# Dockerfile.
derive_build_target() {
  local component_name="$1"

  IS_JP5=0
  IS_JP6=0
  IS_JP7=0
  IS_ARM64_NVIDIA=0
  IS_X86_NVIDIA=0
  JETPACK_ARG=""
  # Set by the arm64Nvidia row only (see the header).
  ORT_CUDA_ARCHITECTURES=""
  VLLM_CUDA_ARCHITECTURES=""
  ORT_WHEEL_LINE=""

  # Token containment, first match wins. `case "$name" in *JP6*)` is the same
  # substring test as the original `echo "$name" | grep -q "JP6"` (none of the
  # tokens contain regex metacharacters) but is robust for arbitrary strings.
  case "$component_name" in
    *JP6*)
      IS_JP6=1
      JETPACK_ARG="6"
      export BACKEND_DOCKERFILE="Dockerfile.jp6"
      ;;
    *JP5*)
      IS_JP5=1
      JETPACK_ARG="5"
      export BACKEND_DOCKERFILE="Dockerfile.jp5"
      ;;
    *JP7*)
      IS_JP7=1
      JETPACK_ARG="7"
      export BACKEND_DOCKERFILE="Dockerfile.jp7"
      ;;
    *arm64Nvidia*)
      # Before *Nvidia*: this name contains that token too.
      IS_ARM64_NVIDIA=1
      JETPACK_ARG="7"
      export BACKEND_DOCKERFILE="Dockerfile.jp7"
      ORT_CUDA_ARCHITECTURES="$(arm64_nvidia_cuda_architectures cmake)" || return 2
      VLLM_CUDA_ARCHITECTURES="$(arm64_nvidia_cuda_architectures torch)" || return 2
      ORT_WHEEL_LINE="arm64nvidia"
      ;;
    *Nvidia*)
      IS_X86_NVIDIA=1
      export BACKEND_DOCKERFILE="Dockerfile.x86_64_nvidia"
      ;;
    *)
      export BACKEND_DOCKERFILE="Dockerfile"
      ;;
  esac
}

# ── GPU ONNX Runtime (JP5/JP6/JP7/arm64 NVIDIA/x86 NVIDIA) ──────────────────
# The OnnxRunner uses a GPU (CUDA/TensorRT) onnxruntime in the backend image.
# GPU is enabled by default on JetPack 5, 6 and 7 and on the arm64 NVIDIA
# target (built from source, ~1-2h,
# can be turned off for a fast CPU-only build with ONNXRUNTIME_GPU=0) and on
# the x86 NVIDIA target (Dockerfile.x86_64_nvidia installs the prebuilt x86_64
# onnxruntime-gpu wheel — PyPI ships GPU wheels for x86_64 only, so no source
# build is needed there). The generic arm64 CPU component
# (aws.edgeml.dda.LocalServer.arm64) and plain x86 use the CPU wheel.
#
# Must be called after derive_build_target (reads the IS_* flags). Honors the
# existing ONNXRUNTIME_GPU env opt-out on GPU targets (ONNXRUNTIME_GPU=0 in
# the environment overrides the default of 1); non-GPU targets are forced to
# 0 regardless of the environment, exactly as before.
resolve_onnxruntime_gpu() {
  if [ "$IS_JP6" = "1" ] || [ "$IS_JP5" = "1" ] || [ "$IS_JP7" = "1" ] || [ "$IS_ARM64_NVIDIA" = "1" ] || [ "$IS_X86_NVIDIA" = "1" ]; then
    export ONNXRUNTIME_GPU="${ONNXRUNTIME_GPU:-1}"
  else
    export ONNXRUNTIME_GPU=0
  fi
}
