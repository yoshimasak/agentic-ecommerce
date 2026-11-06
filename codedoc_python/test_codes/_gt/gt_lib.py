"""Helpers shared by check_ground_truth.py and trace_oracle.py (stdlib only).

generate_manifest.py deliberately does not import this module, so the
checker re-derives lines, columns and qualified names independently.

Site-token conventions (the position pyright `definition` is asked at, as
the extractor of sub-plan 02 emits it; columns are 0-based UTF-16):
  call            last name of the callee: `f` in f(x), `m` in a.b.m(x), `H`
                  in H[k](x); a call whose callee is itself a call has no
                  site of its own (the inner call carries it)
  decorator       last name of the decorator expression (`lru_cache` in
                  @functools.lru_cache(maxsize=1)); no separate call site
  base            last name of the base expression
  import          last component of the module path (`b` in from a.b import
                  c, `c` in import a.b.c); each imported name for `from .
                  import x`
  operator        the operator token (`+`, `+=`, `==`, `in`, `not` of `not in`)
  subscript       the `[` token
  attribute_get   the attribute name (not when it is a call's callee)
  attribute_set   the attribute name of an assignment target
  with            the `with` keyword for the first item, the comma before
                  each later item
"""
from __future__ import annotations

import ast
import re
import sys

SITE_KINDS = ("call", "decorator", "base", "import", "operator", "subscript", "with",
              "attribute_get", "attribute_set")

_BINOPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.MatMult: "@", ast.Div: "/",
           ast.FloorDiv: "//", ast.Mod: "%", ast.Pow: "**", ast.LShift: "<<",
           ast.RShift: ">>", ast.BitOr: "|", ast.BitXor: "^", ast.BitAnd: "&"}
_CMPOPS = {ast.Eq: r"==", ast.NotEq: r"!=", ast.Lt: r"<(?!=)", ast.LtE: r"<=", ast.Gt: r">(?!=)",
           ast.GtE: r">=", ast.In: r"\bin\b", ast.NotIn: r"\bnot\s+in\b",
           ast.Is: r"\bis\b", ast.IsNot: r"\bis\s+not\b"}


def split_lines(text: str) -> list[str]:
    """Lines as CPython counts them: \\n, \\r\\n and \\r end a line, \\f does not."""
    return re.split(r"\r\n|\r|\n", text)


def read_source(path: str) -> str:
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def parse_source(source: str, name: str = "<source>") -> ast.Module:
    """ast.parse that stops with a clear message instead of a traceback.

    Fixture code uses Python 3.12 syntax (PEP 695), so an older interpreter
    fails here first.
    """
    try:
        return ast.parse(source)
    except SyntaxError as exc:
        raise SystemExit(f"ERROR: cannot parse {name} with Python {sys.version.split()[0]}: "
                         f"{exc.msg} (line {exc.lineno}). The fixtures need Python 3.12 or newer: run the tool with `uv run --python 3.12 python ...`.") from None


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def utf8_to_utf16(line: str, byte_col: int) -> int:
    return utf16_len(line.encode("utf-8")[:byte_col].decode("utf-8", errors="replace"))


def utf16_to_utf8(line: str, col16: int) -> int:
    count = 0
    for index, char in enumerate(line):
        if count >= col16:
            return len(line[:index].encode("utf-8"))
        count += 2 if ord(char) > 0xFFFF else 1
    return len(line.encode("utf-8"))


def accessor_suffix(node: ast.AST) -> str:
    for dec in getattr(node, "decorator_list", []):
        if isinstance(dec, ast.Name) and dec.id == "property":
            return "{get}"
        if isinstance(dec, ast.Attribute) and dec.attr in ("getter", "setter", "deleter"):
            return {"getter": "{get}", "setter": "{set}", "deleter": "{del}"}[dec.attr]
    return ""


class DefIndex(ast.NodeVisitor):
    """Every def, class and lambda of one file under the spec §4.4 grammar.

    `defs[qualname]` lists (kind, def_line, first_line); first_line is the
    first decorator line, which is CPython's co_firstlineno for decorated
    functions. `by_first_line[(first_line, name)]` maps a code object back to
    its qualified name.
    """

    def __init__(self, source: str, name: str = "<source>") -> None:
        self.stack: list[tuple[str, str]] = []
        self.defs: dict[str, list[tuple[str, int, int]]] = {}
        self.by_first_line: dict[tuple[int, str], str] = {}
        self.visit(parse_source(source, name))

    def _prefix(self) -> str:
        if not self.stack:
            return ""
        kind, qual = self.stack[-1]
        return qual + (".<locals>." if kind == "function" else ".")

    def _add(self, qual: str, kind: str, node: ast.AST, name: str) -> None:
        decorators = getattr(node, "decorator_list", [])
        first = min([d.lineno for d in decorators] + [node.lineno])
        self.defs.setdefault(qual, []).append((kind, node.lineno, first))
        self.by_first_line[(first, name)] = qual

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for child in node.decorator_list + node.bases + [k.value for k in node.keywords]:
            self.visit(child)
        qual = self._prefix() + node.name
        self._add(qual, "class", node, node.name)
        self.stack.append(("class", qual))
        for stmt in node.body:
            self.visit(stmt)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for child in node.decorator_list + node.args.defaults + [d for d in node.args.kw_defaults if d]:
            self.visit(child)
        qual = self._prefix() + node.name
        self._add(qual + accessor_suffix(node), "function", node, node.name)
        self.stack.append(("function", qual))
        for stmt in node.body:
            self.visit(stmt)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for child in node.args.defaults + [d for d in node.args.kw_defaults if d]:
            self.visit(child)
        qual = self._prefix() + f"<lambda@{node.lineno}>"
        self._add(qual, "lambda", node, "<lambda>")
        self.stack.append(("function", qual))
        self.visit(node.body)
        self.stack.pop()


def _span(node: ast.AST) -> tuple[int, int, int, int]:
    return (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset)


class SiteLocator:
    """Finds the AST node of a site from (kind, 1-based line, UTF-16 col)."""

    def __init__(self, source: str, name: str = "<source>") -> None:
        self.lines = split_lines(source)
        self.raw = [line.encode("utf-8") for line in self.lines]
        self.tree = parse_source(source, name)
        self.parents: dict[int, ast.AST] = {}
        for parent in ast.walk(self.tree):
            for child in ast.iter_child_nodes(parent):
                self.parents[id(child)] = parent
        self.sites: dict[tuple[str, int, int], ast.AST] = {}
        self._index()

    def parent(self, node: ast.AST) -> ast.AST | None:
        return self.parents.get(id(node))

    def find(self, kind: str, line: int, col: int) -> ast.AST | None:
        return self.sites.get((kind, line, col))

    def _pos16(self, line: int, byte_col: int) -> tuple[int, int]:
        return line, utf8_to_utf16(self.lines[line - 1], byte_col)

    def _put(self, kind: str, line: int, byte_col: int, node: ast.AST) -> None:
        self.sites.setdefault((kind,) + self._pos16(line, byte_col), node)

    def _name_token(self, node: ast.AST) -> tuple[int, int] | None:
        if isinstance(node, ast.Name):
            return node.lineno, node.col_offset
        if isinstance(node, ast.Attribute):
            return node.end_lineno, node.end_col_offset - len(node.attr.encode("utf-8"))
        return None

    def _callee_token(self, fn: ast.AST) -> tuple[int, int] | None:
        if isinstance(fn, (ast.Name, ast.Attribute)):
            return self._name_token(fn)
        if isinstance(fn, ast.Subscript):
            return self._name_token(fn.value)
        return None

    def _search(self, start: tuple[int, int], end: tuple[int, int], pattern: str) -> tuple[int, int] | None:
        """First regex match between two (line, byte col) points, as (line, byte col)."""
        line, col = start
        while line <= end[0]:
            text = self.raw[line - 1]
            stop = end[1] if line == end[0] else len(text)
            segment = text[col:stop].decode("utf-8", errors="replace")
            match = re.search(pattern, segment)
            if match:
                return line, col + len(segment[: match.start()].encode("utf-8"))
            line, col = line + 1, 0
        return None

    def _index(self) -> None:
        decorator_ids = set()
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for dec in node.decorator_list:
                    decorator_ids.add(id(dec))
                    fn = dec.func if isinstance(dec, ast.Call) else dec
                    token = self._callee_token(fn)
                    if token:
                        self._put("decorator", token[0], token[1], dec)
            if isinstance(node, ast.ClassDef):
                for base in node.bases:
                    target = base.value if isinstance(base, ast.Subscript) else base
                    token = self._name_token(target)
                    if token:
                        self._put("base", token[0], token[1], base)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call) and id(node) not in decorator_ids:
                token = self._callee_token(node.func)
                if token:
                    self._put("call", token[0], token[1], node)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    last = alias.name.rsplit(".", 1)[-1]
                    offset = len(alias.name.encode("utf-8")) - len(last.encode("utf-8"))
                    self._put("import", alias.lineno, alias.col_offset + offset, node)
            elif isinstance(node, ast.ImportFrom):
                self._index_import_from(node)
            elif isinstance(node, ast.BinOp):
                hit = self._search((node.left.end_lineno, node.left.end_col_offset),
                                   (node.right.lineno, node.right.col_offset),
                                   re.escape(_BINOPS[type(node.op)]))
                if hit:
                    self._put("operator", hit[0], hit[1], node)
            elif isinstance(node, ast.AugAssign):
                hit = self._search((node.target.end_lineno, node.target.end_col_offset),
                                   (node.value.lineno, node.value.col_offset),
                                   re.escape(_BINOPS[type(node.op)] + "="))
                if hit:
                    self._put("operator", hit[0], hit[1], node)
            elif isinstance(node, ast.Compare):
                left = node.left
                for op, right in zip(node.ops, node.comparators):
                    hit = self._search((left.end_lineno, left.end_col_offset),
                                       (right.lineno, right.col_offset), _CMPOPS[type(op)])
                    if hit:
                        self._put("operator", hit[0], hit[1], node)
                    left = right
            elif isinstance(node, ast.Subscript):
                hit = self._search((node.value.end_lineno, node.value.end_col_offset),
                                   (node.end_lineno, node.end_col_offset), r"\[")
                if hit:
                    self._put("subscript", hit[0], hit[1], node)
            elif isinstance(node, ast.Attribute):
                parent = self.parent(node)
                if isinstance(parent, ast.Call) and parent.func is node:
                    continue
                if id(node) in decorator_ids:
                    continue
                kind = "attribute_set" if isinstance(node.ctx, ast.Store) else "attribute_get"
                if isinstance(node.ctx, ast.Del):
                    continue
                self._put(kind, node.end_lineno, node.end_col_offset - len(node.attr.encode("utf-8")), node)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                hit = self._search((node.lineno, node.col_offset),
                                   (node.items[0].context_expr.lineno, node.items[0].context_expr.col_offset),
                                   r"\bwith\b")
                if hit:
                    self._put("with", hit[0], hit[1], node.items[0])
                for prev, item in zip(node.items, node.items[1:]):
                    end = prev.optional_vars or prev.context_expr
                    comma = self._search((end.end_lineno, end.end_col_offset),
                                         (item.context_expr.lineno, item.context_expr.col_offset), r",")
                    if comma:
                        self._put("with", comma[0], comma[1], item)

    def _index_import_from(self, node: ast.ImportFrom) -> None:
        text = self.raw[node.lineno - 1][node.col_offset:].decode("utf-8", errors="replace")
        match = re.match(r"from\s+(\.*)\s*([^\W\d][\w.]*)?\s+import\b", text)
        if match and match.group(2):
            module = match.group(2).rstrip(".")
            last = module.rsplit(".", 1)[-1]
            start = match.start(2) + len(module) - len(last)
            self._put("import", node.lineno, node.col_offset + len(text[:start].encode("utf-8")), node)
            return
        for alias in node.names:
            self._put("import", alias.lineno, alias.col_offset, node)

    def span(self, node: ast.AST) -> tuple[int, int, int, int]:
        """(line, byte col, end line, end byte col) of the node CPython positions use."""
        if isinstance(node, ast.withitem):
            return _span(node.context_expr)
        return _span(node)
