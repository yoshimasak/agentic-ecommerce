"""The agent's custom tools, and the patch command the host issues after a fix run.

``run_in_sandbox`` is the model's only way to run a command. ``export_checkpoints``
copies a conversation's LangGraph checkpoints from Firestore into the workspace for
the replay harness. ``generate_patch`` is never offered to the model.

The sandbox can write anything under the workspace, links included, so host code
that reads or writes a file there opens it without following links.
"""

import base64
import json
import os
import re
import shlex
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from google.cloud import firestore
from sre_common.commands import CONVERSATION_ID_PATTERN

from sre_agent.sandbox import STDERR_TAIL, STDOUT_TAIL, Sandbox
from sre_agent.workspace import Workspace

CONVERSATION_ID_MAX = 128
PATCH_TIMEOUT_S = 120
PATCH_FILE = "fix.patch"
_FULL_SHA = re.compile(r"[0-9a-f]{40}")


class PatchError(RuntimeError):
    """The sandbox did not produce a fix patch."""


def make_run_in_sandbox(
    sandbox: Sandbox, ws: Workspace, *, timeout_s: int = 300
) -> Callable[..., str]:
    """The ``run_in_sandbox`` tool for one run."""
    root = os.path.normpath(ws.root)

    def run_in_sandbox(command: str, workdir: str = "") -> str:
        # Lexical checks only: the host never resolves a link the sandbox made.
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

    run_in_sandbox.__doc__ = "\n".join(
        [
            "Run a bash command in this run's sandbox; returns the exit code, stdout",
            "and stderr.",
            "",
            "The sandbox has no network and no credentials, and none of the host's",
            f"environment. It sees the workspace {ws.root} at the same path. The",
            f"default workdir is the repository root ({ws.repo}); a relative workdir",
            "starts there, and a workdir outside the workspace is refused. Each call",
            "is a fresh bash process: only files carry over. A command is stopped",
            f"after {timeout_s} s, which also restarts the sandbox. Output keeps the",
            f"last {STDOUT_TAIL} characters of stdout and {STDERR_TAIL} of stderr.",
        ]
    )
    return run_in_sandbox


def make_export_checkpoints(
    fs_client: firestore.Client, ws: Workspace, *, limit_max: int = 50
) -> Callable[..., str]:
    """The ``export_checkpoints`` tool for one run, reading with *fs_client*."""

    def export_checkpoints(conversation_id: str, limit: int = 30) -> str:
        if len(conversation_id) > CONVERSATION_ID_MAX or not re.fullmatch(
            CONVERSATION_ID_PATTERN, conversation_id
        ):
            return (
                f"error: conversation_id must match {CONVERSATION_ID_PATTERN}"
                f" and be at most {CONVERSATION_ID_MAX} characters"
            )
        limit = max(1, min(int(limit), limit_max))
        thread = fs_client.collection("lg_threads").document(conversation_id)
        newest = (
            thread.collection("checkpoints")
            .order_by("checkpoint_id", direction=firestore.Query.DESCENDING)
            .limit(limit)
            .stream()
        )
        checkpoints = [_checkpoint(s.id, s.to_dict()) for s in newest][::-1]
        if not checkpoints:
            return f"no checkpoints under lg_threads/{conversation_id}/checkpoints"
        # Checkpoint ids sort by time and the export holds the newest checkpoints, so
        # their writes are those at or after the oldest exported id.
        exported = {(c["checkpoint_ns"], c["checkpoint_id"]) for c in checkpoints}
        candidates = (
            thread.collection("writes")
            .where(
                filter=firestore.FieldFilter(
                    "checkpoint_id", ">=", checkpoints[0]["checkpoint_id"]
                )
            )
            .stream()
        )
        writes = [_write(s.to_dict()) for s in candidates]
        writes = sorted(
            (w for w in writes if (w["checkpoint_ns"], w["checkpoint_id"]) in exported),
            key=lambda w: (
                w["checkpoint_id"],
                w["checkpoint_ns"],
                w["task_path"],
                w["task_id"],
                w["idx"],
            ),
        )
        export = {
            "thread_id": conversation_id,
            "checkpoints": checkpoints,
            "writes": writes,
        }
        text = json.dumps(export, ensure_ascii=False)
        _write_file(ws.replay, f"{conversation_id}.json", text)
        return "\n".join(_summary(c) for c in checkpoints)

    export_checkpoints.__doc__ = "\n".join(
        [
            "Export a conversation's newest LangGraph checkpoints (Firestore",
            "lg_threads/<conversation_id>) for the replay harness.",
            "",
            f"Writes {ws.replay}/<conversation_id>.json, the --export file of",
            f"{ws.tools}/replay.py, with the checkpoints' pending writes. Returns one",
            "line per checkpoint, oldest first: doc_id | ns | step | source |",
            "node_path | keys (the channels in values_json, the state preview).",
            f"limit is how many of the newest checkpoints to take, at most {limit_max}.",
        ]
    )
    return export_checkpoints


def generate_patch(sandbox: Sandbox, ws: Workspace, base_sha: str) -> str:
    """The fix as a patch against *base_sha*, made by git inside the sandbox.

    The host never runs git on the tree the sandbox can write; it only reads the
    patch file. Renames come out as a delete and a create (``--no-renames``), the
    form the patch policy accepts. Raises PatchError when the command fails or the
    file cannot be read.
    """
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
        return _read_file(ws.out, PATCH_FILE)
    except (OSError, UnicodeDecodeError) as exc:
        raise PatchError(f"cannot read {ws.out / PATCH_FILE}: {exc}") from exc


def _checkpoint(doc_id: str, doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "doc_id": doc_id,
        "checkpoint_ns": doc.get("checkpoint_ns", ""),
        "checkpoint_id": doc["checkpoint_id"],
        "parent_checkpoint_id": doc.get("parent_checkpoint_id"),
        "checkpoint_type": doc.get("checkpoint_type"),
        "checkpoint_blob_b64": _b64(doc.get("checkpoint_blob")),
        "metadata_type": doc.get("metadata_type"),
        "metadata_blob_b64": _b64(doc.get("metadata_blob")),
        "step": doc.get("step"),
        "source": doc.get("source"),
        "values_json": doc.get("values_json") or {},
    }


def _write(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "checkpoint_ns": doc.get("checkpoint_ns", ""),
        "checkpoint_id": doc["checkpoint_id"],
        "task_id": doc.get("task_id", ""),
        "task_path": doc.get("task_path", ""),
        "idx": doc.get("idx", 0),
        "channel": doc.get("channel"),
        "value_type": doc.get("value_type"),
        "value_blob_b64": _b64(doc.get("value_blob")),
    }


def _summary(checkpoint: dict[str, Any]) -> str:
    values = checkpoint["values_json"]
    return (
        f"{checkpoint['doc_id']} | ns={checkpoint['checkpoint_ns']}"
        f" | step={checkpoint['step']} | source={checkpoint['source']}"
        f" | node_path={values.get('node_path', '')}"
        f" | keys={','.join(sorted(values))}"
    )


def _b64(blob: bytes | None) -> str | None:
    return None if blob is None else base64.b64encode(blob).decode("ascii")


def _open_in(directory: Path, name: str, flags: int) -> int:
    """Open *name* in *directory*, following a link in neither; a FIFO never blocks."""
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{directory / name} is not a regular file")
    return fd


def _read_file(directory: Path, name: str) -> str:
    with os.fdopen(_open_in(directory, name, os.O_RDONLY), "rb") as f:
        return f.read().decode("utf-8")


def _write_file(directory: Path, name: str, text: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    with os.fdopen(_open_in(directory, name, flags), "w", encoding="utf-8") as f:
        f.write(text)
