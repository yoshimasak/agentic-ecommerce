"""Framework layer (Phase 1.7): literal LangGraph, FastAPI, Cloud Tasks and
external-resource facts, read with tree-sitter.

``extract_frameworks(files, records, modules)`` is pure. ``files`` maps a
relpath to its decoded text, ``records`` maps it to its entities.json
FileRecord (Phase 1.5), and ``modules`` maps each module name that belongs to
exactly one file to that file. A per-file pass (``_extract_file``) runs for
every file inside a ``try``; cross-file linking runs after all files. A file
whose pass raises contributes no facts: ``stats["extraction_error"]`` goes up
by one and ``errors`` names it.

Only literal or certain facts are kept. Everything else is counted under
``py_model.FRAMEWORK_NOT_LINKED``. A fact belongs to the innermost member
around it (a class body belongs to the def or module around it). The rules:

- **Gate and builders.** A file is read for LangGraph only when it imports a
  ``langgraph`` module. A builder is a Name assigned once in a scope from
  ``StateGraph(...)`` imported from ``langgraph.graph`` or
  ``langgraph.graph.state``. Its ``add_node``, ``add_edge``,
  ``add_conditional_edges``, ``add_sequence``, ``set_entry_point``,
  ``set_finish_point``, ``set_conditional_entry_point`` and ``compile`` calls
  in that scope, with LangGraph's keyword names too, define one graph. A
  member that returns the builder's ``compile(...)``, directly or through a
  Name, is a builder function.
- **Functions.** A name resolves by the first rule that gives one target: a
  def nested directly in the scope of the call, a top-level def of the file,
  ``from <in-repo module> import name`` of a top-level def, ``self.<m>``
  inside a method, ``partial(x, ...)`` with x resolved by those four rules,
  and a lambda.
- **Classes.** A state schema is a top-level class of the file, a top-level
  class imported from an in-repo module, or ``<module alias>.<Class>``.
- **Positions.** Lines are those of Phase 1.5 (the same normalized text).
  Scope qualnames follow PEP 3155 and the FileRecord, and every Ref names a
  member or a top-level class that the FileRecord holds.
- **SDK gates.** Routes need a ``fastapi`` import; task sites and queues
  ``google.cloud.tasks_v2`` or ``google.cloud.tasks``; Firestore paths
  ``google.cloud.firestore`` or ``google.cloud.firestore_v1``; prompts
  ``langfuse``; the Agent Search path helpers a ``google.cloud.discoveryengine``
  prefix. Any import form counts. Env-var reads and Agent Search names need
  no gate.
- **Routes.** An app or router is a Name assigned once from ``FastAPI(...)`` or
  ``APIRouter(...)``; a router keeps its literal ``prefix=``.
  ``@<var>.get|post|...``, ``@<var>.api_route(path, methods=[...])``,
  ``@<var>.websocket(path)`` and ``<var>.add_api_route(path, endpoint,
  methods=[...])`` register routes on a literal path. A same-file
  ``include_router(<router>, prefix=...)`` puts its prefix in front of the
  router's prefix. ``app`` is the declaring variable.
- **Task sites.** A member that calls ``.create_task(...)``. Its target comes
  from ``HttpRequest(url=..., http_method=...)`` or a
  ``{"http_request": {"url": ...}}`` dict in that member, and its queue from
  ``queue_path(...)`` there or in its class's ``__init__``. After all files, a
  site links to the one route of the repo with its method and path.
- **Resources.** Each maximal ``.collection``/``.collection_group``/
  ``.document`` chain names its deepest Firestore collection, with ``*`` for a
  non-literal segment. Langfuse ``get_prompt``/``create_prompt`` names, Agent
  Search resource names and path helpers, ``queue_path`` queues, and
  ``os.environ``/``os.getenv`` reads. A name may be a literal, an f-string
  (``*`` per formatted segment), or a Name bound once to a literal in the member
  or at module level, or imported from an in-repo module that binds it so.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple
from urllib.parse import urlsplit

import tree_sitter as ts

from .py_model import (HTTP_METHODS, FrameworkFacts, LgEdgeFact, LgGraphFact, LgNodeFact, Ref,
                       ResourceFact, RouteFact, StateAccessFact, StateKeyFact, TaskSiteFact)
from .treesitter_parser import _Source, _chain, _unparen

_STATE_GRAPH = frozenset({"langgraph.graph.StateGraph", "langgraph.graph.state.StateGraph"})
_BUILDER_METHODS = frozenset({
    "add_node", "add_edge", "add_conditional_edges", "add_sequence", "set_entry_point",
    "set_finish_point", "set_conditional_entry_point", "compile"})
_INVOKE_METHODS = frozenset({"invoke", "ainvoke", "stream", "astream", "batch", "abatch"})
# Bases that give a schema no keys: they are not counted as external_schema_base.
_KEYLESS_BASES = frozenset({"TypedDict", "Generic", "Protocol", "object", "BaseModel"})
_MAX_BASE_DEPTH = 5
_METHOD_KINDS = frozenset({"method", "classmethod"})  # the state is their second parameter
_START, _END = "__start__", "__end__"
_TARGET_CONTAINERS = frozenset({
    "pattern_list", "tuple_pattern", "list_pattern", "tuple", "list", "list_splat_pattern",
    "parenthesized_expression", "expression_list", "as_pattern_target", "list_splat"})

# SDK gates: an imported module equal to a root or below it opens the gate.
_GATES: dict[str, tuple[str, ...]] = {
    "fastapi": ("fastapi",),
    "tasks": ("google.cloud.tasks_v2", "google.cloud.tasks"),
    "firestore": ("google.cloud.firestore", "google.cloud.firestore_v1"),
    "langfuse": ("langfuse",),
}
_SEARCH_GATE = "google.cloud.discoveryengine"     # a string prefix: _v1, _v1beta and so on
# Env-var reads and Agent Search names need no gate; a file without these words has neither.
_MAY_NAME_UNGATED = re.compile(r"environ|getenv|projects").search
_ROUTE_DECORATORS = {
    "get": "GET", "post": "POST", "put": "PUT", "patch": "PATCH", "delete": "DELETE",
    "options": "OPTIONS", "head": "HEAD", "trace": "TRACE", "websocket": "WEBSOCKET"}
_ROUTE_CALLS = frozenset({*_ROUTE_DECORATORS, "api_route", "add_api_route", "include_router"})
_ROUTE_METHODS = frozenset(HTTP_METHODS) - {"WEBSOCKET"}    # the values of methods=[...]
# Cloud Tasks HttpMethod members; an int literal n names the n-th (POST = 1 ... OPTIONS = 7).
_TASK_METHODS = ("POST", "GET", "HEAD", "PUT", "DELETE", "PATCH", "OPTIONS")
_CHAIN_METHODS = frozenset({"collection", "collection_group", "document"})
_SEARCH_NAME = re.compile(
    r"projects/[^/\s]+/locations/[^/\s]+/(?:collections/[^/\s]+/)?"
    r"(?P<kind>engines|dataStores)/(?P<id>[^/\s]+)(?:/servingConfigs/(?P<config>[^/\s]+))?")
# A str.format field or a % conversion: a template's formatted part. Agent Search ids follow
# RFC-1034, so no real id holds these characters.
_TEMPLATE_FIELD = re.compile(r"[{}%]").search
# helper -> (parameters, name template, resource kind), as discoveryengine_v1 formats them
_SEARCH_HELPERS: dict[str, tuple[tuple[str, ...], str, str]] = {
    "serving_config_path": (
        ("project", "location", "data_store", "serving_config"),
        "projects/{}/locations/{}/dataStores/{}/servingConfigs/{}", "search_serving_config"),
    "data_store_path": (
        ("project", "location", "data_store"), "projects/{}/locations/{}/dataStores/{}",
        "search_data_store"),
}


def _line(node: ts.Node) -> int:
    return node.start_point.row + 1


def _at(items: list, index: int):
    return items[index] if index < len(items) else None


def _elements(node: ts.Node | None) -> list[ts.Node]:
    """Named children without comments."""
    return [c for c in node.named_children if c.type != "comment"] if node is not None else []


def _return_value(statement: ts.Node) -> ts.Node | None:
    return next(iter(_elements(statement)), None)


def _attribute_name(call: ts.Node, text) -> str | None:
    """The method name of a `<receiver>.<name>(...)` call, else None."""
    fn = _unparen(call.child_by_field_name("function"))
    if fn is None or fn.type != "attribute" or fn.child_by_field_name("attribute") is None:
        return None
    return text(fn.child_by_field_name("attribute"))


def _call_line(call: ts.Node) -> int:
    """The line of a call's method name (`.collection(` of a chain over several lines),
    else of the call."""
    fn = _unparen(call.child_by_field_name("function"))
    name = fn.child_by_field_name("attribute") if fn is not None and fn.type == "attribute" \
        else None
    return _line(name if name is not None else call)


def _segments(pieces: list[str | None]) -> list[str]:
    """`/`-separated segments of a name's pieces; a segment with a formatted part is `*`."""
    segments: list[str] = []
    current, hole = "", False
    for piece in pieces:
        if piece is None:
            hole = True
            continue
        for index, part in enumerate(piece.split("/")):
            if index:
                segments.append("*" if hole else current)
                current, hole = "", False
            current += part
    segments.append("*" if hole else current)
    return segments


def _dynamic(segments: list[str]) -> bool:
    return all(segment == "*" for segment in segments)


# ===================================================================
# One parsed file: scopes, bindings and graph builders
# ===================================================================


class _Binding(NamedTuple):
    scope: "_Scope"
    kind: str                     # assign|def|class|param|module|from|other
    payload: object               # assigned value, def/class node, module, (module, name)


class _Scope:
    """A module, class, def or lambda scope. The lists hold its own code only:
    nested defs, lambdas and classes have scopes of their own; comprehensions
    belong to the scope that runs them."""

    def __init__(self, node: ts.Node, kind: str, qualname: str, parent: "_Scope | None",
                 params: list[str], member_kind: str) -> None:
        self.node = node
        self.kind = kind                      # module|class|function|lambda
        self.qualname = qualname              # "<module>" for the module
        self.parent = parent
        self.params = params                  # in order; "*a" and "**k" for star parameters
        self.member_kind = member_kind        # from the FileRecord; "" when it has no member
        self.body: ts.Node | None = None      # a lambda's expression
        self.binds: dict[str, list[tuple[str, object]]] = {}
        self.calls: list[ts.Node] = []
        self.returns: list[ts.Node] = []
        self.subscripts: list[ts.Node] = []
        self.assignments: list[ts.Node] = []
        self.dicts: list[ts.Node] = []
        self.strings: list[ts.Node] = []      # strings and implicit concatenations, outermost

    def bind(self, name: str, kind: str, payload: object = None) -> None:
        self.binds.setdefault(name, []).append((kind, payload))


def _member_scope(scope: _Scope) -> _Scope:
    """The innermost scope that is a FileRecord member: `scope` itself, or for a class body
    the def or module around it."""
    while not scope.member_kind and scope.parent is not None:
        scope = scope.parent
    return scope


@dataclass
class _Builder:
    scope: _Scope
    var: str
    key: str                                  # "<relpath>|<holder>|<var>"
    line: int
    start: int                                # start byte of the StateGraph(...) call
    schema: ts.Node | None                    # the state schema argument
    calls: list[tuple[str, ts.Node]] = field(default_factory=list)
    name: str = ""
    returned: bool = False                    # its holder returns its compile(...)


class _File:
    """A file parsed with Phase 1.5's parser and line normalization."""

    def __init__(self, relpath: str, text: str, record: dict) -> None:
        self.relpath = relpath
        self.src = _Source(text)
        self.members = {m["qualname"]: m for c in record.get("classes", ()) for m in c["members"]}
        self.from_modules = {(i["line"], i.get("raw")): i["module"]
                             for i in record.get("imports", ()) if i.get("kind") == "from"}
        self.scopes: list[_Scope] = []
        self.by_node: dict[int, _Scope] = {}
        self.by_qualname: dict[str, _Scope] = {}
        self.builders: dict[tuple[int, str], _Builder] = {}
        root = self.src.tree.root_node
        self.module = self._scope(root, "module", "<module>", None, [], "module_body")
        self._walk(root)

    def text(self, node: ts.Node) -> str:
        return self.src.text_of(node)

    # ------------------------------------------------------------ walk

    def _scope(self, node: ts.Node, kind: str, qualname: str, parent: _Scope | None,
               params: list[str], member_kind: str) -> _Scope:
        scope = _Scope(node, kind, qualname, parent, params, member_kind)
        self.scopes.append(scope)
        self.by_node[node.id] = scope
        self.by_qualname[qualname] = scope
        return scope

    def _walk(self, root: ts.Node) -> None:
        binders = {
            "assignment": self._bind_assignment,
            "augmented_assignment": lambda n, s: self._bind_targets(
                n.child_by_field_name("left"), s),
            "named_expression": self._bind_walrus,
            "for_statement": lambda n, s: self._bind_targets(n.child_by_field_name("left"), s),
            "as_pattern": lambda n, s: self._bind_targets(n.child_by_field_name("alias"), s),
            "delete_statement": lambda n, s: [self._bind_targets(c, s) for c in n.named_children],
            "global_statement": lambda n, s: self._bind_targets(n, s, container=True),
            "nonlocal_statement": lambda n, s: self._bind_targets(n, s, container=True),
            "import_statement": self._bind_import,
            "import_from_statement": self._bind_import,
        }
        stack = [(child, self.module) for child in reversed(root.named_children)]
        while stack:
            node, scope = stack.pop()
            kind = node.type
            if kind in ("function_definition", "lambda", "class_definition"):
                stack.extend(reversed(self._enter(node, scope)))
                continue
            if kind == "call":
                scope.calls.append(node)
            elif kind == "return_statement":
                scope.returns.append(node)
            elif kind == "subscript":
                scope.subscripts.append(node)
            elif kind == "dictionary":
                scope.dicts.append(node)
            elif kind in ("string", "concatenated_string"):
                if node.parent is None or node.parent.type != "concatenated_string":
                    scope.strings.append(node)
            elif kind in binders:
                binders[kind](node, scope)
            stack.extend((child, scope) for child in reversed(node.named_children))

    def _enter(self, node: ts.Node, scope: _Scope) -> list[tuple[ts.Node, _Scope]]:
        """Bind a def, lambda or class in `scope`; its children with the scope each runs in.

        Decorators, defaults, annotations and bases run in `scope`; the body in the new scope."""
        if node.type == "lambda":
            name, kind = f"<lambda@{_line(node)}>", "lambda"
        else:
            name_node = node.child_by_field_name("name")
            if name_node is None:
                return [(child, scope) for child in node.named_children]
            name = self.text(name_node)
            kind = "class" if node.type == "class_definition" else "function"
            scope.bind(name, "def" if kind == "function" else "class", node)
        qualname = self._qualname(scope, name, node)
        params = [] if kind == "class" else self._params(node.child_by_field_name("parameters"))
        member = self.members.get(qualname)
        inner = self._scope(node, kind, qualname, scope, params,
                            member["member_kind"] if member else "")
        for param in params:
            inner.bind(param.lstrip("*"), "param")
        body = node.child_by_field_name("body")
        if kind == "lambda":
            inner.body = body
        return [(child, inner if body is not None and child.id == body.id else scope)
                for child in node.named_children]

    def _qualname(self, scope: _Scope, name: str, node: ts.Node) -> str:
        """PEP 3155 qualname as Phase 1.5 writes it; a property accessor gets its
        {get}/{set}/{del} suffix from the FileRecord member on the same line."""
        if scope.kind == "module":
            base = name
        elif scope.kind == "class":
            base = f"{scope.qualname}.{name}"
        else:
            base = f"{scope.qualname}.<locals>.{name}"
        if scope.kind == "class" and node.type == "function_definition":
            for qualname in (base, base + "{get}", base + "{set}", base + "{del}"):
                member = self.members.get(qualname)
                if member is not None and member["start_line"] == _line(node):
                    return qualname
        return base

    def _params(self, params: ts.Node | None) -> list[str]:
        out: list[str] = []
        for p in _elements(params):
            node = p
            if p.type in ("typed_parameter", "typed_default_parameter", "default_parameter"):
                node = p.child_by_field_name("name") or next(
                    (c for c in p.named_children if c.type in (
                        "identifier", "list_splat_pattern", "dictionary_splat_pattern")), None)
            if node is None:
                continue
            if node.type == "identifier":
                out.append(self.text(node))
            elif node.type in ("list_splat_pattern", "dictionary_splat_pattern"):
                ident = next((c for c in node.named_children if c.type == "identifier"), None)
                if ident is not None:
                    stars = "*" if node.type == "list_splat_pattern" else "**"
                    out.append(stars + self.text(ident))
        return out

    def _bind_assignment(self, node: ts.Node, scope: _Scope) -> None:
        scope.assignments.append(node)
        value = node.child_by_field_name("right")
        if value is None:
            return                            # an annotation alone binds nothing
        while value.type == "assignment" and value.child_by_field_name("right") is not None:
            value = value.child_by_field_name("right")      # a = b = value
        left = _unparen(node.child_by_field_name("left"))
        if left is not None and left.type == "identifier":
            scope.bind(self.text(left), "assign", value)
        else:
            self._bind_targets(left, scope)

    def _bind_walrus(self, node: ts.Node, scope: _Scope) -> None:
        name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
        if name is not None:
            scope.bind(self.text(name), "assign" if value is not None else "other", value)

    def _bind_targets(self, target: ts.Node | None, scope: _Scope, container: bool = False) -> None:
        """Bind the names of an assignment target, or of a global/nonlocal list, as unknown."""
        stack = list(target.named_children) if container and target is not None else (
            [target] if target is not None else [])
        while stack:
            node = stack.pop()
            if node.type == "identifier":
                scope.bind(self.text(node), "other")
            elif node.type in _TARGET_CONTAINERS:
                stack.extend(node.named_children)

    def _bind_import(self, node: ts.Node, scope: _Scope) -> None:
        if node.type == "import_statement":
            for item in node.children_by_field_name("name"):
                aliased = item.type == "aliased_import"
                dotted = item.child_by_field_name("name") if aliased else item
                if dotted is None:
                    continue
                module = ".".join(self.text(i) for i in dotted.named_children
                                  if i.type == "identifier")
                if aliased and item.child_by_field_name("alias") is not None:
                    scope.bind(self.text(item.child_by_field_name("alias")), "module", module)
                elif module:
                    head = module.split(".", 1)[0]
                    scope.bind(head, "module", head)
            return
        source = node.child_by_field_name("module_name")
        raw = self.text(source) if source is not None else ""
        module = self.from_modules.get((_line(node), raw), None if raw.startswith(".") else raw)
        for item in node.children_by_field_name("name"):
            aliased = item.type == "aliased_import"
            dotted = item.child_by_field_name("name") if aliased else item
            alias = item.child_by_field_name("alias") if aliased else None
            if dotted is not None:
                name = self.text(dotted)
                scope.bind(self.text(alias) if alias is not None else name, "from", (module, name))

    # ------------------------------------------------------------ lookups

    def binding(self, scope: _Scope, name: str) -> _Binding | None:
        """The one binding of `name` seen from `scope` (Python's lexical rule:
        enclosing class bodies are skipped); None when the binding scope binds it
        more than once (repeated identical imports count once) or nothing binds it."""
        current: _Scope | None = scope
        while current is not None:
            if name in current.binds and (current is scope or current.kind != "class"):
                entries = current.binds[name]
                if len(set(entries)) != 1:
                    return None
                kind, payload = entries[0]
                return _Binding(current, kind, payload)
            current = current.parent
        return None

    def dotted(self, scope: _Scope, expr: ts.Node | None) -> str | None:
        """Absolute dotted name of a name or attribute chain whose head is imported."""
        parts = _chain(expr)
        if not parts:
            return None
        bound = self.binding(scope, self.text(parts[0]))
        if bound is None:
            return None
        if bound.kind == "module":
            base = bound.payload
        elif bound.kind == "from" and bound.payload[0]:
            base = f"{bound.payload[0]}.{bound.payload[1]}"
        else:
            return None
        return ".".join([base, *(self.text(p) for p in parts[1:])])

    def string(self, node: ts.Node | None) -> str | None:
        """Value of a plain str literal (implicit concatenation allowed, also over several
        lines; no f-strings, no bytes)."""
        node = _unparen(node)
        if node is None or node.type not in ("string", "concatenated_string"):
            return None
        try:
            value = ast.literal_eval(f"({self.text(node)})")
            if isinstance(value, str):
                value.encode("utf-8")
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            return None
        return value if isinstance(value, str) else None

    def pieces(self, node: ts.Node | None) -> list[str | None] | None:
        """The literal pieces of a str literal, an implicit concatenation or an f-string, with
        None for each formatted part; None for anything else (bytes, non-strings)."""
        node = _unparen(node)
        if node is None or node.type not in ("string", "concatenated_string"):
            return None
        try:
            tree = ast.parse(f"({self.text(node)})", mode="eval").body
            values = tree.values if isinstance(tree, ast.JoinedStr) else [tree]
            out: list[str | None] = []
            for value in values:
                if isinstance(value, ast.FormattedValue):
                    out.append(None)
                elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                    value.value.encode("utf-8")
                    out.append(value.value)
                else:
                    return None
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            return None
        return out

    def name_of(self, node: ts.Node | None) -> str | None:
        node = _unparen(node)
        return self.text(node) if node is not None and node.type == "identifier" else None

    def args(self, call: ts.Node) -> tuple[list[ts.Node], dict[str, ts.Node]]:
        """(positional arguments up to the first *args, keyword arguments by name)."""
        positional: list[ts.Node] = []
        keywords: dict[str, ts.Node] = {}
        args = call.child_by_field_name("arguments")
        starred = False
        for arg in _elements(args) if args is not None and args.type == "argument_list" else ():
            if arg.type == "keyword_argument":
                key, value = arg.child_by_field_name("name"), arg.child_by_field_name("value")
                if key is not None and value is not None:
                    keywords[self.text(key)] = value
            elif arg.type == "list_splat":
                starred = True
            elif arg.type != "dictionary_splat" and not starred:
                positional.append(arg)
        return positional, keywords

    def end_name(self, scope: _Scope, expr: ts.Node | None) -> str | None:
        """A node name: a str literal, or __start__/__end__ for langgraph's START/END."""
        expr = _unparen(expr)
        literal = self.string(expr)
        if literal is not None or expr is None:
            return literal
        dotted = self.dotted(scope, expr) if expr.type in ("identifier", "attribute") else None
        if dotted is not None and dotted.split(".", 1)[0] == "langgraph":
            return {"START": _START, "END": _END}.get(dotted.rsplit(".", 1)[-1])
        return None

    def dict_keys(self, node: ts.Node) -> list[tuple[str, int]]:
        """(key, line) of the str-literal keys of a dict literal; **spread is ignored."""
        out = []
        for pair in _elements(node):
            key = pair.child_by_field_name("key") if pair.type == "pair" else None
            literal = self.string(key)
            if literal is not None:
                out.append((literal, _line(key)))
        return out

    def subscript_key(self, node: ts.Node) -> str | None:
        """The key of `x["k"]`: one str-literal subscript."""
        keys = node.children_by_field_name("subscript")
        return self.string(keys[0]) if len(keys) == 1 else None

    def reducer(self, annotation: ts.Node) -> str:
        """The second argument of an Annotated[...] annotation, as written; else ""."""
        inner = next(iter(_elements(annotation)), None)
        args: list[ts.Node] = []
        if inner is not None and inner.type == "generic_type":
            head = next(iter(_elements(inner)), None)
            params = next((c for c in inner.named_children if c.type == "type_parameter"), None)
            if head is not None and _tail(self.text(head)) == "Annotated":
                args = _elements(params)
        elif inner is not None and inner.type == "subscript":
            value = inner.child_by_field_name("value")
            if value is not None and _tail(self.text(value)) == "Annotated":
                args = inner.children_by_field_name("subscript")
        return self.text(args[1]) if len(args) > 1 else ""

    # ------------------------------------------------------------ builders

    def builder_call(self, scope: _Scope, call: ts.Node) -> tuple[str, _Builder] | None:
        """(method, builder) when `call` is a builder method call written in the
        builder's own scope; chained calls (`g.add_node(...).add_edge(...)`) count."""
        fn = _unparen(call.child_by_field_name("function"))
        if fn is None or fn.type != "attribute":
            return None
        method = self.text(fn.child_by_field_name("attribute"))
        if method not in _BUILDER_METHODS:
            return None
        receiver = _unparen(fn.child_by_field_name("object"))
        while receiver is not None and receiver.type == "call":
            inner = _unparen(receiver.child_by_field_name("function"))
            if inner is None or inner.type != "attribute" or self.text(
                    inner.child_by_field_name("attribute")) not in _BUILDER_METHODS - {"compile"}:
                return None
            receiver = _unparen(inner.child_by_field_name("object"))
        if receiver is None or receiver.type != "identifier":
            return None
        builder = self.builders.get((scope.node.id, self.text(receiver)))
        return (method, builder) if builder is not None else None

    def compiled(self, scope: _Scope, expr: ts.Node | None) -> _Builder | None:
        """The builder whose compile(...) `expr` is, directly or through a Name bound once."""
        expr = _unparen(expr)
        if expr is not None and expr.type == "identifier":
            bound = self.binding(scope, self.text(expr))
            if bound is None or bound.kind != "assign":
                return None
            scope, expr = bound.scope, _unparen(bound.payload)
        if expr is None or expr.type != "call":
            return None
        found = self.builder_call(scope, expr)
        return found[1] if found is not None and found[0] == "compile" else None


def _tail(dotted: str) -> str:
    return dotted.rsplit(".", 1)[-1].strip()


def _is_store(node: ts.Node) -> bool:
    """`x["k"]` is the target of an assignment or a del, not a read."""
    parent = node.parent
    while parent is not None and parent.type in (
            "pattern_list", "tuple_pattern", "list_pattern", "parenthesized_expression",
            "expression_list"):
        node, parent = parent, parent.parent
    if parent is None:
        return False
    if parent.type == "assignment":
        left = parent.child_by_field_name("left")
        return left is not None and left.id == node.id
    return parent.type == "delete_statement"


def _imports_langgraph(record: dict) -> bool:
    return any((imp.get("module") or "").split(".", 1)[0] == "langgraph"
               for imp in record.get("imports", ()))


def _gates(record: dict) -> frozenset[str]:
    """The SDK gates a file's imports open, in any import form: `import m`, `import m as a`,
    `from m import x` and `from parent import m`."""
    modules: set[str] = set()
    for imp in record.get("imports", ()):
        module = imp.get("module") or ""
        if not module:
            continue
        modules.add(module)
        if imp.get("kind") == "from":
            modules.update(f"{module}.{n['name']}" for n in imp.get("names", ())
                           if n.get("name") and n["name"] != "*")
    gates = {gate for gate, roots in _GATES.items() for root in roots
             if any(m == root or m.startswith(root + ".") for m in modules)}
    if any(m.startswith(_SEARCH_GATE) for m in modules):
        gates.add("discoveryengine")
    return frozenset(gates)


def _find_builders(file: _File) -> list[_Builder]:
    """The file's StateGraph builders, each with its calls in source order."""
    builders: list[_Builder] = []
    for scope in file.scopes:
        if scope.kind not in ("module", "function"):
            continue
        for var, entries in scope.binds.items():
            if len(entries) != 1 or entries[0][0] != "assign":
                continue
            value = _unparen(entries[0][1])
            if value is None or value.type != "call" or file.dotted(
                    scope, value.child_by_field_name("function")) not in _STATE_GRAPH:
                continue
            positional, keywords = file.args(value)
            builder = _Builder(scope, var, f"{file.relpath}|{scope.qualname}|{var}", _line(value),
                               value.start_byte, keywords.get("state_schema", _at(positional, 0)))
            file.builders[(scope.node.id, var)] = builder
            builders.append(builder)
    builders.sort(key=lambda b: b.start)
    for scope in {id(b.scope): b.scope for b in builders}.values():
        for call in scope.calls:
            found = file.builder_call(scope, call)
            if found is not None:
                found[1].calls.append((found[0], call))
    for builder in builders:
        builder.calls.sort(key=lambda item: (item[1].start_byte, item[1].end_byte))
        names = [file.string(file.args(call)[1].get("name"))
                 for method, call in builder.calls if method == "compile"]
        builder.name = next((n for n in names if n is not None), None) or (
            builder.var if builder.scope.kind == "module" else builder.scope.qualname)
        builder.returned = builder.scope.kind == "function" and any(
            file.compiled(builder.scope, _return_value(ret)) is builder
            for ret in builder.scope.returns)
    return builders


def _extract_file(relpath: str, text: str, record: dict) -> dict:
    """The per-file pass: the parsed file, its graph builders and its SDK gates ({} for a
    file that can hold no framework fact)."""
    langgraph = _imports_langgraph(record)
    gates = _gates(record)
    if not langgraph and not gates and not _MAY_NAME_UNGATED(text):
        return {}
    file = _File(relpath, text, record)
    return {"file": file, "graphs": _find_builders(file) if langgraph else [], "gates": gates}


# ===================================================================
# Cross-file linking
# ===================================================================


@dataclass
class _Part:
    """The facts of one file, merged only when its linking succeeds."""
    graphs: list[LgGraphFact] = field(default_factory=list)
    nodes: list[LgNodeFact] = field(default_factory=list)
    edges: list[LgEdgeFact] = field(default_factory=list)
    access: list[StateAccessFact] = field(default_factory=list)
    routes: list[RouteFact] = field(default_factory=list)
    task_sites: list[TaskSiteFact] = field(default_factory=list)
    resources: list[ResourceFact] = field(default_factory=list)
    stats: Counter = field(default_factory=Counter)


class _Edges:
    """The edges and the START/END pseudo nodes of one graph."""

    def __init__(self, key: str, nodes: dict[str, LgNodeFact], stats: Counter) -> None:
        self.key, self.nodes, self.stats = key, nodes, stats
        self.pseudo: dict[str, LgNodeFact] = {}
        self.edges: dict[tuple[str, str, str, str], LgEdgeFact] = {}

    def known(self, name: str | None, line: int) -> bool:
        """A declared node, or START/END (made a pseudo node); else counts unknown_node."""
        if name in (_START, _END):
            if name not in self.pseudo:
                self.pseudo[name] = LgNodeFact(self.key, name, "start" if name == _START else "end",
                                               line)
            return True
        if name is not None and name in self.nodes:
            return True
        self.stats["unknown_node"] += 1
        return False

    def add(self, source: str, target: str, kind: str, branch: str, line: int,
            router: Ref | None = None) -> None:
        self.edges.setdefault((source, target, kind, branch),
                              LgEdgeFact(self.key, source, target, kind, branch, line, router))


class _Linker:
    def __init__(self, files: dict[str, str], records: dict[str, dict], modules: dict[str, str],
                 results: dict[str, dict], failed: set[str]) -> None:
        self.files, self.records, self.modules, self.failed = files, records, modules, failed
        self._files: dict[str, _File] = {rel: r["file"] for rel, r in results.items() if r}
        self._tops: dict[str, tuple[set[str], set[str]]] = {}
        self._access: dict[tuple[Ref, int], tuple[list, list] | None] = {}
        self._keys: dict[Ref, tuple[dict[str, tuple[str, str]], int] | None] = {}
        self.builder_fns: dict[Ref, str] = {}
        for relpath, result in results.items():
            for builder in result.get("graphs", ()):
                if builder.returned and builder.scope.qualname in result["file"].members:
                    self.builder_fns.setdefault((relpath, builder.scope.qualname), builder.key)

    def file(self, relpath: str) -> _File | None:
        """A file parsed on demand; None for a file whose per-file pass failed."""
        if relpath not in self._files:
            if relpath in self.failed or relpath not in self.files or relpath not in self.records:
                return None
            self._files[relpath] = _File(relpath, self.files[relpath], self.records[relpath])
        return self._files[relpath]

    def top_level(self, relpath: str) -> tuple[set[str], set[str]]:
        """(top-level function names, top-level class names) of a FileRecord."""
        if relpath not in self._tops:
            functions: set[str] = set()
            classes: set[str] = set()
            for cls in (self.records.get(relpath) or {}).get("classes", ()):
                if cls["qualname"] == "<module>":
                    functions.update(m["qualname"] for m in cls["members"]
                                     if m["member_kind"] == "function" and "." not in m["qualname"])
                elif "." not in cls["qualname"]:
                    classes.add(cls["qualname"])
            self._tops[relpath] = (functions, classes)
        return self._tops[relpath]

    # ------------------------------------------------------------ names

    def resolve_function(self, file: _File, scope: _Scope, expr: ts.Node | None,
                         extended: bool = True) -> tuple[Ref, int] | None:
        """(Ref, positional arguments bound by partial) of the function `expr` names.
        Rules 1-4 always; rules 5 (partial) and 6 (lambda) when `extended`."""
        expr = _unparen(expr)
        ref: Ref | None = None
        if expr is None:
            return None
        if expr.type == "identifier":
            ref = self._function_named(file, scope, file.text(expr))
        elif expr.type == "attribute":
            ref = self._self_method(file, scope, expr)
        elif extended and expr.type == "call":
            callee = _unparen(expr.child_by_field_name("function"))
            if callee is not None and file.text(callee) in ("partial", "functools.partial"):
                positional, _ = file.args(expr)
                inner = self.resolve_function(file, scope, _at(positional, 0), extended=False)
                return (inner[0], len(positional) - 1) if inner is not None else None
        elif extended and expr.type == "lambda":
            lam = file.by_node.get(expr.id)
            member = file.members.get(lam.qualname) if lam is not None else None
            if member is not None and member["definitions"] == 1:
                ref = (file.relpath, member["qualname"])
        return (ref, 0) if ref is not None else None

    def _function_named(self, file: _File, scope: _Scope, name: str) -> Ref | None:
        bound = file.binding(scope, name)
        if bound is None:
            return None
        if bound.kind == "def":
            if bound.scope is scope and scope.kind == "function":      # rule 1
                nested = file.by_node.get(bound.payload.id)
                member = file.members.get(nested.qualname) if nested is not None else None
                return (file.relpath, member["qualname"]) \
                    if member is not None and member["member_kind"] == "function" else None
            if bound.scope.kind == "module" and name in self.top_level(file.relpath)[0]:
                return (file.relpath, name)                               # rule 2
            return None
        if bound.kind == "from":                                          # rule 3
            module, imported = bound.payload
            relpath = self.modules.get(module) if module else None
            if relpath is not None and imported in self.top_level(relpath)[0]:
                return (relpath, imported)
        return None

    def _self_method(self, file: _File, scope: _Scope, expr: ts.Node) -> Ref | None:
        """Rule 4: `self.<m>` written in a method of the class that defines <m>."""
        receiver = file.name_of(expr.child_by_field_name("object"))
        if receiver is None or scope.kind != "function" or scope.parent is None \
                or scope.parent.kind != "class" or scope.member_kind not in _METHOD_KINDS \
                or not scope.params or scope.params[0] != receiver:
            return None
        qualname = f"{scope.parent.qualname}.{file.text(expr.child_by_field_name('attribute'))}"
        member = file.members.get(qualname)
        if member is None or member["member_kind"] not in ("method", "classmethod", "staticmethod"):
            return None
        return (file.relpath, qualname)

    def class_ref(self, file: _File, scope: _Scope, expr: ts.Node | None) -> Ref | None:
        """A top-level class of this file, one imported from an in-repo module, or
        `<module alias>.<Class>`."""
        expr = _unparen(expr)
        parts = _chain(expr)
        if not parts:
            return None
        bound = file.binding(scope, file.text(parts[0]))
        if bound is None:
            return None
        if len(parts) == 1:
            name = file.text(parts[0])
            if bound.kind == "class" and bound.scope.kind == "module" \
                    and name in self.top_level(file.relpath)[1]:
                return (file.relpath, name)
            if bound.kind == "from" and bound.payload[0]:
                relpath = self.modules.get(bound.payload[0])
                if relpath is not None and bound.payload[1] in self.top_level(relpath)[1]:
                    return (relpath, bound.payload[1])
            return None
        if bound.kind == "module":
            base = bound.payload
        elif bound.kind == "from" and bound.payload[0]:
            base = f"{bound.payload[0]}.{bound.payload[1]}"
        else:
            return None
        module = ".".join([base, *(file.text(p) for p in parts[1:-1])])
        relpath = self.modules.get(module)
        name = file.text(parts[-1])
        return (relpath, name) if relpath is not None and name in self.top_level(relpath)[1] \
            else None

    # ------------------------------------------------------------ function bodies

    def _function_scope(self, ref: Ref | None) -> tuple[_File, _Scope] | None:
        file = self.file(ref[0]) if ref is not None else None
        scope = file.by_qualname.get(ref[1]) if file is not None else None
        if scope is None or scope.kind not in ("function", "lambda"):
            return None
        return file, scope

    def graph_of(self, file: _File, scope: _Scope, expr: ts.Node | None) -> str | None:
        """Key of the graph `expr` is: a call to a builder function or to
        <builder>.compile(...), or a Name bound once to one (looked up from `scope` outward)."""
        expr = _unparen(expr)
        if expr is not None and expr.type == "identifier":
            bound = file.binding(scope, file.text(expr))
            if bound is None or bound.kind != "assign":
                return None
            scope, expr = bound.scope, _unparen(bound.payload)
        if expr is None or expr.type != "call":
            return None
        builder = file.compiled(scope, expr)
        if builder is not None:
            return builder.key
        found = self.resolve_function(file, scope, expr.child_by_field_name("function"),
                                      extended=False)
        return self.builder_fns.get(found[0]) if found is not None else None

    def invoked_graph(self, ref: Ref) -> str | None:
        """The one graph a function's own body runs through <N>.invoke(...) and its siblings."""
        found = self._function_scope(ref)
        if found is None:
            return None
        file, scope = found
        keys: list[str] = []
        for call in scope.calls:
            fn = _unparen(call.child_by_field_name("function"))
            if fn is None or fn.type != "attribute" or file.text(
                    fn.child_by_field_name("attribute")) not in _INVOKE_METHODS:
                continue
            receiver = _unparen(fn.child_by_field_name("object"))
            key = self.graph_of(file, scope, receiver) if file.name_of(receiver) else None
            if key is not None and key not in keys:
                keys.append(key)
        return keys[0] if len(keys) == 1 else None

    def router_ends(self, ref: Ref | None) -> tuple[list[str], bool]:
        """(node names a router returns, whether any return is not literal). A lambda's
        body is its return; a def without a return returns None."""
        found = self._function_scope(ref)
        if found is None:
            return [], True
        file, scope = found
        values = [scope.body] if scope.kind == "lambda" else [
            _return_value(r) for r in scope.returns]
        ends: list[str] = []
        dynamic = not values
        for value in values:
            if not self._collect_ends(file, scope, value, ends):
                dynamic = True
        return ends, dynamic

    def _collect_ends(self, file: _File, scope: _Scope, value: ts.Node | None,
                      ends: list[str]) -> bool:
        value = _unparen(value)
        if value is not None and value.type == "conditional_expression":
            arms = _elements(value)
            body = self._collect_ends(file, scope, arms[0], ends)
            orelse = self._collect_ends(file, scope, _at(arms, 2), ends)
            return body and orelse
        name = file.end_name(scope, value)
        if name is None:
            return False
        if name not in ends:
            ends.append(name)
        return True

    def access(self, ref: Ref, offset: int) -> tuple[list, list] | None:
        """(reads, writes) of a node function as (key, line) lists; None without a
        state parameter (the first, the second for methods, after partial's arguments)."""
        if (ref, offset) not in self._access:
            self._access[(ref, offset)] = self._compute_access(ref, offset)
        return self._access[(ref, offset)]

    def _compute_access(self, ref: Ref, offset: int) -> tuple[list, list] | None:
        found = self._function_scope(ref)
        if found is None:
            return None
        file, scope = found
        index = (1 if scope.member_kind in _METHOD_KINDS else 0) + offset
        param = _at(scope.params, index)
        if param is None or param.startswith("*"):
            return None
        reads = [(key, _line(sub)) for sub in scope.subscripts
                 if file.name_of(sub.child_by_field_name("value")) == param and not _is_store(sub)
                 for key in [file.subscript_key(sub)] if key is not None]
        for call in scope.calls:
            fn = _unparen(call.child_by_field_name("function"))
            if fn is not None and fn.type == "attribute" \
                    and file.text(fn.child_by_field_name("attribute")) == "get" \
                    and file.name_of(fn.child_by_field_name("object")) == param:
                key = file.string(_at(file.args(call)[0], 0))
                if key is not None:
                    reads.append((key, _line(call)))
        reads.sort(key=lambda item: item[1])
        values = [scope.body] if scope.kind == "lambda" else [
            _return_value(r) for r in scope.returns]
        writes = [item for value in values for item in self._written(file, scope, value)]
        return reads, writes

    def _written(self, file: _File, scope: _Scope, value: ts.Node | None) -> list[tuple[str, int]]:
        """Keys a return value writes: a dict literal's, both arms of a conditional, and
        for a Name its dict literal assignments and `Name["k"] = ...` in this function."""
        value = _unparen(value)
        if value is None:
            return []
        if value.type == "conditional_expression":
            arms = _elements(value)
            return self._written(file, scope, arms[0]) + self._written(file, scope, _at(arms, 2))
        if value.type == "dictionary":
            return file.dict_keys(value)
        if value.type != "identifier":
            return []
        name = file.text(value)
        out = [item for kind, payload in scope.binds.get(name, ())
               if kind == "assign" and _unparen(payload).type == "dictionary"
               for item in file.dict_keys(_unparen(payload))]
        for assignment in scope.assignments:
            left = _unparen(assignment.child_by_field_name("left"))
            if left is not None and left.type == "subscript" \
                    and assignment.child_by_field_name("right") is not None \
                    and file.name_of(left.child_by_field_name("value")) == name:
                key = file.subscript_key(left)
                if key is not None:
                    out.append((key, _line(assignment)))
        return out

    # ------------------------------------------------------------ schemas

    def schema_keys(self, ref: Ref) -> tuple[dict[str, tuple[str, str]], int] | None:
        """({key: (type, reducer)}, external bases) of a schema class with its in-repo
        bases up to depth 5; None when its body cannot be read."""
        if ref not in self._keys:
            self._keys[ref] = self._class_keys(ref, 0, {ref})
        return self._keys[ref]

    def _class_keys(self, ref: Ref, depth: int, seen: set[Ref]
                    ) -> tuple[dict[str, tuple[str, str]], int] | None:
        file = self.file(ref[0])
        scope = file.by_qualname.get(ref[1]) if file is not None else None
        if scope is None or scope.kind != "class":
            return None
        keys: dict[str, tuple[str, str]] = {}
        external = 0
        for base in _elements(scope.node.child_by_field_name("superclasses")):
            if base.type in ("keyword_argument", "list_splat", "dictionary_splat"):
                continue
            base_ref = self.class_ref(file, scope.parent, base)
            if base_ref is None:
                head = _unparen(base)
                if head is not None and head.type == "subscript":
                    head = head.child_by_field_name("value")
                external += _tail(file.text(head)) not in _KEYLESS_BASES
            elif base_ref not in seen and depth < _MAX_BASE_DEPTH:
                inherited = self._class_keys(base_ref, depth + 1, seen | {base_ref})
                if inherited is not None:
                    keys.update(inherited[0])
                    external += inherited[1]
        for statement in _elements(scope.node.child_by_field_name("body")):
            assignment = next(iter(_elements(statement)), None) \
                if statement.type == "expression_statement" else None
            if assignment is None or assignment.type != "assignment":
                continue
            left = assignment.child_by_field_name("left")
            annotation = assignment.child_by_field_name("type")
            if left is not None and left.type == "identifier" and annotation is not None:
                keys[file.text(left)] = (file.text(annotation), file.reducer(annotation))
        return keys, external

    def state_keys(self, graphs: list[LgGraphFact], stats: dict[str, int]) -> list[StateKeyFact]:
        """One fact per key of every schema a graph uses, in first-use order."""
        out: list[StateKeyFact] = []
        done: set[Ref] = set()
        for graph in graphs:
            if graph.schema is None or graph.schema in done:
                continue
            done.add(graph.schema)
            found = self.schema_keys(graph.schema)
            if found is None:
                continue
            keys, external = found
            stats["external_schema_base"] += external
            out.extend(StateKeyFact(graph.schema, name, kind, reducer)
                       for name, (kind, reducer) in keys.items())
        return out

    # ------------------------------------------------------------ graphs

    def link(self, file: _File, builders: list[_Builder],
             gates: frozenset[str] = frozenset()) -> _Part:
        part = _Part()
        for builder in builders:
            self._link_graph(file, builder, part)
        _AppLinker(self, file, gates, part).run()
        return part

    def imported_literal(self, module: str | None, name: str) -> str | None:
        """The str literal an in-repo module binds `name` to, once, at module level."""
        relpath = self.modules.get(module) if module else None
        other = self.file(relpath) if relpath is not None else None
        bound = other.binding(other.module, name) if other is not None else None
        return other.string(bound.payload) if bound is not None and bound.kind == "assign" \
            else None

    def _link_graph(self, file: _File, b: _Builder, part: _Part) -> None:
        schema = self.class_ref(file, b.scope, b.schema) if b.schema is not None else None
        part.graphs.append(LgGraphFact(
            b.key, file.relpath, b.scope.qualname, b.name,
            file.text(b.schema) if b.schema is not None else "", schema, b.line))
        nodes: dict[str, LgNodeFact] = {}
        actions: dict[str, tuple[Ref, int]] = {}
        sequences: dict[int, list[str]] = {}
        for method, call in b.calls:
            positional, keywords = file.args(call)
            if method == "add_node":
                self._declare(file, b, keywords.get("node", _at(positional, 0)),
                              keywords.get("action", _at(positional, 1)), _line(call),
                              nodes, actions, part)
            elif method == "add_sequence":
                sequences[call.id] = self._sequence(
                    file, b, keywords.get("nodes", _at(positional, 0)), nodes, actions, part)
        edges = _Edges(b.key, nodes, part.stats)
        for method, call in b.calls:
            self._edge_call(file, b, method, call, edges, sequences, part)
        part.nodes.extend([*nodes.values(), *edges.pseudo.values()])
        part.edges.extend(edges.edges.values())
        if schema is None:
            part.stats["unresolved_schema"] += 1
        else:
            self._state_access(b.key, schema, nodes, actions, part)

    def _declare(self, file: _File, b: _Builder, name_expr: ts.Node | None,
                 action_expr: ts.Node | None, line: int, nodes: dict[str, LgNodeFact],
                 actions: dict[str, tuple[Ref, int]], part: _Part) -> str | None:
        """Declare one node; its name, or None (dynamic_node) when the name is not literal.
        `add_node(fn)` takes the name of the def that fn resolves to."""
        name = file.string(name_expr)
        if name is None and name_expr is not None and action_expr is None:
            found = self.resolve_function(file, b.scope, name_expr, extended=False)
            if found is not None:
                name, action_expr = found[0][1].rsplit(".", 1)[-1], name_expr
        if name is None:
            part.stats["dynamic_node"] += 1
            return None
        if name in nodes:
            return name
        node = nodes[name] = LgNodeFact(b.key, name, "function", line)
        graph = self.graph_of(file, b.scope, action_expr) if action_expr is not None else None
        found = self.resolve_function(file, b.scope, action_expr) \
            if action_expr is not None and graph is None else None
        if graph is not None:
            node.kind, node.invokes = "subgraph", graph
        elif found is not None:
            node.action, node.invokes = found[0], self.invoked_graph(found[0])
            actions[name] = found
        else:
            part.stats["dynamic_action"] += 1
        return name

    def _sequence(self, file: _File, b: _Builder, items: ts.Node | None,
                  nodes: dict[str, LgNodeFact], actions: dict[str, tuple[Ref, int]],
                  part: _Part) -> list[str]:
        """The nodes of add_sequence([...]): functions or ("name", action) pairs."""
        items = _unparen(items)
        if items is None or items.type not in ("list", "tuple"):
            part.stats["dynamic_node"] += 1
            return []
        names = []
        for item in _elements(items):
            pair = _elements(item) if item.type == "tuple" else []
            name_expr, action_expr = (pair[0], pair[1]) if len(pair) == 2 else (item, None)
            name = self._declare(file, b, name_expr, action_expr, _line(item), nodes, actions,
                                 part)
            if name is not None:
                names.append(name)
        return names

    def _edge_call(self, file: _File, b: _Builder, method: str, call: ts.Node, edges: _Edges,
                   sequences: dict[int, list[str]], part: _Part) -> None:
        positional, keywords = file.args(call)
        line = _line(call)
        if method == "add_edge":
            end = file.end_name(b.scope, keywords.get("end_key", _at(positional, 1)))
            starts = _unparen(keywords.get("start_key", _at(positional, 0)))
            end_ok = edges.known(end, line)
            for start in _elements(starts) if starts is not None and starts.type in (
                    "list", "tuple") else [starts]:
                source = file.end_name(b.scope, start)
                if edges.known(source, line) and end_ok:
                    edges.add(source, end, "static", "", line)
        elif method in ("set_entry_point", "set_finish_point"):
            key = file.end_name(b.scope, keywords.get("key", _at(positional, 0)))
            key_ok = edges.known(key, line)
            if method == "set_entry_point" and edges.known(_START, line) and key_ok:
                edges.add(_START, key, "static", "", line)
            if method == "set_finish_point" and edges.known(_END, line) and key_ok:
                edges.add(key, _END, "static", "", line)
        elif method == "add_sequence":
            names = sequences.get(call.id, [])
            for source, target in zip(names, names[1:]):
                edges.add(source, target, "static", "", line)
        elif method == "add_conditional_edges":
            self._conditional(file, b, edges,
                              file.end_name(b.scope, keywords.get("source", _at(positional, 0))),
                              keywords.get("path", _at(positional, 1)),
                              keywords.get("path_map", _at(positional, 2)), line, part)
        elif method == "set_conditional_entry_point":
            self._conditional(file, b, edges, _START, keywords.get("path", _at(positional, 0)),
                              keywords.get("path_map", _at(positional, 1)), line, part)

    def _conditional(self, file: _File, b: _Builder, edges: _Edges, source: str | None,
                     router_expr: ts.Node | None, path_map: ts.Node | None, line: int,
                     part: _Part) -> None:
        """Conditional edges: one per path_map item (dict or list), else one per literal
        return of the router. A call counts dynamic_router once when its router does not
        resolve (its edges keep router None), when the path_map is not literal or has
        **spread, or, without a path_map, when a return of the router is not literal."""
        source_ok = edges.known(source, line)
        found = self.resolve_function(file, b.scope, router_expr) \
            if router_expr is not None else None
        router = found[0] if found is not None else None
        path_map = _unparen(path_map)
        targets: list[tuple[str | None, str]] = []
        dynamic = router is None    # dict/list path_maps still edge, without a router Ref
        if path_map is None or path_map.type == "none":
            ends, dynamic = self.router_ends(router)
            targets = [(end, end) for end in ends]
        elif path_map.type == "dictionary":
            for item in _elements(path_map):
                if item.type == "pair":
                    targets.append((file.end_name(b.scope, item.child_by_field_name("value")),
                                    self._branch(file, b.scope, item.child_by_field_name("key"))))
                else:
                    dynamic = True
        elif path_map.type in ("list", "tuple"):
            for item in _elements(path_map):
                end = file.end_name(b.scope, item)
                targets.append((end, end or ""))
        else:
            dynamic = True
        if dynamic:
            part.stats["dynamic_router"] += 1
        for target, branch in targets:
            if edges.known(target, line) and source_ok:
                edges.add(source, target, "conditional", branch, line, router)

    @staticmethod
    def _branch(file: _File, scope: _Scope, key: ts.Node | None) -> str:
        """A path_map key as written: the str value, __start__/__end__ for START/END,
        else its source text (True, False)."""
        name = file.end_name(scope, key)
        return name if name is not None else (file.text(key) if key is not None else "")

    def _state_access(self, graph: str, schema: Ref, nodes: dict[str, LgNodeFact],
                      actions: dict[str, tuple[Ref, int]], part: _Part) -> None:
        found = self.schema_keys(schema)
        if found is None:
            return
        keys = found[0]
        for name in nodes:
            summary = self.access(*actions[name]) if name in actions else None
            seen: set[tuple[str, str]] = set()
            for access, items in zip(("read", "write"), summary or ()):
                for key, line in items:
                    if (key, access) in seen:
                        continue
                    seen.add((key, access))
                    if key in keys:
                        part.access.append(StateAccessFact(graph, name, key, access, line))
                    else:
                        part.stats["unknown_state_key"] += 1


# ===================================================================
# FastAPI routes, Cloud Tasks sites and resources
# ===================================================================


def _callee_name(call: ts.Node, text) -> str | None:
    """The last name of a call's callee (`f` of `f(...)` and of `a.b.f(...)`), else None."""
    fn = _unparen(call.child_by_field_name("function"))
    if fn is not None and fn.type == "identifier":
        return text(fn)
    return _attribute_name(call, text)


@dataclass(eq=False)
class _App:
    """A FastAPI app or APIRouter: a Name assigned once from FastAPI(...) or APIRouter(...)."""
    scope: _Scope
    var: str
    prefix: str | None                         # literal prefix= ("" for none); None: not literal
    router: bool

    @property
    def name(self) -> str:
        return f"{self.scope.qualname}.{self.var}"


class _AppLinker:
    """The routes, task sites and resources of one file, each behind its SDK gate."""

    def __init__(self, linker: _Linker, file: _File, gates: frozenset[str], part: _Part) -> None:
        self.linker, self.file, self.gates, self.part = linker, file, gates, part
        self.stats = part.stats
        self._found: list[tuple[int, ResourceFact]] = []      # (position, fact)

    def run(self) -> None:
        if "fastapi" in self.gates:
            self.routes()
        if "tasks" in self.gates:
            self.task_sites()
        self.resources()

    # ------------------------------------------------------------ names

    def bound_expr(self, scope: _Scope, expr: ts.Node | None) -> ts.Node | None:
        """`expr`, where a Name bound once in `scope` itself stands for its bound expression."""
        expr = _unparen(expr)
        seen: set[int] = set()
        while expr is not None and expr.type == "identifier":
            bound = self.file.binding(scope, self.file.text(expr))
            if bound is None or bound.kind != "assign" or bound.scope is not scope \
                    or bound.payload.id in seen:
                break
            seen.add(bound.payload.id)
            expr = _unparen(bound.payload)
        return expr

    def name_pieces(self, scope: _Scope, expr: ts.Node | None) -> list[str | None] | None:
        """The pieces of a resource name: a str literal or an f-string as written, a Name
        bound once to a str literal in this scope or at module level, or a Name imported from
        an in-repo module that binds it once to a str literal at module level."""
        file = self.file
        expr = _unparen(expr)
        if expr is None or expr.type != "identifier":
            return file.pieces(expr)
        bound = file.binding(scope, file.text(expr))
        value = None
        if bound is not None and bound.kind == "assign" and (
                bound.scope is scope or bound.scope.kind == "module"):
            value = file.string(bound.payload)
        elif bound is not None and bound.kind == "from":
            value = self.linker.imported_literal(*bound.payload)
        return [value] if value is not None else None

    # ------------------------------------------------------------ routes

    def routes(self) -> None:
        file = self.file
        apps = self._apps()
        if not apps:
            return
        includes: dict[_App, list[tuple[_App | None, str | None]]] = {}
        registrations: list[tuple] = []        # (call, app, path, (methods, odd), handler)
        for scope in file.scopes:
            for call in scope.calls:
                method = _attribute_name(call, file.text)
                if method not in _ROUTE_CALLS:
                    continue
                receiver = _unparen(call.child_by_field_name("function")).child_by_field_name(
                    "object")
                app = self._app(apps, scope, receiver)
                positional, keywords = file.args(call)
                path = keywords.get("path", _at(positional, 0))
                decorated = call.parent is not None and call.parent.type == "decorator"
                if method == "include_router":
                    self._include(apps, includes, scope, app,
                                  keywords.get("router", _at(positional, 0)),
                                  keywords.get("prefix"))
                elif app is None:
                    continue
                elif method == "add_api_route" and not decorated:
                    endpoint = keywords.get("endpoint", _at(positional, 1))
                    found = self.linker.resolve_function(file, scope, endpoint) \
                        if endpoint is not None else None
                    registrations.append((call, app, path, self._methods(keywords.get("methods")),
                                          found[0] if found is not None else None))
                elif method != "add_api_route" and decorated:
                    methods = ([_ROUTE_DECORATORS[method]], False) if method in _ROUTE_DECORATORS \
                        else self._methods(keywords.get("methods"))
                    registrations.append((call, app, path, methods, self._decorated(call)))
        seen: set[str] = set()
        for call, app, path_expr, (methods, odd), handler in sorted(
                registrations, key=lambda item: item[0].start_byte):
            path = file.string(path_expr)
            mounts = self._mounts(app, includes, frozenset()) if path is not None else []
            if path is None or odd or None in mounts:
                self.stats["dynamic_route_path"] += 1
            full_paths = [mount + path for mount in mounts if mount is not None]
            if full_paths and methods and handler is None:
                self.stats["dynamic_handler"] += 1
            for full in full_paths:
                for method in methods:
                    key = f"{file.relpath}|{app.name}:{method} {full}"
                    if key not in seen:
                        seen.add(key)
                        self.part.routes.append(RouteFact(
                            key, file.relpath, app.name, method, full, _call_line(call), handler))

    def _apps(self) -> dict[tuple[int, str], _App]:
        """The apps and routers of the file, by (scope node id, variable)."""
        file = self.file
        apps: dict[tuple[int, str], _App] = {}
        for scope in file.scopes:
            if scope.kind == "lambda":
                continue
            for var, entries in scope.binds.items():
                if len(entries) != 1 or entries[0][0] != "assign":
                    continue
                value = _unparen(entries[0][1])
                dotted = file.dotted(scope, value.child_by_field_name("function")) \
                    if value is not None and value.type == "call" else None
                if dotted is None or dotted.split(".", 1)[0] != "fastapi" \
                        or _tail(dotted) not in ("FastAPI", "APIRouter"):
                    continue
                router = _tail(dotted) == "APIRouter"
                prefix = file.args(value)[1].get("prefix") if router else None
                apps[(scope.node.id, var)] = _App(
                    scope, var, "" if prefix is None else file.string(prefix), router)
        return apps

    def _app(self, apps: dict[tuple[int, str], _App], scope: _Scope,
             expr: ts.Node | None) -> _App | None:
        name = self.file.name_of(expr)
        bound = self.file.binding(scope, name) if name is not None else None
        return apps.get((bound.scope.node.id, name)) \
            if bound is not None and bound.kind == "assign" else None

    def _include(self, apps: dict[tuple[int, str], _App],
                 includes: dict[_App, list[tuple[_App | None, str | None]]], scope: _Scope,
                 parent: _App | None, router_expr: ts.Node | None,
                 prefix_expr: ts.Node | None) -> None:
        """Record `<parent>.include_router(<router>, prefix=...)` for a router bound in this
        scope or at module level of this file. Includes from other files are not followed."""
        name = self.file.name_of(router_expr)
        bound = self.file.binding(scope, name) if name is not None else None
        if bound is None or bound.kind != "assign" or (
                bound.scope is not scope and bound.scope.kind != "module"):
            return
        router = apps.get((bound.scope.node.id, name))
        if router is None or not router.router or router is parent:
            return
        prefix = "" if prefix_expr is None else self.file.string(prefix_expr)
        includes.setdefault(router, []).append((parent, prefix))

    def _mounts(self, app: _App, includes: dict[_App, list[tuple[_App | None, str | None]]],
                seen: frozenset) -> list[str | None]:
        """The prefixes an app's routes are served under: include prefix + router prefix,
        through the same-file includes; None where a prefix is not literal."""
        if app.prefix is None:
            return [None]
        if app not in includes or app in seen:
            return [app.prefix]
        out: list[str | None] = []
        for parent, prefix in includes[app]:
            outer = self._mounts(parent, includes, seen | {app}) if parent is not None else [""]
            for mount in outer:
                value = None if mount is None or prefix is None else mount + prefix + app.prefix
                if value not in out:
                    out.append(value)
        return out

    def _methods(self, expr: ts.Node | None) -> tuple[list[str], bool]:
        """(methods, whether an item is not a literal HTTP method) of a methods= argument;
        GET when it is missing."""
        if expr is None:
            return ["GET"], False
        expr = _unparen(expr)
        if expr is None or expr.type not in ("list", "tuple", "set"):
            return [], True
        methods: list[str] = []
        odd = False
        for item in _elements(expr):
            value = self.file.string(item)
            method = value.upper() if value is not None else None
            if method in _ROUTE_METHODS:
                if method not in methods:
                    methods.append(method)
            else:
                odd = True
        return methods, odd

    def _decorated(self, call: ts.Node) -> Ref | None:
        """The member a decorator call decorates; None when it is not a member."""
        decorated = call.parent.parent if call.parent is not None else None
        definition = decorated.child_by_field_name("definition") \
            if decorated is not None and decorated.type == "decorated_definition" else None
        scope = self.file.by_node.get(definition.id) if definition is not None else None
        if scope is None or scope.kind != "function" or scope.qualname not in self.file.members:
            return None
        return (self.file.relpath, scope.qualname)

    # ------------------------------------------------------------ Cloud Tasks

    def task_sites(self) -> None:
        """One site per member that calls `.create_task(...)`; its route is linked later."""
        file = self.file
        members: dict[int, tuple[_Scope, list[_Scope]]] = {}
        for scope in file.scopes:
            member = _member_scope(scope)
            members.setdefault(member.node.id, (member, []))[1].append(scope)
        for member, scopes in members.values():
            creates = sorted((call for scope in scopes for call in scope.calls
                              if _attribute_name(call, file.text) == "create_task"),
                             key=lambda call: call.start_byte)
            if not creates:
                continue
            targets = [(self._http_method(method), self._url_path(url))
                       for scope in scopes for url, method in self._requests(scope)]
            methods = {method for method, _ in targets}
            paths = {path for _, path in targets}
            http_method = next(iter(methods)) if len(methods) == 1 and None not in methods else ""
            url_path = next(iter(paths)) if len(paths) == 1 and None not in paths else ""
            if not (http_method and url_path):
                self.stats["dynamic_task_url"] += 1
            self.part.task_sites.append(TaskSiteFact(
                file.relpath, member.qualname, _call_line(creates[0]), http_method, url_path,
                self._site_queue(member, scopes), None))

    def _requests(self, scope: _Scope) -> list[tuple[ts.Node, ts.Node | None]]:
        """(url, http_method) of each HttpRequest(url=...) call and each
        {"http_request": {"url": ...}} dict of a scope."""
        file = self.file
        out: list[tuple[ts.Node, ts.Node | None]] = []
        for call in scope.calls:
            if (_callee_name(call, file.text) or "").endswith("HttpRequest"):
                keywords = file.args(call)[1]
                if "url" in keywords:
                    out.append((keywords["url"], keywords.get("http_method")))
        for node in scope.dicts:
            request = _unparen(self._entry(node, "http_request"))
            url = self._entry(request, "url") \
                if request is not None and request.type == "dictionary" else None
            if url is not None:
                out.append((url, self._entry(request, "http_method")))
        return out

    def _entry(self, node: ts.Node | None, key: str) -> ts.Node | None:
        """The value of the first `"key": value` pair of a dict literal."""
        for pair in _elements(node):
            if pair.type == "pair" and self.file.string(pair.child_by_field_name("key")) == key:
                return pair.child_by_field_name("value")
        return None

    def _http_method(self, expr: ts.Node | None) -> str | None:
        """POST when missing; `<...>.HttpMethod.<M>`, a str literal, or an int literal of the
        Cloud Tasks HttpMethod enum; else None."""
        expr = _unparen(expr)
        if expr is None:
            return "POST"
        literal = self.file.string(expr)
        parts = _chain(expr)
        name = None
        if literal is not None:
            name = literal.upper()
        elif expr.type == "integer":
            try:
                number = int(self.file.text(expr), 0)
            except ValueError:
                return None
            name = _TASK_METHODS[number - 1] if 1 <= number <= len(_TASK_METHODS) else None
        elif parts is not None and len(parts) >= 2 and self.file.text(parts[-2]) == "HttpMethod":
            name = self.file.text(parts[-1])
        return name if name in _TASK_METHODS else None

    def _url_path(self, expr: ts.Node | None) -> str | None:
        """The path of a task URL. For a str literal, its URL path. Else the literal piece after
        the last formatted part of an f-string or a `+` concatenation, when it starts with `/`
        and no literal `/` other than `://` comes before that part (so that part is no piece
        of the path). The query string is dropped."""
        pieces: list[str | None] = []
        for piece in self._url_pieces(expr):
            if piece is not None and ("?" in piece or "#" in piece):
                pieces.append(re.split(r"[?#]", piece, maxsplit=1)[0])
                break
            pieces.append(piece)
        if None not in pieces:
            text = "".join(pieces)
            try:
                parts = urlsplit(text)
            except ValueError:
                return None
            if parts.scheme or parts.netloc:
                return parts.path or "/"
            return text if text.startswith("/") else None
        last = len(pieces) - 1 - pieces[::-1].index(None)
        tail = "".join(pieces[last + 1:])
        before = "".join(piece for piece in pieces[:last] if piece is not None)
        return tail if tail.startswith("/") and "/" not in before.replace("://", "") else None

    def _url_pieces(self, expr: ts.Node | None) -> list[str | None]:
        """The pieces of a `+` concatenation of strings, f-strings and other parts (None)."""
        pieces: list[str | None] = []
        stack = [expr]
        while stack:
            node = _unparen(stack.pop())
            operator = node.child_by_field_name("operator") \
                if node is not None and node.type == "binary_operator" else None
            if operator is not None and self.file.text(operator) == "+":
                stack.extend((node.child_by_field_name("right"), node.child_by_field_name("left")))
                continue
            found = self.file.pieces(node)
            pieces.extend(found if found is not None else [None])
        return pieces

    def _site_queue(self, member: _Scope, scopes: list[_Scope]) -> str:
        """The literal queue of the queue_path(...) calls in the member, else in its class's
        __init__; "" when there are none or they are not one literal."""
        queue = self._queue_in(scopes)
        cls = member.parent
        if queue is None and member.kind == "function" and cls is not None and cls.kind == "class":
            init = self.file.by_qualname.get(f"{cls.qualname}.__init__")
            queue = self._queue_in([init]) if init is not None else None
        return queue or ""

    def _queue_in(self, scopes: list[_Scope]) -> str | None:
        values = [self._queue_name(call) for scope in scopes for call in scope.calls
                  if _callee_name(call, self.file.text) == "queue_path"]
        if not values:
            return None
        return values[0] if values[0] is not None and len(set(values)) == 1 else ""

    def _queue_name(self, call: ts.Node) -> str | None:
        positional, keywords = self.file.args(call)
        return self.file.string(positional[2] if len(positional) > 2 else keywords.get("queue"))

    # ------------------------------------------------------------ resources

    def resources(self) -> None:
        """Every resource fact of the file; identical facts of one member collapse into one."""
        file, gates = self.file, self.gates
        for scope in file.scopes:
            caller = _member_scope(scope).qualname
            for node in scope.subscripts:
                if not _is_store(node) and self._environ(scope, node.child_by_field_name("value")):
                    keys = node.children_by_field_name("subscript")
                    self._env(scope, caller, keys[0] if len(keys) == 1 else None, "environ", node,
                              _line(node))
            for node in scope.strings:
                self._search_name(caller, node)
            for call in scope.calls:
                name = _callee_name(call, file.text)
                attribute = _attribute_name(call, file.text) is not None
                if name in ("get", "getenv"):
                    self._env_call(scope, caller, call, name)
                elif name == "queue_path" and "tasks" in gates:
                    self._queue(caller, call)
                elif name in _SEARCH_HELPERS and "discoveryengine" in gates:
                    self._search_helper(caller, call, name)
                elif name in ("get_prompt", "create_prompt") and attribute and "langfuse" in gates:
                    self._prompt(scope, caller, call, name)
                elif name in _CHAIN_METHODS and attribute and "firestore" in gates \
                        and self._maximal(call):
                    self._firestore(scope, caller, call)
        seen: set[tuple[str, str, str, str]] = set()
        for _, fact in sorted(self._found, key=lambda item: item[0]):
            key = (fact.kind, fact.name, fact.caller, fact.api)
            if key not in seen:
                seen.add(key)
                self.part.resources.append(fact)

    def _add(self, kind: str, name: str, caller: str, api: str, node: ts.Node,
             line: int) -> None:
        self._found.append((node.start_byte,
                            ResourceFact(kind, name, self.file.relpath, caller, api, line)))

    def _environ(self, scope: _Scope, expr: ts.Node | None) -> bool:
        """`expr` is os.environ (any import form), directly or through a Name bound once in
        this scope."""
        expr = self.bound_expr(scope, expr)
        return expr is not None and expr.type in ("identifier", "attribute") \
            and self.file.dotted(scope, expr) == "os.environ"

    def _env_call(self, scope: _Scope, caller: str, call: ts.Node, name: str) -> None:
        fn = _unparen(call.child_by_field_name("function"))
        if name == "get":
            if fn.type != "attribute" or not self._environ(scope, fn.child_by_field_name("object")):
                return
            api = "environ.get"
        elif self.file.dotted(scope, fn) == "os.getenv":
            api = "getenv"
        else:
            return
        positional, keywords = self.file.args(call)
        self._env(scope, caller, positional[0] if positional else keywords.get("key"), api, call,
                  _call_line(call))

    def _env(self, scope: _Scope, caller: str, expr: ts.Node | None, api: str, node: ts.Node,
             line: int) -> None:
        pieces = self.name_pieces(scope, expr)
        if pieces is None or None in pieces:
            self.stats["dynamic_resource"] += 1
        else:
            self._add("env_var", "".join(pieces), caller, api, node, line)

    def _search_name(self, caller: str, node: ts.Node) -> None:
        """An Agent Search engine, data store or serving config named by a string. A segment
        with a formatted part, or with a template field such as `{engine}`, is `*`."""
        if "projects" not in self.file.text(node):
            return
        pieces = self.file.pieces(node)
        name = "/".join("*" if _TEMPLATE_FIELD(segment) else segment
                        for segment in _segments(pieces)) if pieces is not None else ""
        match = _SEARCH_NAME.fullmatch(name)
        if match is None:
            return
        if "*" in match["id"] or "*" in (match["config"] or ""):
            self.stats["dynamic_resource"] += 1
            return
        kind = "search_serving_config" if match["config"] else (
            "search_engine" if match["kind"] == "engines" else "search_data_store")
        self._add(kind, name, caller, "literal", node, _line(node))

    def _search_helper(self, caller: str, call: ts.Node, helper: str) -> None:
        params, template, kind = _SEARCH_HELPERS[helper]
        positional, keywords = self.file.args(call)
        values = [self.file.string(positional[index] if index < len(positional)
                                   else keywords.get(param))
                  for index, param in enumerate(params)]
        if None in values:
            self.stats["dynamic_resource"] += 1
        else:
            self._add(kind, template.format(*values), caller, helper, call, _call_line(call))

    def _queue(self, caller: str, call: ts.Node) -> None:
        queue = self._queue_name(call)
        if queue is None:
            self.stats["dynamic_resource"] += 1
        else:
            self._add("tasks_queue", queue, caller, "queue_path", call, _call_line(call))

    def _prompt(self, scope: _Scope, caller: str, call: ts.Node, method: str) -> None:
        """A Langfuse prompt: get_prompt's first positional or name=, create_prompt's name=."""
        positional, keywords = self.file.args(call)
        expr = positional[0] if method == "get_prompt" and positional else keywords.get("name")
        pieces = self.name_pieces(scope, expr)
        segments = _segments(pieces) if pieces is not None else ["*"]
        if _dynamic(segments):
            self.stats["dynamic_resource"] += 1
        else:
            self._add("langfuse_prompt", "/".join(segments), caller, method, call,
                      _call_line(call))

    def _maximal(self, call: ts.Node) -> bool:
        """No chain call takes `call` as its receiver."""
        node, parent = call, call.parent
        while parent is not None and parent.type == "parenthesized_expression":
            node, parent = parent, parent.parent
        if parent is None or parent.type != "attribute":
            return True
        receiver, outer = parent.child_by_field_name("object"), parent.parent
        fn = outer.child_by_field_name("function") \
            if outer is not None and outer.type == "call" else None
        if receiver is None or receiver.id != node.id or fn is None or fn.id != parent.id:
            return True
        return self.file.text(parent.child_by_field_name("attribute")) not in _CHAIN_METHODS

    def _firestore(self, scope: _Scope, caller: str, call: ts.Node) -> None:
        found = self._deepest_collection(scope, call)
        if found is None:
            return
        segments, kind, api, link = found
        if _dynamic(segments):
            self.stats["dynamic_resource"] += 1
        else:
            self._add(kind, "/".join(segments), caller, api, link, _call_line(link))

    def _deepest_collection(self, scope: _Scope, call: ts.Node
                            ) -> tuple[list[str], str, str, ts.Node] | None:
        """(segments, kind, api, naming call) of the deepest collection a maximal chain names,
        else None. A Name bound once in this scope stands for its bound expression. The chain
        starts at the database root on a Name, an attribute or a `...Client(...)` call, and
        below an unknown document (`*/*`) on any other call."""
        file = self.file
        links: list[ts.Node] = []
        node: ts.Node | None = call
        seen: set[int] = set()
        while True:
            while node is not None and node.type == "call" \
                    and _attribute_name(node, file.text) in _CHAIN_METHODS:
                links.append(node)
                node = _unparen(_unparen(node.child_by_field_name("function")).child_by_field_name(
                    "object"))
            bound = file.binding(scope, file.text(node)) \
                if node is not None and node.type == "identifier" else None
            if bound is None or bound.kind != "assign" or bound.scope is not scope \
                    or bound.payload.id in seen:
                break
            seen.add(bound.payload.id)
            node = _unparen(bound.payload)
        links.reverse()
        callee = _callee_name(node, file.text) if node is not None and node.type == "call" else ""
        at_root = node is not None and (
            node.type in ("identifier", "attribute") or (callee or "").endswith("Client"))
        segments: list[str] = [] if at_root else ["*", "*"]
        deepest: tuple[list[str], str, str, ts.Node] | None = None
        for index, link in enumerate(links):
            method = _attribute_name(link, file.text)
            parts = self._link_segments(scope, link)
            if method == "collection_group":
                segments = parts or ["*"]
                deepest = (segments, "firestore_collection_group", method, link)
            elif method == "collection":
                segments = segments + (parts or ["*"])
                deepest = (segments, "firestore_collection", method, link)
            elif parts is None:                             # document(): an auto id names nothing
                segments = segments + ["*"]
            else:
                if at_root and index == 0 and parts == ["*"]:
                    parts = ["*", "*"]                      # a whole document path, not literal
                segments = segments + parts
                if len(parts) > 1:                          # document("a/b") names collection a
                    deepest = (segments[:-1], "firestore_collection", method, link)
        return deepest

    def _link_segments(self, scope: _Scope, link: ts.Node) -> list[str] | None:
        """The path segments a chain call's arguments add (`*` for a non-literal one); None
        when it has no argument."""
        arguments = link.child_by_field_name("arguments")
        items = _elements(arguments) \
            if arguments is not None and arguments.type == "argument_list" else []
        if any(item.type in ("list_splat", "dictionary_splat") for item in items):
            return ["*"]
        positional, keywords = self.file.args(link)
        values = positional or [value for key, value in keywords.items()
                                if key in ("collection_id", "document_id")]
        if not values:
            return None
        segments: list[str] = []
        for value in values:
            pieces = self.name_pieces(scope, value)
            segments.extend(_segments(pieces) if pieces is not None else ["*"])
        return segments


def _trim(path: str) -> str:
    return path[:-1] if path.endswith("/") else path


def _link_task_targets(facts: FrameworkFacts) -> None:
    """A task site's route is the one route of the repo with its method and path, a trailing
    `/` ignored. No route counts unmatched_task_target; several count ambiguous_task_target."""
    routes: dict[tuple[str, str], list[str]] = {}
    for route in facts.routes:
        routes.setdefault((route.method, _trim(route.path)), []).append(route.key)
    for site in facts.task_sites:
        if not (site.http_method and site.url_path):
            continue                                        # counted as dynamic_task_url
        keys = routes.get((site.http_method, _trim(site.url_path)), [])
        if len(keys) == 1:
            site.route = keys[0]
        else:
            facts.stats["ambiguous_task_target" if keys else "unmatched_task_target"] += 1


def _assign_paths(facts: FrameworkFacts) -> None:
    """Node paths: a graph run by exactly one node of another graph is prefixed with
    that node's path; a graph run by none or by several keeps bare names (several
    count ambiguous_subgraph_path once)."""
    committed = {g.key for g in facts.graphs}
    callers: dict[str, list[LgNodeFact]] = {}
    for node in facts.nodes:
        if node.invokes is not None and node.invokes not in committed:
            node.invokes = None
        if node.invokes is not None and node.invokes != node.graph:
            callers.setdefault(node.invokes, []).append(node)
    facts.stats["ambiguous_subgraph_path"] += sum(
        1 for g in facts.graphs if len(callers.get(g.key, ())) > 1)
    prefixes: dict[str, str] = {}
    active: set[str] = set()

    def prefix(key: str) -> str:
        if key in prefixes:
            return prefixes[key]
        parents = callers.get(key, [])
        if len(parents) != 1 or key in active:    # a cycle of graphs stops here
            return ""
        active.add(key)
        value = f"{prefix(parents[0].graph)}{parents[0].name}/"
        active.discard(key)
        prefixes[key] = value
        return value

    for node in facts.nodes:
        node.path = prefix(node.graph) + node.name


def _record_error(facts: FrameworkFacts, relpath: str, exc: Exception) -> None:
    facts.stats["extraction_error"] += 1
    facts.errors.append(f"{relpath}: {type(exc).__name__}: {exc}")


def extract_frameworks(files: dict[str, str], records: dict[str, dict],
                       modules: dict[str, str]) -> FrameworkFacts:
    """The framework facts of one repo (see the module docstring)."""
    facts = FrameworkFacts()
    results: dict[str, dict] = {}
    failed: set[str] = set()
    for relpath in sorted(files):
        if relpath not in records:
            continue
        try:
            results[relpath] = _extract_file(relpath, files[relpath], records[relpath])
        except Exception as exc:  # one bad file must not stop the phase
            failed.add(relpath)
            _record_error(facts, relpath, exc)
    linker = _Linker(files, records, modules, results, failed)
    for relpath, result in results.items():
        if not result:
            continue
        try:
            part = linker.link(result["file"], result.get("graphs", []),
                               result.get("gates", frozenset()))
        except Exception as exc:  # nor may linking one file
            _record_error(facts, relpath, exc)
            continue
        facts.graphs.extend(part.graphs)
        facts.nodes.extend(part.nodes)
        facts.edges.extend(part.edges)
        facts.state_access.extend(part.access)
        facts.routes.extend(part.routes)
        facts.task_sites.extend(part.task_sites)
        facts.resources.extend(part.resources)
        for name, count in part.stats.items():
            facts.stats[name] += count
    _link_task_targets(facts)
    _assign_paths(facts)
    facts.state_keys = linker.state_keys(facts.graphs, facts.stats)
    return facts
