"""SWE エージェントの実行単位ワークスペース管理と Cloud Run Sandbox 隔離実行ラッパー。"""

import logging
import os
import re
import shlex
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from sre_common.github import git_auth_env

logger = logging.getLogger(__name__)

HARNESS_DATA_ROOT = Path("/tmp/swe-harness")
SANDBOX_BIN = shutil.which("sandbox") or "/usr/local/gcp/bin/sandbox"
BASE_SANDBOX_PATH = "/opt/shop-venv/bin:/usr/local/bin:/usr/bin:/bin"
STDOUT_TAIL = 8000
STDERR_TAIL = 4000
TRUNCATED = "…[truncated]"
LOGGED_COMMAND_CHARS = 500
TIMEOUT_EXIT_CODE = 124
CLI_TIMEOUT_S = 120
PATCH_TIMEOUT_S = 120
PATCH_FILE = "feature.patch"
NO_SANDBOX = "no sandbox available here; commands only run on Cloud Run"

_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_HEX_SHA = re.compile(r"[0-9a-fA-F]{4,40}")
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_LOCAL_GIT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
}


class PatchError(RuntimeError):
    """サンドボックス内からの差分パッチ抽出に失敗した場合の例外。"""


@dataclass(frozen=True)
class Workspace:
    """1 回の実装タスク専用の隔離ディレクトリ構造。"""

    root: Path
    repo: Path
    pristine: Path
    venv: Path
    out: Path
    home: Path
    scratch: Path
    skills: Path
    harness_data: Path


def prepare_workspace(
    base: Path, run_id: str, *, skills_src: Path | None = None
) -> Workspace:
    """タスク専用の空ワークスペースを作成し、スキル定義をコピーする。"""
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError(f"run id must be letters, digits, '_' and '-': {run_id!r}")
    root = base / run_id
    ws = Workspace(
        root=root,
        repo=root / "repo",
        pristine=base / ".pristine" / run_id / "repo",
        venv=root / "venv",
        out=root / "out",
        home=root / "home",
        scratch=root / "scratch",
        skills=root / "skills",
        harness_data=HARNESS_DATA_ROOT / run_id,
    )
    cleanup(ws)
    for directory in (ws.out, ws.home, ws.scratch):
        directory.mkdir(parents=True)
    ws.pristine.parent.mkdir(parents=True)
    ws.harness_data.mkdir(parents=True)
    if skills_src is not None and skills_src.is_dir():
        shutil.copytree(skills_src, ws.skills)
    else:
        ws.skills.mkdir(parents=True)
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
    """指定 SHA のリポジトリを pristine と作業用 repo の双方へクローンする。"""
    if not _HEX_SHA.fullmatch(sha):
        raise ValueError(f"not a hex commit SHA: {sha!r}")
    url = remote_url or f"https://github.com/{repo}.git"
    remote_env = {**os.environ, **git_auth_env(token)}
    local_env = {**os.environ, **_LOCAL_GIT_ENV}
    pristine, work = str(ws.pristine), str(ws.repo)

    def git(*args: str, env: dict[str, str]) -> None:
        run(["git", *args], env=env, check=True, capture_output=True, text=True)

    git("clone", "--no-tags", "--quiet", url, pristine, env=remote_env)
    done = run(
        ["git", "-C", pristine, "cat-file", "-e", f"{sha}^{{commit}}"],
        env=local_env,
        check=False,
        capture_output=True,
    )
    if done.returncode != 0:
        git("-C", pristine, "fetch", "--no-tags", "--quiet", "origin", sha, env=remote_env)
    git("-C", pristine, "checkout", "--quiet", "--detach", sha, env=local_env)
    git("clone", "--quiet", "--local", "--no-hardlinks", pristine, work, env=local_env)
    git("-C", work, "checkout", "--quiet", "--detach", sha, env=local_env)


def cleanup(ws: Workspace) -> None:
    """ワークスペース・pristine クローン・SDK トランスクリプトを一括削除する。"""
    for path in (ws.root, ws.pristine.parent, ws.harness_data):
        shutil.rmtree(path, ignore_errors=True)


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool


class Sandbox(Protocol):
    def start(self) -> None: ...

    def exec(self, command: str, *, workdir: str, timeout_s: int) -> ExecResult: ...

    def close(self) -> None: ...


class SandboxError(RuntimeError):
    """Cloud Run Sandbox の起動失敗例外。"""


class CloudRunSandbox:
    """ワークスペースのみをバインドマウントしたネットワーク遮断 Cloud Run Sandbox。"""

    def __init__(
        self,
        workspace_root: Path,
        *,
        sandbox_id: str | None = None,
        binary: str = SANDBOX_BIN,
        ttl_s: int = 1800,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ) -> None:
        self.root = str(workspace_root)
        self.sandbox_id = sandbox_id or f"swe-{uuid4().hex[:12]}"
        self.binary = binary
        self.ttl_s = ttl_s
        self._run = run
        self._lock = threading.Lock()
        self._closed = False

    @property
    def sandbox_path(self) -> str:
        """ワークスペース専用 venv を最優先にした PATH を返す。"""
        return f"{self.root}/venv/bin:{BASE_SANDBOX_PATH}"

    def start(self) -> None:
        with self._lock:
            self._launch()
        logger.info("sandbox_started", extra={"sandbox_id": self.sandbox_id})

    def exec(self, command: str, *, workdir: str, timeout_s: int) -> ExecResult:
        argv = [
            self.binary,
            "exec",
            self.sandbox_id,
            "--workdir",
            workdir,
            "--",
            "/usr/bin/env",
            "-i",
            f"PATH={self.sandbox_path}",
            f"HOME={self.root}/home",
            "PYTHONDONTWRITEBYTECODE=1",
            "LANG=C.UTF-8",
            "GIT_CONFIG_COUNT=1",
            "GIT_CONFIG_KEY_0=safe.directory",
            "GIT_CONFIG_VALUE_0=*",
            "/bin/bash",
            "-c",
            command,
        ]
        started = time.monotonic()
        try:
            done = self._cli(argv, timeout_s)
        except subprocess.TimeoutExpired as exc:
            result = ExecResult(
                TIMEOUT_EXIT_CODE,
                _tail(_text(exc.stdout), STDOUT_TAIL),
                _tail(_text(exc.stderr), STDERR_TAIL),
                _elapsed_ms(started),
                True,
            )
        else:
            result = ExecResult(
                done.returncode,
                _tail(done.stdout or "", STDOUT_TAIL),
                _tail(done.stderr or "", STDERR_TAIL),
                _elapsed_ms(started),
                False,
            )
        logger.info(
            "sandbox_command",
            extra={
                "sandbox_id": self.sandbox_id,
                "exit_code": result.exit_code,
                "duration_ms": result.duration_ms,
                "timed_out": result.timed_out,
                "command": command[:LOGGED_COMMAND_CHARS],
            },
        )
        if result.timed_out:
            self._restart()
        return result

    def close(self) -> None:
        with self._lock:
            self._closed = True
            exit_code = self._delete()
        logger.info(
            "sandbox_closed",
            extra={"sandbox_id": self.sandbox_id, "exit_code": exit_code},
        )

    def _restart(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._delete()
            self._launch()
        logger.info("sandbox_restarted", extra={"sandbox_id": self.sandbox_id})

    def _launch(self) -> None:
        done = self._cli(
            [
                self.binary,
                "run",
                self.sandbox_id,
                "--detach",
                "--write",
                "--mount",
                f"type=bind,source={self.root},destination={self.root}",
                "--",
                "/bin/sleep",
                str(self.ttl_s),
            ],
            CLI_TIMEOUT_S,
        )
        if done.returncode != 0:
            raise SandboxError(
                f"sandbox run {self.sandbox_id} exited {done.returncode}: "
                f"{_tail(done.stderr or '', 500)}"
            )

    def _delete(self) -> int | None:
        try:
            done = self._cli(
                [self.binary, "delete", self.sandbox_id, "--force"], CLI_TIMEOUT_S
            )
        except subprocess.TimeoutExpired:
            return None
        return done.returncode

    def _cli(self, argv: list[str], timeout_s: int) -> subprocess.CompletedProcess:
        return self._run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )


class NoSandbox:
    """ローカル環境など Sandbox Launcher 非搭載時のフェイルクローズ実装。"""

    def start(self) -> None:
        pass

    def exec(self, command: str, *, workdir: str, timeout_s: int) -> ExecResult:
        return ExecResult(126, "", NO_SANDBOX, 0, False)

    def close(self) -> None:
        pass


def sandbox_available(binary: str = SANDBOX_BIN) -> bool:
    return os.path.isfile(binary) and os.access(binary, os.X_OK)


def make_run_in_sandbox(
    sandbox: Sandbox, ws: Workspace, *, timeout_s: int = 300
) -> Callable[..., str]:
    """モデルに公開する ``run_in_sandbox`` ツール関数を構築する。"""
    root = os.path.normpath(ws.root)

    def run_in_sandbox(command: str, workdir: str = "") -> str:
        target = os.path.normpath(ws.repo / workdir)
        if os.path.commonpath([target, root]) != root:
            return "exit=2\nworkdir must be inside the workspace"
        result = sandbox.exec(command, workdir=target, timeout_s=timeout_s)
        text = (
            f"exit={result.exit_code}\n--- stdout ---\n{result.stdout}"
            f"\n--- stderr ---\n{result.stderr}"
        )
        if result.timed_out:
            text += f"\n(timed out after {timeout_s}s; the sandbox was restarted)"
        return text

    run_in_sandbox.__doc__ = (
        "隔離サンドボックス内で bash コマンドを実行し、終了コード・標準出力・標準エラーを返します。\n"
        f"サンドボックスにはネットワークも認証情報もありません。既定の作業ディレクトリは {ws.repo} です。\n"
        "pyproject.toml に新規パッケージを追加した場合は、先に sync_dependencies ツールを呼んでください。"
    )
    return run_in_sandbox


def generate_patch(sandbox: Sandbox, ws: Workspace, base_sha: str) -> str:
    """サンドボックス内の git から *base_sha* に対する差分パッチを取り出す。"""
    if not _FULL_SHA.fullmatch(base_sha):
        raise PatchError(f"base is not a full commit SHA: {base_sha!r}")
    repo, out = shlex.quote(str(ws.repo)), shlex.quote(str(ws.out))
    command = (
        f"git -C {repo} add -A && git -C {repo} diff --cached --no-color"
        f" --no-ext-diff --no-textconv --no-renames --full-index {base_sha}"
        f" > {out}/{PATCH_FILE}"
    )
    result = sandbox.exec(command, workdir=str(ws.repo), timeout_s=PATCH_TIMEOUT_S)
    if result.exit_code != 0:
        raise PatchError(
            f"patch command exited {result.exit_code}: {result.stderr.strip()}"
        )
    try:
        return read_regular_file(ws.out, PATCH_FILE)
    except (OSError, UnicodeDecodeError) as exc:
        raise PatchError(f"cannot read {ws.out / PATCH_FILE}: {exc}") from exc


def read_regular_file(directory: Path, name: str) -> str:
    """シンボリックリンクを追跡せずに *directory* 直下の通常ファイルを読み取る。"""
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644, dir_fd=dir_fd
        )
    finally:
        os.close(dir_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{directory / name} is not a regular file")
    with os.fdopen(fd, "rb") as f:
        return f.read().decode("utf-8")


def _text(output: bytes | str | None) -> str:
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return output or ""


def _tail(text: str, limit: int) -> str:
    return TRUNCATED + text[-limit:] if len(text) > limit else text


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
