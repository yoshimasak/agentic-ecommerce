"""Python runtime semantics for the rule layer (spec §5.4, helpers H1-H5).

Every helper may answer "unknown", and an unknown answer never yields an
edge. H1 reads pyright hovers in the forms captured from pyright 1.1.414
only. H2 walks the C3 MRO built from resolved base sites. H3 decides which
__init__ a constructor call runs. H4 accepts the decorators that leave the
function body in charge. H5 proves that a name is bound once.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from .lsp_client import LspError, LspTimeout
from .py_classify import (ClassifyContext, DeclIndex, classify, external_fq,
                          normalize_locations)
from .py_model import Target

if TYPE_CHECKING:
    from .py_session import PyrightSession

OBJECT = "builtins.object"
TRANSPARENT_OPAQUE: frozenset[str] = frozenset(
    {"abc.ABC", "typing.Generic", "typing_extensions.Generic"})
_EXCEPTIONS = (
    "ArithmeticError", "AssertionError", "AttributeError", "BaseException",
    "BaseExceptionGroup", "BlockingIOError", "BrokenPipeError", "BufferError",
    "BytesWarning", "ChildProcessError", "ConnectionAbortedError", "ConnectionError",
    "ConnectionRefusedError", "ConnectionResetError", "DeprecationWarning", "EOFError",
    "EncodingWarning", "EnvironmentError", "Exception", "ExceptionGroup",
    "FileExistsError", "FileNotFoundError", "FloatingPointError", "FutureWarning",
    "GeneratorExit", "IOError", "ImportError", "ImportWarning", "IndentationError",
    "IndexError", "InterruptedError", "IsADirectoryError", "KeyError",
    "KeyboardInterrupt", "LookupError", "MemoryError", "ModuleNotFoundError",
    "NameError", "NotADirectoryError", "NotImplementedError", "OSError",
    "OverflowError", "PendingDeprecationWarning", "PermissionError",
    "ProcessLookupError", "RecursionError", "ReferenceError", "ResourceWarning",
    "RuntimeError", "RuntimeWarning", "StopAsyncIteration", "StopIteration",
    "SyntaxError", "SyntaxWarning", "SystemError", "SystemExit", "TabError",
    "TimeoutError", "TypeError", "UnboundLocalError", "UnicodeDecodeError",
    "UnicodeEncodeError", "UnicodeError", "UnicodeTranslateError", "UnicodeWarning",
    "UserWarning", "ValueError", "Warning", "ZeroDivisionError")
_ABCS = (
    "AsyncGenerator", "AsyncIterable", "AsyncIterator", "Awaitable", "Buffer",
    "ByteString", "Callable", "Collection", "Container", "Coroutine", "Generator",
    "Hashable", "ItemsView", "Iterable", "Iterator", "KeysView", "Mapping",
    "MappingView", "MutableMapping", "MutableSequence", "MutableSet", "Reversible",
    "Sequence", "Set", "Sized", "ValuesView")
_VALUE_TYPES = ("int", "str", "float", "bytes", "tuple", "list", "dict", "set", "frozenset")
STANDARD_METACLASS_BASES: frozenset[str] = frozenset(
    {OBJECT, "abc.ABC", "typing.Generic", "typing_extensions.Generic", "typing.AbstractSet"}
    | {f"builtins.{n}" for n in _EXCEPTIONS + _VALUE_TYPES}
    | {f"typing.{n}" for n in _ABCS if n not in ("Set", "Buffer")}
    | {f"{m}.{n}" for m in ("collections.abc", "_collections_abc") for n in _ABCS})
STANDARD_METACLASSES: frozenset[str] = frozenset({"builtins.type", "abc.ABCMeta"})
PROTOCOL_BASES: frozenset[str] = frozenset({"typing.Protocol", "typing_extensions.Protocol"})
TRANSPARENT_DECORATORS: frozenset[str] = frozenset({
    "builtins.staticmethod", "builtins.classmethod", "builtins.property",
    "builtins.property.setter", "builtins.property.getter", "builtins.property.deleter",
    "functools.cached_property", "functools.cache", "functools.lru_cache",
    "abc.abstractmethod",
    "typing.overload", "typing.final", "typing.override",
    "typing_extensions.overload", "typing_extensions.final", "typing_extensions.override",
    "contextlib.contextmanager", "contextlib.asynccontextmanager"})
ALLOWED_CLASS_DECORATORS: frozenset[str] = frozenset({
    "dataclasses.dataclass", "functools.total_ordering", "typing.final",
    "typing_extensions.final", "typing.runtime_checkable",
    "typing_extensions.runtime_checkable"})
ORDERING = ("__lt__", "__le__", "__gt__", "__ge__")
_IDENT = r"[^\W\d]\w*"                 # a Python identifier, Unicode letters included
_HOVER_DECL = re.compile(rf"\((?:variable|parameter|constant|property)\) ({_IDENT}): (.+)")
_HOVER_ALIAS = re.compile(rf"\(type\) ({_IDENT}) = (.+)")
_HOVER_CLASS = re.compile(rf"class ({_IDENT})")
_SELF = re.compile(rf"Self@({_IDENT})")
_TYPE_OF = re.compile(r"type\[(.+)\]")
_CLASS_NAME = re.compile(rf"{_IDENT}(?:\.{_IDENT})*")
_NOT_A_CLASS = frozenset({
    "Literal", "type", "Type", "TypeAliasType", "Unknown", "Any", "None", "Never",
    "NoReturn", "LiteralString", "Callable"})
_ACCESSOR = re.compile(rf"({_IDENT})\.(setter|getter|deleter)")
_ACCESSOR_KIND = {"setter": "property_set", "getter": "property_get", "deleter": "property_del"}


@dataclass(frozen=True)
class HoverInfo:
    kind: str                     # instance|self|union|class_object|alias|unknown
    types: tuple[str, ...]        # written type names; the class for class_object/alias
    raw: str


def _split_union(text: str) -> list[str]:
    """Top-level members of `A | B[C | D]` (brackets keep their content)."""
    parts, depth, start, i = [], 0, 0, 0
    while i < len(text):
        ch = text[i]
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif depth == 0 and text.startswith(" | ", i):
            parts.append(text[start:i])
            i += 3
            start = i
            continue
        i += 1
    parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]


def _class_name(text: str) -> str | None:
    """Class name of `Name` or `Name[args]`; None for any other type form."""
    m = _CLASS_NAME.match(text)
    if m is None:
        return None
    rest = text[m.end():]
    if rest and not (rest.startswith("[") and rest.endswith("]")):
        return None
    name = m.group(0)
    return None if name.rsplit(".", 1)[-1] in _NOT_A_CLASS else name


def parse_hover(first_line: str | None) -> HoverInfo:
    """Spec §5.4 H1 hover table; any other form is unknown."""
    raw = first_line or ""
    text = raw.strip()
    unknown = HoverInfo("unknown", (), raw)
    if not text:
        return unknown
    m = _HOVER_CLASS.match(text)
    if m:
        return HoverInfo("class_object", (m.group(1),), raw)
    m = _HOVER_ALIAS.fullmatch(text)
    if m:
        name = _class_name(m.group(2).strip())
        return HoverInfo("alias", (name,), raw) if name else unknown
    m = _HOVER_DECL.fullmatch(text)
    if m is None:
        return unknown
    written = m.group(2).strip()
    parts = _split_union(written)
    if len(parts) > 1:
        return HoverInfo("union", tuple(parts), raw)
    m = _SELF.fullmatch(written)
    if m:
        return HoverInfo("self", (m.group(1),), raw)
    m = _TYPE_OF.fullmatch(written)
    if m:
        inner = m.group(1).strip()
        if _SELF.fullmatch(inner):
            return HoverInfo("class_object", (inner,), raw)
        name = _class_name(inner)
        return HoverInfo("class_object", (name,), raw) if name else unknown
    if _class_name(written):
        return HoverInfo("instance", (written,), raw)
    return unknown


def _is_call(text: str) -> bool:
    try:
        return isinstance(ast.parse(text.strip(), mode="eval").body, ast.Call)
    except SyntaxError:
        return False


@dataclass
class _Scope:
    returns: list[ast.Return]
    calls: list[ast.Call]
    assigned: set[str]
    defs: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]]
    yields: bool


def _scope(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> _Scope:
    """Returns, calls, bound names, nested defs and yields of fn's own scope."""
    out = _Scope([], [], set(), {}, False)
    stack: list[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.defs.setdefault(node.name, []).append(node)
            stack.extend(node.decorator_list)
            stack.extend(node.args.defaults)
            stack.extend(d for d in node.args.kw_defaults if d is not None)
            continue
        if isinstance(node, ast.ClassDef):
            out.assigned.add(node.name)
            stack.extend(node.decorator_list)
            stack.extend(node.bases)
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, ast.Return):
            out.returns.append(node)
        elif isinstance(node, (ast.Yield, ast.YieldFrom)):
            out.yields = True
        elif isinstance(node, ast.Call):
            out.calls.append(node)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            out.assigned.add(node.id)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            out.assigned.update(node.names)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            out.assigned.update((a.asname or a.name).split(".")[0] for a in node.names)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _argument(fn: ast.FunctionDef | ast.AsyncFunctionDef, skip_first: bool) -> str | None:
    """Name of the parameter that receives the decorated object."""
    a = fn.args
    positional = list(a.posonlyargs) + list(a.args)
    if skip_first:
        positional = positional[1:]
    if not positional:
        return None
    without_default = len(positional) - len(a.defaults)
    if without_default != 1 or any(d is None for d in a.kw_defaults):
        return None
    return positional[0].arg


def _returns_only(scope: _Scope, fn: ast.FunctionDef | ast.AsyncFunctionDef,
                  name: str) -> bool:
    """Every return of fn returns `name`, and fn cannot fall off its end."""
    if not scope.returns or not isinstance(fn.body[-1], ast.Return):
        return False
    return all(isinstance(r.value, ast.Name) and r.value.id == name for r in scope.returns)


def _nested(scope: _Scope, fn: ast.FunctionDef | ast.AsyncFunctionDef
            ) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The single nested def that every return of fn returns."""
    if not scope.returns or not isinstance(fn.body[-1], ast.Return):
        return None
    names = {r.value.id for r in scope.returns if isinstance(r.value, ast.Name)}
    if len(names) != 1 or any(not isinstance(r.value, ast.Name) for r in scope.returns):
        return None
    name = names.pop()
    defs = scope.defs.get(name, [])
    if len(defs) != 1 or name in scope.assigned:
        return None
    return defs[0]


def _is_functools_wraps(func: ast.expr, bindings: dict) -> bool:
    """`wraps` / `functools.wraps` bound once, by an import of functools (C2 bindings)."""
    if "*" in bindings:
        return False
    if isinstance(func, ast.Name):
        entries = bindings.get(func.id, [])
        return (len(entries) == 1 and entries[0]["kind"] == "import"
                and entries[0]["from_module"] == "functools" and entries[0]["imported"] == "wraps")
    if isinstance(func, ast.Attribute) and func.attr == "wraps" and isinstance(func.value, ast.Name):
        entries = bindings.get(func.value.id, [])
        return (len(entries) == 1 and entries[0]["kind"] == "import"
                and entries[0]["module"] == "functools")
    return False


def _is_wraps(node: ast.expr, arg: str, bindings: dict) -> bool:
    return (isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords
            and isinstance(node.args[0], ast.Name) and node.args[0].id == arg
            and _is_functools_wraps(node.func, bindings))


def _param_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    a = fn.args
    names = [p.arg for p in a.posonlyargs + a.args + a.kwonlyargs]
    names += [p.arg for p in (a.vararg, a.kwarg) if p is not None]
    return set(names)


def _nonlocal_rebind(fn: ast.FunctionDef | ast.AsyncFunctionDef, arg: str) -> bool:
    """A `nonlocal arg` anywhere inside fn, at any nesting depth."""
    return any(isinstance(n, ast.Nonlocal) and arg in n.names for n in ast.walk(fn))


def _direct_kind(fn: ast.FunctionDef | ast.AsyncFunctionDef, skip_first: bool,
                 bindings: dict) -> str | None:
    """"identity" (returns its argument) or "wrapper" (returns a def that calls it).

    Async and generator functions never qualify: calling them returns a
    coroutine or generator, not the decorated function.
    """
    arg = _argument(fn, skip_first)
    if arg is None or isinstance(fn, ast.AsyncFunctionDef):
        return None
    scope = _scope(fn)
    if scope.yields or arg in scope.assigned or _nonlocal_rebind(fn, arg):
        return None
    if _returns_only(scope, fn, arg):
        return "identity"
    inner = _nested(scope, fn)
    if inner is None or isinstance(inner, ast.AsyncFunctionDef) or arg in _param_names(inner):
        return None
    if not all(_is_wraps(d, arg, bindings) for d in inner.decorator_list):
        return None
    inner_scope = _scope(inner)
    if inner_scope.yields or arg in inner_scope.assigned:
        return None
    calls_arg = any(isinstance(c.func, ast.Name) and c.func.id == arg for c in inner_scope.calls)
    return "wrapper" if calls_arg else None


def decorator_kind(decls: DeclIndex, target: Target, called: bool) -> str | None:
    """Static shape of an in-repo decorator (spec §5.4 H4): identity|wrapper|None.

    called: the decorator is written as a call (`@retry(3)`), so the target
    must be a factory whose returned nested decorator has one of the shapes.
    """
    if target.kind != "method" or target.repo is not None:
        return None
    member = decls.member(target.relpath, target.qualname)
    tree = decls.parsed(target.relpath)
    rec = decls.file(target.relpath)
    if member is None or tree is None or rec is None:
        return None
    if member["is_async"] or member["is_generator"]:
        return None
    name = member.get("name") or target.qualname.rsplit(".", 1)[-1]
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
               and n.lineno == target.line and n.name == name), None)
    if fn is None:
        return None
    kind = member.get("member_kind")
    own = [d for d in fn.decorator_list
           if not (isinstance(d, ast.Name) and d.id in ("staticmethod", "classmethod"))]
    if own:
        return None
    skip_first = kind in ("method", "classmethod")
    if not called:
        return _direct_kind(fn, skip_first, rec["bindings"])
    scope = _scope(fn)
    if isinstance(fn, ast.AsyncFunctionDef) or scope.yields:
        return None
    inner = _nested(scope, fn)
    if inner is None or inner.decorator_list:
        return None
    return _direct_kind(inner, False, rec["bindings"])


@dataclass(frozen=True)
class ClassRef:
    in_repo: bool
    qualname: str                 # in-repo class qualname, or external fq name ("" = unresolved)
    relpath: str | None = None
    dist: str | None = None


@dataclass(frozen=True)
class Lookup:
    result: str                   # DEF|SYNTH|UNKNOWN|NOT_FOUND
    owner: ClassRef | None = None
    member_qualname: str | None = None


_OBJECT_REF = ClassRef(False, OBJECT)


def _key(ref: ClassRef) -> tuple:
    return ("in", ref.relpath, ref.qualname) if ref.in_repo else ("ext", ref.qualname)


def _dataclass_flags(text: str) -> dict[str, bool | None]:
    """init/eq/order of a dataclass decorator; None = not a literal bool."""
    flags: dict[str, bool | None] = {"init": True, "eq": True, "order": False}
    try:
        node = ast.parse(text.strip(), mode="eval").body
    except SyntaxError:
        return {k: None for k in flags}
    if isinstance(node, ast.Call):
        if node.args:
            return {k: None for k in flags}
        for kw in node.keywords:
            if kw.arg is None:
                return {k: None for k in flags}
            if kw.arg in flags:
                value = kw.value
                ok = isinstance(value, ast.Constant) and isinstance(value.value, bool)
                flags[kw.arg] = value.value if ok else None
    return flags


def _static_base(text: str) -> bool:
    """A dotted name, optionally with one trailing subscript (`Generic[T]`)."""
    m = _CLASS_NAME.match(text)
    if m is None:
        return False
    rest = text[m.end():]
    if not rest:
        return True
    if not rest.startswith("["):
        return False
    depth = 0
    for i, ch in enumerate(rest):
        depth += (ch == "[") - (ch == "]")
        if depth == 0:
            return i == len(rest) - 1
    return False


def _c3_merge(seqs: list[list[tuple]]) -> list[tuple] | None:
    seqs = [list(s) for s in seqs if s]
    out: list[tuple] = []
    while seqs:
        head = None
        for s in seqs:
            if not any(s[0] in t[1:] for t in seqs):
                head = s[0]
                break
        if head is None:
            return None
        out.append(head)
        seqs = [t[1:] if t[0] == head else t for t in seqs]
        seqs = [t for t in seqs if t]
    return out


class ClassModel:
    """Class hierarchy of this repo with opaque external classes (spec §5.4 H2, H3).

    bases and metaclasses come from resolved `base` sites and `metaclass=`
    keywords, keyed by (relpath, class qualname). An unresolved base is
    ClassRef(in_repo=False, qualname=""). class_decorators holds the
    resolved class decorators in entity order: Target (in-repo), str
    (external fq name) or None (unresolved).
    """

    def __init__(self, decls: DeclIndex,
                 bases: dict[tuple[str, str], list[ClassRef]],
                 metaclasses: dict[tuple[str, str], ClassRef | None],
                 class_decorators: dict[tuple[str, str], list[Target | str | None]] | None = None
                 ) -> None:
        self._decls = decls
        self._bases = {k: list(v) for k, v in bases.items()}
        self._metas = dict(metaclasses)
        self._decos = dict(class_decorators or {})
        self._mro: dict[tuple, list[ClassRef] | None] = {}
        self._lookups: dict[tuple, Lookup] = {}
        self._deco_info: dict[tuple, tuple[dict | None, bool] | None] = {}
        self._children: dict[tuple, list[ClassRef]] | None = None
        self._complete: bool | None = None

    def ref(self, relpath: str, qualname: str) -> ClassRef:
        return ClassRef(True, qualname, relpath)

    def _canon(self, ref: ClassRef) -> ClassRef:
        return ClassRef(True, ref.qualname, ref.relpath) if ref.in_repo else ref

    def mro(self, cls: ClassRef) -> list[ClassRef] | None:
        key = _key(cls)
        if key in self._mro:
            return self._mro[key]
        self._mro[key] = None            # a cycle reads as an unknown MRO
        result = self._linearize(self._canon(cls))
        self._mro[key] = result
        return result

    def _linearize(self, cls: ClassRef) -> list[ClassRef] | None:
        if not cls.in_repo:
            return [_OBJECT_REF] if cls.qualname == OBJECT else [cls, _OBJECT_REF]
        rec = self._decls.cls(cls.relpath, cls.qualname)
        if rec is None:
            return None
        if rec["variants_differ"]:          # merged variants disagree on the bases: a leaf
            return [cls, _OBJECT_REF]
        written = rec["bases"]
        bases = self._bases.get((cls.relpath, cls.qualname))
        if bases is None:
            if written:
                return None
            bases = []
        if len(bases) != len(written):
            return None
        seqs: list[list[tuple]] = []
        refs: dict[tuple, ClassRef] = {_key(cls): cls, _key(_OBJECT_REF): _OBJECT_REF}
        heads: list[tuple] = []
        for i, b in enumerate(bases):
            if not b.in_repo and not b.qualname:
                k = ("unresolved", cls.relpath, cls.qualname, i)
                refs[k] = b
                seqs.append([k, _key(_OBJECT_REF)])
                heads.append(k)
                continue
            line = self.mro(b)
            if line is None:
                return None
            for r in line:
                refs.setdefault(_key(r), r)
            seqs.append([_key(r) for r in line])
            heads.append(_key(self._canon(b)))
        seqs.append(heads)
        merged = _c3_merge(seqs) if bases else [_key(_OBJECT_REF)]
        if merged is None:
            return None
        return [cls] + [refs[k] for k in merged]

    def _class_rec(self, ref: ClassRef) -> dict | None:
        return self._decls.cls(ref.relpath, ref.qualname) if ref.in_repo else None

    def _decorations(self, ref: ClassRef, rec: dict) -> tuple[dict | None, bool] | None:
        """(dataclass flags or None, total_ordering) of a class; None if a decorator is unknown."""
        key = (ref.relpath, ref.qualname)
        if key not in self._deco_info:
            self._deco_info[key] = self._read_decorations(ref, rec)
        return self._deco_info[key]

    def _read_decorations(self, ref: ClassRef, rec: dict) -> tuple[dict | None, bool] | None:
        written = rec["class_decorators"]
        if not written:
            return None, False
        resolved = self._decos.get((ref.relpath, ref.qualname))
        if resolved is None or len(resolved) != len(written):
            return None
        flags: dict | None = None
        ordering = False
        for deco, r in zip(written, resolved):
            if isinstance(r, str):
                if r not in ALLOWED_CLASS_DECORATORS:
                    return None
                if r == "dataclasses.dataclass":
                    flags = _dataclass_flags(deco.get("text", ""))
                elif r == "functools.total_ordering":
                    ordering = True
            elif isinstance(r, Target):
                if decorator_kind(self._decls, r, _is_call(deco.get("text", ""))) != "identity":
                    return None
            else:
                return None
        return flags, ordering

    def _direct_member(self, ref: ClassRef, rec: dict, name: str) -> dict | None:
        q = ref.qualname
        wanted = (f"{q}.{name}", f"{q}.{name}{{get}}", f"{q}.{name}{{set}}", f"{q}.{name}{{del}}")
        found = {m["qualname"]: m for m in rec["members"] if m["qualname"] in wanted}
        return next((found[w] for w in wanted if w in found), None)

    def lookup(self, cls: ClassRef, name: str) -> Lookup:
        """H2 lookup. A private name (`__x`, not a dunder) is UNKNOWN: CPython stores it
        mangled (`_C__x`) while entities record it as written."""
        key = (_key(cls), name)
        if key not in self._lookups:
            order = self.mro(cls)
            private = name.startswith("__") and not name.endswith("__")
            self._lookups[key] = (Lookup("UNKNOWN") if order is None or private
                                  else self._walk(order, name))
        return self._lookups[key]

    def _walk(self, order: list[ClassRef], name: str) -> Lookup:
        for i, k in enumerate(order):
            if not k.in_repo:
                if k.qualname == OBJECT:
                    return Lookup("NOT_FOUND")
                if k.qualname in TRANSPARENT_OPAQUE:
                    continue
                return Lookup("UNKNOWN", owner=k)
            rec = self._class_rec(k)
            deco = self._decorations(k, rec) if rec is not None else None
            if rec is None or deco is None or rec["variants_differ"]:
                return Lookup("UNKNOWN", owner=k)
            if name in rec["assigned"]:
                return Lookup("UNKNOWN", owner=k)
            member = self._direct_member(k, rec, name)
            if member is not None:
                return Lookup("DEF", owner=k, member_qualname=member["qualname"])
            if name in rec["defines"]:
                return Lookup("UNKNOWN", owner=k)
            flags, ordering = deco
            if flags is not None:
                flag = {"__init__": "init", "__eq__": "eq"}.get(
                    name, "order" if name in ORDERING else None)
                if flag is not None and flags[flag] is None:
                    return Lookup("UNKNOWN", owner=k)
                if flag is not None and flags[flag]:
                    return Lookup("SYNTH", owner=k)
            if ordering and name in ORDERING:
                rest = self._walk(order[i + 1:], name)
                return rest if rest.result != "NOT_FOUND" else Lookup("SYNTH", owner=k)
        return Lookup("NOT_FOUND")


    def _standard_metaclass(self, ref: ClassRef, rec: dict) -> bool:
        if not rec["metaclass"]:
            return True
        meta = self._metas.get((ref.relpath, ref.qualname))
        if meta is None:
            return False
        if not meta.in_repo:
            return meta.qualname in STANDARD_METACLASSES
        order = self.mro(meta)
        if order is None:
            return False
        for k in order:
            if not k.in_repo:
                if k.qualname in STANDARD_METACLASSES or k.qualname == OBJECT:
                    continue
                return False
            mrec = self._class_rec(k)
            if (mrec is None or "__call__" in mrec["defines"]
                    or mrec["metaclass"] or self._decorations(k, mrec) is None):
                return False
        return True

    def h3_preconditions(self, cls: ClassRef) -> bool:
        """Spec §5.4 H3 conditions 1-3: standard metaclasses, no metaclass __call__, no __new__."""
        order = self.mro(cls)
        if order is None:
            return False
        for k in order:
            if not k.in_repo:
                if k.qualname not in STANDARD_METACLASS_BASES:
                    return False
                continue
            rec = self._class_rec(k)
            if rec is None or rec["variants_differ"] or self._decorations(k, rec) is None:
                return False
            if "__new__" in rec["defines"] or not self._standard_metaclass(k, rec):
                return False
        return True

    def constructor_target(self, cls: ClassRef) -> Lookup:
        """The __init__ that `C(...)` runs: DEF only when H3 holds (spec §5.4 H3)."""
        if not cls.in_repo or not self.h3_preconditions(cls):
            return Lookup("UNKNOWN")
        return self.lookup(cls, "__init__")

    def subclasses(self, cls: ClassRef) -> list[ClassRef]:
        """Every in-repo class below cls (transitive), from resolved base sites."""
        if self._children is None:
            self._children = {}
            for (relpath, qualname), bases in sorted(self._bases.items()):
                child = ClassRef(True, qualname, relpath)
                for b in bases:
                    if b.in_repo or b.qualname:
                        self._children.setdefault(_key(b), []).append(child)
        out: list[ClassRef] = []
        seen = {_key(cls)}
        pending = [_key(cls)]
        while pending:
            for child in self._children.get(pending.pop(), []):
                if _key(child) not in seen:
                    seen.add(_key(child))
                    out.append(child)
                    pending.append(_key(child))
        return sorted(out, key=lambda r: (r.relpath or "", r.qualname))

    def subclasses_complete(self, cls: ClassRef) -> bool:
        """False when some in-repo class could subclass cls unseen by the index (C6).

        That is a class with a base written as a call or other non-name
        expression, or a base pyright did not resolve whose first name is not
        bound by a single import of a module outside the repo. The answer is
        the same for every cls.
        """
        if self._complete is None:
            self._complete = all(
                self._bases_known(rel, c) for rel in self._decls.relpaths()
                for c in self._decls.file(rel)["classes"] if c["kind"] != "module")
        return self._complete

    def _bases_known(self, relpath: str, rec: dict) -> bool:
        if rec["variants_differ"]:
            return False
        written = rec["bases"]
        resolved = self._bases.get((relpath, rec["qualname"]))
        if resolved is not None and len(resolved) != len(written):
            resolved = None
        bindings = self._decls.file(relpath)["bindings"]
        for i, base in enumerate(written):
            text = base["text"].strip()
            if not _static_base(text):
                return False
            ref = resolved[i] if resolved is not None else None
            if (ref is None or (not ref.in_repo and not ref.qualname)) and \
                    not self._external_import(text, bindings):
                return False
        return True

    def _external_import(self, text: str, bindings: dict) -> bool:
        """The base's first name is bound once, by an import of a module outside the repo."""
        entries = bindings.get(text.split(".", 1)[0].split("[", 1)[0], [])
        if "*" in bindings or len(entries) != 1 or entries[0]["kind"] != "import":
            return False
        module = entries[0]["module"] or entries[0]["from_module"]
        imported = entries[0]["imported"]
        if module is None or self._decls.has_module(module):
            return False
        return not (imported and self._decls.has_module(f"{module}.{imported}"))

    def is_protocol(self, cls: ClassRef) -> bool:
        """Protocol is a direct base (Python semantics); subclasses are not protocols."""
        if not cls.in_repo:
            return cls.qualname in PROTOCOL_BASES
        bases = self._bases.get((cls.relpath, cls.qualname), [])
        if any(not b.in_repo and b.qualname in PROTOCOL_BASES for b in bases):
            return True
        rec = self._class_rec(cls)
        return rec is not None and rec["kind"] == "protocol"

    def _certain_abc(self, order: list[ClassRef]) -> bool:
        for k in order:
            if not k.in_repo and k.qualname == "abc.ABC":
                return True
            if k.in_repo:
                meta = self._metas.get((k.relpath, k.qualname))
                if meta is not None and not meta.in_repo and meta.qualname == "abc.ABCMeta":
                    return True
        return False

    def is_concrete(self, cls: ClassRef) -> bool:
        """False only when cls is a Protocol or certainly keeps an abstract member."""
        if self.is_protocol(cls):
            return False
        order = self.mro(cls)
        if order is None or not self._certain_abc(order) or any(
                (self._class_rec(k) or {}).get("variants_differ") for k in order):
            return True
        names: set[str] = set()
        for k in order:
            rec = self._class_rec(k)
            for m in (rec or {}).get("members", []):
                if m.get("is_abstract") and self._direct_member(k, rec, m.get("name", "")) is m:
                    names.add(m["name"])
        for name in sorted(names):
            found = self.lookup(cls, name)
            if found.result == "DEF" and found.owner is not None:
                m = self._decls.member(found.owner.relpath, found.member_qualname or "")
                if m is not None and m.get("is_abstract"):
                    return False
        return True


def _property_accessor(deco: dict, relpath: str, decls: DeclIndex,
                       resolve_decorator: Callable[[dict], Target | str | None]) -> bool:
    """`@p.setter` / `@p.getter` / `@p.deleter` on an accessor of property p.

    pyright returns no definition for these attributes (probed), so they are
    accepted from the entities: the decorated member is that accessor and
    the class's getter carries a transparent `property`.
    """
    m = _ACCESSOR.fullmatch(str(deco.get("text", "")).strip())
    rec = decls.file(relpath)
    if m is None or rec is None:
        return False
    prop, part = m.group(1), m.group(2)
    for c in rec.get("classes", []):
        for member in c.get("members", []):
            if not any(d.get("line") == deco.get("line") and d.get("col") == deco.get("col")
                       for d in member.get("decorators", [])):
                continue
            if member.get("member_kind") != _ACCESSOR_KIND[part] or member.get("name") != prop:
                return False
            getter = decls.member(relpath, f"{c['qualname']}.{prop}{{get}}")
            if getter is None:
                return False
            return any(resolve_decorator(d) == "builtins.property"
                       for d in getter.get("decorators", []))
    return False


def transparent(decorators: list[dict], relpath: str, decls: DeclIndex,
                resolve_decorator: Callable[[dict], Target | str | None]) -> bool:
    """H4: True only if every decorator lets the function body run when called."""
    for deco in decorators:
        resolved = resolve_decorator(deco)
        if isinstance(resolved, str):
            if resolved in TRANSPARENT_DECORATORS:
                continue
            return False
        if isinstance(resolved, Target):
            kind = decorator_kind(decls, resolved, _is_call(str(deco.get("text", ""))))
            if kind in ("identity", "wrapper"):
                continue
            return False
        if _property_accessor(deco, relpath, decls, resolve_decorator):
            continue
        return False
    return True


def _members(file_record: dict) -> list[dict]:
    return [m for c in file_record.get("classes", []) for m in c.get("members", [])]


def _parent_function(qualname: str, members: dict[str, dict]) -> dict | None:
    """Enclosing function scope of a member; class scopes are skipped (Python rules)."""
    if ".<locals>." not in qualname:
        return None
    return members.get(qualname.rsplit(".<locals>.", 1)[0])


def single_binding(name: str, scope_member: dict, file_record: dict,
                   definition_count: int, *, class_body: str | None = None) -> bool:
    """H5 (spec §5.4): name has exactly one binding in its scope.

    scope_member is the member where the name is used (or bound); the walk
    goes out through enclosing function scopes to the module.
    definition_count is the number of distinct raw locations pyright returned
    at the use site, before normalize_locations(). class_body is the use
    site's `class_body` (C2): a use inside a class body that binds the name
    sees that class-level binding instead.
    """
    if definition_count != 1:
        return False
    if class_body is not None:
        body = next((c for c in file_record["classes"] if c["qualname"] == class_body), None)
        if body is None or name in body["defines"] or name in body["assigned"]:
            return False
    members = _members(file_record)
    by_qualname = {m["qualname"]: m for m in members}
    scope: dict | None = scope_member
    while scope is not None and scope.get("member_kind") != "module_body":
        if name in scope.get("local_names", ()):
            if name not in scope.get("single_bindings", {}):
                return False
            inner = scope["qualname"] + ".<locals>."
            return not any(m["qualname"].startswith(inner) and name in m.get("local_names", ())
                           for m in members)
        scope = _parent_function(scope["qualname"], by_qualname)
    bindings = file_record.get("bindings", {})
    if len(bindings.get(name, [])) != 1 or "*" in bindings:
        return False
    return not any(m.get("member_kind") != "module_body" and name in m.get("local_names", ())
                   for m in members)


@dataclass(frozen=True)
class InstanceType:
    kind: str                     # one|union|class_object|unknown
    classes: tuple[ClassRef, ...] = ()
    fixed_alias: bool = False     # (type) X = C with H5 true (R1 path)


_UNKNOWN = InstanceType("unknown")


async def _ask(awaitable, default):
    try:
        return await awaitable
    except (LspTimeout, LspError):
        return default


def _enclosing_class(decls: DeclIndex, relpath: str, line: int, name: str) -> ClassRef | None:
    for rec in decls.enclosing_classes(relpath, line):
        if rec.get("name") == name:
            return ClassRef(True, rec["qualname"], relpath)
    return None


def _ref_for(c, decls: DeclIndex, ctx: ClassifyContext) -> ClassRef | None:
    """ClassRef of a classified typeDefinition location; None when it is not a class."""
    if c.kind == "in-repo":
        hit = decls.at(c.relpath, c.line0, c.col0)
        if hit is None or hit.kind != "class":
            return None
        return ClassRef(True, hit.qualname, hit.relpath)
    if c.kind in ("builtin", "stdlib", "stub", "installed"):
        name = external_fq(c, ctx)
        return ClassRef(False, name, dist=c.dist) if name else None
    return None


async def _type_classes(session, path: str, line0: int, col0: int, decls: DeclIndex,
                        ctx: ClassifyContext) -> tuple[list[ClassRef], bool]:
    """Classes typeDefinition names at a position, and whether every location was a class."""
    locs = await _ask(session.type_definition(path, line0, col0), [])
    refs: list[ClassRef] = []
    clean = bool(locs)
    for loc in normalize_locations(locs, decls, ctx):
        ref = _ref_for(classify(loc, ctx), decls, ctx)
        if ref is None:
            clean = False
            continue
        if ref not in refs:
            refs.append(ref)
    return refs, clean


def _call_site(file_record: dict, line: int, col: int) -> dict | None:
    for c in file_record["classes"]:
        for m in c["members"]:
            for site in m["sites"]:
                if site["kind"] == "call" and site["line"] == line and site["col"] == col:
                    return site
    return None


async def _alias_fixed(session, path: str, operand: dict, relpath: str, decls: DeclIndex,
                       ctx: ClassifyContext) -> bool:
    """H5 for a plain-name alias bound in the same file, used by a call site."""
    if operand.get("shape") != "name":
        return False
    line0, col0 = operand["line"] - 1, operand["col"]
    raw = await _ask(session.definition(path, line0, col0), [])
    count = len(set(raw))
    if count != 1:
        return False
    c = classify(raw[0], ctx)
    if c.kind != "in-repo" or c.relpath != relpath:
        return False
    hit = decls.at(relpath, c.line0, c.col0)
    rec = decls.file(relpath)
    site = _call_site(rec, operand["line"], operand["col"]) if rec is not None else None
    if hit is None or hit.kind != "value" or site is None:
        return False
    scope = decls.member(relpath, hit.qualname)
    return scope is not None and single_binding(operand["text"], scope, rec, count,
                                                class_body=site["class_body"])


async def instance_type(session: "PyrightSession", path: str, operand: dict,
                        relpath: str, decls: DeclIndex, model: ClassModel,
                        ctx: ClassifyContext) -> InstanceType:
    """H1: the class of an operand's value, only when certainly known (spec §5.4).

    operand: C2 operand dict {"role", "shape", "text", "line", "col"}, where
    line/col (1-based line, 0-based UTF-16 col) is the hover position.
    """
    shape = operand.get("shape")
    if shape not in ("call", "name", "attribute_chain") or operand.get("line") is None:
        return _UNKNOWN
    line0, col0 = operand["line"] - 1, operand["col"]
    if shape == "call":
        locs = normalize_locations(await _ask(session.definition(path, line0, col0), []),
                                   decls, ctx)
        if len(locs) != 1:
            return _UNKNOWN
        ref = _ref_for(classify(locs[0], ctx), decls, ctx)
        if ref is None or not ref.in_repo or model.is_protocol(ref):
            return _UNKNOWN
        return InstanceType("one", (ref,)) if model.h3_preconditions(ref) else _UNKNOWN
    info = parse_hover(await _ask(session.hover(path, line0, col0), None))
    if info.kind == "self" or (info.kind == "class_object" and info.types[0].startswith("Self@")):
        ref = _enclosing_class(decls, relpath, operand["line"], info.types[0].split("@", 1)[-1])
        if ref is None or model.is_protocol(ref):
            return _UNKNOWN
        return InstanceType("one" if info.kind == "self" else "class_object", (ref,))
    if info.kind not in ("instance", "union", "class_object", "alias"):
        return _UNKNOWN
    if info.kind == "union" and any(_TYPE_OF.fullmatch(t) for t in info.types):
        return _UNKNOWN
    refs, clean = await _type_classes(session, path, line0, col0, decls, ctx)
    if info.kind == "union":
        local = tuple(r for r in refs if r.in_repo and not model.is_protocol(r))
        return InstanceType("union", local) if local else _UNKNOWN
    if len(refs) != 1 or not clean:
        return _UNKNOWN
    ref = refs[0]
    if info.kind == "instance":
        written = info.types[0].split("[", 1)[0].rsplit(".", 1)[-1]
        if not ref.in_repo or ref.qualname.rsplit(".", 1)[-1] != written:
            return _UNKNOWN
        return _UNKNOWN if model.is_protocol(ref) else InstanceType("one", (ref,))
    if model.is_protocol(ref):
        return _UNKNOWN
    fixed = info.kind == "alias" and await _alias_fixed(session, path, operand, relpath,
                                                        decls, ctx)
    return InstanceType("class_object", (ref,), fixed_alias=fixed)
