#
#  Copyright 2025 Amazon Web Services, Inc.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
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

import time
import socket
import logging
import sys
from collections import namedtuple

logging.basicConfig(
    format="%(levelname)s:%(message)s",
    level=logging.DEBUG,
    handlers=[logging.StreamHandler(sys.stdout)],
)


# Function to check if localhost:5000 is reachable
def is_port_open(host, port, requestBy, timeout=10):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (socket.timeout, socket.error) as e:
        logging.debug(f"{requestBy}: Socket exception is {e}")
        return False


# Retry logic to wait for the server to start
def wait_for_server(host, port, requestBy, retries=5, delay=3):
    """
    Waits for the server to be reachable, retrying if necessary.

    :param retries: Number of times to retry before giving up
    :param delay: Seconds to wait between retries
    :return: True if the server is reachable, False otherwise
    """
    for attempt in range(retries):
        if is_port_open(host, port, requestBy):
            logging.info(
                f"{requestBy}: Server is reachable on {host}:{port} with retry:{attempt}. Proceeding with request..."
            )
            return True
        else:
            if attempt < retries - 1:
                sleep_time=delay * (2 ** attempt)
                logging.info(
                    f"{requestBy}: Attempt {attempt + 1}/{retries}: Server not reachable. Retrying in {sleep_time} seconds..."
                )
                time.sleep(sleep_time)

    logging.info(f"{requestBy}: Server is still not reachable after {retries} retries.")
    return False


# The model-control listener of the backend: a loopback endpoint for the
# model components' own requests, which serves them without a credential when
# the station's local login or token authentication is on. The backend binds
# 127.0.0.1; the scripts name it localhost, as they name the device API, so
# that the proxy variables of a lifecycle step (NO_PROXY=localhost) leave
# their requests on the device. The port and the header equal those of
# dda_triton/model_control_server.py, which a test holds equal: the scripts
# run on the host and cannot import the backend's module.
MODEL_CONTROL_HOST = "localhost"
MODEL_CONTROL_PORT = 8903
CONTROL_HEADER = "X-DDA-Model-Control"
CONTROL_HEADERS = {CONTROL_HEADER: "1"}
PROBE_PATH = "/model-control"
DEVICE_API_HOST = "localhost"
DEVICE_API_PORT = 5000

#: Where a lifecycle step sends its requests; ``kind`` is ``model_control``
#: or ``device_api``.
BackendEndpoint = namedtuple("BackendEndpoint", ["host", "port", "kind"])


def is_model_control_listener(host, port, requestBy, timeout=10):
    """Whether the service on ``host:port`` answers the probe as the listener.

    True: it answered 200 with the control header ``1``. False: it gave
    another answer. None: it gave no HTTP answer (the request or the reading
    of the answer raised). The status is read first.
    """
    try:
        import requests
        headers = {"accept": "application/json"}
        headers.update(CONTROL_HEADERS)
        response = requests.get(f"http://{host}:{port}{PROBE_PATH}", headers=headers,
                                timeout=timeout)
        if response.status_code != 200:
            return False
        return response.headers.get(CONTROL_HEADER) == CONTROL_HEADERS[CONTROL_HEADER]
    except Exception as e:  # noqa: BLE001 - no HTTP answer
        logging.debug(f"{requestBy}: the probe of {host}:{port} gave no HTTP answer: {e}")
        return None


def choose_backend(requestBy, waiter=None, probe=None):
    """The :data:`BackendEndpoint` that this lifecycle step sends its requests
    to, or None when neither the listener nor the device API is reachable.

    It waits for the listener's port and probes it; a probe that answers as
    the listener chooses it. Else it waits for the device API's port, and if
    no probe has answered True or False yet, probes once more, which finds a
    listener that came up during the waits. Else the device API is chosen if
    its port was open, with one WARNING that names the reason. Both waits use
    ``wait_for_server``'s schedule.
    """
    waiter = waiter or wait_for_server
    probe = probe or is_model_control_listener
    listener = f"{MODEL_CONTROL_HOST}:{MODEL_CONTROL_PORT}"

    def ask():
        answer = probe(MODEL_CONTROL_HOST, MODEL_CONTROL_PORT, requestBy)
        return answer if answer is True or answer is False else None

    def chosen():
        logging.info(f"{requestBy}: using the model-control listener at {listener}")
        return BackendEndpoint(MODEL_CONTROL_HOST, MODEL_CONTROL_PORT, "model_control")

    answer = None
    listener_port_open = bool(waiter(MODEL_CONTROL_HOST, MODEL_CONTROL_PORT, requestBy))
    if listener_port_open:
        answer = ask()
        if answer is True:
            return chosen()
    device_api_open = bool(waiter(DEVICE_API_HOST, DEVICE_API_PORT, requestBy))
    if answer is None:
        answer = ask()
        if answer is True:
            return chosen()
    if not device_api_open:
        return None
    if answer is False:
        reason = "the service there did not answer as the listener"
    elif listener_port_open:
        reason = "the service there gave no HTTP answer"
    else:
        reason = "the port is closed"
    logging.warning(
        f"{requestBy}: not using the model-control listener at {listener} ({reason}); "
        f"using the device API at {DEVICE_API_HOST}:{DEVICE_API_PORT}"
    )
    return BackendEndpoint(DEVICE_API_HOST, DEVICE_API_PORT, "device_api")
