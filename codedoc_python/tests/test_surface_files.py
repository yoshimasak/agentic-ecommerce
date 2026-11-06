"""Adapted surface files: .env.example, sample_prompt.txt, the Dockerfiles."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _env_example() -> dict[str, str | None]:
    """KEY -> value for set keys, None for keys shown commented out."""
    out: dict[str, str | None] = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^(#\s*)?([A-Z][A-Z0-9_]+)=(.*)$", line.strip())
        if m:
            out[m.group(2)] = None if m.group(1) else m.group(3)
    return out


def test_env_example_lists_every_key_config_reads():
    src = (ROOT / "graph_generator" / "config.py").read_text(encoding="utf-8")
    keys = set(re.findall(
        r'(?:_env(?:_int|_opt)?|os\.environ\.get|os\.getenv)\(\s*"([A-Z][A-Z0-9_]+)"', src))
    assert keys and keys <= set(_env_example())


@pytest.mark.parametrize("key, value", [
    ("GOOGLE_GENAI_USE_VERTEXAI", "true"), ("SPANNER_INSTANCE", "codedoc-instance"),
    ("SPANNER_DATABASE", "codedoc-python"), ("GRAPH_NAME", "code_graph_a"),
    ("PY_LSP_COMMAND", "pyright-langserver --stdio"), ("PY_LSP_INDEX_TIMEOUT", "300"),
    ("PY_LSP_REQUEST_TIMEOUT", "15"), ("PY_LSP_MAX_SESSIONS", "2"), ("PY_LSP_PLATFORM", "Linux"),
    ("PY_ENV_PROVISION", "0"), ("POSSIBLY_CALLS_MAX_CANDIDATES", "5"),
    ("GOOGLE_CLOUD_PROJECT", None), ("PY_LSP_PYTHON_VERSION", None), ("PY_ENV_INTERPRETER", None),
    ("PY_ENV_UNITS", None), ("PEER_REPOS", None),
])
def test_env_example_values_follow_spec(key, value):
    assert _env_example()[key] == value


@pytest.mark.parametrize("stale", ["INTELEPHENSE_PATH", "LSP_INDEX_TIMEOUT", "LSP_REQUEST_TIMEOUT",
                                   "INCLUDE_VENDOR", "codedoc-db", "development-459201",
                                   "claude-cws-498905"])
def test_env_example_has_no_php_leftovers(stale):
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert not re.search(rf"(?<![A-Z_]){re.escape(stale)}", text)


def test_sample_prompt_asks_python_questions_in_japanese():
    lines = [l for l in (ROOT / "sample_prompt.txt").read_text(encoding="utf-8").splitlines()
             if l.strip()]
    assert len(lines) >= 5
    assert all(re.search(r"[぀-ヿ一-鿿]", l) for l in lines)
    text = "\n".join(lines)
    assert ".py" in text and "FeeCalculator" in text
    assert not re.search(r"\.php|Controller|Table\.php", text)


def test_dockerfile_copies_existing_sources_and_bakes_no_env():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    built = {"output_docs_pipeline", "webapp/frontend/dist"}
    for src in re.findall(r"^COPY\s+(\S+)\s+\S+", text, re.MULTILINE):
        assert src in built or (ROOT / src).exists(), src
    assert ".env" not in re.sub(r"#.*", "", text)


def test_webapp_image_ships_the_skill_its_agent_loads():
    # .dockerignore leaves .claude/ out of the build context; the image takes the
    # identical .agents/ copy and puts it where graph_query_agent/config.py looks.
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^COPY \.agents/skills/gql \./\.claude/skills/gql$", text, re.MULTILINE)
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert ".claude/" in ignore and ignore[-1] == "!.agents/skills/gql/**"
    requirements = (ROOT / "webapp" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    assert "google-adk==1.29.0" in requirements


def test_webapp_pins_follow_the_root_freeze():
    # The image installs webapp/requirements.txt; the suite runs on the root freeze.
    # A webapp pin that drifts from it can make the image unresolvable (ADK 1.29
    # needs fastapi>=0.124.1).
    def pins(path):
        out = {}
        for line in (ROOT / path).read_text(encoding="utf-8").splitlines():
            m = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==(\S+)$", line.strip())
            if m:
                out[m.group(1).lower().replace("_", "-")] = m.group(2)
        return out
    webapp, root = pins("webapp/requirements.txt"), pins("requirements.txt")
    assert webapp and all(webapp[name] == root[name] for name in webapp), (webapp, root)


def test_webapp_image_runs_the_webapp_with_vertex():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ENV GOOGLE_GENAI_USE_VERTEXAI=true" in text
    assert "development-459201" not in text
    assert re.search(r"^CMD .*uvicorn webapp\.main:app", text, re.MULTILINE)
