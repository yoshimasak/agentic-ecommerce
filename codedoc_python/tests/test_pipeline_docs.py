"""Docs track (Phases 1-6) with the fake Gemini client on a small Python tree."""

import asyncio
import json
import os

import pytest

from graph_generator import pipeline
from graph_generator.pipeline import (
    PipelineData, _AdaptiveThrottle, _chunk_content, _extract_json_substring,
    _load_summaries_from_disk, _strip_markdown_fences, _truncate, phase1_scan,
    phase1b_treesitter_entities, phase2_file_summaries, phase3_dir_summaries,
    phase4_topics, phase5_topic_summaries, phase6_index, run_docs_pipeline,
)
from tests.conftest import SAMPLE_TREE, FakeGenaiClient, write_tree


@pytest.fixture
def repo(tmp_path):
    return write_tree(tmp_path / "iryo-repo", SAMPLE_TREE)


@pytest.fixture
def scanned(out_dir, repo):
    data = PipelineData(target_dir=repo)
    phase1_scan(data)
    phase1b_treesitter_entities(data)
    return data


def test_docs_phases_happy_path(scanned, out_dir):
    data = scanned
    client = FakeGenaiClient()
    asyncio.run(phase2_file_summaries(data, client))
    # empty __init__.py files are skipped, the three code files are summarized
    assert sorted(os.path.basename(fp) for fp in data.file_summaries) == [
        "fee.py", "run.py", "service.py"]
    asyncio.run(phase3_dir_summaries(data, client))
    assert data.dir_summaries
    asyncio.run(phase4_topics(data, client))
    assert data.topics[0]["linked_files"] == ["fee.py"]
    asyncio.run(phase5_topic_summaries(data, client))
    assert data.topic_summaries
    phase6_index(data)
    assert os.path.isfile(os.path.join(out_dir, "index.md"))
    with open(os.path.join(out_dir, "reasoning_index.json"), encoding="utf-8") as f:
        assert json.load(f)["topic_tree"][0]["name"] == "サンプルモジュール"


def test_phase2_retries_rate_limit_without_sleeping(scanned, out_dir, instant_sleeps):
    data = scanned
    data.file_list = [fp for fp in data.file_list if fp.endswith("fee.py")]
    script = [Exception("429 RESOURCE_EXHAUSTED"), "OK summary text"]
    asyncio.run(phase2_file_summaries(data, FakeGenaiClient(script=script)))
    assert list(data.file_summaries.values()) == ["OK summary text"]
    assert instant_sleeps and all(s > 0 for s in instant_sleeps)


def test_phase2_empty_response_is_not_written(scanned, out_dir, instant_sleeps):
    """Persistent empty text: no blank summary is saved, and the three retry
    rounds ask for their 30/90/180 s cooldowns (recorded, not slept)."""
    data = scanned
    data.file_list = [fp for fp in data.file_list if fp.endswith("fee.py")]
    asyncio.run(phase2_file_summaries(data, FakeGenaiClient(responder=lambda m, c, cfg: "")))
    assert data.file_summaries == {}
    assert [s for s in instant_sleeps if s >= 30] == [30, 90, 180]


def test_phase2_map_reduce_on_large_file(scanned, out_dir):
    data = scanned
    data.file_list = [fp for fp in data.file_list if fp.endswith("fee.py")]
    script = [Exception("400 INVALID_ARGUMENT: request too large")]
    asyncio.run(phase2_file_summaries(data, FakeGenaiClient(script=script)))
    assert len(data.file_summaries) == 1  # chunk summaries merged


def test_load_summaries_from_disk_keys(tmp_path, out_dir):
    """topic_tree from reasoning_index.json; dir summaries by dir path; topic
    summaries by topic name (the PHP base used the wrong keys for all three)."""
    target = str(tmp_path / "proj")
    sub = os.path.join(target, "pkg")
    os.makedirs(sub)
    data = PipelineData(target_dir=target, dir_queue=[sub, target])
    os.makedirs(os.path.join(out_dir, "summaries", "dirs"))
    with open(os.path.join(out_dir, "summaries", "dirs", "proj_pkg.md"), "w",
              encoding="utf-8") as f:
        f.write("pkg の要約")
    with open(os.path.join(out_dir, "reasoning_index.json"), "w", encoding="utf-8") as f:
        json.dump({"summary_tree": {}, "topic_tree": [
            {"name": "会計 モジュール", "linked_files": ["fee.py"], "subtopics": []}]}, f)
    os.makedirs(os.path.join(out_dir, "topics"))
    with open(os.path.join(out_dir, "topics", "会計_モジュール.md"), "w", encoding="utf-8") as f:
        f.write("会計の説明")
    _load_summaries_from_disk(data)
    assert data.dir_summaries == {sub: "pkg の要約"}
    assert [t["name"] for t in data.topics] == ["会計 モジュール"]
    assert data.topic_summaries == {"会計 モジュール": "会計の説明"}


def test_helpers():
    assert _truncate("x" * 100, 40).endswith("[TRUNCATED]") and _truncate("ab", 10) == "ab"
    assert _strip_markdown_fences("```json\n{\"a\":1}\n```") == '{"a":1}'
    text = "\n".join(f"line{i}" for i in range(1000))
    assert "".join(_chunk_content(text, chunk_size=100)) == text
    assert _extract_json_substring('noise {"a": 1} trailing') == {"a": 1}
    with pytest.raises(ValueError):
        _extract_json_substring("no json here")


def test_throttle_circuit_breaker_waits_through_injected_sleep(instant_sleeps):
    t = _AdaptiveThrottle()

    async def exercise():
        for _ in range(_AdaptiveThrottle._WINDOW):
            await t.on_rate_limit()
        await t.wait()
        await t.on_success()
    asyncio.run(exercise())
    assert any(s >= 59 for s in instant_sleeps)  # the 60 s circuit pause
    t.reset()
    assert t.current_delay == 0.0


def test_run_docs_pipeline_end_to_end_and_resume(repo, out_dir, monkeypatch):
    monkeypatch.setattr(pipeline.genai, "Client", lambda **kw: FakeGenaiClient())
    first = asyncio.run(run_docs_pipeline(repo, repo="iryo"))
    assert first.repo == "iryo" and len(first.file_summaries) == 3
    assert os.path.isfile(os.path.join(out_dir, "index.md"))
    calls = {"n": 0}

    def counting(model, contents, cfg):
        calls["n"] += 1
        return "要約"
    monkeypatch.setattr(pipeline.genai, "Client", lambda **kw: FakeGenaiClient(responder=counting))
    second = asyncio.run(run_docs_pipeline(repo, repo="iryo"))
    assert len(second.file_summaries) == 3
    assert calls["n"] == 0  # summaries, dirs, topics and topic docs all resumed
