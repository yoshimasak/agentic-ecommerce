"""Schema spec (spec §6.1, §6.2), DDL, idempotent migration, the HistoryEmbedding model (fake
admin API)."""

import sys
import types

import pytest

from google.api_core import exceptions as gax_exceptions

from graph_generator import config
from graph_generator import setup_spanner_graph as s

NODE_COLUMNS = {
    "Files": ["file_id", "file_name", "extension", "directory", "path", "origin",
              "module", "distribution", "summary", "repo"],
    "Classes": ["class_id", "name", "qualname", "module", "fqcn", "file_id", "kind",
                "decorators", "metaclass", "start_line", "end_line", "origin",
                "distribution", "summary", "repo"],
    "Methods": ["method_id", "name", "class_id", "file_id", "qualname", "fqmn", "signature",
                "member_kind", "decorators", "return_type", "start_line", "end_line",
                "origin", "distribution", "entry_points", "summary", "repo"],
    "Modules": ["module_id", "name", "summary", "repo"],
    "Directories": ["dir_id", "name", "summary", "repo"],
    "LgGraphs": ["graph_id", "name", "holder", "state_schema", "file_id", "line", "repo"],
    "LgNodes": ["lg_node_id", "name", "path", "kind", "graph_id", "file_id", "line", "repo"],
    "LgStateKeys": ["state_key_id", "name", "schema_class", "type", "reducer", "file_id",
                    "repo"],
    "ApiRoutes": ["route_id", "method", "path", "app", "file_id", "line", "distribution",
                  "repo"],
    "Resources": ["resource_id", "kind", "name", "repo"],
    "Commits": ["commit_id", "sha", "short_sha", "parent_sha", "position", "author",
                "committed_at", "subject", "message", "files", "pr_number", "snapshot", "repo"],
    "PullRequests": ["pr_id", "number", "title", "state", "author", "merged_at", "merge_sha",
                     "url", "body", "source", "repo"],
    "Issues": ["issue_id", "number", "title", "state", "labels", "created_at", "closed_at",
               "url", "body", "repo"],
    "Incidents": ["incident_id", "incident_key", "title", "summary", "root_cause", "status",
                  "started_at", "resolved_at", "issue_number", "issue_url", "revision", "sha",
                  "lg_node", "error_signature", "repo"],
}
EDGE_COLUMNS = {
    "FileImports": ["edge_id", "source_file", "target", "import", "resolution"],
    "FileDependsOn": ["edge_id", "source_file", "target_file", "resolution"],
    "ClassInherits": ["edge_id", "child_class", "parent_class", "kind", "resolution"],
    "MethodCalls": ["edge_id", "caller_method", "callee_method", "callee_name",
                    "resolution", "site_kind", "call_line"],
    "PossiblyCalls": ["edge_id", "caller_method", "callee_method", "callee_name",
                      "reason", "candidate_count"],
    "FileDefinesClass": ["edge_id", "file_id", "class_id"],
    "ClassDefinesMethod": ["edge_id", "class_id", "method_id"],
    "FileBelongsToModule": ["edge_id", "file_id", "module_id"],
    "DirContainsFile": ["edge_id", "dir_id", "file_id"],
    "CrossRepoRef": ["edge_id", "source_class", "target_class", "source_repo",
                     "target_repo", "symbol", "kind"],
    "CrossRepoCalls": ["edge_id", "caller_method", "callee_method", "source_repo",
                       "target_repo", "symbol", "site_kind"],
    "LgGraphHasNode": ["edge_id", "graph_id", "lg_node_id"],
    "LgEdges": ["edge_id", "source_node", "target_node", "kind", "branch", "router", "line"],
    "LgNodeRuns": ["edge_id", "lg_node_id", "method_id", "role"],
    "LgNodeInvokesGraph": ["edge_id", "lg_node_id", "graph_id"],
    "LgNodeReadsKey": ["edge_id", "lg_node_id", "state_key_id", "line"],
    "LgNodeWritesKey": ["edge_id", "lg_node_id", "state_key_id", "line"],
    "RouteHandledBy": ["edge_id", "route_id", "method_id"],
    "MethodEnqueuesTo": ["edge_id", "method_id", "route_id", "http_method", "url_path", "queue",
                         "call_line"],
    "MethodUsesResource": ["edge_id", "method_id", "resource_id", "api", "call_line"],
    "CommitModifiesFile": ["edge_id", "commit_id", "file_id", "lines_added", "lines_deleted"],
    "CommitModifiesClass": ["edge_id", "commit_id", "class_id", "change", "lines_added",
                            "lines_deleted"],
    "CommitModifiesMethod": ["edge_id", "commit_id", "method_id", "change", "lines_added",
                             "lines_deleted"],
    "CommitInPullRequest": ["edge_id", "commit_id", "pr_id"],
    "PullRequestClosesIssue": ["edge_id", "pr_id", "issue_id"],
    "IncidentCausedBy": ["edge_id", "incident_id", "commit_id", "confidence"],
    "IncidentFixedBy": ["edge_id", "incident_id", "pr_id"],
    "IncidentInvolves": ["edge_id", "incident_id", "method_id", "role"],
}
INT_COLUMNS = {("Classes", "start_line"), ("Classes", "end_line"), ("Methods", "start_line"),
               ("Methods", "end_line"), ("MethodCalls", "call_line"),
               ("PossiblyCalls", "candidate_count"), ("LgGraphs", "line"), ("LgNodes", "line"),
               ("ApiRoutes", "line"), ("LgEdges", "line"), ("LgNodeReadsKey", "line"),
               ("LgNodeWritesKey", "line"), ("MethodEnqueuesTo", "call_line"),
               ("MethodUsesResource", "call_line"), ("Commits", "position"),
               ("Commits", "pr_number"), ("PullRequests", "number"),
               ("CommitModifiesFile", "lines_added"), ("CommitModifiesFile", "lines_deleted"),
               ("CommitModifiesClass", "lines_added"), ("CommitModifiesClass", "lines_deleted"),
               ("CommitModifiesMethod", "lines_added"), ("CommitModifiesMethod", "lines_deleted"),
               ("Issues", "number"), ("Incidents", "issue_number"),
               ("IncidentCausedBy", "confidence")}


@pytest.mark.parametrize("table", sorted(NODE_COLUMNS))
def test_node_tables_match_spec(table):
    assert s.write_columns(table) == NODE_COLUMNS[table]
    assert s.NODE_SPEC[table][1][-1] == ("embedding", "vec")


@pytest.mark.parametrize("table", sorted(EDGE_COLUMNS))
def test_edge_tables_match_spec(table):
    assert s.write_columns(table) == EDGE_COLUMNS[table]


def test_table_sets_types_and_dropped_tables():
    assert s.NODE_TABLES == list(NODE_COLUMNS) and s.EDGE_TABLES == list(EDGE_COLUMNS)
    for gone in ("DbTables", "TableReferences", "ClassMapsToTable", "DiBinds",
                 "DiInjects", "CrossRepoFileRef"):
        assert gone not in s.NODE_SPEC and gone not in s.EDGE_SPEC
    ints = {(t, c) for t, (_pk, cols, *_rest) in {**s.NODE_SPEC, **s.EDGE_SPEC}.items()
            for c, typ in cols if typ == "int"}
    assert ints == INT_COLUMNS


def test_shared_column_names_have_one_type():
    # Spanner Graph gives a property one type across the graph's tables.
    types_of: dict[str, set[str]] = {}
    for _table, (_pk, cols, *_rest) in {**s.NODE_SPEC, **s.EDGE_SPEC}.items():
        for col, typ in cols:
            types_of.setdefault(col, set()).add(typ)
    assert {col: typs for col, typs in types_of.items() if len(typs) > 1} == {}


def test_ddl_covers_every_table():
    joined = "\n".join(s.node_table_ddl() + s.edge_table_ddl())
    for table in s.NODE_TABLES + s.EDGE_TABLES:
        assert f"CREATE TABLE {table} (" in joined
    assert "call_line    INT64" in joined and "embedding    ARRAY<FLOAT64>" in joined


def test_graph_ddl_uses_configured_name_and_node_keys(monkeypatch):
    monkeypatch.setattr(config, "GRAPH_NAME", "code_graph_py")
    ddl = s.graph_ddl()
    assert ddl.startswith("CREATE OR REPLACE PROPERTY GRAPH code_graph_py")
    assert "SOURCE KEY (caller_method) REFERENCES Methods (method_id)" in ddl
    assert "DESTINATION KEY (target) REFERENCES Files (file_id)" in ddl
    assert "DbTables" not in ddl


def test_orphan_checks_and_cross_repo_tables_come_from_the_spec():
    checks = dict(s.orphan_checks())
    assert len(checks) == len(s.EDGE_TABLES)
    assert ("SELECT COUNT(*) FROM ClassDefinesMethod e WHERE NOT EXISTS "
            "(SELECT 1 FROM Classes s WHERE s.class_id = e.class_id) OR NOT EXISTS "
            "(SELECT 1 FROM Methods d WHERE d.method_id = e.method_id)"
            ) == checks["ClassDefinesMethod → Classes/Methods"]
    assert s.cross_repo_tables() == ["CrossRepoRef", "CrossRepoCalls"]


class _FakeOp:
    def result(self, timeout=None):
        return None


class _FakeSnapshot:
    def __init__(self, tables, columns, models=()):
        self._tables, self._columns, self._models = tables, columns, models

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute_sql(self, sql, params=None, param_types=None):
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return [[t] for t in self._tables]
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            return [[c] for c in self._columns.get(params["t"], [])]
        if "INFORMATION_SCHEMA.MODELS" in sql:
            return [[name] for name in self._models]
        return [[0]]


class _FakeDatabase:
    def __init__(self, tables, columns, *, exists=True, models=()):
        self._tables, self._columns, self._exists, self._models = tables, columns, exists, models
        self.applied_ddl = []
        self.created_with = None

    def exists(self):
        return self._exists

    def create(self):
        return _FakeOp()

    def snapshot(self):
        return _FakeSnapshot(self._tables, self._columns, self._models)

    def update_ddl(self, ddl):
        self.applied_ddl.extend(ddl)
        return _FakeOp()


def _up_to_date():
    columns = {t: s.write_columns(t) + ["embedding"] for t in s.NODE_TABLES}
    columns.update({t: s.write_columns(t) for t in s.EDGE_TABLES})
    return list(columns), columns


def test_migrate_adds_missing_tables_and_columns():
    tables, columns = _up_to_date()
    tables.remove("CrossRepoCalls")
    columns["Methods"] = [c for c in columns["Methods"] if c not in ("member_kind", "entry_points")]
    columns["MethodCalls"] = [c for c in columns["MethodCalls"] if c != "site_kind"]
    db = _FakeDatabase(tables, columns)
    s.migrate_schema(db)
    ddl = "\n".join(db.applied_ddl)
    assert "CREATE TABLE CrossRepoCalls" in ddl
    assert "ALTER TABLE Methods ADD COLUMN member_kind STRING(MAX)" in ddl
    assert "ALTER TABLE Methods ADD COLUMN entry_points STRING(MAX)" in ddl
    assert "ALTER TABLE MethodCalls ADD COLUMN site_kind STRING(MAX)" in ddl


def test_migrate_noop_when_up_to_date(capsys):
    db = _FakeDatabase(*_up_to_date())
    s.migrate_schema(db)
    assert db.applied_ddl == [] and "up to date" in capsys.readouterr().out


def test_create_database_existing_migrates_and_refreshes_graph(monkeypatch):
    db = _FakeDatabase(*_up_to_date())
    fake_client = types.SimpleNamespace(
        instance=lambda iid: types.SimpleNamespace(database=lambda name: db))
    monkeypatch.setattr(s.spanner, "Client", lambda **kw: fake_client)
    s.create_database("proj", "inst", "db")
    assert any("PROPERTY GRAPH" in d for d in db.applied_ddl)


def test_verify_reports_missing(monkeypatch, capsys):
    db = _FakeDatabase(["Files"], {})
    fake_client = types.SimpleNamespace(
        instance=lambda iid: types.SimpleNamespace(database=lambda name: db))
    monkeypatch.setattr(s.spanner, "Client", lambda **kw: fake_client)
    s.verify("proj", "inst", "db")
    out = capsys.readouterr().out
    assert "MISSING tables" in out
    assert ("  Models: none yet (run python -m graph_generator setup spanner --skip-instance to "
            "create HistoryEmbedding)") in out
    db._models = ["HistoryEmbedding"]
    s.verify("proj", "inst", "db")
    assert "  Models (1): HistoryEmbedding" in capsys.readouterr().out


def _client_for(db, project=None):
    """A spanner.Client stand-in whose one instance hands out *db*."""
    def database(name, ddl_statements=None):
        db.created_with = ddl_statements
        return db
    return types.SimpleNamespace(project=project,
                                 instance=lambda iid: types.SimpleNamespace(database=database))


def test_model_ddl_uses_embed_location_and_model(monkeypatch):
    monkeypatch.setattr(config, "EMBED_LOCATION", "asia-northeast1")
    monkeypatch.setattr(config, "HISTORY_EMBED_MODEL", "text-multilingual-embedding-002")
    ddl = s.model_ddl("p-1")
    assert "CREATE OR REPLACE MODEL HistoryEmbedding" in ddl
    assert "locations/asia-northeast1/publishers/google/models/text-multilingual-embedding-002" in ddl
    assert ddl == (
        "CREATE OR REPLACE MODEL HistoryEmbedding\n"
        "INPUT (content STRING(MAX), task_type STRING(MAX))\n"
        "OUTPUT (embeddings STRUCT<statistics STRUCT<truncated BOOL, token_count FLOAT64>, "
        "values ARRAY<FLOAT64>>)\n"
        "REMOTE OPTIONS (endpoint = '//aiplatform.googleapis.com/projects/p-1/locations/"
        "asia-northeast1/publishers/google/models/text-multilingual-embedding-002')")


def test_create_and_migrate_apply_the_model_ddl(monkeypatch, capsys):
    graph = f"CREATE OR REPLACE PROPERTY GRAPH {config.GRAPH_NAME}"
    model = "CREATE OR REPLACE MODEL HistoryEmbedding"

    def heads(db):
        return [ddl.splitlines()[0] for ddl in db.applied_ddl]

    # A new database: its tables, then the property graph, then the model. Without a
    # configured project the model's endpoint names the client's ADC project.
    new = _FakeDatabase([], {}, exists=False)
    monkeypatch.setattr(s.spanner, "Client", lambda **kw: _client_for(new, "adc-proj"))
    s.create_database(None, "inst", "db")
    assert len(new.created_with) == len(s.NODE_TABLES) + len(s.EDGE_TABLES)
    assert heads(new) == [graph, model]
    assert "//aiplatform.googleapis.com/projects/adc-proj/locations/" in new.applied_ddl[1]
    # An existing database: no table changes, then the graph, then the model.
    old = _FakeDatabase(*_up_to_date())
    monkeypatch.setattr(s.spanner, "Client", lambda **kw: _client_for(old))
    s.create_database("proj", "inst", "db")
    assert heads(old) == [graph, model] and "/projects/proj/" in old.applied_ddl[1]
    # --migrate: the missing table, then the graph, then the model.
    tables, columns = _up_to_date()
    tables.remove("Incidents")
    migrated = _FakeDatabase(tables, columns)
    monkeypatch.setattr(s.spanner, "Client", lambda **kw: _client_for(migrated, "adc-proj"))
    monkeypatch.setattr(sys, "argv", ["prog", "--migrate"])
    monkeypatch.setattr(s, "PROJECT_ID", None)
    s.main()
    assert heads(migrated) == ["CREATE TABLE Incidents (", graph, model]
    assert "/projects/adc-proj/" in migrated.applied_ddl[2]
    # A refused model prints a note, as a refused graph does, and stops nothing.
    class _NoVertex(_FakeDatabase):
        def update_ddl(self, ddl):
            if ddl[0].startswith(model):
                raise gax_exceptions.FailedPrecondition("Vertex AI API is not enabled")
            return super().update_ddl(ddl)

    capsys.readouterr()
    s._add_model(_NoVertex(*_up_to_date()), "proj")
    assert "  Model creation note: 400 Vertex AI API is not enabled" in capsys.readouterr().out
