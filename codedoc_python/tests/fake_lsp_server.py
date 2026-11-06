#!/usr/bin/env python3
"""Scripted fake LSP server (stdio) for lsp_client and py_session unit tests.

Forked from codedoc_java/tests/fake_lsp_server.py; the configuration section
is "python" and a JSON script (argv[1], optional) makes it act like pyright.

Method-name behaviours (lsp_client tests):
  ping            -> result {"pong": <params>}
  slow            -> result {"pong": "slow"} after 0.15s
  split_pong      -> result {"pong": "split"}, frame written in 3 chunks
  echo_via_config -> asks workspace/configuration for section "python",
                     answers {"config": <client result>}
  ask_config      -> asks workspace/configuration with params["items"],
                     answers {"config": <client result>}
  do_caps_progress-> asks client/registerCapability and
                     window/workDoneProgress/create, emits $/progress
                     begin+end, answers {"acks": [<reg>, <prog>]}
  ask_methods     -> sends each method in params["methods"] as a server
                     request, answers {"replies": [{"result", "error"}, ...]}
  ask_folders     -> asks workspace/workspaceFolders, answers {"folders": ...}
  emit_status_sequence
                  -> emits params["notifications"] ({"method", "params",
                     "delay_ms"}), answers {"emitted": <count>}
  emit_garbage    -> writes an empty frame and a frame with invalid JSON,
                     then answers {"after": "garbage"}
  boom            -> error {code: -32099, message: "boom failed"}
  sleepy          -> never answered
  die             -> exits at once without answering
  stop_reading    -> answers {"stopped": true}, then stops reading its input
  fake/state      -> answers the recorded state (see _state), including the
                     ids of $/cancelRequest notifications

Pyright-like behaviours (py_session tests), driven by the script:
  initialize      -> capabilities; params recorded
  initialized     -> asks workspace/configuration for script["config_sections"]
                     (scopeUri = rootUri), sends client/registerCapability,
                     window/workDoneProgress/create, workspace/diagnostic/refresh
                     and bogus/serverRequest, records the replies, then emits
                     script["logs"] as window/logMessage (script["log_delay"]
                     seconds apart), then $/progress begin+end when
                     script["progress_end"] is true
  didOpen/didClose-> recorded; definition/typeDefinition/hover answer null
                     for files that are not open, like pyright
  textDocument/definition|typeDefinition|hover
                  -> script["answers"] entry with the same method, path, line
                     and character ({"result", "delay"}), else null
  script["crash_on"] = {"method": M, "after": N}: exit on the (N+1)-th M request
"""

import json
import os
import sys
import threading
import time
from urllib.parse import unquote, urlparse

_out_lock = threading.Lock()
_next_id = 1000
_pending_server: dict[int, dict] = {}
_pending_cond = threading.Condition()
_state_lock = threading.Lock()

SCRIPT: dict = {}
STATE: dict = {"initialize": None, "config": [], "replies": {}, "opened": [], "closed": [],
               "open_now": set(), "texts": {}, "requests": [], "cancelled": []}
_counts: dict[str, int] = {}

_DEFAULT_LOGS = ["Pyright language server 1.1.414 starting", "Found 2 source files"]
_DEFAULT_SECTIONS = ["python", "python.analysis", "pyright"]


def _path(uri: str) -> str:
    return unquote(urlparse(uri).path)


def write_msg(msg: dict, chunks: int = 1):
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    frame = b"Content-Length: %d\r\n\r\n" % len(body) + body
    with _out_lock:
        if chunks <= 1:
            sys.stdout.buffer.write(frame)
            sys.stdout.buffer.flush()
        else:
            step = max(1, len(frame) // chunks)
            for i in range(0, len(frame), step):
                sys.stdout.buffer.write(frame[i:i + step])
                sys.stdout.buffer.flush()
                time.sleep(0.02)


def read_msg():
    headers = b""
    while not headers.endswith(b"\r\n\r\n"):
        b = sys.stdin.buffer.read(1)
        if not b:
            return None
        headers += b
    length = 0
    for line in headers.decode().split("\r\n"):
        if line.lower().startswith("content-length:"):
            length = int(line.split(":", 1)[1])
    body = sys.stdin.buffer.read(length)
    return json.loads(body)


def server_request(method: str, params) -> dict:
    """Send a server->client request and block until the client responds."""
    global _next_id
    with _pending_cond:
        rid = _next_id
        _next_id += 1
    write_msg({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    with _pending_cond:
        while rid not in _pending_server:
            _pending_cond.wait(timeout=5)
        return _pending_server.pop(rid)


def log(message: str, kind: int = 3):
    write_msg({"jsonrpc": "2.0", "method": "window/logMessage",
               "params": {"type": kind, "message": message}})


def _state() -> dict:
    with _state_lock:
        return {
            "initialize": STATE["initialize"],
            "config": STATE["config"],
            "replies": STATE["replies"],
            "opened": list(STATE["opened"]),
            "closed": list(STATE["closed"]),
            "texts": dict(STATE["texts"]),
            "requests": list(STATE["requests"]),
            "cancelled": list(STATE["cancelled"]),
            "cwd": os.getcwd(),
            "env": {k: os.environ.get(k) for k in (
                "VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "PYTHONPATH", "PYTHONHOME",
                "PYRIGHT_PYTHON_FORCE_VERSION", "PYRIGHT_PYTHON_PYLANCE_VERSION", "KEEP_ME")},
        }


def after_initialized():
    root = (STATE["initialize"] or {}).get("rootUri")
    sections = SCRIPT.get("config_sections", _DEFAULT_SECTIONS)
    resp = server_request("workspace/configuration",
                          {"items": [{"scopeUri": root, "section": s} for s in sections]})
    with _state_lock:
        STATE["config"] = [{"section": s, "answer": a}
                           for s, a in zip(sections, resp.get("result") or [])]
    for method, params in (("client/registerCapability", {"registrations": []}),
                           ("window/workDoneProgress/create", {"token": "t-1"}),
                           ("workspace/diagnostic/refresh", None),
                           ("bogus/serverRequest", {"x": 1})):
        reply = server_request(method, params)
        with _state_lock:
            STATE["replies"][method] = {"result": reply.get("result"),
                                        "error": reply.get("error")}
    for message in SCRIPT.get("logs", _DEFAULT_LOGS):
        time.sleep(float(SCRIPT.get("log_delay", 0)))
        log(message)
    if SCRIPT.get("progress_end"):
        for kind in ("begin", "end"):
            write_msg({"jsonrpc": "2.0", "method": "$/progress",
                       "params": {"token": "t-1", "value": {"kind": kind}}})


def scripted(method: str, mid, params: dict):
    uri = ((params or {}).get("textDocument") or {}).get("uri", "")
    path = _path(uri)
    pos = (params or {}).get("position") or {}
    with _state_lock:
        STATE["requests"].append({"method": method, "path": path,
                                  "line": pos.get("line"), "character": pos.get("character")})
        is_open = path in STATE["open_now"]
    crash = SCRIPT.get("crash_on")
    if crash and crash.get("method") == method:
        seen = _counts.get(method, 0)
        _counts[method] = seen + 1
        if seen >= int(crash.get("after", 0)):
            os._exit(3)
    result = None
    for ans in SCRIPT.get("answers", []):
        if (ans.get("method") == method and ans.get("path") == path
                and ans.get("line") == pos.get("line")
                and ans.get("character") == pos.get("character")):
            time.sleep(float(ans.get("delay", 0)))
            result = ans.get("result")
            break
    write_msg({"jsonrpc": "2.0", "id": mid, "result": result if is_open else None})


def handle(msg: dict):
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params")

    if method == "initialize":
        with _state_lock:
            STATE["initialize"] = params
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {
            "definitionProvider": True, "typeDefinitionProvider": True,
            "declarationProvider": True, "hoverProvider": True,
            "textDocumentSync": 2}}})
    elif method in ("textDocument/definition", "textDocument/typeDefinition",
                    "textDocument/hover"):
        scripted(method, mid, params)
    elif method == "fake/state":
        write_msg({"jsonrpc": "2.0", "id": mid, "result": _state()})
    elif method == "ping":
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"pong": params}})
    elif method == "slow":
        time.sleep(0.15)
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"pong": "slow"}})
    elif method == "split_pong":
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"pong": "split"}}, chunks=3)
    elif method == "echo_via_config":
        resp = server_request("workspace/configuration", {"items": [{"section": "python"}]})
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"config": resp.get("result")}})
    elif method == "ask_config":
        resp = server_request("workspace/configuration", {"items": params["items"]})
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"config": resp.get("result")}})
    elif method == "do_caps_progress":
        reg = server_request("client/registerCapability", {"registrations": []})
        prog = server_request("window/workDoneProgress/create", {"token": "load-1"})
        write_msg({"jsonrpc": "2.0", "method": "$/progress",
                   "params": {"token": "load-1", "value": {"kind": "begin", "title": "loading"}}})
        write_msg({"jsonrpc": "2.0", "method": "$/progress",
                   "params": {"token": "load-1", "value": {"kind": "end"}}})
        write_msg({"jsonrpc": "2.0", "id": mid,
                   "result": {"acks": [reg.get("result"), prog.get("result")]}})
    elif method == "ask_methods":
        replies = []
        for m in params["methods"]:
            resp = server_request(m, None)
            replies.append({"result": resp.get("result"), "error": resp.get("error")})
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"replies": replies}})
    elif method == "ask_folders":
        resp = server_request("workspace/workspaceFolders", None)
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"folders": resp.get("result")}})
    elif method == "emit_status_sequence":
        notifications = (params.get("notifications", []) if isinstance(params, dict)
                         else (params or []))
        for notification in notifications:
            delay_ms = notification.get("delay_ms", 0)
            if delay_ms:
                time.sleep(float(delay_ms) / 1000)
            write_msg({"jsonrpc": "2.0", "method": notification["method"],
                       "params": notification.get("params")})
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"emitted": len(notifications)}})
    elif method == "emit_garbage":
        with _out_lock:
            sys.stdout.buffer.write(b"Content-Length: 0\r\n\r\n")
            sys.stdout.buffer.write(b"Content-Length: 5\r\n\r\nnot{j")
            sys.stdout.buffer.flush()
        write_msg({"jsonrpc": "2.0", "id": mid, "result": {"after": "garbage"}})
    elif method == "boom":
        write_msg({"jsonrpc": "2.0", "id": mid,
                   "error": {"code": -32099, "message": "boom failed"}})
    elif method == "sleepy":
        pass
    elif method == "die":
        os._exit(1)
    elif method == "shutdown":
        write_msg({"jsonrpc": "2.0", "id": mid, "result": None})


def on_notification(msg: dict):
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialized":
        threading.Thread(target=after_initialized, daemon=True).start()
    elif method == "textDocument/didOpen":
        doc = params["textDocument"]
        path = _path(doc["uri"])
        with _state_lock:
            STATE["opened"].append(path)
            STATE["open_now"].add(path)
            STATE["texts"][path] = doc.get("text")
    elif method == "textDocument/didClose":
        path = _path(params["textDocument"]["uri"])
        with _state_lock:
            STATE["closed"].append(path)
            STATE["open_now"].discard(path)
    elif method == "$/cancelRequest":
        with _state_lock:
            STATE["cancelled"].append(params.get("id"))
    elif method == "exit":
        os._exit(0)


def main():
    if len(sys.argv) > 1:
        with open(sys.argv[1], encoding="utf-8") as f:
            SCRIPT.update(json.load(f))
    while True:
        msg = read_msg()
        if msg is None:
            return
        if "method" not in msg and "id" in msg:
            with _pending_cond:
                _pending_server[msg["id"]] = msg
                _pending_cond.notify_all()
            continue
        if "id" not in msg:
            on_notification(msg)
            continue
        if msg.get("method") == "stop_reading":
            write_msg({"jsonrpc": "2.0", "id": msg["id"], "result": {"stopped": True}})
            time.sleep(3600)
        threading.Thread(target=handle, args=(msg,), daemon=True).start()


if __name__ == "__main__":
    main()
