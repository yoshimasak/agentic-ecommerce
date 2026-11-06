"""Convention rules R1-R11 and upgrade U1 (spec §5.5, §5.6).

A rule fires only on its trigger and records via = convention:<rule>. When a
helper (H1-H5, spec §5.4) answers unknown, the rule does not fire. Operator,
subscript, with and attribute sites become edges only through R6-R8 (spec
D4), so for those kinds apply_rules returns an unresolved record instead of
None when no rule fires.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable

from .lsp_client import LspError, LspTimeout
from .py_classify import Classified, ClassifyContext, DeclHit, DeclIndex, classify, normalize_locations
from . import treesitter_parser
from .py_gates import (BindingIndex, _binding_scope, _class_body_binds, _class_target, _dedupe,
                       _member_target, _node_key, _static_prefix, _table_callee, record_site)
from .py_model import SiteRecord, Target, via_rule
from .py_semantics import (ClassModel, ClassRef, InstanceType, Lookup, instance_type, parse_hover,
                           single_binding)

if TYPE_CHECKING:
    from .py_session import PyrightSession

_IDENT = re.compile(r"[A-Za-z_]\w*")


@dataclass
class RuleContext:
    """Per-site inputs of the rules (master C6).

    The three trailing fields are 07 additions with defaults. `stdlib`: the
    top-level stdlib module names of the unit's Python version, the same set
    as GateContext.stdlib (R11 refuses them). `definition_count`: the number of
    distinct raw locations pyright returned at the site's own position, before
    normalize_locations; when None, H5 asks pyright itself. `module_file`:
    (module, from_relpath) -> the repo relpath of the module's first provider
    on the importing unit's visible roots (`ImportTable.module_file`), or None;
    when the field is None, R11 accepts only a module of the importing unit.
    """
    session: "PyrightSession"
    decls: DeclIndex
    model: ClassModel
    bindings: BindingIndex
    classify_ctx: ClassifyContext
    relpath: str
    path: str
    file_record: dict
    member: dict
    stdlib: frozenset[str] = frozenset()
    definition_count: int | None = None
    module_file: Callable[[str, str], str | None] | None = None


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _record(ctx: RuleContext, site: dict, status: str, rule: str | None, **fields) -> SiteRecord:
    return SiteRecord(site=record_site(ctx.file_record, ctx.member, site), status=status,
                      via=via_rule(rule) if rule else "none", **fields)


def _ckey(ref: ClassRef) -> tuple:
    return (ref.in_repo, ref.relpath, ref.qualname)


def _lookup_target(ctx: RuleContext, lk: Lookup) -> Target | None:
    if lk.result != "DEF" or lk.owner is None or not lk.owner.in_repo or not lk.member_qualname:
        return None
    return _member_target(ctx.decls, lk.owner.relpath, lk.member_qualname)


def _descendants(model: ClassModel, cls: ClassRef) -> list[ClassRef]:
    seen, out, stack = {_ckey(cls)}, [], [cls]
    while stack:
        for sub in model.subclasses(stack.pop()):
            if _ckey(sub) not in seen:
                seen.add(_ckey(sub))
                out.append(sub)
                stack.append(sub)
    return out


def _operand(site: dict, role: str) -> dict | None:
    for op in site.get("operands") or []:
        if op.get("role") == role:
            return op
    return None


def _shape(text: str) -> str:
    if _IDENT.fullmatch(text or ""):
        return "name"
    if re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+", text or ""):
        return "attribute_chain"
    return "other"


def _callee_operand(site: dict) -> dict:
    dotted = site.get("dotted") or site.get("name") or ""
    return {"role": "object", "shape": _shape(dotted), "text": dotted,
            "line": site.get("line"), "col": site.get("col")}


async def _h1(ctx: RuleContext, operand: dict | None) -> InstanceType:
    if operand is None:
        return InstanceType("unknown")
    try:
        return await instance_type(ctx.session, ctx.path, operand, ctx.relpath, ctx.decls,
                                   ctx.model, ctx.classify_ctx)
    except (LspError, LspTimeout):
        return InstanceType("unknown")


def _one(it: InstanceType) -> ClassRef | None:
    if it.kind == "one" and len(it.classes) == 1 and it.classes[0].in_repo:
        return it.classes[0]
    return None


def _unique_hit(pairs, kinds: tuple[str, ...]) -> DeclHit | None:
    if not pairs:
        return None
    hits = [h for _, h in pairs]
    if any(h is None for h in hits):
        return None
    keys = {(h.relpath, h.qualname, h.kind) for h in hits}
    if len(keys) != 1 or hits[0].kind not in kinds:
        return None
    return hits[0]


def _construct(ctx: RuleContext, cref: ClassRef) -> Target | None:
    """H3: the in-repo __init__ that C(...) runs, else the class itself."""
    lk = ctx.model.constructor_target(cref)
    t = _lookup_target(ctx, lk) if lk.result == "DEF" else None
    return t or _class_target(ctx.decls, cref.relpath, cref.qualname)


def _first_param(member: dict) -> str | None:
    params = member.get("params") or []
    return params[0].get("name") if params else None


def _enclosing_class(ctx: RuleContext) -> ClassRef | None:
    qual = ctx.member.get("qualname") or ""
    if "." not in qual or "<locals>" in qual:
        return None
    owner = qual.rsplit(".", 1)[0]
    if ctx.decls.cls(ctx.relpath, owner) is None:
        return None
    return ctx.model.ref(ctx.relpath, owner)


def _answer_kind(answers: list[Classified], hits: list[DeclHit | None]) -> str:
    if not answers:
        return "none"
    if any(a.kind != "in-repo" for a in answers) or any(h is None for h in hits):
        return "other"
    kinds = {"value" if h.kind == "module" else h.kind for h in hits}
    if kinds == {"value"}:
        return "value"
    if kinds == {"class"} and len({(h.relpath, h.qualname) for h in hits}) == 1:
        return "class"
    return "other"


def _called_call(site: dict) -> tuple[str, dict | None, str | None, bool] | None:
    """`f(a, ...)(...)`: (f, operand of a, literal second argument, it is a literal).

    C2 gives the outer call no site: the inner call's site carries
    result_called, a receiver operand for its first argument and args_literal
    by position (`getattr(o, "m")` -> [null, "m"]).
    """
    if not site.get("result_called"):
        return None
    args = site.get("args_literal") or []
    second = args[1] if len(args) > 1 else None
    return (site.get("dotted") or "", _operand(site, "receiver"), second, isinstance(second, str))


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


async def apply_rules(ctx: RuleContext, site: dict, answers: list[Classified],
                      hits: list[DeclHit | None]) -> SiteRecord | None:
    """The convention-rule record for a site, or None when no rule fires.

    Safe to call for every site: LSP requests are sent only after a trigger
    matched. For operator, subscript, with and attribute sites the result is
    never None: without a rule it is unresolved with reason "no-rule". A site
    with several records (`with`, `augmented` access) gets the first here;
    apply_with returns all of them.
    """
    kind = site.get("kind")
    if kind in ("operator", "subscript", "with", "attribute_get", "attribute_set"):
        if kind == "with" or site.get("access") == "augmented":
            recs = await apply_with(ctx, site)
            rec = recs[0] if recs else None
        elif kind == "operator":
            rec = await _r6_operator(ctx, site)
        elif kind == "subscript":
            rec = await _r6_subscript(ctx, site)
        else:
            rec = await _r8_property(ctx, site, hits)
        return rec or _no_edge(ctx, site)
    if kind not in ("call", "decorator"):
        return None
    if kind == "decorator":
        hit = hits[0] if _answer_kind(answers, hits) == "class" else None
        return _r1(ctx, site, ctx.model.ref(hit.relpath, hit.qualname)) if hit else None
    if site.get("callee_shape") == "subscript":
        return await _r9_dispatch(ctx, site)
    if site.get("result_called"):
        rec = await _r10_getattr(ctx, site) or _r2_type_self(ctx, site)
        if rec is not None:
            return rec
    rec = _r2_syntactic(ctx, site, answers)
    if rec is not None:
        return rec
    target_kind = _answer_kind(answers, hits)
    if target_kind == "class":
        return _r1(ctx, site, ctx.model.ref(hits[0].relpath, hits[0].qualname))
    if target_kind not in ("value", "none"):
        return None
    for rule in (_r4_partial, _r5_alias, _r11_import_literal, _h1_callee):
        rec = await rule(ctx, site)
        if rec is not None:
            return rec
    return None


# ---------------------------------------------------------------------------
# R1 init, R2 cls, R3 call_object
# ---------------------------------------------------------------------------


def _r1(ctx: RuleContext, site: dict, cref: ClassRef) -> SiteRecord | None:
    t = _construct(ctx, cref)
    return _record(ctx, site, "resolved", "init", target=t) if t else None


def _r2(ctx: RuleContext, site: dict, cref: ClassRef) -> SiteRecord | None:
    """cls(...) may build any subclass: one __init__ only when the whole subtree
    shares it; an incomplete subclass index leaves the known candidates."""
    classes = [cref, *_descendants(ctx.model, cref)]
    inits, plain, unknown = [], 0, not ctx.model.subclasses_complete(cref)
    for k in classes:
        lk = ctx.model.constructor_target(k)
        if lk.result == "DEF":
            t = _lookup_target(ctx, lk)
            if t is None:
                unknown = True
            else:
                inits.append(t)
        elif lk.result in ("NOT_FOUND", "SYNTH"):
            plain += 1
        else:
            unknown = True
    inits = _dedupe(inits)
    if not unknown and len(inits) == 1 and plain == 0:
        return _record(ctx, site, "resolved", "cls", target=inits[0])
    if not unknown and not inits and len(classes) == 1:
        t = _class_target(ctx.decls, cref.relpath, cref.qualname)
        return _record(ctx, site, "resolved", "cls", target=t) if t else None
    return _record(ctx, site, "ambiguous", "cls", candidates=inits, reason="cls-dispatch")


def _r2_syntactic(ctx: RuleContext, site: dict, answers: list[Classified]) -> SiteRecord | None:
    """cls(...) in a classmethod and self.__class__(...) in a method."""
    first = _first_param(ctx.member)
    dotted = site.get("dotted") or ""
    if not first:
        return None
    kind = ctx.member.get("member_kind")
    if kind == "classmethod" and dotted == first and len(answers) == 1:
        cls = _enclosing_class(ctx)
        return _r2(ctx, site, cls) if cls else None
    if kind == "method" and dotted == f"{first}.__class__":
        cls = _enclosing_class(ctx)
        return _r2(ctx, site, cls) if cls else None
    return None


def _r2_type_self(ctx: RuleContext, site: dict) -> SiteRecord | None:
    """type(self)(...) in a method, with the builtin `type`."""
    called = _called_call(site)
    first = _first_param(ctx.member)
    if (called is None or called[0] != "type" or called[1] is None or not first
            or called[1].get("text") != first or ctx.member.get("member_kind") != "method"
            or _binding_scope(ctx.decls, ctx.relpath, ctx.member, "type") is not None):
        return None
    cls = _enclosing_class(ctx)
    return _r2(ctx, site, cls) if cls else None


async def _h1_callee(ctx: RuleContext, site: dict) -> SiteRecord | None:
    """R1 for fixed class aliases, R2 for other class objects, R3 for instances."""
    it = await _h1(ctx, _callee_operand(site))
    if it.kind == "class_object" and len(it.classes) == 1 and it.classes[0].in_repo:
        return _r1(ctx, site, it.classes[0]) if it.fixed_alias else _r2(ctx, site, it.classes[0])
    cls = _one(it)
    if cls is not None:
        t = _lookup_target(ctx, ctx.model.lookup(cls, "__call__"))
        return _record(ctx, site, "resolved", "call_object", target=t) if t else None
    if it.kind == "union":
        cands = [t for c in it.classes if c.in_repo
                 if (t := _lookup_target(ctx, ctx.model.lookup(c, "__call__")))]
        if cands:
            return _record(ctx, site, "ambiguous", "call_object", candidates=_dedupe(cands),
                           reason="union")
    return None

# ---------------------------------------------------------------------------
# R4 partial, R5 alias, R11 import_literal
# ---------------------------------------------------------------------------


async def _resolve_at(ctx: RuleContext, line: int, col: int) -> list[tuple[Classified, DeclHit | None]] | None:
    """pyright definition at a 1-based line / UTF-16 col, classified and mapped."""
    try:
        locs = await ctx.session.definition(ctx.path, line - 1, col)
    except (LspError, LspTimeout):
        return None
    out = []
    for loc in normalize_locations(locs, ctx.decls, ctx.classify_ctx):
        c = classify(loc, ctx.classify_ctx)
        hit = (ctx.decls.at(c.relpath, c.line0, c.col0)
               if c.kind == "in-repo" and c.relpath else None)
        out.append((c, hit))
    return out


async def _definition_count(ctx: RuleContext, site: dict, pos=None) -> int:
    """H5's pyright count: distinct raw locations at a use (before folding).

    `pos` defaults to the site's own position, where ctx.definition_count
    answers when it is set.
    """
    if pos is None:
        if ctx.definition_count is not None:
            return ctx.definition_count
        pos = [site.get("line"), site.get("col")]
    if not pos or pos[0] is None:
        return 0
    try:
        return len(set(await ctx.session.definition(ctx.path, pos[0] - 1, pos[1])))
    except (LspError, LspTimeout):
        return 0


def _callable_target(ctx: RuleContext, pairs, allow_class: bool) -> Target | None:
    hit = _unique_hit(pairs, ("method", "class") if allow_class else ("method",))
    if hit is None:
        return None
    if hit.kind == "class":
        return _construct(ctx, ctx.model.ref(hit.relpath, hit.qualname))
    return ctx.decls.target(hit)


def _resolves_to(ctx: RuleContext, scope: dict, text: str, wanted: str) -> bool:
    """True when the callee text bound in `scope` is the external `wanted` (e.g. functools.partial)."""
    head = _static_prefix(text)
    if not head:
        return False
    first = head.split(".")[0]
    where = _binding_scope(ctx.decls, ctx.relpath, scope, first)
    if where is None or where.get("member_kind") != "module_body":
        return False
    steps = ctx.bindings.alias_chain(ctx.relpath, head)
    last = steps[-1] if steps else None
    if not last or last["end"] != "external" or last["target"] is None:
        return False
    full = ".".join(p for p in [last["target"].module, last["target"].qualname, *last["rest"]] if p)
    return full == wanted


def _call_func(rhs_text: str) -> str:
    try:
        node = ast.parse(rhs_text or "", mode="eval").body
    except SyntaxError:
        return ""
    return ast.unparse(node.func) if isinstance(node, ast.Call) else ""


def _single(ctx: RuleContext, site: dict, name: str) -> tuple[dict | None, dict | None]:
    """The scope binding `name` for this site and its C2 single binding, if any."""
    if _class_body_binds(ctx.decls, ctx.relpath, site, name):
        return None, None
    scope = _binding_scope(ctx.decls, ctx.relpath, ctx.member, name)
    if scope is None:
        return None, None
    return scope, (scope.get("single_bindings") or {}).get(name)


async def _r4_partial(ctx: RuleContext, site: dict) -> SiteRecord | None:
    name = site.get("dotted") or ""
    if not _IDENT.fullmatch(name):
        return None
    scope, sb = _single(ctx, site, name)
    if not sb or sb.get("rhs_kind") != "partial" or not sb.get("rhs_pos"):
        return None
    count = await _definition_count(ctx, site)
    if not single_binding(name, scope, ctx.file_record, count,
                          class_body=site.get("class_body")):
        return None
    if not _resolves_to(ctx, scope, _call_func(sb.get("rhs_text") or ""), "functools.partial"):
        return None
    pairs = await _resolve_at(ctx, sb["rhs_pos"][0], sb["rhs_pos"][1])
    t = _callable_target(ctx, pairs, allow_class=True)
    if t is None:
        return None
    return _record(ctx, site, "resolved", "partial", target=t, syntactic_target="functools.partial")


async def _r5_alias(ctx: RuleContext, site: dict) -> SiteRecord | None:
    name = site.get("dotted") or ""
    if not _IDENT.fullmatch(name):
        return None
    scope, sb = _single(ctx, site, name)
    if not sb or sb.get("rhs_kind") not in ("name", "attribute") or not sb.get("rhs_pos"):
        return None
    count = await _definition_count(ctx, site)
    if not single_binding(name, scope, ctx.file_record, count,
                          class_body=site.get("class_body")):
        return None
    pairs = await _resolve_at(ctx, sb["rhs_pos"][0], sb["rhs_pos"][1])
    t = _callable_target(ctx, pairs, allow_class=False)
    return _record(ctx, site, "resolved", "alias", target=t) if t else None


async def _r11_import_literal(ctx: RuleContext, site: dict) -> SiteRecord | None:
    recv = site.get("receiver") or ""
    if not _IDENT.fullmatch(recv) or site.get("receiver_shape") not in (None, "name"):
        return None
    scope, sb = _single(ctx, site, recv)
    if not sb or sb.get("rhs_kind") != "import_module":
        return None
    count = await _definition_count(ctx, site, site.get("receiver_pos") or [])
    if not single_binding(recv, scope, ctx.file_record, count,
                          class_body=site.get("class_body")):
        return None
    if not _resolves_to(ctx, scope, _call_func(sb.get("rhs_text") or ""), "importlib.import_module"):
        return None
    module = sb.get("module")
    if not module:
        return _record(ctx, site, "dynamic", "import_literal")
    if module.split(".")[0] in ctx.stdlib:
        return None
    relpath = (ctx.module_file(module, ctx.relpath) if ctx.module_file is not None
               else ctx.bindings._module_relpath(module, ctx.relpath, same_unit=True))
    if relpath is None:
        return None
    t = ctx.bindings._single_chain_end(ctx.bindings.alias_chain(relpath, site.get("name") or ""),
                                       getattr_from=None)
    if t is None:
        return None
    if t.kind == "class":
        t = _construct(ctx, ctx.model.ref(t.relpath, t.qualname))
    return _record(ctx, site, "resolved", "import_literal", target=t) if t else None

# ---------------------------------------------------------------------------
# R6 dunder
# ---------------------------------------------------------------------------


_BINARY = {"+": ("__add__", "__radd__", "__iadd__"), "-": ("__sub__", "__rsub__", "__isub__"),
           "*": ("__mul__", "__rmul__", "__imul__"), "/": ("__truediv__", "__rtruediv__", "__itruediv__"),
           "//": ("__floordiv__", "__rfloordiv__", "__ifloordiv__"),
           "%": ("__mod__", "__rmod__", "__imod__"), "**": ("__pow__", "__rpow__", "__ipow__"),
           "@": ("__matmul__", "__rmatmul__", "__imatmul__"), "&": ("__and__", "__rand__", "__iand__"),
           "|": ("__or__", "__ror__", "__ior__"), "^": ("__xor__", "__rxor__", "__ixor__"),
           "<<": ("__lshift__", "__rlshift__", "__ilshift__"),
           ">>": ("__rshift__", "__rrshift__", "__irshift__")}
_COMPARE = {"==": ("__eq__", "__eq__"), "!=": ("__ne__", "__ne__"), "<": ("__lt__", "__gt__"),
            "<=": ("__le__", "__ge__"), ">": ("__gt__", "__lt__"), ">=": ("__ge__", "__le__")}


def _no_edge(ctx: RuleContext, site: dict) -> SiteRecord:
    return _record(ctx, site, "unresolved", None, reason="no-rule")


def _subclass_block(ctx: RuleContext, cls: ClassRef, name: str) -> tuple[bool, list[Target]]:
    """NOT_FOUND on a static type is no proof: any DEF/SYNTH/UNKNOWN in a subclass
    blocks, and so does an incomplete subclass index."""
    blocked, found = not ctx.model.subclasses_complete(cls), []
    for k in _descendants(ctx.model, cls):
        lk = ctx.model.lookup(k, name)
        if lk.result == "NOT_FOUND":
            continue
        blocked = True
        t = _lookup_target(ctx, lk)
        if t is not None:
            found.append(t)
    return blocked, found


def _union_record(ctx, site, pairs: list[tuple[InstanceType, str]]) -> SiteRecord | None:
    cands = []
    for it, name in pairs:
        for c in it.classes:
            if c.in_repo:
                t = _lookup_target(ctx, ctx.model.lookup(c, name))
                if t is not None:
                    cands.append(t)
    if not cands:
        return None
    return _record(ctx, site, "ambiguous", "dunder", candidates=_dedupe(cands), reason="union")


def _known(it: InstanceType) -> bool:
    return _one(it) is not None or (it.kind == "union" and any(c.in_repo for c in it.classes))


def _binary(ctx: RuleContext, site: dict, a_it: InstanceType, b_it: InstanceType,
            op: str, rop: str) -> SiteRecord | None:
    if not (_known(a_it) and _known(b_it)):
        return None
    a, b = _one(a_it), _one(b_it)
    if a is None or b is None:
        return _union_record(ctx, site, [(a_it, op), (b_it, rop)])
    fwd, rev = ctx.model.lookup(a, op), ctx.model.lookup(b, rop)
    if {fwd.result, rev.result} & {"UNKNOWN", "SYNTH"}:
        return None
    fwd_t, rev_t = _lookup_target(ctx, fwd), _lookup_target(ctx, rev)
    if fwd.result == "DEF" and fwd_t is None or rev.result == "DEF" and rev_t is None:
        return None
    if fwd_t and rev_t:
        if _node_key(fwd_t) == _node_key(rev_t):
            return _record(ctx, site, "resolved", "dunder", target=fwd_t)
        return _record(ctx, site, "ambiguous", "dunder", candidates=_dedupe([fwd_t, rev_t]),
                       reason="ambiguous")
    if fwd_t or rev_t:
        found, relied_cls, relied_name = (fwd_t, b, rop) if fwd_t else (rev_t, a, op)
        blocked, extra = _subclass_block(ctx, relied_cls, relied_name)
        if blocked:
            return _record(ctx, site, "ambiguous", "dunder", candidates=_dedupe([found, *extra]),
                           reason="ambiguous")
        return _record(ctx, site, "resolved", "dunder", target=found)
    return None


async def _r6_operator(ctx: RuleContext, site: dict) -> SiteRecord | None:
    op = " ".join((site.get("operator") or "").split())
    if op in ("in", "not in"):
        return _single_dunder(ctx, site, await _h1(ctx, _operand(site, "right")), "__contains__")
    if op.endswith("=") and op[:-1] in _BINARY:
        names = _BINARY[op[:-1]]
        a_it = await _h1(ctx, _operand(site, "left"))
        a = _one(a_it)
        if a is None:
            return _union_record(ctx, site, [(a_it, names[2])]) if a_it.kind == "union" else None
        lk = ctx.model.lookup(a, names[2])
        if lk.result == "DEF":
            t = _lookup_target(ctx, lk)
            return _record(ctx, site, "resolved", "dunder", target=t) if t else None
        if lk.result != "NOT_FOUND":
            return None
        rec = _binary(ctx, site, a_it, await _h1(ctx, _operand(site, "right")), names[0], names[1])
        blocked, extra = _subclass_block(ctx, a, names[2])
        if blocked:
            base = ([rec.target] if rec and rec.target else list(rec.candidates) if rec else [])
            return _record(ctx, site, "ambiguous", "dunder", candidates=_dedupe(base + extra),
                           reason="ambiguous")
        return rec
    if op in _BINARY or op in _COMPARE:
        fwd, rev = _BINARY[op][:2] if op in _BINARY else _COMPARE[op]
        a_it = await _h1(ctx, _operand(site, "left"))
        if op == "!=" and (_one(a_it) is None
                           or ctx.model.lookup(_one(a_it), "__ne__").result != "DEF"):
            return None
        return _binary(ctx, site, a_it, await _h1(ctx, _operand(site, "right")), fwd, rev)
    return None


def _single_dunder(ctx: RuleContext, site: dict, it: InstanceType, name: str) -> SiteRecord | None:
    cls = _one(it)
    if cls is None:
        return _union_record(ctx, site, [(it, name)]) if it.kind == "union" else None
    t = _lookup_target(ctx, ctx.model.lookup(cls, name))
    return _record(ctx, site, "resolved", "dunder", target=t) if t else None


async def _r6_subscript(ctx: RuleContext, site: dict) -> SiteRecord | None:
    access = site.get("access") or "load"
    if access not in ("load", "store"):
        return None
    name = "__setitem__" if access == "store" else "__getitem__"
    return _single_dunder(ctx, site, await _h1(ctx, _operand(site, "object")), name)

# ---------------------------------------------------------------------------
# R7 with, R8 property
# ---------------------------------------------------------------------------


async def apply_with(ctx: RuleContext, site: dict) -> list[SiteRecord]:
    """Every record of a site that can produce several; [] for any other site.

    R7: one record per `__enter__`/`__exit__` (`__aenter__`/`__aexit__` for
    `async with`) whose lookup is DEF on the context's instance class. R6/R8
    on an `augmented` subscript or attribute (`x[i] += v`, `o.a += v`): the
    load and the store record, each when its rule fires.
    """
    kind = site.get("kind")
    if kind == "with":
        cls = _one(await _h1(ctx, _operand(site, "context")))
        if cls is None:
            return []
        names = (("__aenter__", "__aexit__") if site.get("name") == "async with"
                 else ("__enter__", "__exit__"))
        out = []
        for name in names:
            t = _lookup_target(ctx, ctx.model.lookup(cls, name))
            if t is not None:
                out.append(_record(ctx, site, "resolved", "with", target=t))
        return out
    if site.get("access") != "augmented":
        return []
    if kind == "subscript":
        it = await _h1(ctx, _operand(site, "object"))
        recs = [_single_dunder(ctx, site, it, n) for n in ("__getitem__", "__setitem__")]
        return [r for r in recs if r is not None]
    if kind in ("attribute_get", "attribute_set"):
        pairs = await _resolve_at(ctx, site.get("line"), site.get("col")) or []
        hits = [h for _c, h in pairs]
        recs = [await _r8_property(ctx, site, hits, accessor) for accessor in ("get", "set")]
        return [r for r in recs if r is not None]
    return []


async def _r8_property(ctx: RuleContext, site: dict, hits: list[DeclHit | None],
                       accessor: str | None = None) -> SiteRecord | None:
    """R8: the getter (load) or setter (store) pyright returned, on an instance receiver."""
    if accessor is None:
        if site.get("access") not in (None, "load", "store"):
            return None
        store = site.get("kind") == "attribute_set" or site.get("access") == "store"
        accessor = "set" if store else "get"
    cls = _one(await _h1(ctx, _operand(site, "receiver")))
    if cls is None:
        return None
    name = site.get("name") or ""
    lk = ctx.model.lookup(cls, name)
    if (lk.result != "DEF" or lk.owner is None or not lk.owner.in_repo
            or not (lk.member_qualname or "").endswith(("{get}", "{set}", "{del}"))):
        return None
    want = f"{lk.owner.qualname}.{name}{{{accessor}}}"
    for h in hits:
        if (h is not None and h.kind == "method" and h.relpath == lk.owner.relpath
                and h.qualname == want):
            return _record(ctx, site, "resolved", "property", target=ctx.decls.target(h))
    return None

# ---------------------------------------------------------------------------
# R9 dispatch_literal, R10 getattr_literal
# ---------------------------------------------------------------------------


def _source(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return treesitter_parser.decode_source(f.read())
    except OSError:
        return None


def _escapes(ctx: RuleContext, name: str, sb: dict) -> bool:
    """R9: every reference in the module is a call through a subscript, a .get()
    call or an `in` test, and no other module imports or dots into it."""
    if "escapes" in sb:
        local = bool(sb["escapes"])
    else:
        content = _source(ctx.path)
        if content is None:
            return True
        local = False
        for ref in treesitter_parser.name_references(content, name):
            if ref.get("context") in ("subscript_call", "get_call", "in_test"):
                continue
            if (ref.get("context") == "store"
                    and (ref.get("line"), ref.get("col")) == (sb.get("line"), sb.get("col"))):
                continue
            local = True
            break
    return local or ctx.bindings._name_escapes(ctx.relpath, name)


async def _r9_dispatch(ctx: RuleContext, site: dict) -> SiteRecord | None:
    table = _table_callee(site)
    if table is None or not _IDENT.fullmatch(table[0] or ""):
        return None
    name, key = table
    scope, sb = _single(ctx, site, name)
    if (scope is None or scope.get("member_kind") != "module_body" or not sb
            or sb.get("rhs_kind") != "dict_literal" or not sb.get("dict_items")):
        return None
    count = await _definition_count(ctx, site)
    if not single_binding(name, scope, ctx.file_record, count,
                          class_body=site.get("class_body")) or _escapes(ctx, name, sb):
        return None
    items = sb["dict_items"]
    if key is not None:
        item = next((i for i in items if i.get("key") == key), None)
        if item is None:
            return None
        t = _callable_target(ctx, await _resolve_at(ctx, item["line"], item["col"]), allow_class=True)
        return _record(ctx, site, "resolved", "dispatch_literal", target=t) if t else None
    cands = []
    for item in items:
        t = _callable_target(ctx, await _resolve_at(ctx, item["line"], item["col"]), allow_class=True)
        if t is not None:
            cands.append(t)
    return _record(ctx, site, "ambiguous", "dispatch_literal", candidates=_dedupe(cands),
                   reason="dispatch")


async def _r10_getattr(ctx: RuleContext, site: dict) -> SiteRecord | None:
    called = _called_call(site)
    if (called is None or called[0] != "getattr"
            or _binding_scope(ctx.decls, ctx.relpath, ctx.member, "getattr") is not None):
        return None
    _func, operand, attr, literal = called
    if not literal:
        return _record(ctx, site, "dynamic", "getattr_literal")
    cls = _one(await _h1(ctx, operand))
    order = ctx.model.mro(cls) if cls is not None else None
    if order is None:
        return None
    for k in order:
        rec = ctx.decls.cls(k.relpath, k.qualname) if k.in_repo else None
        if rec is not None and attr in (rec.get("instance_attrs") or []):
            return None
    t = _lookup_target(ctx, ctx.model.lookup(cls, attr))
    return _record(ctx, site, "resolved", "getattr_literal", target=t) if t else None

# ---------------------------------------------------------------------------
# U1 iface-impl
# ---------------------------------------------------------------------------


def _receiver_operand(site: dict) -> dict | None:
    pos = site.get("receiver_pos")
    if not site.get("receiver") or not pos:
        return None
    return {"role": "receiver", "shape": site.get("receiver_shape") or _shape(site["receiver"]),
            "text": site["receiver"], "line": pos[0], "col": pos[1]}


async def apply_upgrade(ctx: RuleContext, site: dict, record: SiteRecord) -> SiteRecord:
    """U1 (spec §5.6): abstract target -> the receiver subtree's implementation(s)."""
    t = record.target
    if (record.status != "resolved" or record.via != "lsp" or record.static_target is not None
            or t is None or t.kind != "method" or t.repo is not None):
        return record
    member = ctx.decls.member(t.relpath, t.qualname)
    if not member or not member.get("is_abstract") or "." not in t.qualname:
        return record
    owner_q = t.qualname.rsplit(".", 1)[0]
    if "<locals>" in owner_q or ctx.decls.cls(t.relpath, owner_q) is None:
        return record
    owner = ctx.model.ref(t.relpath, owner_q)
    if ctx.model.is_protocol(owner) or not ctx.model.subclasses_complete(owner):
        return record
    receiver = _one(await _h1(ctx, _receiver_operand(site)))
    if receiver is None:
        return record
    name = member.get("name") or t.qualname.rsplit(".", 1)[1]
    impls = []
    for k in [receiver, *_descendants(ctx.model, receiver)]:
        if ctx.model.is_protocol(k):
            continue
        lk = ctx.model.lookup(k, name)
        if lk.result in ("UNKNOWN", "SYNTH"):
            return record
        if not ctx.model.is_concrete(k):
            continue
        impl = _lookup_target(ctx, lk)
        if impl is not None and _node_key(impl) != _node_key(t):
            impls.append(impl)
    impls = _dedupe(impls)
    if len(impls) == 1:
        return replace(record, target=impls[0], static_target=t, via="iface-impl")
    if len(impls) >= 2:
        return replace(record, candidates=impls, reason="override")
    return record

# ---------------------------------------------------------------------------
# Receiver union check (spec planning amendment A1)
# ---------------------------------------------------------------------------


async def _type_refs(ctx: RuleContext, operand: dict) -> list[ClassRef] | None:
    """In-repo classes typeDefinition names at an operand; None on a request error."""
    try:
        locs = await ctx.session.type_definition(ctx.path, operand["line"] - 1, operand["col"])
    except (LspError, LspTimeout):
        return None
    refs: list[ClassRef] = []
    for loc in normalize_locations(locs, ctx.decls, ctx.classify_ctx):
        c = classify(loc, ctx.classify_ctx)
        hit = (ctx.decls.at(c.relpath, c.line0, c.col0)
               if c.kind == "in-repo" and c.relpath else None)
        if hit is not None and hit.kind == "class":
            ref = ctx.model.ref(hit.relpath, hit.qualname)
            if _ckey(ref) not in {_ckey(r) for r in refs}:
                refs.append(ref)
    return refs


async def receiver_union_check(ctx: RuleContext, site: dict, record: SiteRecord) -> SiteRecord:
    """A1: a receiver typed as a union may reach a method pyright did not return.

    Runs after apply_upgrade and before apply_gates on call and attribute
    sites with a receiver whose record is resolved to one in-repo method.
    With the declaration capability pyright drops stub locations when a source
    location exists, so `def f(sink: AuditLog | io.StringIO): sink.write("x")`
    answers only `AuditLog.write`. pyright's own target is the first possible
    target. Union members other than None are mapped to classes with
    typeDefinition; members it drops or that are not in-repo are possible
    external targets. Each in-repo member's lookup adds a candidate (DEF), is
    unknown (SYNTH/UNKNOWN), or for NOT_FOUND runs the subclass check, where a
    block counts as unknown. Two or more possible targets -> ambiguous: "union"
    when every member is in-repo, else "mixed". A failed typeDefinition request
    after a union hover gives "mixed" with pyright's target as the candidate.
    """
    t = record.target
    if (site.get("kind") not in ("call", "attribute_get", "attribute_set")
            or record.status != "resolved" or t is None or t.kind != "method"
            or t.repo is not None or record.candidates):
        return record
    operand = _receiver_operand(site) or _operand(site, "receiver")
    if operand is None:
        return record
    try:
        info = parse_hover(await ctx.session.hover(ctx.path, operand["line"] - 1, operand["col"]))
    except (LspError, LspTimeout):
        return record
    members = [m for m in info.types if m.strip() != "None"] if info.kind == "union" else []
    if len(members) < 2:
        return record
    refs = await _type_refs(ctx, operand)
    if refs is None:
        return replace(record, status="ambiguous", target=None, static_target=None,
                       candidates=[t], reason="mixed")
    name = site.get("name") or ""
    found, unknown = [t], False
    for ref in refs:
        lk = ctx.model.lookup(ref, name)
        if lk.result == "DEF":
            target = _lookup_target(ctx, lk)
            if target is None:
                unknown = True
            else:
                found.append(target)
        elif lk.result == "NOT_FOUND":
            blocked, extra = _subclass_block(ctx, ref, name)
            unknown = unknown or blocked
            found.extend(extra)
        else:
            unknown = True
    found = _dedupe(found)
    external = len(refs) < len(members)
    if len(found) + int(unknown) + int(external) < 2:
        return record
    return replace(record, status="ambiguous", target=None, static_target=None,
                   candidates=found, reason="mixed" if external else "union")
