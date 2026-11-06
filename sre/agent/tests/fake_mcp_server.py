"""A minimal MCP server for the selfcheck tests: stdlib only, two pages of tools.

As a script it serves stdio: ``python fake_mcp_server.py REPORT [--silent]`` first
writes its environment and argv to REPORT as JSON. ``--silent`` never answers.
"""

import json
import os
import sys

PAGES = {
    None: (["get_file_contents", "list_issues"], "page-2"),
    "page-2": (["search_code"], None),
}
TOOL_NAMES = [name for names, _ in PAGES.values() for name in names]


def handle(message: dict) -> dict | None:
    """The JSON-RPC response to *message*, or None for a notification."""
    if "id" not in message:
        return None
    method, params = message["method"], message.get("params") or {}
    if method == "initialize":
        result = {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "0"},
        }
    elif method == "tools/list" and params.get("cursor") in PAGES:
        names, next_cursor = PAGES[params.get("cursor")]
        result = {
            "tools": [{"name": n, "inputSchema": {"type": "object"}} for n in names]
        }
        if next_cursor:
            result["nextCursor"] = next_cursor
    else:
        error = {"code": -32601, "message": f"unsupported: {method} {params}"}
        return {"jsonrpc": "2.0", "id": message["id"], "error": error}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def main(report: str, silent: bool) -> None:
    with open(report, "w") as f:
        json.dump({"env": dict(os.environ), "argv": sys.argv}, f)
    for line in sys.stdin:
        response = None if silent else handle(json.loads(line))
        if response is not None:
            print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main(sys.argv[1], "--silent" in sys.argv[2:])
