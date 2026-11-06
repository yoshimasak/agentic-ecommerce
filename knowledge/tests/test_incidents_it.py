"""Integration tests of the incident writer on shop-graph-test (SRE_IT=1).

Each test seeds its rows, and the teardown wipes the seven tables the tests touch with
partitioned DML, which is allowed on this disposable database.
"""

from datetime import datetime, timedelta, timezone

import pytest
from google.cloud.spanner_v1 import param_types

from shop_knowledge.ids import make_id, snapshot_name
from shop_knowledge.incidents import (
    COLUMNS,
    REPO,
    IncidentRecord,
    nearest_snapshot,
    record_incident,
    similar_incidents,
)

pytestmark = pytest.mark.integration

TABLES = ["IncidentInvolves", "IncidentFixedBy", "IncidentCausedBy", "Incidents", "Methods",
          "PullRequests", "Commits"]
PR_URL = "https://github.com/yoshimasak/agentic-ecommerce/pull/12"
JST = timezone(timedelta(hours=9))


@pytest.fixture(autouse=True)
def wipe_tables(test_db):
    yield
    for table in TABLES:
        test_db.execute_partitioned_dml(f"DELETE FROM {table} WHERE TRUE")


def seed_commits(db, *commits):
    """One Commits row of REPO per (sha, position, snapshot), with codedoc's commit ID."""
    with db.batch() as batch:
        batch.insert("Commits", ["commit_id", "repo", "sha", "short_sha", "position", "snapshot"],
                     [[make_id("commit", REPO, sha, ""), REPO, sha, sha[:12], position, snap]
                      for sha, position, snap in commits])


def test_record_and_find_similar_incident_it(test_db):
    seed_commits(test_db, ("1" * 40, 1, ""))
    with test_db.batch() as batch:
        batch.insert("PullRequests", ["pr_id", "repo", "number", "title", "url"],
                     [[make_id("pull_request", REPO, "12", ""), REPO, 12,
                       "Serve the chat page as UTF-8", PR_URL]])
    record_incident(test_db, IncidentRecord(
        incident_key="chat-text",
        title="チャット画面の日本語が文字化けする",
        summary="チャット画面で日本語の返答が文字化けして表示された",
        root_cause="The chat page was served without a UTF-8 charset",
        status="resolved",
        started_at=datetime(2026, 10, 1, 9, 30, tzinfo=JST),
        resolved_at=datetime(2026, 10, 1, 11, 0, tzinfo=JST),
        fixed_by_pr=12,
    ))
    record_incident(test_db, IncidentRecord(
        incident_key="evaluator-schedule",
        title="評価ジョブが動いていない",
        summary="評価ジョブのスケジュールが一時停止されたままになっていた",
        root_cause="The schedule was left paused after maintenance",
        status="open",
        started_at=datetime(2026, 10, 2, 8, 0, tzinfo=timezone.utc),
    ))

    similar = similar_incidents(test_db, "チャットの日本語が文字化けして読めない", k=2)

    assert [s.incident_key for s in similar] == ["chat-text", "evaluator-schedule"]
    assert [s.fix_pr_url for s in similar] == [PR_URL, ""]
    assert similar[0].distance < similar[1].distance
    with test_db.snapshot() as snapshot:
        stored = [list(row) for row in snapshot.execute_sql(
            "SELECT started_at, resolved_at FROM Incidents "
            "WHERE repo = @repo AND incident_key = 'chat-text'",
            params={"repo": REPO}, param_types={"repo": param_types.STRING})]
    assert stored == [["2026-10-01T00:30:00Z", "2026-10-01T02:00:00Z"]]   # UTC text


def test_nearest_snapshot_while_its_snapshot_builds_is_the_parents_it(test_db):
    p_sha, s_sha = "a" * 40, "b" * 40
    p_snap, s_snap = snapshot_name(REPO, p_sha), snapshot_name(REPO, s_sha)
    # P is complete; S's row is written, unmarked, as the first history step writes it.
    seed_commits(test_db, (p_sha, 3, p_snap), (s_sha, 4, ""))
    # The rows an interrupted build of S's snapshot leaves behind.
    path = "shop/common/src/shop_common/logging.py"
    file_id = make_id("file", s_snap, path, "")
    with test_db.batch() as batch:
        batch.insert("Methods", ["method_id", "repo", "fqmn", "qualname", "member_kind", "file_id"],
                     [[make_id("method", s_snap, path, qualname), s_snap,
                       f"shop_common.logging.{qualname}", qualname, kind, file_id]
                      for qualname, kind in (("configure_logging", "function"),
                                             ("log_context", "function"),
                                             ("_JsonFormatter.format", "method"))])

    assert nearest_snapshot(test_db, s_sha) == p_snap
    assert nearest_snapshot(test_db, s_sha[:12]) == p_snap


def test_nearest_snapshot_falls_back_to_indexed_ancestor_it(test_db):
    shas = [str(position) * 40 for position in range(1, 5)]
    snaps = [snapshot_name(REPO, sha) for sha in shas]
    seed_commits(test_db, (shas[0], 1, snaps[0]), (shas[1], 2, ""), (shas[2], 3, snaps[2]),
                 (shas[3], 4, ""))

    assert nearest_snapshot(test_db, shas[3][:12]) == snaps[2]
    assert nearest_snapshot(test_db, shas[2]) == snaps[2]
    assert nearest_snapshot(test_db, shas[1]) == snaps[0]
    assert nearest_snapshot(test_db, "9" * 40) is None


def test_writer_columns_exist_in_live_schema_it(test_db):
    with test_db.snapshot() as snapshot:
        found = list(snapshot.execute_sql(
            "SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = '' AND TABLE_NAME IN UNNEST(@tables)",
            params={"tables": list(COLUMNS)},
            param_types={"tables": param_types.Array(param_types.STRING)}))
    live: dict[str, set[str]] = {}
    for table, column in found:
        live.setdefault(table, set()).add(column)
    for table, columns in COLUMNS.items():
        missing = set(columns) - live.get(table, set())
        assert not missing, (table, missing)
