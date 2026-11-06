import base64
import os
import subprocess

import pytest

from sre_agent import workspace
from sre_agent.workspace import (
    cleanup,
    clone_for_run,
    prepare_workspace,
    pristine_commit_exists,
    pristine_file_lines,
)

REPO = "yoshimasak/agentic-ecommerce"
TOKEN = "ghp_testtoken123"
HEADER = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
# No user or system git config, so a developer's settings (signing, hooks) never apply.
GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git(*args):
    return subprocess.run(
        ["git", *args], env=GIT_ENV, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def harness_root(tmp_path, monkeypatch):
    """The SDK's per-run app data stays under tmp_path, never in /tmp/sre-harness."""
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")


@pytest.fixture
def remote(tmp_path):
    """A bare repo served over file://, so clones take git's network path.

    main holds a.py (3 lines); a second commit is reachable only from a pull ref,
    which a clone does not fetch.
    """
    src = tmp_path / "src"
    git("init", "-q", "-b", "main", str(src))
    (src / "a.py").write_text("one = 1\ntwo = 2\nthree = 3\n")
    git("-C", str(src), "add", "a.py")
    git("-C", str(src), "commit", "-q", "-m", "first")
    sha = git("-C", str(src), "rev-parse", "HEAD")
    git("-C", str(src), "checkout", "-q", "-b", "feature")
    (src / "b.py").write_text("x = 1\n")
    git("-C", str(src), "add", "b.py")
    git("-C", str(src), "commit", "-q", "-m", "second")
    pull_sha = git("-C", str(src), "rev-parse", "HEAD")
    git("-C", str(src), "checkout", "-q", "main")
    bare = tmp_path / "remote.git"
    git("clone", "-q", "--bare", str(src), str(bare))
    git("-C", str(bare), "update-ref", "refs/pull/1/head", pull_sha)
    git("-C", str(bare), "branch", "-q", "-D", "feature")
    return f"file://{bare}", sha, pull_sha


def test_clone_keeps_token_out_of_disk(tmp_path, remote):
    url, _, pull_sha = remote
    calls = []

    def recording_run(argv, *, check, **kwargs):
        calls.append((list(argv), kwargs["env"]))
        return subprocess.run(argv, check=check, **kwargs)

    ws = prepare_workspace(tmp_path / "workspace", "r1")
    clone_for_run(
        ws, repo=REPO, sha=pull_sha, token=TOKEN, remote_url=url, run=recording_run
    )

    clone_argv, clone_env = calls[0]
    assert clone_argv == ["git", "clone", "--no-tags", "--quiet", url, str(ws.pristine)]
    assert clone_env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert clone_env["GIT_CONFIG_VALUE_0"] == f"AUTHORIZATION: basic {HEADER}"
    # The commit was missing after the clone, so it was fetched. Only the two network
    # steps carry the header.
    with_header = [
        argv[1:4] if argv[1] == "-C" else argv[1:2]
        for argv, env in calls
        if env.get("GIT_CONFIG_VALUE_0", "").endswith(HEADER)
    ]
    assert with_header == [["clone"], ["-C", str(ws.pristine), "fetch"]]
    assert git("-C", str(ws.repo), "rev-parse", "HEAD") == pull_sha
    assert not any(TOKEN in arg or HEADER in arg for argv, _ in calls for arg in argv)
    for top in (ws.pristine, ws.root):
        for path in top.rglob("*"):
            if path.is_file() and not path.is_symlink():
                data = path.read_bytes()
                assert TOKEN.encode() not in data, path
                assert HEADER.encode() not in data, path


def test_workspace_is_a_no_hardlink_copy_outside_pristine(tmp_path, remote):
    url, sha, _ = remote
    ws = prepare_workspace(tmp_path / "workspace", "r1")

    clone_for_run(ws, repo=REPO, sha=sha, token=TOKEN, remote_url=url)

    def object_files(repo):
        objects = repo / ".git" / "objects"
        return {
            str(p.relative_to(objects)): p for p in objects.rglob("*") if p.is_file()
        }

    pristine_objects, repo_objects = object_files(ws.pristine), object_files(ws.repo)
    shared = pristine_objects.keys() & repo_objects.keys()
    assert shared
    for name in shared:
        assert pristine_objects[name].stat().st_ino != repo_objects[name].stat().st_ino
        assert repo_objects[name].stat().st_nlink == 1
    assert ws.pristine == tmp_path / "workspace" / ".pristine" / "r1" / "repo"
    assert not ws.pristine.is_relative_to(ws.root)
    assert git("-C", str(ws.pristine), "rev-parse", "HEAD") == sha
    assert git("-C", str(ws.repo), "rev-parse", "HEAD") == sha


def test_pristine_line_count_and_commit_checks(tmp_path, remote):
    url, sha, _ = remote
    ws = prepare_workspace(tmp_path / "workspace", "r1")
    clone_for_run(ws, repo=REPO, sha=sha, token=TOKEN, remote_url=url)

    assert pristine_file_lines(ws, sha, "a.py") == 3
    assert pristine_file_lines(ws, sha, "missing.py") is None
    assert pristine_commit_exists(ws, sha) is True
    assert pristine_commit_exists(ws, "0" * 40) is False
    # Only hex SHAs are looked up: a ref such as HEAD moves, and a value starting
    # with "-" would reach git's argv as an option.
    assert pristine_file_lines(ws, "HEAD", "a.py") is None
    assert pristine_commit_exists(ws, "HEAD") is False
    assert pristine_file_lines(ws, "--output=/tmp/x", "a.py") is None

    cleanup(ws)
    assert not ws.root.exists()
    assert not ws.pristine.parent.exists()
    assert not ws.harness_data.exists()


def test_skills_are_copied_into_the_workspace(tmp_path):
    src = tmp_path / "skills"
    (src / "gql" / "references").mkdir(parents=True)
    (src / "gql" / "references" / "cookbook.md").write_text("F5\n")
    base = tmp_path / "workspace"

    ws = prepare_workspace(base, "r1", skills_src=src)

    assert (ws.skills / "gql" / "references" / "cookbook.md").read_text() == "F5\n"
    assert ws.skills.is_relative_to(ws.root)
    assert ws.root == base / "r1"
    for directory in (ws.replay, ws.tools, ws.out, ws.home, ws.scratch):
        assert directory.is_dir()
        assert directory.parent == ws.root
    assert ws.harness_data == tmp_path / "sre-harness" / "r1"
    assert ws.harness_data.is_dir()

    # The same run id again, without skills: a fresh workspace with no stale copy.
    ws = prepare_workspace(base, "r1")
    assert not ws.skills.exists()
    assert ws.out.is_dir()

    # A run id must be one plain path segment: cleanup() deletes what it names.
    for bad in ("", ".", "..", "../r2", "a/b"):
        with pytest.raises(ValueError):
            prepare_workspace(base, bad)
