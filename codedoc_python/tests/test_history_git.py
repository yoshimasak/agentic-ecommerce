"""History layer from git (graph_generator.history): the first-parent walk, the diff parser,
pull request numbers and titles, and the refusal of a shallow clone. The tests build real
repositories under tmp_path. git reads no user or system config, so merge.ff, core.hooksPath
and templates cannot leak in."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from graph_generator import __main__ as m
from graph_generator.history import (HistoryError, derive_history_rows, git_commits,
                                     github_url, parse_diff, pr_number, pr_title)
from graph_generator.py_model import CommitInfo, Hunk, SpanSet, snapshot_name
from graph_generator.setup_spanner_graph import write_columns

SHALLOW = "shallow clone: fetch the full history (actions/checkout fetch-depth: 0)"
APP = ("import os\n"
       "\n"
       "\n"
       "def invoke(event):\n"
       "    return handle(event)\n"
       "\n"
       "\n"
       "def handle(event):\n"
       "    return event\n")
GUARD = ("\n"
         "\n"
         "def guard(event):\n"
         "    if not event:\n"
         "        raise ValueError(\"empty\")\n"
         "    return event\n")


@pytest.fixture
def git_env(monkeypatch):
    """No user or system config, fixed identities, and nothing inherited that points git at
    another repository. graph_generator.history's own git calls see the same environment."""
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_TEMPLATE_DIR",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_CEILING_DIRECTORIES"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Ann Author", "GIT_AUTHOR_EMAIL": "ann@example.com",
                       "GIT_COMMITTER_NAME": "Cy Committer",
                       "GIT_COMMITTER_EMAIL": "cy@example.com"}.items():
        monkeypatch.setenv(key, value)


def git(cwd, *args, **env) -> str:
    cmd = ["git", *(["-C", str(cwd)] if cwd else []), "-c", "commit.gpgsign=false", *args]
    done = subprocess.run(cmd, check=True, capture_output=True, text=True,
                          env={**os.environ, **env})
    return done.stdout


class Repo:
    """A repository on branch main; every commit is one minute after the one before."""

    def __init__(self, path):
        self.path, self.minute = str(path), 0
        git(None, "init", "-q", "--template=", "-b", "main", self.path)

    def git(self, *args) -> str:
        return git(self.path, *args)

    def _dated(self, *args) -> str:
        self.minute += 1
        when = f"2026-01-02T03:{self.minute:02d}:00+09:00"
        git(self.path, *args, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        return self.git("rev-parse", "HEAD").strip()

    def commit(self, message: str, files: dict[str, str | None]) -> str:
        for rel, text in files.items():
            path = os.path.join(self.path, rel)
            if text is None:
                os.remove(path)
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
        self.git("add", "-A")
        return self._dated("commit", "-q", "-m", message)

    def merge(self, branch: str, message: str) -> str:
        return self._dated("merge", "--no-ff", "--no-edit", "-q", "-m", message, branch)


def _merge_repo(tmp_path) -> tuple[Repo, dict[str, str]]:
    """c1, c2 on main; f1 on a branch off c2; c3 on main; M merges the branch (--no-ff)."""
    repo, sha = Repo(tmp_path / "web"), {}
    sha["c1"] = repo.commit("Add the app", {"app.py": APP})
    sha["c2"] = repo.commit("Copy the event", {"app.py": APP.replace("return event",
                                                                     "return dict(event)")})
    repo.git("checkout", "-q", "-b", "feat")
    sha["f1"] = repo.commit("Add guard", {"app.py": APP.replace("return event", "return "
                                                                "dict(event)") + GUARD})
    repo.git("checkout", "-q", "main")
    sha["c3"] = repo.commit("Add settings", {"settings.py": "DEBUG = False\n"})
    sha["M"] = repo.merge("feat", "Merge pull request #7 from user/feat\n\nAdd guard")
    return repo, sha


def test_git_commits_first_parent_newest_first_with_positions(tmp_path, git_env):
    repo, sha = _merge_repo(tmp_path)
    walk = git_commits(repo.path)
    assert [c.sha for c in walk] == [sha["M"], sha["c3"], sha["c2"], sha["c1"]]
    assert [c.position for c in walk] == [4, 3, 2, 1]
    merge, c1 = walk[0], walk[-1]
    assert merge.pr_number == 7 and pr_title(merge) == "Add guard"
    assert merge.parent == sha["c3"] and c1.parent == ""          # the first parent; root: ""
    assert merge.subject == "Merge pull request #7 from user/feat"
    assert merge.message == "Merge pull request #7 from user/feat\n\nAdd guard"
    assert merge.author == "Ann Author"
    assert merge.committed_at == "2026-01-01T18:05:00Z"           # 03:05 +09:00 in UTC
    assert [c.pr_number for c in walk[1:]] == [0, 0, 0]
    # The root commit is diffed against the empty tree.
    assert c1.files == ["app.py"] and c1.numstat == {"app.py": (9, 0)}
    assert c1.hunks == [Hunk("app.py", 0, 0, 1, 9)]
    # --max-commits stops the walk; --rev starts it elsewhere, positions stay depths.
    assert [(c.sha, c.position) for c in git_commits(repo.path, max_commits=2)] == [
        (sha["M"], 4), (sha["c3"], 3)]
    assert [(c.sha, c.position) for c in git_commits(repo.path, rev=sha["c2"])] == [
        (sha["c2"], 2), (sha["c1"], 1)]
    with pytest.raises(HistoryError, match="no-such-rev"):
        git_commits(repo.path, rev="no-such-rev")
    with pytest.raises(HistoryError, match="at least 1"):
        git_commits(repo.path, max_commits=0)


def test_merge_commit_diff_is_against_the_first_parent(tmp_path, git_env, monkeypatch):
    repo, sha = _merge_repo(tmp_path)
    merge = git_commits(repo.path, max_commits=1)[0]
    [f1] = git_commits(repo.path, rev="feat", max_commits=1)
    assert f1.sha == sha["f1"]
    assert merge.hunks == f1.hunks == [Hunk("app.py", 9, 0, 10, 6)]
    # Against the second parent, settings.py would be in the diff as well.
    assert merge.files == ["app.py"] and merge.numstat == {"app.py": (6, 0)}
    # A user's diff prefixes do not change the paths (command-scope config, like -c; git
    # 2.45 and later read diff.srcPrefix and diff.dstPrefix).
    for key, value in {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "diff.srcPrefix",
                       "GIT_CONFIG_VALUE_0": "old/", "GIT_CONFIG_KEY_1": "diff.dstPrefix",
                       "GIT_CONFIG_VALUE_1": "new/"}.items():
        monkeypatch.setenv(key, value)
    assert git_commits(repo.path, max_commits=1)[0].hunks == merge.hunks


def test_parse_diff_zero_context_hunks_new_and_deleted_files():
    text = "\n".join([
        "diff --git a/svc/api.py b/svc/api.py",
        "index 1111111..2222222 100644",
        "--- a/svc/api.py",
        "+++ b/svc/api.py",
        "@@ -10,2 +10,0 @@ def invoke(event):",
        "--- a/svc/fake.py",                       # a removed line "-- a/svc/fake.py"
        "-    return guard(event)",
        "@@ -20 +18,3 @@",
        "-x = 1",
        "+x = 2",
        "+++ b/svc/fake.py",                       # an added line "++ b/svc/fake.py"
        "+y = 3",
        "@@ -30 +31 @@",
        "-a = 1",
        "+a = 2",
        "diff --git a/svc/new.py b/svc/new.py",
        "new file mode 100644",
        "index 0000000..3333333",
        "--- /dev/null",
        "+++ b/svc/new.py",
        "@@ -0,0 +1,2 @@",
        "+def new():",
        "+    pass",
        "diff --git a/svc/old.py b/svc/old.py",
        "deleted file mode 100644",
        "index 4444444..0000000",
        "--- a/svc/old.py",
        "+++ /dev/null",
        "@@ -1,3 +0,0 @@",
        "-def old():",
        "-    pass",
        "-x = 1",
        "\\ No newline at end of file",
        "diff --git a/data.bin b/data.bin",
        "Binary files a/data.bin and b/data.bin differ",
        'diff --git "a/svc/\\"\\346\\227\\245\\346\\234\\254\\".py" '
        '"b/svc/\\"\\346\\227\\245\\346\\234\\254\\".py"',
        '--- "a/svc/\\"\\346\\227\\245\\346\\234\\254\\".py"',
        '+++ "b/svc/\\"\\346\\227\\245\\346\\234\\254\\".py"',
        "@@ -1 +1 @@",
        "-a = 1",
        "+a = 2",
        "diff --git a/svc/two words.py b/svc/two words.py",
        "--- a/svc/two words.py\t",
        "+++ b/svc/two words.py\t",
        "@@ -5,0 +6 @@",
        "+z = 0",
        "diff --git a/svc/ctx.py b/svc/ctx.py",      # context lines, as without -U0
        "--- a/svc/ctx.py",
        "+++ b/svc/ctx.py",
        "@@ -1,2 +1,2 @@",
        " keep = 0",
        "-x = 1",
        "\\ No newline at end of file",
        "+x = 2",
        "\\ No newline at end of file",
        ""])
    assert parse_diff(text) == [
        Hunk("svc/api.py", 10, 2, 10, 0), Hunk("svc/api.py", 20, 1, 18, 3),
        Hunk("svc/api.py", 30, 1, 31, 1),        # lines inside a hunk are never headers
        Hunk("svc/new.py", 0, 0, 1, 2),          # --- /dev/null: the new path
        Hunk("svc/old.py", 1, 3, 0, 0),          # +++ /dev/null: the old path
        Hunk('svc/"日本".py', 1, 1, 1, 1),       # core.quotePath quoting undone
        Hunk("svc/two words.py", 5, 0, 6, 1),    # the tab after a name with a space dropped
        Hunk("svc/ctx.py", 1, 2, 1, 2)]
    assert parse_diff("") == []


def test_pr_number_and_title_from_merge_and_squash_subjects():
    def info(subject: str, message: str = "") -> CommitInfo:
        return CommitInfo(sha="0" * 40, parent="", position=1, author="", committed_at="",
                          subject=subject, message=message or subject, files=[], numstat={},
                          hunks=[], pr_number=pr_number(subject))

    assert pr_number("Fix queue name (#12)") == 12
    assert pr_title(info("Fix queue name (#12)")) == "Fix queue name"
    assert pr_number("fix: typo") == 0
    assert pr_number("Merge pull request #7 from user/feat") == 7
    merge = "Merge pull request #7 from user/feat"
    assert pr_title(info(merge, merge + "\n\n\nAdd guard\nmore")) == "Add guard"
    # A merge commit whose body is empty keeps its subject as the title.
    bare = "Merge pull request #8 from user/x"
    assert pr_title(info(bare)) == bare
    assert pr_number("Bump the version (#3)  ") == 3
    assert pr_number('Revert "Fix queue name (#12)"') == 0          # not at the end
    assert pr_number("Merge branch 'main' into feat") == 0

    def remote(url: str | None):
        def run(cmd, **kwargs):
            assert cmd[-3:] == ["remote", "get-url", "origin"]
            if url is None:
                return subprocess.CompletedProcess(cmd, 2, "", "error: No such remote 'origin'")
            return subprocess.CompletedProcess(cmd, 0, url + "\n", "")
        return run

    for url in ("git@github.com:octo/web.git", "git@github.com:octo/web",
                "https://github.com/octo/web.git", "https://github.com/octo/web"):
        assert github_url("/src", run=remote(url)) == "https://github.com/octo/web", url
    for url in ("https://gitlab.com/octo/web.git", "ssh://git@github.com/octo/web.git", None):
        assert github_url("/src", run=remote(url)) == "", url


def test_history_refuses_shallow_clone(tmp_path, git_env, fake_spanner, monkeypatch, capsys):
    repo = Repo(tmp_path / "web")
    repo.commit("one", {"app.py": "x = 1\n"})
    repo.commit("two", {"app.py": "x = 2\n"})
    shallow = tmp_path / "shallow"
    git(None, "clone", "-q", "--template=", "--depth", "1", f"file://{repo.path}", str(shallow))
    with pytest.raises(HistoryError) as err:
        git_commits(str(shallow))
    assert str(err.value) == SHALLOW
    # The CLI exits 2 and writes nothing.
    monkeypatch.setattr(sys, "argv", ["prog", "history", str(shallow), "--repo-name", "web"])
    with pytest.raises(SystemExit) as stop:
        m.main()
    assert stop.value.code == 2
    assert f"Error: {SHALLOW}" in capsys.readouterr().out
    assert fake_spanner.mutations == {} and fake_spanner.partitioned_dml == []
    # A directory that is no git checkout is refused the same way, before any write.
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(HistoryError, match="not a git repository"):
        git_commits(str(plain))


def test_commit_with_only_non_python_changes_has_files_but_no_modify_edges(tmp_path, git_env):
    repo = Repo(tmp_path / "web")
    c1 = repo.commit("Add the app", {"app.py": APP})
    with open(os.path.join(repo.path, "logo.png"), "wb") as f:
        f.write(b"\x89PNG\x00\x01")
    c2 = repo.commit("Describe the app", {"README.md": "# web\n", "docs/guide.md": "- run\n"})
    [readme] = git_commits(repo.path, max_commits=1)
    assert readme.sha == c2 and readme.parent == c1
    assert readme.files == ["README.md", "docs/guide.md", "logo.png"]
    assert readme.numstat == {"README.md": (1, 0), "docs/guide.md": (1, 0),
                              "logo.png": (0, 0)}          # a binary file's "-" counts as 0
    assert readme.hunks == []                     # only .py files are diffed for hunks
    # Walked from a subdirectory, the hunks still cover every .py file of the repository.
    assert git_commits(os.path.join(repo.path, "docs"))[1].hunks == [Hunk("app.py", 0, 0, 1, 9)]
    snap1, snap2 = snapshot_name("web", c1), snapshot_name("web", c2)

    def spans(prefix: str) -> SpanSet:
        return SpanSet(methods=[("app.py", "<module>", "module_body", 1, 9, prefix + "m0"),
                                ("app.py", "invoke", "function", 4, 5, prefix + "m1")],
                       classes=[("app.py", "<module>", 1, 9, prefix + "c0")],
                       files={"app.py": prefix + "f0"})

    rows = derive_history_rows("web", [readme], {snap1: spans("a"), snap2: spans("b")},
                               {c1: snap1, c2: snap2}, {}, "")
    [row] = [dict(zip(write_columns("Commits"), r)) for r in rows["Commits"]]
    assert json.loads(row["files"]) == readme.files and row["snapshot"] == snap2
    assert rows["CommitModifiesFile"] == rows["CommitModifiesClass"] == []
    assert rows["CommitModifiesMethod"] == []
