"""Shared pytest fixtures and fakes for the graph_generator test suite.

The pipeline's three external services — Vertex Gemini (google.genai), Cloud
Spanner, and Vertex embeddings — are replaced with in-process fakes so every
phase runs locally with no GCP. The fakes are deliberately small: they record
what the pipeline sends and return programmable responses.
"""

from __future__ import annotations

import os
import sys
import types

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ═══════════════════════════════════════════════════════════════════
# Fake google.genai client
# ═══════════════════════════════════════════════════════════════════


class _FakeResponse:
    def __init__(self, text: str, finish_reason=None):
        self._text = text
        if finish_reason is not None:
            cand = types.SimpleNamespace(finish_reason=finish_reason)
            self.candidates = [cand]
        else:
            self.candidates = []

    @property
    def text(self):
        return self._text


def default_responder(model: str, contents: str, config) -> str:
    """Return content shaped for whichever phase issued the prompt."""
    p = contents if isinstance(contents, str) else str(contents)
    wants_json = ("JSON形式" in p or "JSON配列" in p or "valid JSON" in p
                  or "ONLY valid JSON" in p)
    is_topic = "モジュール" in p or "トピック" in p

    if wants_json and is_topic:
        return ('[{"name":"サンプルモジュール",'
                '"linked_files":["fee.py"],'
                '"subtopics":[{"name":"サブ","linked_files":["fee.py"]}]}]')
    return "これはテスト用の日本語要約です。ファイルの目的を説明します。"


class _FakeModels:
    def __init__(self, owner):
        self._owner = owner

    async def generate_content(self, model=None, contents=None, config=None):
        self._owner.calls += 1
        responder = self._owner.responder
        result = responder(model, contents, config)
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, _FakeResponse):
            return result
        return _FakeResponse(result)


class FakeGenaiClient:
    """Stand-in for genai.Client with an async aio.models.generate_content.

    `responder(model, contents, config)` may return a str, a `_FakeResponse`,
    or an Exception instance (which is raised — for testing retry/backoff).
    Pass a list to `script` to return/raise successive items per call.
    """

    def __init__(self, responder=default_responder, script=None):
        if script is not None:
            it = iter(script)

            def _scripted(model, contents, config):
                try:
                    return next(it)
                except StopIteration:
                    return default_responder(model, contents, config)
            responder = _scripted
        self.responder = responder
        self.calls = 0
        self.aio = types.SimpleNamespace(models=_FakeModels(self))


# ═══════════════════════════════════════════════════════════════════
# Fake Cloud Spanner database
# ═══════════════════════════════════════════════════════════════════


class _FakeBatch:
    def __init__(self, db):
        self._db = db

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def insert_or_update(self, table, columns, values):
        self._db.mutations.setdefault(table, []).extend(values)
        self._db.columns[table] = columns

    def update(self, table, columns, values):
        self._db.updates.setdefault(table, []).extend(values)

    def delete(self, table, keyset):
        self._db.deletes.append((table, keyset))


class _FakeSnapshot:
    def __init__(self, db):
        self._db = db

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute_sql(self, sql, params=None, param_types=None):
        return self._db.sql_result(sql, params)


class _FakeTransaction:
    def __init__(self, db):
        self._db = db

    def execute_update(self, dml, params=None, param_types=None):
        self._db.dml.append((dml, params))
        return 0


class FakeSpannerDb:
    """Records mutations, deletes, partitioned DML and the DML of read-write
    transactions; returns canned rows for snapshot queries."""

    def __init__(self, sql_rows=None):
        self.mutations: dict[str, list] = {}
        self.updates: dict[str, list] = {}
        self.columns: dict[str, list] = {}
        self.deletes: list[tuple] = []           # (table, KeySet), one per batch.delete call
        self.partitioned_dml: list[tuple] = []   # (sql, params, param_types), one per call
        self.dml: list[tuple] = []               # (sql, params), one per execute_update call
        self._sql_rows = sql_rows or {}

    def batch(self):
        return _FakeBatch(self)

    def snapshot(self):
        return _FakeSnapshot(self)

    def execute_partitioned_dml(self, sql, params=None, param_types=None):
        self.partitioned_dml.append((sql, params, param_types))
        return 0

    def run_in_transaction(self, fn):
        """fn(transaction) once, like Database.run_in_transaction without an abort;
        the fake transaction's execute_update records (sql, params) and returns 0."""
        return fn(_FakeTransaction(self))

    def sql_result(self, sql, params):
        for marker, rows in self._sql_rows.items():
            if marker in sql:
                return list(rows)
        return [[0]]  # default COUNT(*)


# ═══════════════════════════════════════════════════════════════════
# Fixtures
# ═══════════════════════════════════════════════════════════════════


@pytest.fixture
def out_dir(tmp_path, monkeypatch):
    """Point config.OUTPUT_DIR at an isolated tmp dir for the duration."""
    from graph_generator import config
    d = tmp_path / "out"
    d.mkdir()
    monkeypatch.setattr(config, "OUTPUT_DIR", str(d))
    return str(d)


@pytest.fixture
def fake_genai():
    return FakeGenaiClient()


@pytest.fixture
def fake_spanner(monkeypatch):
    """Install a FakeSpannerDb as pipeline._get_spanner_db()'s return."""
    from graph_generator import pipeline
    db = FakeSpannerDb()
    monkeypatch.setattr(pipeline, "_get_spanner_db", lambda: db)
    return db


@pytest.fixture
def fake_vertexai(monkeypatch):
    """Inject fake vertexai + vertexai.language_models into sys.modules so
    Phase 10's function-local imports resolve to programmable embeddings. The
    returned dict counts get_embeddings calls ("n") and records the keyword
    arguments of each vertexai.init ("init") and each model name ("models")."""
    calls: dict = {"n": 0, "init": [], "models": []}

    class _Emb:
        def __init__(self, values):
            self.values = values

    class _Model:
        @classmethod
        def from_pretrained(cls, name):
            calls["models"].append(name)
            return cls()

        def get_embeddings(self, texts):
            calls["n"] += 1
            return [_Emb([0.1, 0.2, 0.3]) for _ in texts]

    vertexai_mod = types.ModuleType("vertexai")
    vertexai_mod.init = lambda **kw: calls["init"].append(kw)
    lm_mod = types.ModuleType("vertexai.language_models")
    lm_mod.TextEmbeddingModel = _Model
    vertexai_mod.language_models = lm_mod
    monkeypatch.setitem(sys.modules, "vertexai", vertexai_mod)
    monkeypatch.setitem(sys.modules, "vertexai.language_models", lm_mod)
    return calls
@pytest.fixture(autouse=True)
def instant_sleeps(monkeypatch):
    """No test waits through a real retry or cooldown: pipeline._sleep and
    _sync_sleep record the requested seconds and return at once."""
    from graph_generator import pipeline
    slept: list[float] = []

    async def _fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(pipeline, "_sleep", _fake_sleep)
    monkeypatch.setattr(pipeline, "_sync_sleep", slept.append)
    return slept


def write_tree(root, files: dict[str, str]) -> str:
    """Create files (relpath → text) under root; returns root as str."""
    for rel, text in files.items():
        path = os.path.join(str(root), rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    return str(root)


SAMPLE_TREE = {
    "iryo/__init__.py": "",
    "iryo/billing/__init__.py": "",
    "iryo/billing/fee.py": (
        "class FeeCalculator:\n"
        "    def calculate(self, a: int) -> int:\n"
        "        return round(a * 1.1)\n"),
    "iryo/billing/service.py": (
        "from iryo.billing.fee import FeeCalculator\n\n\n"
        "def total(a):\n"
        "    return FeeCalculator().calculate(a)\n"),
    "scripts/run.py": "from iryo.billing.service import total\nprint(total(3))\n",
}


@pytest.fixture(autouse=True)
def no_github_token(monkeypatch):
    """No test reaches the GitHub API with a GITHUB_TOKEN from the developer's
    environment or .env: `history` sees no token unless a test sets one."""
    from graph_generator import config
    monkeypatch.setattr(config, "GITHUB_TOKEN", None, raising=False)


@pytest.fixture(autouse=True)
def no_adc_lookup(monkeypatch):
    """google.auth.default() never runs for real in a test (on GCE it asks the
    metadata server). Tests that want a resolved project patch it again."""
    import google.auth
    import google.auth.exceptions

    def _disabled(*args, **kwargs):
        raise google.auth.exceptions.DefaultCredentialsError("ADC lookup is disabled in tests")

    monkeypatch.setattr(google.auth, "default", _disabled)


def agreed_resolutions_hash(artifact: dict) -> str:
    """The formula resolution.resolutions_hash implements (master C6): the
    artifact without "stats", whose elapsed_seconds changes on every run."""
    import hashlib
    import json
    kept = {k: v for k, v in artifact.items() if k != "stats"}
    return hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()


@pytest.fixture(autouse=True)
def resolutions_hash_stand_in(monkeypatch):
    """The graph checkpoint hashes resolutions.json with resolution.resolutions_hash.
    Until resolution.py exists, tests get a module with the agreed formula."""
    import importlib.util
    if importlib.util.find_spec("graph_generator.resolution") is None:
        stand_in = types.ModuleType("graph_generator.resolution")
        stand_in.resolutions_hash = agreed_resolutions_hash
        monkeypatch.setitem(sys.modules, "graph_generator.resolution", stand_in)
