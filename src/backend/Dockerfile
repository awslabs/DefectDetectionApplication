ARG OS
# The base image. For Ubuntu 22.04 it is named by digest: the tag 22.04 moves
# to a newer image every few weeks, and apt cannot install from a snapshot
# that is older than the base image's own packages. Any other value of OS
# gives that release's tag, as before. The substitution needs the Dockerfile
# syntax 1.7 (Docker Engine 26 or later).
FROM public.ecr.aws/ubuntu/ubuntu:${OS/22.04/22.04@sha256:bea3e9ce454d8bbd1fc005efd77dd06e9ac3bcdeceb3efd9d2e0c7d6fc1a11e7}
ENV DEBIAN_FRONTEND=noninteractive
# ── Pinned system packages ──────────────────────────────────────────────────
# This file builds two images: the amd64 component on Ubuntu 22.04, which the
# Build Fleet builds, and the generic arm64 component. The system packages of
# the first are held; the second installs as it always did.
# An apt step installs what Ubuntu's archive offers on the day of the build.
# In a build for amd64 on Ubuntu 22.04, apt_snapshot/use_apt_snapshot.sh
# points this image's apt sources at Ubuntu's snapshot service instead, at the
# timestamps of apt_snapshot/amd64/snapshots: every apt step below, the apt
# calls inside the install scripts included, then installs what it installed
# for the image that apt_snapshot/amd64/dpkg-packages.list describes. The file
# names one timestamp for each group of apt steps: `early` for the steps down
# to `COPY requirements.txt`, `main` for the steps from `COPY edgeagent` on,
# and `late` from the apt step after the application code on. In a build for
# another architecture or another Ubuntu release the script says so and
# changes nothing, and each step that exists for the snapshot is skipped.
#   * The script runs before the first apt step, and again after the line
#     that adds the toolchain PPA, before apt reads the new source.
#   * After the last step that installs a system package the script puts the
#     sources back (`restore`), and check_dpkg_packages.py fails the build
#     when the image holds anything other than what the list names (see the
#     end of this file).
#   * This base image has no CA certificates, and the snapshot service
#     answers over https only. So the script's first call makes one fetch
#     without the check of the server's TLS certificate: one `apt-get update`
#     that reads the `main` indexes of the snapshot and nothing else, and one
#     `apt-get install` of `ca-certificates`, which brings `openssl` with it.
#     The check is off for these two commands and for the host of the
#     snapshot service only, and no apt configuration is written. What still
#     vouches for the two packages is what vouches for every package of this
#     image: apt checks the signature of Ubuntu's archive key on each index,
#     with the key that the base image holds, and the SHA256 of each package
#     against that index. Neither check is switched off. Every apt command
#     after the fetch checks the certificate. use_apt_snapshot.sh says more
#     at its head.
# test/backend-test/build_save_pkgs/test_apt_snapshot.py fails when an apt
# step stands before the script or a source is added without it. How a
# timestamp changes: README.md, section 4.9.
# The script and the timestamps are copied here, before the first apt step:
# a changed timestamp reruns every step below.
COPY apt_snapshot/use_apt_snapshot.sh /apt_snapshot/use_apt_snapshot.sh
COPY apt_snapshot/amd64/snapshots /apt_snapshot/amd64/snapshots
RUN sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots early
RUN apt-get update && apt-get install -y software-properties-common wget build-essential cmake libffi-dev zlib1g-dev libssl-dev libsqlite3-dev gdb
RUN apt-get update
RUN wget https://www.python.org/ftp/python/3.11.9/Python-3.11.9.tgz
RUN tar -xzf Python-3.11.9.tgz
RUN cd Python-3.11.9 && \
    ./configure --enable-optimizations --enable-shared && \
    make -j$(nproc) && \
    make install
RUN find / -name "libpython3.11.so.1.0" -print
RUN update-alternatives --install /usr/local/bin/python3 python3 /usr/local/bin/python3.11 1 \
    && update-alternatives --set python3 /usr/local/bin/python3.11

RUN add-apt-repository ppa:ubuntu-toolchain-r/test -y && \
    sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots early && \
    apt-get update && \
    apt install gcc-11 g++-11 -y && \
    rm /usr/bin/gcc && \
    rm /usr/bin/g++ && \
    ln -s /usr/bin/gcc-11 /usr/bin/gcc && \
    ln -s /usr/bin/g++-11 /usr/bin/g++

RUN apt-get install --only-upgrade ncurses-base 
RUN apt-get install --only-upgrade ncurses-bin
RUN apt-get update && apt-get install -y libb64-0d && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
COPY dda_triton/model_conversion_requirements.txt ./model_conversion_requirements.txt

COPY edge_ml1_p_camera_management ./edge_ml1_p_camera_management
COPY edgeagent ./edgeagent
# From here on the apt steps read the snapshot of the group `main` (see
# "Pinned system packages" above).
RUN sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots main
# ── Pinned Python packages ──────────────────────────────────────────────────
# pip_constraints/amd64/requirements-py311.txt fixes the version of every
# Python package that pip installs for this image's one interpreter (the
# Python 3.11 built above), one `name==version` per line. Every pip command
# below names the list with PIP_CONSTRAINT on the command itself. The
# variable also reaches the pip calls inside the install scripts, so the
# scripts carry no option. It is set per command and not with ENV or ARG:
# either would also reach the Edge_MCP_Server venv's install below, which
# keeps its own lock with other versions of some of the same packages, and
# ENV would stay set in the running container.
# The list describes the image for amd64 on Ubuntu 22.04, as the list of the
# system packages does (see "Pinned system packages" above). In a build for
# another architecture or another Ubuntu release, the generic arm64 component
# among them, the step after the copy empties the image's copy of the list,
# so that pip installs there without a held version, as it always did.
# After the last pip step, check_pip_constraints.py fails the build when the
# image holds anything other than what the list names (see near the end of
# this file). A build that the list does not describe skips that check.
# test/backend-test/build_save_pkgs/test_pip_constraints_variants.py fails
# when a pip command names no list or another one. How to change a version:
# README.md, section 4.8.
# The list is copied here, just before the first pip step, so that a change
# to the list reruns the steps from here on and nothing above.
COPY pip_constraints/amd64 ./pip_constraints/amd64
RUN if ! sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots applies; then \
        for list in /pip_constraints/amd64/*; do : > "$list"; done; \
        echo "pip_constraints: not used: the list describes the image for amd64 on Ubuntu 22.04, which this build is not. Its copy in this image is emptied, and pip holds no version"; \
    fi
# Pre-install the PINNED awscrt==0.36.1 (the exact transitive dep of
# awsiotsdk==1.31.0) from its official manylinux wheel. The old JetPack-4-era
# awscrt==0.14.7 source-build (with the libcrypto.a shuffle to dodge the
# vendored aws-lc / system OpenSSL link collision) is gone: modern awscrt
# ships prebuilt wheels for this platform, and 0.14.7's aws-c-event-stream
# carried the fatal "Continuation ref count has gone negative" abort that
# crash-looped the backend over Greengrass IPC (awscrt-event-stream-crash
# fix). --only-binary guarantees the wheel is used (no source build, no
# OpenSSL trap). This pre-install satisfies awsiotsdk's pin so
# prereqs_install.sh below does not re-resolve awscrt.
RUN PIP_CONSTRAINT=/pip_constraints/amd64/requirements-py311.txt python3 -m pip install --no-cache-dir --only-binary :all: awscrt==0.36.1 && \
    python3 -c "import awscrt.mqtt, awscrt.eventstream; print('awscrt wheel OK')"
# prereqs_install.sh calls pip (requirements.txt, then requests): the list
# reaches those calls through the variable.
RUN PIP_CONSTRAINT=/pip_constraints/amd64/requirements-py311.txt ./edge_ml1_p_camera_management/prereqs_install.sh 
# Edge_MCP_Server: the MCP SDK in its own virtualenv (wheel-only lock), so
# the backend interpreter never imports it (mcp-servers design D20).
COPY mcp_edge/requirements.lock.txt ./mcp_edge/requirements.lock.txt
RUN python3 -m venv /opt/dda/mcp-venv && /opt/dda/mcp-venv/bin/pip install --no-cache-dir --only-binary :all: -r ./mcp_edge/requirements.lock.txt && /opt/dda/mcp-venv/bin/python -c "import mcp, mcp.server; print('mcp venv OK')"
# Bake the pinned model conversion dependencies into the image at build time so they
# are already present and importable at container startup, removing the need for a
# network-dependent runtime pip install on offline/air-gapped devices.
RUN PIP_CONSTRAINT=/pip_constraints/amd64/requirements-py311.txt python3.11 -m pip install --no-cache-dir -r ./model_conversion_requirements.txt
# ── ONNX Runtime (CPU) for the pluggable ONNX inference engine ─────────────
# The OnnxRunner in dda_triton/resources_for_copy/inference_runtimes.py imports
# onnxruntime lazily when a model's manifest declares runtime="onnx" (YOLO /
# RF-DETR object-detection + segmentation models). Without it those models fail
# to initialize in the Triton python stub with "ModuleNotFoundError: No module
# named 'onnxruntime'" and sit in LOADING forever (DLR/Neo models are
# unaffected — engines import lazily per-runner). The JetPack images build a
# GPU onnxruntime; this image serves the CPU targets (x86_64 and the generic
# arm64 CPU component), so it installs the onnxruntime 1.16.3 cp311
# manylinux_2_17 CPU wheel and OnnxRunner uses the CPU provider.
ARG ONNXRUNTIME_SPEC=onnxruntime==1.16.3
RUN PIP_CONSTRAINT=/pip_constraints/amd64/requirements-py311.txt python3.11 -m pip install --no-cache-dir ${ONNXRUNTIME_SPEC}
RUN ./edge_ml1_p_camera_management/install_aravis.sh
RUN python3.11 -m grpc_tools.protoc --proto_path=./edgeagent --python_out=. --grpc_python_out=. edgeagent/edge-agent.proto
RUN apt update -y
# libssl1.1 (OpenSSL 1.1 runtime) exists only through focal; on
# jammy the base already ships libssl3 and the edgemlsdk debs carry their
# own OpenSSL 3.x (openssl.deb). Gate on the base's own /etc/os-release:
# the OS build-arg is out of scope in RUN (declared only before FROM).
RUN . /etc/os-release && if [ "$VERSION_ID" = "18.04" ] || [ "$VERSION_ID" = "20.04" ] ; then \
    apt-get install libssl1.1 -y; \
    fi
RUN apt update -y
RUN apt install libexif12 libcurl4 libarchive13 gstreamer1.0-tools gstreamer1.0-libav ffmpeg -y
RUN if [ "$OS" = "18.04" ] ; then \
    apt install libavcodec-extra57i -y; \
    fi

RUN find / -name "libpython3.11.so.1.0" -print

RUN apt clean -y

COPY app.py ./
# Docker healthcheck helper (edge-deploy-reliability, Defect B): compose runs
# `python3 /healthcheck.py` as the backend healthcheck. Lands at /healthcheck.py
# (no WORKDIR is set, so ./ is /).
COPY healthcheck.py ./
COPY logging.conf ./
COPY dao ./dao
COPY utils ./utils
# Verify Nvidia CSI config is correct
RUN echo "Verifying Nvidia CSI configuration..." && \
    grep -A 5 "Nvidia CSI" ./utils/config/default_camera_configurations.json && \
    echo "Config verification complete"
COPY metrics ./metrics
COPY model ./model
COPY mqtt ./mqtt
COPY resources ./resources
COPY gstreamer ./gstreamer
COPY triggers ./triggers
COPY exceptions ./exceptions
COPY snapshot ./snapshot
COPY defect_detection_config ./defect_detection_config
COPY dda_logging ./dda_logging
COPY endpoints ./endpoints
COPY data_models ./data_models
COPY camera_discovery ./camera_discovery
COPY camera_sync ./camera_sync
COPY workflow_engine ./workflow_engine
# rtsp-rtmp-stream-cameras: the Stream_Ingest_Service package. A new module
# needs its own COPY: resources/accessors/image_source_accessor.py imports it
# at module load, so without this line the backend cannot start.
COPY stream_ingest ./stream_ingest
# vllm-triton-inference (Requirements 4.1, 8.7): the companion vLLM runtime
# package. Every new src/backend module needs a COPY line here — missing ones
# have caused startup regressions (endpoints/text_generation.py imports
# vllm_runtime.manager at module load). The other modules this feature adds
# ride existing COPYs: endpoints/text_generation.py (COPY endpoints),
# workflow_engine/llm_inference.py + vendored catalog (COPY workflow_engine),
# dda_triton/vllm_model_prep.py (COPY dda_triton),
# utils/feature_configs_utils.py (COPY utils), app.py (COPY app.py).
COPY vllm_runtime ./vllm_runtime
# llama.cpp runtime package (llamacpp-engine-support): every backend image
# carries every top-level backend package. Only an image with the llama.cpp
# engine binary imports it; app.py's engine probe decides.
COPY llamacpp_runtime ./llamacpp_runtime
# Rainier-VL runtime package (rainier-vl-engine-support): every backend image
# carries every top-level backend package, also where nothing imports it.
COPY rainier_runtime ./rainier_runtime
COPY local_auth ./local_auth
COPY user_accounts_sync ./user_accounts_sync
COPY mcp_edge ./mcp_edge
COPY alembic ./alembic
COPY alembic.ini ./
COPY dda_triton ./dda_triton
COPY lyra_anomalies_mask_utils ./lyra_anomalies_mask_utils
COPY lyra_science_processing_utils ./lyra_science_processing_utils
CMD ["python3.11", "app.py"]

# The apt step below, and every apt step after it, read the snapshot of the
# group `late` (see "Pinned system packages" above).
RUN sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots late
# Temporary to fix CVE-2024-24806 and CVE-2024-0553 until slim-buster base image is fixed
RUN apt-get update \
    # Install build tools (if needed for compiling)
    && apt-get install -y --no-install-recommends build-essential \
    # Install tools for managing libraries
    libgnutls28-dev libuv1 \
    # Clean up to reduce image size
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

## TODO: Remove copy edgemlsdk files here. Change to direct build in Docker
# To test and build - Copy artifacts file to /src/backend/edgemlsdk
COPY edgemlsdk ./edgemlsdk
# The SDK builder hands over one Ubuntu package as a file, liborc-0.4-0, which
# it took from the live archive on the day it was built, and
# install_edgemlsdk.sh installs that file with dpkg. In a build that uses the
# snapshot, put the snapshot's package in its place, so that the image keeps
# the version that apt installed above (see "Pinned system packages").
RUN if sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots applies; then \
        apt-get update && cd /tmp && apt-get download liborc-0.4-0 && \
        mv /tmp/liborc-0.4-0_*.deb /edgemlsdk/liborc-0.4-0.deb && rm -rf /var/lib/apt/lists/*; \
    fi
# install_edgemlsdk.sh calls pip (boto3, scikit-learn, dill and the panorama
# wheel): the list reaches those calls through the variable.
RUN PIP_CONSTRAINT=/pip_constraints/amd64/requirements-py311.txt ./edge_ml1_p_camera_management/install_edgemlsdk.sh
# The step above is the last one that installs a system package (see "Pinned
# system packages" above). The apt sources become those of the base image
# again, so the image that ships reads the live archive as it always did.
RUN sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots restore
# The pinned-package checks. The install_edgemlsdk.sh step is also the last
# one that installs a Python package (see "Pinned Python packages" above),
# so what pip has installed now is what the image ships.
# check_pip_constraints.py compares it with
# pip_constraints/amd64/requirements-py311.txt and fails the build on any
# difference: another version, a package that the list does not name, a
# listed package that is missing. check_dpkg_packages.py does the same for
# the system packages: it compares dpkg's status file with
# apt_snapshot/amd64/dpkg-packages.list and fails the build on another
# version, another status, a package that the list does not name, a listed
# package that is missing. Every check of this step runs before the step
# fails, so one build reports every difference. Both lists describe the image
# for amd64 on Ubuntu 22.04; any other build skips the checks and says so.
# The dpkg list and the two scripts are copied here, not with the timestamps
# or the Python list, so that a corrected list or script does not rerun the
# installs.
COPY apt_snapshot/amd64/dpkg-packages.list /apt_snapshot/amd64/dpkg-packages.list
COPY check_pip_constraints.py ./
COPY check_dpkg_packages.py ./
RUN rc=0; \
    if sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots applies; then \
        python3.11 check_pip_constraints.py /pip_constraints/amd64/requirements-py311.txt || rc=1; \
    else \
        echo "check_pip_constraints: skipped: the list describes the image for amd64 on Ubuntu 22.04, which this build is not"; \
    fi; \
    if sh /apt_snapshot/use_apt_snapshot.sh /apt_snapshot/amd64/snapshots applies; then \
        python3.11 check_dpkg_packages.py /apt_snapshot/amd64/dpkg-packages.list || rc=1; \
    else \
        echo "check_dpkg_packages: skipped: the list describes the image for amd64 on Ubuntu 22.04, which this build is not"; \
    fi; \
    exit $rc
COPY dlr_disable_phone_home.py ./
RUN python3.11 dlr_disable_phone_home.py

#TODO:change to user to scope the permission. Currently needed to persist the TinyDB data
USER root
