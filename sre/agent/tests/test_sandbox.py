import logging
import re
import subprocess
from pathlib import Path

from sre_agent.sandbox import CloudRunSandbox, ExecResult, NoSandbox, sandbox_available

BIN = "/usr/local/gcp/bin/sandbox"
ID = "sre-0123456789ab"
ROOT = Path("/w/r1")


class RecordingRun:
    """Stands in for subprocess.run: records each call and answers from a script.

    An answer is a CompletedProcess to return, an exception to raise, or None for an
    empty success.
    """

    def __init__(self, *answers):
        self.calls = []
        self.answers = list(answers)

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, BaseException):
            raise answer
        return answer or subprocess.CompletedProcess(argv, 0, "", "")

    @property
    def argvs(self):
        return [argv for argv, _ in self.calls]


def done(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def events(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "sre_agent.sandbox"]


def test_start_exec_close_argv(caplog):
    caplog.set_level(logging.INFO, logger="sre_agent.sandbox")
    run = RecordingRun(None, done(0, "ok\n"), None)
    sandbox = CloudRunSandbox(ROOT, sandbox_id=ID, binary=BIN, run=run)

    sandbox.start()
    result = sandbox.exec("pytest -q", workdir="/w/r1/repo", timeout_s=300)
    sandbox.close()

    assert run.argvs == [
        [
            BIN,
            "run",
            ID,
            "--detach",
            "--write",
            "--mount",
            "type=bind,source=/w/r1,destination=/w/r1",
            "--",
            "/bin/sleep",
            "1800",
        ],
        [
            BIN,
            "exec",
            ID,
            "--workdir",
            "/w/r1/repo",
            "--",
            "/usr/bin/env",
            "-i",
            "PATH=/opt/shop-venv/bin:/usr/local/bin:/usr/bin:/bin",
            "HOME=/w/r1/home",
            "PYTHONDONTWRITEBYTECODE=1",
            "LANG=C.UTF-8",
            "GIT_CONFIG_COUNT=1",
            "GIT_CONFIG_KEY_0=safe.directory",
            "GIT_CONFIG_VALUE_0=*",
            "/bin/bash",
            "-c",
            "pytest -q",
        ],
        [BIN, "delete", ID, "--force"],
    ]
    exec_kwargs = run.calls[1][1]
    assert exec_kwargs["timeout"] == 300
    # Commands never read the host's stdin.
    assert exec_kwargs["stdin"] is subprocess.DEVNULL
    assert (result.exit_code, result.stdout, result.stderr, result.timed_out) == (
        0,
        "ok\n",
        "",
        False,
    )
    assert events(caplog) == ["sandbox_started", "sandbox_command", "sandbox_closed"]
    # Each sandbox gets a fresh default id.
    assert re.fullmatch(r"sre-[0-9a-f]{12}", CloudRunSandbox(ROOT).sandbox_id)


def test_exec_timeout_restarts_sandbox(caplog):
    caplog.set_level(logging.INFO, logger="sre_agent.sandbox")
    # run() reports the output captured before the timeout as bytes.
    expired = subprocess.TimeoutExpired(
        [BIN, "exec"], 5, output=b"partial", stderr=None
    )
    run = RecordingRun(None, expired, None, None)
    sandbox = CloudRunSandbox(ROOT, sandbox_id=ID, binary=BIN, run=run)

    sandbox.start()
    result = sandbox.exec("sleep 999", workdir="/w/r1/repo", timeout_s=5)

    assert (result.exit_code, result.timed_out) == (124, True)
    assert (result.stdout, result.stderr) == ("partial", "")
    assert [argv[1] for argv in run.argvs] == ["run", "exec", "delete", "run"]
    assert run.argvs[2] == [BIN, "delete", ID, "--force"]
    assert run.argvs[3][:4] == [BIN, "run", ID, "--detach"]
    assert run.argvs[3] == run.argvs[0]
    assert events(caplog) == ["sandbox_started", "sandbox_command", "sandbox_restarted"]

    # Once closed, a command that times out (one still running when the run ended)
    # never starts a new sandbox.
    sandbox.close()
    run.answers = [expired]
    assert sandbox.exec("sleep 999", workdir="/w/r1/repo", timeout_s=5).timed_out
    assert [argv[1] for argv in run.argvs[4:]] == ["delete", "exec"]


def test_output_is_truncated_to_tail(caplog):
    caplog.set_level(logging.INFO, logger="sre_agent.sandbox")
    out = "a" * 100 + "b" * 8000
    err = "c" * 10 + "d" * 4000
    run = RecordingRun(done(1, out, err), done(0, "short", "tiny"))
    sandbox = CloudRunSandbox(ROOT, sandbox_id=ID, binary=BIN, run=run)
    command = "echo " + "x" * 600

    result = sandbox.exec(command, workdir="/w/r1", timeout_s=60)

    assert result.exit_code == 1
    assert result.stdout == "…[truncated]" + "b" * 8000
    assert result.stderr == "…[truncated]" + "d" * 4000
    short = sandbox.exec("true", workdir="/w/r1", timeout_s=60)
    assert (short.stdout, short.stderr) == ("short", "tiny")
    logged = [r for r in caplog.records if r.getMessage() == "sandbox_command"]
    assert logged[0].command == command[:500]
    assert (logged[0].exit_code, logged[1].exit_code) == (1, 0)
    assert isinstance(logged[0].duration_ms, int)


def test_no_sandbox_refuses_to_run(monkeypatch, tmp_path):
    def no_process(*args, **kwargs):
        raise AssertionError(f"a process was started: {args}")

    monkeypatch.setattr(subprocess, "run", no_process)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    sandbox = NoSandbox()

    sandbox.start()
    result = sandbox.exec("rm -rf /", workdir="/w/r1/repo", timeout_s=5)
    sandbox.close()

    assert result == ExecResult(
        126, "", "no sandbox available here; commands only run on Cloud Run", 0, False
    )
    assert sandbox_available(str(tmp_path / "missing")) is False
    binary = tmp_path / "sandbox"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o644)
    assert sandbox_available(str(binary)) is False
    binary.chmod(0o755)
    assert sandbox_available(str(binary)) is True
