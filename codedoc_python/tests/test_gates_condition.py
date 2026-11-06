"""decide_condition: the live branch of TYPE_CHECKING, platform and version tests (spec §5.7)."""
import pytest

from graph_generator.py_gates import decide_condition


@pytest.mark.parametrize("text, known, platform, expected", [
    ("TYPE_CHECKING", True, "Linux", False),
    ("typing.TYPE_CHECKING", False, "Linux", False),
    ('sys.platform == "win32"', True, "Linux", False),
    ('sys.platform == "linux"', False, "Linux", True),
    ('sys.platform != "win32"', True, "Linux", True),
    ('"win32" == sys.platform', True, "Linux", False),
    ('sys.platform == "win32"', True, "Windows", True),
    ('sys.platform.startswith("linux")', True, "Linux", True),
    ('sys.platform.startswith(("win", "cygwin"))', True, "Linux", False),
    ('sys.platform in ("linux", "darwin")', True, "Darwin", True),
    ('os.name == "nt"', True, "Linux", False),
    ('os.name == "posix"', True, "Darwin", True),
    ('os.name != "nt"', True, "Windows", False),
    ("sys.version_info >= (3, 11)", True, "Linux", True),
    ("sys.version_info < (3, 12)", True, "Linux", False),
    ("sys.version_info >= (3, 12)", True, "Linux", True),
    ("(3, 11) <= sys.version_info", True, "Linux", True),
    ("sys.version_info[0] == 3", True, "Linux", True),
    ("sys.version_info[0] >= 4", True, "Linux", False),
    ("sys.version_info[:2] == (3, 12)", True, "Linux", True),
    ("sys.version_info[:2] < (3, 8)", True, "Linux", False),
    ("sys.version_info[:3] >= (3, 11, 4)", True, "Linux", True),
    ("sys.version_info[:3] >= (3, 12, 1)", True, "Linux", None),
    ("sys.version_info >= (3, 11)", False, "Linux", None),
    ("sys.version_info[0] == 3", False, "Linux", None),
    ("sys.version_info[1] >= 8", True, "Linux", None),
    ("sys.version_info.major == 3", True, "Linux", None),
    ("(3, 8) <= sys.version_info < (3, 13)", True, "Linux", None),
    ("not TYPE_CHECKING", True, "Linux", None),
    ('sys.platform == "win32" or os.name == "nt"', True, "Linux", None),
    ('sys.platform == "linux"', True, "Plan9", None),
    ("sys.platform.startswith(PREFIX)", True, "Linux", None),
    ("DEBUG", True, "Linux", None),
    ("if x:", True, "Linux", None),
])
def test_decide_condition(text, known, platform, expected):
    assert decide_condition(text, version="3.12", version_known=known,
                            platform=platform) is expected


def test_decide_condition_uses_a_known_micro_version():
    assert decide_condition("sys.version_info[:3] >= (3, 12, 1)", version="3.12.4",
                            version_known=True, platform="Linux") is True
