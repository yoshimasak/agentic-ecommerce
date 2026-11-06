"""Binding index, condition evaluator and gates G1-G9 (spec §5.7, §5.8).

Gates run after the rules. They only turn answers into safer statuses: a
gate never adds an edge the record did not already carry.

Pre-gate record shapes (built by resolution.py, the rules and the import
table):

- one in-repo node: status "resolved", target set;
- several distinct in-repo nodes: "resolved", target = first, candidates =
  all of them, reason None (G1);
- in-repo and external answers mixed: "resolved" with target and external
  (G2);
- a variable, parameter or attribute and no rule fired: "resolved" with a
  target of kind "value", built from the DeclHit fields because
  DeclIndex.target() refuses value hits (G7);
- an in-repo location that no node contains: "resolved", target None (G8);
- an empty pyright answer labelled by the import table: via "none", status
  "external" or reason "no-answer" (G9);
- any site with C2 `error_region` (G9, spec amendment A4).

Records already in their safe form (ambiguous, dynamic, unresolved) pass
G1, G2, G7 and G8 unchanged.
"""
from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, replace
from functools import partial
from typing import Callable

from .py_classify import DeclHit, DeclIndex
from .py_model import Layout, SiteRecord, Target, fq, via_rule
from .py_semantics import TRANSPARENT_DECORATORS

# ---------------------------------------------------------------------------
# decide_condition
# ---------------------------------------------------------------------------

_PLATFORM_VALUES = {"linux": ("linux", "posix"), "windows": ("win32", "nt"),
                    "darwin": ("darwin", "posix")}
_FLIP = {ast.Lt: ast.Gt, ast.Gt: ast.Lt, ast.LtE: ast.GtE, ast.GtE: ast.LtE,
         ast.Eq: ast.Eq, ast.NotEq: ast.NotEq}


def decide_condition(text: str, *, version: str, version_known: bool,
                     platform: str) -> bool | None:
    """Truth value of an `if` test at runtime, or None when it is not decidable.

    Decidable forms (spec §5.7): `TYPE_CHECKING` (False at runtime), a
    `sys.platform` comparison or `startswith`, an `os.name` comparison, and a
    `sys.version_info` comparison (bare, `[0]`, `[:2]`, `[:3]`) when the
    version is known. Every other form, and chained comparisons, give None.
    """
    try:
        node = ast.parse((text or "").strip(), mode="eval").body
    except SyntaxError:
        return None
    if _is_type_checking(node):
        return False
    if isinstance(node, ast.Call):
        return _decide_startswith(node, platform)
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left, op, right = node.left, node.ops[0], node.comparators[0]
        result = _decide_compare(left, op, right, version, version_known, platform)
        if result is None and type(op) in _FLIP:
            result = _decide_compare(right, _FLIP[type(op)](), left, version,
                                     version_known, platform)
        return result
    return None


def _is_type_checking(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "TYPE_CHECKING"
    return (isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING"
            and isinstance(node.value, ast.Name))


def _is_attr(node: ast.AST, owner: str, attr: str) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == attr
            and isinstance(node.value, ast.Name) and node.value.id == owner)


def _platform_values(platform: str) -> tuple[str, str] | None:
    return _PLATFORM_VALUES.get((platform or "").lower())


def _str_values(node: ast.AST) -> list[str] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        vals = [e.value for e in node.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return vals if len(vals) == len(node.elts) else None
    return None


def _decide_startswith(node: ast.Call, platform: str) -> bool | None:
    func = node.func
    if not (isinstance(func, ast.Attribute) and func.attr == "startswith"
            and _is_attr(func.value, "sys", "platform")):
        return None
    values = _platform_values(platform)
    if values is None or len(node.args) != 1 or node.keywords:
        return None
    prefixes = _str_values(node.args[0])
    if prefixes is None:
        return None
    return values[0].startswith(tuple(prefixes))


def _decide_compare(left, op, right, version, version_known, platform):
    if _is_attr(left, "sys", "platform") or _is_attr(left, "os", "name"):
        values = _platform_values(platform)
        if values is None:
            return None
        actual = values[0] if _is_attr(left, "sys", "platform") else values[1]
        if isinstance(op, (ast.Eq, ast.NotEq)):
            vals = _str_values(right)
            if vals is None or len(vals) != 1 or not isinstance(right, ast.Constant):
                return None
            return (actual == vals[0]) == isinstance(op, ast.Eq)
        if isinstance(op, (ast.In, ast.NotIn)) and not isinstance(right, ast.Constant):
            vals = _str_values(right)
            if vals is None:
                return None
            return (actual in vals) == isinstance(op, ast.In)
        return None
    subject = _version_subject(left)
    if subject is None:
        return None
    if not version_known:
        return None
    known = _version_tuple(version)
    if not known:
        return None
    form, n = subject
    if form == "index":
        if not (isinstance(right, ast.Constant) and type(right.value) is int):
            return None
        return _apply(op, (known[0] > right.value) - (known[0] < right.value))
    other = _int_tuple(right)
    if other is None:
        return None
    total = 5 if form == "full" else n
    cmp = _cmp_partial(known[:total], total, other)
    return None if cmp is None else _apply(op, cmp)


def _version_subject(node: ast.AST) -> tuple[str, int] | None:
    if _is_attr(node, "sys", "version_info"):
        return ("full", 5)
    if not (isinstance(node, ast.Subscript) and _is_attr(node.value, "sys", "version_info")):
        return None
    sl = node.slice
    if isinstance(sl, ast.Constant) and sl.value == 0:
        return ("index", 0)
    if (isinstance(sl, ast.Slice) and sl.lower is None and sl.step is None
            and isinstance(sl.upper, ast.Constant) and sl.upper.value in (2, 3)):
        return ("slice", sl.upper.value)
    return None


def _version_tuple(version: str) -> tuple[int, ...]:
    parts = []
    for p in (version or "").split("."):
        if not p.isdigit():
            break
        parts.append(int(p))
    return tuple(parts)


def _int_tuple(node: ast.AST) -> tuple[int, ...] | None:
    if not isinstance(node, ast.Tuple):
        return None
    vals = [e.value for e in node.elts if isinstance(e, ast.Constant) and type(e.value) is int]
    return tuple(vals) if len(vals) == len(node.elts) else None


def _cmp_partial(known: tuple[int, ...], total: int, other: tuple[int, ...]) -> int | None:
    """Compare a tuple of length `total` whose first len(known) items are known."""
    for i in range(min(total, len(other))):
        if i >= len(known):
            return None
        if known[i] != other[i]:
            return -1 if known[i] < other[i] else 1
    if total == len(other):
        return 0
    return -1 if total < len(other) else 1


def _apply(op: ast.cmpop, cmp: int) -> bool | None:
    if isinstance(op, ast.Eq):
        return cmp == 0
    if isinstance(op, ast.NotEq):
        return cmp != 0
    if isinstance(op, ast.Lt):
        return cmp < 0
    if isinstance(op, ast.LtE):
        return cmp <= 0
    if isinstance(op, ast.Gt):
        return cmp > 0
    if isinstance(op, ast.GtE):
        return cmp >= 0
    return None

# ---------------------------------------------------------------------------
# Shared helpers (also used by py_rules and py_importtable)
# ---------------------------------------------------------------------------

_DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_IF_ARM = re.compile(r"^(if@\d+):(\d+|else)$")
_MAX_DEPTH = 25
_GRAPH_KINDS = ("method", "class", "module")


def record_site(file_record: dict, member: dict, site: dict) -> dict:
    """SiteRecord.site for a C2 site: caller plus kind, name, line, col.

    The caller is `module.qualname`, or the bare qualname in a file without a
    module name (C1).
    """
    module, qual = file_record.get("module") or "", member.get("qualname") or ""
    return {"caller": f"{module}.{qual}" if module else qual,
            "kind": site.get("kind"), "name": site.get("name"),
            "line": site.get("line"), "col": site.get("col")}


def _static_prefix(text: str) -> str:
    """The dotted name before the first call or subscript: `a.B().m` -> `a.B`."""
    head = re.split(r"[(\[]", text or "", maxsplit=1)[0].strip()
    return head if _DOTTED.fullmatch(head) else ""


def _binding_scope(decls: DeclIndex, relpath: str, member: dict | None,
                  name: str) -> dict | None:
    """The member whose scope binds `name` for code running in `member`.

    Walks the enclosing function scopes (class bodies are skipped, as in
    Python) and ends at the `<module>` member when the module binds the name.
    Returns None when nothing in the file binds it (a builtin or a typo).
    """
    m = member
    while m is not None and m.get("member_kind") != "module_body":
        if name in (m.get("local_names") or []):
            return m
        qual = m.get("qualname") or ""
        m = (decls.member(relpath, qual.rsplit(".<locals>.", 1)[0])
             if ".<locals>." in qual else None)
    rec = decls.file(relpath) or {}
    if name in (rec.get("bindings") or {}):
        return decls.member(relpath, "<module>")
    return None


def _caller_member(decls: DeclIndex, relpath: str, record: SiteRecord) -> dict | None:
    """The member a record's site belongs to, from its caller fq name."""
    rec = decls.file(relpath) or {}
    module = rec.get("module") or ""
    caller = (record.site or {}).get("caller") or ""
    qual = caller[len(module) + 1:] if module and caller.startswith(module + ".") else caller
    return decls.member(relpath, qual)


def _member_target(decls: DeclIndex, relpath: str, qualname: str) -> Target | None:
    rec = decls.file(relpath)
    node = decls.member(relpath, qualname)
    if rec is None or node is None:
        return None
    return decls.target(DeclHit(kind="method", relpath=relpath, module=rec.get("module") or "",
                                qualname=qualname, line=node["start_line"],
                                unit=rec.get("unit") or ""))


def _class_target(decls: DeclIndex, relpath: str, qualname: str) -> Target | None:
    rec = decls.file(relpath)
    node = decls.cls(relpath, qualname)
    if rec is None or node is None:
        return None
    return decls.target(DeclHit(kind="class", relpath=relpath, module=rec.get("module") or "",
                                qualname=qualname, line=node["start_line"],
                                unit=rec.get("unit") or ""))


def _in_graph(t: Target | None) -> bool:
    return t is not None and t.kind in _GRAPH_KINDS and bool(t.relpath)


def _node_key(t: Target) -> tuple:
    if _in_graph(t):
        return ("node", t.repo, t.relpath, t.qualname)
    return ("pseudo", t.kind, t.module, t.qualname)


def _dedupe(targets: list[Target]) -> list[Target]:
    seen, out = set(), []
    for t in targets:
        k = _node_key(t)
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


def _pseudo(kind: str, module: str, name: str) -> Target:
    """A non-graph alternative: kind "external", "unknown" or "unbound"."""
    return Target(unit="", module=module or "", qualname=name or "", relpath="", line=0, kind=kind)


def _is_conditional(b: dict) -> bool:
    return (b.get("_src") == "unknown-star" or b.get("block_id") is not None
            or b.get("condition") is not None)


def _eval_condition(text: str, decide) -> bool | None:
    """Three-valued truth of an if-chain condition built from decidable tests.

    `and` and `not` combine decide_condition's answers (02 writes elif and
    else conditions as `not (c0) and ... and (ck)`); any other form is None.
    """
    v = decide(text)
    if v is not None:
        return v
    try:
        node = ast.parse((text or "").strip(), mode="eval").body
    except SyntaxError:
        return None
    return _eval_node(node, decide)


def _eval_node(node: ast.AST, decide) -> bool | None:
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
        values = [_eval_node(v, decide) for v in node.values]
        if False in values:
            return False
        return True if all(v is True for v in values) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        v = _eval_node(node.operand, decide)
        return None if v is None else not v
    return decide(ast.unparse(node))


def _earlier_arms(else_condition: str | None) -> int | None:
    """Number of arms before an else arm whose condition is `not (c0) and not (c1) ...`."""
    if not else_condition:
        return None
    try:
        node = ast.parse(else_condition.strip(), mode="eval").body
    except SyntaxError:
        return None
    parts = node.values if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And) else [node]
    if all(isinstance(p, ast.UnaryOp) and isinstance(p.op, ast.Not) for p in parts):
        return len(parts)
    return None


def _binding_import(b: dict) -> tuple[str | None, str | None]:
    """(absolute module, imported name or None for `import M`) of an import binding.

    C2 writes `module` for `import M` and `from_module` + `imported` for
    `from M import N`; `from_module` is null for a relative import that
    could not be resolved.
    """
    if b.get("module"):
        return b["module"], None
    return b.get("from_module") or None, b.get("imported")


def _binding_entry(rec: dict, b: dict, name: str) -> dict | None:
    """The module-level imports[] entry that made import binding `b` of `name`.

    A binding sits on its own name token, which in a multi-line import is a
    later line than the statement's, so both lines count.
    """
    for imp in rec.get("imports") or []:
        if imp.get("context") == "function":
            continue
        for n in imp.get("names") or []:
            written = n.get("name") or ""
            bound = n.get("alias") or (written.split(".")[0] if imp.get("kind") == "import"
                                       else written)
            if bound == name and b.get("line") in (imp.get("line"), n.get("line")):
                return imp
    return None


def _table_callee(site: dict) -> tuple[str, str | None] | None:
    """(table name, literal key) of `NAME[key](...)`.

    C2 anchors such a call on the container's last name with
    callee_shape "subscript" and key_literal.
    """
    if site.get("callee_shape") != "subscript":
        return None
    return (_static_prefix(site.get("dotted") or "") or site.get("name") or "",
            site.get("key_literal"))


def _class_body_binds(decls: DeclIndex, relpath: str, site: dict, name: str) -> bool:
    """True when the site runs in a class body that binds `name` (C2 class_body)."""
    qual = site.get("class_body")
    if not qual:
        return False
    cls = decls.cls(relpath, qual)
    if cls is None:
        return True
    return name in (cls.get("defines") or []) or name in (cls.get("assigned") or [])


# ---------------------------------------------------------------------------
# BindingIndex
# ---------------------------------------------------------------------------


class BindingIndex:
    """Module-level bindings of the repo and its peers (spec §5.7 G3).

    Keys are (peer repo or None, relpath). It follows alias chains through
    `from M import N`, `import M` + `M.N`, star imports and `__init__`
    re-exports, and holds the alternatives index of check (b).
    """

    def __init__(self, entities: dict[str, dict], decls: DeclIndex,
                 peer_entities: dict[tuple[str, str], dict] | None = None) -> None:
        self._decls = decls
        self._files: dict[tuple, dict] = {(None, rp): rec for rp, rec in entities.items()}
        for (repo, rp), rec in (peer_entities or {}).items():
            self._files[(repo, rp)] = rec
        self._by_module: dict[str, list[tuple]] = {}
        for key, rec in self._files.items():
            if rec.get("module"):
                self._by_module.setdefault(rec["module"], []).append(key)
        self._arms: dict[tuple, dict] = {}
        self._marks: dict[tuple, list] | None = None
        self._tops: dict[tuple, frozenset[str]] = {}

    def _find_module(self, module: str, from_key: tuple) -> tuple | None:
        keys = self._by_module.get(module) or []
        if len(keys) <= 1:
            return keys[0] if keys else None
        same_repo = [k for k in keys if k[0] == from_key[0]]
        if len(same_repo) == 1:
            return same_repo[0]
        unit = (self._files.get(from_key) or {}).get("unit")
        same_unit = [k for k in same_repo if self._files[k].get("unit") == unit]
        return same_unit[0] if len(same_unit) == 1 else None

    def _module_relpath(self, module: str, from_relpath: str, same_unit: bool = False) -> str | None:
        """Repo file of a dotted module as seen from `from_relpath` (same unit first).

        With `same_unit`, only a file of the importing file's unit counts.
        """
        key = self._find_module(module, (None, from_relpath))
        if key is None or key[0] is not None:
            return None
        if same_unit and (self._files[key].get("unit")
                          != (self._files.get((None, from_relpath)) or {}).get("unit")):
            return None
        return key[1]

    def _is_package(self, key: tuple) -> bool:
        return os.path.basename(key[1]) == "__init__.py"

    def _submodule(self, key: tuple, name: str) -> tuple | None:
        module = self._files[key].get("module")
        if not module or not self._is_package(key):
            return None
        return self._find_module(f"{module}.{name}", key)

    def _exports(self, key: tuple, name: str, seen: frozenset = frozenset()) -> bool | None:
        """Whether `from <module> import *` binds `name`: True, False, or None (unknown).

        Unknown when `exports_exact` is false, or when the module has no
        `__all__` and star-imports a module whose exports are unknown: its
        public names then include whatever that import brings in.
        """
        if key in seen:
            return False
        rec = self._files[key]
        exports = rec.get("exports")
        if exports is None or rec.get("exports_exact") is False:
            return None
        if name in exports:
            return True
        allb = rec.get("bindings") or {}
        if "__all__" in allb or name.startswith("_"):
            return False
        found = False
        for star in allb.get("*") or []:
            module = star.get("from_module")
            skey = self._find_module(module, key) if module else None
            sub = self._exports(skey, name, seen | {key}) if skey is not None else None
            if sub is None:
                return None
            found = found or sub
        return found

    def _effective(self, key: tuple, name: str) -> list[dict]:
        """Every binding of `name` in a module, star imports included, in source order."""
        allb = self._files[key].get("bindings") or {}
        out = [dict(b, _src="explicit") for b in allb.get(name) or []]
        for star in allb.get("*") or []:
            module = star.get("from_module")
            skey = self._find_module(module, key) if module else None
            exported = self._exports(skey, name) if skey is not None else None
            if exported is None:
                out.append(dict(star, _src="unknown-star", _module=module))
            elif exported:
                out.append(dict(star, _src="star", _module=module, _key=skey))
        out.sort(key=lambda b: b.get("line") or 0)
        return out

    def _arm_conditions(self, key: tuple) -> dict[str, dict[int, str]]:
        if key not in self._arms:
            rec = self._files[key]
            arms: dict[str, dict[int, str]] = {}
            entries = [b for bs in (rec.get("bindings") or {}).values() for b in bs]
            entries += list(rec.get("imports") or [])
            for e in entries:
                m = _IF_ARM.match(e.get("block_id") or "")
                if m and m.group(2) != "else" and e.get("condition"):
                    arms.setdefault(m.group(1), {})[int(m.group(2))] = e["condition"]
            self._arms[key] = arms
        return self._arms[key]

    def _liveness(self, key: tuple, b: dict, decide) -> bool | None:
        """True: always runs; False: decided dead; None: unknown.

        Arm k of `if@L` needs every earlier arm decided not live and its own
        condition decided True. An `else` arm is decided only from its own
        condition text (02 writes `not (c0) and not (c1)`); without one an arm
        that binds nothing could be missing from the file's records.
        """
        if not _is_conditional(b):
            return True
        if decide is None:
            return None
        m = _IF_ARM.match(b.get("block_id") or "")
        if not m:
            return None
        arms = self._arm_conditions(key).get(m.group(1), {})
        own = b.get("condition")
        if m.group(2) == "else":
            if not own:
                return None
            earlier = range(max(arms) + 1 if arms else 0)
        else:
            earlier = range(int(m.group(2)))
            own = own or arms.get(int(m.group(2)))
        results = [_eval_condition(own, decide) if own else None]
        for j in earlier:
            if j not in arms:
                results.append(None)
                continue
            v = _eval_condition(arms[j], decide)
            results.append(None if v is None else not v)
        if False in results:
            return False
        if b.get("_src") == "unknown-star":
            return None
        return True if all(r is True for r in results) else None

    def _same_block(self, key: tuple, name: str, use_block: str | None,
                    use_line: int | None) -> dict | None:
        """The binding a module-level use in block `use_block` on `use_line` certainly sees.

        That is the last binding of `name` before the use, when it sits in the
        same block and is not a star import with unknown exports; a binding in
        another block or a star import between them cancels it.
        """
        if not use_block or not use_line:
            return None
        before = [b for b in self._effective(key, name) if (b.get("line") or 0) < use_line]
        if (before and before[-1].get("block_id") == use_block
                and before[-1].get("_src") != "unknown-star"):
            return before[-1]
        return None

    def _select(self, key: tuple, name: str, decide, use_block: str | None = None,
                use_line: int | None = None):
        """Bindings that may be in effect at module end, newest last.

        Returns (alternatives, conditional_seen). A trailing "fallthrough"
        pseudo binding means the name may be unbound here. With `use_block`
        and `use_line`, a use inside its binding's own block sees that binding.
        """
        bs = self._effective(key, name)
        if not bs:
            return [], False
        seen = any(_is_conditional(b) for b in bs)
        same = self._same_block(key, name, use_block, use_line)
        if same is not None:
            return [same], seen
        picked = []
        for b in reversed(bs):
            live = self._liveness(key, b, decide)
            if live is False:
                continue
            picked.append(b)
            if live is True:
                break
        else:
            if not picked or not self._covers(bs):
                picked.append({"_src": "fallthrough", "line": 0})
        picked.reverse()
        return picked, seen

    @staticmethod
    def _covers(bs: list[dict]) -> bool:
        """True when one if/elif/else binds the name in every arm, else arm included.

        The arm count comes only from the else binding's own condition (`not
        (c0) and not (c1)` has two earlier arms): an arm that binds nothing
        leaves no record, so the visible arms cannot prove coverage.
        """
        groups: dict[str, dict[str, dict]] = {}
        for b in bs:
            m = _IF_ARM.match(b.get("block_id") or "")
            if m and b.get("_src") == "explicit":
                groups.setdefault(m.group(1), {})[m.group(2)] = b
        for arms in groups.values():
            count = _earlier_arms(arms["else"].get("condition")) if "else" in arms else None
            if count is not None and all(str(j) in arms for j in range(count)):
                return True
        return False

    def _top_target(self, key: tuple, name: str, kind: str, line: int) -> Target:
        repo, relpath = key
        rec = self._files[key]
        tkind = "class" if kind == "class" else "method"
        if repo is None:
            found = (_class_target(self._decls, relpath, name) if tkind == "class"
                     else _member_target(self._decls, relpath, name))
            return found or _pseudo("unknown", rec.get("module") or "", name)
        return Target(unit=rec.get("unit") or "", module=rec.get("module") or "",
                      qualname=name, relpath=relpath, line=line or 1, kind=tkind, repo=repo)

    def _module_target(self, key: tuple) -> Target:
        repo, relpath = key
        rec = self._files[key]
        if repo is None:
            return self._decls.target(DeclHit(kind="module", relpath=relpath,
                                              module=rec.get("module") or "", qualname="",
                                              line=1, unit=rec.get("unit") or ""))
        return Target(unit=rec.get("unit") or "", module=rec.get("module") or "",
                      qualname="", relpath=relpath, line=1, kind="module", repo=repo)

    def _alt_end(self, key: tuple, name: str, b: dict, depth: int) -> Target:
        """Where one alternative binding of `name` leads (pseudo when outside the graph)."""
        src = b.get("_src")
        module = self._files[key].get("module") or ""
        if src == "fallthrough":
            return _pseudo("unbound", module, name)
        if src == "unknown-star":
            return _pseudo("unknown", b.get("_module") or "", name)
        if src == "star":
            return self._name_end(b["_key"], name, depth + 1)
        kind = b.get("kind")
        if kind in ("def", "class"):
            return self._top_target(key, name, kind, b.get("line") or 0)
        if kind == "import":
            mod, attr = _binding_import(b)
            if mod is None:
                return _pseudo("unknown", "", name)
            mkey = self._find_module(mod, key)
            if attr is None:
                return self._module_target(mkey) if mkey else _pseudo("external", mod, "")
            if mkey is None:
                sub = self._find_module(f"{mod}.{attr}", key)
                return self._module_target(sub) if sub else _pseudo("external", mod, attr)
            return self._name_end(mkey, attr, depth + 1)
        return _pseudo("unknown", module, name)

    def _name_end(self, key: tuple, name: str, depth: int) -> Target:
        module = self._files[key].get("module") or ""
        if depth > _MAX_DEPTH:
            return _pseudo("unknown", module, name)
        alts, _ = self._select(key, name, None)
        if not alts:
            sub = self._submodule(key, name)
            return self._module_target(sub) if sub else _pseudo("unknown", module, name)
        if len(alts) != 1:
            return _pseudo("unknown", module, name)
        return self._alt_end(key, name, alts[0], depth)

    def alias_chain(self, relpath: str, name: str) -> list[dict]:
        """The chain of bindings from this module's binding of `name` to its definition.

        `name` may be dotted (`mod.f`, `pkg.sub.Cls`). Each step is
        {"repo", "relpath", "module", "name", "bindings", "conditional",
        "decided", "end", "target", "alternatives", "rest"}: `bindings` are the
        effective bindings of the name in that module (star imports included,
        each with "_src" explicit|star|unknown-star); `getattr` tells whether that
        module defines a module-level `__getattr__`; `conditional` is True when
        two or more distinct alternatives remain; `end` is set on the last step
        (def|class|module|assign|external|unknown|unbound|missing|conditional);
        `target` is the definition (a pseudo Target outside the graph); `rest`
        holds the dotted parts left after a def or class.
        """
        return self._walk((None, relpath), name, None, None, None)

    def _walk(self, key: tuple, dotted: str, decide, use_block: str | None,
              use_line: int | None) -> list[dict]:
        parts = [p for p in (dotted or "").split(".") if p]
        steps: list[dict] = []
        if not parts or key not in self._files:
            return steps
        name, rest = parts[0], parts[1:]
        first = True
        for _ in range(_MAX_DEPTH):
            rec = self._files[key]
            alts, seen = (self._select(key, name, decide, use_block, use_line) if first
                          else self._select(key, name, decide))
            first = False
            step = {"repo": key[0], "relpath": key[1], "module": rec.get("module") or "",
                    "name": name, "bindings": self._effective(key, name),
                    "conditional": False, "decided": False, "end": None,
                    "target": None, "alternatives": [], "rest": [],
                    "getattr": "__getattr__" in (rec.get("bindings") or {})}
            steps.append(step)
            if not alts:
                sub = self._submodule(key, name)
                if sub is None:
                    step["end"] = "missing"
                    return steps
                if not rest:
                    step.update(end="module", target=self._module_target(sub))
                    return steps
                key, name, rest = sub, rest[0], rest[1:]
                continue
            ends = _dedupe([self._alt_end(key, name, b, 0) for b in alts])
            if len(ends) >= 2:
                step.update(conditional=True, end="conditional", alternatives=ends)
                return steps
            if seen:
                undecided, _ = self._select(key, name, None)
                step["decided"] = len(_dedupe([self._alt_end(key, name, b, 0)
                                              for b in undecided])) >= 2
            b = alts[0]
            src, kind = b.get("_src"), b.get("kind")
            if src == "fallthrough":
                step.update(end="unbound", target=ends[0])
                return steps
            if src == "unknown-star":
                step.update(end="unknown", target=ends[0])
                return steps
            if src == "star":
                key = b["_key"]
                continue
            if kind in ("def", "class"):
                step.update(end=kind, target=ends[0], rest=rest)
                return steps
            if kind != "import":
                step.update(end="assign", target=ends[0], rest=rest)
                return steps
            mod, attr = _binding_import(b)
            if mod is None:
                step.update(end="unknown", target=_pseudo("unknown", "", name))
                return steps
            mkey = self._find_module(mod, key)
            if attr is None:
                if mkey is None:
                    step.update(end="external", target=_pseudo("external", mod, ""), rest=rest)
                    return steps
                if not rest:
                    step.update(end="module", target=self._module_target(mkey))
                    return steps
                key, name, rest = mkey, rest[0], rest[1:]
                continue
            if mkey is None:
                sub = self._find_module(f"{mod}.{attr}", key)
                if sub is None:
                    step.update(end="external", target=_pseudo("external", mod, attr), rest=rest)
                    return steps
                if not rest:
                    step.update(end="module", target=self._module_target(sub))
                    return steps
                key, name, rest = sub, rest[0], rest[1:]
                continue
            key, name = mkey, attr
        steps.append({"repo": key[0], "relpath": key[1], "module": "", "name": name,
                      "bindings": [], "conditional": False, "decided": False,
                      "end": "unknown", "target": None, "alternatives": [], "rest": rest,
                      "getattr": False})
        return steps

    def chain_conditional(self, relpath: str, name: str, *, version: str,
                          version_known: bool, platform: str,
                          use_block: str | None, use_line: int | None = None
                          ) -> list[Target] | None:
        """Check (a): conditional bindings along the alias chain of `name`.

        None: no conditional binding on the chain. Two or more Targets: the
        chain forks; each alternative (pseudo Targets of kind external,
        unknown or unbound stand for alternatives outside the graph). Exactly
        one Target: every conditional binding on the way was decided (or is
        the binding the use sees inside its own block, see `_same_block`); it
        is the live definition, which pyright's answer must equal.
        """
        decide = partial(decide_condition, version=version, version_known=version_known,
                         platform=platform)
        steps = self._walk((None, relpath), name, decide, use_block, use_line)
        if not steps:
            return None
        last = steps[-1]
        if last["conditional"]:
            return list(last["alternatives"])
        if any(s["decided"] for s in steps):
            return [last["target"] or _pseudo("unknown", last["module"], last["name"])]
        return None

    def _rebound(self, relpath: str, name: str) -> bool:
        """A function of the module lists `name` in `local_names`.

        With `global name` it rebinds the module-level binding at runtime. C2
        does not say which listings are `global` declarations, so every one
        counts, as in H5.
        """
        rec = self._files.get((None, relpath)) or {}
        return any(m.get("member_kind") != "module_body" and name in (m.get("local_names") or [])
                   for c in rec.get("classes") or [] for m in c.get("members") or [])

    def _strict(self, steps: list[dict], *, getattr_from: int | None) -> bool:
        """True when nothing on the chain is a rebinding (`global` ones included), a
        conditional binding, a peer, a star import that provides or may rebind the
        name, or (from step `getattr_from` on) a module `__getattr__`."""
        if not steps:
            return False
        for i, s in enumerate(steps):
            if s["repo"] is not None or s["conditional"] or s["decided"]:
                return False
            if getattr_from is not None and i >= getattr_from and s["getattr"]:
                return False
            if self._rebound(s["relpath"], s["name"]):
                return False
            bs = s["bindings"]
            if not bs:
                continue
            explicit = [b for b in bs if b.get("_src") == "explicit"]
            if len(explicit) != 1 or _is_conditional(explicit[0]):
                return False
            line = explicit[0].get("line") or 0
            if any(b.get("_src") != "explicit" and (b.get("line") or 0) >= line for b in bs):
                return False
        return True

    def _single_chain_end(self, steps: list[dict], *, getattr_from: int | None) -> Target | None:
        """The in-graph def/class a strict chain (see `_strict`) ends at, else None."""
        if not self._strict(steps, getattr_from=getattr_from):
            return None
        last = steps[-1]
        if last["end"] in ("def", "class") and _in_graph(last["target"]) and not last["rest"]:
            return last["target"]
        return None

    def _mark_index(self) -> dict[tuple, list]:
        if self._marks is None:
            marks: dict[tuple, list] = {}
            for fkey, rec in self._files.items():
                for name in rec.get("bindings") or {}:
                    if name == "*":
                        continue
                    alts, seen = self._select(fkey, name, None)
                    if not seen:
                        continue
                    ends = _dedupe([self._alt_end(fkey, name, b, 0) for b in alts
                                   if b.get("_src") != "fallthrough"])
                    if len(ends) < 2:
                        continue
                    for t in ends:
                        if _in_graph(t) and t.kind in ("method", "class"):
                            marks.setdefault(("node", t.repo, t.relpath, t.qualname), []).append(
                                (fkey, name, t.kind))
            self._marks = marks
        return self._marks

    def alternatives(self, target: Target) -> list[Target] | None:
        """Check (b) without deciding conditions; see `_alternatives`."""
        return self._alternatives(target, None)

    def _alternatives(self, target: Target, decide,
                      skip: frozenset = frozenset()) -> list[Target] | None:
        """Candidates when `target` is, or is a member of, a marked declaration.

        A declaration is marked when it is one alternative of a conditional
        module-level binding anywhere in the repo or its peers, including
        names bound before a star import from a module whose exports are
        unknown. Each marked binding fires unless its live alternative is
        decided and is the target's declaration. Decided conditions drop dead
        alternatives, so a target whose own alternative is dead fires with the
        live ones only, possibly none. `skip` holds (file key, name) bindings
        the site uses from inside their own block. Returns None when nothing
        fires; else the live alternatives (their same-named members for a
        member target).
        """
        if not _in_graph(target) or target.kind not in ("method", "class"):
            return None
        top = target.qualname.split(".")[0]
        entries = self._mark_index().get(("node", target.repo, target.relpath, top))
        if not entries:
            return None
        if entries[0][2] == "method" and target.qualname != top:
            return None
        own = ("node", target.repo, target.relpath, top)
        fired, found = False, []
        for fkey, name, _ in entries:
            if (fkey, name) in skip:
                continue
            alts, _ = self._select(fkey, name, decide)
            live = _dedupe([self._alt_end(fkey, name, b, 0) for b in alts
                           if b.get("_src") != "fallthrough"])
            if len(live) == 1 and _node_key(live[0]) == own:
                continue
            fired = True
            found.extend(live)
        if not fired:
            return None
        suffix = target.qualname[len(top):]
        out = []
        for alt in _dedupe(found):
            if not _in_graph(alt):
                continue
            if not suffix:
                out.append(alt)
            elif alt.kind == "class":
                cand = (_member_target(self._decls, alt.relpath, alt.qualname + suffix)
                        if alt.repo is None else None)
                if cand is not None:
                    out.append(cand)
        return _dedupe(out)

    def _name_escapes(self, relpath: str, name: str) -> bool:
        """R9: another repo module imports `name` from `relpath`'s module, uses it
        after a dot, or star-imports that module while `name` may be exported."""
        if (None, relpath) not in self._files:
            return True
        module = self._files[(None, relpath)].get("module")
        exported = self._exports((None, relpath), name) is not False
        for (repo, other), orec in self._files.items():
            if repo is not None or other == relpath:
                continue
            if name in (orec.get("attribute_names") or []):
                return True
            for bs in (orec.get("bindings") or {}).values():
                for b in bs:
                    src, imported = _binding_import(b)
                    if b.get("kind") == "star_import":
                        src, imported = b.get("from_module"), "*"
                    if src == module and (imported == name or (imported == "*" and exported)):
                        return True
            for imp in orec.get("imports") or []:
                if imp.get("kind") != "from" or imp.get("module") != module:
                    continue
                for n in imp.get("names") or []:
                    if n.get("name") == name or (n.get("name") == "*" and exported):
                        return True
        return False

# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


@dataclass
class GateContext:
    decls: DeclIndex
    bindings: BindingIndex
    layout: Layout
    unit: str
    stdlib: frozenset[str]
    version: str
    version_known: bool
    platform: str
    syntax_errors: list[int]
    decorated_ok: Callable[[Target], bool]


def apply_gates(record: SiteRecord, site: dict, relpath: str, ctx: GateContext) -> SiteRecord:
    """Run G1-G9 in order (spec §5.7), after G3's same-block narrowing (amendment A8).
    Each gate acts only on the record shape it targets."""
    for gate in (_g3_same_block, _g1_union, _g2_mixed, _g3_conditional, _g4_stdlib_shadow,
                 _g5_duplicate, _g6_decorated, _g7_dynamic, _g8_no_declaration,
                 _g9_syntax_error):
        record = gate(record, site, relpath, ctx)
    return record


def _graph_targets(record: SiteRecord) -> list[Target]:
    return _dedupe([t for t in [record.target, *record.candidates] if _in_graph(t)])


def _ambiguous(record: SiteRecord, reason: str, candidates: list[Target], **extra) -> SiteRecord:
    return replace(record, status="ambiguous", reason=reason, target=None,
                   static_target=None, candidates=_dedupe([c for c in candidates if _in_graph(c)]),
                   **extra)


def _g1_union(record, site, relpath, ctx):
    if record.status != "resolved" or record.reason is not None or not record.candidates:
        return record
    targets = _graph_targets(record)
    if len(targets) >= 2:
        return _ambiguous(record, "union" if record.via == "lsp" else "ambiguous", targets)
    return replace(record, target=targets[0] if targets else record.target, candidates=[])


def _g2_mixed(record, site, relpath, ctx):
    if record.status != "resolved" or record.external is None or record.target is None:
        return record
    return _ambiguous(record, "mixed", _graph_targets(record))


def _g7_dynamic(record, site, relpath, ctx):
    if record.status == "resolved" and record.target is not None and record.target.kind == "value":
        return replace(record, status="dynamic", target=None, candidates=[], reason=None)
    return record


def _g8_no_declaration(record, site, relpath, ctx):
    if (record.status == "resolved" and record.target is None and not record.candidates
            and record.external is None):
        return replace(record, status="unresolved", reason="no-declaration")
    return record


def _g9_syntax_error(record, site, relpath, ctx):
    if site.get("error_region"):
        return replace(record, status="unresolved", reason="syntax-error", external=None,
                       target=None, static_target=None, candidates=[], syntactic_target=None)
    empty = record.via == "none" and (record.status == "external" or record.reason == "no-answer")
    if (not empty or record.status not in ("unresolved", "external")
            or not ctx.syntax_errors or (site.get("line") or 0) < min(ctx.syntax_errors)):
        return record
    return replace(record, status="unresolved", reason="syntax-error", external=None,
                   target=None, candidates=[])

def _callee_head(site: dict) -> str:
    table = _table_callee(site)
    if table is not None:
        return _static_prefix(table[0])
    return _static_prefix(site.get("dotted") or site.get("name") or "")


def _module_level(decls, relpath, member, name) -> bool:
    scope = _binding_scope(decls, relpath, member, name)
    return scope is not None and scope.get("member_kind") == "module_body"


def _rhs_names(record, site, relpath, member, ctx) -> list[str]:
    """Names that R4, R5 and R9 resolved, as written in their binding."""
    if record.via == via_rule("dispatch_literal"):
        table = _table_callee(site) or ("", None)
        mod = ctx.decls.member(relpath, "<module>") or {}
        sb = (mod.get("single_bindings") or {}).get(table[0]) or {}
        key = table[1]
        return [i.get("value") or "" for i in sb.get("dict_items") or []
                if key is None or i.get("key") == key]
    if record.via not in (via_rule("partial"), via_rule("alias")):
        return []
    name = _static_prefix(site.get("dotted") or "")
    scope = _binding_scope(ctx.decls, relpath, member, name) if name else None
    sb = ((scope or {}).get("single_bindings") or {}).get(name) or {}
    text = sb.get("rhs_text") or ""
    if record.via == via_rule("partial"):
        try:
            call = ast.parse(text, mode="eval").body
            text = ast.unparse(call.args[0]) if isinstance(call, ast.Call) and call.args else ""
        except SyntaxError:
            text = ""
    return [_static_prefix(text)]


def _answer_is(record: SiteRecord, alt: Target) -> bool:
    t = record.target
    if _in_graph(alt):
        if t is None:
            return False
        if _node_key(t) == _node_key(alt):
            return True
        return (alt.kind == "class" and (t.repo, t.relpath) == (alt.repo, alt.relpath)
                and t.qualname.startswith(alt.qualname + "."))
    if alt.kind == "external" and record.status == "external" and record.external is not None:
        e = record.external
        if e.module != alt.module:
            return False
        return (not alt.qualname or e.qualname is None or e.qualname == alt.qualname
                or e.qualname.startswith(alt.qualname + "."))
    return False


def _project(target: Target | None, alternatives: list[Target], decls: DeclIndex) -> list[Target]:
    """Alternatives as candidates: same-named members when the answer is a member."""
    graph = [a for a in alternatives if _in_graph(a)]
    if target is None or target.kind != "method":
        return graph
    owner = next((a for a in graph if a.kind == "class" and (a.repo, a.relpath) ==
                  (target.repo, target.relpath) and target.qualname.startswith(a.qualname + ".")),
                 None)
    if owner is None:
        return graph
    suffix = target.qualname[len(owner.qualname):]
    out = []
    for a in graph:
        if a.kind == "class":
            cand = _member_target(decls, a.relpath, a.qualname + suffix) if a.repo is None else None
            if cand is not None:
                out.append(cand)
        else:
            out.append(a)
    return out


def _g3_same_block(record, site, relpath, ctx):
    """G3's same-block exception also narrows (spec amendment A8).

    pyright returns every declaration of a module-level name, so a use of a
    conditionally bound name gets several targets. A module-level use inside
    the block of the name's last binding before it certainly sees that
    binding: when the binding's chain end is one of pyright's targets, the
    record resolves to it. The answer is never picked outside pyright's.
    """
    union = ((record.status == "resolved" and record.candidates and record.reason is None)
             or (record.status == "ambiguous" and record.reason == "union"))
    if record.via != "lsp" or not union or site.get("kind") == "import":
        return record
    member = _caller_member(ctx.decls, relpath, record)
    head = _callee_head(site)
    if (member is None or member.get("member_kind") != "module_body" or not head
            or "." in head):
        return record
    b = ctx.bindings._same_block((None, relpath), head, site.get("block_id"), site.get("line"))
    if b is None:
        return record
    end = ctx.bindings._alt_end((None, relpath), head, b, 0)
    if not _in_graph(end) or _node_key(end) not in {_node_key(t) for t in _graph_targets(record)}:
        return record
    return replace(record, status="resolved", target=end, candidates=[], reason=None)


def _g3_conditional(record, site, relpath, ctx):
    if record.status not in ("resolved", "external") or site.get("kind") == "import":
        return record
    if record.target is not None and record.target.kind == "value":
        return record
    member = _caller_member(ctx.decls, relpath, record)
    use_block = (site.get("block_id")
                 if member is not None and member.get("member_kind") == "module_body" else None)
    names = []
    head = _callee_head(site)
    if head and _module_level(ctx.decls, relpath, member, head.split(".")[0]):
        names.append(head)
    for name in _rhs_names(record, site, relpath, member, ctx):
        if name and _module_level(ctx.decls, relpath, None, name.split(".")[0]):
            names.append(name)
    use_line = site.get("line")
    fired, candidates = False, []
    for name in dict.fromkeys(names):
        alts = ctx.bindings.chain_conditional(
            relpath, name, version=ctx.version, version_known=ctx.version_known,
            platform=ctx.platform, use_block=use_block, use_line=use_line)
        if alts is None or (len(alts) == 1 and _answer_is(record, alts[0])):
            continue
        fired = True
        candidates += _project(record.target, alts, ctx.decls)
    if _in_graph(record.target):
        decide = partial(decide_condition, version=ctx.version,
                         version_known=ctx.version_known, platform=ctx.platform)
        skip = frozenset()
        first = head.split(".")[0] if head else ""
        if first and ctx.bindings._same_block((None, relpath), first, use_block,
                                              use_line) is not None:
            skip = frozenset({((None, relpath), first)})
        alts = ctx.bindings._alternatives(record.target, decide, skip)
        if alts is not None:
            fired = True
            candidates += alts
    if not fired:
        return record
    return _ambiguous(record, "conditional-binding", candidates)

def _import_entry(site: dict, relpath: str, decls: DeclIndex) -> dict | None:
    rec = decls.file(relpath) or {}
    for imp in rec.get("imports") or []:
        lines = {imp.get("line")} | {n.get("line") for n in imp.get("names") or []}
        if site.get("line") not in lines:
            continue
        module = imp.get("module") or ""
        if imp.get("kind") == "import":
            if any((n.get("name") or "").split(".")[-1] == site.get("name")
                   for n in imp.get("names") or []):
                return imp
        elif module.split(".")[-1] == site.get("name") or imp.get("level"):
            return imp
    return None


def _import_site_module(site: dict, relpath: str, decls: DeclIndex) -> tuple[str | None, int]:
    """(absolute module, level) imported at an import site."""
    imp = _import_entry(site, relpath, decls)
    if imp is None:
        return None, 0
    if imp.get("kind") == "import":
        for n in imp.get("names") or []:
            if (n.get("name") or "").split(".")[-1] == site.get("name"):
                return n.get("name"), 0
    return imp.get("module"), imp.get("level") or 0


def _callee_modules(site, relpath, record, ctx) -> list[str]:
    """Absolute modules the callee's first name is imported from (non-relative only)."""
    head = _callee_head(site)
    if not head:
        return []
    first = head.split(".")[0]
    member = _caller_member(ctx.decls, relpath, record)
    if not _module_level(ctx.decls, relpath, member, first):
        return []
    rec = ctx.decls.file(relpath) or {}
    out = []
    for b in (rec.get("bindings") or {}).get(first) or []:
        if b.get("kind") != "import":
            continue
        module, _ = _binding_import(b)
        entry = _binding_entry(rec, b, first)
        if module and not (entry or {}).get("level"):
            out.append(module)
    return out


def _visible_units(ctx: GateContext) -> frozenset[str]:
    units = {ctx.unit}
    for ids in (ctx.layout.providers.get(ctx.unit) or {}).values():
        units.update(pid.split(":", 1)[1] for pid in ids if pid.startswith("unit:"))
    return frozenset(units)


def _top_level_modules(index: BindingIndex, units: frozenset[str]) -> frozenset[str]:
    if units not in index._tops:
        index._tops[units] = frozenset(
            rec["module"].split(".")[0] for (repo, _), rec in index._files.items()
            if repo is None and rec.get("module") and rec.get("unit") in units)
    return index._tops[units]


def _provider_decls(index: BindingIndex, provider_ids: list[str], module: str,
                    qualname: str | None) -> list[Target]:
    out = []
    for pid in provider_ids:
        parts = pid.split(":")
        if parts[0] == "unit":
            keys = [k for k in index._by_module.get(module) or []
                    if k[0] is None and index._files[k].get("unit") == parts[1]]
        elif parts[0] == "peer" and len(parts) >= 3:
            keys = [k for k in index._by_module.get(module) or [] if k[0] == parts[1]]
        else:
            continue
        for key in keys:
            if not qualname:
                out.append(index._module_target(key))
            elif key[0] is None:
                t = (_member_target(index._decls, key[1], qualname)
                     or _class_target(index._decls, key[1], qualname))
                if t is not None:
                    out.append(t)
            else:
                bs = (index._files[key].get("bindings") or {}).get(qualname) or []
                kinds = [b.get("kind") for b in bs if b.get("kind") in ("def", "class")]
                if kinds:
                    out.append(index._top_target(key, qualname, kinds[-1], bs[-1].get("line") or 1))
    return _dedupe(out)


def _g4_stdlib_shadow(record, site, relpath, ctx):
    if record.status not in ("resolved", "external"):
        return record
    if site.get("kind") == "import":
        module, level = _import_site_module(site, relpath, ctx.decls)
        modules = [module] if module and not level else []
    else:
        modules = _callee_modules(site, relpath, record, ctx)
    if record.via == via_rule("import_literal"):
        receiver = site.get("receiver") or ""
        scope = _binding_scope(ctx.decls, relpath, _caller_member(ctx.decls, relpath, record),
                               receiver) if receiver else None
        sb = ((scope or {}).get("single_bindings") or {}).get(receiver) or {}
        modules += [sb["module"]] if sb.get("module") else []
    tops = _top_level_modules(ctx.bindings, _visible_units(ctx))
    for module in modules:
        root = module.split(".")[0]
        if root in ctx.stdlib and root in tops:
            return _ambiguous(record, "stdlib-shadow", _graph_targets(record))
    return record


def _dup_path(module: str | None, dups: dict) -> str | None:
    parts = (module or "").split(".")
    for i in range(1, len(parts) + 1):
        dotted = ".".join(parts[:i])
        for key in (dotted, dotted.replace(".", "/")):
            if key in dups:
                return key
    return None


def _g5_duplicate(record, site, relpath, ctx):
    if record.status not in ("resolved", "external"):
        return record
    dups = ctx.layout.duplicates.get(ctx.unit) or {}
    if not dups:
        return record
    probes: list[tuple[str | None, str | None]] = []
    if site.get("kind") == "import":
        module, level = _import_site_module(site, relpath, ctx.decls)
        if module:
            probes.append((module, None))
    else:
        probes += [(m, None) for m in _callee_modules(site, relpath, record, ctx)]
    if _in_graph(record.target):
        probes.append((record.target.module, record.target.qualname or None))
    elif record.external is not None and record.external.module:
        probes.append((record.external.module, record.external.qualname))
    for module, qualname in probes:
        path = _dup_path(module, dups)
        if path is None:
            continue
        cands = []
        if _in_graph(record.target):
            cands = _provider_decls(ctx.bindings, dups[path], record.target.module,
                                   record.target.qualname or None)
        return _ambiguous(record, "duplicate-package", cands)
    return record

def _decorator_fq(ctx: GateContext, target: Target, member: dict) -> str | None:
    """The first decorator entered at runtime that is not on the external allowlist."""
    first = None
    for d in member.get("decorators") or []:
        text = _static_prefix(d.get("text") or "")
        if not text:
            continue
        name = text
        steps = ctx.bindings.alias_chain(target.relpath, text)
        last = steps[-1] if steps else None
        if last and last["end"] in ("def", "class", "module", "external") and last["target"]:
            t = last["target"]
            name = ".".join(p for p in [fq(t.module, t.qualname)] + list(last["rest"]) if p)
        elif last and last["end"] == "missing":
            name = "builtins." + text
        first = first or name
        if name in TRANSPARENT_DECORATORS or text.endswith((".setter", ".getter", ".deleter")):
            continue
        return name
    return first


def _g6_decorated(record, site, relpath, ctx):
    t = record.target
    if record.status != "resolved" or t is None or t.kind != "method" or t.repo is not None:
        return record
    member = ctx.decls.member(t.relpath, t.qualname)
    if not member or not member.get("decorators") or ctx.decorated_ok(t):
        return record
    return _ambiguous(record, "decorated", [t], syntactic_target=_decorator_fq(ctx, t, member))
