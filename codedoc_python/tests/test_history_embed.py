"""History embeddings (graph_generator.history.embed_history): the pull requests and issues of a
base repository that have no embedding yet are embedded inside Spanner by the registered model
HistoryEmbedding through ML.PREDICT. Without the model, one warning, and the command goes on."""
from __future__ import annotations

import hashlib

import pytest
from google.api_core.exceptions import NotFound

from graph_generator import history, pipeline
from graph_generator.history import embed_history, run_history
from graph_generator.py_model import CommitInfo
from tests.conftest import FakeSpannerDb

# The statement of the brief, with T the table.
EMBED_SQL = """UPDATE {table} t SET embedding = (SELECT embeddings.values FROM ML.PREDICT(MODEL HistoryEmbedding,
  (SELECT CONCAT(t.title, '\\n', t.body) AS content, 'RETRIEVAL_DOCUMENT' AS task_type)))
WHERE t.repo = @repo AND t.embedding IS NULL"""
WARNING = ("[History] embeddings skipped (404 Model not found: HistoryEmbedding); run python -m "
           "graph_generator setup spanner --skip-instance to create HistoryEmbedding")


class _NoModel(FakeSpannerDb):
    """A database without the model, and without snapshot marks: every read-write
    transaction fails."""

    def __init__(self):
        super().__init__({"FROM Commits": []})

    def run_in_transaction(self, fn):
        raise NotFound("Model not found: HistoryEmbedding")


def test_embed_history_updates_unembedded_rows_with_ml_predict():
    db = FakeSpannerDb()
    assert embed_history(db, "web", printer=pytest.fail) == {"PullRequests": 0, "Issues": 0}
    assert db.dml == [(EMBED_SQL.format(table=table), {"repo": "web"})
                      for table in ("PullRequests", "Issues")]
    for sql, _params in db.dml:                    # one statement per table, in its own transaction
        assert "ML.PREDICT(MODEL HistoryEmbedding" in sql and "'RETRIEVAL_DOCUMENT'" in sql
        assert "\\n" in sql and "\n  (SELECT" in sql    # GoogleSQL reads '\n' as a newline


def test_embed_history_missing_model_warns_and_continues(monkeypatch):
    lines: list[str] = []
    assert embed_history(_NoModel(), "web", printer=lines.append) == {}
    assert lines == [WARNING]
    # The history command writes its rows first, then prints the one warning and returns.
    root = CommitInfo(sha=hashlib.sha1(b"c").hexdigest(), parent="", position=1, author="Ann",
                      committed_at="2026-01-01T18:01:00Z", subject="Add the app",
                      message="Add the app", files=[], numstat={}, hunks=[], pr_number=0)
    db = _NoModel()
    monkeypatch.setattr(pipeline, "_get_spanner_db", lambda: db)
    monkeypatch.setattr(history, "git_commits", lambda repo_dir, *, rev, max_commits: [root])
    monkeypatch.setattr(history, "github_url", lambda repo_dir: "")
    lines.clear()
    written = run_history("/src", repo="web", rev="HEAD", max_commits=200, indexed=None,
                          printer=lines.append)
    assert written["Commits"] == 1 and len(db.mutations["Commits"]) == 1
    assert lines[0].startswith("[History] GitHub skipped: ")
    assert lines[1].startswith("[History] 1 commits (0 indexed), 0 pull requests; wrote ")
    assert lines[2:] == [WARNING]
