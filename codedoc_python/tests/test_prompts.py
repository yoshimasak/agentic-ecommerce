"""prompts: Python examples, no PHP or DB-schema wording, placeholders intact."""

import string

import pytest

from graph_generator import prompts

_FORMAT_ARGS = {
    "FILE_SUMMARY_PROMPT": {"file_name": "fee.py", "content": "x = 1"},
    "FILE_CHUNK_SUMMARY_PROMPT": {"file_name": "fee.py", "chunk_index": 1,
                                  "total_chunks": 2, "content": "x = 1"},
    "FILE_MERGE_SUMMARY_PROMPT": {"file_name": "fee.py", "total_chunks": 2,
                                  "total_lines": 10, "chunk_summaries": "s"},
    "DIR_SUMMARY_PROMPT": {"dir_name": "iryo/billing", "child_file_summaries": "a",
                           "child_dir_summaries": "b"},
    "TOPIC_EXTRACTION_PROMPT": {"summaries": "s"},
    "TOPIC_SUMMARY_PROMPT": {"topic_name": "会計", "file_contents": "c", "file_summaries": "s"},
    "TOPIC_MERGE_PROMPT": {"topics_json": "[]"},
}


@pytest.mark.parametrize("name,args", sorted(_FORMAT_ARGS.items()))
def test_prompt_fields_match_pipeline_arguments(name, args):
    template = getattr(prompts, name)
    fields = {f for _, f, _, _ in string.Formatter().parse(template) if f}
    assert fields == set(args)
    assert template.format(**args)


def test_no_php_or_schema_wording():
    names = [n for n in dir(prompts) if n.endswith("_PROMPT")]
    assert sorted(names) == sorted(_FORMAT_ARGS)
    joined = "\n".join(getattr(prompts, n) for n in names)
    for word in (".php", "Phinx", "Migrations", "マイグレーション"):
        assert word not in joined
    assert '"fee.py"' in prompts.TOPIC_EXTRACTION_PROMPT
    assert "JSON形式" in prompts.TOPIC_EXTRACTION_PROMPT  # the conftest fake keys on it
