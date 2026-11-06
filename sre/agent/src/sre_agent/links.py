"""Links to the sources of evidence.

The Logs Explorer and Firestore console formats are observed conventions; Google
documents neither. So the renderer prints a checkpoint's REST resource name next to
its console link.
"""

from datetime import UTC, datetime
from urllib.parse import quote


def code_url(repo: str, sha: str, path: str, line: int) -> str:
    return f"https://github.com/{repo}/blob/{sha}/{quote(path, safe='/')}#L{line}"


def commit_url(repo: str, sha: str) -> str:
    return f"https://github.com/{repo}/commit/{quote(sha, safe='')}"


def pull_url(repo: str, number: int) -> str:
    return f"https://github.com/{repo}/pull/{number}"


def issue_url(repo: str, number: int) -> str:
    return f"https://github.com/{repo}/issues/{number}"


def log_filter_value(value: str) -> str:
    """*value* as a double-quoted string of the Logging query language."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def log_entry_url(project: str, insert_id: str, ts: datetime) -> str:
    """The Logs Explorer opened at one entry, with an hour of context around it."""
    query = quote(f"insertId={log_filter_value(insert_id)}", safe="")
    cursor = utc_text(ts)
    return (
        f"https://console.cloud.google.com/logs/query;query={query};"
        f"cursorTimestamp={cursor};duration=PT1H?project={project}"
    )


def langfuse_trace_url(ui_base: str, trace_id: str) -> str:
    return f"{ui_base.rstrip('/')}/traces/{quote(trace_id, safe='')}"


def checkpoint_doc_id(ns: str, checkpoint_id: str) -> str:
    """The checkpoint's document id under ``lg_threads/<thread>/checkpoints``, as
    Cymbal Store's checkpointer writes it: the namespace (``root`` when empty) with ``/``
    and ``:`` replaced by ``_``, then ``__`` and the checkpoint id."""
    ns_key = (ns or "root").replace("/", "_").replace(":", "_")
    return f"{ns_key}__{checkpoint_id}"


def checkpoint_console_url(
    project: str, database: str, thread_id: str, doc_id: str
) -> str:
    # コンソールは既定データベース ``(default)`` を ``-default-`` と表記する。
    console_db = "-default-" if database == "(default)" else database
    return (
        f"https://console.cloud.google.com/firestore/databases/{console_db}/data/panel/"
        f"lg_threads/{quote(thread_id, safe='')}/checkpoints/{quote(doc_id, safe='')}"
        f"?project={project}"
    )


def checkpoint_resource_name(
    project: str, database: str, thread_id: str, doc_id: str
) -> str:
    """The checkpoint document's REST resource name."""
    return (
        f"projects/{project}/databases/{database}/documents/"
        f"lg_threads/{thread_id}/checkpoints/{doc_id}"
    )


def revision_console_url(project: str, region: str, service: str) -> str:
    """The service's revision list in the Cloud Run console."""
    return (
        f"https://console.cloud.google.com/run/detail/{region}/"
        f"{quote(service, safe='')}/revisions?project={project}"
    )


def utc_text(ts: datetime) -> str:
    """*ts* in UTC as ``%Y-%m-%dT%H:%M:%S.%fZ``; a time without a zone is UTC."""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
