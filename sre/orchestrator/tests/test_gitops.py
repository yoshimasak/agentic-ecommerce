import base64
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from sre_common.github import git_auth_env

from sre_orchestrator.gitops import (
    GitCommandError,
    PatchApplyError,
    PolicyViolation,
    apply_and_push,
)

REPO = "yoshimasak/agentic-ecommerce"
TOKEN = "ghp_testtoken123"
# What git_auth_env puts into the extraheader: base64("x-access-token:" + token).
TOKEN_HEADER = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
AUTHOR = ("sre-agent", "yoshimasak@users.noreply.github.com")
BRANCH = "sre-agent/inc-20261102-093000-a1b2c3"
MESSAGE = (
    "fix: 応答フィールド名を修正\n\nRefs #12\nIncident: inc-20261102-093000-a1b2c3"
)
VERSION_PY = "shop/api/src/shop_api/version.py"
PATCH = (
    f"diff --git a/{VERSION_PY} b/{VERSION_PY}\n"
    f"--- a/{VERSION_PY}\n"
    f"+++ b/{VERSION_PY}\n"
    "@@ -1 +1 @@\n"
    '-VERSION = "0.1.0"\n'
    '+VERSION = "0.1.1"\n'
)

_GIT_ENV = {
    "PATH": os.environ.get("PATH", os.defpath),
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "LC_ALL": "C",
}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=seed", "-c", "user.email=seed@example.com", *args],
        cwd=cwd,
        env={**_GIT_ENV, "HOME": str(cwd)},
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout


@dataclass
class Origin:
    """A bare repository served at file://, holding one base commit made in seed."""

    seed: Path
    bare: Path
    url: str
    base: str

    def branches(self) -> list[str]:
        return git(self.bare, "for-each-ref", "--format=%(refname)").split()


def make_origin(root: Path, files: dict[str, str], *, symlinks=None, gitlinks=None):
    seed = root / "seed"
    seed.mkdir()
    git(seed, "init", "-q")
    for path, text in files.items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text(text)
    for path, target in (symlinks or {}).items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, seed / path)
    git(seed, "add", "-A")
    for path, sha in (gitlinks or {}).items():
        git(seed, "update-index", "--add", "--cacheinfo", f"160000,{sha},{path}")
    git(seed, "commit", "-q", "-m", "base")
    bare = root / "origin.git"
    git(root, "init", "-q", "--bare", str(bare))
    git(seed, "push", "-q", str(bare), "HEAD:refs/heads/main")
    return Origin(seed, bare, f"file://{bare}", git(seed, "rev-parse", "HEAD").strip())


@pytest.fixture
def origin(tmp_path):
    return make_origin(
        tmp_path,
        {VERSION_PY: 'VERSION = "0.1.0"\n', "scripts/deploy.sh": "echo deploy\n"},
    )


@pytest.fixture
def work_dirs(tmp_path):
    """A tmp_factory that records each directory it hands out."""
    made: list[Path] = []

    def factory() -> str:
        path = tempfile.mkdtemp(prefix="apply-", dir=tmp_path)
        made.append(Path(path))
        return path

    factory.made = made
    return factory


def push(origin: Origin, work_dirs, patch: str = PATCH, **kwargs) -> str:
    return apply_and_push(
        repo=REPO,
        base_sha=origin.base,
        branch=BRANCH,
        patch=patch,
        message=MESSAGE,
        token=TOKEN,
        author=AUTHOR,
        remote_url=origin.url,
        tmp_factory=work_dirs,
        **kwargs,
    )


def test_apply_and_push_creates_one_commit_on_branch(origin, work_dirs):
    head = push(origin, work_dirs)

    ref = f"refs/heads/{BRANCH}"
    tip, author, committer, parent = git(
        origin.bare, "log", "-1", "--format=%H%n%an <%ae>%n%cn <%ce>%n%P", ref
    ).splitlines()
    assert tip == head
    assert author == "sre-agent <yoshimasak@users.noreply.github.com>"
    assert committer == author
    assert parent == origin.base
    message = git(origin.bare, "log", "-1", "--format=%B", ref)
    assert "Refs #12" in message
    assert message.rstrip("\n") == MESSAGE
    assert git(origin.bare, "rev-list", "--count", f"{origin.base}..{ref}") == "1\n"
    assert git(origin.bare, "show", f"{ref}:{VERSION_PY}") == 'VERSION = "0.1.1"\n'
    # The work directory is removed afterwards.
    [work] = work_dirs.made
    assert not work.exists()

    # A second push force-replaces the branch: still one commit on the base.
    again = push(origin, work_dirs)
    assert git(origin.bare, "rev-parse", ref).strip() == again
    assert git(origin.bare, "rev-list", "--count", f"{origin.base}..{ref}") == "1\n"


def test_patch_that_does_not_apply_raises(origin, work_dirs):
    stale = PATCH.replace('-VERSION = "0.1.0"', '-VERSION = "0.0.9"')

    with pytest.raises(PatchApplyError, match="patch does not apply"):
        push(origin, work_dirs, stale)

    assert origin.branches() == ["refs/heads/main"]
    [work] = work_dirs.made
    assert not work.exists()


def _files_holding(root: Path, needles: list[str]) -> list[str]:
    found = []
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            found += [f"{path}: {n}" for n in needles if n.encode() in data]
    return found


def test_token_never_written_to_disk(origin, work_dirs):
    seen: list[list[str]] = []
    argvs: list[list[str]] = []

    def run_and_scan(argv, **kwargs):
        argvs.append(argv)
        result = subprocess.run(argv, check=kwargs.pop("check"), **kwargs)
        # After every git command: nothing on disk, in the work dir or the origin,
        # holds the token or the header made from it.
        needles = [TOKEN, TOKEN_HEADER]
        seen.append(
            _files_holding(work_dirs.made[0], needles)
            + _files_holding(origin.bare, needles)
        )
        return result

    push(origin, work_dirs, run=run_and_scan)

    assert len(seen) >= 8 and seen == [[]] * len(seen)
    assert not any(TOKEN in arg or TOKEN_HEADER in arg for a in argvs for arg in a)
    assert origin.branches() == ["refs/heads/main", f"refs/heads/{BRANCH}"]


@pytest.mark.parametrize("kind", ["symlink", "gitlink"])
def test_staged_recheck_rejects_in_place_special_file_edits(kind, tmp_path, work_dirs):
    # check_patch reads the patch text alone: an edit of an existing symlink or
    # gitlink carries no mode line, so only git's view of the staged index shows it.
    if kind == "symlink":
        origin = make_origin(
            tmp_path,
            {"scripts/deploy.sh": "echo deploy\n", "infra/main.tf": "x\n"},
            symlinks={"shop/link": "../scripts/deploy.sh"},
        )
        (origin.seed / "shop/link").unlink()
        os.symlink("../infra/main.tf", origin.seed / "shop/link")
        patch = git(origin.seed, "diff", "--", "shop/link")
        assert "index " in patch and " 120000\n" in patch and "mode" not in patch
        path = "shop/link"
    else:
        old, new = "a" * 40, "b" * 40
        origin = make_origin(
            tmp_path, {"shop/a.py": "x = 1\n"}, gitlinks={"shop/sub": old}
        )
        git(origin.seed, "update-index", "--cacheinfo", f"160000,{new},shop/sub")
        patch = git(origin.seed, "diff", "--cached", "--", "shop/sub")
        assert f"+Subproject commit {new}" in patch and "mode" not in patch
        path = "shop/sub"

    with pytest.raises(PolicyViolation) as exc:
        push(origin, work_dirs, patch)

    assert exc.value.violations == [f"mode change: {path}"]
    assert origin.branches() == ["refs/heads/main"]


# ---- A scripted git: each command answered from a table (unit tests).

BASE = "1" * 40
OLD_BLOB, NEW_BLOB, NEW_FILE_BLOB = "2" * 40, "3" * 40, "4" * 40
HEAD = "5" * 40
ZERO = "0" * 40
MAIN_PY = "shop/api/src/shop_api/main.py"


def raw(old_mode: str, new_mode: str, status: str, path: str, new_sha=NEW_BLOB):
    old_sha = ZERO if old_mode == "000000" else OLD_BLOB
    return f":{old_mode} {new_mode} {old_sha} {new_sha} {status}\0{path}\0".encode()


def _key(argv: list[str]) -> str:
    args = argv[1:]
    while args[0] == "-c":
        args = args[2:]
    if args[0] == "diff":
        return "diff " + next(a for a in args if a.startswith("--") and a != "--cached")
    if args[0] == "cat-file":
        return f"cat-file {args[-1]}"
    return args[0]


class FakeGit:
    """Stands in for subprocess.run. Answers are stdout bytes, or (returncode, stderr)."""

    def __init__(self, answers=None):
        self.answers = {
            "diff --name-only": f"{VERSION_PY}\0{MAIN_PY}\0shop/run.sh\0".encode(),
            "diff --summary": b" create mode 100755 shop/run.sh\n",
            "diff --numstat": (
                f"1\t1\t{VERSION_PY}\00\t3\t{MAIN_PY}\02\t0\tshop/run.sh\0"
            ).encode(),
            "diff --raw": raw("100644", "100644", "M", VERSION_PY)
            + raw("100644", "000000", "D", MAIN_PY, new_sha=ZERO)
            + raw("000000", "100755", "A", "shop/run.sh", new_sha=NEW_FILE_BLOB),
            f"cat-file {NEW_BLOB}": b'VERSION = "0.1.1"\n',
            f"cat-file {NEW_FILE_BLOB}": b"#!/bin/sh\necho ok\n",
            "rev-parse": f"{HEAD}\n".encode(),
            **(answers or {}),
        }
        self.calls: list[tuple[list[str], dict]] = []
        self.patch_seen: bytes | None = None

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        key = _key(argv)
        if key == "apply":
            self.patch_seen = Path(argv[-1]).read_bytes()
        answer = self.answers.get(key, b"")
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, tuple):
            returncode, stderr = answer
            return subprocess.CompletedProcess(argv, returncode, b"", stderr)
        return subprocess.CompletedProcess(argv, 0, answer, b"")

    def commands(self) -> list[str]:
        return [_key(argv) for argv, _ in self.calls]


def scripted_push(fake: FakeGit, work_dirs, **kwargs) -> str:
    return apply_and_push(
        repo=REPO,
        base_sha=BASE,
        branch=BRANCH,
        patch=PATCH,
        message=MESSAGE,
        token=TOKEN,
        author=AUTHOR,
        run=fake,
        tmp_factory=work_dirs,
        **kwargs,
    )


def test_git_commands_carry_the_token_only_in_their_environment(work_dirs):
    fake = FakeGit()

    assert scripted_push(fake, work_dirs) == HEAD

    [work] = work_dirs.made
    argvs = [argv for argv, _ in fake.calls]
    patch_file = argvs[4][-1]
    assert Path(patch_file).parent == work
    assert fake.patch_seen == PATCH.encode()
    assert argvs == [
        ["git", "init", "-q"],
        ["git", "remote", "add", "origin", f"https://github.com/{REPO}.git"],
        ["git", "fetch", "-q", "--depth", "1", "origin", BASE],
        ["git", "checkout", "-q", "--detach", "FETCH_HEAD"],
        ["git", "apply", "--index", "--whitespace=nowarn", patch_file],
        ["git", "diff", "--cached", "--name-only", "-z", "--no-renames"],
        [
            "git",
            *("-c", "core.quotePath=false"),
            *("diff", "--cached", "--summary", "--no-renames"),
        ],
        ["git", "diff", "--cached", "--numstat", "-z", "--no-renames"],
        ["git", "diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev"],
        # The new blobs of the A and M entries; the deletion has none.
        ["git", "cat-file", "blob", NEW_BLOB],
        ["git", "cat-file", "blob", NEW_FILE_BLOB],
        [
            "git",
            "-c",
            "user.name=sre-agent",
            "-c",
            "user.email=yoshimasak@users.noreply.github.com",
            "commit",
            "-q",
            "-m",
            MESSAGE,
        ],
        ["git", "rev-parse", "HEAD"],
        ["git", "push", "-q", "--force", "origin", f"HEAD:refs/heads/{BRANCH}"],
    ]
    # One minimal environment for every command: no inherited GIT_* variable can
    # change the author, the config or the hooks; the token is only in the header.
    expected_env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(work),
        "LC_ALL": "C",
        **git_auth_env(TOKEN),
    }
    for argv, kwargs in fake.calls:
        assert kwargs["env"] == expected_env
        assert kwargs["cwd"] == str(work / "repo")
        assert kwargs["timeout"] > 0
        assert not any(TOKEN in arg or TOKEN_HEADER in arg for arg in argv)
    assert not work.exists()


VIOLATIONS = [
    pytest.param(
        {"diff --name-only": f"{VERSION_PY}\0.github/workflows/test.yml\0".encode()},
        ["path not allowed: .github/workflows/test.yml"],
        id="path-outside-shop",
    ),
    pytest.param({"diff --name-only": b""}, ["empty patch"], id="nothing-staged"),
    pytest.param(
        {"diff --summary": b" mode change 100644 => 100755 shop/run.sh\n"},
        ["mode change: shop/run.sh"],
        id="summary-mode-change",
    ),
    pytest.param(
        {"diff --summary": b" create mode 120000 shop/link\n"},
        ["mode change: shop/link"],
        id="summary-new-symlink",
    ),
    pytest.param(
        {"diff --summary": b" delete mode 160000 shop/sub\n"},
        ["mode change: shop/sub"],
        id="summary-deleted-gitlink",
    ),
    pytest.param(
        {"diff --numstat": f"1\t1\t{VERSION_PY}\0-\t-\tshop/x.png\0".encode()},
        ["binary patch: shop/x.png"],
        id="numstat-binary",
    ),
    pytest.param(
        {"diff --raw": raw("120000", "120000", "M", "shop/link")},
        ["mode change: shop/link"],
        id="raw-symlink-edited-in-place",
    ),
    pytest.param(
        {"diff --raw": raw("160000", "160000", "M", "shop/sub")},
        ["mode change: shop/sub"],
        id="raw-gitlink-edited-in-place",
    ),
    pytest.param(
        {"diff --raw": raw("100644", "100755", "M", "shop/run.sh")},
        ["mode change: shop/run.sh"],
        id="raw-mode-change",
    ),
    pytest.param(
        {"diff --raw": raw("000000", "120000", "A", "shop/link")},
        ["mode change: shop/link"],
        id="raw-new-symlink",
    ),
    pytest.param(
        {"diff --raw": raw("160000", "000000", "D", "shop/sub", new_sha=ZERO)},
        ["mode change: shop/sub"],
        id="raw-deleted-gitlink",
    ),
    pytest.param(
        {"diff --raw": raw("100644", "120000", "T", MAIN_PY)},
        [f"mode change: {MAIN_PY}"],
        id="raw-type-change",
    ),
    pytest.param(
        {f"cat-file {NEW_FILE_BLOB}": b"\x7fELF\x02\x01\x01\x00\x00\x00"},
        ["binary patch: shop/run.sh"],
        id="nul-byte-in-staged-blob",
    ),
]


@pytest.mark.parametrize(("answers", "violations"), VIOLATIONS)
def test_staged_result_is_rechecked_before_commit(answers, violations, work_dirs):
    fake = FakeGit(answers)

    with pytest.raises(PolicyViolation) as exc:
        scripted_push(fake, work_dirs)

    assert exc.value.violations == violations
    assert "commit" not in fake.commands() and "push" not in fake.commands()
    assert not work_dirs.made[0].exists()


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [
        (1, b"error: patch failed: shop/api/src/shop_api/version.py:1\n"),
        (128, b"fatal: corrupt patch at line 6\n"),
        # git can abort on an internal assertion: a negative return code.
        (-6, b"BUG: apply.c:1234: unexpected state\n"),
    ],
    ids=["exit-1", "exit-128", "abort-signal-6"],
)
def test_any_git_apply_failure_is_a_patch_apply_error(returncode, stderr, work_dirs):
    fake = FakeGit({"apply": (returncode, stderr)})

    with pytest.raises(PatchApplyError) as exc:
        scripted_push(fake, work_dirs)

    assert stderr.decode().strip() in str(exc.value)
    assert fake.commands()[-1] == "apply"
    assert not work_dirs.made[0].exists()


def test_other_git_failures_raise_git_command_error(work_dirs):
    stderr = b"fatal: remote error: upload-pack: not our ref " + BASE.encode() + b"\n"
    fake = FakeGit({"fetch": (128, stderr)})
    with pytest.raises(GitCommandError, match="git fetch failed .*not our ref"):
        scripted_push(fake, work_dirs)
    assert fake.commands()[-1] == "fetch"

    fake = FakeGit({"push": subprocess.TimeoutExpired(["git", "push"], 120)})
    with pytest.raises(GitCommandError, match="git push timed out"):
        scripted_push(fake, work_dirs)

    for work in work_dirs.made:
        assert not work.exists()
