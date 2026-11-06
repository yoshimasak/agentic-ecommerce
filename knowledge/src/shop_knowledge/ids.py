"""Graph IDs and snapshot names, exactly as codedoc computes them.

`make_id` copies `graph_generator.pipeline._make_id`, and `snapshot_name` copies
`graph_generator.py_model.snapshot_name`, so rows written here join the rows codedoc writes.
"""

import hashlib
import re

ID_PREFIX = "a"
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


def make_id(kind: str, repo: str, relpath: str, qualname: str, prefix: str = ID_PREFIX) -> str:
    """Node ID: prefix + 16 hex chars of sha256 over (kind, repo, relpath, qualname).

    The parts are joined with NUL, which no path or name contains, so distinct inputs never
    hash the same text.
    """
    raw = "\x00".join((kind, repo, relpath, qualname))
    h = hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return f"{prefix}_{h}"


def edge_id(table: str, source: str, target: str) -> str:
    """Edge ID: a hash of (table, source node ID, target node ID)."""
    return make_id("edge", table, source, target)


def snapshot_name(repo: str, sha: str) -> str:
    """Repo name of a revision snapshot: '<repo>@<first 12 hex digits of sha>'.

    sha must be a full 40-character lower-case hex commit SHA; anything else (a short or
    upper-case SHA, a trailing newline) raises ValueError.
    """
    if not isinstance(sha, str) or not _COMMIT_SHA.fullmatch(sha):
        raise ValueError(f"not a full 40-character lower-case commit SHA: {sha!r}")
    return f"{repo}@{sha[:12]}"
