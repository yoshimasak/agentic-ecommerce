"""Import-table mode and empty-answer labels (spec §5.9).

Import-table mode replaces pyright when it cannot start or a group fails
twice. It resolves a call only through one unconditional module-level import
of an in-repo module whose name is a top-level def/class there. In normal
mode the same tables only label pyright's empty answers as external or
unresolved; they never resolve.
"""
from __future__ import annotations

import ast
import builtins
import os

from .py_classify import DeclIndex
from .py_gates import (BindingIndex, _binding_entry, _binding_import, _binding_scope,
                       _class_body_binds, _import_site_module, _in_graph, _member_target,
                       _static_prefix, record_site)
from .py_model import Discovery, External, SiteRecord, Target, normalize_dist
from .py_semantics import ClassModel, ClassRef
from .treesitter_parser import decode_source

_BUILTIN_NAMES = frozenset(n for n in dir(builtins) if not n.startswith("_"))
IMPORT_ALIASES: dict[str, str] = {
    "yaml": "pyyaml", "dateutil": "python-dateutil", "PIL": "pillow", "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn", "cv2": "opencv-python", "attr": "attrs", "jwt": "pyjwt",
    "dotenv": "python-dotenv", "serial": "pyserial", "Crypto": "pycryptodome",
    "OpenSSL": "pyopenssl", "magic": "python-magic", "docx": "python-docx",
    "pptx": "python-pptx", "MySQLdb": "mysqlclient"}


class ImportTable:
    def __init__(self, disc: Discovery, entities: dict[str, dict], decls: DeclIndex, *,
                 stdlib: frozenset[str], stub_dists: dict[str, frozenset[str]],
                 visible_roots: dict[str, list[str]],
                 duplicates: dict[str, dict[str, list[str]]]) -> None:
        self._disc = disc
        self._entities = entities
        self._decls = decls
        self._stdlib = stdlib
        self._stub_dists = stub_dists
        self._root = os.path.realpath(disc.repo_root)
        self._roots = {u: [self._abs(r) for r in roots] for u, roots in visible_roots.items()}
        self._dups = duplicates
        self._bindings: BindingIndex | None = None
        self._model: ClassModel | None = None

    def _abs(self, root: str) -> str:
        return os.path.realpath(root if os.path.isabs(root) else os.path.join(self._root, root))

    def _search_roots(self, relpath: str) -> list[str]:
        unit = (self._entities.get(relpath) or {}).get("unit") or ""
        roots = list(self._roots.get(unit) or [])
        own_dir = os.path.dirname(os.path.join(self._root, relpath))
        if not any(own_dir == r or own_dir.startswith(r + os.sep) for r in roots):
            roots.insert(0, own_dir)
        return roots

    def module_file(self, module: str, from_relpath: str) -> str | None:
        """Repo relpath of `module` for code in `from_relpath`, searched in spec §3.3
        order; None when the first provider is outside the repo or nothing
        provides it. R11 uses it through `RuleContext.module_file`."""
        sub = module.replace(".", "/")
        for root in self._search_roots(from_relpath):
            for cand in (sub + ".py", sub + "/__init__.py"):
                path = os.path.join(root, cand)
                if os.path.isfile(path):
                    rel = os.path.relpath(os.path.realpath(path), self._root).replace(os.sep, "/")
                    return rel if rel in self._entities else None
        return None

    def _rec(self, relpath, member, site, status, via, **fields) -> SiteRecord:
        return SiteRecord(site=record_site(self._entities.get(relpath) or {}, member, site),
                          status=status, via=via, **fields)

    def _declared_dist(self, unit: str, root: str) -> str | None:
        try:
            declared = set(self._disc.unit(unit).declared_deps)
        except KeyError:
            return None
        names = {normalize_dist(root)}
        names |= {d for d, tops in self._stub_dists.items() if root in tops}
        if root in IMPORT_ALIASES:
            names.add(IMPORT_ALIASES[root])
        matches = sorted(names & declared)
        return matches[0] if len(matches) == 1 else None

    def _label_module(self, relpath: str, member: dict, site: dict, module: str,
                      qualname: str | None, via: str) -> SiteRecord:
        if self.module_file(module, relpath) is not None:
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        root = module.split(".")[0]
        unit = (self._entities.get(relpath) or {}).get("unit") or ""
        if root in self._stdlib:
            ext = External(dist="stdlib", evidence="name", module=module, qualname=qualname)
        elif (dist := self._declared_dist(unit, root)) is not None:
            ext = External(dist=dist, evidence="declared-dependency", module=module, qualname=qualname)
        else:
            ext = External(dist=None, evidence="unattributed", module=module, qualname=qualname)
        return self._rec(relpath, member, site, "external", via, external=ext)

    def _labels(self, relpath, member, site, dotted, via) -> SiteRecord:
        """External label from the one module-level import of the callee's first name."""
        rec = self._entities.get(relpath) or {}
        first = dotted.split(".")[0] if dotted else ""
        binds = (rec.get("bindings") or {}).get(first) or []
        if not dotted or not binds:
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        imports = [b for b in binds if b.get("kind") == "import"]
        if len(binds) != 1 or len(imports) != 1:
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        b = imports[0]
        module, imported = _binding_import(b)
        if module is None:
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        qual = ".".join(p for p in [imported, *dotted.split(".")[1:]] if p) or None
        if (_binding_entry(rec, b, first) or {}).get("level"):
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        return self._label_module(relpath, member, site, module, qual, via)

    def _import_site(self, relpath, member, site, via, *, resolve: bool) -> SiteRecord:
        module, level = _import_site_module(site, relpath, self._decls)
        if not module:
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        mfile = self.module_file(module, relpath)
        if mfile is not None:
            if not resolve:
                return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
            rec = self._entities[mfile]
            t = Target(unit=rec.get("unit") or "", module=rec.get("module") or module,
                       qualname="", relpath=mfile, line=1, kind="module")
            return self._rec(relpath, member, site, "resolved", via, target=t)
        if level:
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        return self._label_module(relpath, member, site, module, None, via)

    def label_empty(self, relpath: str, member: dict, site: dict) -> SiteRecord:
        """Normal mode: label pyright's empty answer as external or unresolved (via "none")."""
        via = "none"
        kind = site.get("kind")
        if kind == "import":
            return self._import_site(relpath, member, site, via, resolve=False)
        if kind not in ("call", "decorator", "base") or site.get("callee_shape") in ("call", "subscript"):
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        head = _static_prefix(site.get("dotted") or "")
        first = head.split(".")[0] if head else ""
        scope = _binding_scope(self._decls, relpath, member, first) if first else None
        if (not head or scope is None or scope.get("member_kind") != "module_body"
                or _class_body_binds(self._decls, relpath, site, first)):
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        return self._labels(relpath, member, site, head, via)

    def _dup_path(self, module: str, unit: str) -> str | None:
        dups = self._dups.get(unit) or {}
        parts = module.split(".")
        for i in range(1, len(parts) + 1):
            dotted = ".".join(parts[:i])
            for key in (dotted, dotted.replace(".", "/")):
                if key in dups:
                    return key
        return None

    def _index(self) -> BindingIndex:
        """Binding chains whose module lookup follows each unit's visible roots."""
        if self._bindings is None:
            self._bindings = _TableBindings(self, self._entities, self._decls)
        return self._bindings

    def _class_model(self) -> ClassModel:
        """H3 in this mode: bases and metaclasses resolved through the import table."""
        if self._model is None:
            bases, metas, decos = {}, {}, {}
            for relpath, rec in self._entities.items():
                for c in rec.get("classes") or []:
                    if c.get("kind") == "module":
                        continue
                    key = (relpath, c["qualname"])
                    bases[key] = [self._class_ref(relpath, b.get("text") or "")
                                  for b in c.get("bases") or []]
                    meta = c.get("metaclass")
                    text = meta.get("text") if isinstance(meta, dict) else meta
                    metas[key] = self._class_ref(relpath, text) if text else None
                    decos[key] = [self.resolve_decorator(relpath, d)
                                  for d in c.get("class_decorators") or []]
            self._model = ClassModel(self._decls, bases, metas, decos)
        return self._model

    def _class_ref(self, relpath: str, text: str) -> ClassRef:
        head = _static_prefix(text)
        if not head:
            return ClassRef(False, "")
        if "." not in head and self._builtin(relpath, head):
            return ClassRef(False, f"builtins.{head}")
        end = self._strict_end(relpath, head)
        if isinstance(end, Target):
            return (ClassRef(True, end.qualname, end.relpath) if end.kind == "class"
                    else ClassRef(False, ""))
        return ClassRef(False, end or "")

    def _builtin(self, relpath: str, name: str) -> bool:
        """`name` is a builtin here: no binding of the file, star imports included, may shadow it."""
        return name in _BUILTIN_NAMES and not self._index()._effective((None, relpath), name)

    def _strict_end(self, relpath: str, dotted: str) -> Target | str | None:
        """Where a strict chain from this module's binding of `dotted` ends: an
        in-graph def/class Target, an external fq name, or None."""
        index = self._index()
        steps = index.alias_chain(relpath, dotted)
        if not index._strict(steps, getattr_from=1):
            return None
        last = steps[-1]
        if last["end"] in ("def", "class") and _in_graph(last["target"]) and not last["rest"]:
            return last["target"]
        if last["end"] == "external" and last["target"] is not None:
            t = last["target"]
            return ".".join(p for p in [t.module, t.qualname, *last["rest"]] if p)
        return None

    def _constructor(self, cls: Target) -> Target:
        model = self._class_model()
        lk = model.constructor_target(model.ref(cls.relpath, cls.qualname))
        if lk.result == "DEF" and lk.owner is not None and lk.owner.in_repo and lk.member_qualname:
            init = _member_target(self._decls, lk.owner.relpath, lk.member_qualname)
            if init is not None:
                return init
        return cls

    def _local_import(self, relpath: str, scope: dict, name: str) -> tuple[str, str | None] | None:
        """(module, imported name) when the only binding of `name` in the function
        `scope` is one import in its own body (spec §5.9 scope check). Imports
        inside nested functions and classes bind elsewhere, and an import under
        `if TYPE_CHECKING:` never runs, so neither counts."""
        rec = self._entities.get(relpath) or {}
        ranges = scope.get("name_ranges") or []
        if len(ranges) != 1:
            return None
        lo, hi = scope.get("start_line") or 0, scope.get("end_line") or 0
        nested = [(n.get("start_line") or 0, n.get("end_line") or 0)
                  for c in rec.get("classes") or [] for n in [c, *(c.get("members") or [])]
                  if lo < (n.get("start_line") or 0) and (n.get("end_line") or 0) <= hi]
        found = []
        for imp in rec.get("imports") or []:
            line = imp.get("line") or 0
            if (imp.get("context") != "function" or imp.get("type_checking")
                    or not lo <= line <= hi or any(a <= line <= b for a, b in nested)):
                continue
            for n in imp.get("names") or []:
                written = n.get("name") or ""
                if imp.get("kind") == "import":
                    bound = n.get("alias") or written.split(".")[0]
                    if bound == name:
                        found.append((written if n.get("alias") else written.split(".")[0],
                                      None, line))
                elif written != "*" and (n.get("alias") or written) == name:
                    module = imp.get("module")
                    if module:
                        found.append((module, written, line))
        if len(found) != 1:
            return None
        binds = _local_bindings(self._source(relpath), ranges[0][0], name)
        if binds != [("import", found[0][2])]:
            return None
        return found[0][0], found[0][1]

    def _source(self, relpath: str) -> str | None:
        try:
            with open(os.path.join(self._root, relpath), "rb") as f:
                return decode_source(f.read())
        except OSError:
            return None

    def resolve(self, relpath: str, member: dict, site: dict) -> SiteRecord:
        """Import-table mode (spec §5.9). Run apply_gates on the result as usual."""
        via = "import-table"
        kind = site.get("kind")
        if kind == "import":
            return self._import_site(relpath, member, site, via, resolve=True)
        if kind not in ("call", "decorator", "base") or site.get("callee_shape") in ("call", "subscript"):
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        dotted = (site.get("dotted") or "").strip()
        if not dotted or _static_prefix(dotted) != dotted:
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        first = dotted.split(".")[0]
        if _class_body_binds(self._decls, relpath, site, first):
            return self._rec(relpath, member, site, "unresolved", via, reason="shadowed")
        scope = _binding_scope(self._decls, relpath, member, first)
        unit = (self._entities.get(relpath) or {}).get("unit") or ""
        if scope is not None and scope.get("member_kind") != "module_body":
            local = self._local_import(relpath, scope, first)
            if local is None:
                return self._rec(relpath, member, site, "unresolved", via, reason="shadowed")
            module, attr = local
            mfile = self.module_file(module, relpath)
            if mfile is None:
                qual = ".".join(p for p in [attr, *dotted.split(".")[1:]] if p) or None
                return self._label_module(relpath, member, site, module, qual, via)
            tail = ".".join(p for p in [attr, *dotted.split(".")[1:]] if p)
            steps = self._index().alias_chain(mfile, tail) if tail else []
            modules = [module] + [s["module"] for s in steps]
            target = self._index()._single_chain_end(steps, getattr_from=0)
        else:
            steps = self._index().alias_chain(relpath, dotted)
            modules = [s["module"] for s in steps[1:]]
            target = self._index()._single_chain_end(steps, getattr_from=1)
        if target is None:
            if scope is None and self._builtin(relpath, first):
                return self._rec(relpath, member, site, "builtin", via)
            if steps and steps[-1]["end"] == "external" or scope is None:
                return self._labels(relpath, member, site, dotted, via)
            return self._rec(relpath, member, site, "unresolved", via, reason="no-answer")
        modules.append(target.module)
        if any(self._dup_path(m, unit) for m in modules if m):
            return self._rec(relpath, member, site, "ambiguous", via, reason="duplicate-package",
                             candidates=[target])
        if target.kind == "class" and kind != "base":
            target = self._constructor(target)
        return self._rec(relpath, member, site, "resolved", via, target=target)

    def resolve_decorator(self, relpath: str, decorator: dict) -> Target | str | None:
        """transparent()'s resolve_decorator in import-table mode: an in-repo
        Target, an external fq name, or None."""
        head = _static_prefix(decorator.get("text") or "")
        if not head:
            return None
        if self._builtin(relpath, head.split(".")[0]):
            return f"builtins.{head}"
        return self._strict_end(relpath, head)

class _TableBindings(BindingIndex):
    """BindingIndex whose module lookup follows each unit's visible roots."""

    def __init__(self, table: "ImportTable", entities, decls) -> None:
        super().__init__(entities, decls)
        self._table = table

    def _find_module(self, module, from_key):
        if from_key[0] is not None:
            return super()._find_module(module, from_key)
        relpath = self._table.module_file(module, from_key[1])
        return (None, relpath) if relpath else None


def _local_bindings(content: str | None, def_line: int, name: str) -> list[tuple[str, int]] | None:
    """(kind, line) of each binding of `name` in the own scope of the function whose
    `def` is on `def_line`; kind is "import" or "other". None when the source
    cannot be parsed or the function declares `name` global or nonlocal."""
    if content is None:
        return None
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return None
    func = next((n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.lineno == def_line),
                None)
    if func is None:
        return None
    out = []
    args = func.args
    for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
        if a is not None and a.arg == name:
            out.append(("other", a.lineno))
    stack = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out += [("other", node.lineno)] if node.name == name else []
            stack.extend([*node.decorator_list, *node.args.defaults,
                          *[d for d in node.args.kw_defaults if d is not None]])
            continue
        if isinstance(node, ast.ClassDef):
            out += [("other", node.lineno)] if node.name == name else []
            stack.extend([*node.decorator_list, *node.bases, *node.keywords])
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            out += [("other", n.lineno) for n in ast.walk(node)
                    if isinstance(n, ast.NamedExpr) and n.target.id == name]
            continue
        if isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names:
            return None
        if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, (ast.Store, ast.Del)):
            out.append(("other", node.lineno))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound = alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import)
                                         else alias.name)
                if bound == name:
                    out.append(("import", node.lineno))
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            out.append(("other", node.lineno))
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name == name:
            out.append(("other", node.lineno))
        elif isinstance(node, ast.MatchMapping) and node.rest == name:
            out.append(("other", node.lineno))
        stack.extend(ast.iter_child_nodes(node))
    return sorted(out, key=lambda b: b[1])
