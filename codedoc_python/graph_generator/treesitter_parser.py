"""Python extractor for codedoc_python (Phase 1.5).

``parse_entities`` turns one decoded source file into the entities.json v1
FileRecord (spec §4, master plan C2). ``scan_definitions`` is the cheap first
pass whose union over all files becomes ``SiteFilters``. ``qualname_at`` names
the declaration at a position (for files pyright points into), and
``chunk_by_structure`` splits a file for Gemini.

Positions are 1-based lines and 0-based UTF-16 columns of the decoded text.
Lines are counted the way CPython counts them: ``\\n``, ``\\r\\n`` and ``\\r``
end a line and a form feed does not, so the text is parsed with its line
endings normalized to ``\\n``. In a file with syntax errors, everything from
the first error line on is an error region (spec amendment A4): definitions
there are omitted and counted, and sites there carry ``error_region``.
"""

from __future__ import annotations

import ast
import bisect
import re
import warnings
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Any, Callable

import tree_sitter as ts
import tree_sitter_python as tspython

_PARSER = ts.Parser(ts.Language(tspython.language()))

# Written to the entities.json header. Bump it whenever parse_entities gives a
# different record for the same input; a store of another revision is
# extracted again (master C2).
EXTRACTOR_REVISION = 1

# Receiver, operand, dotted and right-hand-side texts are capped so that a
# long literal does not bloat entities.json. Decorator and base texts are not.
_TEXT_MAX = 200
# A combined if-chain condition longer than this (a long elif chain) is
# recorded as None, which consumers treat as undecidable.
_CONDITION_MAX = 1000


# ===================================================================
# Decoding and positions
# ===================================================================

_BOM = b"\xef\xbb\xbf"
_COOKIE = re.compile(rb"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)")
_BLANK_OR_COMMENT = re.compile(rb"^[ \t\f]*(?:#|$)")
_LINE_BREAK = re.compile(rb"\r\n|\r|\n")


def _coding_cookie(raw: bytes) -> str | None:
    """Codec named by a PEP 263 cookie on line 1, or on line 2 after a blank or comment line."""
    for index, line in enumerate(_LINE_BREAK.split(raw, maxsplit=2)[:2]):
        match = _COOKIE.match(line)
        if match:
            return match.group(1).decode("ascii")
        if index == 0 and not _BLANK_OR_COMMENT.match(line):
            return None
    return None


def _normal_codec(name: str) -> str:
    """CPython's get_normal_name: spellings of utf-8 and latin-1 collapse to one name."""
    enc = name[:12].lower().replace("_", "-")
    if enc == "utf-8" or enc.startswith("utf-8-"):
        return "utf-8"
    if enc in ("latin-1", "iso-8859-1", "iso-latin-1") or enc.startswith(
            ("latin-1-", "iso-8859-1-", "iso-latin-1-")):
        return "iso-8859-1"
    return name


def decode_source(raw: bytes) -> str:
    """Decode source bytes the way CPython picks the encoding (PEP 263), then cp932.

    A UTF-8 BOM wins and is stripped. Otherwise a coding cookie in the first
    two lines names the codec; a cookie naming an unknown codec, or one that
    does not decode the bytes, is ignored. Then strict UTF-8, then cp932
    (Shift-JIS files saved on Windows). The last resort is UTF-8 with
    replacement characters, so every file yields text.
    """
    if raw.startswith(_BOM):
        return raw[len(_BOM):].decode("utf-8", errors="replace")
    cookie = _coding_cookie(raw)
    if cookie:
        try:
            return raw.decode(_normal_codec(cookie))
        except (LookupError, ValueError):
            pass
    for codec in ("utf-8", "cp932"):
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", errors="replace")


class _Source:
    """One parsed file: the text with \\n line endings, its UTF-8 bytes and the tree."""

    def __init__(self, content: str) -> None:
        self.text = content.replace("\r\n", "\n").replace("\r", "\n")
        self.data = self.text.encode("utf-8", errors="surrogatepass")
        self.lines = self.data.split(b"\n")
        self.ascii = [line.isascii() for line in self.lines]
        self.tree = _PARSER.parse(self.data)

    def col(self, point: ts.Point) -> int:
        """0-based UTF-16 column of a tree-sitter point (whose column counts bytes)."""
        row, byte_col = point
        if self.ascii[row]:
            return byte_col
        prefix = self.lines[row][:byte_col].decode("utf-8", errors="replace")
        return len(prefix.encode("utf-16-le", errors="surrogatepass")) // 2

    def pos(self, node: ts.Node) -> tuple[int, int]:
        """(1-based line, UTF-16 column) of a node's start."""
        return node.start_point.row + 1, self.col(node.start_point)

    def span(self, node: ts.Node) -> list[int]:
        """[start_line, start_col, end_line, end_col] of a node."""
        return [node.start_point.row + 1, self.col(node.start_point),
                node.end_point.row + 1, self.col(node.end_point)]

    def end_line(self, node: ts.Node) -> int:
        """1-based last line of a node."""
        return node.end_point.row + 1

    def text_of(self, node: ts.Node) -> str:
        return self.data[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def line_count(self) -> int:
        n = len(self.lines) - (1 if self.text.endswith("\n") else 0)
        return max(1, n)


# ===================================================================
# Syntax helpers
# ===================================================================


def _unparen(node: ts.Node | None) -> ts.Node | None:
    """The expression inside redundant parentheses."""
    while node is not None and node.type == "parenthesized_expression":
        inner = [c for c in node.named_children if c.type != "comment"]
        if len(inner) != 1:
            break
        node = inner[0]
    return node


def _chain(node: ts.Node | None) -> list[ts.Node] | None:
    """Identifiers of a name or attribute chain (``a``, ``a.b.c``), else None."""
    parts: list[ts.Node] = []
    node = _unparen(node)
    while node is not None and node.type == "attribute":
        attr = node.child_by_field_name("attribute")
        if attr is None:
            return None
        parts.append(attr)
        node = _unparen(node.child_by_field_name("object"))
    if node is None or node.type != "identifier":
        return None
    parts.append(node)
    parts.reverse()
    return parts


def _anchor(node: ts.Node | None) -> ts.Node | None:
    """Token pyright is asked about for a callee or base: the last name of a
    name, an attribute, or a subscripted name or attribute; else None."""
    node = _unparen(node)
    if node is not None and node.type == "subscript":
        node = _unparen(node.child_by_field_name("value"))
    if node is None:
        return None
    if node.type == "identifier":
        return node
    if node.type == "attribute":
        return node.child_by_field_name("attribute")
    return None


def _last_name(dotted: str) -> str:
    """'typing.Protocol[T]' -> 'Protocol'."""
    return dotted.split("[", 1)[0].rsplit(".", 1)[-1].strip()


def _is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


# ===================================================================
# Records and scopes
# ===================================================================


@dataclass(frozen=True)
class _Block:
    """A conditional block inside one scope's own code (spec §5.7 G3)."""
    id: str                       # "if@30:0", "try@12", "except@12:0", "for@40", ...
    kind: str                     # if|try|loop|with|match
    condition: str | None = None  # if-chain condition of this branch; None for other kinds
    type_checking: bool = False   # the true branch of `if TYPE_CHECKING:`


@dataclass
class _Scope:
    kind: str                     # module|class|function|lambda
    qualname: str                 # "" for the module
    owner: dict                   # class record that owns members created inside
    member: dict | None           # member record (module, function, lambda scopes)
    cls: dict | None              # class record (class scopes)
    parent: "_Scope | None"
    detached: bool = False        # an omitted definition: its records are not output
    params: frozenset[str] = frozenset()  # parameter names (function, lambda scopes)
    self_name: str | None = None  # first parameter of a non-static method
    self_of: dict | None = None   # class record whose instances `self_name` holds
    redirect: dict[str, "_Scope"] = field(default_factory=dict)  # class body: global/nonlocal names


@dataclass(frozen=True)
class _Ctx:
    member: dict                  # member that runs this code (yields, comprehension names)
    binder: _Scope                # scope that receives name bindings
    blocks: tuple[_Block, ...] = ()
    annotation: bool = False
    type_checking: bool = False   # inside a TYPE_CHECKING-only branch, at any depth
    error: bool = False           # sites here lie in an error region
    in_error: bool = False        # inside a tree-sitter ERROR node: only site observers run
    sink: dict | None = None      # member that receives the sites when `member` is omitted

    def push(self, block: _Block) -> "_Ctx":
        return replace(self, blocks=self.blocks + (block,),
                       type_checking=self.type_checking or block.type_checking)

    def enter(self, member: dict, binder: _Scope, sink: dict | None = None) -> "_Ctx":
        """Context of a def or lambda body: no enclosing blocks, flags inherited."""
        return _Ctx(member, binder, (), False, self.type_checking, self.error, False, sink)


@dataclass(frozen=True)
class _Decorator:
    text: str                     # expression without '@'
    callee: str                   # 'functools.lru_cache' for '@functools.lru_cache(1)'
    anchor: ts.Node | None        # callee token; None for other shapes
    node: ts.Node                 # the expression

    @property
    def last(self) -> str:
        return _last_name(self.callee)


def _new_member(name: str, qualname: str, kind: str, start: int, end: int) -> dict:
    return {"name": name, "qualname": qualname, "member_kind": kind, "decorators": [],
            "is_async": False, "is_generator": False, "is_abstract": False, "overloads": 0,
            "params": [],
            "returns": None, "name_ranges": [], "definitions": 0,
            "start_line": start, "end_line": end, "sites": [], "local_names": [],
            "single_bindings": {}}


def _new_class(name: str, qualname: str, kind: str, start: int, end: int) -> dict:
    return {"name": name, "qualname": qualname, "kind": kind, "class_decorators": [],
            "bases": [], "metaclass": None, "defines": [], "assigned": [],
            "instance_attrs": [], "name_ranges": [], "definitions": 0,
            "variants_differ": False, "start_line": start, "end_line": end, "members": []}


def _class_variant(kind: str, bases: list[dict], decorators: list[dict],
                   metaclass: dict | None) -> tuple:
    """What must agree between merged definitions of one class (master C2 `variants_differ`)."""
    return (kind, [b["text"] for b in bases], [d["text"] for d in decorators],
            metaclass["text"] if metaclass else None)


_PROPERTY_ACCESSORS = {"setter": ("property_set", "{set}"),
                       "getter": ("property_get", "{get}"),
                       "deleter": ("property_del", "{del}")}
_ABSTRACT_DECORATORS = frozenset({"abstractmethod", "abstractproperty",
                                  "abstractclassmethod", "abstractstaticmethod"})
_ENUM_BASES = frozenset({"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag", "ReprEnum"})


def _member_kind(decorators: list[_Decorator], in_class: bool) -> tuple[str, str]:
    """(member_kind, qualname suffix) of a def from its decorators (spec §4.4)."""
    if not in_class:
        return "function", ""
    for dec in decorators:
        head, _, tail = dec.callee.rpartition(".")
        if tail in _PROPERTY_ACCESSORS and head and all(
                part.isidentifier() for part in head.split(".")):
            return _PROPERTY_ACCESSORS[tail]
    lasts = {dec.last for dec in decorators}
    if lasts & {"property", "abstractproperty"}:
        return "property_get", "{get}"
    if "staticmethod" in lasts:
        return "staticmethod", ""
    if "classmethod" in lasts:
        return "classmethod", ""
    return "method", ""


def _class_kind(name: str, base_names: set[str], decorator_names: set[str],
                metaclass: str | None) -> str:
    """Syntactic class kind from bases, decorators and metaclass (master plan C2)."""
    if "Protocol" in base_names:
        return "protocol"
    if "ABC" in base_names or metaclass == "ABCMeta":
        return "abc"
    if "dataclass" in decorator_names:
        return "dataclass"
    if base_names & _ENUM_BASES:
        return "enum"
    if "NamedTuple" in base_names:
        return "namedtuple"
    if "TypedDict" in base_names:
        return "typeddict"
    if name.endswith(("Error", "Exception")) or any(
            b.endswith(("Error", "Exception")) for b in base_names):
        return "exception"
    return "class"


# ===================================================================
# Extraction
# ===================================================================


@dataclass(frozen=True)
class SiteFilters:
    dunders: frozenset[str]        # dunder names some in-repo class defines
    properties: frozenset[str]     # property names some in-repo class defines


_NO_FILTERS = SiteFilters(frozenset(), frozenset())

Handler = Callable[[ts.Node, _Ctx], Any]


class _Extractor:
    """One pass over the tree; builds the C2 FileRecord pieces."""

    def __init__(self, src: _Source, *, relpath: str = "", module: str | None = None,
                 filters: SiteFilters | None = None, full: bool = True) -> None:
        self.src = src
        self.module = module
        self.is_package = relpath.rsplit("/", 1)[-1] == "__init__.py"
        self.filters = filters or _NO_FILTERS
        self.full = full
        self.classes: dict[str, dict] = {}
        self.members: dict[str, dict] = {}
        self.owner_of: dict[str, str] = {}
        self.annotation_calls = 0
        self.imports: list[dict] = []
        self.bindings: dict[str, list[dict]] = {}
        self.counts: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.candidates: dict[int, dict[str, dict]] = defaultdict(dict)
        self.excluded: dict[int, set[str]] = defaultdict(set)
        self.all_values: list[tuple[str, Any]] = []
        self.omitted = 0
        self.detached: list[dict] = []    # records of omitted definitions (kept alive: ids key counts)
        self.syntax_errors: list[int] = []
        self.error_starts: list[int] = []  # start bytes of ERROR and missing nodes, sorted
        if full:
            self._find_errors()
        self.first_error = self.syntax_errors[0] if self.syntax_errors else None
        lines = src.line_count()
        self.module_cls = self._class_record("<module>", "<module>", "module", 1, lines)
        self.module_cls["definitions"] = 1
        self.module_member = self._member_record(self.module_cls, "<module>", "<module>",
                                                 "module_body", 1, lines)
        self.module_member["definitions"] = 1
        self.module_scope = _Scope("module", "", self.module_cls, self.module_member, None, None)
        self.structure: dict[str, Handler] = {}
        self.observers: dict[str, list[Handler]] = defaultdict(list)
        self.error_observers: dict[str, list[Handler]] = defaultdict(list)
        self._register()

    def _register(self) -> None:
        self._register_definitions()
        self._register_blocks()
        if self.full:
            self._register_sites()
            self._register_filtered_sites()
            self._register_bindings()
            self._register_single_bindings()
            self._register_imports()

    def _observe(self, node_type: str, handler: Handler, *, in_errors: bool = False) -> None:
        """Run `handler` on every node of `node_type`; inside ERROR nodes only when `in_errors`."""
        self.observers[node_type].append(handler)
        if in_errors:
            self.error_observers[node_type].append(handler)

    def run(self) -> "_Extractor":
        ctx = _Ctx(self.module_member, self.module_scope)
        stack = [(child, ctx) for child in reversed(self.src.tree.root_node.named_children)]
        while stack:
            node, ctx = stack.pop()
            if node.is_missing:
                continue
            if node.type == "ERROR" and not ctx.in_error:
                if not self.full:
                    continue
                ctx = replace(ctx, error=True, in_error=True)
            if ctx.in_error:
                # Error recovery invents structure here: sites only, no
                # definitions (each def/class/lambda keyword counts as an
                # omitted one), bindings or imports.
                self.omitted += sum(1 for child in node.children if not child.is_named
                                    and child.type in ("def", "class", "lambda"))
                for observe in self.error_observers.get(node.type, ()):
                    observe(node, ctx)
                stack.extend((child, ctx) for child in reversed(node.named_children))
                continue
            for observe in self.observers.get(node.type, ()):
                observe(node, ctx)
            handler = self.structure.get(node.type)
            if handler is None:
                children = [(child, ctx) for child in node.named_children]
            else:
                children = handler(node, ctx)
            stack.extend(reversed(children))
        return self

    def text(self, node: ts.Node) -> str:
        return self.src.text_of(node)

    def _class_record(self, name: str, qualname: str, kind: str, start: int, end: int) -> dict:
        record = self.classes.get(qualname)
        if record is None:
            record = self.classes[qualname] = _new_class(name, qualname, kind, start, end)
        return record

    def _member_record(self, owner: dict, name: str, qualname: str, kind: str,
                       start: int, end: int) -> dict:
        record = self.members.get(qualname)
        if record is None:
            record = self.members[qualname] = _new_member(name, qualname, kind, start, end)
            self.owner_of[qualname] = owner["qualname"]
        return record

    def _detached(self, record: dict) -> dict:
        """Count an omitted definition; its record collects bindings but is never output."""
        self.omitted += 1
        self.detached.append(record)
        return record

    # ---------------------------------------------------------------- definitions

    def _register_definitions(self) -> None:
        self.structure.update({
            "decorated_definition": self._on_decorated,
            "function_definition": self._on_function,
            "class_definition": self._on_class,
            "lambda": self._on_lambda,
            "type": self._on_annotation,
            "type_alias_statement": self._on_type_alias,
        })
        self._observe("yield", self._on_yield)

    def _omitted(self, node: ts.Node) -> bool:
        """A definition on or after the first syntax-error line is left out (spec amendment A4)."""
        return self.first_error is not None and node.start_point.row + 1 >= self.first_error

    def _broken_header(self, definition: ts.Node) -> bool:
        """An ERROR or missing node lies in the decorators or the header (before the body) of a def/class."""
        if not self.error_starts:
            return False
        parent = definition.parent
        start = parent.start_byte if parent is not None and parent.type == "decorated_definition" \
            else definition.start_byte
        body = definition.child_by_field_name("body")
        end = body.start_byte if body is not None else definition.end_byte
        index = bisect.bisect_left(self.error_starts, start)
        return index < len(self.error_starts) and self.error_starts[index] < end

    def _on_decorated(self, node: ts.Node, ctx: _Ctx) -> list:
        """The decorators of a def/class with a broken header are in its error region."""
        definition = node.child_by_field_name("definition")
        if not ctx.error and definition is not None and self._broken_header(definition):
            ctx = replace(ctx, error=True)
        return [(child, ctx) for child in node.named_children]

    def _on_yield(self, node: ts.Node, ctx: _Ctx) -> None:
        """`yield` / `yield from` makes the running member a generator, unless it
        sits inside a comprehension (a scope of its own)."""
        if ctx.member is self.module_member:
            return
        parent = node.parent
        while parent is not None and parent.type not in (
                "function_definition", "lambda", "class_definition", "module"):
            if parent.type in ("list_comprehension", "set_comprehension",
                               "dictionary_comprehension", "generator_expression"):
                return
            parent = parent.parent
        ctx.member["is_generator"] = True

    def _on_annotation(self, node: ts.Node, ctx: _Ctx) -> list:
        inner = replace(ctx, annotation=True)
        return [(child, inner) for child in node.named_children]

    def _is_type_alias(self, node: ts.Node) -> bool:
        """A real `type X[T] = ...` statement. tree-sitter also reads the soft
        keyword in `type(x).attr = value` this way; there the left is no name."""
        left = node.child_by_field_name("left")
        first = left.named_children[0] if left is not None and left.named_children else None
        if first is not None and first.type == "generic_type":
            first = first.named_children[0] if first.named_children else None
        return first is not None and first.type == "identifier"

    def _on_type_alias(self, node: ts.Node, ctx: _Ctx) -> list:
        """A type alias value is evaluated lazily, like an annotation; the
        misparsed form is ordinary code."""
        if self._is_type_alias(node):
            return [(child, ctx) for child in node.named_children]
        out: list = []
        for child in node.named_children:
            inner = child.named_children if child.type == "type" else [child]
            out.extend((c, ctx) for c in inner)
        return out

    def _decorators(self, definition: ts.Node) -> list[_Decorator]:
        parent = definition.parent
        if parent is None or parent.type != "decorated_definition":
            return []
        out = []
        for dec in parent.named_children:
            if dec.type != "decorator":
                continue
            expr = next((c for c in dec.named_children if c.type != "comment"), None)
            if expr is None:
                continue
            callee = _unparen(expr.child_by_field_name("function") if expr.type == "call" else expr)
            if callee is None:
                continue
            out.append(_Decorator(self.text(expr), self.text(callee), _anchor(callee), expr))
        return out

    def _decorator_dicts(self, decorators: list[_Decorator]) -> list[dict]:
        out = []
        for dec in decorators:
            line, col = self.src.pos(dec.anchor if dec.anchor is not None else dec.node)
            out.append({"text": dec.text, "line": line, "col": col})
        return out

    def _qualname(self, binder: _Scope, name: str) -> tuple[str, dict]:
        """(qualname, owner class record) of a definition named `name` bound in `binder`."""
        if binder.kind == "class":
            return f"{binder.qualname}.{name}", binder.cls
        if binder.kind == "module":
            return name, self.module_cls
        return f"{binder.qualname}.<locals>.{name}", binder.owner

    def _params(self, params: ts.Node | None) -> list[tuple[str, ts.Node, ts.Node | None, ts.Node | None]]:
        """(display name, name identifier, annotation, default) per parameter."""
        out: list[tuple[str, ts.Node, ts.Node | None, ts.Node | None]] = []
        for p in params.named_children if params is not None else ():
            ann = default = None
            node = p
            if p.type in ("typed_parameter", "typed_default_parameter", "default_parameter"):
                ann = p.child_by_field_name("type")
                default = p.child_by_field_name("value")
                node = p.child_by_field_name("name")
                if node is None:
                    node = next((c for c in p.named_children if c.type in (
                        "identifier", "list_splat_pattern", "dictionary_splat_pattern")), None)
            if node is None:
                continue
            if node.type == "identifier":
                out.append((self.text(node), node, ann, default))
            elif node.type in ("list_splat_pattern", "dictionary_splat_pattern"):
                ident = next((c for c in node.named_children if c.type == "identifier"), None)
                if ident is not None:
                    stars = "*" if node.type == "list_splat_pattern" else "**"
                    out.append((stars + self.text(ident), ident, ann, default))
        return out

    def _param_dicts(self, params: list) -> list[dict]:
        return [{"name": name, "annotation": self.text(ann) if ann is not None else None,
                 "has_default": default is not None} for name, _, ann, default in params]

    def _is_stub_body(self, body: ts.Node | None) -> bool:
        """Body is `...` or `raise NotImplementedError`, after an optional docstring."""
        if body is None:
            return False
        stmts = [c for c in body.named_children if c.type != "comment"]
        if len(stmts) == 2 and stmts[0].type == "expression_statement" and \
                stmts[0].named_child_count == 1 and stmts[0].named_children[0].type == "string":
            stmts = stmts[1:]
        if len(stmts) != 1:
            return False
        stmt = stmts[0]
        if stmt.type == "expression_statement":
            return stmt.named_child_count == 1 and stmt.named_children[0].type == "ellipsis"
        if stmt.type == "raise_statement":
            exc = next((c for c in stmt.named_children if c.type != "comment"), None)
            if exc is not None and exc.type == "call":
                exc = exc.child_by_field_name("function")
            return exc is not None and self.text(exc) == "NotImplementedError"
        return False

    def _on_function(self, node: ts.Node, ctx: _Ctx) -> list:
        name_node = node.child_by_field_name("name")
        omitted = self._omitted(node)
        if name_node is None and not omitted:
            return []
        name = self.text(name_node) if name_node is not None else ""
        binder = ctx.binder
        decorators = self._decorators(node)
        kind, suffix = _member_kind(decorators, binder.kind == "class")
        qualname, owner = self._qualname(binder, name + suffix)
        body = node.child_by_field_name("body")
        params = self._params(node.child_by_field_name("parameters"))
        if omitted:
            member = self._detached(_new_member(name, qualname, kind, 0, 0))
        else:
            member = self._member_record(owner, name, qualname, kind, node.start_point.row + 1,
                                         self.src.end_line(node))
            member["name_ranges"].append(self.src.span(name_node))
            lasts = {dec.last for dec in decorators}
            overload = "overload" in lasts
            if overload:
                member["overloads"] += 1
                take = member["definitions"] == 0
                union: list[dict] = []
            else:
                # Merged definitions: every non-overload definition's decorators count.
                union = member["decorators"] if member["definitions"] else []
                member["definitions"] += 1
                take = True
            if take:
                returns = node.child_by_field_name("return_type")
                member.update(
                    member_kind=kind, decorators=union + self._decorator_dicts(decorators),
                    is_async=node.child(0).type == "async",
                    is_abstract=bool(lasts & _ABSTRACT_DECORATORS) or (
                        binder.kind == "class" and binder.cls["kind"] == "abc"
                        and self._is_stub_body(body)),
                    params=self._param_dicts(params),
                    returns=self.text(returns) if returns is not None else None,
                    start_line=node.start_point.row + 1, end_line=self.src.end_line(node))
        if name_node is not None:
            self._bind(binder, name, name_node, ctx, "def")
        if not ctx.error and self._broken_header(node):
            ctx = replace(ctx, error=True)
        first = params[0][0] if params and binder.kind == "class" and kind != "staticmethod" else ""
        is_self = first != "" and not first.startswith("*")
        scope = _Scope("function", qualname, owner, member, None, binder,
                       detached=omitted or binder.detached,
                       params=frozenset(pname.lstrip("*") for pname, _, _, _ in params),
                       self_name=first if is_self else None,
                       self_of=binder.cls if is_self else None)
        inner = ctx.enter(member, scope, (ctx.sink or ctx.member) if omitted else None)
        out: list = []
        for pname, ident, ann, default in params:
            if default is not None:
                out.append((default, ctx))
            if ann is not None:
                out.append((ann, ctx))
            self._bind(scope, pname.lstrip("*"), ident, inner, "param")
        for field_name in ("return_type", "type_parameters"):
            extra = node.child_by_field_name(field_name)
            if extra is not None:
                out.append((extra, replace(ctx, annotation=True)))
        if body is not None:
            out.append((body, inner))
        return out

    def _bases(self, node: ts.Node) -> tuple[list[dict], set[str], dict | None]:
        """(bases, last names of the bases, metaclass) of a class definition."""
        bases: list[dict] = []
        names: set[str] = set()
        metaclass = None
        sup = node.child_by_field_name("superclasses")
        for arg in sup.named_children if sup is not None else ():
            if arg.type in ("comment", "list_splat", "dictionary_splat"):
                continue
            if arg.type == "keyword_argument":
                key = arg.child_by_field_name("name")
                value = arg.child_by_field_name("value")
                if key is not None and value is not None and self.text(key) == "metaclass":
                    anchor = _anchor(value)
                    line, col = self.src.pos(anchor if anchor is not None else value)
                    metaclass = {"text": self.text(value), "line": line, "col": col}
                continue
            anchor = _anchor(arg)
            line, col = self.src.pos(anchor if anchor is not None else arg)
            text = self.text(arg)
            bases.append({"text": text, "line": line, "col": col})
            names.add(_last_name(text))
        return bases, names, metaclass

    def _on_class(self, node: ts.Node, ctx: _Ctx) -> list:
        name_node = node.child_by_field_name("name")
        omitted = self._omitted(node)
        if name_node is None and not omitted:
            return []
        name = self.text(name_node) if name_node is not None else ""
        binder = ctx.binder
        qualname, _ = self._qualname(binder, name)
        decorators = self._decorators(node)
        bases, base_names, metaclass = self._bases(node)
        kind = _class_kind(name, base_names, {d.last for d in decorators},
                           _last_name(metaclass["text"]) if metaclass else None)
        if omitted:
            cls = self._detached(_new_class(name, qualname, kind, 0, 0))
        else:
            outer = node.parent if decorators else node
            cls = self._class_record(name, qualname, kind, outer.start_point.row + 1,
                                     self.src.end_line(node))
            class_decorators = self._decorator_dicts(decorators)
            if cls["definitions"] and _class_variant(
                    kind, bases, class_decorators, metaclass) != _class_variant(
                    cls["kind"], cls["bases"], cls["class_decorators"], cls["metaclass"]):
                cls["variants_differ"] = True
            cls["name_ranges"].append(self.src.span(name_node))
            cls["definitions"] += 1
            cls.update(kind=kind, class_decorators=class_decorators, bases=bases,
                       metaclass=metaclass, start_line=outer.start_point.row + 1,
                       end_line=self.src.end_line(node))
        if name_node is not None:
            self._bind(binder, name, name_node, ctx, "class")
        if not ctx.error and self._broken_header(node):
            ctx = replace(ctx, error=True)
        scope = _Scope("class", qualname, cls, None, cls, binder, detached=omitted or binder.detached)
        out: list = []
        for field_name in ("superclasses", "type_parameters"):
            extra = node.child_by_field_name(field_name)
            if extra is not None:
                out.append((extra, ctx))
        body = node.child_by_field_name("body")
        if body is not None:
            out.append((body, replace(ctx, binder=scope)))
        return out

    def _on_lambda(self, node: ts.Node, ctx: _Ctx) -> list:
        line = node.start_point.row + 1
        name = f"<lambda@{line}>"
        binder = ctx.binder
        qualname, owner = self._qualname(binder, name)
        params = self._params(node.child_by_field_name("parameters"))
        omitted = self._omitted(node)
        if omitted:
            member = self._detached(_new_member(name, qualname, "lambda", 0, 0))
        else:
            member = self._member_record(owner, name, qualname, "lambda", line,
                                         self.src.end_line(node))
            member["name_ranges"].append(self.src.span(node.child(0)))
            member["definitions"] += 1
            member.update(params=self._param_dicts(params), start_line=line,
                          end_line=self.src.end_line(node))
        scope = _Scope("lambda", qualname, owner, member, None, binder,
                       detached=omitted or binder.detached,
                       params=frozenset(pname.lstrip("*") for pname, _, _, _ in params))
        inner = ctx.enter(member, scope, (ctx.sink or ctx.member) if omitted else None)
        out: list = []
        for pname, ident, _, default in params:
            if default is not None:
                out.append((default, ctx))
            self._bind(scope, pname.lstrip("*"), ident, inner, "param")
        body = node.child_by_field_name("body")
        if body is not None:
            out.append((body, inner))
        return out

    # ---------------------------------------------------------------- names

    def _add_local(self, member: dict, name: str, counted: bool) -> None:
        if name not in member["local_names"]:
            member["local_names"].append(name)
        if counted:
            self.counts[id(member)][name] += 1

    def _bind(self, scope: _Scope, name: str, node: ts.Node, ctx: _Ctx, kind: str,
              from_module: str | None = None, module: str | None = None,
              imported: str | None = None) -> None:
        """Record one binding of `name` in `scope`.

        kind: def|class|param|assign|import|star_import|del|declare|annotate.
        Class scopes fill `defines`, plus `assigned` for every kind but
        def/class; an annotation without a value binds nothing and declares
        an instance attribute (`instance_attrs`, like a dataclass field).
        Other scopes fill the member's `local_names` and count the binding
        for `single_bindings` (declare and annotate do not count). The module
        scope also fills `<module>.defines` and the module `bindings` map with
        def/class/assign/import/star_import entries. A name declared global
        (nonlocal) in a class body is bound in the module (the enclosing
        function) instead.
        """
        scope = scope.redirect.get(name, scope)
        if scope.kind == "class":
            cls = scope.cls
            if kind == "annotate":
                if name not in cls["instance_attrs"]:
                    cls["instance_attrs"].append(name)
                return
            if name not in cls["defines"]:
                cls["defines"].append(name)
            if kind not in ("def", "class") and name not in cls["assigned"]:
                cls["assigned"].append(name)
            return
        self._add_local(scope.member, name, counted=kind not in ("declare", "annotate"))
        if scope.kind != "module" or kind in ("param", "del", "declare", "annotate"):
            return
        if kind != "star_import" and name not in self.module_cls["defines"]:
            self.module_cls["defines"].append(name)
        line, col = self.src.pos(node)
        entry = {"kind": kind, "line": line, "col": col,
                 "condition": self._condition(ctx.blocks),
                 "block_id": ctx.blocks[-1].id if ctx.blocks else None,
                 "from_module": from_module, "module": module, "imported": imported,
                 "star": kind == "star_import"}
        self.bindings.setdefault("*" if kind == "star_import" else name, []).append(entry)

    # ---------------------------------------------------------------- sites

    def _register_sites(self) -> None:
        self._observe("call", self._site_call, in_errors=True)
        self._observe("decorator", self._site_decorator, in_errors=True)
        self._observe("class_definition", self._site_bases, in_errors=True)
        for node_type in ("import_statement", "import_from_statement", "future_import_statement"):
            self._observe(node_type, self._site_import, in_errors=True)
        self._observe("type_alias_statement", self._site_type_call, in_errors=True)

    def _clip(self, node: ts.Node) -> str:
        return self.text(node)[:_TEXT_MAX]

    def _shape(self, node: ts.Node | None) -> tuple[str, ts.Node | None]:
        """Operand shape (name|attribute_chain|call|other) and its hover token."""
        node = _unparen(node)
        if node is None:
            return "other", None
        if node.type == "identifier":
            return "name", node
        if node.type == "attribute":
            names = _chain(node)
            return ("attribute_chain", names[-1]) if names else ("other", None)
        if node.type == "call":
            names = _chain(node.child_by_field_name("function"))
            return ("call", names[-1]) if names else ("other", None)
        return "other", None

    def _operand(self, role: str, node: ts.Node) -> dict:
        shape, token = self._shape(node)
        line, col = self.src.pos(token) if token is not None else (None, None)
        return {"role": role, "shape": shape, "text": self._clip(node), "line": line, "col": col}

    def _string(self, node: ts.Node | None) -> str | None:
        """Value of a plain str literal (implicit concatenation allowed; no f-strings, no bytes)."""
        node = _unparen(node)
        if node is None or node.type not in ("string", "concatenated_string"):
            return None
        try:
            value = ast.literal_eval(self.text(node))
            if isinstance(value, str):
                value.encode("utf-8")
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            return None
        return value if isinstance(value, str) else None

    def _positional(self, call: ts.Node) -> list[ts.Node]:
        """Positional argument nodes of a call, up to the first `*args`; the
        generator of `f(x for x in xs)` is one."""
        args = call.child_by_field_name("arguments")
        if args is not None and args.type == "generator_expression":
            return [args]
        out: list[ts.Node] = []
        if args is None or args.type != "argument_list":
            return out
        for arg in args.named_children:
            if arg.type in ("comment", "keyword_argument", "dictionary_splat"):
                continue
            if arg.type == "list_splat":
                break
            out.append(arg)
        return out

    def _args_literal(self, call: ts.Node) -> list[str | None]:
        """Per positional argument (up to the first `*args`): its str literal value or None."""
        return [self._string(arg) for arg in self._positional(call)]

    def _key_literal(self, subscript: ts.Node) -> str | None:
        keys = [c for c in subscript.children_by_field_name("subscript") if c.type != "comment"]
        return self._string(keys[0]) if len(keys) == 1 else None

    def _emit(self, ctx: _Ctx, kind: str, name: str, anchor: ts.Node, **fields: Any) -> dict:
        line, col = self.src.pos(anchor)
        binder = ctx.binder
        site = {"kind": kind, "name": name, "line": line, "col": col,
                "end_col": self.src.col(anchor.end_point), "dotted": name,
                "receiver": None, "receiver_pos": None, "receiver_shape": None,
                "operator": None, "operands": [], "args_literal": [], "key_literal": None,
                "access": "load", "block_id": ctx.blocks[-1].id if ctx.blocks else None,
                "class_body": binder.qualname if binder.kind == "class" and not binder.detached
                else None,
                "callee_shape": None, "result_called": False,
                "error_region": ctx.error or (self.first_error is not None
                                              and line >= self.first_error)}
        receiver = fields.pop("receiver_node", None)
        if receiver is not None:
            shape, token = self._shape(receiver)
            site["receiver"] = self._clip(receiver)
            site["receiver_shape"] = shape
            site["receiver_pos"] = list(self.src.pos(token)) if token is not None else None
        site.update(fields)
        (ctx.sink or ctx.member)["sites"].append(site)
        return site

    def _callee(self, fn: ts.Node | None) -> tuple[str, ts.Node, ts.Node | None] | None:
        """(callee shape, anchor token, receiver) of a call's function node, else None.

        tree-sitter parses `[*g()]` and `f(*a.b())` as calls of `*g` and
        `*a.b`; the splat is dropped so the call of `g` / `a.b` gets its site."""
        fn = _unparen(fn)
        if fn is not None and fn.type in ("list_splat", "dictionary_splat"):
            fn = _unparen(next((c for c in fn.named_children if c.type != "comment"), None))
        if fn is None:
            return None
        if fn.type == "identifier":
            return "name", fn, None
        if fn.type == "attribute":
            attr = fn.child_by_field_name("attribute")
            return ("attribute", attr, fn.child_by_field_name("object")) if attr is not None else None
        if fn.type == "subscript":
            value = _unparen(fn.child_by_field_name("value"))
            if value is not None and value.type == "identifier":
                return "subscript", value, None
            if value is not None and value.type == "attribute":
                attr = value.child_by_field_name("attribute")
                if attr is not None:
                    return "subscript", attr, value.child_by_field_name("object")
        return None

    def _site_call(self, node: ts.Node, ctx: _Ctx) -> None:
        if ctx.annotation:
            self.annotation_calls += 1
            return
        parent = node.parent
        if parent is not None and parent.type == "decorator":
            return
        fn = node.child_by_field_name("function")
        callee = self._callee(fn)
        if callee is None:
            return
        shape, anchor, receiver = callee
        called = parent is not None and parent.type == "call" and \
            parent.child_by_field_name("function") == node
        positional = self._positional(node)
        unwrapped = _unparen(fn)
        self._emit(ctx, "call", self.text(anchor), anchor, dotted=self._clip(unwrapped),
                   receiver_node=receiver, callee_shape=shape, result_called=called,
                   args_literal=self._args_literal(node),
                   key_literal=self._key_literal(unwrapped) if shape == "subscript" else None,
                   operands=[self._operand("receiver", positional[0])]
                   if called and positional else [])

    def _site_type_call(self, node: ts.Node, ctx: _Ctx) -> None:
        """tree-sitter reads `type(x).attr = value` as a `type` alias statement
        whose left side starts with `(x)`; the builtin call `type(x)` gets its
        site back, on the `type` keyword."""
        left = node.child_by_field_name("left")
        if left is None or self._is_type_alias(node) or not left.named_children:
            return
        target = left.named_children[0]
        while target.type in ("attribute", "subscript"):
            target = target.child_by_field_name("object" if target.type == "attribute" else "value")
            if target is None:
                return
        keyword = node.child(0)
        if target.type != "parenthesized_expression" or target.start_byte != left.start_byte \
                or keyword is None or keyword.type != "type":
            return
        inner = [c for c in target.named_children if c.type != "comment"]
        self._emit(ctx, "call", "type", keyword, callee_shape="name",
                   args_literal=[self._string(inner[0])] if len(inner) == 1 else [])

    def _site_decorator(self, node: ts.Node, ctx: _Ctx) -> None:
        expr = next((c for c in node.named_children if c.type != "comment"), None)
        if expr is None:
            return
        fn = expr.child_by_field_name("function") if expr.type == "call" else expr
        callee = self._callee(fn)
        if callee is None:
            return
        shape, anchor, receiver = callee
        unwrapped = _unparen(fn)
        self._emit(ctx, "decorator", self.text(anchor), anchor, dotted=self._clip(unwrapped),
                   receiver_node=receiver,
                   args_literal=self._args_literal(expr) if expr.type == "call" else [],
                   key_literal=self._key_literal(unwrapped) if shape == "subscript" else None)

    def _site_bases(self, node: ts.Node, ctx: _Ctx) -> None:
        if not ctx.error and self._broken_header(node):
            ctx = replace(ctx, error=True)
        sup = node.child_by_field_name("superclasses")
        for arg in sup.named_children if sup is not None else ():
            if arg.type in ("comment", "keyword_argument", "list_splat", "dictionary_splat"):
                continue
            anchor = _anchor(arg)
            if anchor is None:
                continue
            target = _unparen(arg)
            if target.type == "subscript":
                target = _unparen(target.child_by_field_name("value"))
            receiver = target.child_by_field_name("object") if target.type == "attribute" else None
            self._emit(ctx, "base", self.text(anchor), anchor, dotted=self._clip(arg),
                       receiver_node=receiver)

    def _import_parts(self, node: ts.Node) -> list[dict]:
        """One entry per imported module of an import statement.

        Each entry: kind ("import" or "from"), module (dotted, no leading
        dots), level (leading dots), names [(name, alias, token, bound
        token)] where token is what pyright resolves (the module's last name
        for `import a.b`, the imported name otherwise) and bound token is the
        name that gets bound (the alias, else `a` for `import a.b`, else the
        imported name), the module's last-name token (None for
        `from . import x`) and the star token for `from m import *`.
        """
        if node.type == "import_statement":
            out = []
            for item in node.children_by_field_name("name"):
                dotted = item.child_by_field_name("name") if item.type == "aliased_import" else item
                alias = item.child_by_field_name("alias") if item.type == "aliased_import" else None
                if dotted is None or dotted.type != "dotted_name":
                    continue
                idents = [c for c in dotted.named_children if c.type == "identifier"]
                if not idents:
                    continue
                module = ".".join(self.text(i) for i in idents)
                out.append({"kind": "import", "module": module, "level": 0,
                            "names": [(module, self.text(alias) if alias is not None else None,
                                       idents[-1], alias if alias is not None else idents[0])],
                            "token": idents[-1], "star": None})
            return out
        level, module, token = 0, "", None
        if node.type == "future_import_statement":
            module = "__future__"
            token = next((c for c in node.children if c.type == "__future__"), None)
        else:
            mod = node.child_by_field_name("module_name")
            if mod is not None and mod.type == "relative_import":
                prefix = next((c for c in mod.named_children if c.type == "import_prefix"), None)
                level = len(self.text(prefix).strip()) if prefix is not None else 0
                mod = next((c for c in mod.named_children if c.type == "dotted_name"), None)
            if mod is not None:
                idents = [c for c in mod.named_children if c.type == "identifier"]
                module = ".".join(self.text(i) for i in idents)
                token = idents[-1] if idents else None
        names = []
        for item in node.children_by_field_name("name"):
            dotted = item.child_by_field_name("name") if item.type == "aliased_import" else item
            alias = item.child_by_field_name("alias") if item.type == "aliased_import" else None
            if dotted is not None:
                names.append((self.text(dotted), self.text(alias) if alias is not None else None,
                              dotted, alias if alias is not None else dotted))
        star = next((c for c in node.named_children if c.type == "wildcard_import"), None)
        return [{"kind": "from", "module": module, "level": level, "names": names,
                 "token": token, "star": star}]

    def _site_import(self, node: ts.Node, ctx: _Ctx) -> None:
        for part in self._import_parts(node):
            dots = "." * part["level"]
            if part["token"] is not None:
                anchor = part["token"]
                self._emit(ctx, "import", self.text(anchor), anchor,
                           dotted=dots + part["module"])
            elif part["level"]:
                for name, _, token, _ in part["names"]:
                    self._emit(ctx, "import", name, token, dotted=dots + name)

    # ---------------------------------------------------------------- filtered sites

    _BINARY = {"+": "add", "-": "sub", "*": "mul", "@": "matmul", "/": "truediv",
               "//": "floordiv", "%": "mod", "**": "pow", "<<": "lshift", ">>": "rshift",
               "&": "and", "|": "or", "^": "xor"}

    _COMPARE = {"==": ("__eq__",), "!=": ("__ne__",), "<": ("__lt__", "__gt__"),
                "<=": ("__le__", "__ge__"), ">": ("__gt__", "__lt__"),
                ">=": ("__ge__", "__le__"), "in": ("__contains__",),
                "not in": ("__contains__",)}

    def _register_filtered_sites(self) -> None:
        for node_type in ("binary_operator", "augmented_assignment"):
            self._observe(node_type, self._site_binary, in_errors=True)
        self._observe("comparison_operator", self._site_compare, in_errors=True)
        self._observe("subscript", self._site_subscript, in_errors=True)
        self._observe("with_statement", self._site_with, in_errors=True)
        self._observe("attribute", self._site_attribute, in_errors=True)

    def _operator_dunders(self, op: str) -> tuple[str, ...]:
        if op in self._COMPARE:
            return self._COMPARE[op]
        if op.endswith("=") and op[:-1] in self._BINARY:
            base = self._BINARY[op[:-1]]
            return f"__i{base}__", f"__{base}__", f"__r{base}__"
        base = self._BINARY.get(op)
        return (f"__{base}__", f"__r{base}__") if base else ()

    def _wanted(self, dunders: tuple[str, ...]) -> bool:
        return any(d in self.filters.dunders for d in dunders)

    def _site_binary(self, node: ts.Node, ctx: _Ctx) -> None:
        if ctx.annotation:
            return
        op = node.child_by_field_name("operator")
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if op is None or left is None or right is None:
            return
        text = self.text(op)
        if not self._wanted(self._operator_dunders(text)):
            return
        self._emit(ctx, "operator", text, op, operator=text,
                   operands=[self._operand("left", left), self._operand("right", right)])

    def _site_compare(self, node: ts.Node, ctx: _Ctx) -> None:
        if ctx.annotation:
            return
        operands: list[ts.Node] = []
        ops: list[ts.Node] = []
        for index, child in enumerate(node.children):
            if node.field_name_for_child(index) == "operators":
                ops.append(child)
            elif child.is_named and child.type != "comment":
                operands.append(child)
        for index, op in enumerate(ops):
            if index + 1 >= len(operands):
                break
            text = " ".join(self.text(op).split())
            if not self._wanted(self._operator_dunders(text)):
                continue
            self._emit(ctx, "operator", text, op, operator=text,
                       operands=[self._operand("left", operands[index]),
                                 self._operand("right", operands[index + 1])])

    @staticmethod
    def _target_context(node: ts.Node) -> str:
        """'store' when `node` is assigned to, 'augmented' for the target of
        `+=` and friends (read, then written), 'del' when deleted, else 'load'."""
        child, parent = node, node.parent
        while parent is not None and parent.type in (
                "pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern",
                "parenthesized_expression", "tuple", "list", "expression_list"):
            child, parent = parent, parent.parent
        if parent is None:
            return "load"
        if parent.type == "delete_statement":
            return "del"
        if parent.type == "augmented_assignment":
            return "augmented" if parent.child_by_field_name("left") == child else "load"
        if parent.type == "type" and parent.parent is not None and \
                parent.parent.type == "type_alias_statement" and \
                parent.parent.child_by_field_name("left") == parent:
            return "store"                # also `type(x).attr = value`, read as a type alias
        if parent.type in ("assignment", "for_statement", "for_in_clause"):
            return "store" if parent.child_by_field_name("left") == child else "load"
        if parent.type == "as_pattern_target":
            return "store"
        return "load"

    _SUBSCRIPT_DUNDERS = {"load": ("__getitem__",), "store": ("__setitem__",),
                          "augmented": ("__getitem__", "__setitem__")}

    def _site_subscript(self, node: ts.Node, ctx: _Ctx) -> None:
        """One site per subscript; `x[i] += v` is one `augmented` site named
        __setitem__ that also stands for the __getitem__ load."""
        if ctx.annotation:
            return
        access = self._target_context(node)
        if access == "del" or not self._wanted(self._SUBSCRIPT_DUNDERS[access]):
            return
        dunder = "__getitem__" if access == "load" else "__setitem__"
        value = node.child_by_field_name("value")
        bracket = next((c for c in node.children if c.type == "["), None)
        if value is None or bracket is None:
            return
        self._emit(ctx, "subscript", dunder, bracket, dotted=self._clip(node), access=access,
                   key_literal=self._key_literal(node),
                   operands=[self._operand("object", value)])

    def _with_items(self, node: ts.Node) -> list[tuple[ts.Node, ts.Node | None]]:
        """(context expression, `as` target or None) per with item."""
        clause = next((c for c in node.named_children if c.type == "with_clause"), None)
        out = []
        for item in clause.named_children if clause is not None else ():
            if item.type != "with_item":
                continue
            value = item.child_by_field_name("value")
            if value is None:
                continue
            if value.type == "as_pattern":
                expr = next((c for c in value.named_children if c.type != "comment"), None)
                if expr is not None:
                    out.append((expr, value.child_by_field_name("alias")))
            else:
                out.append((value, None))
        return out

    def _site_with(self, node: ts.Node, ctx: _Ctx) -> None:
        is_async = node.child(0).type == "async"
        wanted = ("__aenter__", "__aexit__") if is_async else ("__enter__", "__exit__")
        if not self._wanted(wanted):
            return
        keyword = next((c for c in node.children if c.type == "with"), None)
        clause = next((c for c in node.named_children if c.type == "with_clause"), None)
        if keyword is None or clause is None:
            return
        anchors = [keyword] + [c for c in clause.children if c.type == ","]
        name = "async with" if is_async else "with"
        for (expr, _), anchor in zip(self._with_items(node), anchors):
            self._emit(ctx, "with", name, anchor, dotted=self._clip(expr),
                       operands=[self._operand("context", expr)])

    def _site_attribute(self, node: ts.Node, ctx: _Ctx) -> None:
        if ctx.annotation:
            return
        attr = node.child_by_field_name("attribute")
        obj = node.child_by_field_name("object")
        if attr is None or obj is None:
            return
        name = self.text(attr)
        if name not in self.filters.properties:
            return
        parent = node.parent
        # The callee of a call, also of a call tree-sitter misreads as a call of `*a.b`.
        callee = parent if parent is not None and parent.type in ("list_splat", "dictionary_splat") \
            else node
        if callee.parent is not None and callee.parent.type == "call" and \
                callee.parent.child_by_field_name("function") == callee:
            return
        if parent is not None and parent.type == "decorator":
            return
        holder = parent
        if holder is not None and holder.type == "subscript" and holder.child_by_field_name("value") == node:
            holder = holder.parent
        if holder is not None and holder.type == "argument_list" and holder.parent is not None \
                and holder.parent.type == "class_definition":
            return
        access = self._target_context(node)
        if access == "del":
            return
        kind = "attribute_get" if access == "load" else "attribute_set"
        self._emit(ctx, kind, name, attr, dotted=self._clip(node), receiver_node=obj,
                   access=access, operands=[self._operand("receiver", obj)])

    # ---------------------------------------------------------------- blocks

    def _register_blocks(self) -> None:
        self.structure.update({
            "if_statement": self._on_if,
            "try_statement": self._on_try,
            "for_statement": self._on_for,
            "while_statement": self._on_while,
            "with_statement": self._on_with,
            "match_statement": self._on_match,
        })

    def _line(self, node: ts.Node) -> int:
        return node.start_point.row + 1

    def _type_checking_test(self, cond: ts.Node | None) -> bool | None:
        """True for a `TYPE_CHECKING` test, False for `not TYPE_CHECKING`, else None."""
        cond = _unparen(cond)
        negated = cond is not None and cond.type == "not_operator"
        if negated:
            cond = _unparen(cond.child_by_field_name("argument"))
        names = _chain(cond)
        if names and self.text(names[-1]) == "TYPE_CHECKING":
            return not negated
        return None

    def _on_if(self, node: ts.Node, ctx: _Ctx) -> list:
        """Branch k of an if/elif chain is block if@L:k with condition
        `not (c0) and ... and (ck)`; the else branch is if@L:else. A branch
        that runs only while TYPE_CHECKING is true is marked type_checking."""
        line = self._line(node)
        cond = node.child_by_field_name("condition")
        test = self.text(cond) if cond is not None else "True"
        out: list = []
        if cond is not None:
            out.append((cond, ctx))
        tc = self._type_checking_test(cond)
        only_tc = tc is False          # later branches run only while TYPE_CHECKING is true
        consequence = node.child_by_field_name("consequence")
        if consequence is not None:
            first = _Block(f"if@{line}:0", "if", test, tc is True)
            out.append((consequence, ctx.push(first)))
        negated: str | None = f"not ({test})"
        index = 1
        for alt in node.children_by_field_name("alternative"):
            if negated is not None and len(negated) > _CONDITION_MAX:
                negated = None
            if alt.type == "elif_clause":
                alt_cond = alt.child_by_field_name("condition")
                test = self.text(alt_cond) if alt_cond is not None else "True"
                condition = f"{negated} and ({test})" if negated is not None else None
                tc = self._type_checking_test(alt_cond)
                block = _Block(f"if@{line}:{index}", "if", condition, only_tc or tc is True)
                only_tc = only_tc or tc is False
                index += 1
                if negated is not None:
                    negated = f"{negated} and not ({test})"
                if alt_cond is not None:
                    out.append((alt_cond, ctx.push(block)))
                body = alt.child_by_field_name("consequence")
            else:
                block = _Block(f"if@{line}:else", "if", negated, only_tc)
                body = alt.child_by_field_name("body")
            if body is not None:
                out.append((body, ctx.push(block)))
        return out

    def _on_try(self, node: ts.Node, ctx: _Ctx) -> list:
        line = self._line(node)
        out: list = []
        handlers = 0
        for child in node.named_children:
            if child.type == "block":
                out.append((child, ctx.push(_Block(f"try@{line}", "try"))))
            elif child.type == "except_clause":
                out.append((child, ctx.push(_Block(f"except@{line}:{handlers}", "try"))))
                handlers += 1
            elif child.type == "else_clause":
                out.append((child, ctx.push(_Block(f"try@{line}:else", "try"))))
            elif child.type == "finally_clause":
                out.append((child, ctx.push(_Block(f"try@{line}:finally", "try"))))
            else:
                out.append((child, ctx))
        return out

    def _loop_block(self, node: ts.Node) -> _Block:
        word = "for" if node.type == "for_statement" else "while"
        return _Block(f"{word}@{self._line(node)}", "loop")

    def _on_for(self, node: ts.Node, ctx: _Ctx) -> list:
        loop = ctx.push(self._loop_block(node))
        out: list = []
        right = node.child_by_field_name("right")
        if right is not None:
            out.append((right, ctx))
        for field_name in ("left", "body"):
            child = node.child_by_field_name(field_name)
            if child is not None:
                out.append((child, loop))
        alt = node.child_by_field_name("alternative")
        if alt is not None:
            out.append((alt, ctx.push(_Block(f"for@{self._line(node)}:else", "loop"))))
        return out

    def _on_while(self, node: ts.Node, ctx: _Ctx) -> list:
        out: list = []
        cond = node.child_by_field_name("condition")
        if cond is not None:
            out.append((cond, ctx))
        body = node.child_by_field_name("body")
        if body is not None:
            out.append((body, ctx.push(self._loop_block(node))))
        alt = node.child_by_field_name("alternative")
        if alt is not None:
            out.append((alt, ctx.push(_Block(f"while@{self._line(node)}:else", "loop"))))
        return out

    def _with_block(self, node: ts.Node) -> _Block:
        return _Block(f"with@{self._line(node)}", "with")

    def _on_with(self, node: ts.Node, ctx: _Ctx) -> list:
        inner = ctx.push(self._with_block(node))
        out: list = []
        for expr, alias in self._with_items(node):
            out.append((expr, ctx))
            if alias is not None:
                out.append((alias, inner))
        body = node.child_by_field_name("body")
        if body is not None:
            out.append((body, inner))
        return out

    def _on_match(self, node: ts.Node, ctx: _Ctx) -> list:
        line = self._line(node)
        out: list = [(subject, ctx) for subject in node.children_by_field_name("subject")]
        body = node.child_by_field_name("body")
        cases = [c for c in body.named_children if c.type == "case_clause"] if body is not None else []
        for index, case in enumerate(cases):
            out.append((case, ctx.push(_Block(f"match@{line}:{index}", "match"))))
        return out

    # ---------------------------------------------------------------- bindings

    def _register_bindings(self) -> None:
        self._observe("attribute", self._bind_instance_attr)
        self._observe("assignment", self._bind_assignment)
        self._observe("augmented_assignment", self._bind_augmented)
        self._observe("named_expression", self._bind_walrus)
        self._observe("for_statement", self._bind_for)
        self._observe("for_in_clause", self._bind_comprehension)
        self._observe("with_statement", self._bind_with)
        self._observe("except_clause", self._bind_except)
        self._observe("delete_statement", self._bind_delete)
        self._observe("global_statement", self._bind_global)
        self._observe("nonlocal_statement", self._bind_global)
        self._observe("type_alias_statement", self._bind_type_alias)
        self._observe("case_clause", self._bind_case)
        for node_type in ("import_statement", "import_from_statement", "future_import_statement"):
            self._observe(node_type, self._bind_import)

    def _condition(self, blocks: tuple[_Block, ...]) -> str | None:
        """Combined if-chain condition of the enclosing blocks; None if any block is not an if branch."""
        parts = []
        for block in blocks:
            if block.condition is None:
                return None
            parts.append(block.condition)
        if not parts:
            return None
        text = parts[0] if len(parts) == 1 else " and ".join(f"({p})" for p in parts)
        return text if len(text) <= _CONDITION_MAX else None

    def _target_names(self, node: ts.Node | None) -> list[ts.Node]:
        """Identifiers bound by an assignment target (names inside tuples, lists, stars)."""
        out: list[ts.Node] = []
        stack = [node] if node is not None else []
        while stack:
            n = stack.pop()
            if n.type == "identifier":
                out.append(n)
            elif n.type in ("pattern_list", "tuple_pattern", "list_pattern", "tuple", "list",
                            "list_splat_pattern", "parenthesized_expression", "expression_list",
                            "as_pattern_target", "list_splat"):
                stack.extend(reversed(n.named_children))
        return out

    def _bind_targets(self, target: ts.Node | None, ctx: _Ctx) -> list[ts.Node]:
        names = self._target_names(target)
        for ident in names:
            self._bind(ctx.binder, self.text(ident), ident, ctx, "assign")
        return names

    def _bind_instance_attr(self, node: ts.Node, ctx: _Ctx) -> None:
        """`self.x = ...` (annotated, augmented, a for/with target too) declares
        instance attribute x of the class whose non-static method has `self`
        as its first parameter, also from a def or class nested in it."""
        obj = node.child_by_field_name("object")
        attr = node.child_by_field_name("attribute")
        if obj is None or attr is None or obj.type != "identifier" or \
                self._target_context(node) not in ("store", "augmented"):
            return
        name = self.text(obj)
        scope = ctx.binder
        while scope is not None and scope.kind != "module":
            if scope.kind in ("function", "lambda") and name in scope.params:
                attrs = scope.self_of["instance_attrs"] if scope.self_name == name else None
                if attrs is not None and self.text(attr) not in attrs:
                    attrs.append(self.text(attr))
                return
            scope = scope.parent

    def _bind_assignment(self, node: ts.Node, ctx: _Ctx) -> None:
        left = node.child_by_field_name("left")
        if node.child_by_field_name("right") is not None:
            self._bind_targets(left, ctx)
        elif left is not None and left.type == "identifier":
            self._bind(ctx.binder, self.text(left), left, ctx, "annotate")

    def _bind_augmented(self, node: ts.Node, ctx: _Ctx) -> None:
        left = node.child_by_field_name("left")
        if left is not None and left.type == "identifier":
            self._bind(ctx.binder, self.text(left), left, ctx, "assign")

    def _bind_walrus(self, node: ts.Node, ctx: _Ctx) -> None:
        name = node.child_by_field_name("name")
        if name is not None:
            self._bind(ctx.binder, self.text(name), name, ctx, "assign")

    def _bind_for(self, node: ts.Node, ctx: _Ctx) -> None:
        self._bind_targets(node.child_by_field_name("left"), ctx.push(self._loop_block(node)))

    def _bind_comprehension(self, node: ts.Node, ctx: _Ctx) -> None:
        """Comprehension targets count as names of the member running the comprehension."""
        for ident in self._target_names(node.child_by_field_name("left")):
            self._add_local(ctx.member, self.text(ident), counted=True)

    def _bind_with(self, node: ts.Node, ctx: _Ctx) -> None:
        inner = ctx.push(self._with_block(node))
        for _, alias in self._with_items(node):
            if alias is not None:
                self._bind_targets(alias, inner)

    def _bind_except(self, node: ts.Node, ctx: _Ctx) -> None:
        value = node.child_by_field_name("value")
        if value is not None and value.type == "as_pattern":
            for ident in self._bind_targets(value.child_by_field_name("alias"), ctx):
                self._bind(ctx.binder, self.text(ident), ident, ctx, "del")

    def _bind_delete(self, node: ts.Node, ctx: _Ctx) -> None:
        for child in node.named_children:
            for ident in self._target_names(child):
                self._bind(ctx.binder, self.text(ident), ident, ctx, "del")

    def _bind_global(self, node: ts.Node, ctx: _Ctx) -> None:
        """A name declared global (nonlocal) in an inner scope is never a single
        binding: not of that scope, not of the module (of the enclosing
        functions). In a class body, the name's later bindings go to the
        module (the nearest enclosing function), not to the class."""
        scope = ctx.binder
        if scope.kind == "module":
            return
        for ident in node.named_children:
            if ident.type != "identifier":
                continue
            name = self.text(ident)
            if scope.member is not None:
                self._bind(scope, name, ident, ctx, "declare")
                self.excluded[id(scope.member)].add(name)
            target = None
            if node.type == "global_statement":
                self.excluded[id(self.module_member)].add(name)
                target = self.module_scope
            outer = scope.parent
            while node.type == "nonlocal_statement" and outer is not None and outer.kind != "module":
                if outer.member is not None:
                    self.excluded[id(outer.member)].add(name)
                    target = target or outer
                outer = outer.parent
            if scope.kind == "class" and target is not None:
                scope.redirect[name] = target

    def _bind_type_alias(self, node: ts.Node, ctx: _Ctx) -> None:
        """`type Alias[T] = ...` binds its name."""
        if not self._is_type_alias(node):
            return
        first = node.child_by_field_name("left").named_children[0]
        ident = first if first.type == "identifier" else first.named_children[0]
        self._bind(ctx.binder, self.text(ident), ident, ctx, "assign")

    def _bind_case(self, node: ts.Node, ctx: _Ctx) -> None:
        """Capture names of a case pattern (bare names, *rest, **rest, `as` names), in order."""
        stack = [c for c in reversed(node.named_children) if c.type == "case_pattern"]
        while stack:
            n = stack.pop()
            parent = n.parent
            if n.type == "dotted_name" and n.named_child_count == 1 and parent is not None \
                    and parent.type in ("case_pattern", "keyword_pattern"):
                ident = n.named_children[0]
                self._bind(ctx.binder, self.text(ident), ident, ctx, "assign")
                continue
            if n.type == "identifier" and parent is not None and (
                    parent.type == "splat_pattern" or (
                        parent.type == "as_pattern" and n == parent.named_children[-1])):
                if self.text(n) != "_":
                    self._bind(ctx.binder, self.text(n), n, ctx, "assign")
                continue
            if n.type == "class_pattern":
                stack.extend(c for c in reversed(n.named_children) if c.type != "dotted_name")
                continue
            if n.type == "keyword_pattern":
                stack.extend(c for c in reversed(n.named_children) if c.type != "identifier")
                continue
            if n.type in ("string", "integer", "float", "true", "false", "none"):
                continue
            stack.extend(reversed(n.named_children))

    def _absolute_module(self, level: int, module: str) -> str | None:
        """Absolute dotted module of an import; None for a relative import that
        cannot be resolved (no module name, or more dots than packages)."""
        if level == 0:
            return module
        if self.module:
            package = self.module.split(".")
            if not self.is_package:
                package = package[:-1]
            if level - 1 < len(package):
                base = package[:len(package) - (level - 1)]
                return ".".join(base + ([module] if module else []))
        return None

    def _bind_import(self, node: ts.Node, ctx: _Ctx) -> None:
        for part in self._import_parts(node):
            source = self._absolute_module(part["level"], part["module"])
            if part["kind"] == "import":
                for dotted, alias, _, bound in part["names"]:
                    if alias is not None:
                        self._bind(ctx.binder, alias, bound, ctx, "import", module=dotted)
                    else:
                        head = dotted.split(".", 1)[0]
                        self._bind(ctx.binder, head, bound, ctx, "import", module=head)
                continue
            if part["star"] is not None:
                self._bind(ctx.binder, "*", part["star"], ctx, "star_import", from_module=source)
                continue
            for name, alias, _, bound in part["names"]:
                self._bind(ctx.binder, alias or name, bound, ctx, "import",
                           from_module=source, imported=name)

    # ---------------------------------------------------------------- single bindings

    def _register_single_bindings(self) -> None:
        self._observe("assignment", self._candidate)

    def _candidate(self, node: ts.Node, ctx: _Ctx) -> None:
        """`name = value` (also `a = b = value`) is a candidate for single_bindings."""
        left = _unparen(node.child_by_field_name("left"))
        value = node.child_by_field_name("right")
        while value is not None and value.type == "assignment":
            value = value.child_by_field_name("right")
        if left is not None and left.type == "identifier":
            self._single_candidate(ctx.binder, left, value)

    def _single_candidate(self, scope: _Scope, target: ts.Node, value: ts.Node | None) -> None:
        """Remember `target = value` when the right side has a kind a rule uses (spec §4.1)."""
        if scope.member is None or value is None:
            return
        value = _unparen(value)
        rhs_pos = callee_pos = items = module = None
        if value.type == "identifier":
            kind, rhs_pos = "name", list(self.src.pos(value))
        elif value.type == "attribute":
            kind, rhs_pos = "attribute", list(self.src.pos(value.child_by_field_name("attribute")))
        elif value.type == "call":
            names = _chain(value.child_by_field_name("function"))
            last = self.text(names[-1]) if names else ""
            positional = self._positional(value)
            if last == "partial":
                kind = "partial"
                first = _anchor(positional[0]) if positional else None
                rhs_pos = list(self.src.pos(first)) if first is not None else None
            elif last == "import_module":
                kind = "import_module"
                module = self._import_module_name(value, positional)
            else:
                return
            callee_pos = list(self.src.pos(names[-1]))
        elif value.type == "dictionary":
            items = self._dict_items(value)
            if items is None:
                return
            kind = "dict_literal"
        else:
            return
        line, col = self.src.pos(target)
        self.candidates[id(scope.member)][self.text(target)] = {
            "rhs_kind": kind, "rhs_text": self._clip(value), "line": line, "col": col,
            "rhs_pos": rhs_pos, "dict_items": items, "module": module, "callee_pos": callee_pos}

    def _import_module_name(self, call: ts.Node, positional: list[ts.Node]) -> str | None:
        """Absolute module of `import_module("a.b")`; a relative literal counts only
        with `__package__` as the package argument; else None."""
        name = self._string(positional[0]) if positional else None
        if name is None or not name.startswith("."):
            return name
        package = positional[1] if len(positional) > 1 else None
        args = call.child_by_field_name("arguments")
        for arg in args.named_children if args is not None else ():
            key = arg.child_by_field_name("name") if arg.type == "keyword_argument" else None
            if key is not None and self.text(key) == "package":
                package = arg.child_by_field_name("value")
        if package is None or package.type != "identifier" or self.text(package) != "__package__":
            return None
        rest = name.lstrip(".")
        return self._absolute_module(len(name) - len(rest), rest)

    def _dict_items(self, node: ts.Node) -> list[dict] | None:
        """[{key, value, line, col}] for a dict literal of str keys whose values
        are names, else None. A repeated key keeps its first place and its
        last value, as the dict does at runtime."""
        items: dict[str, dict | None] = {}
        for child in node.named_children:
            if child.type == "comment":
                continue
            if child.type != "pair":
                return None
            key = self._string(child.child_by_field_name("key"))
            if key is None:
                return None
            value = child.child_by_field_name("value")
            names = _chain(value)
            items[key] = None
            if names:
                line, col = self.src.pos(names[-1])
                items[key] = {"key": key, "value": self.text(value), "line": line, "col": col}
        if any(item is None for item in items.values()):
            return None
        return list(items.values())

    def _reference_context(self, node: ts.Node) -> str | None:
        """How an identifier uses its name, as name_references reports it:
        subscript_call (`NAME[k](...)`), get_call (`NAME.get(...)`), in_test
        (`x in NAME`), store, del or other. None when the identifier is not a
        reference: an attribute name, a keyword-argument name, or a module
        path inside an import statement."""
        parent = node.parent
        if parent is None:
            return "other"
        if parent.type in ("attribute", "keyword_argument") and \
                parent.child_by_field_name("attribute" if parent.type == "attribute" else "name") == node:
            return None
        grand = parent.parent
        called = grand is not None and grand.type == "call" and \
            grand.child_by_field_name("function") == parent
        if parent.type == "subscript" and parent.child_by_field_name("value") == node:
            return "subscript_call" if called else "other"
        if parent.type == "attribute":
            attr = parent.child_by_field_name("attribute")
            return "get_call" if called and self.text(attr) == "get" else "other"
        if parent.type == "comparison_operator":
            index = next(i for i, child in enumerate(parent.children) if child == node)
            previous = " ".join(self.text(parent.children[index - 1]).split()) if index else ""
            return "in_test" if previous in ("in", "not in") else "other"
        if parent.type == "dotted_name":
            holder = parent.parent
            if holder is not None and holder.type in ("import_statement", "aliased_import",
                                                      "import_from_statement", "relative_import",
                                                      "future_import_statement"):
                if holder.type == "import_statement" and parent.named_children[0] == node:
                    return "store"
                if holder.type in ("import_from_statement", "future_import_statement") and \
                        holder.child_by_field_name("module_name") != parent:
                    return "store"
                return None
            if holder is not None and holder.type in ("case_pattern", "keyword_pattern") and \
                    parent.named_child_count == 1:
                return "store"
            return "other"
        if parent.type in ("function_definition", "class_definition", "named_expression",
                           "default_parameter", "typed_default_parameter") and \
                parent.child_by_field_name("name") == node:
            return "store"
        if parent.type in ("parameters", "lambda_parameters", "typed_parameter",
                           "list_splat_pattern", "dictionary_splat_pattern", "splat_pattern",
                           "global_statement", "nonlocal_statement") or \
                (parent.type == "aliased_import" and parent.child_by_field_name("alias") == node):
            return "store" if parent.type not in ("global_statement", "nonlocal_statement") else "other"
        context = self._target_context(node)
        return {"store": "store", "augmented": "store", "del": "del"}.get(context, "other")

    def _references(self, names: set[str]) -> dict[str, list[tuple[int, int, str]]]:
        """(line, col, context) of every reference to each of `names`, in source order."""
        found: dict[str, list[tuple[int, int, str]]] = {name: [] for name in names}
        stack = [self.src.tree.root_node]
        while stack:
            node = stack.pop()
            stack.extend(reversed(node.children))
            if node.type != "identifier":
                continue
            name = self.text(node)
            if name in found:
                context = self._reference_context(node)
                if context is not None:
                    line, col = self.src.pos(node)
                    found[name].append((line, col, context))
        return found

    def _finish_single_bindings(self) -> None:
        """Keep candidates bound exactly once and not declared global/nonlocal
        inside; dict tables get `escapes` (the in-file half of R9)."""
        kept: dict[int, dict[str, dict]] = {}
        tables: set[str] = set()
        for key, candidates in self.candidates.items():
            counts, excluded = self.counts[key], self.excluded[key]
            kept[key] = {name: record for name, record in candidates.items()
                         if counts.get(name) == 1 and name not in excluded}
            tables.update(n for n, r in kept[key].items() if r["rhs_kind"] == "dict_literal")
        references = self._references(tables) if tables else {}
        for member in self.members.values():
            out = {}
            for name, record in kept.get(id(member), {}).items():
                if record["rhs_kind"] == "dict_literal":
                    escapes = any(
                        context not in ("subscript_call", "get_call", "in_test")
                        and (context, line, col) != ("store", record["line"], record["col"])
                        for line, col, context in references[name])
                    record = dict(record, escapes=escapes)
                out[name] = record
            member["single_bindings"] = out

    # ---------------------------------------------------------------- imports, exports

    def _register_imports(self) -> None:
        for node_type in ("import_statement", "import_from_statement", "future_import_statement"):
            self._observe(node_type, self._record_import)
        self._observe("assignment", self._all_assign)
        self._observe("augmented_assignment", self._all_assign)
        self._observe("call", self._all_call)

    def _import_context(self, ctx: _Ctx) -> str:
        """`function` inside a def or lambda; else `type_checking` in a
        TYPE_CHECKING-only branch; else the innermost block's kind, or `top`."""
        if ctx.member["member_kind"] != "module_body":
            return "function"
        if any(block.type_checking for block in ctx.blocks):
            return "type_checking"
        if not ctx.blocks:
            return "top"
        return {"if": "if", "match": "if", "try": "try", "loop": "loop",
                "with": "with"}[ctx.blocks[-1].kind]

    def _record_import(self, node: ts.Node, ctx: _Ctx) -> None:
        line, col = self.src.pos(node)
        for part in self._import_parts(node):
            names = []
            for name, alias, token, _ in part["names"]:
                n_line, n_col = self.src.pos(token)
                names.append({"name": name, "alias": alias, "line": n_line, "col": n_col})
            if part["star"] is not None:
                s_line, s_col = self.src.pos(part["star"])
                names = [{"name": "*", "alias": None, "line": s_line, "col": s_col}]
            self.imports.append({
                "kind": part["kind"],
                "module": self._absolute_module(part["level"], part["module"]),
                "raw": "." * part["level"] + part["module"], "level": part["level"],
                "names": names, "line": line, "col": col,
                "context": self._import_context(ctx), "condition": self._condition(ctx.blocks),
                "block_id": ctx.blocks[-1].id if ctx.blocks else None,
                "type_checking": ctx.type_checking})

    def _all_assign(self, node: ts.Node, ctx: _Ctx) -> None:
        """`__all__ = [...]` and `__all__ += [...]` at module level."""
        left = node.child_by_field_name("left")
        value = node.child_by_field_name("right")
        if ctx.binder is self.module_scope and left is not None and value is not None \
                and left.type == "identifier" and self.text(left) == "__all__":
            self.all_values.append(("=" if node.type == "assignment" else "+=", value))

    def _all_call(self, node: ts.Node, ctx: _Ctx) -> None:
        """`__all__.extend([...])` and `__all__.append("x")` at module level."""
        if ctx.binder is not self.module_scope:
            return
        fn = node.child_by_field_name("function")
        names = _chain(fn)
        if not names or len(names) != 2 or self.text(names[0]) != "__all__":
            return
        method = self.text(names[1])
        positional = self._positional(node)
        if method in ("extend", "append") and len(positional) == 1:
            self.all_values.append((method, positional[0]))

    def _exports(self) -> tuple[list[str], bool]:
        """(exports, exports_exact): the literal `__all__` names, or the public
        module names when there is no `__all__`; a computed `__all__` gives
        the public names with exports_exact False."""
        public = [n for n in self.module_cls["defines"] if not n.startswith("_") and n != "*"]
        if "__all__" not in self.module_cls["defines"]:
            return public, True
        if not self.all_values or len(self.bindings.get("__all__", [])) != sum(
                1 for op, _ in self.all_values if op in ("=", "+=")):
            return public, False
        out: list[str] = []
        for op, value in self.all_values:
            value = _unparen(value)
            if op == "append":
                items = [value]
            elif value is not None and value.type in ("list", "tuple"):
                items = [c for c in value.named_children if c.type != "comment"]
            else:
                return public, False
            for item in items:
                text = self._string(item)
                if text is None:
                    return public, False
                if text not in out:
                    out.append(text)
        return out, True

    def _attribute_names(self) -> list[str]:
        names: set[str] = set()
        stack = [self.src.tree.root_node]
        while stack:
            node = stack.pop()
            stack.extend(node.named_children)
            if node.type == "attribute":
                attr = node.child_by_field_name("attribute")
                if attr is not None:
                    names.add(self.text(attr))
            elif node.type == "dotted_name":
                idents = [c for c in node.named_children if c.type == "identifier"]
                skip = 0 if node.parent is not None and node.parent.type == "relative_import" else 1
                names.update(self.text(i) for i in idents[skip:])
        return sorted(names)

    # ---------------------------------------------------------------- output

    def _find_errors(self) -> None:
        """`syntax_errors`: lines of ERROR and missing nodes plus the line of
        the first error CPython's own parser reports (it only parses, nothing
        runs); also the nodes' start bytes, for broken headers."""
        lines: set[int] = set()
        root = self.src.tree.root_node
        stack = [root] if root.has_error else []
        while stack:
            node = stack.pop()
            if node.type == "ERROR" or node.is_missing:
                lines.add(node.start_point.row + 1)
                self.error_starts.append(node.start_byte)
            if node.has_error:
                stack.extend(node.children)
        cpython = _compile_error(self.src.text)
        if cpython is not None:
            lines.add(cpython)
        self.syntax_errors = sorted(lines)
        self.error_starts.sort()

    def record(self, module: str | None, unit: str, origin: str) -> dict:
        self._finish_single_bindings()
        by_owner: dict[str, list[dict]] = defaultdict(list)
        for qualname, member in self.members.items():
            member["sites"].sort(key=lambda s: (s["line"], s["col"], s["kind"]))
            by_owner[self.owner_of[qualname]].append(member)
        classes = []
        for qualname, cls in self.classes.items():
            cls["members"] = by_owner.get(qualname, [])
            classes.append(cls)
        exports, exact = self._exports()
        return {
            "sha256": "", "module": module, "unit": unit, "origin": origin,
            "syntax_errors": self.syntax_errors, "omitted_definitions": self.omitted,
            "classes": classes, "imports": self.imports, "bindings": self.bindings,
            "exports": exports, "exports_exact": exact,
            "attribute_names": self._attribute_names(),
            "annotation_calls": self.annotation_calls,
        }


def _compile_error(text: str) -> int | None:
    """Line of the first error CPython's own parser reports (nothing runs), else None."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(text)
    except SyntaxError as exc:
        return exc.lineno or 1
    except (ValueError, MemoryError, RecursionError):
        return 1
    return None



def parse_entities(relpath: str, content: str, *, module: str | None, unit: str,
                   origin: str, filters: SiteFilters) -> dict:
    """One entities.json v1 FileRecord (master plan C2) for a decoded source file.

    In a file with syntax errors (tree-sitter's, or the first one CPython's
    own parser reports), definitions on or after the first error line are
    omitted and counted in "omitted_definitions"; their sites go to the
    nearest kept member. Sites from that line on, inside ERROR nodes and in
    a def/class whose header is broken carry "error_region": true, so gate
    G9 leaves them unresolved (spec amendment A4).
    "sha256" is left empty: the caller fills it with the SHA-256 of the file's
    raw bytes (pipeline.source_hash), the value Phase 1 stores in data.file_hashes.
    """
    extractor = _Extractor(_Source(content), relpath=relpath, module=module, filters=filters)
    return extractor.run().record(module, unit, origin)


def scan_definitions(content: str) -> tuple[frozenset[str], frozenset[str]]:
    """First pass: (dunder methods defined in class bodies, property names). No sites."""
    extractor = _Extractor(_Source(content), full=False).run()
    dunders: set[str] = set()
    properties: set[str] = set()
    for qualname, member in extractor.members.items():
        if extractor.owner_of[qualname] == "<module>":
            continue
        kind = member["member_kind"]
        if kind.startswith("property_"):
            properties.add(member["name"])
        elif kind in ("method", "classmethod", "staticmethod") and _is_dunder(member["name"]):
            dunders.add(member["name"])
    return frozenset(dunders), frozenset(properties)


def _contains(ranges: list[list[int]], line: int, col: int) -> bool:
    return any((r[0], r[1]) <= (line, col) < (r[2], r[3]) for r in ranges)


def qualname_at(content: str, line: int, col: int) -> tuple[str, str] | None:
    """(qualname, kind) of the def/class whose name range contains (1-based line, UTF-16 col)."""
    extractor = _Extractor(_Source(content), full=False).run()
    for qualname, cls in extractor.classes.items():
        if qualname != "<module>" and _contains(cls["name_ranges"], line, col):
            return qualname, "class"
    for qualname, member in extractor.members.items():
        if member["member_kind"] not in ("module_body", "lambda") and \
                _contains(member["name_ranges"], line, col):
            return qualname, "method"
    return None


def name_references(content: str, name: str) -> list[dict]:
    """Every reference to `name` in a file: {"line", "col", "context"} with
    context subscript_call|get_call|in_test|store|del|other (C6, R9's escape
    check). Local bindings that shadow a module-level name are not told apart,
    so the list can only be longer than the module name's own references."""
    extractor = _Extractor(_Source(content), full=False)
    return [{"line": line, "col": col, "context": context}
            for line, col, context in extractor._references({name})[name]]


# ===================================================================
# Chunking for Gemini (spec §4.5)
# ===================================================================

def _split_text(text: str, header: str, max_chars: int) -> list[str]:
    """Character-split an oversized unit; every part starts with a context header."""
    step = max(1, max_chars - 200)
    return [f"{header} part {i + 1}\n{text[pos:pos + step]}"
            for i, pos in enumerate(range(0, len(text), step))]


def _class_units(node: ts.Node, src: _Source, max_chars: int) -> list[str]:
    """A class that does not fit, one unit per body statement with the class header;
    a class without body statements is split by characters like any other unit."""
    cls = node if node.type == "class_definition" else node.child_by_field_name("definition")
    body = cls.child_by_field_name("body")
    if body is None or not body.named_children:
        return _split_text(src.text_of(node), f"# {node.type} line {node.start_point.row + 1}",
                           max_chars)
    header = src.data[node.start_byte:body.start_byte].decode("utf-8", errors="replace").rstrip()
    units = []
    for stmt in body.named_children:
        text = src.text_of(stmt)
        unit = f"{header}\n    # ...\n    {text}"
        if len(unit) <= max_chars:
            units.append(unit)
        else:
            units.extend(_split_text(text, f"{header}  # member line {stmt.start_point.row + 1}",
                                     max_chars))
    return units


def chunk_by_structure(content: str, max_chars: int) -> list[str]:
    """Split a Python file into chunks of at most about `max_chars` characters.

    Units are the top-level statements; each top-level def and class is one
    unit. A class that does not fit is split per body statement with its
    header repeated; any other unit that does not fit is split by characters
    with a header. Units are packed greedily in source order.
    """
    if not content.strip():
        return []
    src = _Source(content)
    budget = max(1, int(max_chars * 0.95))
    units: list[str] = []
    for node in src.tree.root_node.children:
        text = src.text_of(node)
        if not text.strip():
            continue
        if len(text) <= budget:
            units.append(text)
        elif _is_class(node):
            units.extend(_class_units(node, src, budget))
        else:
            units.extend(_split_text(text, f"# {node.type} line {node.start_point.row + 1}",
                                     budget))
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for unit in units:
        cost = len(unit) + 2
        if current and size + cost > max_chars:
            chunks.append("\n\n".join(current))
            current, size = [], 0
        current.append(unit)
        size += cost
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def _is_class(node: ts.Node) -> bool:
    if node.type == "class_definition":
        return True
    if node.type == "decorated_definition":
        inner = node.child_by_field_name("definition")
        return inner is not None and inner.type == "class_definition"
    return False
