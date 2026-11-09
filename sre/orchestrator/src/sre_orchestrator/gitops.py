"""Apply a fix patch on a fresh shallow fetch of its base commit and force-push it.

The write token reaches git only through ``git_auth_env``'s command-scope extraheader:
never argv, never ``.git/config``, never any file. Every git command runs with a
minimal environment (PATH, HOME, LC_ALL and the auth variables), so no inherited
``GIT_*`` variable can change the author, the configuration or the hooks.

``sre_common.patch_policy.check_patch`` reads the patch text before this runs. It is a
first gate: some modes exist only in the real tree, such as an in-place edit of an
existing symlink or gitlink, which carries no mode line. So after
``git apply --index``, git's own view of what it staged is checked before anything is
committed. Every command uses ``--no-renames``, because rename detection would show a
deleted file outside ``shop/`` as the new path of an added file inside it:

- ``--name-only`` (and ``--raw``): every staged path passes check_patch's allowlist;
- ``--summary``: no mode change, and every created or deleted file is a regular file;
- ``--numstat``: no binary entry;
- ``--raw``: an added file is 100644 or 100755, a deleted file was one, a modified file
  keeps its mode, and no entry has a symlink (120000) or gitlink (160000) mode;
- the staged blob of every added or modified file holds no NUL byte.

A violation raises PolicyViolation, with check_patch's strings, and nothing is committed
or pushed. Any non-zero return code of ``git apply``, including a negative one when git
aborts, raises PatchApplyError.
"""

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sre_common.github import git_auth_env

# check_patch's own allowlist test (an allowed prefix, no "", "." or ".." part, no
# backslash), so both gates agree; sre_common exports no public name for it.
from sre_common.patch_policy import (
    _allowed as path_allowed,
    check_pyproject_toml,
)

_SHA = re.compile(r"[0-9a-f]{40}")
# Starts with an alphanumeric, so it can never be read as an option or a refspec.
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
_REGULAR_FILE_MODES = ("100644", "100755")
_NO_FILE = "000000"
_SUMMARY_MODE_CHANGE = re.compile(r" mode change (\d+) => (\d+) (.*)")
_SUMMARY_CREATE_DELETE = re.compile(r" (?:create|delete) mode (\d+) (.*)")
_LOCAL_TIMEOUT_S = 60
_NETWORK_TIMEOUT_S = 120

Run = Callable[..., subprocess.CompletedProcess]


class PatchApplyError(RuntimeError):
    """``git apply`` refused the patch; the message holds git's stderr."""


class PolicyViolation(ValueError):
    """The patch breaks the patch policy. ``violations`` uses check_patch's strings."""

    def __init__(self, violations: list[str]):
        super().__init__("; ".join(violations))
        self.violations = list(violations)


class GitCommandError(RuntimeError):
    """A git command other than ``git apply`` failed, could not start or timed out."""


@dataclass(frozen=True)
class _RawEntry:
    """One entry of ``git diff --raw -z``."""

    old_mode: str
    new_mode: str
    new_sha: str
    status: str
    paths: tuple[str, ...]  # a rename or copy lists its source, then its target


def _step(args: tuple[str, ...]) -> str:
    """The git subcommand in *args*, after any ``-c key=value`` pairs."""
    while args[:1] == ("-c",):
        args = args[2:]
    return args[0]


def _stderr(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stderr or b"").decode("utf-8", "replace")
    return "; ".join(line.strip() for line in text.splitlines() if line.strip())[:2000]


class _Git:
    """git in one repository, with one environment."""

    def __init__(self, run: Run, cwd: Path, env: dict[str, str]):
        self._run, self._cwd, self._env = run, str(cwd), env

    def run(
        self, *args: str, timeout: int = _LOCAL_TIMEOUT_S
    ) -> subprocess.CompletedProcess:
        """The finished process. A failure to start or a timeout raises GitCommandError."""
        try:
            return self._run(
                ["git", *args],
                cwd=self._cwd,
                env=self._env,
                capture_output=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise GitCommandError(
                f"git {_step(args)} timed out after {timeout} s"
            ) from None
        except OSError as exc:
            raise GitCommandError(f"cannot run git: {exc}") from None

    def check(self, *args: str, timeout: int = _LOCAL_TIMEOUT_S) -> bytes:
        """stdout. A non-zero return code raises GitCommandError with git's stderr."""
        proc = self.run(*args, timeout=timeout)
        if proc.returncode != 0:
            raise GitCommandError(
                f"git {_step(args)} failed ({proc.returncode}): {_stderr(proc)}"
            )
        return proc.stdout or b""


def _fields(output: bytes) -> list[str]:
    """The NUL-terminated fields of ``-z`` output."""
    return [field for field in output.decode("utf-8", "replace").split("\0") if field]


def _raw_entries(output: bytes) -> list[_RawEntry]:
    tokens = output.decode("utf-8", "replace").split("\0")
    entries, i = [], 0
    while i < len(tokens) and tokens[i]:
        header = tokens[i].split(" ")
        if len(header) != 5 or not header[0].startswith(":"):
            raise GitCommandError(f"unexpected git diff --raw record: {tokens[i]!r}")
        old_mode, new_mode, _, new_sha, status = header[0][1:], *header[1:]
        count = 2 if status.startswith(("R", "C")) else 1
        paths = tuple(tokens[i + 1 : i + 1 + count])
        if len(paths) != count or not all(paths):
            raise GitCommandError(f"unexpected git diff --raw record: {tokens[i]!r}")
        entries.append(_RawEntry(old_mode, new_mode, new_sha, status, paths))
        i += 1 + count
    if any(tokens[i:]):
        raise GitCommandError("unexpected git diff --raw output")
    return entries


def _raw_violations(entry: _RawEntry) -> list[str]:
    path = entry.paths[-1]
    if entry.status.startswith(("R", "C")):
        return [f"rename not allowed: {entry.paths[0]} -> {path}"]
    if entry.status == "A":
        ok = entry.old_mode == _NO_FILE and entry.new_mode in _REGULAR_FILE_MODES
    elif entry.status == "D":
        ok = entry.old_mode in _REGULAR_FILE_MODES and entry.new_mode == _NO_FILE
    elif entry.status == "M":
        ok = entry.old_mode == entry.new_mode and entry.new_mode in _REGULAR_FILE_MODES
    elif entry.status == "T":  # a type change: file, symlink or gitlink
        ok = False
    else:
        return [f"unparseable patch: unexpected staged status {entry.status}: {path}"]
    return [] if ok else [f"mode change: {path}"]


def staged_violations(git: _Git) -> list[str]:
    """What breaks the patch policy in the staged changes, as git reports them."""
    names = _fields(git.check("diff", "--cached", "--name-only", "-z", "--no-renames"))
    if not names:
        return ["empty patch"]
    found = []
    # Without quotePath, a non-ASCII name reads as in --raw instead of octal escapes.
    summary = git.check(
        "-c", "core.quotePath=false", "diff", "--cached", "--summary", "--no-renames"
    )
    for line in summary.decode("utf-8", "replace").split("\n"):
        if match := _SUMMARY_MODE_CHANGE.fullmatch(line):
            found.append(f"mode change: {match[3]}")
        elif (match := _SUMMARY_CREATE_DELETE.fullmatch(line)) and (
            match[1] not in _REGULAR_FILE_MODES
        ):
            found.append(f"mode change: {match[2]}")
    for record in _fields(
        git.check("diff", "--cached", "--numstat", "-z", "--no-renames")
    ):
        parts = record.split("\t", 2)
        if len(parts) != 3:
            raise GitCommandError(f"unexpected git diff --numstat record: {record!r}")
        if parts[0] == parts[1] == "-":
            found.append(f"binary patch: {parts[2]}")
    raw = git.check("diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev")
    entries = _raw_entries(raw)
    for entry in entries:
        found += _raw_violations(entry)
    for entry in entries:
        # A NUL byte makes a blob binary, even when git applied a text hunk.
        regular_file = entry.status in ("A", "M") and (
            entry.new_mode in _REGULAR_FILE_MODES
        )
        if regular_file:
            blob = git.check("cat-file", "blob", entry.new_sha)
            if b"\0" in blob:
                found.append(f"binary patch: {entry.paths[-1]}")
            elif entry.paths[-1].endswith("/pyproject.toml"):
                found.extend(
                    check_pyproject_toml(
                        blob.decode("utf-8", "replace"), path=entry.paths[-1]
                    )
                )
    paths = dict.fromkeys(names + [path for entry in entries for path in entry.paths])
    outside = [f"path not allowed: {path}" for path in paths if not path_allowed(path)]
    return list(dict.fromkeys(outside + found))


def apply_and_push(
    *,
    repo: str,
    base_sha: str,
    branch: str,
    patch: str,
    message: str,
    token: str,
    author: tuple[str, str],
    remote_url: str | None = None,
    run: Run = subprocess.run,
    tmp_factory: Callable[[], str] = tempfile.mkdtemp,
) -> str:
    """Commit *patch* on *base_sha* as *author* (name, email), force-push it to
    *branch* and return the new head SHA.

    It works in a fresh directory from *tmp_factory*, removed afterwards. *remote_url*
    defaults to ``https://github.com/<repo>.git``. Raises PatchApplyError when git
    cannot apply the patch, PolicyViolation when the staged result breaks the patch
    policy, and GitCommandError when another git step fails.
    """
    if not _SHA.fullmatch(base_sha):
        raise ValueError(f"base_sha must be a full commit SHA: {base_sha!r}")
    if not _BRANCH.fullmatch(branch) or ".." in branch:
        raise ValueError(f"not a branch name: {branch!r}")
    name, email = author
    work = Path(tmp_factory())
    try:
        repo_dir = work / "repo"
        repo_dir.mkdir()
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(work),
            "LC_ALL": "C",
            **git_auth_env(token),
        }
        git = _Git(run, repo_dir, env)
        git.check("init", "-q")
        git.check(
            "remote", "add", "origin", remote_url or f"https://github.com/{repo}.git"
        )
        # GitHub serves a commit by its SHA, as actions/checkout relies on.
        git.check(
            "fetch",
            "-q",
            "--depth",
            "1",
            "origin",
            base_sha,
            timeout=_NETWORK_TIMEOUT_S,
        )
        git.check("checkout", "-q", "--detach", "FETCH_HEAD")
        patch_file = work / "fix.patch"
        patch_file.write_bytes(patch.encode("utf-8"))
        applied = git.run("apply", "--index", "--whitespace=nowarn", str(patch_file))
        if applied.returncode != 0:
            raise PatchApplyError(
                f"git apply exited with {applied.returncode}: {_stderr(applied)}"
            )
        violations = staged_violations(git)
        if violations:
            raise PolicyViolation(violations)
        git.check(
            "-c",
            f"user.name={name}",
            "-c",
            f"user.email={email}",
            "commit",
            "-q",
            "-m",
            message,
        )
        head = git.check("rev-parse", "HEAD").decode("ascii", "replace").strip()
        if not _SHA.fullmatch(head):
            raise GitCommandError(f"unexpected HEAD after commit: {head!r}")
        git.check(
            "push",
            "-q",
            "--force",
            "origin",
            f"HEAD:refs/heads/{branch}",
            timeout=_NETWORK_TIMEOUT_S,
        )
        return head
    finally:
        shutil.rmtree(work, ignore_errors=True)
