"""Incidents in the knowledge graph: the writer, similar-incident search and snapshot lookup.

Rows go to codedoc's `Incidents` table and its edge tables `IncidentCausedBy`,
`IncidentFixedBy` and `IncidentInvolves`, with codedoc's IDs, so they join the rows that
codedoc's `history` and `generate graph` write. The queries are the gql skill cookbook's H1
(the snapshot to read for a commit) and H7 (past incidents similar to a text).
"""

import re
from datetime import datetime, timezone
from typing import Literal

from google.cloud.spanner_v1 import param_types
from pydantic import BaseModel, Field, field_validator, model_validator

from .ids import edge_id, make_id, snapshot_name

REPO = "agentic-ecommerce"
TEXT_MAX = 4000

# Columns per table in codedoc's write_columns order; incident_rows builds rows in this order.
COLUMNS = {
    "Incidents": ["incident_id", "incident_key", "title", "summary", "root_cause", "status",
                  "started_at", "resolved_at", "issue_number", "issue_url", "revision", "sha",
                  "lg_node", "error_signature", "repo"],
    "IncidentCausedBy": ["edge_id", "incident_id", "commit_id", "confidence"],
    "IncidentFixedBy": ["edge_id", "incident_id", "pr_id"],
    "IncidentInvolves": ["edge_id", "incident_id", "method_id", "role"],
}
# The node table and key column each edge points to; the key is column 2 of the edge's rows.
_TARGETS = {
    "IncidentCausedBy": ("Commits", "commit_id"),
    "IncidentFixedBy": ("PullRequests", "pr_id"),
    "IncidentInvolves": ("Methods", "method_id"),
}
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
_SHA_OR_PREFIX = re.compile(r"[0-9a-f]{40}|[0-9a-f]{12}")
_STRING = param_types.STRING

# Cookbook H1.
_NEAREST_SNAPSHOT_SQL = """
SELECT c.snapshot AS snapshot, c.sha AS sha, c.position AS position
FROM Commits c
WHERE c.repo = @base_repo AND c.snapshot <> ''
  AND c.position <= (SELECT d.position FROM Commits d
                     WHERE d.repo = @base_repo AND STARTS_WITH(d.sha, @sha)
                     ORDER BY d.position DESC LIMIT 1)
ORDER BY c.position DESC
LIMIT 1
"""

# Cookbook H7, with LIMIT @k.
_SIMILAR_SQL = """
SELECT i.incident_key AS incident_key, i.title AS title, i.issue_url AS issue_url, i.root_cause AS root_cause,
       p.url AS fix_pr_url, COSINE_DISTANCE(i.embedding, q.qv) AS distance
FROM Incidents i
CROSS JOIN (SELECT embeddings.values AS qv FROM ML.PREDICT(MODEL HistoryEmbedding,
            (SELECT @text AS content, 'RETRIEVAL_QUERY' AS task_type))) q
LEFT JOIN IncidentFixedBy f ON f.incident_id = i.incident_id
LEFT JOIN PullRequests p ON p.pr_id = f.pr_id
WHERE i.repo = @base_repo AND i.embedding IS NOT NULL
ORDER BY distance
LIMIT @k
"""

# A raw string: Spanner reads '\n' in the SQL as a newline escape.
_EMBED_SQL = r"""
UPDATE Incidents i
SET embedding = (SELECT embeddings.values FROM ML.PREDICT(MODEL HistoryEmbedding,
    (SELECT CONCAT(i.title, '\n', i.summary, '\n', i.root_cause, '\n', i.error_signature) AS content,
            'RETRIEVAL_DOCUMENT' AS task_type)))
WHERE i.incident_id = @id
"""


def _utc(value: datetime) -> str:
    """*value* in UTC as YYYY-MM-DDTHH:MM:SSZ.

    A naive datetime raises ValueError: its time zone is unknown, so any conversion would be
    a guess.
    """
    if value.utcoffset() is None:
        raise ValueError(f"datetime without a time zone: {value.isoformat()}")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class IncidentRecord(BaseModel):
    """One incident. `methods` are (path, qualname, role) at the failing revision `sha`.

    `role` is "cause" or "symptom", codedoc's INCIDENT_ROLES. `caused_by_confidence` is a
    percentage, 0 to 100.
    """

    incident_key: str
    title: str
    summary: str
    root_cause: str
    status: Literal["open", "resolved"]
    started_at: datetime
    resolved_at: datetime | None = None
    issue_number: int = 0
    issue_url: str = ""
    revision: str = ""
    sha: str = ""
    lg_node: str = ""
    error_signature: str = ""
    caused_by_sha: str | None = None
    caused_by_confidence: int = Field(default=0, ge=0, le=100)
    fixed_by_pr: int | None = None
    methods: list[tuple[str, str, Literal["cause", "symptom"]]] = []

    @field_validator("started_at", "resolved_at")
    @classmethod
    def _time_zone_required(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            _utc(value)                   # a naive datetime raises ValueError
        return value

    @model_validator(mode="after")
    def _methods_need_full_sha(self) -> "IncidentRecord":
        if self.methods and not _COMMIT_SHA.fullmatch(self.sha):
            raise ValueError("methods need sha: the full 40-character lower-case commit SHA")
        return self


class SimilarIncident(BaseModel):
    """A past incident found by similar_incidents, with the URL of its fix."""

    incident_key: str
    title: str
    issue_url: str
    root_cause: str
    fix_pr_url: str
    distance: float


def incident_rows(
    record: IncidentRecord, *, repo: str = REPO, snapshot: str | None = None
) -> dict[str, list[list]]:
    """The rows of one incident per table, with columns in COLUMNS order. Pure.

    Times are UTC text, and `resolved_at` is "" while the incident is unresolved. Text
    fields are cut at TEXT_MAX characters. The methods are nodes of *snapshot*, by default
    the snapshot of `record.sha`.
    """
    incident_id = make_id("incident", repo, record.incident_key, "")
    rows: dict[str, list[list]] = {table: [] for table in COLUMNS}
    rows["Incidents"].append([
        incident_id, record.incident_key, record.title[:TEXT_MAX], record.summary[:TEXT_MAX],
        record.root_cause[:TEXT_MAX], record.status, _utc(record.started_at),
        "" if record.resolved_at is None else _utc(record.resolved_at), record.issue_number,
        record.issue_url, record.revision, record.sha, record.lg_node,
        record.error_signature[:TEXT_MAX], repo,
    ])
    if record.caused_by_sha:
        commit_id = make_id("commit", repo, record.caused_by_sha, "")
        rows["IncidentCausedBy"].append([edge_id("IncidentCausedBy", incident_id, commit_id),
                                         incident_id, commit_id, record.caused_by_confidence])
    if record.fixed_by_pr is not None:
        pr_id = make_id("pull_request", repo, str(record.fixed_by_pr), "")
        rows["IncidentFixedBy"].append([edge_id("IncidentFixedBy", incident_id, pr_id),
                                        incident_id, pr_id])
    if record.methods:
        method_repo = snapshot or snapshot_name(repo, record.sha)
        for path, qualname, role in record.methods:
            method_id = make_id("method", method_repo, path, qualname)
            rows["IncidentInvolves"].append([edge_id("IncidentInvolves", incident_id, method_id),
                                             incident_id, method_id, role])
    return rows


def record_incident(database, record: IncidentRecord, *, repo: str = REPO) -> str:
    """Write one incident and its edges, then embed it. Returns its incident_id.

    The methods link into the nearest complete snapshot at or before `record.sha` (H1). So
    an incident recorded while that commit's own snapshot is still building links into its
    parent's, and a method that exists only at `sha` gets no edge. With no complete
    snapshot, or no `sha`, no method is linked: never into a partial snapshot.

    Edges to nodes that do not exist are dropped, so no edge is an orphan. Rows are written
    with insert_or_update; then one read-write transaction embeds the incident with the
    model `HistoryEmbedding`.
    """
    snapshot = None
    if record.methods and record.sha:
        snapshot = nearest_snapshot(database, record.sha, repo=repo)
    if snapshot is None:
        record = record.model_copy(update={"methods": []})
    rows = incident_rows(record, repo=repo, snapshot=snapshot)
    incident_id = rows["Incidents"][0][0]

    with database.snapshot(multi_use=True) as reader:
        for table, (target, key) in _TARGETS.items():
            ids = [row[2] for row in rows[table]]
            if not ids:
                continue
            found = {row[0] for row in reader.execute_sql(
                f"SELECT {key} FROM {target} WHERE {key} IN UNNEST(@ids)",
                params={"ids": ids}, param_types={"ids": param_types.Array(_STRING)})}
            rows[table] = [row for row in rows[table] if row[2] in found]

    with database.batch() as batch:
        for table, table_rows in rows.items():
            if table_rows:
                batch.insert_or_update(table, COLUMNS[table], table_rows)

    database.run_in_transaction(lambda transaction: transaction.execute_update(
        _EMBED_SQL, params={"id": incident_id}, param_types={"id": _STRING}))
    return incident_id


def similar_incidents(
    database, text: str, *, repo: str = REPO, k: int = 3
) -> list[SimilarIncident]:
    """The *k* past incidents of *repo* closest to *text* (H7), closest first."""
    with database.snapshot() as reader:
        result = reader.execute_sql(
            _SIMILAR_SQL, params={"text": text, "base_repo": repo, "k": k},
            param_types={"text": _STRING, "base_repo": _STRING, "k": param_types.INT64})
        return [SimilarIncident(incident_key=row[0], title=row[1], issue_url=row[2] or "",
                                root_cause=row[3], fix_pr_url=row[4] or "", distance=row[5])
                for row in result]


def nearest_snapshot(database, sha: str, *, repo: str = REPO) -> str | None:
    """The snapshot to read for a deployed commit (H1).

    That is the commit's own snapshot once it is complete, else the nearest complete
    snapshot of a first-parent ancestor. None when the commit is not on the walked history,
    or no commit at or before it has a complete snapshot.

    *sha* is the full 40-character lower-case SHA or its first 12 characters. Anything else
    raises ValueError before any query: an empty prefix would match every commit.
    """
    if not isinstance(sha, str) or not _SHA_OR_PREFIX.fullmatch(sha):
        raise ValueError(f"not a 12- or 40-character lower-case commit SHA: {sha!r}")
    with database.snapshot() as reader:
        rows = list(reader.execute_sql(
            _NEAREST_SNAPSHOT_SQL, params={"base_repo": repo, "sha": sha},
            param_types={"base_repo": _STRING, "sha": _STRING}))
    return rows[0][0] if rows else None
