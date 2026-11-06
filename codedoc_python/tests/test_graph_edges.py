"""Phase 9 edge derivation from resolutions.json (spec §6.3, §5.8)."""

import pytest

from graph_generator import config
from graph_generator.pipeline import EDGE_COLUMNS, _make_id, derive_edge_rows
from tests.graph_samples import AUDIT, BASE, CLI, FEE, record, resolutions, sample_data, target

CALC = target(FEE, "FeeCalculator.calculate", line=8)
TOTAL = target(FEE, "FeeCalculator.total", line=11)
B_CALC = target(BASE, "BaseCalculator.calculate", line=6)
B_LOG = target(BASE, "BaseCalculator.log", line=8)
A_LOG = target(AUDIT, "Auditor.log", line=2)


def mid(rel, qualname):
    return _make_id("method", "iryo", rel, qualname)


def fid(rel):
    return _make_id("file", "iryo", rel, "")


def cid(rel, qualname):
    return _make_id("class", "iryo", rel, qualname)


def edges(data, table):
    cols = EDGE_COLUMNS[table]
    return [dict(zip(cols, r)) for r in derive_edge_rows(data)["rows"][table]]


@pytest.fixture
def data(tmp_path, out_dir):
    return sample_data(tmp_path)


# ── MethodCalls ──────────────────────────────────────────────────

def test_resolved_call_becomes_method_call(data):
    data.resolutions = resolutions({FEE: {"calls": [
        record(FEE, "FeeCalculator.total", "calculate", 12, 20, "resolved", target=CALC)]}})
    [row] = edges(data, "MethodCalls")
    assert row == {"edge_id": row["edge_id"], "caller_method": mid(FEE, "FeeCalculator.total"),
                   "callee_method": mid(FEE, "FeeCalculator.calculate"),
                   "callee_name": "calculate", "resolution": "lsp", "site_kind": "call",
                   "call_line": 12}


def test_calls_between_distributions_are_ordinary_edges(data):
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "total", 6, 15, "resolved", target=TOTAL)]}})
    [row] = edges(data, "MethodCalls")
    assert (row["caller_method"], row["callee_method"]) == (mid(CLI, "main"),
                                                            mid(FEE, "FeeCalculator.total"))


def test_lambda_decorator_and_property_targets(data):
    data.resolutions = resolutions({FEE: {"calls": [
        record(FEE, "helper", "<lambda>", 20, 11, "resolved",
               target=target(FEE, "helper.<locals>.<lambda@20>", line=20)),
        record(FEE, "<module>", "helper", 14, 5, "resolved", kind="decorator",
               target=target(FEE, "helper", line=19)),
        record(FEE, "FeeCalculator.total", "rate", 12, 40, "resolved", kind="attribute_get",
               via="convention:property", target=target(FEE, "FeeCalculator.rate{get}", line=15)),
    ]}})
    rows = {(r["caller_method"], r["callee_method"]): r for r in edges(data, "MethodCalls")}
    assert rows[(mid(FEE, "helper"), mid(FEE, "helper.<locals>.<lambda@20>"))]["site_kind"] == "call"
    assert rows[(mid(FEE, "<module>"), mid(FEE, "helper"))]["site_kind"] == "decorator"
    prop = rows[(mid(FEE, "FeeCalculator.total"), mid(FEE, "FeeCalculator.rate{get}"))]
    assert (prop["site_kind"], prop["resolution"]) == ("attribute_get", "convention:property")


def test_u1_static_target_adds_an_lsp_row(data):
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "calculate", 7, 9, "resolved", via="iface-impl",
               target=CALC, static_target=B_CALC)]}})
    rows = {r["callee_method"]: r["resolution"] for r in edges(data, "MethodCalls")}
    assert rows == {mid(FEE, "FeeCalculator.calculate"): "iface-impl",
                    mid(BASE, "BaseCalculator.calculate"): "lsp"}


def test_one_row_per_pair_keeps_the_earliest_site(data):
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "total", 7, 9, "resolved", target=TOTAL),
        record(CLI, "main", "total", 6, 15, "resolved", kind="attribute_get", target=TOTAL),
    ]}})
    [row] = edges(data, "MethodCalls")
    assert (row["call_line"], row["site_kind"]) == (6, "attribute_get")


@pytest.mark.parametrize("status", ["external", "builtin", "dynamic", "ambiguous", "unresolved"])
def test_only_resolved_records_become_method_calls(data, status):
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "total", 6, 15, status, kind="decorator", target=TOTAL)]}})
    assert edges(data, "MethodCalls") == [] and edges(data, "PossiblyCalls") == []


def test_class_peer_and_unmapped_targets_are_counted_not_edged(data):
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "FeeCalculator", 5, 11, "resolved",
               target=target(FEE, "FeeCalculator", kind="class", line=7)),
        record(CLI, "main", "fmt", 6, 4, "resolved",
               target=target("shared/fmt.py", "fmt", repo="shared", module="shared.fmt")),
        record(CLI, "main", "gone", 6, 8, "resolved", target=target(FEE, "FeeCalculator.gone")),
        record(CLI, "nowhere", "total", 6, 15, "resolved", target=TOTAL),
    ]}})
    derived = derive_edge_rows(data)
    assert derived["rows"]["MethodCalls"] == []
    assert derived["stats"]["calls_class_target"] == 1
    assert derived["stats"]["peer_targets"] == 1
    assert derived["stats"]["calls_unmapped"] == 2


def test_recursion_is_a_real_call(data):
    data.resolutions = resolutions({FEE: {"calls": [
        record(FEE, "FeeCalculator.total", "total", 12, 20, "resolved", target=TOTAL)]}})
    [row] = edges(data, "MethodCalls")
    assert row["caller_method"] == row["callee_method"] == mid(FEE, "FeeCalculator.total")


# ── PossiblyCalls ────────────────────────────────────────────────

def test_ambiguous_record_fans_out_to_in_graph_candidates(data):
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "log", 7, 9, "ambiguous", via="none", reason="union",
               candidates=[B_LOG, A_LOG, target(FEE, "FeeCalculator", kind="class"),
                           target("shared/x.py", "X.log", repo="shared", module="shared.x"),
                           target(FEE, "FeeCalculator.missing")])]}})
    rows = edges(data, "PossiblyCalls")
    assert sorted(r["callee_method"] for r in rows) == sorted(
        [mid(BASE, "BaseCalculator.log"), mid(AUDIT, "Auditor.log")])
    assert {(r["reason"], r["candidate_count"], r["callee_name"]) for r in rows} == {("union", 2, "log")}


@pytest.mark.parametrize("cap,expected_rows", [(1, 0), (2, 2), (5, 2)])
def test_cap_drops_every_row_of_a_site_above_it(data, monkeypatch, cap, expected_rows):
    monkeypatch.setattr(config, "POSSIBLY_CALLS_MAX_CANDIDATES", cap)
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "log", 7, 9, "ambiguous", reason="duplicate-package",
               candidates=[B_LOG, A_LOG])]}})
    derived = derive_edge_rows(data)
    assert len(derived["rows"]["PossiblyCalls"]) == expected_rows
    assert derived["stats"].get("possibly_capped", 0) == (1 if expected_rows == 0 else 0)


def test_cap_counts_in_graph_candidates_only(data, monkeypatch):
    """Six candidates, five of them in-graph methods: under a cap of 5 the site
    still writes its five rows."""
    monkeypatch.setattr(config, "POSSIBLY_CALLS_MAX_CANDIDATES", 5)
    peer = target("shared/x.py", "X.log", repo="shared", module="shared.x")
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "log", 7, 9, "ambiguous", reason="union",
               candidates=[B_LOG, A_LOG, CALC, TOTAL, B_CALC, peer])]}})
    rows = edges(data, "PossiblyCalls")
    assert len(rows) == 5 and {r["candidate_count"] for r in rows} == {5}


def test_u1_override_writes_method_call_and_possibly_calls(data):
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "calculate", 7, 9, "resolved", target=B_CALC,
               candidates=[CALC, A_LOG], reason="override")]}})
    [call] = edges(data, "MethodCalls")
    assert call["callee_method"] == mid(BASE, "BaseCalculator.calculate")
    rows = edges(data, "PossiblyCalls")
    assert {r["callee_method"] for r in rows} == {mid(FEE, "FeeCalculator.calculate"),
                                                  mid(AUDIT, "Auditor.log")}
    assert {r["reason"] for r in rows} == {"override"}


def test_name_heuristic_only_for_unresolved_calls(data):
    data.resolutions = resolutions({
        CLI: {"calls": [
            record(CLI, "main", "log", 7, 9, "unresolved", via="none", reason="no-answer"),
            record(CLI, "main", "rate", 7, 20, "unresolved", via="none"),
            record(CLI, "main", "log", 5, 4, "unresolved", kind="decorator", via="none")]},
        FEE: {"calls": [
            record(FEE, "FeeCalculator.total", "total", 12, 20, "unresolved", via="none")]},
    })
    derived = derive_edge_rows(data)
    rows = [dict(zip(EDGE_COLUMNS["PossiblyCalls"], r)) for r in derived["rows"]["PossiblyCalls"]]
    assert sorted(r["callee_method"] for r in rows) == sorted(
        [mid(BASE, "BaseCalculator.log"), mid(AUDIT, "Auditor.log")])
    assert {(r["reason"], r["candidate_count"]) for r in rows} == {("name-heuristic", 2)}
    # "rate" names only a property accessor; "total" names only the caller itself
    assert derived["stats"]["possibly_no_candidates"] == 2


def test_name_heuristic_respects_the_cap(data, monkeypatch):
    monkeypatch.setattr(config, "POSSIBLY_CALLS_MAX_CANDIDATES", 1)
    data.resolutions = resolutions({CLI: {"calls": [
        record(CLI, "main", "log", 7, 9, "unresolved", via="none")]}})
    assert edges(data, "PossiblyCalls") == []


def test_file_depends_on_from_method_calls(data):
    data.resolutions = resolutions({
        FEE: {"calls": [record(FEE, "FeeCalculator.total", "calculate", 12, 20, "resolved",
                               target=CALC)]},
        CLI: {"calls": [record(CLI, "main", "total", 6, 15, "resolved", target=TOTAL),
                        record(CLI, "main", "log", 7, 20, "ambiguous", candidates=[A_LOG])]}})
    pairs = {(r["source_file"], r["target_file"]) for r in edges(data, "FileDependsOn")}
    assert pairs == {(fid(CLI), fid(FEE))}  # no self-dependency, none from PossiblyCalls


# ── ClassInherits, FileImports, FileDependsOn ────────────────────

def test_base_record_becomes_class_inherits(data):
    data.resolutions = resolutions({FEE: {"bases": [
        record(FEE, "<module>", "BaseCalculator", 7, 20, "resolved", kind="base",
               target=target(BASE, "BaseCalculator", kind="class", line=4))]}})
    [row] = edges(data, "ClassInherits")
    assert row == {"edge_id": row["edge_id"], "child_class": cid(FEE, "FeeCalculator"),
                   "parent_class": cid(BASE, "BaseCalculator"), "kind": "extends",
                   "resolution": "lsp"}


def test_dotted_base_maps_by_position_and_strays_are_counted(data):
    data.extracted_entities[FEE]["classes"][1]["bases"] = [
        {"text": "billing.BaseCalculator", "line": 7, "col": 20}]
    parent = target(BASE, "BaseCalculator", kind="class", line=4)
    data.resolutions = resolutions({
        FEE: {"bases": [record(FEE, "<module>", "BaseCalculator", 7, 28, "resolved",
                               kind="base", target=parent),
                        record(FEE, "<module>", "Other", 30, 4, "resolved", kind="base",
                               target=parent)]},
        BASE: {"bases": [record(BASE, "<module>", "ABC", 4, 21, "external", kind="base")]}})
    derived = derive_edge_rows(data)
    assert len(derived["rows"]["ClassInherits"]) == 1
    assert derived["stats"]["bases_unmapped"] == 1 and derived["stats"]["bases_external"] == 1


def test_imports_skip_type_checking_and_peers(data):
    data.resolutions = resolutions({FEE: {"imports": [
        record(FEE, "<module>", "base", 2, 18, "resolved", kind="import",
               target=target(BASE, "", kind="module")),
        record(FEE, "<module>", "audit", 4, 22, "resolved", kind="import",
               target=target(AUDIT, "", kind="module")),
        record(FEE, "<module>", "typing", 1, 5, "external", kind="import"),
        record(FEE, "<module>", "fmt", 2, 30, "resolved", kind="import",
               target=target("shared/fmt.py", "", kind="module", repo="shared", module="shared.fmt")),
    ]}})
    derived = derive_edge_rows(data)
    rows = [dict(zip(EDGE_COLUMNS["FileImports"], r)) for r in derived["rows"]["FileImports"]]
    assert [(r["source_file"], r["target"], r["import"], r["resolution"]) for r in rows] == [
        (fid(FEE), fid(BASE), "iryo.billing.base", "lsp")]
    assert derived["stats"]["imports_type_checking"] == 1
    assert derived["stats"]["peer_targets"] == 1 and derived["stats"]["imports_external"] == 1


def test_type_checking_imports_at_any_depth_never_become_edges(data):
    # 02's two forms: module level (context type_checking) and inside a def
    # (context stays function); both carry type_checking: true.
    data.extracted_entities[CLI]["imports"] += [
        {"module": "iryo.billing.audit", "level": 0, "names": [], "line": 3, "col": 4,
         "context": "type_checking", "condition": "TYPE_CHECKING", "block_id": "if@2:0",
         "type_checking": True},
        {"module": "iryo.billing.audit", "level": 0, "names": [], "line": 6, "col": 8,
         "context": "function", "condition": None, "block_id": "if@5:0",
         "type_checking": True}]
    data.resolutions = resolutions({CLI: {"imports": [
        record(CLI, "<module>", "audit", 3, 22, "resolved", kind="import",
               target=target(AUDIT, "", kind="module")),
        record(CLI, "main", "audit", 6, 26, "resolved", kind="import",
               target=target(AUDIT, "", kind="module"))]}})
    derived = derive_edge_rows(data)
    assert derived["rows"]["FileImports"] == [] and derived["rows"]["FileDependsOn"] == []
    assert derived["stats"]["imports_type_checking"] == 2


def test_base_records_need_a_class_target(data):
    data.resolutions = resolutions({FEE: {"bases": [
        record(FEE, "<module>", "BaseCalculator", 7, 20, "resolved", kind="base",
               target=target(BASE, "BaseCalculator", kind="method", line=4))]}})
    derived = derive_edge_rows(data)
    assert derived["rows"]["ClassInherits"] == [] and derived["stats"]["bases_unmapped"] == 1


def test_file_depends_on_follows_the_three_edge_types(data):
    data.resolutions = resolutions({
        FEE: {"calls": [record(FEE, "FeeCalculator.total", "calculate", 12, 20, "resolved",
                               target=CALC)],
              "bases": [record(FEE, "<module>", "BaseCalculator", 7, 20, "resolved", kind="base",
                               target=target(BASE, "BaseCalculator", kind="class", line=4))],
              "imports": [record(FEE, "<module>", "base", 2, 18, "resolved", kind="import",
                                 target=target(BASE, "", kind="module")),
                          record(FEE, "<module>", "audit", 4, 22, "resolved", kind="import",
                                 target=target(AUDIT, "", kind="module"))]},
        CLI: {"calls": [record(CLI, "main", "total", 6, 15, "resolved", target=TOTAL),
                        record(CLI, "main", "log", 7, 9, "resolved", target=B_LOG),
                        record(CLI, "main", "log", 7, 20, "ambiguous", candidates=[A_LOG])],
              "imports": [record(CLI, "<module>", "fee", 1, 18, "resolved", kind="import",
                                 target=target(FEE, "", kind="module"))]}})
    pairs = {(r["source_file"], r["target_file"]) for r in edges(data, "FileDependsOn")}
    assert pairs == {(fid(FEE), fid(BASE)), (fid(CLI), fid(FEE)), (fid(CLI), fid(BASE))}


def test_records_that_cannot_be_placed_are_counted(data):
    data.resolutions = resolutions({
        "gone/old.py": {"calls": [record(FEE, "FeeCalculator.total", "total", 3, 0,
                                         "resolved", target=TOTAL)]},
        FEE: {"calls": [record(FEE, "nowhere", "log", 3, 0, "ambiguous", candidates=[B_LOG])],
              "imports": [record(FEE, "<module>", "fee", 2, 0, "resolved", kind="import",
                                 target=target(FEE, "", kind="module"))]}})
    derived = derive_edge_rows(data)
    assert derived["stats"]["files_not_scanned"] == 1
    assert derived["stats"]["possibly_unmapped_caller"] == 1
    assert derived["stats"]["imports_unmapped"] == 1  # a file importing itself
    for table in ("MethodCalls", "PossiblyCalls", "FileImports", "FileDependsOn"):
        assert derived["rows"][table] == []
