"""Graph track (Phases 8-10): identity, language-neutral builders, writers,
checkpoints — all against the fake Spanner and fake vertexai."""

import json
import os

import pytest
from google.api_core.exceptions import Aborted

from graph_generator import config
from graph_generator.pipeline import (
    ID_SCHEME, PipelineData, _batch_insert, _edge_id, _load_graph_checkpoint, _make_id,
    _save_graph_checkpoint, build_node_rows, derive_edge_rows, phase1_scan,
    phase8_write_nodes, phase9_write_edges, phase10_generate_embeddings,
    run_graph_pipeline,
)
from tests.conftest import SAMPLE_TREE, FakeSpannerDb, write_tree


@pytest.fixture
def scanned(tmp_path, out_dir):
    data = PipelineData(target_dir=write_tree(tmp_path / "iryo-repo", SAMPLE_TREE), repo="iryo")
    phase1_scan(data)
    data.topics = [{"name": "会計", "linked_files": ["fee.py", "__init__.py", "missing.py"]}]
    return data


def test_make_id_is_deterministic_prefixed_and_scoped():
    a = _make_id("method", "iryo", "libs/fee.py", "FeeCalculator.calculate")
    assert a == _make_id("method", "iryo", "libs/fee.py", "FeeCalculator.calculate")
    assert a.startswith(config.ID_PREFIX + "_") and len(a) == len(config.ID_PREFIX) + 17
    assert a != _make_id("method", "other", "libs/fee.py", "FeeCalculator.calculate")
    assert a != _make_id("class", "iryo", "libs/fee.py", "FeeCalculator.calculate")
    # NUL joining: moving a separator between parts changes the ID
    assert _make_id("file", "r", "a|b", "") != _make_id("file", "r|a", "b", "")
    assert _edge_id("MethodCalls", "x", "y") != _edge_id("PossiblyCalls", "x", "y")
    assert _make_id("file", "r", "caf\udce9.py", "")  # a surrogate-escaped name never raises


def test_build_node_rows_files_topics_dirs(scanned):
    built = build_node_rows(scanned)
    files = {r[4]: r for r in built["rows"]["Files"]}
    assert sorted(files) == sorted(SAMPLE_TREE)
    fee = files["iryo/billing/fee.py"]
    assert fee[1:4] == ["fee.py", ".py", "iryo/billing"] and fee[-1] == "iryo"
    assert files["scripts/run.py"][3] == "scripts"
    assert built["file_id_map"]["iryo/billing/fee.py"] == fee[0]
    assert set(built["dir_id_map"]) == {"", "iryo", "iryo/billing", "scripts"}
    assert built["module_id_map"]["会計"] == built["rows"]["Modules"][0][0]
    assert built["rows"]["Classes"] == [] and built["rows"]["Methods"] == []
    assert build_node_rows(scanned)["file_id_map"] == built["file_id_map"]


def test_derive_structural_edges(scanned):
    built = build_node_rows(scanned)
    for k in ("file_id_map", "module_id_map", "dir_id_map"):
        setattr(scanned, k, built[k])
    rows = derive_edge_rows(scanned)["rows"]
    assert len(rows["DirContainsFile"]) == len(SAMPLE_TREE)
    # fee.py is unique; __init__.py is shared by two files; missing.py is unknown
    assert rows["FileBelongsToModule"] == [[
        _edge_id("FileBelongsToModule", built["file_id_map"]["iryo/billing/fee.py"],
                 built["module_id_map"]["会計"]),
        built["file_id_map"]["iryo/billing/fee.py"], built["module_id_map"]["会計"]]]
    assert rows["MethodCalls"] == [] and rows["ClassInherits"] == []


def test_phase8_9_write_to_fake_spanner(scanned, fake_spanner, out_dir):
    phase8_write_nodes(scanned)
    assert len(fake_spanner.mutations["Files"]) == len(SAMPLE_TREE)
    assert fake_spanner.columns["Files"][0] == "file_id"
    with open(os.path.join(out_dir, "graph_meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    assert meta["repo"] == "iryo" and meta["id_scheme"] == ID_SCHEME == 1
    phase9_write_edges(scanned)
    assert len(fake_spanner.mutations["DirContainsFile"]) == len(SAMPLE_TREE)


def test_phase10_embeds_files_classes_modules(scanned, fake_spanner, fake_vertexai, out_dir):
    fee = os.path.join(scanned.target_dir, "iryo", "billing", "fee.py")
    scanned.file_summaries = {fee: "料金計算"}
    scanned.topic_summaries = {"会計": "会計の要約"}
    scanned.extracted_entities = {"iryo/billing/fee.py": {"classes": [
        {"name": "FeeCalculator", "qualname": "FeeCalculator", "kind": "class",
         "members": [{"name": "calculate"}]}]}}
    phase8_write_nodes(scanned)
    scanned.class_id_map = {"iryo/billing/fee.py|FeeCalculator": "a_class"}
    phase10_generate_embeddings(scanned)
    updated = {t: [r[0] for r in rows] for t, rows in fake_spanner.updates.items()}
    assert updated["Files"] == [scanned.file_id_map["iryo/billing/fee.py"]]
    assert updated["Classes"] == ["a_class"]
    assert updated["Modules"] == [scanned.module_id_map["会計"]]


def test_phase10_uses_embed_location_and_model(scanned, fake_spanner, fake_vertexai, monkeypatch,
                                             out_dir):
    monkeypatch.setattr(config, "EMBED_MODEL", "text-multilingual-embedding-002")
    monkeypatch.setattr(config, "EMBED_LOCATION", "asia-northeast1")
    fee = os.path.join(scanned.target_dir, "iryo", "billing", "fee.py")
    scanned.file_summaries = {fee: "料金計算"}
    phase8_write_nodes(scanned)
    phase10_generate_embeddings(scanned)
    assert fake_vertexai["init"] == [{"project": config.GCP_PROJECT, "location": "asia-northeast1"}]
    assert fake_vertexai["models"] == ["text-multilingual-embedding-002"]
    assert [row[0] for row in fake_spanner.updates["Files"]] == [
        scanned.file_id_map["iryo/billing/fee.py"]]


def test_phase10_reports_failed_embeddings(scanned, fake_spanner, monkeypatch, out_dir):
    import sys
    import types

    class _Model:
        @classmethod
        def from_pretrained(cls, name):
            return cls()

        def get_embeddings(self, texts):
            raise RuntimeError("permanent embedding failure")

    vmod = types.ModuleType("vertexai")
    vmod.init = lambda **kw: None
    lm = types.ModuleType("vertexai.language_models")
    lm.TextEmbeddingModel = _Model
    vmod.language_models = lm
    monkeypatch.setitem(sys.modules, "vertexai", vmod)
    monkeypatch.setitem(sys.modules, "vertexai.language_models", lm)
    scanned.file_summaries = {fp: "summary" for fp in scanned.file_list}
    phase8_write_nodes(scanned)
    phase10_generate_embeddings(scanned)  # logged and counted, not raised
    assert "Files" not in fake_spanner.updates


def test_batch_insert_retries_transient_errors(instant_sleeps):
    class _FlakyDb(FakeSpannerDb):
        def __init__(self):
            super().__init__()
            self.failures = 1

        def batch(self):
            if self.failures:
                self.failures -= 1
                raise Aborted("try again")
            return super().batch()

    db = _FlakyDb()
    _batch_insert(db, "Files", ["file_id"], [["a"], ["b"]])
    assert db.mutations["Files"] == [["a"], ["b"]] and len(instant_sleeps) == 1


def test_checkpoint_roundtrip_and_id_scheme(scanned, out_dir):
    built = build_node_rows(scanned)
    for k in ("file_id_map", "module_id_map", "dir_id_map"):
        setattr(scanned, k, built[k])
    _save_graph_checkpoint(scanned, "phase8")
    fresh = PipelineData(target_dir=scanned.target_dir, file_hashes=dict(scanned.file_hashes))
    assert _load_graph_checkpoint(fresh) == "phase8"
    assert fresh.file_id_map == scanned.file_id_map
    cp_path = os.path.join(out_dir, "graph_checkpoint.json")
    with open(cp_path, encoding="utf-8") as f:
        cp = json.load(f)
    cp["id_scheme"] = ID_SCHEME + 1
    with open(cp_path, "w", encoding="utf-8") as f:
        json.dump(cp, f)
    assert _load_graph_checkpoint(PipelineData(target_dir=scanned.target_dir,
                                               file_hashes=dict(scanned.file_hashes))) is None


def test_run_graph_pipeline_resumes_from_checkpoint(scanned, fake_spanner, fake_vertexai, out_dir,
                                                     monkeypatch):
    monkeypatch.setattr("graph_generator.pipeline.phase1c_lsp_resolution", lambda data: None)
    run_graph_pipeline(scanned)
    assert fake_spanner.mutations["Files"]
    fake_spanner.mutations.clear()
    run_graph_pipeline(scanned)
    assert fake_spanner.mutations == {}  # phases 8-10 skipped on resume
