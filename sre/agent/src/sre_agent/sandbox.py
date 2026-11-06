"""Commands in a Cloud Run sandbox.

A run starts one detached sandbox that bind-mounts the run's workspace at the same
path, then runs each command in it with ``sandbox exec``. The sandbox has no network,
no host environment and no metadata server; every command gets a fixed environment
through ``env -i``. The CLI has no timeout flag, so the host enforces timeouts: a
command that times out may still be running, so its sandbox is deleted and started
afresh.
"""

import logging
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

logger = logging.getLogger(__name__)

SANDBOX_BIN = shutil.which("sandbox") or "/usr/local/gcp/bin/sandbox"
# The Cymbal Store test venv comes first, so sandboxed tests find pytest and the projects'
# dependencies.
SANDBOX_PATH = "/opt/shop-venv/bin:/usr/local/bin:/usr/bin:/bin"
STDOUT_TAIL = 8000
STDERR_TAIL = 4000
TRUNCATED = "…[truncated]"
LOGGED_COMMAND_CHARS = 500
TIMEOUT_EXIT_CODE = 124
# start and delete return at once; this only keeps a wedged CLI from hanging a run.
CLI_TIMEOUT_S = 120
NO_SANDBOX = "no sandbox available here; commands only run on Cloud Run"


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
    """The sandbox CLI did not start a sandbox."""


class CloudRunSandbox:
    """A detached sandbox on Cloud Run with *workspace_root* mounted read-write.

    It sleeps for *ttl_s*, the Cloud Run request timeout, so it outlives any run;
    ``close()`` deletes it when the run ends.
    """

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
        self.sandbox_id = sandbox_id or f"sre-{uuid4().hex[:12]}"
        self.binary = binary
        self.ttl_s = ttl_s
        self._run = run
        # The SDK runs tool calls in threads, several at once: restarts and close()
        # must not interleave, and nothing restarts a closed sandbox.
        self._lock = threading.Lock()
        self._closed = False

    def start(self) -> None:
        with self._lock:
            self._launch()
        logger.info("sandbox_started", extra={"sandbox_id": self.sandbox_id})

    def exec(self, command: str, *, workdir: str, timeout_s: int) -> ExecResult:
        """Run *command* with bash in *workdir*; keep the tail of its output.

        A timeout gives exit code 124 and restarts the sandbox.
        """
        argv = [
            self.binary,
            "exec",
            self.sandbox_id,
            "--workdir",
            workdir,
            "--",
            # env(1) sets the whole environment; the CLI documents no repeated --env.
            "/usr/bin/env",
            "-i",
            f"PATH={SANDBOX_PATH}",
            f"HOME={self.root}/home",
            "PYTHONDONTWRITEBYTECODE=1",
            "LANG=C.UTF-8",
            # Command-scope safe.directory=*: git in the sandbox trusts the repo the
            # host cloned, whichever uid the sandbox runs as.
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
            # run() hands over what was captured before the timeout as bytes.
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
        """Delete the sandbox. Idempotent, and never raises."""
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
                # The CLI reference makes mounted file systems writable only with it.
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
        """``delete --force``; its exit code, or None when the CLI timed out."""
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
    """Where there is no sandbox (local runs): commands never run (Phase 0 rule)."""

    def start(self) -> None:
        pass

    def exec(self, command: str, *, workdir: str, timeout_s: int) -> ExecResult:
        return ExecResult(126, "", NO_SANDBOX, 0, False)

    def close(self) -> None:
        pass


def sandbox_available(binary: str = SANDBOX_BIN) -> bool:
    """True when the sandbox CLI is installed: on Cloud Run with the launcher."""
    return os.path.isfile(binary) and os.access(binary, os.X_OK)


def _text(output: bytes | str | None) -> str:
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return output or ""


def _tail(text: str, limit: int) -> str:
    return TRUNCATED + text[-limit:] if len(text) > limit else text


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
