"""Unit tests for graph_generator.lsp_client against the scripted fake stdio server."""

import asyncio
import os
import sys
import unicodedata

import pytest

from graph_generator.lsp_client import (
    LspClient,
    LspConnectionError,
    LspError,
    LspTimeout,
    path_to_uri,
    uri_to_path,
)

FAKE = [sys.executable, os.path.join(os.path.dirname(__file__), "fake_lsp_server.py")]
LOG = "window/logMessage"


def run(coro):
    return asyncio.run(coro)


async def _started(**kwargs):
    client = LspClient(FAKE, cwd=os.path.dirname(__file__), **kwargs)
    await client.start()
    return client


@pytest.mark.parametrize("path, encoded", [
    ("/tmp/plain/a.py", "file:///tmp/plain/a.py"),
    ("/tmp/with space/a.py", "file:///tmp/with%20space/a.py"),
    ("/tmp/hash#dir/a.py", "file:///tmp/hash%23dir/a.py"),
    ("/tmp/100%/a.py", "file:///tmp/100%25/a.py"),
    ("/tmp/会計/計算.py", "file:///tmp/%E4%BC%9A%E8%A8%88/%E8%A8%88%E7%AE%97.py"),
    ("/tmp/q?x=1&y;z/@a+b,c/a.py",
     "file:///tmp/q%3Fx%3D1%26y%3Bz/%40a%2Bb%2Cc/a.py"),
])
def test_path_to_uri_encodes_and_round_trips(path, encoded):
    assert path_to_uri(path) == encoded
    assert uri_to_path(encoded) == path


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_uri_round_trip_keeps_unicode_normalization(form):
    path = unicodedata.normalize(form, "/tmp/がっこう/データ.py")
    back = uri_to_path(path_to_uri(path))
    assert back == path
    assert unicodedata.is_normalized(form, back)


def test_undecodable_path_bytes_round_trip_through_fsencode():
    path = os.fsdecode(b"/tmp/\xff\xfe dir/a.py")
    assert path_to_uri(path) == "file:///tmp/%FF%FE%20dir/a.py"
    assert uri_to_path(path_to_uri(path)) == path


def test_uri_to_path_decodes_pyright_style_uris():
    uri = ("file:///tmp/plan/proj%20%231%20100%25%20%E4%BC%9A%E8%A8%88/src/"
           "%E4%BC%9A%E8%A8%88/%E8%A8%88%E7%AE%97.py")
    assert uri_to_path(uri) == "/tmp/plan/proj #1 100% 会計/src/会計/計算.py"


def test_uri_to_path_rejects_non_file_uris():
    with pytest.raises(ValueError):
        uri_to_path("untitled:Untitled-1")


def test_path_to_uri_makes_relative_paths_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert uri_to_path(path_to_uri("x y.py")) == os.path.join(str(tmp_path), "x y.py")


def test_request_response_correlation_out_of_order():
    async def body():
        client = await _started()
        try:
            slow_task = asyncio.ensure_future(client.request("slow", None))
            fast = await client.request("ping", {"n": 1})
            assert fast == {"pong": {"n": 1}}
            assert await slow_task == {"pong": "slow"}
        finally:
            await client.stop()
    run(body())


def test_framing_survives_split_frames():
    async def body():
        client = await _started()
        try:
            assert await client.request("split_pong", None) == {"pong": "split"}
        finally:
            await client.stop()
    run(body())


def test_empty_and_invalid_frames_are_skipped():
    async def body():
        client = await _started()
        try:
            assert await client.request("emit_garbage", None) == {"after": "garbage"}
            assert await client.request("ping", 2) == {"pong": 2}
        finally:
            await client.stop()
    run(body())


def test_configuration_is_answered_per_section_and_scope():
    seen = []

    def answer(section, scope):
        seen.append((section, scope))
        if section == "python.analysis":
            return {"diagnosticMode": "openFilesOnly", "scope": scope}
        return None

    async def body():
        client = await _started(config_answer=answer)
        try:
            items = [{"section": "python.analysis", "scopeUri": "file:///ws/a"},
                     {"section": "python.analysis", "scopeUri": "file:///ws/b"},
                     {"section": "pyright", "scopeUri": "file:///ws/a"},
                     {"section": "python.analysis"}]
            result = await client.request("ask_config", {"items": items})
            assert result == {"config": [
                {"diagnosticMode": "openFilesOnly", "scope": "file:///ws/a"},
                {"diagnosticMode": "openFilesOnly", "scope": "file:///ws/b"},
                None,
                {"diagnosticMode": "openFilesOnly", "scope": None}]}
        finally:
            await client.stop()
    run(body())
    assert seen == [("python.analysis", "file:///ws/a"), ("python.analysis", "file:///ws/b"),
                    ("pyright", "file:///ws/a"), ("python.analysis", None)]


def test_configuration_without_answer_function_is_null_per_item():
    async def body():
        client = await _started()
        try:
            assert await client.request("echo_via_config", None) == {"config": [None]}
        finally:
            await client.stop()
    run(body())


@pytest.mark.parametrize("method", [
    "workspace/diagnostic/refresh", "workspace/semanticTokens/refresh",
    "workspace/inlayHint/refresh", "client/registerCapability",
    "client/unregisterCapability", "window/workDoneProgress/create",
    "window/showMessageRequest", "bogus/serverRequest",
])
def test_server_requests_get_null_results_not_errors(method):
    async def body():
        client = await _started()
        try:
            result = await client.request("ask_methods", {"methods": [method]})
            assert result == {"replies": [{"result": None, "error": None}]}
            assert client.is_alive
        finally:
            await client.stop()
    run(body())


def test_register_capability_and_progress_create_are_acknowledged():
    async def body():
        client = await _started(watch_notifications={"$/progress"})
        try:
            assert await client.request("do_caps_progress", None) == {"acks": [None, None]}
            end = await client.wait_notification(
                "$/progress", lambda p: p["value"]["kind"] == "end", timeout=2.0)
            assert end == {"token": "load-1", "value": {"kind": "end"}}
        finally:
            await client.stop()
    run(body())


def test_workspace_folders_answer_uses_encoded_uris():
    async def body():
        client = await _started(workspace_folders=["/a/proj #1 会計"])
        try:
            result = await client.request("ask_folders", None)
            assert result == {"folders": [
                {"uri": "file:///a/proj%20%231%20%E4%BC%9A%E8%A8%88", "name": "proj #1 会計"}]}
        finally:
            await client.stop()
    run(body())


def test_error_response_raises_lsp_error():
    async def body():
        client = await _started()
        try:
            with pytest.raises(LspError) as exc:
                await client.request("boom", None)
            assert exc.value.code == -32099
            assert "boom failed" in str(exc.value)
        finally:
            await client.stop()
    run(body())


def test_request_timeout_raises_cancels_and_cleans_pending():
    async def body():
        client = await _started()
        try:
            with pytest.raises(LspTimeout):
                await client.request("sleepy", None, timeout=0.2)
            assert client.pending_count == 0
            assert await client.request("ping", 1) == {"pong": 1}
            state = await client.request("fake/state", None)
            assert state["cancelled"] == [1]
        finally:
            await client.stop()
    run(body())


def test_server_crash_fails_pending_requests():
    async def body():
        client = await _started()
        try:
            with pytest.raises(LspConnectionError):
                await client.request("die", None, timeout=5.0)
            assert not client.is_alive
            with pytest.raises(LspConnectionError):
                await client.request("ping", None)
        finally:
            await client.stop()
    run(body())


def test_server_crash_fails_notification_waiters():
    async def body():
        client = await _started(watch_notifications={LOG})
        try:
            waiter = asyncio.ensure_future(client.wait_notification(LOG, timeout=30.0))
            await asyncio.sleep(0.05)
            with pytest.raises(LspConnectionError):
                await client.request("die", None, timeout=5.0)
            with pytest.raises(LspConnectionError):
                await waiter
            with pytest.raises(LspConnectionError):
                await client.wait_notification(LOG, timeout=30.0)
        finally:
            await client.stop()
    run(body())


def test_a_server_that_stops_reading_breaks_the_session_within_the_timeout():
    async def body():
        client = await _started(default_timeout=0.5)
        try:
            assert await client.request("stop_reading", None) == {"stopped": True}
            with pytest.raises(LspConnectionError):
                await client.notify("textDocument/didOpen", {"text": "x" * 5_000_000})
            with pytest.raises(LspConnectionError):
                await client.request("ping", 1)
        finally:
            await client.stop()
        assert not client.is_alive
    run(body())


def test_stop_terminates_process_and_is_idempotent():
    async def body():
        client = await _started()
        await client.request("ping", None)
        await client.stop()
        assert not client.is_alive
        await client.stop()
        with pytest.raises(LspConnectionError):
            await client.request("ping", None)
        with pytest.raises(LspConnectionError):
            await client.notify("x", None)
    run(body())


def test_notify_does_not_expect_response():
    async def body():
        client = await _started()
        try:
            await client.notify("textDocument/didOpen",
                                {"textDocument": {"uri": "file:///x", "text": ""}})
            assert await client.request("ping", "after") == {"pong": "after"}
        finally:
            await client.stop()
    run(body())


def _logs(messages, delay_ms=0):
    return {"notifications": [{"method": LOG, "params": {"type": 3, "message": m},
                               "delay_ms": delay_ms} for m in messages]}


@pytest.mark.parametrize("trailing", [60, 10_050])
def test_match_is_taken_on_arrival_even_when_many_more_follow(trailing):
    async def body():
        client = LspClient(["unused"], cwd=".", watch_notifications={LOG})
        waiter = asyncio.ensure_future(client.wait_notification(
            LOG, lambda p: p["message"].startswith("Found "), timeout=0.5))
        await asyncio.sleep(0)
        for message in ["Found 3 source files"] + [f"noise {i}" for i in range(trailing)]:
            await client._handle({"jsonrpc": "2.0", "method": LOG,
                                  "params": {"type": 3, "message": message}})
        return await waiter
    assert run(body())["message"] == "Found 3 source files"


def test_wait_after_the_burst_still_finds_the_early_match():
    async def body():
        client = await _started(watch_notifications={LOG})
        try:
            msgs = ["Pyright language server 1.1.414 starting"] + [f"noise {i}" for i in range(70)]
            await client.request("emit_status_sequence", _logs(msgs))
            params = await client.wait_notification(
                LOG, lambda p: "language server" in p["message"], timeout=0.01)
            assert params["message"] == "Pyright language server 1.1.414 starting"
            assert client.notification_count(LOG) == 71
            assert client.notification_count(LOG, lambda p: p["message"] == "noise 69") == 1
        finally:
            await client.stop()
    run(body())


def test_predicate_wait_skips_non_matching_notifications():
    async def body():
        client = await _started(watch_notifications={LOG})
        try:
            emit = asyncio.ensure_future(client.request(
                "emit_status_sequence", _logs(["a", "b", "ready"], delay_ms=10)))
            params = await client.wait_notification(
                LOG, lambda p: p["message"] == "ready", timeout=2.0)
            assert params == {"type": 3, "message": "ready"}
            assert [p["message"] for p in client.notification_params[LOG]] == ["a", "b", "ready"]
            assert await emit == {"emitted": 3}
        finally:
            await client.stop()
    run(body())


def test_predicate_that_raises_counts_as_no_match():
    async def body():
        client = await _started(watch_notifications={LOG})
        try:
            await client.request("emit_status_sequence", _logs(["x"]))
            with pytest.raises(LspTimeout):
                await client.wait_notification(LOG, lambda p: p["missing"], timeout=0.1)
        finally:
            await client.stop()
    run(body())


def test_wait_notification_times_out_and_rejects_unwatched_methods():
    async def body():
        client = await _started(watch_notifications={"never/happens"})
        try:
            with pytest.raises(LspTimeout):
                await client.wait_notification("never/happens", timeout=0.2)
            with pytest.raises(LspTimeout):
                await client.wait_notification(LOG, timeout=0.2)
        finally:
            await client.stop()
    run(body())


def test_unwatched_notifications_are_not_recorded():
    async def body():
        client = await _started(watch_notifications={"$/progress"})
        try:
            await client.request("emit_status_sequence", _logs(["x"]))
            assert client.notification_count(LOG) == 0
            assert LOG not in client.notification_params
        finally:
            await client.stop()
    run(body())


def test_env_and_cwd_are_passed_to_the_server(tmp_path):
    async def body():
        client = LspClient(FAKE, cwd=str(tmp_path), env={**os.environ, "KEEP_ME": "1"})
        await client.start()
        try:
            state = await client.request("fake/state", None)
            assert state["cwd"] == str(tmp_path)
            assert state["env"]["KEEP_ME"] == "1"
        finally:
            await client.stop()
    run(body())
