"""entities.json store and ensure_fresh (spec §2.6 rules 1-3)."""

import json
import os

import pytest

from graph_generator.pipeline import (
    PipelineData, _save_entities, ensure_fresh, phase1_scan, phase1b_treesitter_entities,
)
from tests.conftest import SAMPLE_TREE, write_tree


def _record(sha):
    return {"sha256": sha, "module": "m", "unit": "u", "origin": "package", "classes": []}


@pytest.mark.parametrize("entities,hashes,kept,pending", [
    ({"a.py": _record("1")}, {"a.py": "1"}, ["a.py"], []),
    ({"a.py": _record("1")}, {"a.py": "2"}, [], ["a.py"]),
    ({"gone.py": _record("1")}, {}, [], []),
    ({}, {"new.py": "9"}, [], ["new.py"]),
    ({"a.py": _record("1"), "b.py": _record("x"), "c.py": _record("3")},
     {"a.py": "1", "b.py": "2", "d.py": "4"}, ["a.py"], ["b.py", "d.py"]),
])
def test_ensure_fresh(entities, hashes, kept, pending):
    data = PipelineData(target_dir="/r", extracted_entities=dict(entities), file_hashes=hashes)
    assert ensure_fresh(data) == pending
    assert sorted(data.extracted_entities) == kept
    assert ensure_fresh(data) == pending  # idempotent


def test_save_and_reload_round_trip(tmp_path, out_dir):
    repo = write_tree(tmp_path / "iryo-repo", SAMPLE_TREE)
    data = PipelineData(target_dir=repo, repo="iryo")
    phase1_scan(data)
    data.extracted_entities = {rel: _record(h) for rel, h in data.file_hashes.items()}
    data.extracted_entities["iryo/billing/fee.py"]["module"] = "iryo.会計"
    _save_entities(data)
    with open(os.path.join(out_dir, "entities.json"), encoding="utf-8") as f:
        text = f.read()
    assert text.isascii()  # json.dump(..., ensure_ascii=True), master Global Constraints
    payload = json.loads(text)
    assert payload["version"] == 1 and payload["repo"] == "iryo"
    assert set(payload["entities"]) == set(SAMPLE_TREE)
    again = PipelineData(target_dir=repo, repo="iryo")
    phase1_scan(again)
    assert again.extracted_entities == data.extracted_entities


@pytest.mark.parametrize("version,repo_name", [(2, "iryo"), (1, "other")])
def test_other_version_or_repo_is_discarded(tmp_path, out_dir, version, repo_name):
    repo = write_tree(tmp_path / "iryo-repo", SAMPLE_TREE)
    with open(os.path.join(out_dir, "entities.json"), "w", encoding="utf-8") as f:
        json.dump({"version": version, "repo": repo_name,
                   "entities": {"iryo/__init__.py": _record("x")}}, f)
    data = PipelineData(target_dir=repo, repo="iryo")
    phase1_scan(data)
    assert data.extracted_entities == {}


def test_edited_and_deleted_files_are_dropped_on_the_next_run(tmp_path, out_dir, capsys):
    repo = write_tree(tmp_path / "iryo-repo", SAMPLE_TREE)
    first = PipelineData(target_dir=repo, repo="iryo")
    phase1_scan(first)
    first.extracted_entities = {rel: _record(h) for rel, h in first.file_hashes.items()}
    _save_entities(first)

    with open(os.path.join(repo, "iryo", "billing", "fee.py"), "a", encoding="utf-8") as f:
        f.write("\nRATE = 2\n")
    os.remove(os.path.join(repo, "scripts", "run.py"))
    write_tree(repo, {"iryo/billing/new.py": "def f():\n    return 1\n"})

    second = PipelineData(target_dir=repo, repo="iryo")
    phase1_scan(second)
    assert "iryo/billing/fee.py" not in second.extracted_entities
    assert "scripts/run.py" not in second.extracted_entities
    phase1b_treesitter_entities(second)
    assert "[Phase 1.5] Parsed 5 files, reused 0" in capsys.readouterr().out
    with open(os.path.join(out_dir, "entities.json"), encoding="utf-8") as f:
        saved = json.load(f)["entities"]
    assert sorted(saved) == ["iryo/__init__.py", "iryo/billing/__init__.py",
                             "iryo/billing/fee.py", "iryo/billing/new.py",
                             "iryo/billing/service.py"]
    assert saved["iryo/billing/fee.py"]["sha256"] == second.file_hashes["iryo/billing/fee.py"]
