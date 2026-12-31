"""Unit tests for `workflow_core.stream_url` (Stream_URL rules).

Feature: rtsp-rtmp-stream-cameras, task 1.1. Deterministic companions to
the hypothesis properties of tasks 1.2 (Property 2) and 1.3 (Property 3):
they pin the constants, the problem codes, the message contract (name the
offending part, never echo its value), normalization, redaction and
`compose_connect_url`.

Requirements: 1.3, 2.1, 2.2, 6.1, 6.3, 10.6.
"""

import re
import time

import pytest

from workflow_core.stream_url import (
    DEFAULT_PORTS,
    SCHEMES_BY_NODE_TYPE,
    SCHEMES_BY_SOURCE_TYPE,
    SECRET_QUERY_PARAMETERS,
    STREAM_URL_PATTERN,
    StreamUrlProblem,
    check_stream_url,
    compose_connect_url,
    normalize_stream_url,
    redact,
)

RTSP_SCHEMES = SCHEMES_BY_NODE_TYPE["rtsp_camera_source"]
RTMP_SCHEMES = SCHEMES_BY_NODE_TYPE["rtmp_stream_source"]

VALID_RTSP_URLS = (
    "rtsp://192.168.1.64:554/Streaming/Channels/101",
    "rtsp://cam.local/live",
    "rtsp://cam.local",
    "rtsps://cam.local:322/live?profile=high&channel=1",
    "rtsp://[2001:db8::1]:554/live",
    "rtsp://[::1]/live",
    "rtsp://cam/live?keyframe=1",
    "rtsp://cam/pa@th",
)

VALID_RTMP_URLS = (
    "rtmp://media.local/live/line1",
    "rtmps://media.local:443/live/line1",
    "rtmp://10.0.0.5:1935/app",
)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


def test_scheme_maps_cover_both_node_and_source_types():
    assert SCHEMES_BY_NODE_TYPE == {
        "rtsp_camera_source": ("rtsp", "rtsps"),
        "rtmp_stream_source": ("rtmp", "rtmps"),
    }
    assert SCHEMES_BY_SOURCE_TYPE == {"RTSP": ("rtsp", "rtsps"), "RTMP": ("rtmp", "rtmps")}
    assert set(DEFAULT_PORTS) == {"rtsp", "rtsps", "rtmp", "rtmps"}
    assert DEFAULT_PORTS == {"rtsp": 554, "rtsps": 322, "rtmp": 1935, "rtmps": 443}


def test_secret_query_parameters_are_the_glossary_set():
    assert SECRET_QUERY_PARAMETERS == frozenset(
        {
            "password",
            "passwd",
            "pwd",
            "pass",
            "secret",
            "token",
            "key",
            "apikey",
            "api_key",
            "auth",
            "signature",
            "sig",
            "streamkey",
            "stream_key",
        }
    )
    assert all(name == name.lower() for name in SECRET_QUERY_PARAMETERS)


def test_stream_url_pattern_is_javascript_portable():
    # No named groups, lookaround, or unicode property classes: the
    # Portal frontend mirrors this pattern verbatim (Requirement 1.6).
    for unsupported in ("(?P<", "(?=", "(?!", "(?<", r"\p{", r"\A", r"\Z"):
        assert unsupported not in STREAM_URL_PATTERN
    re.compile(STREAM_URL_PATTERN)


# ---------------------------------------------------------------------------
# check_stream_url
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", VALID_RTSP_URLS)
def test_valid_rtsp_urls_are_accepted(url):
    assert check_stream_url(url, RTSP_SCHEMES) is None


@pytest.mark.parametrize("url", VALID_RTMP_URLS)
def test_valid_rtmp_urls_are_accepted(url):
    assert check_stream_url(url, RTMP_SCHEMES) is None


@pytest.mark.parametrize("url", VALID_RTSP_URLS + VALID_RTMP_URLS)
def test_every_accepted_url_matches_the_catalog_pattern(url):
    """Completeness: the checker is never looser than the catalog regex."""
    allowed = RTSP_SCHEMES if url.startswith("rtsp") else RTMP_SCHEMES
    assert check_stream_url(url, allowed) is None
    assert re.match(STREAM_URL_PATTERN, url) is not None


@pytest.mark.parametrize(
    "url,allowed,code",
    [
        ("rtmp://media.local/live/line1", RTSP_SCHEMES, "scheme_not_allowed"),
        ("rtsp://cam.local/live", RTMP_SCHEMES, "scheme_not_allowed"),
        ("http://cam.local/live", RTSP_SCHEMES, "scheme_not_allowed"),
        ("rtsp://user:pass@cam.local/live", RTSP_SCHEMES, "user_info"),
        ("rtmp://user@media.local/live", RTMP_SCHEMES, "user_info"),
        ("rtsp://cam.local/live?password=hunter2", RTSP_SCHEMES, "secret_query_parameter"),
        ("rtsp://cam.local/live?Token=abc", RTSP_SCHEMES, "secret_query_parameter"),
        ("rtmp://media.local/live?streamkey=abc", RTMP_SCHEMES, "secret_query_parameter"),
        ("rtsp://:554/live", RTSP_SCHEMES, "no_host"),
        ("rtsp://", RTSP_SCHEMES, "no_host"),
        ("RTSP://cam.local/live", RTSP_SCHEMES, "invalid_url"),
        ("rtsp://cam.local/live#frag", RTSP_SCHEMES, "invalid_url"),
        ("rtsp://cam.local/li ve", RTSP_SCHEMES, "invalid_url"),
        ("cam.local/live", RTSP_SCHEMES, "invalid_url"),
        ("", RTSP_SCHEMES, "invalid_url"),
        ("   ", RTSP_SCHEMES, "invalid_url"),
        (None, RTSP_SCHEMES, "invalid_url"),
        (12, RTSP_SCHEMES, "invalid_url"),
    ],
)
def test_rejected_urls_report_the_expected_code(url, allowed, code):
    problem = check_stream_url(url, allowed)
    assert isinstance(problem, StreamUrlProblem)
    assert problem.code == code
    assert problem.message


def test_scheme_problem_names_the_accepted_schemes():
    problem = check_stream_url("http://cam.local/live", RTSP_SCHEMES)
    assert "rtsp" in problem.message and "rtsps" in problem.message


def test_secret_query_problem_names_the_parameter_but_not_its_value():
    problem = check_stream_url("rtsp://cam.local/live?Token=sup3rs3cret", RTSP_SCHEMES)
    assert problem.code == "secret_query_parameter"
    assert "Token" in problem.message
    assert "sup3rs3cret" not in problem.message


def test_user_info_problem_never_echoes_the_credentials():
    problem = check_stream_url("rtsp://admin:sup3rs3cret@cam.local/live", RTSP_SCHEMES)
    assert problem.code == "user_info"
    assert "sup3rs3cret" not in problem.message
    assert "admin" not in problem.message


def test_secret_parameter_names_match_case_insensitively_as_whole_tokens():
    for name in sorted(SECRET_QUERY_PARAMETERS):
        url = "rtsp://cam.local/live?{0}=v".format(name.upper())
        assert check_stream_url(url, RTSP_SCHEMES).code == "secret_query_parameter"
    # A parameter that merely contains a secret name is not secret.
    assert check_stream_url("rtsp://cam.local/live?keyframe=1", RTSP_SCHEMES) is None
    assert check_stream_url("rtsp://cam.local/live?passthrough=1", RTSP_SCHEMES) is None


def test_allowed_schemes_accepts_any_iterable_case():
    assert check_stream_url("rtsp://cam/live", ["RTSP"]) is None
    assert check_stream_url("rtsp://cam/live", "rtsp") is None
    assert check_stream_url("rtsp://cam/live", ()).code == "scheme_not_allowed"


# ---------------------------------------------------------------------------
# normalize_stream_url (Requirement 10.6)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url,expected",
    [
        ("RTSP://CAM.Local:554/Live?a=B", "rtsp://cam.local/Live?a=B"),
        ("rtsp://cam:554/x", "rtsp://cam/x"),
        ("rtsps://cam:322/x", "rtsps://cam/x"),
        ("rtmp://Cam:1935/x", "rtmp://cam/x"),
        ("rtmps://cam:443/x", "rtmps://cam/x"),
        ("rtsp://cam:1935/x", "rtsp://cam:1935/x"),
        ("rtsp://[2001:DB8::1]:554/x", "rtsp://[2001:db8::1]/x"),
        ("rtsp://cam:/x", "rtsp://cam/x"),
        ("  rtsp://cam/x  ", "rtsp://cam/x"),
        ("not a url", "not a url"),
    ],
)
def test_normalization_lowercases_and_drops_default_ports(url, expected):
    assert normalize_stream_url(url) == expected


def test_normalization_keeps_path_and_query_byte_for_byte():
    url = "rtsp://cam/Streaming/Channels/101?Profile=High&x=%2F"
    assert normalize_stream_url(url) == url


def test_normalization_is_idempotent_and_total():
    for url in VALID_RTSP_URLS + VALID_RTMP_URLS + ("nope", "", "rtsp://"):
        once = normalize_stream_url(url)
        assert normalize_stream_url(once) == once


def test_same_camera_iff_equal_normal_forms():
    assert normalize_stream_url("RTSP://Cam.Local:554/live") == normalize_stream_url(
        "rtsp://cam.local/live"
    )
    assert normalize_stream_url("rtsp://cam.local/live") != normalize_stream_url(
        "rtsp://cam.local/live2"
    )


# ---------------------------------------------------------------------------
# redact (Requirements 6.1, 6.3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "connecting to rtsp://admin:s3cr3tpw@cam.local:554/live",
            "connecting to rtsp://***@cam.local:554/live",
        ),
        ("rtmp://user@media/live", "rtmp://***@media/live"),
        ("rtsp://a@b@host/live", "rtsp://***@host/live"),
        ("rtmp://media/live?streamkey=abcdef&x=1", "rtmp://media/live?streamkey=***&x=1"),
        ("password=hunter2", "password=***"),
        ("TOKEN=abc", "TOKEN=***"),
        ('password="hunter2"', 'password="***"'),
        # Secret-free text is preserved byte for byte.
        ("password=", "password="),
        ("rtsp://host/live and mail user@example.com", "rtsp://host/live and mail user@example.com"),
        ("keyframe=1 passthrough=2", "keyframe=1 passthrough=2"),
        ("plain text with no secrets at all", "plain text with no secrets at all"),
    ],
)
def test_redaction_masks_url_and_query_secrets(text, expected):
    assert redact(text) == expected


def test_redaction_masks_credential_literals_longest_first():
    secrets = ["s3cr3tpw", "s3cr3t"]
    assert redact("user s3cr3tpw and s3cr3t", secrets) == "user *** and ***"


def test_redaction_ignores_short_literals():
    assert redact("the cat sat", ["cat"]) == "the cat sat"


def test_redaction_is_idempotent():
    secrets = ["s3cr3tpw", "abcdef1234"]
    for text in (
        "rtsp://admin:s3cr3tpw@cam/live?token=abcdef1234",
        'password="s3cr3tpw" pwd=abcdef1234',
        "nothing to see here",
    ):
        once = redact(text, secrets)
        assert redact(once, secrets) == once
        assert "s3cr3tpw" not in once
        assert "abcdef1234" not in once


def test_redaction_is_total():
    assert redact("") == ""
    assert redact(None) is None
    assert redact(7) == 7


@pytest.mark.parametrize(
    "text,expected",
    [
        # An empty 'password=' takes the next word as its value. The word
        # ends with a parameter name, whose own value lies past the word:
        # after a '=' with spaces around it,
        (
            "password= rtsp://gate-camera.example/live?api_key = made-up-key-0000",
            "password= *** = ***",
        ),
        # after a '=' that a space follows,
        (
            "password= rtsp://gate-camera.example/live?api_key= made-up-key-0000",
            "password= *** ***",
        ),
        # or quoted, right after the '='.
        (
            'password= rtsp://gate-camera.example/live?api_key="made-up-key-0000"',
            'password= ***"***"',
        ),
        # The value past the word can end with a parameter name in turn.
        ("password= key = token = made-up-key-0000", "password= *** = *** = ***"),
        # A word that ends with no parameter name, or with a name that no
        # value follows, is masked as before.
        ("password= rtsp://gate-camera.example/live?keyframe = 30", "password= *** = 30"),
        ("password= rtsp://gate-camera.example/live?api_key = ", "password= *** = "),
        # A stray quote after the empty 'password=' opens a quoted value
        # that ends with the name and its '='. Its closing quote opens the
        # name's own quoted value, and the two values are masked as one.
        (
            'password= " see rtsp://gate-camera.example/live?api_key="made-up-key-0000"',
            'password= "***"',
        ),
        (
            "password= ' see rtsp://gate-camera.example/live?api_key = 'made-up-key-0000'",
            "password= '***'",
        ),
        # A quoted value whose closing quote opens no value is masked as
        # before.
        (
            'password= " see rtsp://gate-camera.example/live?api_key=" for the stream',
            'password= "***" for the stream',
        ),
    ],
)
def test_redaction_masks_the_value_of_a_name_that_ends_another_value(text, expected):
    """A value that ends with a parameter name does not hide that name's value.

    ``password= rtsp://gate-camera.example/live?api_key = v`` reads two
    ways: ``password`` with the value
    ``rtsp://gate-camera.example/live?api_key``, or an empty ``password=``
    and a URL whose ``api_key`` is ``v``. Both values are masked.
    """
    assert redact(text) == expected
    assert redact(expected) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        # A scheme begins at the first letter of its run of scheme characters;
        # digits, '+', '.' and '-' before that letter stay as they are.
        ("1rtsp://user:pw@host/live", "1rtsp://***@host/live"),
        ("10.0.0.5.rtsp://user:pw@host", "10.0.0.5.rtsp://***@host"),
        ("-rtsp://user:pw@host/live", "-rtsp://***@host/live"),
        ("9-9.9+a://user@host", "9-9.9+a://***@host"),
        # A URL glued to the text before it.
        ("url=rtsp://user:pw@host/live", "url=rtsp://***@host/live"),
        ("xrtsp://user:pw@host/live", "xrtsp://***@host/live"),
        ("see_rtsp://user:pw@host", "see_rtsp://***@host"),
        # Schemes that hold '+', '.', '-' and digits.
        ("svn+ssh://user@host/repo", "svn+ssh://***@host/repo"),
        ("a.b-c+d1://u@h", "a.b-c+d1://***@h"),
        # Two URLs, the second right behind the first one's '@'.
        ("rtsp://a@rtsp://b@host/live", "rtsp://***@rtsp://***@host/live"),
        ("a://b://c@d", "a://b://***@d"),
        # User information that is '@' itself.
        ("rtsp://@@host", "rtsp://***@host"),
        # No letter before '://' is no scheme, and nothing is masked.
        ("123://user@host", "123://user@host"),
        ("+.-://user@host", "+.-://user@host"),
        ("://user@host", "://user@host"),
    ],
)
def test_redaction_finds_the_scheme_at_the_first_letter_of_its_run(text, expected):
    assert redact(text) == expected


#: Length of the long texts below, in characters.
_LONG = 32000

#: CPU seconds that one ``redact`` of such a text may take. The rule for
#: URL user information reads a run of scheme characters a fixed number
#: of times; when it tried a scheme from every letter of a run, its time
#: grew with the square of the run's length. The bound lies well above
#: the one and well below the other. The time is the calling thread's CPU
#: time, which does not grow while the thread waits for a busy machine.
_CPU_SECONDS_ALLOWED = 0.25

_RUN = "A" * _LONG
_HALF_RUN = "A" * (_LONG // 2)

_LONG_TEXTS = [
    ("a run of letters", _RUN, _RUN),
    (
        "a run of letters, digits, '+', '.' and '-'",
        "aB3+.-" * (_LONG // 6),
        "aB3+.-" * (_LONG // 6),
    ),
    (
        "a run of hexadecimal digits",
        "0123456789abcdef" * (_LONG // 16),
        "0123456789abcdef" * (_LONG // 16),
    ),
    (
        "a run that ends in '://', before an authority without '@'",
        _HALF_RUN + "://" + _HALF_RUN,
        _HALF_RUN + "://" + _HALF_RUN,
    ),
    (
        "a run, then a URL with user information",
        _RUN + " rtsp://admin:s3cr3tpw@cam.local:554/live",
        _RUN + " rtsp://***@cam.local:554/live",
    ),
    (
        "a run that is the scheme of a URL with user information",
        _RUN + "://admin:s3cr3tpw@cam.local/live",
        _RUN + "://***@cam.local/live",
    ),
]


@pytest.mark.parametrize(
    "text,expected",
    [(text, expected) for _name, text, expected in _LONG_TEXTS],
    ids=[name for name, _text, _expected in _LONG_TEXTS],
)
def test_redaction_of_a_long_text_stays_within_the_cpu_time_bound(text, expected):
    """``redact`` masks a long text as it masks a short one, and stays
    within the bound on its CPU time.

    Up to three tries, so that one slow try (a garbage collection inside
    the call, say) does not fail the test; the fastest one counts.
    """
    measured = []
    for _try in range(3):
        began = time.thread_time()
        result = redact(text)
        measured.append(time.thread_time() - began)
        assert result == expected
        if measured[-1] < _CPU_SECONDS_ALLOWED:
            break
    assert min(measured) < _CPU_SECONDS_ALLOWED, measured


# ---------------------------------------------------------------------------
# compose_connect_url (Stream_Worker only)
# ---------------------------------------------------------------------------


def test_rtsp_connect_url_is_the_stream_url_unchanged():
    assert compose_connect_url("rtsp://cam/live", None, "admin", "pw", "RTSP") == "rtsp://cam/live"


def test_rtsp_connect_url_appends_the_secret_suffix():
    assert (
        compose_connect_url("rtsp://cam/live", "?auth=tok", "admin", "pw", "RTSP")
        == "rtsp://cam/live?auth=tok"
    )


def test_rtmp_connect_url_inserts_encoded_user_info():
    assert (
        compose_connect_url("rtmp://media/live/l1", None, "user name", "p@ss/word", "RTMP")
        == "rtmp://user%20name:p%40ss%2Fword@media/live/l1"
    )
    assert (
        compose_connect_url("rtmp://media/live/l1", None, "user", None, "RTMP")
        == "rtmp://user@media/live/l1"
    )
    assert compose_connect_url("rtmp://media/live/l1", None, None, None, "RTMP") == (
        "rtmp://media/live/l1"
    )


def test_rtmp_connect_url_appends_the_secret_suffix_as_one_query():
    assert (
        compose_connect_url("rtmp://media/live/l1?x=1", "?token=abc", None, None, "rtmp")
        == "rtmp://media/live/l1?x=1&token=abc"
    )
    assert (
        compose_connect_url("rtmp://media/live/l1", "/streamkey", None, None, "RTMP")
        == "rtmp://media/live/l1/streamkey"
    )


def test_compose_connect_url_rejects_unknown_protocol_and_malformed_url():
    with pytest.raises(ValueError):
        compose_connect_url("rtmp://media/x", None, None, None, "SRT")
    with pytest.raises(ValueError):
        compose_connect_url("not-a-url", None, None, None, "RTMP")


@pytest.mark.parametrize("port", ["\u00b2", "\u0663", "\uff15\uff15\uff14", "5\u00b2"])
def test_a_port_of_non_ascii_digits_is_rejected(port):
    """``str.isdigit`` is true for '²', '٣' and fullwidth digits, which no
    stream client takes as a port; only ASCII digits are a port."""
    url = "rtsp://10.0.0.5:{0}/live".format(port)
    problem = check_stream_url(url, ("rtsp",))
    assert problem is not None and problem.code == "invalid_url"
    # normalize_stream_url stays total on such input (int('²') raises).
    assert normalize_stream_url(url) == url
