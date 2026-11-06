"""History layer rows (graph_generator.history), without git or GCP: changed lines mapped to
the innermost function, the class body or the module-level code of hand-built SpanSets, the
rows of every history table, the marks kept across runs, the history command on a fake
Spanner database, and the marks that forget clears."""
from __future__ import annotations

import hashlib
import json
import sys

import pytest
from google.cloud import spanner

from graph_generator import __main__ as m
from graph_generator import history, pipeline
from graph_generator.history import Change, derive_history_rows, map_changes, run_history
from graph_generator.pipeline import _edge_id, _make_id
from graph_generator.py_model import CommitInfo, Hunk, PrInfo, SpanSet, snapshot_name
from graph_generator.setup_spanner_graph import forget_repo, write_columns
from tests.conftest import FakeSpannerDb

URL = "https://github.com/octo/web"
M_, C_, F_ = "CommitModifiesMethod", "CommitModifiesClass", "CommitModifiesFile"
TABLES = ["Commits", "PullRequests", F_, C_, M_, "CommitInPullRequest"]


def sha(name: str) -> str:
    return hashlib.sha1(name.encode()).hexdigest()


def commit(name: str, parent: str = "", *, hunks=(), numstat=None, subject: str = "",
           message: str = "", position: int = 1) -> CommitInfo:
    subject = subject or f"Change {name}"
    numstat = dict(numstat or {})
    return CommitInfo(sha=sha(name), parent=sha(parent) if parent else "", position=position,
                      author="Ann Author", committed_at=f"2026-01-01T18:0{position}:00Z",
                      subject=subject, message=message or subject, files=list(numstat),
                      numstat=numstat, hunks=list(hunks), pr_number=history.pr_number(subject))


def changes(info: CommitInfo, new: SpanSet, old: SpanSet | None) -> dict:
    return {(c.table, c.target_id): (c.change, c.lines_added, c.lines_deleted)
            for c in map_changes(info, new, old)}


def as_dicts(rows: dict[str, list[list]], table: str) -> list[dict]:
    return [dict(zip(write_columns(table), row)) for row in rows[table]]


class _HistoryDb(FakeSpannerDb):
    """Answers the history reads from rows it holds: the marks of Commits, and the
    Methods, Classes and Files rows of each snapshot (a SpanSet)."""

    def __init__(self, marks=(), spans=None):
        super().__init__()
        self.marks = list(marks)                 # (repo, sha, snapshot)
        self.spans = spans or {}
        self.queries: list[tuple[str, dict]] = []

    def sql_result(self, sql, params):
        self.queries.append((sql, dict(params or {})))
        if "FROM Commits" in sql:
            return [[s, snap] for repo, s, snap in self.marks if repo == params["repo"] and snap]
        spans = self.spans.get(params["snapshot"], SpanSet([], [], {}))
        if "FROM Methods" in sql:
            return [list(t) for t in spans.methods]
        if "FROM Classes" in sql:
            return [list(t) for t in spans.classes]
        assert "FROM Files" in sql, sql
        return [[path, fid] for path, fid in spans.files.items()]


def test_changes_map_to_innermost_method_class_body_and_module_level():
    spans = SpanSet(
        methods=[("cfg.py", "<module>", "module_body", 1, 20, "m_mod"),
                 ("cfg.py", "Settings.load", "method", 9, 12, "m_load"),
                 ("cfg.py", "helper", "function", 14, 16, "m_helper")],
        classes=[("cfg.py", "<module>", 1, 20, "c_mod"),
                 ("cfg.py", "Settings", 5, 12, "c_settings")],
        files={"cfg.py": "f_cfg"})
    added = commit("c", hunks=[Hunk("cfg.py", 5, 0, 6, 1), Hunk("cfg.py", 9, 0, 10, 1),
                               Hunk("cfg.py", 1, 0, 2, 1), Hunk("cfg.py", 14, 0, 15, 1)],
                   numstat={"cfg.py": (4, 0)})
    assert map_changes(added, spans, None) == [
        Change(C_, "c_settings", "modified", 1, 0),      # line 6: the class body
        Change(M_, "m_load", "modified", 1, 0),          # line 10: the method, not its class
        Change(M_, "m_mod", "modified", 1, 0),           # line 2: module-level code
        Change(M_, "m_helper", "modified", 1, 0),        # line 15
        Change(F_, "f_cfg", "modified", 4, 0)]           # the file, from numstat
    # The innermost of nested functions; a line outside every span is module-level code; a
    # file that the snapshot does not hold gives nothing.
    nested = SpanSet(
        methods=[("job.py", "<module>", "module_body", 1, 9, "j_mod"),
                 ("job.py", "run", "function", 2, 8, "j_run"),
                 ("job.py", "run.<locals>.step", "function", 4, 6, "j_step")],
        classes=[("job.py", "<module>", 1, 9, "j_cmod")], files={"job.py": "j_file"})
    lines = commit("n", hunks=[Hunk("job.py", 4, 1, 5, 1), Hunk("job.py", 7, 0, 8, 1),
                               Hunk("job.py", 30, 0, 31, 2), Hunk("other.py", 1, 0, 1, 1)],
                   numstat={"job.py": (4, 1), "other.py": (1, 0)})
    assert changes(lines, nested, None) == {
        (M_, "j_step"): ("modified", 1, 1), (M_, "j_run"): ("modified", 1, 0),
        (M_, "j_mod"): ("modified", 2, 0), (F_, "j_file"): ("modified", 4, 1)}


def test_deleted_function_targets_parent_snapshot_and_guard_removal_counts_lines_deleted():
    old = SpanSet(
        methods=[("svc/api.py", "<module>", "module_body", 1, 30, "o_mod"),
                 ("svc/api.py", "invoke", "function", 10, 18, "o_invoke"),
                 ("svc/api.py", "guard", "function", 20, 25, "o_guard")],
        classes=[("svc/api.py", "<module>", 1, 30, "o_cmod")], files={"svc/api.py": "o_file"})
    new = SpanSet(
        methods=[("svc/api.py", "<module>", "module_body", 1, 23, "n_mod"),
                 ("svc/api.py", "invoke", "function", 10, 17, "n_invoke"),
                 ("svc/cfg.py", "<module>", "module_body", 1, 9, "n_cfg_mod")],
        classes=[("svc/api.py", "<module>", 1, 23, "n_cmod"), ("svc/cfg.py", "Cfg", 1, 5, "n_cfg"),
                 ("svc/cfg.py", "<module>", 1, 9, "n_cfg_cmod")],
        files={"svc/api.py": "n_file", "svc/cfg.py": "n_cfg_file"})
    removal = commit("r", "p", hunks=[Hunk("svc/api.py", 12, 1, 11, 0),    # inside invoke
                                     Hunk("svc/api.py", 20, 6, 18, 0)],   # guard, lines 20-25
                     numstat={"svc/api.py": (0, 7)})
    assert changes(removal, new, old) == {
        (M_, "n_invoke"): ("modified", 0, 1),
        (M_, "o_guard"): ("deleted", 0, 6),              # the parent snapshot's node
        (F_, "n_file"): ("modified", 0, 7)}
    # Without the parent's snapshot, deleted lines count for the new code at max(new_start, 1).
    assert changes(removal, new, None) == {
        (M_, "n_invoke"): ("modified", 0, 1), (M_, "n_mod"): ("modified", 0, 6),
        (F_, "n_file"): ("modified", 0, 7)}
    head = commit("h", "p", hunks=[Hunk("svc/cfg.py", 1, 2, 0, 0)], numstat={"svc/cfg.py": (0, 2)})
    assert changes(head, new, None) == {(C_, "n_cfg"): ("modified", 0, 2),   # line 1, not 0
                                        (F_, "n_cfg_file"): ("modified", 0, 2)}


def test_added_vs_modified_change_kinds():
    old = SpanSet(
        methods=[("app.py", "<module>", "module_body", 1, 10, "o_mod"),
                 ("app.py", "invoke", "function", 3, 6, "o_invoke"),
                 ("gone.py", "<module>", "module_body", 1, 3, "o_gone_mod")],
        classes=[("app.py", "<module>", 1, 10, "o_cmod"), ("gone.py", "<module>", 1, 3, "o_gcm")],
        files={"app.py": "o_app", "gone.py": "o_gone"})
    new = SpanSet(
        methods=[("app.py", "<module>", "module_body", 1, 14, "n_mod"),
                 ("app.py", "invoke", "function", 3, 7, "n_invoke"),
                 ("app.py", "guard", "function", 9, 12, "n_guard"),
                 ("new.py", "<module>", "module_body", 1, 2, "n_new_mod")],
        classes=[("app.py", "<module>", 1, 14, "n_cmod"), ("app.py", "Cfg", 13, 14, "n_cfg"),
                 ("new.py", "<module>", 1, 2, "n_new_cmod")],
        files={"app.py": "n_app", "new.py": "n_new"})
    info = commit("a", "p", hunks=[
        Hunk("app.py", 6, 0, 7, 1),          # a line added to invoke
        Hunk("app.py", 8, 0, 9, 6),          # guard (9-12) and the class Cfg (13-14), both new
        Hunk("new.py", 0, 0, 1, 2),          # a new file
        Hunk("gone.py", 1, 3, 0, 0)],        # a deleted file
        numstat={"app.py": (7, 0), "new.py": (2, 0), "gone.py": (0, 3), "README.md": (1, 1)})
    assert changes(info, new, old) == {
        (M_, "n_invoke"): ("modified", 1, 0), (M_, "n_guard"): ("added", 4, 0),
        (C_, "n_cfg"): ("added", 2, 0), (M_, "n_new_mod"): ("added", 2, 0),
        (M_, "o_gone_mod"): ("deleted", 0, 3),
        (F_, "n_app"): ("modified", 7, 0), (F_, "n_new"): ("added", 2, 0),
        (F_, "o_gone"): ("deleted", 0, 3)}           # only in the parent: the parent's file id
    # Without the parent's snapshot every change is "modified". The deleted .py file and
    # README.md are in neither snapshot, so they get no CommitModifiesFile change.
    assert changes(info, new, None) == {
        (M_, "n_invoke"): ("modified", 1, 0), (M_, "n_guard"): ("modified", 4, 0),
        (C_, "n_cfg"): ("modified", 2, 0), (M_, "n_new_mod"): ("modified", 2, 0),
        (F_, "n_app"): ("modified", 7, 0), (F_, "n_new"): ("modified", 2, 0)}


def test_unmarked_commit_writes_commit_and_pr_rows_only():
    squash = commit("s", "p", subject="Fix queue name (#12)", position=2,
                    hunks=[Hunk("app.py", 1, 1, 1, 1)], numstat={"app.py": (1, 1)})
    snap = snapshot_name("web", squash.sha)
    spans = {snap: SpanSet([("app.py", "<module>", "module_body", 1, 5, "m0")], [],
                           {"app.py": "f0"})}
    rows = derive_history_rows("web", [squash], spans, {}, {}, URL)    # no mark names snap
    assert list(rows) == TABLES
    assert {t: len(r) for t, r in rows.items()} == {
        "Commits": 1, "PullRequests": 1, F_: 0, C_: 0, M_: 0, "CommitInPullRequest": 1}
    assert as_dicts(rows, "PullRequests") == [{
        "pr_id": _make_id("pull_request", "web", "12", ""), "number": 12,
        "title": "Fix queue name", "state": "merged", "author": "",
        "merged_at": squash.committed_at, "merge_sha": squash.sha, "url": f"{URL}/pull/12",
        "body": "", "source": "git", "repo": "web"}]
    # Marked, the same commit gets its modify edges; without a GitHub remote the url is empty.
    marked = derive_history_rows("web", [squash], spans, {squash.sha: snap}, {}, "")
    assert len(marked[M_]) == len(marked[F_]) == 1 and marked[C_] == []
    assert as_dicts(marked, "PullRequests")[0]["url"] == ""


def test_history_rows_columns_ids_and_marks_preserved(monkeypatch):
    c1 = commit("c1", position=1)
    c2 = commit("c2", "c1", subject="Merge pull request #7 from user/feat", position=2,
                message="Merge pull request #7 from user/feat\n\nAdd guard\n" + "x" * 5000,
                numstat={"app.py": (1, 0), "docs/日本.md": (2, 0)})
    c3 = commit("c3", "c2", subject="Revert the guard (#7)", position=3)   # names #7 again
    snap1 = snapshot_name("web", c1.sha)
    rows = derive_history_rows("web", [c3, c2, c1], {}, {c1.sha: snap1}, {}, URL)
    for table in TABLES:
        assert all(len(row) == len(write_columns(table)) for row in rows[table]), table
    by_sha = {row["sha"]: row for row in as_dicts(rows, "Commits")}
    row = by_sha[c2.sha]
    assert row["commit_id"] == _make_id("commit", "web", c2.sha, "")
    assert row["short_sha"] == c2.sha[:12] and len(row["short_sha"]) == 12
    assert row["parent_sha"] == c1.sha and by_sha[c1.sha]["parent_sha"] == ""
    assert json.loads(row["files"]) == ["app.py", "docs/日本.md"] and "日本" in row["files"]
    assert (row["position"], row["pr_number"], len(row["message"])) == (2, 7, 4000)
    assert (row["author"], row["committed_at"], row["repo"]) == (
        "Ann Author", "2026-01-01T18:02:00Z", "web")
    assert row["subject"] == "Merge pull request #7 from user/feat"
    assert by_sha[c1.sha]["snapshot"] == snap1 and row["snapshot"] == ""
    # One row per number, from the earliest commit that names it; each naming commit links.
    pid = _make_id("pull_request", "web", "7", "")
    [pr] = as_dicts(rows, "PullRequests")
    assert (pr["pr_id"], pr["title"], pr["merge_sha"]) == (pid, "Add guard", c2.sha)
    links = [[_edge_id("CommitInPullRequest", cid, pid), cid, pid]
             for cid in (_make_id("commit", "web", c.sha, "") for c in (c3, c2))]
    assert rows["CommitInPullRequest"] == links
    # A pull request the caller passes in (the GitHub API) replaces the one read from git.
    api = PrInfo(number=7, title="Add a guard", state="merged", author="octo",
                 merged_at="2026-01-01T18:02:00Z", merge_sha=c2.sha, url=f"{URL}/pull/7",
                 body="本" * 5000, source="github")
    [pr] = as_dicts(derive_history_rows("web", [c3, c2, c1], {}, {}, {7: api}, URL),
                    "PullRequests")
    assert (pr["title"], pr["author"], pr["source"], pr["body"]) == (
        "Add a guard", "octo", "github", "本" * 4000)
    # run_history keeps the marks that Commits holds, and --indexed adds one.
    db = _HistoryDb(marks=[("web", c1.sha, snap1)])
    monkeypatch.setattr(pipeline, "_get_spanner_db", lambda: db)
    monkeypatch.setattr(history, "git_commits", lambda repo_dir, *, rev, max_commits: [c3, c2, c1])
    monkeypatch.setattr(history, "github_url", lambda repo_dir: "")
    lines: list[str] = []
    run_history("/src", repo="web", rev="HEAD", max_commits=200, indexed=c2.sha,
                printer=lines.append)
    marks = {r["sha"]: r["snapshot"] for r in
             (dict(zip(db.columns["Commits"], row)) for row in db.mutations["Commits"])}
    assert marks == {c1.sha: snap1, c2.sha: snapshot_name("web", c2.sha), c3.sha: ""}
    assert lines[-1].startswith("[History] 3 commits (2 indexed), 1 pull requests; wrote ")


def test_history_command_reads_marks_and_spans_and_writes_tables(monkeypatch, capsys):
    p = commit("p", position=1, hunks=[Hunk("app.py", 0, 0, 1, 10)], numstat={"app.py": (10, 0)})
    s = commit("s", "p", subject="Fix queue name (#12)", position=2,
               hunks=[Hunk("app.py", 3, 1, 3, 1), Hunk("app.py", 6, 0, 7, 1),
                      Hunk("app.py", 8, 0, 9, 3)],
               numstat={"app.py": (5, 1)})
    t = commit("t", "s", position=3, numstat={"README.md": (1, 0)})
    snap_p, snap_s = snapshot_name("web", p.sha), snapshot_name("web", s.sha)
    spans = {
        snap_p: SpanSet([("app.py", "<module>", "module_body", 1, 10, "p_mod"),
                         ("app.py", "Settings.load", "method", 4, 6, "p_load")],
                        [("app.py", "<module>", 1, 10, "p_cmod"),
                         ("app.py", "Settings", 2, 6, "p_set")],
                        {"app.py": "p_app"}),
        snap_s: SpanSet([("app.py", "<module>", "module_body", 1, 14, "s_mod"),
                         ("app.py", "Settings.load", "method", 4, 7, "s_load"),
                         ("app.py", "guard", "function", 9, 11, "s_guard")],
                        [("app.py", "<module>", 1, 14, "s_cmod"),
                         ("app.py", "Settings", 2, 7, "s_set")],
                        {"app.py": "s_app"})}
    db = _HistoryDb(marks=[("web", p.sha, snap_p), ("api", sha("x"), "api@" + sha("x")[:12])],
                    spans=spans)
    walked = []

    def fake_git_commits(repo_dir, *, rev, max_commits):
        walked.append((repo_dir, rev, max_commits))
        return [t, s, p]

    monkeypatch.setattr(pipeline, "_get_spanner_db", lambda: db)
    monkeypatch.setattr(history, "git_commits", fake_git_commits)
    monkeypatch.setattr(history, "github_url", lambda repo_dir: URL)
    monkeypatch.setattr(sys, "argv", ["prog", "history", "/src", "--repo-name", "web", "--rev",
                                      "main", "--max-commits", "50", "--indexed", s.sha])
    m.main()                                       # returns: exit status 0
    out = capsys.readouterr().out
    assert ("[History] 3 commits (2 indexed), 1 pull requests; wrote {'Commits': 3, "
            "'PullRequests': 1, 'CommitModifiesFile': 2, 'CommitModifiesClass': 2, "
            "'CommitModifiesMethod': 4, 'CommitInPullRequest': 1}") in out
    assert walked == [("/src", "main", 50)]
    assert list(db.mutations) == TABLES            # nodes before edges
    s_id = _make_id("commit", "web", s.sha, "")
    edges = {t_: {r[2]: r[1:] for r in db.mutations[t_] if r[1] == s_id} for t_ in (C_, M_, F_)}
    assert edges == {C_: {"s_set": [s_id, "s_set", "modified", 1, 1]},     # new line 3, old line 3
                     M_: {"s_load": [s_id, "s_load", "modified", 1, 0],
                          "s_guard": [s_id, "s_guard", "added", 3, 0]},    # not in p's snapshot
                     F_: {"s_app": [s_id, "s_app", 5, 1]}}
    # Reads: the base repository's marks, then each needed snapshot's spans, joined to Files.
    assert db.queries[0] == ("SELECT sha, snapshot FROM Commits WHERE repo = @repo "
                             "AND snapshot <> ''", {"repo": "web"})
    assert {params["snapshot"] for _sql, params in db.queries[1:]} == {snap_p, snap_s}
    sqls = {sql for sql, _params in db.queries[1:]}
    assert ("SELECT f.path, m.qualname, m.member_kind, m.start_line, m.end_line, m.method_id "
            "FROM Methods m JOIN Files f ON f.file_id = m.file_id WHERE m.repo = @snapshot") in sqls
    assert ("SELECT f.path, c.qualname, c.start_line, c.end_line, c.class_id "
            "FROM Classes c JOIN Files f ON f.file_id = c.file_id WHERE c.repo = @snapshot") in sqls
    # Defaults: --rev HEAD, --max-commits 200, repo name = directory name.
    monkeypatch.setattr(sys, "argv", ["prog", "history", "/srv/web"])
    m.main()
    assert walked[-1] == ("/srv/web", "HEAD", 200)
    # --indexed must be a full SHA (checked before git runs) of a walked commit; otherwise
    # exit 2, and nothing is written.
    for bad, error, walks in (
            (sha("elsewhere"), "is not among the 3 first-parent commits walked from HEAD", 1),
            (s.sha[:12], "needs a full 40-character lower-case commit SHA", 0)):
        db.mutations.clear()
        before = len(walked)
        monkeypatch.setattr(sys, "argv", ["prog", "history", "/src", "--repo-name", "web",
                                          "--indexed", bad])
        with pytest.raises(SystemExit) as stop:
            m.main()
        assert stop.value.code == 2 and db.mutations == {} and len(walked) - before == walks
        assert f"Error: --indexed {bad} {error}" in capsys.readouterr().out


def test_forget_clears_snapshot_marks(monkeypatch, capsys):
    class _Db(FakeSpannerDb):
        """Snapshot nodes in Methods; records how many deletes came before the DML."""

        def __init__(self, methods, cleared=0):
            super().__init__()
            self.methods, self.cleared, self.deletes_before_dml = methods, cleared, []

        def sql_result(self, sql, params):
            if sql.startswith("SELECT method_id FROM Methods"):
                return [[key] for key, repo in self.methods if repo == params["repo"]]
            return []

        def execute_partitioned_dml(self, sql, params=None, param_types=None):
            self.deletes_before_dml.append(len(self.deletes))
            super().execute_partitioned_dml(sql, params, param_types)
            return self.cleared

    snap = "web@0123456789ab"
    db, lines = _Db([("m1", snap), ("m2", "web")]), []
    assert forget_repo(db, snap, confirm=True, printer=lines.append)["Methods"] == 1
    assert db.partitioned_dml == [("UPDATE Commits SET snapshot = '' WHERE snapshot = @repo",
                                   {"repo": snap}, {"repo": spanner.param_types.STRING})]
    assert db.deletes and db.deletes_before_dml == [0]   # before any delete
    # A declined prompt keeps the marks; a snapshot whose rows are gone (a forget that
    # stopped after its deletes) still loses its mark.
    declined = _Db([("m1", snap)])
    assert forget_repo(declined, snap, confirm=False, printer=lines.append,
                       ask=lambda prompt: "no") == {}
    assert declined.partitioned_dml == [] and declined.deletes == []
    gone = _Db([])
    forget_repo(gone, snap, confirm=False, printer=lines.append, ask=pytest.fail)
    assert len(gone.partitioned_dml) == 1 and gone.deletes == []
    # The CLI says how many marks it cleared.
    cli = _Db([("m1", snap)], cleared=2)
    monkeypatch.setattr(m, "_get_spanner_db", lambda: cli)
    monkeypatch.setattr(sys, "argv", ["prog", "forget", snap, "--yes"])
    m.main()
    out = capsys.readouterr().out
    assert f"Deleted 1 rows of repo '{snap}'." in out
    assert "Cleared the snapshot mark of 2 Commits rows." in out
