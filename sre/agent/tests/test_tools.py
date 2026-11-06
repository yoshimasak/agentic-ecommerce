import base64
import json
import operator
import shutil
import subprocess
from datetime import UTC, datetime

import pytest
from google.auth.credentials import AnonymousCredentials
from google.cloud import firestore
from google.cloud.firestore_v1 import _helpers
from google.cloud.firestore_v1.types import StructuredQuery, document
from google.cloud.firestore_v1.types import firestore as api
from google.protobuf import timestamp_pb2

from sre_agent import tools, workspace
from sre_agent.sandbox import ExecResult
from sre_agent.tools import (
    PatchError,
    generate_patch,
    make_export_checkpoints,
    make_run_in_sandbox,
)
from sre_agent.workspace import prepare_workspace

BASE_SHA = "0123456789abcdef0123456789abcdef01234567"
_OPS = {
    StructuredQuery.FieldFilter.Operator.EQUAL: operator.eq,
    StructuredQuery.FieldFilter.Operator.GREATER_THAN_OR_EQUAL: operator.ge,
    StructuredQuery.FieldFilter.Operator.GREATER_THAN: operator.gt,
    StructuredQuery.FieldFilter.Operator.LESS_THAN: operator.lt,
}


class FakeFirestoreApi:
    """Answers run_query from ``docs`` (document path -> data) under a real client.

    The client builds the query protobuf for real, so a misused query API fails
    here. Supports single field filters (alone or ANDed), order_by and limit.
    """

    def __init__(self, client):
        self._client = client
        self.docs = {}
        self.queries = []

    def run_query(self, request, metadata=None, **kwargs):
        self.queries.append(request)
        query = request["structured_query"]
        prefix = f"{request['parent']}/{query.from_[0].collection_id}/"
        rows = [
            (name, data)
            for name, data in self.docs.items()
            if name.startswith(prefix) and "/" not in name[len(prefix) :]
        ]
        for field_filter in self._field_filters(query.where):
            path = field_filter.field.field_path
            value = _helpers.decode_value(field_filter.value, self._client)
            test = _OPS[field_filter.op]
            rows = [(n, d) for n, d in rows if path in d and test(d[path], value)]
        for order in reversed(query.order_by):
            descending = order.direction == StructuredQuery.Direction.DESCENDING
            path = order.field.field_path
            rows.sort(key=lambda row: row[1][path], reverse=descending)
        limit = query.limit
        if limit is not None and not isinstance(limit, int):
            limit = limit.value
        if limit:
            rows = rows[:limit]
        now = timestamp_pb2.Timestamp()
        now.GetCurrentTime()
        return iter(
            api.RunQueryResponse(
                document=document.Document(
                    name=name,
                    fields=_helpers.encode_dict(data),
                    create_time=now,
                    update_time=now,
                ),
                read_time=now,
            )
            for name, data in rows
        )

    @staticmethod
    def _field_filters(where):
        if where.field_filter.field.field_path:
            return [where.field_filter]
        return [f.field_filter for f in where.composite_filter.filters]


def fake_firestore():
    client = firestore.Client(
        project="demo-project",
        credentials=AnonymousCredentials(),
        database="(default)",
    )
    fake = FakeFirestoreApi(client)
    client._firestore_api_internal = fake
    return client, fake


def doc_path(*parts):
    return "projects/demo-project/databases/(default)/documents/" + "/".join(parts)


class RecordingSandbox:
    def __init__(self, result=None, on_exec=None):
        self.commands = []
        self.result = result or ExecResult(0, "ok", "", 12, False)
        self.on_exec = on_exec

    def start(self):
        pass

    def close(self):
        pass

    def exec(self, command, *, workdir, timeout_s):
        self.commands.append((command, workdir, timeout_s))
        if self.on_exec:
            self.on_exec(command)
        return self.result


@pytest.fixture(autouse=True)
def harness_root(tmp_path, monkeypatch):
    """The SDK's per-run app data stays under tmp_path, never in /tmp/sre-harness."""
    monkeypatch.setattr(workspace, "HARNESS_DATA_ROOT", tmp_path / "sre-harness")


@pytest.fixture
def ws(tmp_path):
    return prepare_workspace(tmp_path / "workspace", "r1")


def test_run_in_sandbox_formats_output_and_rejects_outside_workdir(ws):
    sandbox = RecordingSandbox()
    run_in_sandbox = make_run_in_sandbox(sandbox, ws)

    assert run_in_sandbox.__name__ == "run_in_sandbox"
    doc = run_in_sandbox.__doc__
    assert "no network" in doc
    assert "no credentials" in doc
    assert f"repository root ({ws.repo})" in doc

    for outside in ("/etc", f"{ws.root}/../r2", str(ws.pristine)):
        result = run_in_sandbox("cat /etc/passwd", workdir=outside)
        assert result.startswith("exit=2\nworkdir must be inside the workspace")
    assert sandbox.commands == []

    assert run_in_sandbox("echo ok") == "exit=0\n--- stdout ---\nok\n--- stderr ---\n"
    assert sandbox.commands == [("echo ok", str(ws.repo), 300)]
    # A relative workdir is taken from the repository root.
    run_in_sandbox("pytest -q", workdir="shop/api")
    assert sandbox.commands[-1][1] == str(ws.repo / "shop" / "api")

    sandbox.result = ExecResult(124, "", "", 300_000, True)
    assert run_in_sandbox("sleep 999").endswith(
        "\n(timed out after 300s; the sandbox was restarted)"
    )


def test_export_checkpoints_writes_export_and_summary(ws):
    client, fake = fake_firestore()
    older = "1f0b6a2e-0000-6000-8000-000000000001"
    newer = "1f0b6a2e-0000-6000-8000-0000000000ff"
    latest = "1f0b6a2f-0000-6000-8000-000000000000"
    blobs = {
        "older": (b"\x82\xa1v\x04\xa2id\xd9$" + older.encode(), b"\x81\xa4step\x01"),
        "newer": (b"\x82\xa1v\x04\xa2id\xd9$" + newer.encode(), b"\x81\xa4step\x02"),
    }

    def checkpoint(cid, ns, checkpoint_id, parent, step, source, values, blob_key):
        return {
            "thread_id": cid,
            "checkpoint_ns": ns,
            "checkpoint_id": checkpoint_id,
            "parent_checkpoint_id": parent,
            "checkpoint_type": "msgpack",
            "checkpoint_blob": blobs[blob_key][0],
            "metadata_type": "msgpack",
            "metadata_blob": blobs[blob_key][1],
            "step": step,
            "source": source,
            "created_at": datetime(2026, 11, 2, 9, 31, tzinfo=UTC),
            "values_json": values,
        }

    fake.docs = {
        doc_path("lg_threads", "conv-1", "checkpoints", f"root__{older}"): checkpoint(
            "conv-1",
            "",
            older,
            None,
            1,
            "loop",
            {
                "node_path": '["load_context", "classify_intent"]',
                "locale": '"ja"',
                "intent": '"faq"',
            },
            "older",
        ),
        doc_path("lg_threads", "conv-1", "checkpoints", f"root__{newer}"): checkpoint(
            "conv-1",
            "",
            newer,
            older,
            2,
            "loop",
            {"node_path": '["load_context", "classify_intent", "brain"]'},
            "newer",
        ),
        # The answer node's write, stored under the checkpoint it ran from.
        doc_path("lg_threads", "conv-1", "writes", f"root__{older}__task-1__0"): {
            "checkpoint_ns": "",
            "checkpoint_id": older,
            "task_id": "task-1",
            "task_path": "~__pregel_pull, brain",
            "idx": 0,
            "channel": "answer",
            "value_type": "msgpack",
            "value_blob": b"\xa5hello",
            "value_json": '"hello"',
        },
        # A write of a checkpoint the export does not hold, such as one a new turn
        # stored between the two reads.
        doc_path("lg_threads", "conv-1", "writes", f"root__{latest}__task-2__0"): {
            "checkpoint_ns": "",
            "checkpoint_id": latest,
            "task_id": "task-2",
            "task_path": "~__pregel_pull, load_context",
            "idx": 0,
            "channel": "locale",
            "value_type": "msgpack",
            "value_blob": b"\xa2ja",
            "value_json": '"ja"',
        },
        # Another conversation never leaks in.
        doc_path("lg_threads", "conv-2", "checkpoints", f"root__{newer}"): checkpoint(
            "conv-2", "", newer, None, 1, "loop", {}, "newer"
        ),
    }
    export_checkpoints = make_export_checkpoints(client, ws)
    assert export_checkpoints.__name__ == "export_checkpoints"

    summary = export_checkpoints("conv-1")

    export = json.loads((ws.replay / "conv-1.json").read_text())
    assert export["thread_id"] == "conv-1"
    # Oldest first: the order the graph ran in.
    assert [c["doc_id"] for c in export["checkpoints"]] == [
        f"root__{older}",
        f"root__{newer}",
    ]
    first = export["checkpoints"][0]
    assert set(first) == {
        "doc_id",
        "checkpoint_ns",
        "checkpoint_id",
        "parent_checkpoint_id",
        "checkpoint_type",
        "checkpoint_blob_b64",
        "metadata_type",
        "metadata_blob_b64",
        "step",
        "source",
        "values_json",
    }
    assert base64.b64decode(first["checkpoint_blob_b64"]) == blobs["older"][0]
    assert base64.b64decode(first["metadata_blob_b64"]) == blobs["older"][1]
    assert export["checkpoints"][1]["parent_checkpoint_id"] == older
    assert export["writes"] == [
        {
            "checkpoint_ns": "",
            "checkpoint_id": older,
            "task_id": "task-1",
            "task_path": "~__pregel_pull, brain",
            "idx": 0,
            "channel": "answer",
            "value_type": "msgpack",
            "value_blob_b64": base64.b64encode(b"\xa5hello").decode(),
        }
    ]
    assert summary.splitlines() == [
        (
            f"root__{older} | ns= | step=1 | source=loop"
            ' | node_path=["load_context", "classify_intent"]'
            " | keys=intent,locale,node_path"
        ),
        (
            f"root__{newer} | ns= | step=2 | source=loop"
            ' | node_path=["load_context", "classify_intent", "brain"]'
            " | keys=node_path"
        ),
    ]

    # The newest checkpoint alone carries none of the older one's writes.
    assert len(export_checkpoints("conv-1", limit=1).splitlines()) == 1
    export = json.loads((ws.replay / "conv-1.json").read_text())
    assert [c["checkpoint_id"] for c in export["checkpoints"]] == [newer]
    assert export["writes"] == []
    # The limit is capped at limit_max.
    export_checkpoints("conv-1", limit=500)
    assert fake.queries[-2]["structured_query"].limit == 50

    assert export_checkpoints("conv-9").startswith("no checkpoints")
    assert not (ws.replay / "conv-9.json").exists()

    # A link the sandbox made in the workspace never makes the host write outside
    # it.
    host_file = ws.root.parent / "host-only"
    host_file.write_text("host data")
    (ws.replay / "conv-1.json").unlink()
    (ws.replay / "conv-1.json").symlink_to(host_file)
    with pytest.raises(OSError):
        export_checkpoints("conv-1")
    assert host_file.read_text() == "host data"


def test_export_checkpoints_rejects_bad_conversation_id(ws):
    client, fake = fake_firestore()
    export_checkpoints = make_export_checkpoints(client, ws)

    for bad in ("../x", "", "-x", "conv 1", "a" * 129):
        assert export_checkpoints(bad).startswith("error: conversation_id")

    assert fake.queries == []
    assert list(ws.replay.iterdir()) == []


def test_generate_patch_runs_git_in_sandbox_only(ws, tmp_path, monkeypatch):
    host_calls = []

    def host_process(*args, **kwargs):
        host_calls.append(args)
        raise AssertionError(f"the host started a process: {args}")

    monkeypatch.setattr(subprocess, "run", host_process)
    monkeypatch.setattr(subprocess, "Popen", host_process)
    patch = "diff --git a/shop/api/x.py b/shop/api/x.py\n-a\n+b\n"
    sandbox = RecordingSandbox(
        result=ExecResult(0, "", "", 40, False),
        on_exec=lambda command: (ws.out / "fix.patch").write_text(patch),
    )

    assert generate_patch(sandbox, ws, BASE_SHA) == patch
    command = (
        f"git -C {ws.repo} add -A && git -C {ws.repo} diff --cached --no-color"
        f" --no-ext-diff --no-textconv --no-renames --full-index {BASE_SHA}"
        f" > {ws.out}/fix.patch"
    )
    assert sandbox.commands == [(command, str(ws.repo), tools.PATCH_TIMEOUT_S)]
    assert host_calls == []

    sandbox.result = ExecResult(128, "", "fatal: bad revision", 40, False)
    with pytest.raises(PatchError, match="fatal: bad revision"):
        generate_patch(sandbox, ws, BASE_SHA)

    # Only a hex SHA reaches the shell.
    with pytest.raises(PatchError):
        generate_patch(sandbox, ws, "main; rm -rf /")
    assert len(sandbox.commands) == 2

    # The sandbox can write anything under the workspace: the host never follows a
    # link it made to read a host file.
    host_file = tmp_path / "host-only"
    host_file.write_text("host data")

    def plant_link(command):
        (ws.out / "fix.patch").unlink(missing_ok=True)
        (ws.out / "fix.patch").symlink_to(host_file)

    sandbox.result, sandbox.on_exec = ExecResult(0, "", "", 40, False), plant_link
    with pytest.raises(PatchError):
        generate_patch(sandbox, ws, BASE_SHA)

    # Nor a link that replaces the out directory itself.
    host_dir = tmp_path / "host-dir"
    host_dir.mkdir()
    (host_dir / "fix.patch").write_text("host data")

    def swap_out_dir(command):
        shutil.rmtree(ws.out)
        ws.out.symlink_to(host_dir)

    sandbox.on_exec = swap_out_dir
    with pytest.raises(PatchError):
        generate_patch(sandbox, ws, BASE_SHA)
