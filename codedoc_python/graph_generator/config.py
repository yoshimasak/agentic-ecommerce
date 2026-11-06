"""Central configuration — all settings loaded from .env with sensible defaults."""

import os

from dotenv import load_dotenv
load_dotenv()


def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _env_int(key: str, default: int) -> int:
    return int(os.environ.get(key, str(default)))


def _env_opt(key: str) -> str | None:
    """An optional setting: unset and empty both mean None."""
    value = os.environ.get(key, "").strip()
    return value or None


# ── Google Cloud ──────────────────────────────────────────────
# No default project: when GOOGLE_CLOUD_PROJECT is unset, the Google client
# libraries use the ADC / gcloud default project, and the commands print it.
GCP_PROJECT = _env_opt("GOOGLE_CLOUD_PROJECT")
GCP_REGION = _env("GOOGLE_CLOUD_LOCATION", "global")

# ── Gemini ────────────────────────────────────────────────────
MODEL = _env("GEMINI_MODEL", "gemini-3.5-flash")
GEMINI_CONCURRENCY = _env_int("GEMINI_CONCURRENCY", 100)
# Output token cap. Topic-summary docs (Mermaid + tables) are large, and Gemini-3
# thinking also draws from this budget — too low yields empty responses. It's a
# cap (you only pay for tokens actually produced), so keep it generous.
MAX_OUTPUT_TOKENS = _env_int("MAX_OUTPUT_TOKENS", 8192)

# ── Spanner Graph ─────────────────────────────────────────────
SPANNER_INSTANCE = _env("SPANNER_INSTANCE", "codedoc-instance")
SPANNER_DATABASE = _env("SPANNER_DATABASE", "codedoc-python")
GRAPH_NAME_DEFAULT = "code_graph_a"     # the skills' recipes name this graph
GRAPH_NAME = _env("GRAPH_NAME", GRAPH_NAME_DEFAULT)
ID_PREFIX = _env("ID_PREFIX", "a")
SPANNER_BATCH_SIZE = 5000

# ── Embeddings ────────────────────────────────────────────────
# Phase 10 embeds Files/Classes/Modules with EMBED_MODEL at EMBED_LOCATION. `setup
# spanner` registers HISTORY_EMBED_MODEL (at EMBED_LOCATION) as the Spanner model
# HistoryEmbedding, which `history` and the graph's readers call through ML.PREDICT.
EMBED_MODEL = _env("EMBED_MODEL", "text-embedding-005")
EMBED_LOCATION = _env("EMBED_LOCATION", "us-central1")
EMBED_BATCH_SIZE = 20
EMBED_CONCURRENCY = _env_int("EMBED_CONCURRENCY", 20)
HISTORY_EMBED_MODEL = _env("HISTORY_EMBED_MODEL", "text-multilingual-embedding-002")

# ── Output ────────────────────────────────────────────────────
OUTPUT_DIR = _env("OUTPUT_DIR", "output_docs_pipeline")

# ── pyright resolution (Phase 1.6) ────────────────────────────
PY_LSP_COMMAND = _env("PY_LSP_COMMAND", "pyright-langserver --stdio")
PY_LSP_INDEX_TIMEOUT = _env_int("PY_LSP_INDEX_TIMEOUT", 300)      # seconds
PY_LSP_REQUEST_TIMEOUT = _env_int("PY_LSP_REQUEST_TIMEOUT", 15)   # seconds
PY_LSP_MAX_SESSIONS = _env_int("PY_LSP_MAX_SESSIONS", 2)
# Unset: the unit's interpreter version, else the requires-python floor, else
# 3.12. Only this setting or a real interpreter makes the version "known" (G3).
PY_LSP_PYTHON_VERSION = _env_opt("PY_LSP_PYTHON_VERSION")
PY_LSP_PLATFORM = _env("PY_LSP_PLATFORM", "Linux")

# Unresolved/ambiguous calls become PossiblyCalls edges only when the
# candidate count stays at or below this cap.
POSSIBLY_CALLS_MAX_CANDIDATES = _env_int("POSSIBLY_CALLS_MAX_CANDIDATES", 5)

# ── Environments and peers ────────────────────────────────────
PY_ENV_INTERPRETER = _env_opt("PY_ENV_INTERPRETER")   # env prefix used for every unit
PY_ENV_UNITS = _env_opt("PY_ENV_UNITS")               # units manifest path (spec §3.8)
PY_ENV_PROVISION = _env("PY_ENV_PROVISION", "0").strip() == "1"
PEER_REPOS = _env_opt("PEER_REPOS")                   # "[name=]path" entries joined by os.pathsep

# ── GitHub ────────────────────────────────────────────────────
# Optional: `history` reads the GitHub API only with a token; without one it writes git's rows.
GITHUB_TOKEN = _env_opt("GITHUB_TOKEN")

# ── File scanning ─────────────────────────────────────────────
# `.pyi` stubs are never scanned (spec §4.4).
SOURCE_EXTENSIONS = {".py"}

# Directory names never descended into. Any name starting with "." is skipped
# too (is_skip_dir), and so is a directory holding pyvenv.cfg or conda-meta/
# (an environment; see pipeline.phase1_scan).
SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "__pycache__",
    "build", "dist", ".tox", ".nox", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", "node_modules", "site-packages", "__pypackages__", ".eggs",
}
SKIP_DIR_SUFFIXES = (".egg-info",)


def is_skip_dir(name: str) -> bool:
    """True for a directory name the scanner never enters."""
    return name in SKIP_DIRS or name.startswith(".") or name.endswith(SKIP_DIR_SUFFIXES)
