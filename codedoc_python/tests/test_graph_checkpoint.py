"""Graph checkpoint: id_scheme plus the hashes of resolutions.json and the
sources; a change restarts Phases 8-10 (spec §2.2, §5.10, §6.4)."""

import hashlib
import json
import os

import pytest

from graph_generator.pipeline import (
    EDGE_COLUMNS, ID_SCHEME, _load_graph_checkpoint, _save_graph_checkpoint, run_graph_pipeline,
)
from tests.conftest import agreed_resolutions_hash
from tests.graph_samples import FEE, record, resolutions, sample_data, target


@pytest.fixture
def data(tmp_path, out_dir):
    data = sample_data(tmp_path)
    data.resolutions = resolutions({FEE: {"calls": [
        record(FEE, "FeeCalculator.total", "calculate", 12, 20, "resolved",
               target=target(FEE, "FeeCalculator.calculate", line=8))]}})
    return data


def test_resolutions_hash_matches_the_agreed_formula():
    from graph_generator.resolution import resolutions_hash
    artifact = {"version": 1, "repo": "iryo", "files": {"a.py": {"sha256": "1", "calls": []}}}
    assert resolutions_hash(artifact) == agreed_resolutions_hash(artifact)
    timed = {**artifact, "stats": {"elapsed_seconds": 12.5, "timeouts": 0}}
    assert resolutions_hash(timed) == resolutions_hash(artifact)  # "stats" is not hashed


def test_checkpoint_stores_scheme_and_fingerprint(data, out_dir):
    _save_graph_checkpoint(data, "phase9")
    with open(os.path.join(out_dir, "graph_checkpoint.json"), encoding="utf-8") as f:
        cp = json.load(f)
    assert cp["id_scheme"] == ID_SCHEME == 1
    assert cp["resolutions_hash"] == agreed_resolutions_hash(data.resolutions)
    assert cp["sources_hash"] == hashlib.sha256(
        json.dumps(data.file_hashes, sort_keys=True).encode("utf-8")).hexdigest()
    assert _load_graph_checkpoint(data) == "phase9"


@pytest.mark.parametrize("change", ["resolutions", "sources"])
def test_changed_inputs_discard_the_checkpoint(data, out_dir, change, capsys):
    _save_graph_checkpoint(data, "phase10")
    if change == "resolutions":
        data.resolutions["files"][FEE]["calls"][0]["status"] = "unresolved"
    else:
        data.file_hashes[FEE] = "0" * 64
    assert _load_graph_checkpoint(data) is None
    assert "rewriting nodes and edges from Phase 8" in capsys.readouterr().out


def test_checkpoint_and_graph_meta_are_ascii_json(tmp_path, out_dir, fake_spanner,
                                                 fake_vertexai, monkeypatch):
    monkeypatch.setattr("graph_generator.pipeline.phase1c_lsp_resolution", lambda data: None)
    data = sample_data(tmp_path, repo="会計")
    run_graph_pipeline(data)
    for name in ("graph_checkpoint.json", "graph_meta.json"):
        with open(os.path.join(out_dir, name), encoding="utf-8") as f:
            text = f.read()
        assert text.isascii() and json.loads(text)["id_scheme"] == 1


def test_new_stats_alone_keep_the_checkpoint(data, out_dir):
    _save_graph_checkpoint(data, "phase10")
    data.resolutions["stats"] = {"elapsed_seconds": 12.5}
    assert _load_graph_checkpoint(data) == "phase10"


def test_graph_track_resumes_then_rewrites_after_a_change(data, fake_spanner, fake_vertexai, out_dir,
                                                          monkeypatch):
    monkeypatch.setattr("graph_generator.pipeline.phase1c_lsp_resolution", lambda data: None)
    run_graph_pipeline(data)
    [row] = fake_spanner.mutations["MethodCalls"]
    assert len(row) == len(EDGE_COLUMNS["MethodCalls"]) == 7
    assert fake_spanner.columns["MethodCalls"] == EDGE_COLUMNS["MethodCalls"]

    fake_spanner.mutations.clear()
    run_graph_pipeline(data)
    assert fake_spanner.mutations == {}  # same inputs: Phases 8-10 skipped

    data.resolutions["files"][FEE]["calls"].append(
        record(FEE, "FeeCalculator.total", "helper", 12, 35, "resolved",
               target=target(FEE, "helper", line=19)))
    run_graph_pipeline(data)
    assert len(fake_spanner.mutations["MethodCalls"]) == 2
    assert fake_spanner.mutations["Files"]  # nodes rewritten too
