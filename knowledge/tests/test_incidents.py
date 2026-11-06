"""Unit tests of the incident writer: rows and IDs, validation, times, reads and SHA checks."""

import contextlib
import re
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from shop_knowledge.ids import make_id
from shop_knowledge.incidents import (
    COLUMNS,
    TEXT_MAX,
    IncidentRecord,
    incident_rows,
    nearest_snapshot,
    record_incident,
)

SHA = "0123456789abcdef0123456789abcdef01234567"
PARENT = "fedcba9876543210fedcba9876543210fedcba98"
PARENT_SNAP = "agentic-ecommerce@fedcba987654"
FORMAT = ("shop/common/src/shop_common/logging.py", "_JsonFormatter.format")
JST = timezone(timedelta(hours=9))

# IDs computed with codedoc's own pipeline._make_id and _edge_id.
INCIDENT_ID = "a_a641cf8a48ef9b68"        # incident "issue-12"
COMMIT_ID = "a_cb35084d5110f2d4"          # commit SHA
FORMAT_AT_SHA = "a_c126d59fb748aac6"      # FORMAT in agentic-ecommerce@0123456789ab
FORMAT_AT_PARENT = "a_5b2e67eff060595a"   # FORMAT in agentic-ecommerce@fedcba987654
PR_ID = make_id("pull_request", "agentic-ecommerce", "12", "")   # pinned in test_ids.py


def make_record(**fields) -> IncidentRecord:
    """An incident about garbled text in the chat UI; *fields* replace its values."""
    values = dict(
        incident_key="issue-12",
        title="Chat UI shows garbled Japanese text",
        summary="チャット画面で日本語の返答が文字化けして表示された",
        root_cause="The chat page was served without a UTF-8 charset",
        status="resolved",
        started_at=datetime(2026, 10, 1, 9, 30, tzinfo=JST),
        resolved_at=datetime(2026, 10, 1, 11, 0, tzinfo=JST),
        sha=SHA,
        caused_by_sha=SHA,
        caused_by_confidence=80,
        fixed_by_pr=12,
        methods=[(*FORMAT, "symptom")],
    )
    return IncidentRecord(**{**values, **fields})


class FakeSnapshot:
    """A read-only snapshot of FakeDatabase.

    Like google-cloud-spanner's Snapshot, it refuses a second read unless it was opened with
    multi_use=True, with the same ValueError.
    """

    def __init__(self, database, multi_use):
        self.database, self.multi_use, self.reads = database, multi_use, 0

    def execute_sql(self, sql, params=None, param_types=None):
        if self.reads and not self.multi_use:
            raise ValueError("Cannot re-use single-use snapshot.")
        self.reads += 1
        return self.database.answer(sql, params)


class FakeDatabase:
    """A stand-in for a Spanner database, for record_incident and nearest_snapshot.

    It answers the H1 lookup with *nearest* (one row, or None for no row), and each
    existence read with the queried IDs that *nodes* (table -> IDs) holds. It records the
    snapshots opened, the query parameters, the rows written per table and the incidents
    embedded.
    """

    def __init__(self, *, nearest=None, nodes=None):
        self.nearest, self.nodes = nearest, nodes or {}
        self.snapshots, self.queries, self.written, self.embedded = [], [], {}, []

    def snapshot(self, multi_use=False, **_options):
        self.snapshots.append(FakeSnapshot(self, multi_use))
        return contextlib.nullcontext(self.snapshots[-1])

    def batch(self):
        return contextlib.nullcontext(self)

    def run_in_transaction(self, func):
        return func(self)

    def answer(self, sql, params):
        self.queries.append(params)
        if "STARTS_WITH" in sql:                                  # the H1 lookup
            return [self.nearest] if self.nearest else []
        table = re.search(r"FROM (\w+)", sql).group(1)
        return [(i,) for i in params["ids"] if i in self.nodes.get(table, ())]

    def insert_or_update(self, table, columns, values):
        assert table not in self.written
        self.written[table] = [dict(zip(columns, row, strict=True)) for row in values]

    def execute_update(self, sql, params=None, param_types=None):
        self.embedded.append(params["id"])
        return 1


def test_incident_rows_columns_ids_and_edges():
    rows = incident_rows(make_record(
        issue_number=7, issue_url="https://github.com/yoshimasak/agentic-ecommerce/issues/7",
        revision="rev-00012-abc", error_signature="Content-Type: text/html (no charset)"))

    assert COLUMNS == {
        "Incidents": ["incident_id", "incident_key", "title", "summary", "root_cause",
                      "status", "started_at", "resolved_at", "issue_number", "issue_url",
                      "revision", "sha", "lg_node", "error_signature", "repo"],
        "IncidentCausedBy": ["edge_id", "incident_id", "commit_id", "confidence"],
        "IncidentFixedBy": ["edge_id", "incident_id", "pr_id"],
        "IncidentInvolves": ["edge_id", "incident_id", "method_id", "role"],
    }
    assert rows == {
        "Incidents": [[
            INCIDENT_ID, "issue-12", "Chat UI shows garbled Japanese text",
            "チャット画面で日本語の返答が文字化けして表示された",
            "The chat page was served without a UTF-8 charset", "resolved",
            "2026-10-01T00:30:00Z", "2026-10-01T02:00:00Z", 7,
            "https://github.com/yoshimasak/agentic-ecommerce/issues/7", "rev-00012-abc", SHA, "",
            "Content-Type: text/html (no charset)", "agentic-ecommerce"]],
        "IncidentCausedBy": [["a_ec856a723dd3a2a4", INCIDENT_ID, COMMIT_ID, 80]],
        "IncidentFixedBy": [["a_be5807f97f28818e", INCIDENT_ID, PR_ID]],
        "IncidentInvolves": [["a_3baaba1f8ea3aed2", INCIDENT_ID, FORMAT_AT_SHA, "symptom"]],
    }


def test_methods_require_sha():
    for sha in ("", SHA[:12], SHA.upper(), SHA + "\n"):
        with pytest.raises(ValidationError):
            make_record(sha=sha)


def test_method_roles_are_cause_or_symptom():
    # codedoc's INCIDENT_ROLES; every methods entry is checked, not only the first.
    methods = [(*FORMAT, "cause"), (FORMAT[0], "configure_logging", "symptom")]
    assert make_record(methods=methods).methods == methods
    for role in ("involved", "Cause", "symptom ", ""):
        with pytest.raises(ValidationError):
            make_record(methods=[(*FORMAT, "symptom"), (FORMAT[0], "configure_logging", role)])


def test_caused_by_confidence_is_0_to_100():
    for confidence in (0, 100):
        assert make_record(caused_by_confidence=confidence).caused_by_confidence == confidence
    for confidence in (-1, 101):
        with pytest.raises(ValidationError):
            make_record(caused_by_confidence=confidence)


def test_times_are_written_in_utc():
    new_york = timezone(timedelta(hours=-5))
    rows = incident_rows(make_record(resolved_at=datetime(2026, 9, 30, 21, 0, tzinfo=new_york)))
    assert rows["Incidents"][0][6:8] == ["2026-10-01T00:30:00Z", "2026-10-01T02:00:00Z"]
    rows = incident_rows(make_record(status="open", resolved_at=None))
    assert rows["Incidents"][0][6:8] == ["2026-10-01T00:30:00Z", ""]

    # A naive datetime has no known zone: rejected, never guessed.
    for field in ("started_at", "resolved_at"):
        with pytest.raises(ValueError, match="time zone"):
            make_record(**{field: datetime(2026, 10, 1, 9, 30)})
    unvalidated = make_record().model_copy(update={"started_at": datetime(2026, 10, 1, 9, 30)})
    with pytest.raises(ValueError, match="time zone"):
        incident_rows(unvalidated)


def test_record_incident_skips_edges_to_missing_nodes():
    # H1 names the parent's snapshot, the commit is missing and the pull request exists.
    nearest = (PARENT_SNAP, PARENT, 3)
    db = FakeDatabase(nearest=nearest, nodes={
        "PullRequests": {PR_ID}, "Methods": {FORMAT_AT_PARENT, FORMAT_AT_SHA}})

    assert record_incident(db, make_record()) == INCIDENT_ID

    assert list(db.written) == ["Incidents", "IncidentFixedBy", "IncidentInvolves"]
    assert db.written["IncidentFixedBy"] == [
        {"edge_id": "a_be5807f97f28818e", "incident_id": INCIDENT_ID, "pr_id": PR_ID}]
    # The method links into the parent's snapshot, not into SHA's own partial one.
    assert db.written["IncidentInvolves"] == [
        {"edge_id": "a_8c6698da3417c611", "incident_id": INCIDENT_ID,
         "method_id": FORMAT_AT_PARENT, "role": "symptom"}]
    assert db.embedded == [INCIDENT_ID]

    # A method that only SHA's partial snapshot holds is missing from the parent's: no edge.
    db = FakeDatabase(nearest=nearest, nodes={"PullRequests": {PR_ID}, "Methods": {FORMAT_AT_SHA}})
    record_incident(db, make_record())
    assert list(db.written) == ["Incidents", "IncidentFixedBy"]
    assert db.embedded == [INCIDENT_ID]


def test_existence_reads_share_one_multi_use_snapshot():
    # The commit, the pull request and the method exist: three existence reads. They need
    # one snapshot opened with multi_use=True; a single-use one refuses the second read.
    db = FakeDatabase(nearest=(PARENT_SNAP, PARENT, 3), nodes={
        "Commits": {COMMIT_ID}, "PullRequests": {PR_ID}, "Methods": {FORMAT_AT_PARENT}})

    assert record_incident(db, make_record()) == INCIDENT_ID

    assert list(db.written) == list(COLUMNS)
    reader = db.snapshots[-1]
    assert reader.multi_use and reader.reads == 3


def test_record_incident_links_no_method_without_a_complete_snapshot():
    nodes = {"PullRequests": {PR_ID}, "Methods": {FORMAT_AT_SHA, FORMAT_AT_PARENT}}

    # H1 finds no complete snapshot at or before SHA: SHA's partial snapshot is never used.
    db = FakeDatabase(nearest=None, nodes=nodes)
    assert record_incident(db, make_record()) == INCIDENT_ID
    assert list(db.written) == ["Incidents", "IncidentFixedBy"]
    assert db.embedded == [INCIDENT_ID]

    # No sha (only an unvalidated record can carry methods without one): no lookup, no link.
    db = FakeDatabase(nearest=(PARENT_SNAP, PARENT, 3), nodes=nodes)
    record_incident(db, make_record().model_copy(update={"sha": ""}))
    assert list(db.written) == ["Incidents", "IncidentFixedBy"]
    assert not any("sha" in params for params in db.queries)


def test_nearest_snapshot_takes_only_12_or_40_lower_case_hex():
    db = FakeDatabase(nearest=(PARENT_SNAP, PARENT, 3))
    assert nearest_snapshot(db, SHA) == PARENT_SNAP
    assert nearest_snapshot(db, SHA[:12]) == PARENT_SNAP
    assert nearest_snapshot(FakeDatabase(nearest=None), SHA) is None
    assert [params["sha"] for params in db.queries] == [SHA, SHA[:12]]

    for bad in ("", SHA[:11], SHA[:13], SHA[:39], SHA + "0", SHA.upper(), SHA[:12].upper(),
                SHA[:-1] + "g", SHA + "\n", " " + SHA[:12], None):
        with pytest.raises(ValueError):
            nearest_snapshot(db, bad)
    assert len(db.queries) == 2               # a bad SHA never reaches the database


def test_long_text_is_cut_to_4000_chars():
    long = "x" * (TEXT_MAX + 1000)
    row = incident_rows(make_record(
        title=long, summary=long, root_cause=long, error_signature=long))["Incidents"][0]
    assert [len(row[i]) for i in (2, 3, 4, 13)] == [TEXT_MAX] * 4
