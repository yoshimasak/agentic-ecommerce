"""Test helpers for py_gates, py_rules and py_importtable (sub-plan 07).

FakeSession answers pyright requests from tables keyed by the request's
1-based line and 0-based column; `errors` lists (method, line, col) requests
that time out. The builders produce C2 entity records with explicit
positions; World writes the files and wires the contexts. RuleContext and
GateContext are imported where they are used, so the module loads before
py_rules exists.
"""
from __future__ import annotations

import asyncio
import os

from graph_generator.lsp_client import LspTimeout
from graph_generator.py_classify import ClassifyContext, DeclIndex, classify, normalize_locations
from graph_generator.py_gates import BindingIndex
from graph_generator.py_model import Env, Layout
from graph_generator.py_semantics import ClassModel, ClassRef


def run(coro):
    return asyncio.run(coro)


class FakeSession:
    def __init__(self, definition=None, type_definition=None, hover=None, errors=()):
        self.definitions = dict(definition or {})
        self.type_definitions = dict(type_definition or {})
        self.hovers = dict(hover or {})
        self.errors = set(errors)
        self.requests: list[tuple[str, int, int]] = []

    def _ask(self, method, line0, col0):
        self.requests.append((method, line0 + 1, col0))
        if (method, line0 + 1, col0) in self.errors:
            raise LspTimeout(f"{method} at {line0 + 1}:{col0}")

    async def definition(self, path, line0, col0):
        self._ask("definition", line0, col0)
        return list(self.definitions.get((line0 + 1, col0), []))

    async def type_definition(self, path, line0, col0):
        self._ask("type_definition", line0, col0)
        return list(self.type_definitions.get((line0 + 1, col0), []))

    async def hover(self, path, line0, col0):
        self._ask("hover", line0, col0)
        return self.hovers.get((line0 + 1, col0))


# -- entity builders --------------------------------------------------------


def member(qualname, *, line, col=4, end_line=None, kind="function", decorators=(),
           is_abstract=False, params=(), local_names=None, single_bindings=None, sites=()):
    name = qualname.rsplit(".", 1)[-1].split("{")[0]
    return {"name": name, "qualname": qualname, "member_kind": kind,
            "decorators": [{"text": d, "line": line - 1 - i, "col": col - 3}
                           for i, d in enumerate(reversed(decorators))][::-1],
            "is_async": False, "is_abstract": is_abstract, "overloads": 0,
            "params": [{"name": p, "annotation": None, "has_default": False} for p in params],
            "returns": None, "name_ranges": [[line, col, line, col + len(name)]],
            "definitions": 1, "is_generator": False, "start_line": line,
            "end_line": end_line or line + 2,
            "sites": list(sites),
            "local_names": list(params if local_names is None else local_names),
            "single_bindings": dict(single_bindings or {})}


def method(qualname, *, line, col=8, kind="method", params=("self",), **kw):
    return member(qualname, line=line, col=col, kind=kind, params=params, **kw)


def module_class(members=(), *, end_line=200, sites=(), single_bindings=None, local_names=()):
    body = {"name": "<module>", "qualname": "<module>", "member_kind": "module_body",
            "decorators": [], "is_async": False, "is_abstract": False, "overloads": 0,
            "params": [], "returns": None, "name_ranges": [], "definitions": 1,
            "start_line": 1, "end_line": end_line, "sites": list(sites),
            "local_names": list(local_names), "single_bindings": dict(single_bindings or {})}
    return {"name": "<module>", "qualname": "<module>", "kind": "module", "class_decorators": [],
            "bases": [], "metaclass": None, "variants_differ": False,
            "defines": [m["name"] for m in members], "start_line": 1, "end_line": end_line,
            "members": [body, *members]}


def klass(qualname, *, line, end_line, members=(), kind="class", decorators=(), bases=(),
          defines=(), metaclass=None, assigned=(), instance_attrs=()):
    name = qualname.rsplit(".", 1)[-1]
    return {"name": name, "qualname": qualname, "kind": kind,
            "name_ranges": [[line, 6, line, 6 + len(name)]], "definitions": 1,
            "assigned": list(assigned), "instance_attrs": list(instance_attrs),
            "class_decorators": [{"text": d, "line": line - 1, "col": 1} for d in decorators],
            "bases": [{"text": b, "line": line, "col": 6} for b in bases],
            "metaclass": {"text": metaclass, "line": line, "col": 6} if metaclass else None,
            "defines": sorted({m["name"] for m in members} | set(defines) | set(assigned)),
            "variants_differ": False, "start_line": line, "end_line": end_line,
            "members": list(members)}


def binding(kind, line, *, block_id=None, condition=None, module=None, from_module=None,
            imported=None):
    return {"kind": kind, "line": line, "col": 0, "condition": condition, "block_id": block_id,
            "from_module": from_module, "module": module, "imported": imported,
            "star": kind == "star_import"}


def imp(kind, module, names, line, *, level=0, context="top", condition=None, block_id=None,
        type_checking=False):
    """An imports[] entry; `module` is absolute, `raw` is the text as written."""
    raw = "." * level + module.rsplit(".", 1)[-1] if level else module
    return {"kind": kind, "module": module, "raw": raw, "level": level,
            "names": [{"name": n, "alias": a, "line": line, "col": 0} for n, a in names],
            "line": line, "col": 0, "context": context, "condition": condition,
            "block_id": block_id, "type_checking": type_checking or context == "type_checking"}


def file_rec(module, *, unit="app", classes=(), bindings=None, imports=(), exports=None,
             attribute_names=(), syntax_errors=(), origin="package"):
    classes = list(classes) or [module_class()]
    names = [n for n in (bindings or {}) if n != "*" and not n.startswith("_")]
    return {"sha256": "0" * 64, "module": module, "unit": unit, "origin": origin,
            "syntax_errors": list(syntax_errors), "classes": classes,
            "imports": list(imports), "bindings": dict(bindings or {}),
            "exports": list(names if exports is None else exports),
            "exports_exact": True, "attribute_names": sorted(attribute_names),
            "annotation_calls": 0}


def site(kind="call", *, name, line, col, dotted=None, **extra):
    base = {"kind": kind, "name": name, "line": line, "col": col, "end_col": col + len(name),
            "dotted": dotted if dotted is not None else name, "receiver": None,
            "receiver_pos": None, "receiver_shape": None,
            "callee_shape": "name" if kind == "call" else None, "result_called": False,
            "operator": None, "operands": [], "args_literal": [], "key_literal": None,
            "access": "load", "block_id": None, "class_body": None, "error_region": False}
    base.update(extra)
    return base


def operand(role, text, line, col, shape="name"):
    return {"role": role, "shape": shape, "text": text, "line": line, "col": col}


# -- world --------------------------------------------------------------------


class World:
    def __init__(self, tmp_path, entities, *, bases=None, metaclasses=None, sources=None,
                 peers=None):
        self.root = os.path.realpath(str(tmp_path))
        self.entities = entities
        for rel, rec in entities.items():
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write((sources or {}).get(rel, ""))
        self.decls = DeclIndex.from_entities(entities)
        maker = ClassModel(self.decls, {}, {})

        def ref(x):
            return ClassRef(False, x[4:]) if isinstance(x, str) else maker.ref(*x)

        self.model = ClassModel(
            self.decls,
            {k: [ref(b) for b in v] for k, v in (bases or {}).items()},
            {k: (ref(v) if v else None) for k, v in (metaclasses or {}).items()})
        units = sorted({rec["unit"] for rec in entities.values()})
        self.cctx = ClassifyContext(
            repo="repo", repo_root=self.root, scanned=frozenset(entities),
            typeshed=os.path.join(self.root, "_typeshed"),
            env=Env(prefix=os.path.join(self.root, "_env"), kind="empty", source="empty",
                    python_version="3.12"),
            dists=[], base_stdlib_dirs=(), peer_roots={}, unit_keys=frozenset(units),
            unit_import_roots={u: (self.root,) for u in units})
        self.bindings = BindingIndex(entities, self.decls, peers)

    def ref(self, relpath, qualname):
        return self.model.ref(relpath, qualname)

    def loc(self, relpath, line, col, length=1):
        return (os.path.join(self.root, relpath), line - 1, col, line - 1, col + length)

    def answers(self, *locs):
        answers, hits = [], []
        for loc in normalize_locations(list(locs), self.decls, self.cctx):
            c = classify(loc, self.cctx)
            answers.append(c)
            hits.append(self.decls.at(c.relpath, c.line0, c.col0) if c.kind == "in-repo" else None)
        return answers, hits

    def rule_ctx(self, session, relpath, member_qualname="<module>", **fields):
        """RuleContext for code in `member_qualname`; `fields` sets stdlib or definition_count."""
        from graph_generator.py_rules import RuleContext
        return RuleContext(session=session, decls=self.decls, model=self.model,
                           bindings=self.bindings, classify_ctx=self.cctx, relpath=relpath,
                           path=os.path.join(self.root, relpath),
                           file_record=self.entities[relpath],
                           member=self.decls.member(relpath, member_qualname), **fields)

    def gate_ctx(self, unit="app", *, duplicates=None, providers=None, stdlib=frozenset(),
                 version="3.12", version_known=True, platform="Linux", syntax_errors=(),
                 decorated_ok=None):
        from graph_generator.py_gates import GateContext
        return GateContext(decls=self.decls, bindings=self.bindings,
                           layout=Layout(groups=[], providers=providers or {},
                                         duplicates=duplicates or {}),
                           unit=unit, stdlib=frozenset(stdlib), version=version,
                           version_known=version_known, platform=platform,
                           syntax_errors=list(syntax_errors),
                           decorated_ok=decorated_ok or (lambda t: True))
