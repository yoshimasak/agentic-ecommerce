"""Large inputs and end-to-end positions (master plan Review Focus 1, 3, 5)."""

import ast

import pytest

from graph_generator.treesitter_parser import SiteFilters, decode_source, parse_entities, scan_definitions


def _parse(src: str, relpath: str = "pkg/mod.py") -> dict:
    dunders, properties = scan_definitions(src)
    return parse_entities(relpath, src, module="pkg.mod", unit="pkg", origin="package",
                          filters=SiteFilters(dunders, properties))


def _generated_module(n_lines: int) -> tuple[str, int]:
    lines = ['"""Generated module."""', "import os", ""]
    blocks = 0
    while len(lines) + 10 <= n_lines:
        lines += [f"class Model{blocks}(Base):",
                  "    def method(self, x: int = 1) -> int:",
                  "        return helper(x) + self.other(x)",
                  "",
                  f"def func{blocks}(a, b=None):",
                  "    obj.attr = transform(a, 'lit')",
                  "    return [convert(v) for v in a if v]",
                  "",
                  f"TABLE{blocks} = {{'k': func{blocks}}}",
                  ""]
        blocks += 1
    lines += [""] * (n_lines - len(lines))
    return "\n".join(lines) + "\n", blocks


def test_30000_line_module_parses_completely():
    src, blocks = _generated_module(30_000)
    assert src.count("\n") == 30_000
    rec = _parse(src, "pkg/big.py")
    members = [m for c in rec["classes"] for m in c["members"]]
    assert (rec["syntax_errors"], rec["omitted_definitions"]) == ([], 0)
    assert rec["classes"][0]["end_line"] == 30_000
    assert len(rec["classes"]) == blocks + 1
    assert len(members) == 2 * blocks + 1
    assert sum(len(m["sites"]) for m in members) == 1 + 5 * blocks
    assert len(rec["classes"][0]["members"][0]["single_bindings"]) == blocks


def test_long_elif_chain_caps_conditions():
    src = "if x == 0:\n    y = 0\n" + "".join(
        f"elif x == {i}:\n    y = {i}\n" for i in range(1, 600)) + "else:\n    y = -1\n"
    entries = _parse(src)["bindings"]["y"]
    assert len(entries) == 601
    assert (entries[0]["condition"], entries[0]["block_id"]) == ("x == 0", "if@1:0")
    assert entries[1]["condition"] == "not (x == 0) and (x == 1)"
    assert (entries[-1]["condition"], entries[-1]["block_id"]) == (None, "if@1:else")
    assert all(e["condition"] is None or len(e["condition"]) <= 1000 for e in entries)


def _cpython_sites(text: str) -> list[tuple[str, int, int]]:
    """(callee token, line, UTF-16 col) of every call, from CPython's own parser."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            name, line = func.attr, func.end_lineno
            byte_col = func.end_col_offset - len(func.attr.encode("utf-8"))
        else:
            name, line, byte_col = func.id, func.lineno, func.col_offset
        prefix = lines[line - 1].encode("utf-8")[:byte_col].decode("utf-8")
        out.append((name, line, len(prefix.encode("utf-16-le")) // 2))
    return sorted(out, key=lambda t: (t[1], t[2]))


def _our_sites(text: str) -> list[tuple[str, int, int]]:
    rec = _parse(text)
    return sorted(((s["name"], s["line"], s["col"]) for c in rec["classes"] for m in c["members"]
                   for s in m["sites"] if s["kind"] == "call"), key=lambda t: (t[1], t[2]))


LF = ("class Fee:\n    def total(self):\n        return calc(self)\n\x0c\n"
      "def calc(fee):\n\x0c    return round(fee.amount) + fee.rates.pick()\n")


@pytest.mark.parametrize("text", [LF, LF.replace("\n", "\r\n"), LF.replace("\n", "\r")])
def test_line_endings_and_form_feeds_match_cpython(text):
    assert _our_sites(text) == _cpython_sites(text) == [
        ("calc", 3, 15), ("round", 6, 12), ("pick", 6, 42)]
    members = {m["qualname"]: m for c in _parse(text)["classes"] for m in c["members"]}
    assert members["Fee.total"]["name_ranges"] == [[2, 8, 2, 13]]
    assert members["calc"]["name_ranges"] == [[5, 4, 5, 8]]


JA = ("# -*- coding: cp932 -*-\nclass 会計:\n    def 合計(self):\n"
      "        return 計算(self.金額) + total(self)\n")


@pytest.mark.parametrize("raw", [
    JA.encode("cp932"),
    JA.replace("# -*- coding: cp932 -*-\n", "\n").encode("cp932"),
    b"\xef\xbb\xbf" + JA.replace("cp932", "utf-8").encode("utf-8"),
    JA.replace("\n", "\r\n").encode("cp932"),
])
def test_cp932_and_bom_files_give_utf16_columns_of_the_decoded_text(raw):
    text = decode_source(raw)
    assert _our_sites(text) == _cpython_sites(text) == [("計算", 4, 15), ("total", 4, 29)]
    rec = _parse(text)
    cls = next(c for c in rec["classes"] if c["qualname"] == "会計")
    assert cls["name_ranges"] == [[2, 6, 2, 8]]
    assert cls["members"][0]["name_ranges"] == [[3, 8, 3, 10]]
