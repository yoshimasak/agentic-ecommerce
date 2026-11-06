"""chunk_by_structure: top-level defs and classes, character budget, no endless loop (spec §4.5)."""

import re

import pytest

from graph_generator.treesitter_parser import chunk_by_structure


def _module(n_funcs: int, word: str = "value") -> str:
    parts = ['"""Billing helpers."""', "import os", ""]
    for i in range(n_funcs):
        parts += [f"def f{i}(x):", f"    {word}_a = x + {i}", f"    {word}_b = x * {i}",
                  f"    return {word}_a + {word}_b", ""]
    return "\n".join(parts) + "\n"


def test_small_file_is_one_chunk_with_every_unit():
    src = _module(3)
    chunks = chunk_by_structure(src, 10_000)
    assert len(chunks) == 1
    for unit in ('"""Billing helpers."""', "import os", "def f0(x):", "def f2(x):"):
        assert unit in chunks[0]


def test_chunks_respect_the_budget_and_keep_each_def_whole():
    src = _module(40)
    chunks = chunk_by_structure(src, 400)
    assert len(chunks) > 1
    assert all(len(chunk) <= 400 for chunk in chunks)
    joined = "\n".join(chunks)
    for i in range(40):
        holders = [c for c in chunks if f"def f{i}(x):" in c]
        assert len(holders) == 1
        assert f"    return value_a + value_b" in holders[0].split(f"def f{i}(x):", 1)[1]
    positions = [joined.index(f"def f{i}(x):") for i in range(40)]
    assert positions == sorted(positions)


def test_budget_counts_characters_not_bytes():
    src = _module(30, word="患者の金額")
    chunks = chunk_by_structure(src, 400)
    assert all(len(chunk) <= 400 for chunk in chunks)
    assert any(len(chunk.encode("utf-8")) > 400 for chunk in chunks)


def test_large_class_is_split_per_member_with_its_header():
    methods = "\n".join(f"    def m{i}(self):\n        return {i}\n" for i in range(30))
    src = f"@dataclass\nclass Big(Base):\n{methods}"
    chunks = chunk_by_structure(src, 300)
    assert len(chunks) > 1
    assert all(chunk.startswith("@dataclass\nclass Big(Base):") for chunk in chunks)
    for i in range(30):
        assert sum(f"def m{i}(self):" in chunk for chunk in chunks) == 1


def test_oversized_function_is_split_by_characters_with_headers():
    body = "\n".join(f"    v{i} = {i}" for i in range(200))
    src = f"def huge():\n{body}\n"
    chunks = chunk_by_structure(src, 500)
    assert len(chunks) > 1
    assert all(chunk.startswith("# function_definition line 1 part ") for chunk in chunks)
    payloads = re.split(r"(?:^|\n\n)# function_definition line 1 part \d+\n", "\n\n".join(chunks))
    assert "".join(payloads) == src.rstrip("\n")


@pytest.mark.parametrize("prefix", ["", "@register\n"])
def test_oversized_class_without_body_statements_is_split_by_characters(prefix):
    src = prefix + "class Wide(" + ", ".join(f"Base{i}" for i in range(100)) + "):\n"
    chunks = chunk_by_structure(src, 300)
    node = "decorated_definition" if prefix else "class_definition"
    assert len(chunks) > 1
    payloads = re.split(rf"(?:^|\n\n)# {node} line 1 part \d+\n", "\n\n".join(chunks))
    assert "".join(payloads) == src.rstrip("\n")


@pytest.mark.parametrize("budget", [0, 1, 5, 50])
def test_tiny_budgets_terminate(budget):
    src = _module(2) + "class K:\n    def m(self):\n        return 1\n"
    chunks = chunk_by_structure(src, budget)
    assert chunks and all(isinstance(chunk, str) for chunk in chunks)


@pytest.mark.parametrize("src", ["", "   \n\n"])
def test_blank_file_has_no_chunks(src):
    assert chunk_by_structure(src, 100) == []


def test_crlf_and_comments_survive():
    chunks = chunk_by_structure("# header\r\ndef a():\r\n    return 1\r\n", 1000)
    assert chunks == ["# header\n\ndef a():\n    return 1"]
