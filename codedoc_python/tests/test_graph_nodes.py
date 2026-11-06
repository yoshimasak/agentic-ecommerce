"""Phase 8 node rows from entities.json + Discovery (spec §6.1, §6.4)."""

import json

import pytest

from graph_generator import pipeline
from graph_generator.pipeline import NODE_COLUMNS, _make_id, build_node_rows, derive_edge_rows
from tests.graph_samples import AUDIT, BASE, CLI, FEE, INIT, SOURCES, sample_data


def _by(built, table, key="qualname"):
    cols = NODE_COLUMNS[table]
    return {dict(zip(cols, r))[key]: dict(zip(cols, r)) for r in built["rows"][table]}


@pytest.fixture
def data(tmp_path, out_dir):
    return sample_data(tmp_path)


def test_every_row_follows_the_spec_columns(data):
    built = build_node_rows(data)
    for table, rows in built["rows"].items():
        assert all(len(r) == len(NODE_COLUMNS[table]) for r in rows), table


def test_files_carry_module_distribution_origin(data):
    files = _by(build_node_rows(data), "Files", key="path")
    assert sorted(files) == sorted(SOURCES)
    fee = files[FEE]
    assert (fee["module"], fee["distribution"], fee["origin"]) == (
        "iryo.billing.fee", "iryo-billing", "package")
    assert fee["directory"] == "libs/billing/src/iryo/billing" and fee["extension"] == ".py"
    assert files[CLI]["distribution"] == "desk"
    assert fee["file_id"] == _make_id("file", "iryo", FEE, "")


def test_distribution_falls_back_to_discovery(data):
    del data.extracted_entities[AUDIT]
    data.extracted_entities[INIT]["unit"] = ""
    files = _by(build_node_rows(data), "Files", key="path")
    assert files[AUDIT]["distribution"] == "iryo-billing" and files[AUDIT]["module"] == ""
    assert files[INIT]["distribution"] == "iryo-billing"


def test_classes_include_module_pseudo_class(data):
    built = build_node_rows(data)
    classes = {(r[NODE_COLUMNS["Classes"].index("file_id")], r[2]): dict(zip(NODE_COLUMNS["Classes"], r))
               for r in built["rows"]["Classes"]}
    fee_file = built["file_id_map"][FEE]
    pseudo = classes[(fee_file, "<module>")]
    assert pseudo["kind"] == "module" and pseudo["fqcn"] == "iryo.billing.fee.<module>"
    assert pseudo["class_id"] == _make_id("class", "iryo", FEE, "<module>")
    calc = classes[(fee_file, "FeeCalculator")]
    assert calc["fqcn"] == "iryo.billing.fee.FeeCalculator" and calc["module"] == "iryo.billing.fee"
    assert calc["decorators"] == "[]" and calc["metaclass"] == ""
    assert (calc["start_line"], calc["end_line"]) == (7, 16)
    assert calc["summary"] == "iryo.billing.fee.FeeCalculator: class"
    base = classes[(built["file_id_map"][BASE], "BaseCalculator")]
    assert base["kind"] == "abc"
    assert len([k for k in classes if k[1] == "<module>"]) == len(SOURCES)


def test_class_decorators_and_metaclass_text(data):
    cls = data.extracted_entities[AUDIT]["classes"][1]
    cls["class_decorators"] = [{"text": "dataclass(eq=False)", "line": 1, "col": 1}]
    cls["metaclass"] = {"text": "Registry", "line": 1, "col": 30}
    row = _by(build_node_rows(data), "Classes")["Auditor"]
    assert json.loads(row["decorators"]) == ["dataclass(eq=False)"]
    assert row["metaclass"] == "Registry"


def test_methods_lambdas_properties_and_module_member(data):
    methods = {(r[3], r[4]): dict(zip(NODE_COLUMNS["Methods"], r))
               for r in build_node_rows(data)["rows"]["Methods"]}
    fee_file = _make_id("file", "iryo", FEE, "")
    lam = methods[(fee_file, "helper.<locals>.<lambda@20>")]
    assert lam["member_kind"] == "lambda" and lam["signature"] == "lambda x"
    assert lam["class_id"] == _make_id("class", "iryo", FEE, "<module>")
    prop = methods[(fee_file, "FeeCalculator.rate{get}")]
    assert prop["member_kind"] == "property_get" and json.loads(prop["decorators"]) == ["property"]
    assert prop["fqmn"] == "iryo.billing.fee.FeeCalculator.rate{get}"
    assert prop["return_type"] == "float"
    calc = methods[(fee_file, "FeeCalculator.calculate")]
    assert calc["signature"] == "def calculate(self, a: int) -> int"
    assert calc["method_id"] == _make_id("method", "iryo", FEE, "FeeCalculator.calculate")
    body = methods[(fee_file, "<module>")]
    assert body["member_kind"] == "module_body" and body["signature"] == "<module>"


def test_entry_points_from_unit_scripts(data):
    methods = {(r[3], r[4]): dict(zip(NODE_COLUMNS["Methods"], r))
               for r in build_node_rows(data)["rows"]["Methods"]}
    cli_file = _make_id("file", "iryo", CLI, "")
    assert json.loads(methods[(cli_file, "main")]["entry_points"]) == ["desk-gui", "iryo-desk"]
    fee_file = _make_id("file", "iryo", FEE, "")
    assert methods[(fee_file, "helper")]["entry_points"] == "[]"


def test_id_maps_use_relpath_qualname_keys(data):
    built = build_node_rows(data)
    assert built["class_id_map"][f"{FEE}|FeeCalculator"] == _make_id("class", "iryo", FEE, "FeeCalculator")
    assert built["method_id_map"][f"{BASE}|BaseCalculator.log"] == _make_id(
        "method", "iryo", BASE, "BaseCalculator.log")
    assert built["module_id_map"]["会計"] and set(built["dir_id_map"]) >= {"", "apps/desk/src/desk"}


def test_duplicate_member_written_once_and_collision_raises(data, monkeypatch):
    members = data.extracted_entities[AUDIT]["classes"][1]["members"]
    members.append(dict(members[0]))
    rows = build_node_rows(data)["rows"]["Methods"]
    assert sum(1 for r in rows if r[4] == "Auditor.log") == 1
    monkeypatch.setattr(pipeline, "_make_id", lambda kind, repo, rel, q: "a_same")
    with pytest.raises(RuntimeError, match="collision"):
        build_node_rows(data)


def test_records_of_unscanned_files_are_ignored(data):
    data.extracted_entities["gone/old.py"] = {"module": "old", "unit": "u", "classes": [
        {"name": "<module>", "qualname": "<module>", "kind": "module", "members": []}]}
    assert "gone/old.py|<module>" not in build_node_rows(data)["class_id_map"]


def test_repos_never_share_node_ids(tmp_path, out_dir):
    web = build_node_rows(sample_data(tmp_path / "w", repo="web"))
    api = build_node_rows(sample_data(tmp_path / "a", repo="api"))
    ids = lambda built: {r[0] for rows in built["rows"].values() for r in rows}
    assert ids(web).isdisjoint(ids(api))


def test_structural_edges_file_class_method(data):
    built = build_node_rows(data)
    rows = derive_edge_rows(data)["rows"]
    assert len(rows["FileDefinesClass"]) == len(built["class_id_map"])
    assert len(rows["ClassDefinesMethod"]) == len(built["method_id_map"])
    fee_file, calc = built["file_id_map"][FEE], built["class_id_map"][f"{FEE}|FeeCalculator"]
    assert [fee_file, calc] in [r[1:] for r in rows["FileDefinesClass"]]
    # topic "会計" lists fee.py and __init__.py, each unique in this repo
    assert sorted(r[1] for r in rows["FileBelongsToModule"]) == sorted(
        [fee_file, built["file_id_map"][INIT]])
    assert len(rows["DirContainsFile"]) == len(SOURCES)
