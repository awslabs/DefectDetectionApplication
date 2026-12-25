"""The initial node type catalog (Requirements 2.1-2.5, 2.8).

The catalog is data, not code: a list of NodeTypeDescriptor records.
GStreamer factories and argument shapes mirror the existing LocalServer
builder (src/backend/gstreamer/pipeline_builder.py) so compiled pipelines
run through the same element dialect GstPipelineManager already executes.

Argument templates use ``{placeholder}`` tokens resolved at compile time:
  - node parameter names (e.g. ``{device}``, ``{modelName}``)
  - compile context values (``{triton_model_repo}``, ``{triton_server_path}``,
    ``{dio_script_path}``, ``{dio_config_json}``, ``{python_handler_path}``,
    ``{dataset_location}``, ``{capture_meta}``)
"""

from __future__ import annotations

from dataclasses import replace

from .models import (
    ARCH_ARM64_CPU,
    ARCH_ARM64_JP5,
    ARCH_ARM64_JP6,
    ARCH_ARM64_JP7,
    ARCH_ARM64_NVIDIA,
    ARCH_SIM,
    ARCH_X86_64,
    ARCH_X86_64_NVIDIA,
    ARCHITECTURES,
    DEVICE_ARCHITECTURES,
    JP5_VLLM_ENABLED,
    SIM_RECORDING_BINDING_PREFIX,
    CATEGORY_INFERENCE,
    CATEGORY_INPUT,
    CATEGORY_OUTPUT,
    CATEGORY_POST_PROCESSING,
    CATEGORY_PREPROCESSING,
    CATEGORY_TRIGGER,
    GstMapping,
    NodeTypeDescriptor,
    ParameterDescriptor,
    PortDescriptor,
    PORT_TYPE_EVENT_SIGNAL,
    PORT_TYPE_INFERENCE_META,
    PORT_TYPE_VIDEO_FRAMES,
)
from ..stream_url import STREAM_URL_PATTERN
from ..nibbler_invocation import (
    NIBBLER_BASE_URL_REGEX,
    NIBBLER_DEFAULT_BASE_URL,
    NIBBLER_DEFAULT_MAX_TOKENS,
    NIBBLER_DEFAULT_MODEL,
    NIBBLER_DEFAULT_REASONING_EFFORT,
    NIBBLER_DEFAULT_TIMEOUT_SEC,
    NIBBLER_MAX_TIMEOUT_SEC,
    NIBBLER_MIN_TIMEOUT_SEC,
    NIBBLER_MODEL_EXAMPLES,
    NIBBLER_REASONING_EFFORTS,
)
from ..analytics.scene import (
    DEFAULT_ACTIVATE_AFTER,
    DEFAULT_CLEAR_AFTER,
    DEFAULT_EMIT,
    DEFAULT_MIN_OVERLAP,
    DEFAULT_ZONE_RULE,
    EMIT_MODES,
    ZONE_RULES,
)


def _element(factory, **args_template):
    return {"factory": factory, "args_template": dict(args_template)}


#: The rule-expression language shared by every executor-evaluated
#: ``condition`` parameter (inference_filter, conditional,
#: digital_output). This documents exactly what the shared condition
#: evaluator (LocalServer workflow engine and the test sandbox mirror)
#: supports — keep in sync with ``output_bindings.evaluate_condition``.
CONDITION_LANGUAGE_DESCRIPTION = (
    "Rule expression over the inference metadata fields is_anomalous "
    "(true/false; for object-detection models true when at least one "
    "object was detected) and confidence (number; the model's "
    "confidence score, for object detection the top detection's "
    "confidence). Supports the comparisons ==, !=, >=, <=, >, <, the "
    "logic operators && (and), || (or), ! (not), and parentheses; "
    "values are numbers (e.g. 0.8), 'quoted strings', or true/false; "
    "a bare field name is tested for truth. "
    "E.g. is_anomalous == true && confidence >= 0.8"
)

#: Working example expressions for every ``condition`` parameter, using
#: only the metadata fields the shared evaluator resolves (is_anomalous,
#: confidence). For object-detection (e.g. YOLO) models, is_anomalous is
#: true when at least one object was detected and confidence is the top
#: detection's confidence, so the same expressions cover detected /
#: not-detected routing.
CONDITION_EXAMPLES = (
    "is_anomalous == true",
    "confidence >= 0.8 && is_anomalous == true",
    "is_anomalous == true || confidence < 0.5",
    "!(is_anomalous == true)",
)


def _same_on_all_archs(element_chain=None, executor_binding=None, plugin_dependencies=None):
    """One identical GstMapping per architecture."""
    return [
        GstMapping(
            arch=arch,
            element_chain=list(element_chain or []),
            executor_binding=executor_binding,
            plugin_dependencies=list(plugin_dependencies or []),
        )
        for arch in ARCHITECTURES
    ]


def _same_on_device_archs(element_chain=None, executor_binding=None, plugin_dependencies=None):
    """One identical GstMapping per physical device architecture.

    Used by hardware-dependent node types whose ``sim`` mapping is a
    recording stub rather than the device realization (Requirement 12.6).
    """
    return [
        GstMapping(
            arch=arch,
            element_chain=list(element_chain or []),
            executor_binding=executor_binding,
            plugin_dependencies=list(plugin_dependencies or []),
        )
        for arch in DEVICE_ARCHITECTURES
    ]


def _recording_binding(node_type_id):
    """The sim-architecture recording stub for a hardware output node:
    an executor binding that records would-be actuations to the test
    run's recording log instead of any endpoint (Requirement 12.6)."""
    return GstMapping(
        arch=ARCH_SIM,
        executor_binding=SIM_RECORDING_BINDING_PREFIX + node_type_id,
    )


def _dataset_fed_sim_source():
    """The sim-architecture stub for a hardware frame source: fed from
    the Test_Dataset via ``multifilesrc location={dataset_location}``
    (resolved by the test harness), decoding with stock GStreamer
    elements only — no device paths, no DDA elements (Requirement 12.6).
    Shared by csi_camera_source, icam_source and folder_source."""
    return GstMapping(
        arch=ARCH_SIM,
        element_chain=[
            _element("multifilesrc", location="{dataset_location}"),
            _element("jpegparse"),
            _element("jpegdec", **{"idct-method": 2}),
            _element("videoconvert"),
        ],
        plugin_dependencies=["multifile", "jpeg", "videoconvertscale"],
    )


# --------------------------------------------------------------------------
# Shared element chains
# --------------------------------------------------------------------------

#: Caps that pin jpegdec to the formats it emits natively (no libjpeg-turbo
#: direct colour conversion): I420 for every YCbCr JPEG, GRAY8 for grayscale,
#: RGB for RGB-colourspace JPEGs; Y42B/Y444 admit a future jpegdec that emits
#: subsampling-native YUV. I420 MUST stay first: GStreamer 1.20 jpegdec
#: decides its direct RGB output from the first downstream format it
#: supports, and that path fails on 1.20.x ("Improper call to JPEG library
#: in state 205").
#: ';'-separated structures, no braces (args templates go through format_map).
JPEGDEC_NATIVE_CAPS = (
    "video/x-raw,format=I420;"
    "video/x-raw,format=Y42B;"
    "video/x-raw,format=Y444;"
    "video/x-raw,format=GRAY8;"
    "video/x-raw,format=RGB"
)

#: Architectures whose LocalServer image ships GStreamer 1.20.x (Ubuntu
#: 22.04) and decodes file JPEGs with jpegdec. JP5 (1.16.3), JP6 (pngdec),
#: JP7 and arm64_nvidia (both 1.24.2, the JetPack 7 image) never take the
#: direct path and keep the unconstrained chain.
#: The compiler's feed-first order uses the same set (design D10).
JPEGDEC_NATIVE_CAPS_ARCHS = (ARCH_X86_64, ARCH_X86_64_NVIDIA, ARCH_ARM64_CPU)


# Standard JPEG file decode chain used by the existing builder
# (filesrc ! emexifextract ! jpegparse ! jpegdec ! videoconvert ! videoflip).
# On the JPEGDEC_NATIVE_CAPS_ARCHS a capsfilter caps=JPEGDEC_NATIVE_CAPS
# follows jpegdec, so jpegdec never takes the GStreamer 1.20 direct RGB
# output path; videoconvert does the RGB conversion.
def _jpeg_file_chain(location_template, arch):
    chain = [
        _element("filesrc", blocksize=-1, location=location_template),
        _element("emexifextract"),
        _element("jpegparse"),
        _element("jpegdec", **{"idct-method": 2}),
    ]
    if arch in JPEGDEC_NATIVE_CAPS_ARCHS:
        chain.append(_element("capsfilter", caps=JPEGDEC_NATIVE_CAPS))
    chain.append(_element("videoconvert"))
    chain.append(_element("videoflip", method="automatic"))
    return chain


# JetPack 6 avoids GStreamer's libjpeg-based jpegdec (libdlr.so libjpeg
# collision); the executor stages a Pillow-decoded PNG and reads it via
# pngdec, matching pipeline_builder._add_file_image_source's JP6 path.
def _jp6_png_staged_chain(location_template):
    return [
        _element("filesrc", blocksize=-1, location=location_template),
        _element("pngdec"),
        _element("videoconvert"),
    ]


# --------------------------------------------------------------------------
# Input node types (Requirement 2.1)
# --------------------------------------------------------------------------

CSI_CAMERA_SOURCE = NodeTypeDescriptor(
    type_id="csi_camera_source",
    category=CATEGORY_INPUT,
    display_name="CSI Camera Input",
    # Optional inert activation scaffolding port (Requirement 7): edges
    # into it are dropped at compile time; no activation binding exists.
    inputs=[PortDescriptor("activation", PORT_TYPE_EVENT_SIGNAL)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("gain", "int", required=False, default=4,
                            constraints={"min": 0, "max": 100},
                            description="NVIDIA CSI sensor gain (0-100) applied "
                                        "through the CSI capture service; e.g. 4.",
                            examples=[4, 10]),
        ParameterDescriptor("exposure", "int", required=False, default=5000000,
                            constraints={"min": 0},
                            description="NVIDIA CSI sensor exposure time in "
                                        "nanoseconds, e.g. 5000000 (5 ms).",
                            examples=[5000000, 16000000]),
    ],
    # The NVIDIA CSI host capture service (nvidia-csi-capture.service)
    # continuously stages frames to /aws_dda/nvidia-csi-capture/latest.jpg
    # and reads gain/exposure from config.json; the compiled chain reads
    # that staged capture file. gain/exposure never enter an element
    # argument (no binding slots) — the csiSensorBinding marker selects the
    # sensor. JP6 avoids the libjpeg jpegdec collision via the PNG-staged
    # decode path (see _jp6_png_staged_chain). Simulation: fed from the
    # Test_Dataset (Requirement 12.6).
    mappings=[
        GstMapping(arch=ARCH_X86_64, element_chain=_jpeg_file_chain("/aws_dda/nvidia-csi-capture/latest.jpg", ARCH_X86_64),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        GstMapping(arch=ARCH_X86_64_NVIDIA, element_chain=_jpeg_file_chain("/aws_dda/nvidia-csi-capture/latest.jpg", ARCH_X86_64_NVIDIA),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        GstMapping(arch=ARCH_ARM64_CPU, element_chain=_jpeg_file_chain("/aws_dda/nvidia-csi-capture/latest.jpg", ARCH_ARM64_CPU),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        GstMapping(arch=ARCH_ARM64_JP5, element_chain=_jpeg_file_chain("/aws_dda/nvidia-csi-capture/latest.jpg", ARCH_ARM64_JP5),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        GstMapping(arch=ARCH_ARM64_JP6, element_chain=_jp6_png_staged_chain("/aws_dda/nvidia-csi-capture/latest.jpg.dda_decoded.png"),
                   plugin_dependencies=["coreelements", "png", "videoconvertscale", "python:pillow"]),
        # JP7 reads the staged capture JPEG directly — see the folder_source
        # JP7 mapping for why the JP6 PNG staging path does not apply here.
        GstMapping(arch=ARCH_ARM64_JP7, element_chain=_jpeg_file_chain("/aws_dda/nvidia-csi-capture/latest.jpg", ARCH_ARM64_JP7),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        # arm64_nvidia runs the JetPack 7 image (GStreamer 1.24) and takes
        # the JP7 chain. Like the x86_64 and arm64_cpu hosts it has no CSI
        # capture service; this node is mapped on every architecture.
        GstMapping(arch=ARCH_ARM64_NVIDIA, element_chain=_jpeg_file_chain("/aws_dda/nvidia-csi-capture/latest.jpg", ARCH_ARM64_NVIDIA),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        _dataset_fed_sim_source(),
    ],
    hardware_dependent=True,
)

ICAM_SOURCE = NodeTypeDescriptor(
    type_id="icam_source",
    category=CATEGORY_INPUT,
    display_name="ICAM",
    # Optional inert activation scaffolding port (Requirement 7): edges
    # into it are dropped at compile time; no activation binding exists.
    inputs=[PortDescriptor("activation", PORT_TYPE_EVENT_SIGNAL)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("device", "string", required=True, default="/dev/video0",
                            constraints={"min_length": 1},
                            description="V4L2 device path of the smart (ICAM) "
                                        "camera on the edge device, e.g. /dev/video0.",
                            examples=["/dev/video0", "/dev/video1"]),
    ],
    # V4L2 smart camera captured directly (v4l2src device={device} !
    # videoconvert), the same element the edge uses uniformly on x86 and
    # Jetson (pipeline_builder._add_icam_image_source). The {device}
    # placeholder yields exactly one binding slot. Simulation: fed from
    # the Test_Dataset (Requirement 12.6).
    mappings=_same_on_device_archs(
        element_chain=[
            _element("v4l2src", device="{device}"),
            _element("videoconvert"),
        ],
        plugin_dependencies=["video4linux2", "videoconvertscale"],
    ) + [_dataset_fed_sim_source()],
    hardware_dependent=True,
)

ARAVIS_CAMERA_SOURCE = NodeTypeDescriptor(
    type_id="aravis_camera_source",
    category=CATEGORY_INPUT,
    display_name="Aravis Camera Source",
    # Optional inert activation scaffolding port (Requirement 7): edges
    # into it are dropped at compile time; no activation binding exists.
    inputs=[PortDescriptor("activation", PORT_TYPE_EVENT_SIGNAL)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("camera_id", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Aravis (GenICam) camera identifier "
                                        "as enumerated on the edge device, "
                                        "e.g. Aravis-Fake-GV01 or "
                                        "Basler-12345678.",
                            examples=["Aravis-Fake-GV01", "Basler-12345678"]),
        ParameterDescriptor("gain", "int", required=False, default=4,
                            constraints={"min": 0, "max": 100},
                            description="Sensor gain (0-100) applied through "
                                        "the camera manager. Higher values "
                                        "brighten the image but add noise; "
                                        "e.g. 4.",
                            examples=[4, 10]),
        ParameterDescriptor("exposure", "int", required=False, default=5000000,
                            constraints={"min": 0},
                            description="Sensor exposure time in nanoseconds "
                                        "applied through the camera manager, "
                                        "e.g. 5000000 (5 ms).",
                            examples=[5000000, 16000000]),
    ],
    # Aravis acquisition happens in the LocalServer process through the
    # camera manager (no aravissrc element ships in the DDA images):
    # every physical architecture compiles an appsrc-headed chain the
    # executor feeds a camera-manager-grabbed frame into, the classic
    # Camera-type Frame_Feed model. The appsrc name is compile-time
    # rendered per node ({nodeId} derived by the compiler) so
    # multi-camera documents stay addressable. Simulation: fed from the
    # Test_Dataset like camera_source (Requirement 12.6).
    mappings=_same_on_device_archs(
        element_chain=[
            _element("appsrc", name="appsrc_{nodeId}"),
            _element("videoconvert"),
        ],
        plugin_dependencies=["app", "videoconvertscale"],
    ) + [_dataset_fed_sim_source()],
    hardware_dependent=True,
)

FOLDER_SOURCE = NodeTypeDescriptor(
    type_id="folder_source",
    category=CATEGORY_INPUT,
    display_name="Folder Source",
    # Optional inert activation scaffolding port (Requirement 7): edges
    # into it are dropped at compile time; no activation binding exists.
    inputs=[PortDescriptor("activation", PORT_TYPE_EVENT_SIGNAL)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("location", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Path of the image file (or folder "
                                        "of files) to read on the device, "
                                        "e.g. /aws_dda/images/latest.jpg.",
                            examples=["/aws_dda/images/latest.jpg",
                                      "/aws_dda/captures"]),
        ParameterDescriptor("file_pattern", "string", required=False, default="*.jpg",
                            constraints={"min_length": 1},
                            description="Glob pattern selecting which files "
                                        "in the folder are read, e.g. *.jpg.",
                            examples=["*.jpg", "line1_*.jpg"]),
    ],
    mappings=[
        GstMapping(arch=ARCH_X86_64, element_chain=_jpeg_file_chain("{location}", ARCH_X86_64),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        # x86_64 with the NVIDIA GPU runtime mirrors the plain x86_64 chain.
        GstMapping(arch=ARCH_X86_64_NVIDIA, element_chain=_jpeg_file_chain("{location}", ARCH_X86_64_NVIDIA),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        GstMapping(arch=ARCH_ARM64_CPU, element_chain=_jpeg_file_chain("{location}", ARCH_ARM64_CPU),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        GstMapping(arch=ARCH_ARM64_JP5, element_chain=_jpeg_file_chain("{location}", ARCH_ARM64_JP5),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        # JP6 PNG staging path (see _jp6_png_staged_chain).
        GstMapping(arch=ARCH_ARM64_JP6, element_chain=_jp6_png_staged_chain("{location}"),
                   plugin_dependencies=["coreelements", "png", "videoconvertscale",
                                        "python:pillow"]),
        # JP7 uses the STANDARD jpeg chain, not the JP6 PNG staging path, for
        # two independent reasons: (1) the device-side stager only triggers on
        # JP6 — PipelineBuilder._is_jp6() matches "JP6" in the LocalServer
        # component path, and the JP7 component is arm64JP7 — so no
        # `.dda_decoded.png` is ever produced on JP7 and a png chain would read
        # a file that does not exist; (2) the collision the JP6 path works
        # around is libdlr.so's libjpeg, and DLR is unsupported on JP7 (its
        # r35-era libdlr.so needs L4T driver libs absent on Thor), so plain
        # jpegdec is not at risk there.
        GstMapping(arch=ARCH_ARM64_JP7, element_chain=_jpeg_file_chain("{location}", ARCH_ARM64_JP7),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        # arm64_nvidia takes the JP7 chain for the same two reasons: its
        # component is arm64Nvidia, so the JP6 stager never runs, and its
        # image is the JetPack 7 image.
        GstMapping(arch=ARCH_ARM64_NVIDIA, element_chain=_jpeg_file_chain("{location}", ARCH_ARM64_NVIDIA),
                   plugin_dependencies=["coreelements", "emexifextract", "jpeg",
                                        "videoconvertscale", "videofilter"]),
        # Simulation: fed from the Test_Dataset like camera_source, never
        # from the device file system — the location path and the DDA
        # decode elements (emexifextract) do not exist in the sandbox
        # (Requirement 12.6).
        _dataset_fed_sim_source(),
    ],
    # Reads the device-local file system (a camera adapter drop folder in
    # practice), which is absent in the cloud sandbox: test runs feed it
    # from the Test_Dataset instead, so it is hardware-dependent for
    # simulation purposes (Requirement 12.6).
    hardware_dependent=True,
)

DIGITAL_INPUT = NodeTypeDescriptor(
    type_id="digital_input",
    category=CATEGORY_TRIGGER,
    display_name="Digital Input",
    inputs=[],
    outputs=[PortDescriptor("out", PORT_TYPE_EVENT_SIGNAL)],
    parameters=[
        ParameterDescriptor("pin", "int", required=True, default=None,
                            constraints={"min": 0, "max": 255},
                            description="GPIO input pin number to watch "
                                        "(0-255), e.g. 7.",
                            examples=[7, 18]),
        ParameterDescriptor("trigger_edge", "enum", required=False, default="rising",
                            constraints={"values": ["rising", "falling", "both"]},
                            description="Signal edge that fires the trigger: "
                                        "rising (low to high), falling (high "
                                        "to low), or both.",
                            examples=["rising", "falling"]),
        ParameterDescriptor("poll_interval_ms", "int", required=False, default=100,
                            constraints={"min": 10, "max": 60000},
                            description="How often the pin is sampled, in "
                                        "milliseconds (10-60000), e.g. 100.",
                            examples=[100, 500]),
    ],
    # GPIO poll adapter runs at the executor level, not as a GStreamer
    # element. Simulation: an appsrc event source the test harness feeds
    # from the Test_Dataset instead of polling GPIO (Requirement 12.6).
    mappings=_same_on_device_archs(executor_binding="digital_input") + [
        GstMapping(
            arch=ARCH_SIM,
            element_chain=[_element("appsrc", name="{sim_source_name}")],
            plugin_dependencies=["app"],
        ),
    ],
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Preprocessing node types (Requirement 2.2)
# --------------------------------------------------------------------------

DEWARP = NodeTypeDescriptor(
    type_id="dewarp",
    category=CATEGORY_PREPROCESSING,
    display_name="Dewarp",
    inputs=[PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("mode", "enum", required=False, default="fisheye",
                            constraints={"values": ["fisheye", "barrel", "perspective"]},
                            description="Lens distortion model to correct: "
                                        "fisheye, barrel, or perspective.",
                            examples=["fisheye", "barrel"]),
        ParameterDescriptor("strength", "float", required=False, default=0.5,
                            constraints={"min": 0.0, "max": 1.0},
                            description="Correction strength from 0.0 (none) "
                                        "to 1.0 (maximum), e.g. 0.5.",
                            examples=[0.5, 0.8]),
    ],
    # OpenCV-based dewarp plugin delivered as a packaged dependency
    # (not in the LocalServer-bundled manifest).
    mappings=_same_on_all_archs(
        element_chain=[_element("dewarp", mode="{mode}", strength="{strength}")],
        plugin_dependencies=["dda-dewarp"],
    ),
    hardware_dependent=False,
)

ROTATE = NodeTypeDescriptor(
    type_id="rotate",
    category=CATEGORY_PREPROCESSING,
    display_name="Rotate / Flip",
    inputs=[PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("method", "enum", required=True, default="clockwise",
                            constraints={"values": ["clockwise", "rotate-180",
                                                    "counterclockwise", "horizontal-flip",
                                                    "vertical-flip", "automatic"]},
                            description="Rotation or flip applied to every "
                                        "frame; automatic follows the image "
                                        "orientation metadata.",
                            examples=["clockwise", "rotate-180", "automatic"]),
    ],
    mappings=_same_on_all_archs(
        element_chain=[_element("videoflip", method="{method}")],
        plugin_dependencies=["videofilter"],
    ),
    hardware_dependent=False,
)

CROP = NodeTypeDescriptor(
    type_id="crop",
    category=CATEGORY_PREPROCESSING,
    display_name="Crop",
    inputs=[PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("top", "int", required=False, default=0, constraints={"min": 0},
                            description="Pixels cropped from the top edge, "
                                        "e.g. 100.",
                            examples=[100]),
        ParameterDescriptor("bottom", "int", required=False, default=0, constraints={"min": 0},
                            description="Pixels cropped from the bottom "
                                        "edge, e.g. 100.",
                            examples=[100]),
        ParameterDescriptor("left", "int", required=False, default=0, constraints={"min": 0},
                            description="Pixels cropped from the left edge, "
                                        "e.g. 50.",
                            examples=[50]),
        ParameterDescriptor("right", "int", required=False, default=0, constraints={"min": 0},
                            description="Pixels cropped from the right edge, "
                                        "e.g. 50.",
                            examples=[50]),
    ],
    mappings=_same_on_all_archs(
        element_chain=[_element("videocrop", top="{top}", bottom="{bottom}",
                                left="{left}", right="{right}")],
        plugin_dependencies=["videocrop"],
    ),
    hardware_dependent=False,
)

FORMAT_CONVERT = NodeTypeDescriptor(
    type_id="format_convert",
    category=CATEGORY_PREPROCESSING,
    display_name="Format Convert",
    inputs=[PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("format", "enum", required=True, default="RGB",
                            constraints={"values": ["RGB", "RGBA", "BGR", "GRAY8",
                                                    "NV12", "I420"]},
                            description="Pixel format frames are converted "
                                        "to, e.g. RGB (what most models "
                                        "expect).",
                            examples=["RGB", "GRAY8"]),
    ],
    mappings=_same_on_all_archs(
        element_chain=[
            _element("videoconvert"),
            _element("capsfilter", caps="video/x-raw,format={format}"),
        ],
        plugin_dependencies=["videoconvertscale", "coreelements"],
    ),
    hardware_dependent=False,
)

#: The per-invocation wall-clock limit shared by the two bridged Custom
#: Python node types (``custom_python`` and ``custom_python_preprocess``,
#: whose emlpython element chains are pinned identical by
#: custom-python-frames Requirement 1.4). The default is the executor's
#: built-in limit (``python_bridge.DEFAULT_WALL_CLOCK_LIMIT_SEC``), so a
#: node that does not set it behaves exactly as before.
_WALL_CLOCK_LIMIT_PARAMETER = ParameterDescriptor(
    "wall_clock_limit_s", "int", required=False, default=10,
    constraints={"min": 1, "max": 120},
    description="Seconds one handler invocation may take before the run "
                "fails with a timeout for this node (1-120, default 10). "
                "Raise it when the handler calls a remote service, e.g. a "
                "cloud model, inside the run.",
    examples=[10, 18],
)

#: The emlpython bridge element both bridged Custom Python node types
#: compile to. ``wall-clock-limit-sec`` is read by the executor's
#: Python_Bridge (``bridge_specs``) and dropped with the rest of the
#: element when it is rewritten into the appsink/appsrc pair, so launch
#: strings never carry it.
_EMLPYTHON_ELEMENT = _element(
    "emlpython",
    **{"handler-path": "{python_handler_path}",
       "wall-clock-limit-sec": "{wall_clock_limit_s}"}
)

CUSTOM_PYTHON_PREPROCESS = NodeTypeDescriptor(
    type_id="custom_python_preprocess",
    category=CATEGORY_PREPROCESSING,
    display_name="Custom Python (Frames)",
    inputs=[PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("code", "code", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Python run for every video frame. "
                                        "Define process_frame(frame, "
                                        "metadata) and return the processed "
                                        "frame; frame is a NumPy uint8 array "
                                        "(rows x cols x channels) and "
                                        "cv2/np are pre-imported. Return "
                                        "None to pass the frame through. "
                                        "Helpers: import dda_frames for "
                                        "frame_info(), load_image(path or "
                                        "s3:// URI), to_array(), to_bytes().",
                            examples=["def process_frame(frame, metadata):\n"
                                      "    return cv2.GaussianBlur(frame, (5, 5), 0)"]),
        ParameterDescriptor("requirements", "string", required=False, default="",
                            constraints={},
                            description="Extra pip packages the code needs, "
                                        "one per line in requirements.txt "
                                        "form.",
                            examples=["scikit-image==0.24.0"]),
        # Same wall clock as custom_python: the element chains of the two
        # node types are pinned identical (Requirement 1.4), so the
        # `wall-clock-limit-sec` argument needs a resolving parameter here
        # too. Default = today's limit; existing workflows are unchanged.
        _WALL_CLOCK_LIMIT_PARAMETER,
    ],
    # Same emlpython bridge element as the custom_python post-processing
    # node (Requirement 1.4); the compiler derives {python_handler_path}
    # per node id, so no compiler changes.
    #
    # Like custom_python, NO plugin dependency is declared: the executor's
    # Python_Bridge replaces the `emlpython` element with an appsink/appsrc
    # pair, so there is no `.so` to deliver. See the note on CUSTOM_PYTHON.
    mappings=_same_on_all_archs(element_chain=[_EMLPYTHON_ELEMENT]),
    hardware_dependent=False,
)

# --------------------------------------------------------------------------
# Model inference node type (Requirement 2.3)
# --------------------------------------------------------------------------

MODEL_INFERENCE = NodeTypeDescriptor(
    type_id="model_inference",
    category=CATEGORY_INFERENCE,
    display_name="Model Inference",
    inputs=[PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES)],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        # Populated from the portal model registry for the selected
        # Use_Case (Requirement 2.6).
        ParameterDescriptor("modelName", "model_ref", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Model to run on each frame, chosen "
                                        "from the models registered for the "
                                        "selected use case.",
                            examples=["widget-anomaly-v3"]),
        # Executor-read detection ordering
        # (detection-guided-bedrock-inspection Requirement 1.4). The
        # parameter deliberately appears in no element chain: the node
        # compiles to GStreamer elements with no executor binding, so
        # the compiled document never carries it — the LocalServer
        # executor reads it from the registration artifact's
        # workflow.json instead.
        ParameterDescriptor("detection_sort_order", "enum", required=False,
                            default="left_to_right",
                            constraints={"values": ["left_to_right",
                                                    "right_to_left",
                                                    "top_to_bottom",
                                                    "bottom_to_top",
                                                    "confidence_desc"]},
                            description="Deterministic ordering of the "
                                        "object-detection results merged "
                                        "into the run metadata as "
                                        "'detections', computed on bounding "
                                        "box centers: left_to_right "
                                        "(default), right_to_left, "
                                        "top_to_bottom, bottom_to_top, or "
                                        "confidence_desc; ties break on the "
                                        "orthogonal axis ascending "
                                        "(confidence ties by "
                                        "left_to_right). Downstream "
                                        "bedrock_inference nodes select a "
                                        "detection by its position "
                                        "(crop_detection_index) in this "
                                        "order. Read by the device "
                                        "executor from the registered "
                                        "workflow definition — never "
                                        "compiled into the pipeline.",
                            examples=["left_to_right", "confidence_desc"]),
    ],
    # Mirrors pipeline_builder._add_inference_plugins: preceding RGB
    # capsfilter, then emltriton with the Triton repo/server paths
    # LocalServer uses (Requirement 6.2). Device architectures only:
    # the proprietary emltriton plugin does not exist in the cloud test
    # sandbox and registered models are device-compiled, so simulation
    # stubs the node with a pass-through chain (the RGB capsfilter plus
    # an identity element named ``sim_inference_<nodeId>`` the test
    # harness recognizes) that keeps the stream flowing while the
    # configured simulated inference outcome is injected as the node's
    # metadata (Requirement 12.6).
    mappings=_same_on_device_archs(
        element_chain=[
            _element("capsfilter", caps="video/x-raw,format=RGB"),
            _element("emltriton",
                     **{"model-repo": "{triton_model_repo}",
                        "server-path": "{triton_server_path}",
                        "model": "{modelName}"}),
        ],
        plugin_dependencies=["coreelements", "emltriton"],
    ) + [
        GstMapping(
            arch=ARCH_SIM,
            element_chain=[
                _element("capsfilter", caps="video/x-raw,format=RGB"),
                _element("identity", name="{sim_inference_name}"),
            ],
            plugin_dependencies=["coreelements"],
        ),
    ],
    # The model executes only on a device (Jetson-compiled artifacts,
    # proprietary Triton plugin): simulation compiles the sim stub above.
    hardware_dependent=True,
)

#: Default comparison prompt for the Bedrock Inference node. Carries the
#: comparison semantics only: in anomaly mode the executor auto-appends
#: the canonical JSON-format instruction ({is_anomalous, confidence}),
#: so the prompt itself no longer needs to spell out the answer shape.
BEDROCK_DEFAULT_PROMPT = (
    "Compare the input image to the reference image; is_anomalous is "
    "true when the input meaningfully differs from the reference."
)

#: Shape of a Bedrock ``model`` value (bedrock-inspection-chain): any Converse
#: model id, inference profile id or ARN — letters, digits and ``._:/-``
#: only, so whitespace and quotes are rejected at validation while a model
#: the catalog has never heard of needs no catalog release. An unknown id
#: surfaces as a recorded Bedrock error at run time.
BEDROCK_MODEL_ID_REGEX = r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$"

BEDROCK_INFERENCE = NodeTypeDescriptor(
    type_id="bedrock_inference",
    category=CATEGORY_INFERENCE,
    display_name="Bedrock Inference",
    # Two VideoFrames inputs: the frame under inspection and a reference
    # image the model compares it against per the configured prompt.
    inputs=[
        PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES),
        PortDescriptor("reference", PORT_TYPE_VIDEO_FRAMES),
    ],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        # Free-form model id (bedrock-inspection-chain): formerly an enum of
        # four ids, now any Converse model id, inference profile id or
        # ARN matching BEDROCK_MODEL_ID_REGEX; the former enum members
        # stay as examples. Default unchanged.
        ParameterDescriptor("model", "string", required=False,
                            default="us.amazon.nova-lite-v1:0",
                            constraints={"regex": BEDROCK_MODEL_ID_REGEX},
                            description="Bedrock model invoked with the "
                                        "prompt and, unless send_images is "
                                        "unchecked, the input frame and the "
                                        "reference image: any Converse "
                                        "model id, inference profile id or "
                                        "ARN, e.g. "
                                        "us.amazon.nova-lite-v1:0. A "
                                        "text-only model such as "
                                        "us.amazon.ergo-1.0 needs "
                                        "send_images unchecked.",
                            examples=["us.amazon.nova-pro-v1:0",
                                      "us.amazon.nova-lite-v1:0",
                                      "qwen.qwen3-vl-235b-a22b",
                                      "moonshotai.kimi-k2.5",
                                      "us.anthropic.claude-opus-5-5",
                                      "us.amazon.ergo-1.0"]),
        ParameterDescriptor("prompt", "string", required=True,
                            default=BEDROCK_DEFAULT_PROMPT,
                            constraints={"min_length": 1},
                            description="Instruction sent to the model with "
                                        "both images. In anomaly mode the "
                                        "executor automatically appends the "
                                        "JSON-format instruction "
                                        '({"is_anomalous": true|false, '
                                        '"confidence": 0..1}) and those '
                                        "fields become the inference "
                                        "metadata (is_anomalous, "
                                        "confidence) driving downstream "
                                        "filters, conditionals, and "
                                        "outputs; in freeform mode the "
                                        "prompt is sent as-is.",
                            examples=[BEDROCK_DEFAULT_PROMPT],
                            multiline=True),
        # Response mode toggle: checked (default) keeps today's anomaly
        # JSON verdict contract — the executor appends the canonical
        # JSON instruction to the prompt and merges the parsed
        # {is_anomalous, confidence} into the run metadata. Unchecked
        # switches the node to freeform: the prompt is sent unchanged
        # and the raw model text is recorded as bedrock_text plus
        # bedrock.{nodeId}.text with no JSON parsing.
        ParameterDescriptor("anomaly_mode", "bool", required=False,
                            default=True,
                            constraints={},
                            description="Checked: anomaly mode — the "
                                        "executor auto-appends the JSON "
                                        "instruction and the model's "
                                        "verdict (is_anomalous, "
                                        "confidence) drives downstream "
                                        "filters, conditionals, and "
                                        "outputs. Unchecked: freeform mode "
                                        "— the prompt is sent as-is and "
                                        "the raw model text is recorded in "
                                        "the run metadata as bedrock_text "
                                        "(and bedrock.{nodeId}.text), with "
                                        "no JSON parsing.",
                            examples=[True, False]),
        ParameterDescriptor("region", "string", required=False,
                            default="us-east-1",
                            constraints={"min_length": 1},
                            description="AWS region of the Bedrock runtime "
                                        "endpoint the device calls, e.g. "
                                        "us-east-1.",
                            examples=["us-east-1", "us-west-2"]),
        ParameterDescriptor("max_tokens", "int", required=False, default=256,
                            constraints={"min": 1, "max": 4096},
                            description="Maximum tokens the model may "
                                        "generate for its JSON answer, "
                                        "e.g. 256.",
                            examples=[256, 512]),
        ParameterDescriptor("system_prompt", "string", required=False,
                            default="",
                            description="Optional system-role instructions "
                                        "sent as the Bedrock Converse API "
                                        "'system' parameter. Empty sends no "
                                        "system parameter (identical to "
                                        "previous behavior).",
                            examples=["You are a meticulous visual quality "
                                      "inspector.\nAnswer concisely."],
                            multiline=True),
        # Detection-guided inspection parameters
        # (detection-guided-bedrock-inspection Requirements 2.1, 2.3,
        # 3.1, 3.4). Carried on the compiled binding through the
        # existing untouched-parameter-copy mechanism; the LocalServer
        # executor interprets them at Bedrock-invocation time.
        ParameterDescriptor("crop_detection_index", "int", required=False,
                            default=None,
                            constraints={"min": 0},
                            description="Optional 0-based index into the "
                                        "run's detection list: the "
                                        "captured input frame is cropped "
                                        "to that detection's bounding box "
                                        "— detections ordered per the "
                                        "model_inference node's "
                                        "detection_sort_order — and the "
                                        "crop is sent as the input image. "
                                        "When the run has that many "
                                        "detections or fewer, the node "
                                        "records an error outcome (gating "
                                        "its downstream outputs) without "
                                        "failing the run. Empty keeps "
                                        "today's whole-frame behavior.",
                            examples=[0, 1, 2]),
        ParameterDescriptor("crop_margin_percent", "int", required=False,
                            default=0,
                            constraints={"min": 0, "max": 100},
                            description="Margin added on every side of the "
                                        "detection crop, as a percentage "
                                        "(0-100) of the bounding box's own "
                                        "width/height, clamped to the "
                                        "frame bounds; e.g. 10. Only used "
                                        "together with "
                                        "crop_detection_index.",
                            examples=[0, 10]),
        ParameterDescriptor("reference_payload_path", "string", required=False,
                            default="",
                            constraints={},
                            description="Optional reference files sent "
                                        "after the input image, one per "
                                        "line. A URI (file:///…, s3://…, "
                                        "https://…) names one fixed file, "
                                        "loaded on every run: a file:// "
                                        "URI needs an allowed_uri_prefixes "
                                        "entry naming its directory, and "
                                        "an s3:// or http(s):// URI must "
                                        "match an entry when that list is "
                                        "set. Any other line is a dotted "
                                        "path resolved against the "
                                        "trigger payload's parsed JSON — "
                                        "dict keys and integer list "
                                        "indices, e.g. refs.0.image — "
                                        "whose value is an s3:// URI, an "
                                        "http(s):// URL, a file:// path to "
                                        "an image already on the device, "
                                        "or base64-encoded image data "
                                        "(bare or a data: URL). A single "
                                        "image is sent labelled \"Reference "
                                        "image\"; in inspection format "
                                        "nothing else is added, so the "
                                        "prompt must say what it shows, "
                                        "for example a legend of part "
                                        "shapes. A fixed image is sent as "
                                        "an upright JPEG, with "
                                        "transparency flattened onto "
                                        "white. Several lines form a "
                                        "list, sent in order and labelled "
                                        "\"Reference 1\", \"Reference 2\" "
                                        "and so on; the prompt refers to "
                                        "the files by those labels. A "
                                        "fixed URI ending in .pdf, .txt, "
                                        ".md, .csv, .html, .doc, .docx, "
                                        ".xls or .xlsx is sent as a "
                                        "document; everything else is an "
                                        "image. Lists and documents need "
                                        "answer_format inspection; the "
                                        "limits are 5 documents of 4.5 MB "
                                        "each and 19 images besides the "
                                        "input. A file uploaded in the "
                                        "workflow editor appears as a "
                                        "line upload://<sha256>.<ext>: it "
                                        "is stored with the workflow, "
                                        "shipped inside the workflow "
                                        "component, verified by its "
                                        "checksum on the device, and "
                                        "needs no allowed_uri_prefixes "
                                        "entry. It needs a LocalServer "
                                        "built from the release in the "
                                        "Portal CHANGELOG entry "
                                        "\"Workflow tuning for "
                                        "inspection-format Bedrock nodes, "
                                        "reference files and live tuning "
                                        "configuration\", or a later one; "
                                        "an older one sends the request "
                                        "without it, or records an error "
                                        "on the legacy path. Mutually "
                                        "exclusive with a connected "
                                        "reference frame port; if any "
                                        "file cannot be resolved, fetched "
                                        "or decoded, the node records an "
                                        "error outcome (never a "
                                        "single-image fallback). Empty "
                                        "keeps today's reference-port "
                                        "behavior.",
                            examples=["refs.0.image", "reference.image_url",
                                      "file:///aws_dda/reference-images/legend.jpg",
                                      "file:///aws_dda/reference/legend.jpg\n"
                                      "file:///aws_dda/reference/assembly.pdf"],
                            multiline=True),
        ParameterDescriptor("allowed_uri_prefixes", "string", required=False,
                            default="",
                            constraints={},
                            description="Optional newline-separated list of "
                                        "URI prefixes that "
                                        "reference_payload_path fetches "
                                        "may target, e.g. "
                                        "s3://plant-images/; empty permits "
                                        "any source. The restriction "
                                        "applies only to URI fetches "
                                        "(s3://, http(s):// and file://) "
                                        "— base64-encoded payload data "
                                        "needs no gate. A file:// "
                                        "reference is the exception to "
                                        "'empty permits any source': "
                                        "reading images off the device "
                                        "requires an explicit file:// "
                                        "entry here, and paths are "
                                        "resolved before the check so "
                                        "they cannot escape it. Leaving "
                                        "the list empty lets a trigger "
                                        "payload point the fetch at any "
                                        "remote source, so setting "
                                        "prefixes for the sources you "
                                        "use is recommended. It applies "
                                        "to both forms of "
                                        "reference_payload_path and to "
                                        "every typed line of it. A "
                                        "file:// entry names a directory. "
                                        "Files uploaded in the workflow "
                                        "editor need no entry.",
                            examples=["s3://plant-images/\nhttps://mes.local/",
                                      "file:///aws_dda/reference-images/"],
                            multiline=True),
        # Appended (additive — bedrock-inspection-chain inspection mode): every
        # pre-existing parameter keeps its position and content, and
        # every default below reproduces today's single legacy Converse
        # call byte for byte. The compiler copies them onto the executor
        # binding; the LocalServer executor interprets them.
        ParameterDescriptor("answer_format", "enum", required=False,
                            default="legacy",
                            constraints={"values": ["legacy", "inspection"]},
                            description="legacy: the answer is governed by "
                                        "anomaly_mode exactly as before. "
                                        "inspection: the model must answer "
                                        "with one structured verdict object "
                                        "(verdict pass|fail, confidence, "
                                        "reason, objects[] with name, qc "
                                        "OK|NOK, reason and bounding_box); "
                                        "the executor appends that "
                                        "instruction instead of the anomaly "
                                        "one, ignores anomaly_mode and "
                                        "exposes the parsed answer as "
                                        "bedrock.{nodeId}.* metadata. "
                                        "Reference files, if configured, "
                                        "are attached after the input "
                                        "image, labelled as "
                                        "reference_payload_path "
                                        "describes, with no comparison "
                                        "instruction: the prompt says how "
                                        "to use them.",
                            examples=["legacy", "inspection"]),
        ParameterDescriptor("render_prompt", "bool", required=False,
                            default=False,
                            constraints={},
                            description="Render prompt and system_prompt "
                                        "per run before the call: "
                                        "{identifier} / {dotted.path} "
                                        "placeholders resolve against the "
                                        "run metadata (trigger.*, "
                                        "image.width, image.height), "
                                        "{json:<dotted.path>} inserts the "
                                        "compact JSON of a payload value, "
                                        "doubled braces are literal; an "
                                        "unresolved placeholder fails the "
                                        "node before any Bedrock call. "
                                        "Unchecked sends the texts as-is.",
                            examples=[True, False]),
        ParameterDescriptor("expected_count_path", "string", required=False,
                            default="",
                            constraints={},
                            description="Optional dotted run-metadata path "
                                        "resolved before the call to the "
                                        "minimum number of objects a pass "
                                        "answer must carry: a list counts "
                                        "its length, an integer counts "
                                        "itself, the result must be at "
                                        "least 1; anything else is an "
                                        "error outcome with no Bedrock "
                                        "call. Empty sets no minimum.",
                            examples=["trigger.payload_json.body.order.items"]),
        ParameterDescriptor("attempts", "int", required=False, default=1,
                            constraints={"min": 1, "max": 3},
                            description="Maximum Converse attempts per run "
                                        "(1-3); a transport failure or a "
                                        "malformed answer counts as one "
                                        "attempt. 1 is today's single call.",
                            examples=[1, 2]),
        ParameterDescriptor("attempt_timeout_s", "int", required=False,
                            default=30,
                            constraints={"min": 1, "max": 120},
                            description="Read timeout of one attempt in "
                                        "seconds (1-120), e.g. 6; 30 is "
                                        "today's client timeout.",
                            examples=[30, 6]),
        ParameterDescriptor("budget_s", "int", required=False, default=0,
                            constraints={"min": 0, "max": 120},
                            description="Wall-clock budget for all attempts "
                                        "in seconds (0-120): a further "
                                        "attempt starts only while at least "
                                        "attempt_timeout_s of the budget "
                                        "remains. 0 sets no budget.",
                            examples=[0, 11]),
        ParameterDescriptor("box_scale", "enum", required=False,
                            default="auto",
                            constraints={"values": ["auto", "pixels",
                                                    "normalized_1000"]},
                            description="Coordinate convention of the "
                                        "objects[].bounding_box values in "
                                        "an inspection answer: pixels of "
                                        "the image sent, normalized_1000 "
                                        "(the 0-1000 grid Amazon Nova "
                                        "answers on), or auto = "
                                        "normalized_1000 for amazon.nova "
                                        "models and pixels otherwise.",
                            examples=["auto", "pixels", "normalized_1000"]),
        ParameterDescriptor("on_error", "enum", required=False,
                            default="fail_run",
                            constraints={"values": ["fail_run", "record"]},
                            description="fail_run: a Bedrock failure fails "
                                        "the run and nothing downstream "
                                        "publishes (today). record: the "
                                        "failure is recorded as "
                                        "bedrock.{nodeId}.outcome = error "
                                        "and the node's downstream outputs "
                                        "still run.",
                            examples=["fail_run", "record"]),
        ParameterDescriptor("error_verdict", "enum", required=False,
                            default="error",
                            constraints={"values": ["error", "fail"]},
                            description="What a recorded error exposes: "
                                        "error leaves verdict unset and "
                                        "sets bedrock.{nodeId}.error; fail "
                                        "exposes verdict fail with "
                                        "confidence 0 and the failure text "
                                        "as reason.",
                            examples=["error", "fail"]),
        ParameterDescriptor("enabled", "bool", required=False, default=True,
                            constraints={},
                            description="Unchecked: no Bedrock call is made "
                                        "and the node records the error "
                                        "outcome 'bedrock check disabled by "
                                        "configuration' (an off switch for "
                                        "configuration overrides).",
                            examples=[True, False]),
        ParameterDescriptor("max_image_dimension", "int", required=False,
                            default=0,
                            constraints={"min": 0, "max": 8000},
                            description="Downscale the input image, and in "
                                        "inspection format the reference "
                                        "image, so their longer edge is "
                                        "at most this many pixels before "
                                        "sending and drawing (0-8000), "
                                        "e.g. 1280; images are never "
                                        "upscaled. 0 sends the frame "
                                        "unmodified.",
                            examples=[0, 1280]),
        ParameterDescriptor("annotate", "bool", required=False, default=False,
                            constraints={},
                            description="Draw the verdict banner and the "
                                        "per-object boxes on the whole "
                                        "input image and expose the file as "
                                        "bedrock.{nodeId}.annotated_image_"
                                        "path (implied by answer_format "
                                        "inspection).",
                            examples=[True, False]),
        # Appended (additive — bedrock-additional-model-request-fields):
        # model-specific Converse request fields. Empty (the default)
        # sends no additionalModelRequestFields, so every existing node
        # makes today's request byte for byte. The fields are opt-in per
        # node because they are model-specific: Amazon Nova refuses the
        # Claude 'thinking' object with a ValidationException.
        ParameterDescriptor("additional_model_request_fields", "string",
                            required=False, default="",
                            constraints={},
                            description="Optional JSON object sent as the "
                                        "Converse API "
                                        "additionalModelRequestFields, for "
                                        "request fields only some models "
                                        "accept, e.g. "
                                        '{"thinking": {"type": "disabled"}} '
                                        "to turn off extended thinking on a "
                                        "Claude model that thinks by "
                                        "default. A model that does not "
                                        "accept a field refuses the call "
                                        "with a ValidationException, so set "
                                        "only fields the selected model "
                                        "supports. Empty sends none.",
                            examples=['{"thinking": {"type": "disabled"}}',
                                      '{"inferenceConfig": {"topK": 20}}'],
                            multiline=True),
        # Appended (additive — bedrock-text-only-requests): unchecked, the
        # request carries the prompt only, for a model that accepts no
        # image (Amazon Ergo-1.0). Checked, the default, keeps today's
        # request, frame and reference included, byte for byte.
        ParameterDescriptor("send_images", "bool", required=False,
                            default=True,
                            constraints={},
                            description="Checked: the input frame, and the "
                                        "reference image or files when "
                                        "configured, are sent with the "
                                        "prompt. Unchecked: text only — "
                                        "the prompt and system_prompt are "
                                        "sent with no image, for a model "
                                        "that accepts no image input, "
                                        "e.g. us.amazon.ergo-1.0; the "
                                        "captured frame is not read. "
                                        "Cannot be combined with "
                                        "answer_format inspection, "
                                        "crop_detection_index, a "
                                        "connected reference port, "
                                        "reference_payload_path or "
                                        "annotate. Needs a LocalServer "
                                        "built from the release in the "
                                        "Portal CHANGELOG entry "
                                        "\"Text-only Bedrock Inference "
                                        "requests\", or a later one; an "
                                        "older one still sends the frame, "
                                        "which a text-only model refuses.",
                            examples=[True, False]),
    ],
    # Executor-level on every physical device architecture: the node has
    # no GStreamer element of its own. The compiler terminates each
    # VideoFrames input branch in a synthetic frame-capture sink chain
    # (videoconvert ! jpegenc ! multifilesink location={work_dir}/...)
    # and emits a "bedrock_inference" executor binding carrying the
    # parameters plus the per-port capture file paths; after a successful
    # pipeline run the LocalServer executor reads the two captured
    # frames, calls the Bedrock runtime (network + AWS credentials
    # required on the device), and merges the parsed {is_anomalous,
    # confidence} into the run's inference metadata. Because frames stop
    # at the capture sinks, the node's InferenceMeta output must feed
    # only executor-level consumers (filters, conditionals, hardware
    # outputs) on device architectures.
    #
    # Simulation: the cloud sandbox VPC has no internet, so the node is
    # stubbed exactly like model_inference — a pass-through chain (RGB
    # capsfilter + identity named ``sim_inference_<nodeId>``) the test
    # harness recognizes; the configured simulated inference outcome is
    # injected as the node's metadata and the model is never invoked
    # (Requirement 12.6).
    mappings=_same_on_device_archs(
        executor_binding="bedrock_inference",
        plugin_dependencies=["videoconvertscale", "jpeg", "multifile",
                             "python:boto3"],
    ) + [
        GstMapping(
            arch=ARCH_SIM,
            element_chain=[
                _element("capsfilter", caps="video/x-raw,format=RGB"),
                _element("identity", name="{sim_inference_name}"),
            ],
            plugin_dependencies=["coreelements"],
        ),
    ],
    # Needs device-side network access and AWS credentials; simulation
    # compiles the sim stub above (Requirement 12.6).
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# LLM inference node type (vllm-triton-inference Requirements 6.1, 6.3,
# 6.4, 6.8, 6.9, 6.10)
# --------------------------------------------------------------------------

#: Architectures capable of vLLM execution. JetPack 6 and JetPack 7
#: always (JP7 via the from-source vLLM build — jp7-vllm-enablement
#: Requirement 4.1), and ``arm64_nvidia`` always (the JetPack 7 image,
#: its vLLM built for the GPUs that target supports: arm64-nvidia-support
#: Requirement 9.4); JetPack 5 only while ``JP5_VLLM_ENABLED`` is
#: flipped on (see models.py). The other architectures (``x86_64``,
#: ``x86_64_nvidia``, ``arm64_cpu``) never appear here, so
#: ``llm_inference`` has no mapping for them and the compiler's
#: existing unmapped-architecture error (node + arch, no document)
#: implements Requirement 6.8 with no new compiler code path.
VLLM_ARCHITECTURES = (ARCH_ARM64_JP6, ARCH_ARM64_JP7, ARCH_ARM64_NVIDIA) + \
    ((ARCH_ARM64_JP5,) if JP5_VLLM_ENABLED else ())

LLM_INFERENCE = NodeTypeDescriptor(
    type_id="llm_inference",
    category=CATEGORY_INFERENCE,
    display_name="VLM/LLM Inference",
    # As a vision-language node it takes video frames as input (a
    # video-frame source connects directly into it) and emits the
    # generated text as inference metadata for downstream consumers
    # (Requirements 6.3, 6.4). Like bedrock_inference it carries a
    # second, optional VideoFrames input: a reference image the model
    # compares the inspected frame against per the configured prompt
    # (vlm-anomaly-reference-parity Requirement 2.1).
    inputs=[
        PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES),
        PortDescriptor("reference", PORT_TYPE_VIDEO_FRAMES),
    ],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        # Populated from the Use_Case's registered vLLM_Model_Records
        # (Requirement 6.2 shape; the validator's model-reference pass
        # requires a ``vllm``-typed record — Requirement 6.12).
        ParameterDescriptor("modelName", "model_ref", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Registered vLLM model to invoke, "
                                        "chosen from the vLLM models "
                                        "registered for the selected use "
                                        "case.",
                            examples=["opt-125m"]),
        ParameterDescriptor("prompt_template", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Prompt sent to the model. {field} "
                                        "placeholders are replaced with values "
                                        "from the upstream inference metadata "
                                        "at execution time. In anomaly mode "
                                        "the executor automatically appends "
                                        "the JSON-format instruction "
                                        '({"is_anomalous": true|false, '
                                        '"confidence": 0..1}) and the parsed '
                                        "verdict becomes the inference "
                                        "metadata; in freeform mode the "
                                        "rendered prompt is sent as-is. "
                                        "When the reference input port is "
                                        "connected the captured reference "
                                        "image is sent with the prompt so "
                                        "the model can compare the "
                                        "inspected frame against it.",
                            examples=["Summarize this inspection result: "
                                      "anomalous={is_anomalous}, "
                                      "confidence={confidence}",
                                      BEDROCK_DEFAULT_PROMPT],
                            multiline=True),
        # Response mode toggle, mirroring bedrock_inference's. UNLIKE
        # Bedrock (default True) this defaults FALSE — matching the
        # already-shipped executor default (absent => freeform), so
        # existing packaged llm workflows keep today's freeform behavior
        # without repackage (vlm-anomaly-reference-parity Requirement
        # 1.1). Checked: the executor appends the canonical JSON
        # instruction to the rendered prompt and merges the parsed
        # {is_anomalous, confidence} verdict into the run metadata; an
        # unparseable answer is recorded as the node's error without
        # failing the run. Unchecked: the rendered prompt is sent as-is
        # and the raw text is recorded at llm.{nodeId}.generated_text.
        ParameterDescriptor("anomaly_mode", "bool", required=False,
                            default=False,
                            constraints={},
                            description="Checked: anomaly mode — the "
                                        "executor auto-appends the JSON "
                                        "instruction and the model's "
                                        "verdict (is_anomalous, "
                                        "confidence) drives downstream "
                                        "filters, conditionals, and "
                                        "outputs; an unparseable answer "
                                        "is recorded as the node's error "
                                        "without failing the run. "
                                        "Unchecked (default): freeform "
                                        "mode — the prompt is sent as-is "
                                        "and the raw model text is "
                                        "recorded in the run metadata at "
                                        "llm.{nodeId}.generated_text, "
                                        "with no JSON parsing.",
                            examples=[True, False]),
        ParameterDescriptor("max_tokens", "int", required=False, default=256,
                            constraints={"min": 1},
                            description="Maximum tokens the model may "
                                        "generate for its answer, e.g. 256. "
                                        "The default of 256 bounds the "
                                        "decode phase, so it caps worst-case "
                                        "generation latency; longer answers "
                                        "are truncated at the budget. "
                                        "Decode time grows with the number "
                                        "of generated tokens, so short "
                                        "verdict-style answers (e.g. anomaly "
                                        "mode's JSON verdict) need only "
                                        "20-30 tokens and finish much "
                                        "faster than the 256-token default "
                                        "allows.",
                            examples=[256, 512]),
        ParameterDescriptor("temperature", "float", required=False, default=0.7,
                            constraints={"min": 0.0, "max": 2.0},
                            description="Sampling temperature between 0.0 "
                                        "(deterministic) and 2.0 (most "
                                        "random), e.g. 0.7.",
                            examples=[0.7, 0.2]),
        ParameterDescriptor("top_p", "float", required=False, default=1.0,
                            constraints={"min_exclusive": 0.0, "max": 1.0},
                            description="Nucleus-sampling probability mass, "
                                        "greater than 0.0 and at most 1.0, "
                                        "e.g. 1.0.",
                            examples=[1.0, 0.9]),
        ParameterDescriptor("system_prompt", "string", required=False,
                            default="",
                            description="Optional system-role instructions "
                                        "sent ahead of the prompt. UNLIKE "
                                        "prompt_template, the value is sent "
                                        "verbatim with no {placeholder} "
                                        "rendering. Empty sends no system "
                                        "prompt (identical to previous "
                                        "behavior).",
                            examples=["You are a meticulous visual quality "
                                      "inspector.\nAnswer concisely."],
                            multiline=True),
        # Appended (additive — vllm-workflow-latency-optimization
        # Requirements 3.8, 5.3): optional image-downscaling lever. The
        # compiler copies node parameters into the executor binding's
        # ``parameters`` untouched; the LocalServer LLM binding resolves
        # the value and downscales captured frames before the generate
        # request. Absent/empty means unconfigured — the executor skips
        # the downscaling code path entirely and sends frames unmodified.
        ParameterDescriptor("max_image_dimension", "int", required=False,
                            default=None,
                            constraints={"min": 1},
                            description="Optional maximum pixel dimension "
                                        "for the longer edge of captured "
                                        "frames sent to the model. Larger "
                                        "frames are downscaled (aspect "
                                        "preserved) before inference to cut "
                                        "image-token prefill cost; smaller "
                                        "frames are never upscaled. Empty "
                                        "sends frames unmodified.",
                            examples=[1024, 640]),
    ],
    # Executor-level realization (no GStreamer element): the compiler
    # emits an ``llm_inference`` executor binding carrying the bound
    # model name, prompt template, and generation parameters; the
    # LocalServer workflow engine renders the prompt from upstream
    # metadata and calls the device Text_Generation_API. Like
    # bedrock_inference, each VideoFrames input branch gains a synthetic
    # frame-capture sink chain (videoconvert ! jpegenc ! multifilesink
    # location={work_dir}/...) and the binding carries the per-port
    # capture file paths (``capturePaths``: ``in`` plus ``reference``,
    # ``None`` when a port is unfed) so the executor can attach the
    # captured frame(s) to the generate request — UNLIKE
    # bedrock_inference the node stays NON-opaque: frames keep flowing
    # through to downstream pipeline elements. Mappings exist
    # only for vLLM-capable architectures plus the simulation stub —
    # ``sim_llm_inference`` injects the configured simulated inference
    # outcome and never invokes any model (Requirement 6.9).
    mappings=[
        GstMapping(arch=arch, executor_binding="llm_inference")
        for arch in VLLM_ARCHITECTURES
    ] + [
        GstMapping(arch=ARCH_SIM, executor_binding="sim_llm_inference"),
    ],
    # Text generation runs only on a vLLM-capable device: simulation
    # compiles the sim stub above (Requirement 12.6).
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Post-processing node types (Requirement 2.4)
# --------------------------------------------------------------------------

CUSTOM_PYTHON = NodeTypeDescriptor(
    type_id="custom_python",
    category=CATEGORY_POST_PROCESSING,
    display_name="Custom Python",
    # Default port typing; overridden per node instance via the declared
    # input/output port type parameters (Requirement 2.7).
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        ParameterDescriptor("code", "code", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Python run for every item passing "
                                        "through the node. Define "
                                        "process_frame(frame, metadata) to "
                                        "work with video frames as NumPy "
                                        "arrays (cv2/np pre-imported; import "
                                        "dda_frames for helpers), or "
                                        "handle(frame_bytes, metadata) -> "
                                        "(frame_bytes, metadata) to work "
                                        "with raw bytes.",
                            examples=["def process_frame(frame, metadata):\n"
                                      "    return frame",
                                      "def handle(frame_bytes, metadata):\n"
                                      "    return frame_bytes, metadata"]),
        ParameterDescriptor("requirements", "string", required=False, default="",
                            constraints={},
                            description="Extra pip packages the code needs, "
                                        "one per line in requirements.txt "
                                        "form, e.g. numpy==1.24.0.",
                            examples=["numpy==1.24.0",
                                      "numpy==1.24.0\nopencv-python-headless==4.8.0.74"]),
        ParameterDescriptor("input_port_type", "enum", required=True,
                            default=PORT_TYPE_INFERENCE_META,
                            constraints={"values": [PORT_TYPE_VIDEO_FRAMES,
                                                    PORT_TYPE_INFERENCE_META,
                                                    PORT_TYPE_EVENT_SIGNAL]},
                            description="Type of data this node accepts on "
                                        "its input port: VideoFrames, "
                                        "InferenceMeta, or EventSignal.",
                            examples=[PORT_TYPE_INFERENCE_META]),
        ParameterDescriptor("output_port_type", "enum", required=True,
                            default=PORT_TYPE_INFERENCE_META,
                            constraints={"values": [PORT_TYPE_VIDEO_FRAMES,
                                                    PORT_TYPE_INFERENCE_META,
                                                    PORT_TYPE_EVENT_SIGNAL]},
                            description="Type of data this node emits on its "
                                        "output port: VideoFrames, "
                                        "InferenceMeta, or EventSignal.",
                            examples=[PORT_TYPE_INFERENCE_META]),
        # Per-invocation wall clock of the handler subprocess (additive).
        # The default equals the executor's built-in limit
        # (python_bridge.DEFAULT_WALL_CLOCK_LIMIT_SEC), so every existing
        # workflow keeps today's behaviour; a handler that calls a remote
        # service (a cloud model, an upload) can widen it per node.
        # Carried on the emlpython element as `wall-clock-limit-sec`,
        # which the executor's Python_Bridge reads before it rewrites the
        # element away (launch strings are unchanged).
        _WALL_CLOCK_LIMIT_PARAMETER,
    ],
    # emlpython bridge element invoking user code (appsink/appsrc pair
    # managed by the executor).
    #
    # NO plugin dependency is declared, deliberately. There is no compiled
    # GStreamer plugin behind the `emlpython` factory: the executor's
    # Python_Bridge (`src/backend/workflow_engine/python_bridge.py`)
    # rewrites every `emlpython` element into an
    # `appsink name=py_in_{nodeId}` / `appsrc name=py_out_{nodeId}` pair
    # before the launch string reaches Gst.parse_launch, so the factory is
    # never instantiated on device. Declaring `dda-emlpython` here made the
    # Component_Packager resolve it against the curated plugin library
    # (`workflow-plugins/{arch}/dda-emlpython.so`), which has never existed
    # for any architecture — every workflow containing a Custom Python node
    # failed packaging with "Plugin artifact 'dda-emlpython' ... was not
    # found in the plugin library". Do NOT re-add it.
    mappings=_same_on_all_archs(element_chain=[_EMLPYTHON_ELEMENT]),
    hardware_dependent=False,
)

INFERENCE_FILTER = NodeTypeDescriptor(
    type_id="inference_filter",
    category=CATEGORY_POST_PROCESSING,
    display_name="Inference Filter",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        # Rule expression over inference metadata, e.g.
        # "is_anomalous == true && confidence >= 0.8".
        ParameterDescriptor("condition", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Inference results continue "
                                        "downstream only while this "
                                        "condition holds. " +
                                        CONDITION_LANGUAGE_DESCRIPTION,
                            examples=list(CONDITION_EXAMPLES)),
    ],
    # Executor-evaluated condition over inference metadata.
    mappings=_same_on_all_archs(executor_binding="inference_filter"),
    hardware_dependent=False,
)

CONDITIONAL = NodeTypeDescriptor(
    type_id="conditional",
    category=CATEGORY_POST_PROCESSING,
    display_name="Conditional",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    # Two-path routing over the same condition grammar as
    # inference_filter: the "true" output receives the inference
    # metadata when the condition holds, the "false" output when it does
    # not — e.g. a green andon light on normal results and a red one on
    # anomalies.
    outputs=[
        PortDescriptor("true", PORT_TYPE_INFERENCE_META),
        PortDescriptor("false", PORT_TYPE_INFERENCE_META),
    ],
    parameters=[
        # Rule expression over inference metadata (same grammar as
        # inference_filter), e.g. "is_anomalous == true".
        ParameterDescriptor("condition", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Routes each inference result to "
                                        "one of the two outputs: the 'true' "
                                        "output receives it when this "
                                        "condition holds, the 'false' "
                                        "output when it does not. " +
                                        CONDITION_LANGUAGE_DESCRIPTION,
                            examples=list(CONDITION_EXAMPLES)),
    ],
    # Executor-evaluated condition over inference metadata: downstream of
    # the "true" output is gated by the condition, downstream of the
    # "false" output by its negation (compiler portConditions).
    mappings=_same_on_all_archs(executor_binding="conditional"),
    hardware_dependent=False,
)

# --------------------------------------------------------------------------
# Output node types (Requirement 2.5)
# --------------------------------------------------------------------------

DIGITAL_OUTPUT = NodeTypeDescriptor(
    type_id="digital_output",
    category=CATEGORY_OUTPUT,
    display_name="Digital Output",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[],
    parameters=[
        ParameterDescriptor("pin", "int", required=True, default=None,
                            constraints={"min": 0, "max": 255},
                            description="GPIO output pin number to actuate "
                                        "(0-255), e.g. 5.",
                            examples=[5, 12]),
        ParameterDescriptor("signal_type", "enum", required=True, default="pulse",
                            constraints={"values": ["high", "low", "pulse"]},
                            description="Signal written to the pin: high or "
                                        "low latches the level; pulse sets "
                                        "high then resets after the pulse "
                                        "width.",
                            examples=["pulse", "high"]),
        ParameterDescriptor("pulse_width_ms", "int", required=False, default=100,
                            constraints={"min": 1, "max": 60000},
                            description="Pulse duration in milliseconds "
                                        "(used with signal type pulse), "
                                        "e.g. 100.",
                            examples=[100, 250]),
        # Rule over inference metadata gating actuation (Requirement 9.4).
        ParameterDescriptor("condition", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="The pin is actuated only when this "
                                        "condition holds. " +
                                        CONDITION_LANGUAGE_DESCRIPTION,
                            examples=list(CONDITION_EXAMPLES)),
    ],
    # Existing emoutputevent element (see pipeline_builder._add_output_plugins).
    # Simulation: recording binding, no GPIO actuation (Requirement 12.6).
    mappings=_same_on_device_archs(
        element_chain=[_element("emoutputevent",
                                **{"script-path": "{dio_script_path}",
                                   "config": "{dio_config_json}"})],
        plugin_dependencies=["emoutputevent"],
    ) + [_recording_binding("digital_output")],
    hardware_dependent=True,
)

MQTT_PUBLISH = NodeTypeDescriptor(
    type_id="mqtt_publish",
    category=CATEGORY_OUTPUT,
    display_name="MQTT Publish",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[],
    parameters=[
        # Not statically required so a topic-only Greengrass config
        # (greengrass=True) is not force-failed by the V4 required check;
        # a mqtt_publish-specific validator check still rejects a config
        # that supplies no target (no greengrass, no aws_iot, no host).
        ParameterDescriptor("broker_host", "string", required=False, default=None,
                            constraints={"min_length": 1},
                            description="MQTT broker hostname or IP, e.g. "
                                        "10.0.0.12 or broker.local.",
                            examples=["10.0.0.12", "broker.local"]),
        ParameterDescriptor("broker_port", "int", required=False, default=1883,
                            constraints={"min": 1, "max": 65535},
                            description="MQTT broker TCP port, e.g. 1883 "
                                        "(plain MQTT) or 8883 (TLS).",
                            examples=[1883, 8883]),
        ParameterDescriptor("topic", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Topic the message is published to, "
                                        "e.g. factory/line1/inspection.",
                            examples=["factory/line1/inspection"]),
        ParameterDescriptor("payload_template", "string", required=False,
                            default="{inference_json}", constraints={},
                            description="Message payload. Placeholders in "
                                        "curly braces are replaced from the "
                                        "inference metadata: "
                                        "{inference_json} (full metadata as "
                                        "JSON), {is_anomalous}, and "
                                        "{confidence}.",
                            examples=["{inference_json}",
                                      "anomaly={is_anomalous} "
                                      "confidence={confidence}"],
                            multiline=True),
        ParameterDescriptor("qos", "enum", required=False, default=0,
                            constraints={"values": [0, 1, 2]},
                            description="MQTT quality of service: 0 (at "
                                        "most once), 1 (at least once), or "
                                        "2 (exactly once; AWS IoT Core "
                                        "supports up to 1).",
                            examples=[0, 1]),
        # MQTT retain bit (mqtt-retained-publish). Off by default so every
        # existing workflow compiles to retain=False and publishes
        # byte-identically. Not gated on greengrass/aws_iot: the bit means
        # the same thing on every path. AWS IoT Core (the greengrass and
        # aws_iot paths) additionally requires iot:RetainPublish in the
        # device's IoT policy, and a retained topic must not double as a
        # workflow trigger topic (the broker replays it on every
        # subscribe/reconnect).
        ParameterDescriptor("retain", "bool", required=False, default=False,
                            constraints={},
                            description="Publish with the MQTT retain flag "
                                        "so the broker (or AWS IoT Core) "
                                        "keeps the last message on the topic "
                                        "and delivers it to new subscribers. "
                                        "For AWS IoT Core (Greengrass and "
                                        "AWS IoT paths) the device's IoT "
                                        "policy must also allow "
                                        "iot:RetainPublish on the topic. Do "
                                        "not retain on a topic that is also "
                                        "an MQTT trigger of a workflow: the "
                                        "retained message re-fires the "
                                        "trigger on every reconnect.",
                            examples=[True]),
        # Output phase (capture-phase-outputs). "completion" (the default)
        # is today's behaviour: the message goes out after inference and
        # every upstream gate. "capture" publishes as soon as the run's
        # camera frame has been grabbed — before the pipeline, model or
        # Bedrock/LLM steps run — so a cell controller (AMR, PLC) can be
        # released the moment the picture is safely taken instead of
        # waiting seconds for the verdict. A capture-phase node never
        # sees inference results: its payload renders against the
        # trigger context and capture identifiers only, and upstream
        # filters/conditionals do not gate it.
        ParameterDescriptor("phase", "enum", required=False,
                            default="completion",
                            constraints={"values": ["completion", "capture"]},
                            description="When the message is published: "
                                        "completion (default) after "
                                        "inference and all upstream gates, "
                                        "or capture immediately after the "
                                        "camera frame is grabbed, before "
                                        "inference starts. A capture-phase "
                                        "publish has no inference results; "
                                        "its payload_template can use "
                                        "{capture_id}, {execution_id}, "
                                        "{workflow_id}, {timestamp} (capture "
                                        "time, epoch seconds), "
                                        "{trigger.timestamp} / "
                                        "{trigger.payload} and "
                                        "{inference_json} (that map as JSON).",
                            examples=["completion", "capture"]),
        # Zero-config publishing through the device's Greengrass-managed
        # MQTT: the Greengrass nucleus already holds the AWS IoT Core
        # connection, so only the topic is needed — no broker host/port
        # and no certificate file paths. Additive and off by default; the
        # broker and aws_iot paths are unchanged when greengrass is off.
        ParameterDescriptor("greengrass", "bool", required=False, default=False,
                            constraints={},
                            description="Publish through the device's "
                                        "Greengrass-managed MQTT (the "
                                        "Greengrass nucleus's AWS IoT Core "
                                        "connection) instead of a plain "
                                        "broker or your own AWS IoT "
                                        "credentials. Zero configuration: "
                                        "only the topic is required — no "
                                        "broker host or port and no "
                                        "certificate paths.",
                            examples=[True]),
        # AWS IoT Core publishing over mutual TLS. Certificates are
        # referenced by file paths on the device (e.g. /greengrass/v2/...),
        # never uploaded to the portal. The iot_* fields are shown in the
        # config panel only while aws_iot is enabled (depends_on).
        ParameterDescriptor("aws_iot", "bool", required=False, default=False,
                            constraints={},
                            description="Publish to AWS IoT Core over "
                                        "mutual TLS instead of a plain MQTT "
                                        "broker; enables the IoT thing name "
                                        "and certificate path fields.",
                            examples=[True]),
        # Explicit AWS IoT Core data endpoint (mqtt-iot-endpoint). Lets an
        # aws_iot node target IoT Core in ANOTHER account or region: the
        # edge connects paho to this host (port 8883 unless broker_port is
        # set) with the iot_* credentials, which must be a thing
        # certificate issued by THAT account. Optional so every existing
        # aws_iot workflow (which carries the endpoint in broker_host) is
        # untouched; when set it takes precedence over broker_host on the
        # AWS IoT path only. Mirrored field-for-field on mqtt_subscribe.
        ParameterDescriptor("iot_endpoint", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="AWS IoT Core data endpoint to "
                                        "connect to, e.g. "
                                        "a1b2c3d4e5f6-ats.iot.eu-west-1."
                                        "amazonaws.com (from 'aws iot "
                                        "describe-endpoint --endpoint-type "
                                        "iot:Data-ATS' in the target account "
                                        "and region). Use it to reach IoT "
                                        "Core in a different account or "
                                        "region with a thing certificate "
                                        "from that account. When set it "
                                        "takes precedence over broker_host; "
                                        "when empty broker_host is used as "
                                        "the endpoint.",
                            examples=["a1b2c3d4e5f6-ats.iot.eu-west-1."
                                      "amazonaws.com"]),
        ParameterDescriptor("iot_thing_name", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="AWS IoT thing name used as the "
                                        "MQTT client id, e.g. "
                                        "dda-edge-device-01.",
                            examples=["dda-edge-device-01"]),
        # Amazon root CA path on the device.
        ParameterDescriptor("iot_ca_cert_path", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="Path of the Amazon root CA "
                                        "certificate on the device, e.g. "
                                        "/greengrass/v2/rootCA.pem.",
                            examples=["/greengrass/v2/rootCA.pem"]),
        ParameterDescriptor("iot_client_cert_path", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="Path of the device client "
                                        "certificate on the device, e.g. "
                                        "/greengrass/v2/thingCert.crt.",
                            examples=["/greengrass/v2/thingCert.crt"]),
        ParameterDescriptor("iot_private_key_path", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="Path of the device private key on "
                                        "the device, e.g. "
                                        "/greengrass/v2/privKey.key.",
                            examples=["/greengrass/v2/privKey.key"]),
        # Appended (additive — bedrock-inspection-chain JSON payload mode): every
        # pre-existing parameter keeps its position and content; the
        # default keeps today's text rendering byte for byte.
        ParameterDescriptor("payload_format", "enum", required=False,
                            default="text",
                            constraints={"values": ["text", "json"]},
                            description="text: payload_template is rendered "
                                        "as text exactly as before. json: "
                                        "payload_template must be a JSON "
                                        "object or array; a string that is "
                                        "exactly one placeholder becomes "
                                        "the value with its native type, "
                                        "{ulid}, {now_iso} and {latency_ms} "
                                        "are generated, and a key or list "
                                        "element whose placeholder is "
                                        "unresolved is omitted.",
                            examples=["text", "json"]),
    ],
    # Executor-level MQTT client publish on pipeline completion. paho-mqtt
    # serves the plain-broker and aws_iot paths; awsiotsdk provides the
    # Greengrass IPC client used by the zero-config Greengrass path.
    # Simulation: recording binding, no broker contact (Requirement 12.6).
    mappings=_same_on_device_archs(
        executor_binding="mqtt_publish",
        plugin_dependencies=["python:paho-mqtt", "python:awsiotsdk"],
    ) + [_recording_binding("mqtt_publish")],
    hardware_dependent=True,
)

OPCUA_WRITE = NodeTypeDescriptor(
    type_id="opcua_write",
    category=CATEGORY_OUTPUT,
    display_name="OPC UA Write",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[],
    parameters=[
        ParameterDescriptor("endpoint", "string", required=True, default=None,
                            constraints={"min_length": 1,
                                         "regex": r"^opc\.tcp://.+"},
                            description="OPC UA server endpoint URL, e.g. "
                                        "opc.tcp://192.168.1.20:4840.",
                            examples=["opc.tcp://192.168.1.20:4840"]),
        ParameterDescriptor("node_id", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="OPC UA node id the value is "
                                        "written to, e.g. "
                                        "ns=2;s=Machine1.Reject.",
                            examples=["ns=2;s=Machine1.Reject"]),
        ParameterDescriptor("value_template", "string", required=False,
                            default="{is_anomalous}", constraints={},
                            description="Value written to the node. "
                                        "Placeholders in curly braces are "
                                        "replaced from the inference "
                                        "metadata: {is_anomalous}, "
                                        "{confidence}, or {inference_json}; "
                                        "a single placeholder keeps its "
                                        "native type.",
                            examples=["{is_anomalous}", "{confidence}"]),
        # --- Authentication / security (all optional; anonymous + no
        # security when unset). username/password enable user-token auth;
        # security_policy + client_cert_path + client_key_path enable
        # certificate-based signing/encryption. NOTE: password and cert
        # paths are stored with the workflow definition — treat the
        # password as a secret and prefer per-device certificate files.
        ParameterDescriptor("username", "string", required=False, default=None,
                            constraints={},
                            description="Optional OPC UA user name for "
                                        "user-token authentication. Leave "
                                        "empty for anonymous access.",
                            examples=["operator"]),
        ParameterDescriptor("password", "string", required=False, default=None,
                            constraints={},
                            description="Optional password for the OPC UA "
                                        "user. Stored with the workflow "
                                        "definition; treat as a secret.",
                            examples=["changeit"]),
        ParameterDescriptor("security_policy", "string", required=False,
                            default=None, constraints={},
                            description="Optional OPC UA security policy for "
                                        "an encrypted/signed session, e.g. "
                                        "Basic256Sha256. Requires "
                                        "client_cert_path and client_key_path.",
                            examples=["Basic256Sha256"]),
        ParameterDescriptor("security_mode", "string", required=False,
                            default=None, constraints={},
                            description="Optional message security mode used "
                                        "with security_policy: Sign or "
                                        "SignAndEncrypt (defaults to "
                                        "SignAndEncrypt when a policy is set).",
                            examples=["SignAndEncrypt", "Sign"]),
        ParameterDescriptor("client_cert_path", "string", required=False,
                            default=None, constraints={},
                            description="Optional path (on the device) to the "
                                        "client application certificate used "
                                        "for certificate-based security.",
                            examples=["/aws_dda/opcua/client-cert.der"]),
        ParameterDescriptor("client_key_path", "string", required=False,
                            default=None, constraints={},
                            description="Optional path (on the device) to the "
                                        "client certificate private key.",
                            examples=["/aws_dda/opcua/client-key.pem"]),
        ParameterDescriptor("server_cert_path", "string", required=False,
                            default=None, constraints={},
                            description="Optional path (on the device) to the "
                                        "server's certificate to pin/trust.",
                            examples=["/aws_dda/opcua/server-cert.der"]),
    ],
    # Executor-level OPC UA client write through asyncua's synchronous
    # client (asyncua.sync), declared as the node's Python dependency.
    # Simulation: recording binding, no server contact (Requirement 12.6).
    mappings=_same_on_device_archs(
        executor_binding="opcua_write",
        plugin_dependencies=["python:asyncua"],
    ) + [_recording_binding("opcua_write")],
    hardware_dependent=True,
)

CAPTURE = NodeTypeDescriptor(
    type_id="capture",
    category=CATEGORY_OUTPUT,
    display_name="Capture to File System",
    # VideoFrames input; InferenceMeta outputs also connect here via the
    # declared InferenceMeta -> VideoFrames coercion (same buffer stream
    # with attached metadata).
    inputs=[PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES)],
    outputs=[],
    parameters=[
        ParameterDescriptor("output_path", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Folder on the device file system "
                                        "where captured JPEG images are "
                                        "written, e.g. /aws_dda/captures.",
                            examples=["/aws_dda/captures"]),
        ParameterDescriptor("interval", "int", required=False, default=0,
                            constraints={"min": 0},
                            description="Capture every Nth frame; 0 "
                                        "captures every frame, e.g. 10 "
                                        "keeps one frame in ten.",
                            examples=[0, 10]),
        ParameterDescriptor("quality", "int", required=False, default=100,
                            constraints={"min": 1, "max": 100},
                            description="JPEG encoding quality from 1 "
                                        "(smallest file) to 100 (best "
                                        "image), e.g. 85.",
                            examples=[85, 100]),
    ],
    # Existing jpegenc ! emlcapture chain
    # (see pipeline_builder._add_post_processing_plugins).
    mappings=_same_on_all_archs(
        element_chain=[
            _element("jpegenc", **{"idct-method": 2, "quality": "{quality}"}),
            _element("emlcapture",
                     **{"buffer-message-id": "file-target_{output_path}-jpg",
                        "interval": "{interval}",
                        "meta": "{capture_meta}"}),
        ],
        plugin_dependencies=["jpeg", "emlcapture"],
    ),
    hardware_dependent=False,
)

# --------------------------------------------------------------------------
# S3 upload output node (additive). Uploads the run's frame on the node's
# input branch as a JPEG object: to s3://bucket/key with the device's AWS
# credential chain (on a Greengrass device the token exchange role), or
# by HTTP PUT to a presigned https:// URL supplied per run (no
# credentials on the device). Like bedrock_inference, the node is an
# executor binding whose VideoFrames input branch TERMINATES in the
# compiler's synthetic frame-capture sink chain; the emitted binding
# carries the capture file path (``capturePaths``) the executor reads and
# uploads after the run. Simulation: recording binding, no network.
# --------------------------------------------------------------------------

S3_UPLOAD = NodeTypeDescriptor(
    type_id="s3_upload",
    category=CATEGORY_OUTPUT,
    display_name="S3 Upload",
    # VideoFrames input; InferenceMeta outputs also connect here via the
    # declared InferenceMeta -> VideoFrames coercion (as for capture).
    inputs=[PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES)],
    # Result port (bedrock-inspection-chain): a connection s3_upload.out ->
    # mqtt_publish.in declares that the publish depends on the upload,
    # so the executor runs the upload first and the publish can carry
    # the s3_upload.{nodeId}.* outputs (bucket, key, uri, ...). The node
    # stays opaque for the frame stream; the validator does not warn
    # when the port is left unconnected (an output node's result port
    # is optional by nature).
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        ParameterDescriptor("destination", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Where the frame is uploaded: "
                                        "s3://<bucket>/<key> (PutObject "
                                        "with the device's AWS credentials, "
                                        "e.g. its Greengrass token exchange "
                                        "role) or an https:// presigned URL "
                                        "(HTTP PUT, no credentials needed). "
                                        "Placeholders in curly braces are "
                                        "replaced from the run metadata, "
                                        "including dotted trigger payload "
                                        "paths such as "
                                        "{trigger.payload_json.body.image_key}"
                                        ".",
                            examples=["s3://example-bucket/captures/"
                                      "{trigger.payload_json.body.image_key}",
                                      "{trigger.payload_json.body.upload_url}"]),
        ParameterDescriptor("content_type", "string", required=False,
                            default="image/jpeg",
                            constraints={"min_length": 1},
                            description="Content-Type stored with the object "
                                        "(s3://) or sent with the PUT "
                                        "(https://), e.g. image/jpeg.",
                            examples=["image/jpeg"]),
        ParameterDescriptor("strip_suffix", "string", required=False, default=None,
                            constraints={},
                            description="Suffix removed from the end of the "
                                        "rendered s3:// key before "
                                        "append_suffix is added, e.g. .jpg. "
                                        "Ignored when the key does not end "
                                        "with it and for https:// "
                                        "destinations.",
                            examples=[".jpg"]),
        ParameterDescriptor("append_suffix", "string", required=False, default=None,
                            constraints={},
                            description="Suffix appended to the rendered "
                                        "s3:// key (after strip_suffix), "
                                        "e.g. .annotated.jpg, so one key "
                                        "from the trigger names both the raw "
                                        "and the annotated upload. Ignored "
                                        "for https:// destinations.",
                            examples=[".annotated.jpg"]),
        # Optional rule over the run metadata gating the upload (the
        # shared condition grammar; dotted trigger paths resolve).
        ParameterDescriptor("condition", "string", required=False, default=None,
                            constraints={},
                            description="Optional: the upload happens only "
                                        "while this condition holds; dotted "
                                        "paths reach the trigger payload, "
                                        "e.g. trigger.payload_json.body.stage "
                                        "== 'final'. "
                            + CONDITION_LANGUAGE_DESCRIPTION,
                            examples=list(CONDITION_EXAMPLES)
                            + ["trigger.payload_json.body.stage == 'final'"]),
        ParameterDescriptor("timeout_s", "int", required=False, default=10,
                            constraints={"min": 1, "max": 60},
                            description="Seconds allowed for one upload "
                                        "attempt (1-60), e.g. 10.",
                            examples=[10]),
        ParameterDescriptor("retries", "int", required=False, default=1,
                            constraints={"min": 0, "max": 3},
                            description="How many times a failed attempt is "
                                        "retried (0-3), e.g. 1 for two "
                                        "attempts in all.",
                            examples=[1, 0]),
        ParameterDescriptor("region", "string", required=False, default=None,
                            constraints={"min_length": 1},
                            description="AWS region of the bucket for s3:// "
                                        "destinations, e.g. us-east-1; "
                                        "empty uses the device's default "
                                        "region. Ignored for https:// "
                                        "destinations.",
                            examples=["us-east-1"]),
        # Appended (additive — bedrock-inspection-chain): every pre-existing
        # parameter keeps its position and content; the defaults keep
        # today's capture-file upload with no presigned URL and no
        # bucket-owner check.
        ParameterDescriptor("source", "enum", required=False,
                            default="frame",
                            constraints={"values": ["frame", "input_image",
                                                    "annotated_image"]},
                            description="Which image is uploaded: frame "
                                        "(the captured frame, as before), "
                                        "input_image (the image the "
                                        "directly upstream bedrock_inference "
                                        "node sent to the model) or "
                                        "annotated_image (that node's drawn "
                                        "overlay). The last two require the "
                                        "node to be fed by exactly one "
                                        "bedrock_inference node; a missing "
                                        "image skips the upload.",
                            examples=["frame", "annotated_image"]),
        ParameterDescriptor("presign_get_expiry_s", "int", required=False,
                            default=0,
                            constraints={"min": 0, "max": 43200},
                            description="Lifetime in seconds (0-43200) of "
                                        "a presigned GET URL generated for "
                                        "the uploaded s3:// object and "
                                        "exposed as "
                                        "s3_upload.{nodeId}.presigned_url, "
                                        "e.g. 900. 0 generates no URL.",
                            examples=[0, 900]),
        ParameterDescriptor("expected_bucket_owner", "string", required=False,
                            default=None,
                            constraints={"regex": "^[0-9]{12}$"},
                            description="Optional AWS account id (12 "
                                        "digits) sent as ExpectedBucketOwner "
                                        "with the s3:// PutObject, so an "
                                        "upload to a bucket owned by any "
                                        "other account fails instead of "
                                        "succeeding; empty sends no check. "
                                        "Ignored for https:// destinations.",
                            examples=["123456789012"]),
    ],
    # Executor-level upload after the run (boto3 for s3://, the standard
    # library for https://); boto3 is the same runtime package
    # bedrock_inference declares. Simulation: recording binding, no
    # network (Requirement 12.6).
    mappings=_same_on_device_archs(
        executor_binding="s3_upload",
        plugin_dependencies=["python:boto3"],
    ) + [_recording_binding("s3_upload")],
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Stream camera input node types (additive — rtsp-rtmp-stream-cameras
# Requirements 1.1-1.4) — live network video sources: an RTSP camera the
# device pulls from, and an RTMP endpoint a publisher pushes to.
#
# Both node types share ONE parameter family, the module-level
# ``_STREAM_SOURCE_PARAMETERS`` tuple below. They reference the very same
# ``ParameterDescriptor`` objects (not copies), so the unified-input
# parameter union de-duplicates them exactly once and the two descriptors
# cannot drift from each other (design D1).
#
# Acquisition happens in the LocalServer process (the Stream_Ingest_Service
# decodes the stream and hands frames to the executor), exactly like
# aravis_camera_source: every physical architecture compiles the
# appsrc-headed chain ``appsrc name=appsrc_{nodeId} ! videoconvert`` that
# the Frame_Feed pushes the Latest_Frame into. No parameter appears in any
# element argument (Requirement 1.4), so there are no binding slots and the
# packaged binding point carries the rendered parameters instead. Both
# plugin dependencies (``app``, ``videoconvertscale``) are already
# LocalServer-bundled, so the compiled pluginDependencies stay empty.
# Simulation: fed from the Test_Dataset like every other frame source.
# --------------------------------------------------------------------------

#: The shared Stream_Camera_Source_Node parameter family (Requirement 1.2),
#: built once so ``rtsp_camera_source`` and ``rtmp_stream_source`` share the
#: identical descriptor objects. ``url`` carries the shared Stream_URL
#: contract as its ``regex`` constraint (``STREAM_URL_PATTERN``, the single
#: source of truth also mirrored by the Portal frontend), which rejects a
#: foreign scheme, a missing host and embedded user information
#: (Requirement 1.3); the per-node-type scheme split (rtsp/rtsps vs
#: rtmp/rtmps) is a validator rule (V11), because one regex serves both
#: types. ``frames_per_second``, ``keep_recent_runs`` and
#: ``keep_notable_runs`` only apply to continuous processing, so they are
#: gated on ``processing_mode=continuous`` (the ``"name=value"``
#: depends_on form).
_STREAM_SOURCE_PARAMETERS = (
    ParameterDescriptor("url", "string", required=True, default=None,
                        constraints={"min_length": 1, "max_length": 2048,
                                     "regex": STREAM_URL_PATTERN},
                        description="Credential-free stream URL of the "
                                    "camera, e.g. "
                                    "rtsp://192.168.1.64:554/Streaming/Channels/101 "
                                    "or rtmp://media.local/live/line1. "
                                    "Credentials are set on the camera, "
                                    "never in the URL.",
                        examples=["rtsp://192.168.1.64:554/Streaming/Channels/101",
                                  "rtmp://media.local/live/line1"]),
    ParameterDescriptor("processing_mode", "enum", required=False,
                        default="continuous",
                        constraints={"values": ["continuous", "on_trigger"]},
                        description="How runs of this workflow start: "
                                    "continuous samples the stream at "
                                    "frames per second without any "
                                    "trigger, on_trigger runs once per "
                                    "external trigger (a subscription "
                                    "trigger or a manual run) on the "
                                    "camera's latest frame.",
                        examples=["continuous", "on_trigger"]),
    ParameterDescriptor("frames_per_second", "float", required=False, default=1.0,
                        constraints={"min": 0.05, "max": 10.0},
                        depends_on="processing_mode=continuous",
                        description="Continuous sampling rate in runs per "
                                    "second (0.05-10), e.g. 1.0 for one run "
                                    "a second. A tick is skipped when the "
                                    "previous run is still in flight or no "
                                    "newer frame has arrived, so the "
                                    "achievable rate is bounded by run "
                                    "duration.",
                        examples=[1.0, 5.0]),
    ParameterDescriptor("max_frame_age_ms", "int", required=False, default=2000,
                        constraints={"min": 100, "max": 60000},
                        description="How old the frame a run analyzes may "
                                    "be, in milliseconds (100-60000), e.g. "
                                    "2000. A run waits up to this long for "
                                    "a frame no older than this, and fails "
                                    "on this node if none arrives.",
                        examples=[2000]),
    ParameterDescriptor("keep_recent_runs", "int", required=False, default=20,
                        constraints={"min": 1, "max": 200},
                        depends_on="processing_mode=continuous",
                        description="How many of the most recent continuous "
                                    "runs of any kind to keep (1-200), e.g. "
                                    "20. Older runs that are not notable "
                                    "are deleted with their artifacts.",
                        examples=[20]),
    ParameterDescriptor("keep_notable_runs", "int", required=False, default=200,
                        constraints={"min": 0, "max": 5000},
                        depends_on="processing_mode=continuous",
                        description="How many notable continuous runs to "
                                    "keep (0-5000), e.g. 200. A run is "
                                    "notable when it failed, sent an "
                                    "output, or recorded an event gate "
                                    "transition.",
                        examples=[200]),
)


def _stream_source_mappings():
    """The shared Stream_Camera_Source_Node mappings (Requirement 1.4):
    the appsrc-headed chain on every physical device architecture, plus
    the dataset-fed simulation stub."""
    return _same_on_device_archs(
        element_chain=[
            _element("appsrc", name="appsrc_{nodeId}"),
            _element("videoconvert"),
        ],
        plugin_dependencies=["app", "videoconvertscale"],
    ) + [_dataset_fed_sim_source()]


RTSP_CAMERA_SOURCE = NodeTypeDescriptor(
    type_id="rtsp_camera_source",
    category=CATEGORY_INPUT,
    display_name="RTSP Camera",
    # Optional activation scaffolding port, like every other frame source
    # (Requirement 1.1): inert at compile time for a continuous node, and
    # the seam a subscription trigger drives an on_trigger node through.
    inputs=[PortDescriptor("activation", PORT_TYPE_EVENT_SIGNAL)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=list(_STREAM_SOURCE_PARAMETERS),
    mappings=_stream_source_mappings(),
    hardware_dependent=True,
)

RTMP_STREAM_SOURCE = NodeTypeDescriptor(
    type_id="rtmp_stream_source",
    category=CATEGORY_INPUT,
    display_name="RTMP Stream",
    inputs=[PortDescriptor("activation", PORT_TYPE_EVENT_SIGNAL)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    # The very same ParameterDescriptor objects as RTSP_CAMERA_SOURCE, so
    # the two node types cannot drift and the unified union de-duplicates
    # them exactly (design D1).
    parameters=list(_STREAM_SOURCE_PARAMETERS),
    mappings=_stream_source_mappings(),
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Unified input node (Requirements 3.1-3.5, 3.7, 3.9) — a single palette
# entry whose ``source_kind`` selects which underlying frame source it
# represents. It never compiles directly: the compiler's
# ``expand_unified_inputs`` pre-pass rewrites each unified node into the
# ``SOURCE_KIND_TO_SOURCE_TYPE[source_kind]`` source descriptor before
# mapping resolution, so the unified ``type_id`` never reaches
# ``mapping_for`` (see design C3/C5).
# --------------------------------------------------------------------------

#: Source-kind → source type map: the single source of truth for both the
#: frontend parameter gating and the compiler expansion. Deliberately
#: excludes ``digital_input`` — a trigger, not a selectable frame source
#: (Requirement 3.3).
SOURCE_KIND_TO_SOURCE_TYPE = {
    "csi_camera": "csi_camera_source",
    "icam": "icam_source",
    "aravis_camera": "aravis_camera_source",
    "folder": "folder_source",
    # Appended (additive — rtsp-rtmp-stream-cameras Requirement 1.6): the
    # two stream kinds expand to the stream source descriptors. Appended
    # last so every pre-existing kind keeps its position and every
    # pre-existing unified parameter keeps its position and object (the
    # stream family's parameter names are all new).
    "rtsp_camera": "rtsp_camera_source",
    "rtmp_stream": "rtmp_stream_source",
}

#: The retained source descriptors, keyed by their type id. Referenced
#: directly (not via ``get_node_type``, which is defined below) so the union
#: can be built at module import time.
_UNIFIED_SOURCE_DESCRIPTORS = {
    "csi_camera_source": CSI_CAMERA_SOURCE,
    "icam_source": ICAM_SOURCE,
    "aravis_camera_source": ARAVIS_CAMERA_SOURCE,
    "folder_source": FOLDER_SOURCE,
    # Appended (additive — rtsp-rtmp-stream-cameras Requirement 1.6).
    "rtsp_camera_source": RTSP_CAMERA_SOURCE,
    "rtmp_stream_source": RTMP_STREAM_SOURCE,
}


def _unified_source_parameters():
    """Union of the source descriptors' parameters, required-relaxed.

    Reuses the live ``ParameterDescriptor`` objects via
    ``dataclasses.replace(p, required=False)`` so the unified node's
    names/types/defaults/constraints cannot drift from the originals
    (Requirement 3.4). Parameters are concatenated in source-kind order and
    de-duplicated by name (only the identical ``gain``/``exposure`` collide,
    between ``csi_camera_source`` and ``aravis_camera_source``, plus the
    whole stream family, shared object-for-object between
    ``rtsp_camera_source`` and ``rtmp_stream_source``; the first is kept).
    The only overridden field is ``required`` → ``False``: V4 has no
    notion of "required only when source_kind == X", so keeping the
    underlying required flags would fail every unified node; genuine
    required-ness is enforced at compile time by expansion into the
    underlying descriptor, which retains ``required=True`` (see design C3/C5).
    """
    seen, params = {}, []
    for type_id in SOURCE_KIND_TO_SOURCE_TYPE.values():
        for p in _UNIFIED_SOURCE_DESCRIPTORS[type_id].parameters:
            if p.name in seen:
                continue
            seen[p.name] = type_id
            params.append(replace(p, required=False))
    return params


UNIFIED_INPUT = NodeTypeDescriptor(
    type_id="unified_input",
    category=CATEGORY_INPUT,
    display_name="Input Source",
    # Optional activation port: a CATEGORY_TRIGGER output may feed it, but
    # the port is inert at compile time (Requirements 3.7, 3.9).
    inputs=[PortDescriptor("activation", PORT_TYPE_EVENT_SIGNAL)],
    # Single video-frame output (Requirement 3.5).
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("source_kind", "enum", required=True, default="folder",
                            constraints={"values": list(SOURCE_KIND_TO_SOURCE_TYPE)},
                            description="Which underlying source this input "
                                        "represents.",
                            examples=["folder", "csi_camera"]),
        *_unified_source_parameters(),
    ],
    # Empty-but-present placeholder: the unified type never reaches
    # ``mapping_for`` because ``expand_unified_inputs`` rewrites it into its
    # underlying source before mapping resolution (design C3/C5).
    mappings=[],
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Subscribe trigger node types (trigger-activation-runtime Requirements
# 1, 2) — executor-level triggers that fire a run activation when an
# external event arrives: an MQTT message on a subscribed topic filter
# or an OPC UA monitored-value change.
# --------------------------------------------------------------------------


def _trigger_policy_parameters():
    """The shared per-trigger-node activation policy parameter family
    (trigger-activation-runtime Requirements 1.3, 1.4, 2.5), built by one
    helper so the ``mqtt_subscribe`` and ``opcua_subscribe`` descriptors
    cannot drift: ``concurrency_policy`` with its gated ``queue_depth`` /
    ``debounce_ms`` companions (``depends_on`` ``"name=value"`` form),
    ``retry_limit`` (0 = retry forever), and ``priority`` (lower value =
    higher priority; ties served FIFO by firing time)."""
    return [
        ParameterDescriptor("concurrency_policy", "enum", required=False,
                            default="queue",
                            constraints={"values": ["queue", "drop", "debounce"]},
                            description="What happens when this trigger "
                                        "fires while a run it activated is "
                                        "still in flight or pending: queue "
                                        "the firing (bounded by queue "
                                        "depth), drop it, or debounce — "
                                        "coalesce firings within the "
                                        "debounce interval into one run "
                                        "carrying the most recent trigger "
                                        "context.",
                            examples=["queue", "drop"]),
        ParameterDescriptor("queue_depth", "int", required=False, default=10,
                            constraints={"min": 1, "max": 1000},
                            depends_on="concurrency_policy=queue",
                            description="Maximum pending activations queued "
                                        "for this trigger (1-1000); further "
                                        "firings are discarded and logged, "
                                        "e.g. 10.",
                            examples=[10, 100]),
        ParameterDescriptor("debounce_ms", "int", required=False, default=500,
                            constraints={"min": 1, "max": 60000},
                            depends_on="concurrency_policy=debounce",
                            description="Trailing debounce interval in "
                                        "milliseconds (1-60000): firings "
                                        "within it coalesce into one "
                                        "activation carrying the most "
                                        "recent trigger context, e.g. 500.",
                            examples=[500, 2000]),
        ParameterDescriptor("retry_limit", "int", required=False, default=0,
                            constraints={"min": 0, "max": 1000},
                            description="Maximum automatic reconnect "
                                        "attempts after the trigger's "
                                        "connection drops (0-1000); 0 = "
                                        "retry forever, e.g. 0.",
                            examples=[0, 5]),
        ParameterDescriptor("priority", "int", required=False, default=100,
                            constraints={"min": 0, "max": 1000},
                            description="Activation priority relative to "
                                        "the workflow's other triggers "
                                        "(0-1000); lower value = higher "
                                        "priority, ties served in firing "
                                        "order, e.g. 100.",
                            examples=[100, 10]),
    ]


MQTT_SUBSCRIBE = NodeTypeDescriptor(
    type_id="mqtt_subscribe",
    category=CATEGORY_TRIGGER,
    display_name="MQTT Subscribe",
    inputs=[],
    outputs=[PortDescriptor("out", PORT_TYPE_EVENT_SIGNAL)],
    parameters=[
        # Connection parameters mirror mqtt_publish field-for-field
        # (trigger-activation-runtime Requirement 1.2): same names, types,
        # defaults, and constraints, so the three transports (greengrass,
        # aws_iot, plain broker) are configured exactly like publishing.
        # broker_host is not statically required so a topic-only
        # Greengrass config (greengrass=True) is not force-failed by the
        # V4 required check; a mqtt_subscribe-specific validator check
        # (V8) still rejects a config that supplies no target (no
        # greengrass, no aws_iot, no host).
        ParameterDescriptor("broker_host", "string", required=False, default=None,
                            constraints={"min_length": 1},
                            description="MQTT broker hostname or IP, e.g. "
                                        "10.0.0.12 or broker.local.",
                            examples=["10.0.0.12", "broker.local"]),
        ParameterDescriptor("broker_port", "int", required=False, default=1883,
                            constraints={"min": 1, "max": 65535},
                            description="MQTT broker TCP port, e.g. 1883 "
                                        "(plain MQTT) or 8883 (TLS).",
                            examples=[1883, 8883]),
        ParameterDescriptor("topic", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Topic filter the trigger "
                                        "subscribes to; a message arriving "
                                        "on a matching topic starts a "
                                        "workflow run, e.g. "
                                        "factory/line1/trigger or "
                                        "factory/+/trigger.",
                            examples=["factory/line1/trigger",
                                      "factory/+/trigger"]),
        ParameterDescriptor("qos", "enum", required=False, default=0,
                            constraints={"values": [0, 1, 2]},
                            description="MQTT quality of service: 0 (at "
                                        "most once), 1 (at least once), or "
                                        "2 (exactly once; AWS IoT Core "
                                        "supports up to 1).",
                            examples=[0, 1]),
        # Zero-config publishing through the device's Greengrass-managed
        # MQTT: the Greengrass nucleus already holds the AWS IoT Core
        # connection, so only the topic is needed — no broker host/port
        # and no certificate file paths. Additive and off by default; the
        # broker and aws_iot paths are unchanged when greengrass is off.
        ParameterDescriptor("greengrass", "bool", required=False, default=False,
                            constraints={},
                            description="Publish through the device's "
                                        "Greengrass-managed MQTT (the "
                                        "Greengrass nucleus's AWS IoT Core "
                                        "connection) instead of a plain "
                                        "broker or your own AWS IoT "
                                        "credentials. Zero configuration: "
                                        "only the topic is required — no "
                                        "broker host or port and no "
                                        "certificate paths.",
                            examples=[True]),
        # AWS IoT Core publishing over mutual TLS. Certificates are
        # referenced by file paths on the device (e.g. /greengrass/v2/...),
        # never uploaded to the portal. The iot_* fields are shown in the
        # config panel only while aws_iot is enabled (depends_on).
        ParameterDescriptor("aws_iot", "bool", required=False, default=False,
                            constraints={},
                            description="Publish to AWS IoT Core over "
                                        "mutual TLS instead of a plain MQTT "
                                        "broker; enables the IoT thing name "
                                        "and certificate path fields.",
                            examples=[True]),
        # Explicit AWS IoT Core data endpoint (mqtt-iot-endpoint), mirrored
        # field-for-field from mqtt_publish: an aws_iot trigger can
        # subscribe to IoT Core in another account or region.
        ParameterDescriptor("iot_endpoint", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="AWS IoT Core data endpoint to "
                                        "connect to, e.g. "
                                        "a1b2c3d4e5f6-ats.iot.eu-west-1."
                                        "amazonaws.com (from 'aws iot "
                                        "describe-endpoint --endpoint-type "
                                        "iot:Data-ATS' in the target account "
                                        "and region). Use it to reach IoT "
                                        "Core in a different account or "
                                        "region with a thing certificate "
                                        "from that account. When set it "
                                        "takes precedence over broker_host; "
                                        "when empty broker_host is used as "
                                        "the endpoint.",
                            examples=["a1b2c3d4e5f6-ats.iot.eu-west-1."
                                      "amazonaws.com"]),
        ParameterDescriptor("iot_thing_name", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="AWS IoT thing name used as the "
                                        "MQTT client id, e.g. "
                                        "dda-edge-device-01.",
                            examples=["dda-edge-device-01"]),
        # Amazon root CA path on the device.
        ParameterDescriptor("iot_ca_cert_path", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="Path of the Amazon root CA "
                                        "certificate on the device, e.g. "
                                        "/greengrass/v2/rootCA.pem.",
                            examples=["/greengrass/v2/rootCA.pem"]),
        ParameterDescriptor("iot_client_cert_path", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="Path of the device client "
                                        "certificate on the device, e.g. "
                                        "/greengrass/v2/thingCert.crt.",
                            examples=["/greengrass/v2/thingCert.crt"]),
        ParameterDescriptor("iot_private_key_path", "string", required=False,
                            default=None, constraints={"min_length": 1},
                            depends_on="aws_iot",
                            description="Path of the device private key on "
                                        "the device, e.g. "
                                        "/greengrass/v2/privKey.key.",
                            examples=["/greengrass/v2/privKey.key"]),
        *_trigger_policy_parameters(),
        # Appended (additive — bedrock-inspection-chain trigger filter): every
        # pre-existing parameter keeps its position and content; the empty
        # default activates on every message as before. Evaluated by the
        # executor on every delivery before the concurrency gate; there is
        # no layer-side syntax check (the grammar lives in the executor).
        ParameterDescriptor("payload_condition", "string", required=False,
                            default="",
                            constraints={},
                            description="Optional: a message starts a run "
                                        "only while this rule holds for it, "
                                        "evaluated against trigger.topic, "
                                        "trigger.payload and "
                                        "trigger.payload_json (the parsed "
                                        "JSON payload), e.g. "
                                        "trigger.payload_json.body.stage == "
                                        "'final'. A message the rule "
                                        "rejects or cannot evaluate is "
                                        "discarded. Empty activates on "
                                        "every message. "
                            + CONDITION_LANGUAGE_DESCRIPTION,
                            examples=["trigger.payload_json.body.stage == "
                                      "'final'",
                                      "trigger.topic == 'plant/line1/evaluate'"]),
    ],
    # Executor-level MQTT subscription held by the device's trigger
    # subscription manager. paho-mqtt serves the plain-broker and aws_iot
    # paths; awsiotsdk provides the Greengrass IPC client used by the
    # zero-config Greengrass SubscribeToIoTCore path. Simulation: an
    # appsrc event source the test harness feeds from the Test_Dataset
    # instead of any subscription, mirroring digital_input
    # (Requirement 12.6).
    mappings=_same_on_device_archs(
        executor_binding="mqtt_subscribe",
        plugin_dependencies=["python:paho-mqtt", "python:awsiotsdk"],
    ) + [
        GstMapping(
            arch=ARCH_SIM,
            element_chain=[_element("appsrc", name="{sim_source_name}")],
            plugin_dependencies=["app"],
        ),
    ],
    hardware_dependent=True,
)

OPCUA_SUBSCRIBE = NodeTypeDescriptor(
    type_id="opcua_subscribe",
    category=CATEGORY_TRIGGER,
    display_name="OPC UA Subscribe",
    inputs=[],
    outputs=[PortDescriptor("out", PORT_TYPE_EVENT_SIGNAL)],
    parameters=[
        # endpoint/node_id and the security parameters mirror opcua_write
        # field-for-field (trigger-activation-runtime Requirements 2.2,
        # 2.3): same names, types, defaults, and constraints, so the
        # session is configured exactly like writing.
        ParameterDescriptor("endpoint", "string", required=True, default=None,
                            constraints={"min_length": 1,
                                         "regex": r"^opc\.tcp://.+"},
                            description="OPC UA server endpoint URL, e.g. "
                                        "opc.tcp://192.168.1.20:4840.",
                            examples=["opc.tcp://192.168.1.20:4840"]),
        ParameterDescriptor("node_id", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="OPC UA node id the value is "
                                        "written to, e.g. "
                                        "ns=2;s=Machine1.Reject.",
                            examples=["ns=2;s=Machine1.Reject"]),
        ParameterDescriptor("sampling_interval_ms", "int", required=False,
                            default=100,
                            constraints={"min": 10, "max": 60000},
                            description="Sampling/publishing interval of "
                                        "the OPC UA subscription in "
                                        "milliseconds (10-60000), e.g. 100.",
                            examples=[100, 1000]),
        ParameterDescriptor("mode", "enum", required=False, default="subscribe",
                            constraints={"values": ["subscribe", "poll"]},
                            description="How value changes are detected: "
                                        "subscribe registers a true OPC UA "
                                        "data-change subscription (the "
                                        "default); poll reads the node "
                                        "periodically and fires when the "
                                        "value changes.",
                            examples=["subscribe", "poll"]),
        ParameterDescriptor("poll_interval_ms", "int", required=False,
                            default=500,
                            constraints={"min": 10, "max": 60000},
                            depends_on="mode=poll",
                            description="How often the node is read in poll "
                                        "mode, in milliseconds (10-60000), "
                                        "e.g. 500.",
                            examples=[500, 2000]),
        # --- Authentication / security (all optional; anonymous + no
        # security when unset). username/password enable user-token auth;
        # security_policy + client_cert_path + client_key_path enable
        # certificate-based signing/encryption. NOTE: password and cert
        # paths are stored with the workflow definition — treat the
        # password as a secret and prefer per-device certificate files.
        ParameterDescriptor("username", "string", required=False, default=None,
                            constraints={},
                            description="Optional OPC UA user name for "
                                        "user-token authentication. Leave "
                                        "empty for anonymous access.",
                            examples=["operator"]),
        ParameterDescriptor("password", "string", required=False, default=None,
                            constraints={},
                            description="Optional password for the OPC UA "
                                        "user. Stored with the workflow "
                                        "definition; treat as a secret.",
                            examples=["changeit"]),
        ParameterDescriptor("security_policy", "string", required=False,
                            default=None, constraints={},
                            description="Optional OPC UA security policy for "
                                        "an encrypted/signed session, e.g. "
                                        "Basic256Sha256. Requires "
                                        "client_cert_path and client_key_path.",
                            examples=["Basic256Sha256"]),
        ParameterDescriptor("security_mode", "string", required=False,
                            default=None, constraints={},
                            description="Optional message security mode used "
                                        "with security_policy: Sign or "
                                        "SignAndEncrypt (defaults to "
                                        "SignAndEncrypt when a policy is set).",
                            examples=["SignAndEncrypt", "Sign"]),
        ParameterDescriptor("client_cert_path", "string", required=False,
                            default=None, constraints={},
                            description="Optional path (on the device) to the "
                                        "client application certificate used "
                                        "for certificate-based security.",
                            examples=["/aws_dda/opcua/client-cert.der"]),
        ParameterDescriptor("client_key_path", "string", required=False,
                            default=None, constraints={},
                            description="Optional path (on the device) to the "
                                        "client certificate private key.",
                            examples=["/aws_dda/opcua/client-key.pem"]),
        ParameterDescriptor("server_cert_path", "string", required=False,
                            default=None, constraints={},
                            description="Optional path (on the device) to the "
                                        "server's certificate to pin/trust.",
                            examples=["/aws_dda/opcua/server-cert.der"]),
        *_trigger_policy_parameters(),
    ],
    # Executor-level OPC UA subscription (or poll loop) held by the
    # device's trigger subscription manager; the asyncua Python lib is the
    # same declared dependency the opcua_write node uses. Simulation: an
    # appsrc event source the test harness feeds from the Test_Dataset
    # instead of any session, mirroring digital_input (Requirement 12.6).
    mappings=_same_on_device_archs(
        executor_binding="opcua_subscribe",
        plugin_dependencies=["python:asyncua"],
    ) + [
        GstMapping(
            arch=ARCH_SIM,
            element_chain=[_element("appsrc", name="{sim_source_name}")],
            plugin_dependencies=["app"],
        ),
    ],
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Modbus TCP output node (modbus-tcp-output Requirements 1.1-1.6) — an
# OUTPUT-category node that, after a workflow run completes, writes one
# value to one coil or holding register on a Modbus TCP server (typically
# a PLC), gated by upstream conditional / inference_filter nodes exactly
# like digital_output / mqtt_publish / opcua_write.
# --------------------------------------------------------------------------

MODBUS_WRITE = NodeTypeDescriptor(
    type_id="modbus_write",
    category=CATEGORY_OUTPUT,
    display_name="Modbus TCP Write",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[],
    parameters=[
        ParameterDescriptor("host", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Modbus TCP server (PLC) hostname "
                                        "or IP, e.g. 192.168.1.30.",
                            examples=["192.168.1.30", "plc.local"]),
        ParameterDescriptor("port", "int", required=False, default=502,
                            constraints={"min": 1, "max": 65535},
                            description="Modbus TCP port, e.g. 502 (the "
                                        "standard Modbus port).",
                            examples=[502]),
        ParameterDescriptor("unit_id", "int", required=False, default=1,
                            constraints={"min": 0, "max": 255},
                            description="Modbus unit (slave) id addressed "
                                        "by the write (0-255), e.g. 1.",
                            examples=[1, 0]),
        ParameterDescriptor("register_type", "enum", required=True,
                            default="coil",
                            constraints={"values": ["coil",
                                                    "holding_register"]},
                            description="Write target kind: coil (a single "
                                        "on/off bit, Write Single Coil "
                                        "function code 0x05) or "
                                        "holding_register (a 16-bit "
                                        "register, Write Single Register "
                                        "function code 0x06).",
                            examples=["coil", "holding_register"]),
        ParameterDescriptor("address", "int", required=True, default=None,
                            constraints={"min": 0, "max": 65535},
                            description="Address of the coil or holding "
                                        "register written (0-65535), "
                                        "e.g. 12.",
                            examples=[12, 40]),
        ParameterDescriptor("value_template", "string", required=False,
                            default="{is_anomalous}", constraints={},
                            description="Value written to the target. "
                                        "Placeholders in curly braces are "
                                        "replaced from the inference "
                                        "metadata: {is_anomalous}, "
                                        "{confidence}, or {inference_json}; "
                                        "a single placeholder keeps its "
                                        "native type. Coil writes coerce "
                                        "the rendered value to a boolean; "
                                        "holding-register writes coerce it "
                                        "to an integer 0-65535.",
                            examples=["{is_anomalous}", "{confidence}"]),
        ParameterDescriptor("pulse_ms", "int", required=False, default=0,
                            constraints={"min": 0, "max": 60000},
                            depends_on="register_type=coil",
                            description="Coil pulse duration in "
                                        "milliseconds (0-60000): 0 latches "
                                        "the written value (single write); "
                                        "a positive value writes the "
                                        "rendered value, waits pulse_ms "
                                        "milliseconds, then writes the "
                                        "inverse coil value, e.g. 250.",
                            examples=[0, 250]),
        # Output phase (capture-phase-outputs), mirrored from mqtt_publish:
        # "capture" writes the coil/register as soon as the run's camera
        # frame has been grabbed, before inference, so a PLC can release
        # the part carrier immediately. A capture-phase write has no
        # inference results, so pair it with a literal value_template
        # (e.g. "true" or "1"); "completion" (default) is today's
        # after-inference write.
        ParameterDescriptor("phase", "enum", required=False,
                            default="completion",
                            constraints={"values": ["completion", "capture"]},
                            description="When the write happens: completion "
                                        "(default) after inference and all "
                                        "upstream gates, or capture "
                                        "immediately after the camera frame "
                                        "is grabbed, before inference "
                                        "starts. A capture-phase write has "
                                        "no inference results, so use a "
                                        "literal value_template such as "
                                        "true or 1 (a pulse_ms coil pulse "
                                        "makes a clean 'picture taken' "
                                        "signal).",
                            examples=["completion", "capture"]),
    ],
    # Executor-level Modbus TCP client write (stdlib socket exchange; no
    # packaged plugin dependency). Simulation: recording binding, no PLC
    # contact (Requirement 12.6).
    mappings=_same_on_device_archs(executor_binding="modbus_write")
             + [_recording_binding("modbus_write")],
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Custom Python source node (custom-python-source Requirements 1.1-1.8)
# --------------------------------------------------------------------------

CUSTOM_PYTHON_SOURCE = NodeTypeDescriptor(
    type_id="custom_python_source",
    category=CATEGORY_INPUT,
    display_name="Custom Python (Source)",
    # The activation port is how a subscription trigger starts the run
    # whose Trigger_Context the Frame_Producer receives.
    inputs=[PortDescriptor("activation", PORT_TYPE_EVENT_SIGNAL)],
    outputs=[PortDescriptor("out", PORT_TYPE_VIDEO_FRAMES)],
    parameters=[
        ParameterDescriptor("code", "code", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Python run once per workflow run "
                                        "to produce the run's frame. Define "
                                        "produce_frame(context) and return "
                                        "the frame; context is the trigger "
                                        "context that started the run: for "
                                        "MQTT triggers the keys topic, "
                                        "payload, payload_json, qos and "
                                        "timestamp (payload_json is the "
                                        "payload parsed as JSON, or None "
                                        "when it does not parse); for "
                                        "OPC UA triggers the keys endpoint, "
                                        "node_id, value and "
                                        "source_timestamp; an empty dict "
                                        "for manual runs. Return a NumPy "
                                        "uint8 array (rows x cols "
                                        "grayscale, rows x cols x 3 BGR, "
                                        "or rows x cols x 4 BGRA — OpenCV "
                                        "channel order), or {'array': arr, "
                                        "'format': 'RGB'|'RGBA'|'GRAY8'} "
                                        "to use the array's bytes without "
                                        "channel conversion, or {'data': "
                                        "bytes, 'width': W, 'height': H, "
                                        "'format': ...} for raw bytes; "
                                        "returning None fails the run. "
                                        "cv2/np are pre-imported. Helpers: "
                                        "import dda_frames for "
                                        "load_image(source) -> BGR uint8 "
                                        "array and load_bytes(source) -> "
                                        "raw bytes, for local paths, "
                                        "s3://bucket/key URIs, and "
                                        "http(s):// URLs.",
                            examples=["def produce_frame(context):\n"
                                      "    import dda_frames\n"
                                      "    payload = context.get(\"payload_json\") or {}\n"
                                      "    return dda_frames.load_image(payload[\"image_url\"])",
                                      "def produce_frame(context):\n"
                                      "    import dda_frames\n"
                                      "    return dda_frames.load_image(\"s3://plant-images/reference.jpg\")"]),
        ParameterDescriptor("requirements", "string", required=False, default="",
                            constraints={},
                            description="Extra pip packages the code needs, "
                                        "one per line in requirements.txt "
                                        "form.",
                            examples=["requests==2.32.3"]),
        ParameterDescriptor("allowed_uri_prefixes", "string", required=False, default="",
                            constraints={},
                            description="Optional newline-separated list of "
                                        "URI prefixes that "
                                        "dda_frames.load_image and "
                                        "load_bytes may fetch from, e.g. "
                                        "s3://plant-images/; empty permits "
                                        "any source. The restriction "
                                        "applies only to fetches made "
                                        "through the dda_frames helpers — "
                                        "it is not a sandbox boundary.",
                            examples=["s3://plant-images/\nhttps://mes.local/"]),
    ],
    # The Frame_Producer runs in the LocalServer's Python_Bridge before
    # the pipeline starts; the produced frame is pushed into the compiled
    # appsrc through the existing single-frame Frame_Feed model — the
    # byte-for-byte Aravis chain (appsrc name compile-time rendered per
    # node via {nodeId}). Simulation: fed from the Test_Dataset like the
    # other hardware frame sources (Requirement 12.6).
    mappings=_same_on_device_archs(
        element_chain=[
            _element("appsrc", name="appsrc_{nodeId}"),
            _element("videoconvert"),
        ],
        plugin_dependencies=["app", "videoconvertscale"],
    ) + [_dataset_fed_sim_source()],
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Metadata node (workflow-manager-gaps Requirement 6.1) — a
# POST_PROCESSING-category node that maps fields from the trigger
# payload (dotted field paths against the parsed payload) and attaches
# them, together with optional static JSON, to the data flowing to
# output nodes. Both structured values are carried as JSON-string
# parameters (ParameterDescriptor supports scalar types only); the
# shared validity rules live in catalog/metadata_config.py, consumed by
# the validator, the compiler, and (mirrored in TypeScript) the
# designer.
# --------------------------------------------------------------------------

METADATA = NodeTypeDescriptor(
    type_id="metadata",
    category=CATEGORY_POST_PROCESSING,
    display_name="Metadata",
    # InferenceMeta in/out ports let it sit between inference /
    # post-processing nodes and output nodes exactly like
    # inference_filter.
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        # JSON array of {"path": "...", "key": "..."} objects (0..50):
        # each entry maps a dotted field path in the trigger payload to
        # an output metadata key attached to downstream output results.
        ParameterDescriptor("mappings", "string", required=False, default="[]",
                            constraints={},
                            description="Metadata mappings as a JSON array "
                                        "of objects with 'path' (dotted "
                                        "field path resolved against the "
                                        "parsed trigger payload, e.g. "
                                        "job_id or order.id) and 'key' "
                                        "(output metadata key the resolved "
                                        "value is attached under). Up to 50 "
                                        "mappings; paths and keys must be "
                                        "non-empty and keys unique.",
                            examples=['[{"path": "job_id", "key": "job_id"}]',
                                      '[{"path": "order.id", "key": "order_id"},'
                                      ' {"path": "file_path", "key": "source_file"}]']),
        # Optional static JSON object, <= 10240 characters, whose
        # top-level entries are attached alongside resolved mappings.
        ParameterDescriptor("static_json", "string", required=False, default="",
                            constraints={"max_length": 10240},
                            description="Optional static JSON object (at "
                                        "most 10240 characters) whose "
                                        "top-level entries are attached to "
                                        "the output metadata alongside the "
                                        "resolved mappings; a resolved "
                                        "mapping wins on a key collision.",
                            examples=['{"station": "line-1"}']),
    ],
    # Executor-level metadata attachment (no GStreamer element): the
    # compiler emits a 'metadata' executor binding carrying the parsed
    # mappings, static JSON, and reachable output nodes; the stream
    # topology looks through it like inference_filter.
    mappings=_same_on_all_archs(executor_binding="metadata"),
    hardware_dependent=False,
)

# --------------------------------------------------------------------------
# Scene analytics node types (additive — rtsp-rtmp-stream-cameras
# Requirements 13.1, 14.1, 15.1) — executor-level post-processing over a
# run's Detection_List: counting detections (optionally inside a zone),
# associating required-class detections with subjects (PPE compliance),
# and gating runs on a condition that must hold for several consecutive
# runs.
#
# All three are architecture-independent executor bindings
# (``_same_on_all_archs(executor_binding=<type id>)``, no GStreamer
# elements): the shared implementation lives in
# ``workflow_core.analytics.scene`` and runs identically on the device and
# in the test sandbox. Enum value sets and numeric defaults are imported
# from that module, so the catalog and the implementation cannot drift.
# --------------------------------------------------------------------------

#: Shared description prefix for the two ``zone`` parameters (Requirements
#: 13.1, 14.1): the same JSON polygon shape and bounds, with a per-node
#: tail stating what the zone gates.
_ZONE_DESCRIPTION_PREFIX = (
    "Optional region of interest, as a JSON list of 3 to 32 [x, y] points "
    "in normalized frame coordinates (0 to 1), e.g. "
    "[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]. Leave empty to use "
    "the whole frame. "
)

#: Shared working example for the two ``zone`` parameters.
_ZONE_EXAMPLES = ["[[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]"]

DETECTION_COUNTER = NodeTypeDescriptor(
    type_id="detection_counter",
    category=CATEGORY_POST_PROCESSING,
    display_name="Detection Counter",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        ParameterDescriptor("classes", "string", required=False, default="",
                            description="Comma-separated detection labels to "
                                        "always report (up to 32), e.g. "
                                        "person, hardhat. Each listed label "
                                        "is present in the counts, zero when "
                                        "it was not detected; labels that are "
                                        "detected but not listed are still "
                                        "counted.",
                            examples=["person, hardhat", "bottle"]),
        ParameterDescriptor("min_confidence", "float", required=False, default=0.0,
                            constraints={"min": 0.0, "max": 1.0},
                            description="Ignore detections whose confidence "
                                        "is below this value (0 to 1), e.g. "
                                        "0.5. 0 counts every detection.",
                            examples=[0.0, 0.5]),
        ParameterDescriptor("zone", "string", required=False, default="",
                            description=_ZONE_DESCRIPTION_PREFIX
                            + "Only detections that pass zone_rule are "
                              "counted.",
                            examples=list(_ZONE_EXAMPLES)),
        ParameterDescriptor("zone_rule", "enum", required=False,
                            default=DEFAULT_ZONE_RULE,
                            constraints={"values": list(ZONE_RULES)},
                            description="How a detection passes the zone: "
                                        "center counts a detection when its "
                                        "box center lies inside the zone, "
                                        "overlap when its box intersects the "
                                        "zone. Ignored when no zone is set.",
                            examples=list(ZONE_RULES)),
    ],
    mappings=_same_on_all_archs(executor_binding="detection_counter"),
    hardware_dependent=False,
)

OBJECT_ASSOCIATION = NodeTypeDescriptor(
    type_id="object_association",
    category=CATEGORY_POST_PROCESSING,
    display_name="Object Association",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        ParameterDescriptor("subject_class", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="The detection label of the subjects "
                                        "being checked, e.g. person. Every "
                                        "required class is matched against "
                                        "these detections.",
                            examples=["person"]),
        ParameterDescriptor("required_classes", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="1 to 10 comma-separated labels every "
                                        "subject must have, e.g. hardhat, "
                                        "vest. A subject is compliant only "
                                        "when each of these classes has a "
                                        "detection matched to it.",
                            examples=["hardhat", "hardhat, vest"]),
        ParameterDescriptor("min_overlap", "float", required=False,
                            default=DEFAULT_MIN_OVERLAP,
                            constraints={"min": 0.05, "max": 1.0},
                            description="How much of a required-class "
                                        "detection's own box area must lie "
                                        "inside a subject's box for the two "
                                        "to match (0.05 to 1), e.g. 0.5.",
                            examples=[0.5, 0.8]),
        ParameterDescriptor("min_confidence", "float", required=False, default=0.0,
                            constraints={"min": 0.0, "max": 1.0},
                            description="Ignore subject detections whose "
                                        "confidence is below this value (0 to "
                                        "1), e.g. 0.5. 0 takes every subject "
                                        "detection.",
                            examples=[0.0, 0.5]),
        ParameterDescriptor("zone", "string", required=False, default="",
                            description=_ZONE_DESCRIPTION_PREFIX
                            + "Only subjects whose box center lies inside the "
                              "zone are checked.",
                            examples=list(_ZONE_EXAMPLES)),
    ],
    mappings=_same_on_all_archs(executor_binding="object_association"),
    hardware_dependent=False,
)

EVENT_GATE = NodeTypeDescriptor(
    type_id="event_gate",
    category=CATEGORY_POST_PROCESSING,
    display_name="Event Gate",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        # The condition reuses the shared Condition_Language description and
        # examples (Requirement 15.1), prefixed with the dotted analytics
        # paths an upstream counter / association node contributes.
        ParameterDescriptor("condition", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="A run counts as true for this gate "
                                        "while this condition holds; dotted "
                                        "field paths reach an upstream "
                                        "analytics node's values, e.g. "
                                        "association.ppe.violations > 0 or "
                                        "counter.people.total > 5. "
                            + CONDITION_LANGUAGE_DESCRIPTION,
                            examples=list(CONDITION_EXAMPLES)),
        ParameterDescriptor("activate_after", "int", required=False,
                            default=DEFAULT_ACTIVATE_AFTER,
                            constraints={"min": 1, "max": 1000},
                            description="How many consecutive runs whose "
                                        "condition is true make the gate "
                                        "active (1-1000), e.g. 3. A condition "
                                        "that cannot be evaluated counts as "
                                        "false.",
                            examples=[3, 10]),
        ParameterDescriptor("clear_after", "int", required=False,
                            default=DEFAULT_CLEAR_AFTER,
                            constraints={"min": 1, "max": 1000},
                            description="How many consecutive runs whose "
                                        "condition is false make the gate "
                                        "inactive again (1-1000), e.g. 3.",
                            examples=[3, 10]),
        ParameterDescriptor("emit", "enum", required=False, default=DEFAULT_EMIT,
                            constraints={"values": list(EMIT_MODES)},
                            description="Which runs continue to the nodes "
                                        "downstream of the gate: on_activate "
                                        "only the run that activates it, "
                                        "on_change the activating and the "
                                        "clearing run, while_active every run "
                                        "while it is active.",
                            examples=list(EMIT_MODES)),
        ParameterDescriptor("repeat_interval_ms", "int", required=False, default=0,
                            constraints={"min": 0, "max": 86400000},
                            depends_on="emit=while_active",
                            description="While the gate is active, let a run "
                                        "through at most once per this many "
                                        "milliseconds (0-86400000), e.g. "
                                        "60000 for at most once a minute. 0 "
                                        "lets every active run through.",
                            examples=[0, 60000]),
    ],
    mappings=_same_on_all_archs(executor_binding="event_gate"),
    hardware_dependent=False,
)

# --------------------------------------------------------------------------
# Layout check node type (additive — car-assembly-check Requirement 5.1) —
# executor-level post-processing over a run's instance masks: each
# configured class's mask is compared with the polygon where that class
# must lie, and the verdict is written to the run metadata under
# layout.<nodeId>.
#
# An architecture-independent executor binding with no GStreamer element:
# the shared implementation lives in ``workflow_core.analytics.layout`` and
# runs identically on the device and in the test sandbox. Its condition
# example lives in the ``expected_regions`` description (the event_gate
# precedent above); CONDITION_EXAMPLES and CONDITION_LANGUAGE_DESCRIPTION
# are unchanged.
# --------------------------------------------------------------------------

LAYOUT_CHECK = NodeTypeDescriptor(
    type_id="layout_check",
    category=CATEGORY_POST_PROCESSING,
    display_name="Layout Check",
    inputs=[PortDescriptor("in", PORT_TYPE_INFERENCE_META)],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        ParameterDescriptor("expected_regions", "string", required=True, default=None,
                            constraints={"min_length": 2},
                            description="Where each class must lie when correctly placed: a JSON "
                                        "object mapping a detection label to a closed polygon of 3 "
                                        "to 64 [x, y] points in normalized frame coordinates (0 to "
                                        "1), one entry per class to check (1 to 10). A run passes "
                                        "when every listed class is detected exactly once and its "
                                        "mask overlaps its polygon with IoU >= min_iou. The verdict "
                                        "is written to the run metadata as layout.<nodeId>.pass "
                                        "with a per-class layout.<nodeId>.pieces.<label>.status; "
                                        "a downstream condition reads it by dotted path, e.g. "
                                        "layout.<nodeId>.pass == false.",
                            examples=['{"roof": [[0.3, 0.2], [0.7, 0.2], [0.7, 0.45], [0.3, 0.45]]}'],
                            multiline=True),
        ParameterDescriptor("min_iou", "float", required=False, default=0.7,
                            constraints={"min": 0.01, "max": 1.0},
                            description="Minimum IoU between a class's mask and its polygon for the "
                                        "piece to count as correctly placed (0.01 to 1), e.g. 0.7. "
                                        "Calibrate it from known-good runs; see the user guide.",
                            examples=[0.7, 0.6]),
        ParameterDescriptor("min_confidence", "float", required=False, default=0.5,
                            constraints={"min": 0.0, "max": 1.0},
                            description="Ignore detections whose confidence is below this value "
                                        "(0 to 1), e.g. 0.5.",
                            examples=[0.5]),
        ParameterDescriptor("min_outline_overlap", "float", required=False, default=0.1,
                            constraints={"min": 0.0, "max": 0.5},
                            description="Ignore a detection lying outside the car outline (the "
                                        "union of the expected regions): a detection counts only "
                                        "if at least this fraction of its mask lies inside it (0 "
                                        "to 0.5), e.g. 0.1. Ignored detections are listed under "
                                        "layout.<nodeId>.ignored and never fail the check; 0 "
                                        "counts every detection.",
                            examples=[0.1, 0.0]),
    ],
    mappings=_same_on_all_archs(executor_binding="layout_check"),
    hardware_dependent=False,
)

# --------------------------------------------------------------------------
# Nibbler inference node type (additive) — executor-level VLM/LLM inference
# through a Nibbler server that already runs and that the device can reach
# (Qwen4-35B-A3B or Mistral 5 Nano, OpenAI Chat Completions API). DDA does
# not host the model, so the node carries an address and a plain model name
# instead of a model registry reference, and it is offered on every device
# architecture.
#
# The defaults, the address pattern and the request itself live in
# ``workflow_core.nibbler_invocation``, which the LocalServer workflow
# engine runs through its vendored copy.
# --------------------------------------------------------------------------

NIBBLER_INFERENCE = NodeTypeDescriptor(
    type_id="nibbler_inference",
    category=CATEGORY_INFERENCE,
    display_name="Nibbler Inference",
    # The ports of llm_inference: the inspected frame, an optional reference
    # frame the model compares it against, and the answer as inference
    # metadata for downstream consumers.
    inputs=[
        PortDescriptor("in", PORT_TYPE_VIDEO_FRAMES),
        PortDescriptor("reference", PORT_TYPE_VIDEO_FRAMES),
    ],
    outputs=[PortDescriptor("out", PORT_TYPE_INFERENCE_META)],
    parameters=[
        ParameterDescriptor("base_url", "string", required=True,
                            default=NIBBLER_DEFAULT_BASE_URL,
                            constraints={"regex": NIBBLER_BASE_URL_REGEX, "max_length": 2048},
                            description="Address of the Nibbler server's OpenAI-style API, ending "
                                        "in /v1. Nibbler's own defaults are "
                                        "http://127.0.0.1:8085/v1 for Qwen4-35B-A3B and "
                                        "http://127.0.0.1:8086/v1 for Mistral 5 Nano, and the "
                                        "Nibbler app runs one of the two servers at a time. "
                                        "127.0.0.1 is the device itself; with DDA in WSL and "
                                        "mirrored networking it also reaches a server on the "
                                        "Windows host. For a server on another machine, turn on "
                                        "local network access in Nibbler and give that machine's "
                                        "IP address, e.g. http://192.168.1.50:8085/v1: a server "
                                        "without an API key answers only requests addressed by IP "
                                        "address or localhost. Needs a LocalServer built from the "
                                        "release in the Portal CHANGELOG entry \"Nibbler Inference "
                                        "workflow node\", or a later one: an older one skips the "
                                        "node and still shows it as successful, so the Portal "
                                        "packages a workflow with this node only for an "
                                        "architecture that has a LocalServer floor for the node "
                                        "and deploys it only to a device at or above that floor.",
                            examples=["http://127.0.0.1:8085/v1",
                                      "http://127.0.0.1:8086/v1",
                                      "http://192.168.1.50:8085/v1"]),
        # Free text, not a model registry reference (and therefore not named
        # ``modelName``): a new Nibbler model needs no catalog release. The
        # name has to be the one the server reports for itself: the node
        # compares the two and records an error when they differ, so an alias
        # the server does not report cannot be used.
        ParameterDescriptor("model", "string", required=True,
                            default=NIBBLER_DEFAULT_MODEL,
                            constraints={"min_length": 1, "regex": r"\S"},
                            description="Model name sent to the server: qwen4-35b-a3b-nibbler for "
                                        "Qwen4-35B-A3B, mistral-5-nano for Mistral 5 Nano. A "
                                        "Nibbler server answers whatever name it is sent, so the "
                                        "node compares the name the server reports with this one "
                                        "and records an error when they differ. That is how a "
                                        "base_url that points at the other model's server shows.",
                            examples=list(NIBBLER_MODEL_EXAMPLES)),
        # Only the path of the key file is a setting: the key itself never
        # enters the workflow definition, the compiled document or the Portal.
        ParameterDescriptor("api_key_file", "string", required=False, default="",
                            constraints={"max_length": 1024},
                            description="Optional path of a file on the device that holds the "
                                        "server's API key, e.g. /aws_dda/nibbler/api_key. Only "
                                        "the path is stored with the workflow: the key stays on "
                                        "the device, is read at each run and is sent as the "
                                        "request's Bearer token. Put the file on every device "
                                        "that runs the workflow, under /aws_dda so that "
                                        "LocalServer can read it, readable by root only. Empty "
                                        "sends no key, which is Nibbler's default.",
                            examples=["/aws_dda/nibbler/api_key"]),
        ParameterDescriptor("prompt_template", "string", required=True, default=None,
                            constraints={"min_length": 1},
                            description="Prompt sent to the model. {field} placeholders are "
                                        "replaced with values from the run metadata at execution "
                                        "time, e.g. {confidence}; a placeholder without a value "
                                        "fails the node before any request. In anomaly mode the "
                                        "executor appends the JSON-format instruction "
                                        '({"is_anomalous": true|false, "confidence": 0..1}). '
                                        "With send_images checked, the captured input frame is "
                                        "sent with the prompt, and the reference frame too when "
                                        "the reference port is connected.",
                            examples=["Describe any visible defect on the part in one sentence.",
                                      BEDROCK_DEFAULT_PROMPT],
                            multiline=True),
        ParameterDescriptor("system_prompt", "string", required=False, default="",
                            description="Optional system-role instructions sent ahead of the "
                                        "prompt, verbatim, with no {placeholder} rendering. "
                                        "Empty sends no system message.",
                            examples=["You are a meticulous visual quality "
                                      "inspector.\nAnswer concisely."],
                            multiline=True),
        # Off by default, as for llm_inference: absent means freeform.
        ParameterDescriptor("anomaly_mode", "bool", required=False, default=False,
                            constraints={},
                            description="Checked: anomaly mode. The executor appends the JSON "
                                        "instruction and the model's verdict (is_anomalous, "
                                        "confidence) drives downstream filters, conditionals and "
                                        "outputs; an answer that cannot be parsed is recorded as "
                                        "the node's error without failing the run. Unchecked "
                                        "(default): freeform mode. The prompt is sent as-is and "
                                        "the model's text is recorded in the run metadata at "
                                        "nibbler.{nodeId}.generated_text.",
                            examples=[True, False]),
        ParameterDescriptor("send_images", "bool", required=False, default=True,
                            constraints={},
                            description="Checked (default): the captured input frame, and the "
                                        "reference frame when the reference port is connected, "
                                        "are sent with the prompt. Unchecked: text only, for a "
                                        "model or server that takes no pictures (picture input "
                                        "is a server setting in Nibbler); the captured frames "
                                        "are not read.",
                            examples=[True, False]),
        ParameterDescriptor("max_image_dimension", "int", required=False, default=None,
                            constraints={"min": 1},
                            description="Optional maximum pixel dimension for the longer edge of "
                                        "captured frames sent to the model. Larger frames are "
                                        "downscaled (aspect preserved) before inference to cut "
                                        "image-token prefill cost; smaller frames are never "
                                        "upscaled. Empty sends frames unmodified.",
                            examples=[1024, 640]),
        # Thinking is high unless the node says otherwise, which is also the
        # servers' own default; off is the fast setting.
        ParameterDescriptor("reasoning_effort", "enum", required=False,
                            default=NIBBLER_DEFAULT_REASONING_EFFORT,
                            constraints={"values": list(NIBBLER_REASONING_EFFORTS)},
                            description="How much the model thinks before it answers: off, low, "
                                        "high (default) or xhigh. Each node has its own level. "
                                        "With thinking on, the model judges a short rule more "
                                        "reliably and takes longer to answer; off is the fast "
                                        "setting, for a prompt that spells the rule out or "
                                        "compares the frame with a reference frame. Thinking "
                                        "counts toward max_tokens, so raise max_tokens with "
                                        "xhigh. Mistral 5 Nano has no off: its server treats off "
                                        "as low.",
                            examples=["high", "off"]),
        ParameterDescriptor("max_tokens", "int", required=False,
                            default=NIBBLER_DEFAULT_MAX_TOKENS,
                            constraints={"min": 1},
                            description="Maximum tokens the model may generate, thinking "
                                        "included, e.g. 1024. A short verdict needs 20-30 tokens, "
                                        "and thinking adds a few hundred. When the budget is used "
                                        "up before the answer begins, the node records an error "
                                        "that says so.",
                            examples=[1024, 256]),
        ParameterDescriptor("temperature", "float", required=False, default=0.7,
                            constraints={"min": 0.0, "max": 2.0},
                            description="Sampling temperature between 0.0 (deterministic) and "
                                        "2.0 (most random), e.g. 0.7.",
                            examples=[0.7, 0.2]),
        ParameterDescriptor("top_p", "float", required=False, default=1.0,
                            constraints={"min_exclusive": 0.0, "max": 1.0},
                            description="Nucleus-sampling probability mass, greater than 0.0 and "
                                        "at most 1.0, e.g. 1.0.",
                            examples=[1.0, 0.9]),
        ParameterDescriptor("timeout_s", "int", required=False,
                            default=NIBBLER_DEFAULT_TIMEOUT_SEC,
                            constraints={"min": NIBBLER_MIN_TIMEOUT_SEC,
                                         "max": NIBBLER_MAX_TIMEOUT_SEC},
                            description="Seconds to wait for the server's answer (1-600), e.g. "
                                        "60. A server that does not accept the connection is "
                                        "reported after 5 seconds, whatever this value.",
                            examples=[60, 20]),
    ],
    # Executor-level realization (no GStreamer element), as for
    # llm_inference: the compiler emits a ``nibbler_inference`` executor
    # binding carrying the effective parameters; each fed VideoFrames input
    # branch gains the synthetic frame-capture sink chain and the binding
    # carries the per-port capture file paths (``capturePaths``: ``in`` plus
    # ``reference``, ``None`` when a port is unfed). The node stays
    # NON-opaque: frames keep flowing through to downstream pipeline
    # elements. One mapping per device architecture and no plugin
    # dependency: the LocalServer workflow engine makes the request with
    # the standard library. ``sim_nibbler_inference`` is the simulation
    # stub; a cloud test run invokes no model.
    mappings=[
        GstMapping(arch=arch, executor_binding="nibbler_inference")
        for arch in DEVICE_ARCHITECTURES
    ] + [
        GstMapping(arch=ARCH_SIM, executor_binding="sim_nibbler_inference"),
    ],
    # The node needs a Nibbler server the device can reach: simulation
    # compiles the sim stub above (Requirement 12.6).
    hardware_dependent=True,
)

# --------------------------------------------------------------------------
# Catalog access
# --------------------------------------------------------------------------

NODE_CATALOG = (
    CSI_CAMERA_SOURCE,
    ICAM_SOURCE,
    ARAVIS_CAMERA_SOURCE,
    FOLDER_SOURCE,
    DIGITAL_INPUT,
    DEWARP,
    ROTATE,
    CROP,
    FORMAT_CONVERT,
    CUSTOM_PYTHON_PREPROCESS,
    MODEL_INFERENCE,
    BEDROCK_INFERENCE,
    CUSTOM_PYTHON,
    INFERENCE_FILTER,
    CONDITIONAL,
    DIGITAL_OUTPUT,
    MQTT_PUBLISH,
    OPCUA_WRITE,
    CAPTURE,
    # Appended (additive — vllm-triton-inference Requirement 8.1): every
    # pre-existing descriptor keeps its position and content.
    LLM_INFERENCE,
    # Appended (additive — triggers-stage-and-unified-input Requirement 3.1):
    # every pre-existing descriptor keeps its position and content.
    UNIFIED_INPUT,
    # Appended (additive — trigger-activation-runtime Requirement 3.2):
    # every pre-existing descriptor keeps its position and content.
    MQTT_SUBSCRIBE,
    OPCUA_SUBSCRIBE,
    # Appended (additive — modbus-tcp-output Requirement 2.1): every
    # pre-existing descriptor keeps its position and content.
    MODBUS_WRITE,
    # Appended (additive — custom-python-source Requirement 11.4): every
    # pre-existing descriptor keeps its position and content.
    CUSTOM_PYTHON_SOURCE,
    # Appended (additive — workflow-manager-gaps Requirement 6.1): every
    # pre-existing descriptor keeps its position and content.
    METADATA,
    # Appended (additive — rtsp-rtmp-stream-cameras Requirement 1.7): every
    # pre-existing descriptor keeps its position and content.
    RTSP_CAMERA_SOURCE,
    RTMP_STREAM_SOURCE,
    # Appended (additive — rtsp-rtmp-stream-cameras Requirements 13.1, 14.1,
    # 15.1): every pre-existing descriptor keeps its position and content.
    DETECTION_COUNTER,
    OBJECT_ASSOCIATION,
    EVENT_GATE,
    # Appended (additive — s3 upload output node): every pre-existing
    # descriptor keeps its position and content.
    S3_UPLOAD,
    # Appended (additive — car-assembly-check Requirement 5.1): every
    # pre-existing descriptor keeps its position and content.
    LAYOUT_CHECK,
    # Appended (additive — nibbler inference node): every pre-existing
    # descriptor keeps its position and content.
    NIBBLER_INFERENCE,
)

_CATALOG_BY_ID = {descriptor.type_id: descriptor for descriptor in NODE_CATALOG}


def get_node_type(type_id: str) -> NodeTypeDescriptor | None:
    """Look up a node type descriptor by its type id, or None."""
    return _CATALOG_BY_ID.get(type_id)


def nodes_by_category() -> dict:
    """Catalog grouped by category, preserving catalog order — the shape
    the Node_Palette consumes (Requirement 1.1)."""
    grouped = {}
    for descriptor in NODE_CATALOG:
        grouped.setdefault(descriptor.category, []).append(descriptor)
    return grouped
