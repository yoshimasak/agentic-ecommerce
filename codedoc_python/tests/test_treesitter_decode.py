"""decode_source (PEP 263 order, cp932 fallback) and CPython line/UTF-16 positions."""

import pytest

from graph_generator.treesitter_parser import _Source, decode_source


@pytest.mark.parametrize("raw, expected", [
    (b"x = 1\n", "x = 1\n"),
    ("s = '患者'\n".encode("utf-8"), "s = '患者'\n"),
    (b"\xef\xbb\xbfx = 1\n", "x = 1\n"),
    (b"\xef\xbb\xbf# coding: latin-1\ns = '\xc3\xa9'\n", "# coding: latin-1\ns = 'é'\n"),
    ("# -*- coding: cp932 -*-\ns = '患者'\n".encode("cp932"), "# -*- coding: cp932 -*-\ns = '患者'\n"),
    ("#!/usr/bin/env python\n# vim: set fileencoding=shift_jis :\ns = '患者'\n".encode("shift_jis"),
     "#!/usr/bin/env python\n# vim: set fileencoding=shift_jis :\ns = '患者'\n"),
    ("# coding: latin-1\ns = 'é'\n".encode("latin-1"), "# coding: latin-1\ns = 'é'\n"),
    ("x = 1\n# coding: latin-1\ns = 'é'\n".encode("latin-1"), "x = 1\n# coding: latin-1\ns = '�'\n"),
    (b"# coding: no-such-codec\nx = 1\n", "# coding: no-such-codec\nx = 1\n"),
    (b"# coding: base64\nx = 1\n", "# coding: base64\nx = 1\n"),
    ("# coding: ascii\ns = '患者'\n".encode("utf-8"), "# coding: ascii\ns = '患者'\n"),
    (b"# coding: utf-8-sig\nx = 1\n", "# coding: utf-8-sig\nx = 1\n"),
    ("s = '患者の会計'\n".encode("cp932"), "s = '患者の会計'\n"),
    (b"\xff\xfe\xfa", "���"),
])
def test_decode_source(raw, expected):
    assert decode_source(raw) == expected


def _position(text: str, name: str) -> tuple[int, int]:
    src = _Source(text)
    stack = [src.tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "identifier" and src.text_of(node) == name:
            return src.pos(node)
        stack.extend(node.children)
    raise AssertionError(f"{name} not found")


@pytest.mark.parametrize("text, name, expected", [
    ("def a():\r\n    return target()\r\n", "target", (2, 11)),
    ("def a():\r    return target()\r", "target", (2, 11)),
    ("x = 1\r\ny = 2\rz = target\n", "target", (3, 4)),
    ("def a():\n    pass\n\x0c\ndef c():\n    return target()\n", "target", (5, 11)),
    ("\x0cdef target():\n    return 1\n", "target", (1, 5)),
    ("def a():\n\x0c    return target()\n", "target", (2, 12)),
    ("s = '患者'; r = target()\n", "target", (1, 14)),
    ("s = '🏥患'; r = target()\n", "target", (1, 15)),
    ("r = 計算() + obj.処理()\n", "処理", (1, 15)),
    (decode_source(b"\xef\xbb\xbfdef target(): pass\n"), "target", (1, 4)),
    (decode_source("s = '患者'\r\nr = 計算()\r\n".encode("cp932")), "計算", (2, 4)),
])
def test_positions_follow_cpython_lines_and_utf16_columns(text, name, expected):
    assert _position(text, name) == expected


def test_line_count_ignores_form_feed_and_counts_lone_cr():
    assert _Source("a = 1\x0cb = 2\n").line_count() == 1
    assert _Source("a = 1\rb = 2\rc = 3").line_count() == 3
    assert _Source("").line_count() == 1
