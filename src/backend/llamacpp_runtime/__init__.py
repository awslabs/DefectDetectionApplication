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
"""llama.cpp device runtime (llamacpp-engine-support).

The runtime serves GGUF models through one ``llama-server`` child process
per loaded model, reached over loopback HTTP. It sits beside the vLLM
runtime (``vllm_runtime``) and reuses that runtime's model states and
errors, so the device API and the status surfaces treat both engines alike.

This file imports no submodule, so that each module can be imported alone.
``llamacpp_runtime.repository``, the rules for a staged ``model.json``, is
imported that way by code that has none of the packages the engine process
and the manager need.
"""
