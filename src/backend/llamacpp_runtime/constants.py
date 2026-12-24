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
"""Constants of the llama.cpp device runtime (llamacpp-engine-support).

Paths, ports and time limits. Each has an environment override for tests,
named ``LLAMACPP_`` followed by the constant's name without a leading
``LLAMACPP_`` or ``LLAMA_``. The overrides are read once, when this module is
imported:

* a path override is used when it is not empty;
* a port or time-limit override that is not a positive number is ignored:
  the default is used and one warning is logged. The override of
  ``RELOAD_START_DELAY_S`` must also be greater than
  ``RELOAD_MIN_START_DELAY_S``.

No override reaches an engine process, whose environment is built from an
allow-list (``engine_process.build_env``).

``LLAMACPP_MODEL_DIR`` is a sibling of the vision repository and of the vLLM
repository (``vllm_runtime.constants.VLLM_MODEL_DIR``), so no runtime scans
another's models.

Beyond the standard library this module imports only
``utils.text_generation_engines``, the engine probe of ``app.py``, which
defines the engine binary's path and itself imports the standard library
only. So ``llamacpp_runtime.repository`` stays importable with nothing but
``src/backend`` on the path.
"""
import logging
import math
import os
from typing import Callable, Tuple, Union

from utils import text_generation_engines

logger = logging.getLogger(__name__)

_Number = Union[int, float]


def _path(name: str, default: str) -> str:
    """The path override ``name`` when it is set and not empty, else
    ``default``."""
    return os.environ.get(name) or default


def _positive(name: str, default: _Number,
              convert: Callable[[str], _Number],
              maximum: _Number = math.inf,
              above: _Number = 0) -> _Number:
    """The override ``name`` as a positive number of at most ``maximum``.
    With the lower bound ``above`` it must be greater than that as well.
    A value that is set and is not one gives ``default`` and one warning,
    which names the bound."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = convert(raw.strip())
        valid = above < value <= maximum and math.isfinite(value)
    except (ValueError, OverflowError):
        valid = False
    if not valid:
        logger.warning(
            "Ignoring the environment override %s=%.60r: not a %s%s; using "
            "the default %s", name, raw,
            "number greater than {0}".format(above) if above
            else "positive number",
            "" if maximum == math.inf else " of at most {0}".format(maximum),
            default)
        return default
    return value


def _seconds(name: str, default: float, above: float = 0) -> float:
    """A time limit in seconds, greater than ``above`` when that is
    given."""
    return float(_positive(name, default, float, above=above))


def _port(name: str, default: int) -> int:
    """A TCP port."""
    return int(_positive(name, default, int, maximum=65535))


def _port_range(first_name: str, last_name: str,
                default: Tuple[int, int]) -> Tuple[int, int]:
    """An inclusive port range. Overrides that put the first port after the
    last give ``default`` and one warning."""
    first = _port(first_name, default[0])
    last = _port(last_name, default[1])
    if first > last:
        logger.warning(
            "Ignoring the environment overrides %s and %s: %d is greater "
            "than %d; using the default range %d to %d",
            first_name, last_name, first, last, default[0], default[1])
        return default
    return first, last


# --- paths -----------------------------------------------------------------

#: The llama.cpp engine binary. Its directory is the working directory of
#: every engine process. The path and its override ``LLAMACPP_SERVER_BIN``
#: are defined in ``utils.text_generation_engines``, because the engine
#: probe of ``app.py`` reads the path on every image and this package is
#: imported only on an image that has the engine.
DEFAULT_LLAMA_SERVER_BIN = text_generation_engines.DEFAULT_LLAMA_SERVER_BIN
LLAMA_SERVER_BIN = text_generation_engines.LLAMA_SERVER_BIN

#: The directory of the ``ffmpeg`` and ``ffprobe`` programs that the image
#: builds for the engine's video input. When it exists, it comes first on
#: the ``PATH`` of every engine process (``engine_process.child_path``).
LLAMACPP_FFMPEG_BIN_DIR = _path(
    "LLAMACPP_FFMPEG_BIN_DIR", "/opt/dda/llama.cpp/ffmpeg/bin")

#: Root of every staged llama.cpp repository on the device. Each model is
#: at ``{LLAMACPP_MODEL_DIR}/{model_name}/model.json``.
LLAMACPP_MODEL_DIR = _path(
    "LLAMACPP_MODEL_DIR", "/aws_dda/dda_triton/llamacpp_model_repo")

#: The runtime's own directory. It holds the three directories below,
#: unless one of them has an override of its own. A load sets the owners
#: and modes of what it finds there (``ownership``).
LLAMACPP_ROOT_DIR = _path("LLAMACPP_ROOT_DIR", "/aws_dda/llamacpp")

#: The store of model weight files.
LLAMACPP_WEIGHTS_DIR = _path(
    "LLAMACPP_WEIGHTS_DIR", os.path.join(LLAMACPP_ROOT_DIR, "weights"))

#: Mode 0700, owned by the user the engine runs as. It holds the API key
#: files and is the engine's ``HOME``.
LLAMACPP_STATE_DIR = _path(
    "LLAMACPP_STATE_DIR", os.path.join(LLAMACPP_ROOT_DIR, "run"))

#: Mode 0700, owned by the user the engine runs as: the engine's CUDA
#: kernel cache.
LLAMACPP_CUDA_CACHE_DIR = _path(
    "LLAMACPP_CUDA_CACHE_DIR", os.path.join(LLAMACPP_ROOT_DIR, "cuda_cache"))

# --- ports -----------------------------------------------------------------

#: The Control_Server listens on loopback only. 8901 is the vLLM runtime.
LLAMACPP_RUNTIME_HOST = "127.0.0.1"
DEFAULT_LLAMACPP_RUNTIME_PORT = 8902
LLAMACPP_RUNTIME_PORT = _port(
    "LLAMACPP_RUNTIME_PORT", DEFAULT_LLAMACPP_RUNTIME_PORT)

#: An engine process listens on the first free port of this inclusive
#: range, found by a test bind on 127.0.0.1.
ENGINE_PORT_FIRST, ENGINE_PORT_LAST = _port_range(
    "LLAMACPP_ENGINE_PORT_FIRST", "LLAMACPP_ENGINE_PORT_LAST", (8911, 8930))

# --- time limits, in seconds -----------------------------------------------

#: How long an engine process may take to answer its health check.
ENGINE_START_TIMEOUT_S = _seconds("LLAMACPP_ENGINE_START_TIMEOUT_S", 900.0)

#: How long a stopped engine process gets after SIGTERM before SIGKILL. On
#: backend shutdown it is one deadline shared by all engine processes.
ENGINE_STOP_GRACE_S = _seconds("LLAMACPP_ENGINE_STOP_GRACE_S", 20.0)

#: Limits of the manager's HTTP calls to an engine process.
ENGINE_HTTP_CONNECT_TIMEOUT_S = _seconds(
    "LLAMACPP_ENGINE_HTTP_CONNECT_TIMEOUT_S", 5.0)
ENGINE_HTTP_WRITE_TIMEOUT_S = _seconds(
    "LLAMACPP_ENGINE_HTTP_WRITE_TIMEOUT_S", 30.0)
ENGINE_HTTP_POOL_TIMEOUT_S = _seconds(
    "LLAMACPP_ENGINE_HTTP_POOL_TIMEOUT_S", 5.0)
#: Read limit of a non-streaming generation.
ENGINE_GENERATE_READ_TIMEOUT_S = _seconds(
    "LLAMACPP_ENGINE_GENERATE_READ_TIMEOUT_S", 600.0)
#: Read limit between two chunks of a stream.
ENGINE_STREAM_READ_TIMEOUT_S = _seconds(
    "LLAMACPP_ENGINE_STREAM_READ_TIMEOUT_S", 120.0)
#: Read limit of a tokenize call.
ENGINE_TOKENIZE_READ_TIMEOUT_S = _seconds(
    "LLAMACPP_ENGINE_TOKENIZE_READ_TIMEOUT_S", 10.0)

#: Limits of one health poll while an engine process starts.
ENGINE_HEALTH_CONNECT_TIMEOUT_S = _seconds(
    "LLAMACPP_ENGINE_HEALTH_CONNECT_TIMEOUT_S", 5.0)
ENGINE_HEALTH_READ_TIMEOUT_S = _seconds(
    "LLAMACPP_ENGINE_HEALTH_READ_TIMEOUT_S", 10.0)

# --- the reload of staged models after a backend start -----------------------

#: The longest pause between two attempts of a model component's cleanup to
#: reach the Control_Server: ``wait_for_server`` of
#: ``dda_triton.model_autostart_utils`` pauses 3, 6, 12 and 24 s between
#: its five probes. A literal with no override. A test holds it equal to
#: the pause it computes from that function's own defaults.
RELOAD_MIN_START_DELAY_S = 24


def _reload_start_delay() -> float:
    """``RELOAD_START_DELAY_S``: 30 s, or the override
    ``LLAMACPP_RELOAD_START_DELAY_S`` when that is a number greater than
    ``RELOAD_MIN_START_DELAY_S``. Any other value gives 30 s and one
    warning that names the bound, so no setting makes the wait shorter
    than the pause it has to outlast."""
    return _seconds("LLAMACPP_RELOAD_START_DELAY_S", 30.0,
                    above=RELOAD_MIN_START_DELAY_S)


#: How long the reload waits, from the moment the Control_Server's port is
#: open, before it requests its first load. When the LocalServer restarts,
#: Greengrass restarts every model component with it, and a component's
#: cleanup is already probing the port when the backend starts. The wait is
#: longer than the cleanup's longest pause between two probes, so the
#: cleanup removes the staged repository before the reload looks for it,
#: and the component's Startup makes the model's one load.
RELOAD_START_DELAY_S = _reload_start_delay()

#: The waits between the passes of the reload. A load that the preflight
#: refused is repeated after each, so a model gets at most four attempts.
#: A literal: the value of the vLLM runtime's reload schedule, which this
#: package does not import.
RELOAD_RETRY_BACKOFF_SECONDS = (30, 120, 480)

# --- names and values without an override ------------------------------------

#: The user id and the group id every engine process runs as: a user of
#: the engine's own, which owns nothing but the state directory and the
#: CUDA cache directory. Two literals with no override, so that no setting
#: of a device can change who the engine is. The ids need no account:
#: a process is started with them as numbers.
ENGINE_UID = 71000
ENGINE_GID = 71000

#: A model name, which is also the name of its staged directory. Match a
#: whole string against it (``re.fullmatch``): ``$`` alone also matches
#: before a trailing newline.
MODEL_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"

#: The reasoning effort levels a request can be sent with, and the level a
#: device uses when none is stored.
REASONING_EFFORT_LEVELS = ("off", "low", "high", "xhigh")
DEFAULT_REASONING_EFFORT = "high"

#: Key of the device reasoning setting's row in ``device_settings``.
REASONING_SETTING_KEY = "textGeneration.reasoningEffort"

#: Marker files of a staged repository, with the names the vLLM runtime
#: uses: an explicit unload, and the component that staged the repository.
UNLOAD_MARKER_NAME = ".dda_explicit_unload"
STAGE_OWNER_MARKER_NAME = ".dda_stage_owner.json"
