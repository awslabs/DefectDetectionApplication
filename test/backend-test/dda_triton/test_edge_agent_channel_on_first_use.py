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
"""The backend makes the LFV edge agent's gRPC client at its first use.

``utils/server_setup.py`` made the client, and with it a gRPC channel, when
the backend started. A process that holds a gRPC channel has gRPC's
threads, and with gRPC's fork support on it can wait in gRPC's fork handlers
whenever it starts a process by a fork
(https://github.com/grpc/grpc/issues/44214). A backend that stays with
Triton never calls the edge agent. So ``server_setup`` now puts
``OnFirstUse(LFVEdgeAgent)`` where the client stood, and the first call
makes the client.

* ``OnFirstUse`` by itself: nothing is made before the first read of a
  public attribute, first reads at the same moment make one object, and a
  factory that raised is called again at the next read.
* ``utils/server_setup.py``, read as a syntax tree, because the module
  needs a backend image to be imported: it assigns
  ``OnFirstUse(LFVEdgeAgent)`` and calls ``LFVEdgeAgent`` nowhere.
* The client behind the holder answers as the client itself.
* The real gRPC library in a process of its own, with the backend's two
  gRPC settings: making the holder starts no thread, and the first call
  starts some.

The last two need grpcio and skip without it. The job that runs this
directory installs it.

Run (finite, non-watch):
    PYTHONPATH=src/backend python3 -m pytest \
        test/backend-test/dda_triton/test_edge_agent_channel_on_first_use.py \
        -q -p no:cacheprovider
"""
import ast
import importlib.util
import os
import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path

import pytest

from utils.on_first_use import OnFirstUse

BACKEND = Path(__file__).resolve().parents[3] / "src" / "backend"


# ---------------------------------------------------------------------------
# The holder
# ---------------------------------------------------------------------------


def test_nothing_is_made_until_a_public_attribute_is_read():
    made = []

    def factory():
        made.append(1)
        return types.SimpleNamespace(value=7)

    holder = OnFirstUse(factory)

    assert made == []
    # A name that starts with an underscore is not handed on, so asking
    # for one makes nothing.
    assert not hasattr(holder, "_private")
    assert not hasattr(holder, "__wrapped__")
    assert made == []
    assert holder.value == 7
    assert holder.value == 7
    assert made == [1]


def test_first_reads_at_the_same_moment_make_one_object():
    made = []

    def factory():
        time.sleep(0.02)
        made.append(1)
        return types.SimpleNamespace(value=len(made))

    holder = OnFirstUse(factory)
    barrier = threading.Barrier(16)
    values = []

    def read():
        barrier.wait(timeout=10)
        values.append(holder.value)

    readers = [threading.Thread(target=read) for _ in range(16)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join(timeout=10)

    assert values == [1] * 16
    assert made == [1]


def test_a_factory_that_raised_is_called_again_at_the_next_read():
    calls = []

    def factory():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the object could not be made")
        return types.SimpleNamespace(value=3)

    holder = OnFirstUse(factory)

    with pytest.raises(RuntimeError):
        holder.value
    assert holder.value == 3
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# utils/server_setup.py
# ---------------------------------------------------------------------------


def test_server_setup_puts_the_holder_where_the_client_stood():
    tree = ast.parse(
        (BACKEND / "utils" / "server_setup.py").read_text(encoding="utf-8"))

    imported = {alias.asname or alias.name: node.module
                for node in tree.body if isinstance(node, ast.ImportFrom)
                for alias in node.names}
    assert imported.get("OnFirstUse") == "utils.on_first_use"
    assert imported.get("LFVEdgeAgent") == "edgeagent.lfv_edge_agent"

    [value] = [node.value for node in tree.body
               if isinstance(node, ast.Assign)
               and [ast.unparse(target) for target in node.targets]
               == ["lfv_edge_agent"]]
    assert ast.unparse(value) == "OnFirstUse(LFVEdgeAgent)"
    # Nothing in the module makes the client itself.
    assert [ast.unparse(node) for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and ast.unparse(node.func).split(".")[-1] == "LFVEdgeAgent"] == []


# ---------------------------------------------------------------------------
# The client behind the holder
# ---------------------------------------------------------------------------


@pytest.fixture
def edge_agent(monkeypatch):
    """``edgeagent/lfv_edge_agent.py``, loaded under a name of the test's
    own. Stand-ins take the place of the two modules that an image
    generates from the edge agent's proto file, and of
    ``grpc.insecure_channel``, so the test's process makes no channel.
    ``channels`` holds the target of every channel the module asked for,
    and ``stub`` is the class whose ``error`` a call raises when it is
    set."""
    grpc = pytest.importorskip("grpc")
    messages = types.ModuleType("edge_agent_pb2")
    messages.ListModelsRequest = types.SimpleNamespace
    messages.ModelStatus = types.SimpleNamespace(
        Name={1: "RUNNING"}.__getitem__)
    stubs = types.ModuleType("edge_agent_pb2_grpc")

    class EdgeAgentStub:
        error = None

        def __init__(self, channel):
            self.channel = channel

        def ListModels(self, request):
            if EdgeAgentStub.error is not None:
                raise EdgeAgentStub.error
            return types.SimpleNamespace(models=[types.SimpleNamespace(
                model_component="model-1", status=1)])

    stubs.EdgeAgentStub = EdgeAgentStub
    monkeypatch.setitem(sys.modules, "edge_agent_pb2", messages)
    monkeypatch.setitem(sys.modules, "edge_agent_pb2_grpc", stubs)
    spec = importlib.util.spec_from_file_location(
        "lfv_edge_agent_under_test",
        str(BACKEND / "edgeagent" / "lfv_edge_agent.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    channels = []
    monkeypatch.setattr(
        module.grpc, "insecure_channel",
        lambda target: channels.append(target) or object())
    return types.SimpleNamespace(
        module=module, grpc=grpc, channels=channels, stub=EdgeAgentStub)


def test_the_client_behind_the_holder_answers_as_the_client_itself(
        edge_agent):
    module, grpc = edge_agent.module, edge_agent.grpc
    socket = module.LFV_EDGE_AGENT_SOCKET
    client = module.LFVEdgeAgent()
    assert edge_agent.channels == [socket]

    holder = OnFirstUse(module.LFVEdgeAgent)
    # The holder has made no client yet, and so no channel.
    assert edge_agent.channels == [socket]

    models = [{"model_component": "model-1", "status": "RUNNING"}]
    assert client.list_models() == models
    assert holder.list_models() == models
    assert holder.list_models() == models
    # The first call made the holder's client, on the client's socket, and
    # the second call used that client again.
    assert edge_agent.channels == [socket, socket]

    class NotFound(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.NOT_FOUND

        def details(self):
            return "no such model"

    edge_agent.stub.error = NotFound()
    for agent in (client, holder):
        with pytest.raises(module.GrpcException) as raised:
            agent.list_models()
        assert raised.value.status_code == 404
        assert str(raised.value) == "no such model"


# ---------------------------------------------------------------------------
# The real library
# ---------------------------------------------------------------------------

#: A process of its own, because gRPC's threads stay for the life of the
#: process that made a channel. It prints what the test reads.
CHILD = textwrap.dedent('''
    import os
    import sys
    import types


    def threads():
        """The name of every thread of this process, as the kernel has it."""
        names = []
        for task in os.listdir("/proc/self/task"):
            try:
                with open("/proc/self/task/{}/comm".format(task)) as handle:
                    names.append(handle.read().strip())
            except OSError:  # the thread ended meanwhile
                pass
        return sorted(names)


    # Stand-ins for the two modules that an image generates from the edge
    # agent's proto file. The stub asks the real channel for its call.
    messages = types.ModuleType("edge_agent_pb2")
    messages.ListModelsRequest = lambda: b"request"
    stubs = types.ModuleType("edge_agent_pb2_grpc")


    class EdgeAgentStub:
        def __init__(self, channel):
            self.ListModels = channel.unary_unary(
                "/test.EdgeAgent/ListModels",
                request_serializer=lambda value: value,
                response_deserializer=lambda value: value)


    stubs.EdgeAgentStub = EdgeAgentStub
    sys.modules["edge_agent_pb2"] = messages
    sys.modules["edge_agent_pb2_grpc"] = stubs

    import edgeagent.lfv_edge_agent as agent_module
    from utils.on_first_use import OnFirstUse

    # Nothing listens on this socket, so the call fails. The channel is
    # made all the same.
    agent_module.LFV_EDGE_AGENT_SOCKET = "unix://" + sys.argv[1]
    before = threads()
    agent = OnFirstUse(agent_module.LFVEdgeAgent)
    made = threads()
    try:
        agent.list_models()
        print("call: answered")
    except agent_module.GrpcException:
        print("call: GrpcException")
    after = threads()
    print("unchanged when the holder is made: {}".format(made == before))
    print("more after the first call: {}".format(len(after) > len(made)))
''')


@pytest.mark.skipif(not os.path.isdir("/proc/self/task"),
                    reason="reads the names of the threads from /proc")
def test_with_the_real_library_no_thread_starts_before_the_first_call(
        tmp_path):
    pytest.importorskip("grpc")
    # The conftest of test/backend-test sets PYTHONHOME for the test
    # process, as it does in an image. A Python child must not inherit it.
    environment = {name: value for name, value in os.environ.items()
                   if name != "PYTHONHOME"}
    environment.update(
        PYTHONPATH=str(BACKEND), PYTHONDONTWRITEBYTECODE="1",
        # The backend's two gRPC settings (src/docker-compose.yaml).
        GRPC_ENABLE_FORK_SUPPORT="1", GRPC_POLL_STRATEGY="poll")

    child = subprocess.run(
        [sys.executable, "-c", CHILD, str(tmp_path / "no-edge-agent.sock")],
        env=environment, cwd=str(tmp_path), capture_output=True, text=True,
        timeout=120)

    assert child.returncode == 0, child.stderr
    assert "call: GrpcException" in child.stdout, child.stdout
    assert "unchanged when the holder is made: True" in child.stdout, (
        child.stdout)
    assert "more after the first call: True" in child.stdout, child.stdout
