import os
import subprocess
import sys

from shop_knowledge import reindex
from shop_knowledge.reindex import index_plan, main

SHA = "0123456789abcdef0123456789abcdef01234567"
SNAP = "agentic-ecommerce@0123456789ab"
PY = [sys.executable, "-m", "graph_generator"]


def history(src="/src"):
    return ("codedoc", "history", src, "--repo-name", "agentic-ecommerce", "--rev", SHA,
            "--max-commits", "300")


class Recorder:
    """A fake subprocess.run: records each command and its env, fails the listed ones."""

    def __init__(self, fail=()):
        self.calls, self.envs, self.fail = [], [], fail

    def __call__(self, cmd, *, env):
        self.calls.append(list(cmd))
        self.envs.append(env)
        code = 1 if any(f == cmd[len(PY):len(PY) + len(f)] for f in self.fail) else 0
        return subprocess.CompletedProcess(cmd, code)


def never_called(sha):
    raise AssertionError("complete() must not run")


def test_index_skips_complete_snapshot():
    assert index_plan(SHA, complete=True, force=False) == [history()]


def test_index_clears_checkpoint_and_rows_before_rebuild():
    work = "/tmp/w"
    expected = [
        history(),
        ("export", SHA, "/tmp/w/src"),
        ("clear", f"/tmp/w/out/repos/{SNAP}"),
        ("codedoc", "forget", SNAP, "--yes"),
        ("codedoc", "generate", "graph", "/tmp/w/src", "--repo-name", "agentic-ecommerce",
         "--revision", SHA),
        history() + ("--indexed", SHA),
        ("codedoc", "validate"),
    ]
    assert index_plan(SHA, complete=False, force=False, work=work) == expected
    assert index_plan(SHA, complete=True, force=True, work=work) == expected
    paths = [a for step in expected for a in step if a.startswith("/") and a != "/src"]
    assert paths and all(p.startswith(work + "/") for p in paths)


def test_main_stops_at_first_failing_step(tmp_path, monkeypatch):
    work = str(tmp_path)
    checkpoint = tmp_path / "out" / "repos" / SNAP
    checkpoint.mkdir(parents=True)
    chowned = []
    monkeypatch.setenv("HOST_UID", "1234")
    monkeypatch.setenv("HOST_GID", "5678")
    monkeypatch.setattr(reindex.os, "chown",
                        lambda path, uid, gid, **kw: chowned.append((path, uid, gid, kw)))
    run = Recorder(fail=[["generate", "graph"]])

    assert main(["index", SHA], run=run, complete=lambda sha: False, work=work) == 1

    assert run.calls == [
        PY + list(history()[1:]),
        ["git", "-C", "/src", "archive", "-o", f"{work}/src.tar", SHA, "shop"],
        ["tar", "-x", "-f", f"{work}/src.tar", "-C", f"{work}/src"],
        PY + ["forget", SNAP, "--yes"],
        PY + ["generate", "graph", f"{work}/src", "--repo-name", "agentic-ecommerce", "--revision", SHA],
    ]
    assert not checkpoint.exists()
    # The failed step's run still hands the work root back to the host user.
    assert (work, 1234, 5678, {"follow_symlinks": False}) in chowned
    assert {(uid, gid) for _p, uid, gid, _kw in chowned} == {(1234, 5678)}


def test_subcommands_and_child_environment(tmp_path, capsys):
    work = str(tmp_path)
    run = Recorder()

    def calls(argv):
        start = len(run.calls)
        assert main(argv, run=run, complete=never_called, work=work) == 0
        return run.calls[start:]

    assert calls(["setup"]) == [PY + ["setup", "spanner", "--skip-instance"]]
    assert calls(["check"]) == [["git", "-C", "/src", "rev-parse", "HEAD"]]
    assert calls(["wiki", SHA]) == [
        ["git", "-C", "/src", "archive", "-o", f"{work}/src.tar", SHA, "shop"],
        ["tar", "-x", "-f", f"{work}/src.tar", "-C", f"{work}/src"],
        PY + ["generate", "wiki", f"{work}/src", "--repo-name", "agentic-ecommerce"],
    ]
    assert calls(["forget", "R"]) == [PY + ["forget", "R"]]
    assert calls(["forget", "R", "--yes"]) == [PY + ["forget", "R", "--yes"]]

    # A complete snapshot is not rebuilt.
    start = len(run.calls)
    assert main(["index", SHA], run=run, complete=lambda sha: True, work=work) == 0
    assert run.calls[start:] == [PY + list(history()[1:])]
    assert f"snapshot {SNAP} is complete; refreshing history only" in capsys.readouterr().out

    # A bad SHA or bad arguments exit 2 before any step and before any query.
    for argv in (["index", SHA[:12]], ["index", SHA.upper()], ["wiki", SHA + "\n"],
                 ["index", SHA, "--froce"], ["forget"], ["forget", "--yes"], ["setup", "x"],
                 ["nope"], []):
        start = len(run.calls)
        assert main(argv, run=run, complete=never_called, work=work) == 2, argv
        assert run.calls[start:] == [], argv

    for env in run.envs:
        assert env["OUTPUT_DIR"] == f"{work}/out"
        assert (env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == (
            "1", "safe.directory", "*")
        assert env["PATH"] == os.environ["PATH"]
    assert not any(c[0] == "git" and "config" in c for c in run.calls)
