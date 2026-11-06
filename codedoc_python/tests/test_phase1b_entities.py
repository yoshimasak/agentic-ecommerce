"""Phase 1.5 glue and Phase 2 reads (spec §2.6, §4, §4.5; master C2 reuse rule; sub-plan 01 hand-off)."""

import asyncio
import copy
import hashlib
import json
import os
import sys
import types

import pytest

from graph_generator import pipeline, treesitter_parser
from graph_generator.pipeline import PipelineData, phase1_scan, phase1b_treesitter_entities
from graph_generator.py_model import Discovery, Unit
from tests.conftest import FakeGenaiClient, write_tree

FILES = {
    "pkg/__init__.py": "",
    "pkg/money.py": ("class Money:\n    def __add__(self, other):\n        return self\n\n"
                     "    @property\n    def amount(self):\n        return 1\n"),
    "pkg/use.py": "def total(a, b):\n    return (a + b).amount\n",
}
ALL = sorted([*FILES, "scripts_run.py"])
CP932 = "# -*- coding: cp932 -*-\ndef 実行():\n    return '患者'\n".encode("cp932")


@pytest.fixture
def repo(tmp_path):
    root = write_tree(tmp_path / "demo", FILES)
    with open(os.path.join(root, "scripts_run.py"), "wb") as f:
        f.write(CP932)
    return root


def _run(root, discovery=None) -> PipelineData:
    data = PipelineData(target_dir=root)
    phase1_scan(data)
    if discovery is not None:
        data.discovery = discovery
    phase1b_treesitter_entities(data)
    return data


def _saved(out_dir) -> dict:
    with open(os.path.join(out_dir, "entities.json"), encoding="utf-8") as f:
        return json.load(f)


def _log(out_dir) -> str:
    with open(os.path.join(out_dir, "error_log.txt"), encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def parse_calls(monkeypatch):
    calls: list[str] = []
    real = treesitter_parser.parse_entities

    def counting(relpath, content, **kwargs):
        calls.append(relpath)
        return real(relpath, content, **kwargs)

    monkeypatch.setattr(treesitter_parser, "parse_entities", counting)
    return calls


def test_first_run_extracts_every_file_with_cross_file_sites(repo, out_dir, parse_calls):
    data = _run(repo)
    payload = _saved(out_dir)
    assert (payload["version"], payload["repo"]) == (1, "demo")
    assert payload["extractor_revision"] == treesitter_parser.EXTRACTOR_REVISION
    assert sorted(payload["entities"]) == ALL == sorted(parse_calls)
    assert payload["entities"] == data.extracted_entities
    use = payload["entities"]["pkg/use.py"]
    assert [s["kind"] for m in use["classes"][0]["members"] for s in m["sites"]] == [
        "operator", "attribute_get"]
    run = payload["entities"]["scripts_run.py"]
    assert run["classes"][0]["members"][1]["qualname"] == "実行"
    assert run["sha256"] == hashlib.sha256(CP932).hexdigest() == data.file_hashes["scripts_run.py"]
    assert (run["module"], run["unit"], run["origin"]) == (None, "", "package")
    assert len({r["filters_hash"] for r in payload["entities"].values()}) == 1
    assert data.timings["phase1b_treesitter"] >= 0


def test_unchanged_files_are_reused(repo, out_dir, parse_calls, capsys):
    _run(repo)
    parse_calls.clear()
    data = _run(repo)
    assert parse_calls == []
    assert sorted(data.extracted_entities) == ALL
    assert "Parsed 0 files, reused 4" in capsys.readouterr().out


def test_changed_file_is_reparsed_and_deleted_file_dropped(repo, out_dir, parse_calls):
    _run(repo)
    parse_calls.clear()
    write_tree(repo, {"pkg/use.py": "def total(a, b):\n    return a + b + 1\n"})
    os.remove(os.path.join(repo, "pkg", "__init__.py"))
    data = _run(repo)
    assert parse_calls == ["pkg/use.py"]
    assert "pkg/__init__.py" not in _saved(out_dir)["entities"]
    assert data.extracted_entities["pkg/use.py"]["sha256"] == hashlib.sha256(
        b"def total(a, b):\n    return a + b + 1\n").hexdigest()


def test_changed_filters_reparse_every_file(repo, out_dir, parse_calls):
    _run(repo)
    parse_calls.clear()
    write_tree(repo, {"pkg/money.py": FILES["pkg/money.py"]
                      + "\n    def __getitem__(self, k):\n        return k\n"})
    _run(repo)
    assert sorted(parse_calls) == ALL


def test_another_extractor_revision_reparses_every_file(repo, out_dir, parse_calls, monkeypatch):
    pickled = copy.deepcopy(_run(repo))   # what pipeline_data.pkl would hold
    parse_calls.clear()
    monkeypatch.setattr(treesitter_parser, "EXTRACTOR_REVISION",
                        treesitter_parser.EXTRACTOR_REVISION + 1)
    phase1_scan(pickled)
    phase1b_treesitter_entities(pickled)
    assert sorted(parse_calls) == ALL
    assert _saved(out_dir)["extractor_revision"] == treesitter_parser.EXTRACTOR_REVISION
    parse_calls.clear()
    _run(repo)
    assert parse_calls == []


def test_phase1b_never_writes_file_hashes(repo, out_dir, parse_calls):
    data = PipelineData(target_dir=repo)
    phase1_scan(data)
    hashes = dict(data.file_hashes)
    write_tree(repo, {"pkg/use.py": "def total(a):\n    return a\n"})
    phase1b_treesitter_entities(data)
    assert data.file_hashes == hashes
    assert data.extracted_entities["pkg/use.py"]["sha256"] == hashes["pkg/use.py"]
    parse_calls.clear()
    _run(repo)
    assert parse_calls == ["pkg/use.py"]


def _discovery(repo, unit_of=None) -> Discovery:
    units = [Unit(key=key, display_name=key, root="", managers=("none",), import_roots=("",),
                  is_repo_unit=key == "demo") for key in ("demo", "tools")]
    return Discovery(repo="demo", repo_root=repo, units=units,
                     unit_of_file={rel: (unit_of or {}).get(rel, "demo") for rel in ALL},
                     envs={}, python_version="3.12", python_version_known=False,
                     platform="Linux")


def test_identity_comes_from_discovery_and_a_changed_identity_is_reextracted(
        repo, out_dir, parse_calls, monkeypatch):
    fake = types.ModuleType("graph_generator.py_units")
    fake.module_name = lambda rel, unit: None if rel.startswith("scripts") else \
        rel[:-3].replace("/__init__", "").replace("/", ".")
    fake.script_module_name = lambda rel: rel.rsplit("/", 1)[-1][:-3]
    fake.origin_of = lambda rel, unit: "script" if rel.startswith("scripts") else "package"
    monkeypatch.setitem(sys.modules, "graph_generator.py_units", fake)

    data = _run(repo, _discovery(repo))
    got = {rel: (r["module"], r["unit"], r["origin"]) for rel, r in data.extracted_entities.items()}
    assert got == {"pkg/__init__.py": ("pkg", "demo", "package"),
                   "pkg/money.py": ("pkg.money", "demo", "package"),
                   "pkg/use.py": ("pkg.use", "demo", "package"),
                   "scripts_run.py": ("scripts_run", "demo", "script")}
    parse_calls.clear()
    fake.origin_of = lambda rel, unit: "test" if rel == "pkg/use.py" else (
        "script" if rel.startswith("scripts") else "package")
    again = _run(repo, _discovery(repo))
    assert parse_calls == ["pkg/use.py"]
    assert again.extracted_entities["pkg/use.py"]["origin"] == "test"
    parse_calls.clear()
    moved = _run(repo, _discovery(repo, {"pkg/money.py": "tools"}))
    assert parse_calls == ["pkg/money.py"]
    assert moved.extracted_entities["pkg/money.py"]["unit"] == "tools"
    parse_calls.clear()
    fake.module_name = lambda rel, unit: "renamed." + rel[:-3].replace("/", ".")
    renamed = _run(repo, _discovery(repo, {"pkg/money.py": "tools"}))
    assert sorted(parse_calls) == ALL
    assert renamed.extracted_entities["pkg/use.py"]["module"] == "renamed.pkg.use"


def test_unreadable_file_loses_its_record_and_leaves_the_file_list(repo, out_dir):
    _run(repo)
    data = PipelineData(target_dir=repo)
    phase1_scan(data)
    target = os.path.join(repo, "pkg", "use.py")
    os.remove(target)
    os.mkdir(target)                      # still listed, but open() fails
    phase1b_treesitter_entities(data)
    assert "pkg/use.py" not in data.extracted_entities
    assert "pkg/use.py" not in _saved(out_dir)["entities"]
    assert target not in data.file_list
    assert "pkg/use.py" in data.file_hashes      # Phase 1 owns the hashes
    assert "cannot read pkg/use.py" in _log(out_dir)


def test_failing_scan_or_extraction_is_logged_and_skipped(repo, out_dir, monkeypatch):
    real_scan = treesitter_parser.scan_definitions
    real_parse = treesitter_parser.parse_entities

    def scan(content):
        if "実行" in content:
            raise RuntimeError("scan boom")
        return real_scan(content)

    def parse(relpath, content, **kwargs):
        if relpath == "pkg/use.py":
            raise RuntimeError("boom")
        return real_parse(relpath, content, **kwargs)

    monkeypatch.setattr(treesitter_parser, "scan_definitions", scan)
    monkeypatch.setattr(treesitter_parser, "parse_entities", parse)
    data = _run(repo)
    assert sorted(data.extracted_entities) == ["pkg/__init__.py", "pkg/money.py", "scripts_run.py"]
    log = _log(out_dir)
    assert "definition scan failed for scripts_run.py" in log
    assert "extraction failed for pkg/use.py" in log


def test_read_source_file_decodes_like_the_extractor(tmp_path):
    path = tmp_path / "legacy.py"
    path.write_bytes(CP932)
    assert pipeline._read_source_file(str(path)) == CP932.decode("cp932")


def test_phase2_map_reduce_splits_with_chunk_by_structure(repo, out_dir, monkeypatch):
    data = _run(repo)
    data.file_list = [fp for fp in data.file_list if fp.endswith("money.py")]
    budgets: list[int] = []
    real = treesitter_parser.chunk_by_structure

    def spy(content, max_chars):
        budgets.append(max_chars)
        return real(content, max_chars)

    monkeypatch.setattr(treesitter_parser, "chunk_by_structure", spy)
    script = [Exception("400 INVALID_ARGUMENT: request too large")]
    asyncio.run(pipeline.phase2_file_summaries(data, FakeGenaiClient(script=script)))
    assert budgets == [pipeline._CHUNK_CHARS]
    assert len(data.file_summaries) == 1


@pytest.fixture(autouse=True)
def _no_phase1_discovery(monkeypatch):
    """Sub-plan 03 runs discovery in phase1_scan. These Phase 1.5 tests choose each file's
    identity through _run's `discovery`, so Phase 1 leaves data.discovery unset here."""
    from graph_generator import pipeline as pipeline_module

    monkeypatch.setattr(pipeline_module, "_discover", lambda data: None)
