"""Pattern check for the GQL examples in the agent instruction and the docs.

This is not a GQL parser. It catches the mistakes that make a cookbook query
fail on Spanner or quietly match nothing: a missing GRAPH, MATCH or RETURN,
unbalanced brackets, an unknown node or edge label, a property that the
label's table does not have, an edge drawn against its declared direction, a
property read from a quantified (group) edge variable, a bare graph element
in RETURN, two RETURN columns with one name, `HAVING`, a reserved word used
as a variable or alias, and `embedding` in RETURN. Spanner Graph rejects all
of these except the last, which returns a vector nobody can read.

`node_spec` and `edge_spec` have the shapes of `setup_spanner_graph.NODE_SPEC`
and `EDGE_SPEC`: `{table: (pk, [(column, type), ...])}` and
`{table: (pk, [(column, type), ...], (src_col, src_table), (dst_col, dst_table))}`.
"""
from __future__ import annotations

import re

_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_COMMENT = re.compile(r"^\s*--.*$", re.MULTILINE)
_SQL_START = re.compile(r"\s*(SELECT|WITH|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\b", re.IGNORECASE)
_KEYWORD = re.compile(
    r"\b(OPTIONAL MATCH|MATCH|WHERE|RETURN|NEXT|ORDER BY|GROUP BY|LIMIT|OFFSET|FILTER)\b")
_TOKEN = re.compile(
    r"\s*(?:"
    r"(?P<node>\(\s*(?P<nvar>\w*)\s*(?::\s*(?P<nlabel>\w+))?\s*"
    r"(?:\{(?P<nprops>[^{}]*)\})?\s*\))"
    r"|(?P<edge>(?P<left><-|-)\[\s*(?P<evar>\w*)\s*(?::\s*(?P<elabel>\w+))?\s*"
    r"(?:\{(?P<eprops>[^{}]*)\})?\s*\](?P<right>->|-)\s*"
    r"(?P<quant>\{\s*\d*\s*,?\s*\d*\s*\})?)"
    r"|(?P<comma>,)"
    r")")
_PROPREF = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b")
_ALIAS = re.compile(r"\s+AS\s+\w+\s*$", re.IGNORECASE)
_RETURN = re.compile(r"\bRETURN\b(.*?)(?=\b(?:GROUP BY|ORDER BY|LIMIT|OFFSET|NEXT)\b|\Z)",
                     re.DOTALL)
_NAMED = re.compile(r"^(?:.*\s)?AS\s+(\w+)$|^(?:\w+\.)?(\w+)$", re.IGNORECASE | re.DOTALL)
# Words that cannot name a variable or a column: GoogleSQL's reserved keywords (Spanner,
# "Lexical structure and syntax", checked 2026-10-30) plus the GQL clause words.
RESERVED = frozenset({
    "all", "and", "any", "array", "as", "asc", "assert_rows_modified", "at", "between", "by",
    "case", "cast", "collate", "contains", "create", "cross", "cube", "current", "default",
    "define", "desc", "distinct", "else", "end", "enum", "escape", "except", "exclude",
    "exists", "extract", "false", "fetch", "following", "for", "from", "full", "graph_table",
    "group", "grouping", "groups", "hash", "having", "if", "ignore", "in", "inner",
    "intersect", "interval", "into", "is", "join", "lateral", "left", "like", "limit",
    "lookup", "merge", "natural", "new", "no", "not", "null", "nulls", "of", "on", "or",
    "order", "outer", "over", "partition", "preceding", "proto", "range", "recursive",
    "respect", "right", "rollup", "rows", "select", "set", "some", "struct", "tablesample",
    "then", "to", "treat", "true", "unbounded", "union", "unnest", "using", "when", "where",
    "window", "with", "within",
    "filter", "graph", "match", "next", "offset", "return", "table"})


def _strip(text: str) -> str:
    return _STRING.sub("''", _COMMENT.sub("", text))


def _balanced(text: str) -> bool:
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    for ch in text:
        if ch in "([{":
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack.pop() != pairs[ch]:
                return False
    return not stack


def _columns(label: str, node_spec: dict, edge_spec: dict) -> set[str]:
    spec = node_spec.get(label) or edge_spec.get(label)
    return {c for c, _t in spec[1]} if spec else set()


def _match_regions(stmt: str) -> list[str]:
    """Text of every MATCH clause, up to the next clause keyword."""
    marks = list(_KEYWORD.finditer(stmt))
    return [stmt[m.end():marks[i + 1].start() if i + 1 < len(marks) else len(stmt)]
            for i, m in enumerate(marks) if m.group(1).endswith("MATCH")]


def _split_top(text: str) -> list[str]:
    """`text` split on the commas outside brackets."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    return parts + [text[start:]]


def _return_problems(stmt: str) -> list[str]:
    """Duplicate column names, reserved aliases and `embedding` in each RETURN."""
    errors = []
    for clause in _RETURN.findall(stmt):
        names: list[str] = []
        for item in _split_top(re.sub(r"^\s*DISTINCT\b", "", clause)):
            item = item.strip()
            if re.search(r"\.embedding\b", item):
                errors.append(f"RETURN {item}: never return embedding")
            m = _NAMED.match(item)
            name = (m.group(1) or m.group(2)) if m else None
            if name:
                if name.lower() in RESERVED:
                    errors.append(f"RETURN name {name} is a reserved word; choose another alias")
                if name in names:
                    errors.append(f"RETURN names {name} twice; give one an alias")
                names.append(name)
    return errors


def _keys(props: str | None) -> list[str]:
    return [p.split(":", 1)[0].strip() for p in (props or "").split(",") if ":" in p]


class _Scope:
    def __init__(self, node_spec: dict, edge_spec: dict) -> None:
        self.node_spec, self.edge_spec = node_spec, edge_spec
        self.labels: dict[str, str | None] = {}     # variable -> label (None = unknown)
        self.groups: set[str] = set()                # quantified edge variables
        self.errors: list[str] = []

    def bind(self, var: str, label: str | None) -> str | None:
        if not var:
            return label
        old = self.labels.get(var)
        if label and old and old != label:
            self.errors.append(f"variable {var} bound to {old} and {label}")
        self.labels[var] = old or label
        return self.labels[var]


def _scan_region(region: str, scope: _Scope) -> None:
    pos, path = 0, []
    region = region.rstrip()
    while pos < len(region):
        tok = _TOKEN.match(region, pos)
        if not tok or tok.end() == pos:
            scope.errors.append(f"unrecognized pattern text: {region[pos:pos + 30]!r}")
            return
        pos = tok.end()
        if tok.group("comma"):
            path = []
            continue
        is_node = bool(tok.group("node"))
        var = tok.group("nvar" if is_node else "evar")
        label = tok.group("nlabel" if is_node else "elabel")
        known = scope.node_spec if is_node else scope.edge_spec
        if label and label not in known:
            scope.errors.append(f"unknown {'node' if is_node else 'edge'} label {label}")
            label = None
        label = scope.bind(var, label)
        if not is_node and tok.group("quant") and var:
            scope.groups.add(var)
        for key in _keys(tok.group("nprops" if is_node else "eprops")):
            if label and key not in _columns(label, scope.node_spec, scope.edge_spec):
                scope.errors.append(f"{label} has no column {key}")
        path.append(["node" if is_node else "edge", var, label,
                     tok.group("left"), tok.group("right")])
    for i in range(1, len(path) - 1):
        kind, _var, label, left, right = path[i]
        prev, nxt = path[i - 1], path[i + 1]
        if kind != "edge" or not label or prev[0] != "node" or nxt[0] != "node":
            continue
        if left == "-" and right == "-":
            continue
        src_node, dst_node = (prev, nxt) if right == "->" else (nxt, prev)
        want_src = scope.edge_spec[label][2][1]
        want_dst = scope.edge_spec[label][3][1]
        for node, want in ((src_node, want_src), (dst_node, want_dst)):
            if node[2] is None:
                node[2] = scope.bind(node[1], want)
            elif node[2] != want:
                scope.errors.append(f"{label} goes {want_src} -> {want_dst}, "
                                    f"not {src_node[2]} -> {dst_node[2]}")
                break


def _lint_statement(stmt: str, node_spec: dict, edge_spec: dict) -> list[str]:
    errors: list[str] = []
    if not re.match(r"\s*GRAPH\s+\w+\s", stmt + " "):
        errors.append("does not start with GRAPH <name>")
    if not re.search(r"\bMATCH\b", stmt):
        errors.append("no MATCH")
    last_return = stmt.rfind("RETURN")
    if last_return < 0 or last_return < stmt.rfind("MATCH"):
        errors.append("no RETURN after the last MATCH")
    if not _balanced(stmt):
        return errors + ["unbalanced brackets"]
    scope = _Scope(node_spec, edge_spec)
    for region in _match_regions(stmt):
        _scan_region(region, scope)
    errors += scope.errors
    errors += [f"variable {var} is a reserved word" for var in scope.labels
               if var.lower() in RESERVED]
    if re.search(r"\bHAVING\b", stmt, re.IGNORECASE):
        errors.append("HAVING is not GQL; use NEXT then FILTER, or GRAPH_TABLE in SQL")
    errors += _return_problems(stmt)
    for var, prop in _PROPREF.findall(stmt):
        if var not in scope.labels:
            errors.append(f"unknown variable {var} in {var}.{prop}")
        elif var in scope.groups:
            errors.append(f"{var} is a quantified edge variable; {var}.{prop} is not a value")
        elif scope.labels[var] and prop not in _columns(scope.labels[var], node_spec, edge_spec):
            errors.append(f"{scope.labels[var]} has no column {prop}")
    if last_return >= 0:
        tail = re.split(r"\b(?:GROUP BY|ORDER BY|LIMIT|OFFSET)\b", stmt[last_return + 6:])[0]
        for item in re.sub(r"^\s*DISTINCT\b", "", tail).split(","):
            item = _ALIAS.sub("", item).strip()
            if item in scope.labels:
                errors.append(f"RETURN {item} returns a graph element; return its properties")
    return errors


def gql_blocks(markdown: str) -> list[str]:
    """The fenced blocks of a Markdown text that hold a GQL statement: untagged, `sql` or
    `gql` blocks with a line starting with GRAPH. A fence line opens a block and the next
    fence line closes it, whatever its tag."""
    blocks, tag, lines = [], None, []
    for line in markdown.splitlines():
        if line.startswith("```"):
            if tag is None:
                tag, lines = line[3:].strip(), []
                continue
            body = "\n".join(lines) + "\n"
            if tag in ("", "sql", "gql") and re.search(r"^\s*GRAPH\s", body, re.MULTILINE):
                blocks.append(body)
            tag = None
        elif tag is not None:
            lines.append(line)
    return blocks


def lint_gql(text: str, node_spec: dict, edge_spec: dict) -> list[str]:
    """Errors for every GQL statement in `text`; statements are split on ';'.

    Plain SQL statements (SELECT, WITH, DDL, DML) are skipped.
    """
    errors: list[str] = []
    for n, stmt in enumerate(s for s in _strip(text).split(";") if s.strip()):
        if _SQL_START.match(stmt):
            continue
        errors += [f"statement {n + 1}: {e}" for e in _lint_statement(stmt, node_spec, edge_spec)]
    return errors
