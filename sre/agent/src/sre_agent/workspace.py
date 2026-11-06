"""Per-run workspaces and the clones in them.

For run ``R`` under ``base``:

- ``base/R`` is the workspace root, the only directory bind-mounted into the
  sandbox. It holds ``repo`` (the working copy), ``replay``, ``tools``, ``out``,
  ``home``, ``scratch`` and ``skills``.
- ``base/.pristine/R/repo`` is the pristine clone. It sits outside the root, so the
  sandbox can read it but never write it. Once the sandbox runs, host git runs only
  there (``pristine_file_lines``, ``pristine_commit_exists``), never on the tree the
  sandbox can write.
- ``HARNESS_DATA_ROOT/R`` holds the SDK's app data, outside the workspace.
"""

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sre_common.github import git_auth_env

HARNESS_DATA_ROOT = Path("/tmp/sre-harness")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_HEX_SHA = re.compile(r"[0-9a-fA-F]{4,40}")
# Host git reads no user or system config and never prompts.
_LOCAL_GIT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
}


@dataclass(frozen=True)
class Workspace:
    root: Path
    repo: Path
    pristine: Path
    replay: Path
    tools: Path
    out: Path
    home: Path
    scratch: Path
    skills: Path
    harness_data: Path


def prepare_workspace(
    base: Path, run_id: str, *, skills_src: Path | None = None
) -> Workspace:
    """Create run *run_id*'s directories, empty, with a copy of *skills_src*.

    The SDK confines file tools to the workspace, so skill reference files must be
    inside it; the copy also keeps one run from changing another's skills. Whatever
    an earlier attempt with the same id left behind is removed first. Raises
    ValueError unless *run_id* is one plain path segment.
    """
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError(f"run id must be letters, digits, '_' and '-': {run_id!r}")
    root = base / run_id
    ws = Workspace(
        root=root,
        repo=root / "repo",
        pristine=base / ".pristine" / run_id / "repo",
        replay=root / "replay",
        tools=root / "tools",
        out=root / "out",
        home=root / "home",
        scratch=root / "scratch",
        skills=root / "skills",
        harness_data=HARNESS_DATA_ROOT / run_id,
    )
    cleanup(ws)
    for directory in (ws.replay, ws.tools, ws.out, ws.home, ws.scratch):
        directory.mkdir(parents=True)
    ws.pristine.parent.mkdir(parents=True)
    ws.harness_data.mkdir(parents=True)
    if skills_src is not None:
        shutil.copytree(skills_src, ws.skills)
    return ws


def clone_for_run(
    ws: Workspace,
    *,
    repo: str,
    sha: str,
    token: str,
    remote_url: str | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> None:
    """Clone *repo* into the pristine clone, then copy it into the workspace, both
    checked out at *sha*. Runs only before the sandbox starts.

    The token reaches only the two network steps, as git command-scope config in
    their environment: never argv, never ``.git/config``. The workspace copy has its
    own object files (``--no-hardlinks``), so nothing the sandbox writes reaches the
    pristine clone. Raises CalledProcessError when a git step fails.
    """
    _require_sha(sha)
    url = remote_url or f"https://github.com/{repo}.git"
    remote_env = {**os.environ, **git_auth_env(token)}
    local_env = {**os.environ, **_LOCAL_GIT_ENV}
    pristine, work = str(ws.pristine), str(ws.repo)

    def git(*args: str, env: dict[str, str]) -> None:
        run(["git", *args], env=env, check=True, capture_output=True, text=True)

    git("clone", "--no-tags", "--quiet", url, pristine, env=remote_env)
    if not _commit_exists(run, pristine, sha):
        # A commit no branch reaches, such as a pull request head.
        git(
            "-C",
            pristine,
            "fetch",
            "--no-tags",
            "--quiet",
            "origin",
            sha,
            env=remote_env,
        )
    git("-C", pristine, "checkout", "--quiet", "--detach", sha, env=local_env)
    git("clone", "--quiet", "--local", "--no-hardlinks", pristine, work, env=local_env)
    git("-C", work, "checkout", "--quiet", "--detach", sha, env=local_env)


def pristine_file_lines(ws: Workspace, sha: str, path: str) -> int | None:
    """How many lines *path* has at *sha* in the pristine clone; None when *sha* is
    not a hex SHA or the commit has no such file."""
    if not _HEX_SHA.fullmatch(sha):
        return None
    done = subprocess.run(
        ["git", "-C", str(ws.pristine), "cat-file", "blob", f"{sha}:{path}"],
        env={**os.environ, **_LOCAL_GIT_ENV},
        check=False,
        capture_output=True,
    )
    if done.returncode != 0:
        return None
    data = done.stdout
    # Lines as GitHub numbers them: a last line without a newline still counts.
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def pristine_commit_exists(ws: Workspace, sha: str) -> bool:
    """True when the pristine clone has the commit *sha* (a hex SHA, full or short)."""
    return bool(_HEX_SHA.fullmatch(sha)) and _commit_exists(
        subprocess.run, str(ws.pristine), sha
    )


def cleanup(ws: Workspace) -> None:
    """Remove the workspace root, the pristine clone's run directory and the SDK's
    app data."""
    for path in (ws.root, ws.pristine.parent, ws.harness_data):
        shutil.rmtree(path, ignore_errors=True)


def _require_sha(sha: str) -> None:
    # A SHA goes into git's argv, where anything starting with "-" is an option.
    if not _HEX_SHA.fullmatch(sha):
        raise ValueError(f"not a hex commit SHA: {sha!r}")


def _commit_exists(
    run: Callable[..., subprocess.CompletedProcess], repo: str, sha: str
) -> bool:
    done = run(
        ["git", "-C", repo, "cat-file", "-e", f"{sha}^{{commit}}"],
        env={**os.environ, **_LOCAL_GIT_ENV},
        check=False,
        capture_output=True,
    )
    return done.returncode == 0
