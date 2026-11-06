"""Location classification for Phase 1.6 (spec §5.2 steps 2-4, §5.3, §4.4).

pyright answers a definition request with locations. normalize_locations()
folds the locations that name one target, classify() puts each location in
one of the ten rows of spec §5.3, and DeclIndex maps an in-repo location to
the entity node whose name range contains it.
"""
from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urlparse

from .py_model import Dist, Env, Target, fq, normalize_dist
from .py_session import Location
from .treesitter_parser import decode_source, qualname_at

NO_POSITION = -1                       # line0/col0 of an in-repo copy that no node matches
STDLIB_PATH_TWINS = frozenset({"ntpath", "posixpath"})   # folded as one target "os.path"
_IDENT = re.compile(r"[^\W\d]\w*")      # a Python identifier, Unicode letters included
_DECL_TAIL = re.compile(r"\s*(?::|=(?!=))")
_BLOCK_HEAD = re.compile(
    r"(?:if|elif|else|try|except|finally|with|for|while|match|case|async\s+(?:with|for))\b")
_LINE_BREAK = re.compile(r"\r\n|\r|\n")


@dataclass(frozen=True)
class DeclHit:
    kind: str            # class|method|module|value  (value = variable/parameter/attribute)
    relpath: str
    module: str
    qualname: str        # class or member qualname; "" for module; enclosing member for value
    line: int            # 1-based def line (the location's own line for value)
    unit: str


class DeclIndex:
    """Entity nodes of one repo, looked up by position, qualname or module.

    at() returns the node whose name range contains a 0-based LSP position.
    A module answer from pyright is the zero-length range at (0, 0), so
    at(relpath, 0, 0) is the module. A variable that starts a file shares
    that start position; only import sites can have a module target, so a
    module hit on any other site kind must be read as a value.
    """

    def __init__(self) -> None:
        self._root: str | None = None
        self._files: dict[str, dict] = {}
        self._classes: dict[tuple[str, str], dict] = {}
        self._members: dict[tuple[str, str], dict] = {}
        self._owner: dict[tuple[str, str], str] = {}
        self._names: dict[str, dict[int, list[tuple[int, int, DeclHit]]]] = {}
        self._member_spans: dict[str, list[tuple[int, int, dict]]] = {}
        self._class_spans: dict[str, list[tuple[int, int, dict]]] = {}
        self._modules: dict[str, list[str]] = {}
        self._sources: dict[str, str | None] = {}
        self._trees: dict[str, ast.Module | None] = {}

    @classmethod
    def from_entities(cls, entities: dict[str, dict], root: str | None = None) -> "DeclIndex":
        """entities: relpath -> C2 FileRecord. root: repo root, needed by source()."""
        idx = cls()
        idx._root = root
        for relpath in sorted(entities):
            idx._add_file(relpath, entities[relpath])
        return idx

    def _add_file(self, relpath: str, rec: dict) -> None:
        self._files[relpath] = rec
        module = rec.get("module") or ""
        unit = rec.get("unit") or ""
        if module:
            self._modules.setdefault(module, []).append(relpath)
        names = self._names.setdefault(relpath, {})
        for c in rec.get("classes", []):
            cq = c["qualname"]
            self._classes[(relpath, cq)] = c
            if c["kind"] != "module":
                ranges = c["name_ranges"]
                line = ranges[-1][0] if ranges else c["start_line"]
                hit = DeclHit("class", relpath, module, cq, line, unit)
                self._class_spans.setdefault(relpath, []).append(
                    (c["start_line"], c["end_line"], c))
                for sl, sc, _el, ec in ranges:
                    names.setdefault(sl, []).append((sc, ec, hit))
            for m in c.get("members", []):
                mq = m["qualname"]
                self._members[(relpath, mq)] = m
                self._owner[(relpath, mq)] = cq
                self._member_spans.setdefault(relpath, []).append(
                    (m["start_line"], m["end_line"], m))
                hit = DeclHit("method", relpath, module, mq, m["start_line"], unit)
                for sl, sc, _el, ec in m.get("name_ranges", []):
                    names.setdefault(sl, []).append((sc, ec, hit))

    def at(self, relpath: str, line0: int, col0: int) -> DeclHit | None:
        rec = self._files.get(relpath)
        if rec is None or line0 < 0 or col0 < 0:
            return None
        line = line0 + 1
        for sc, ec, hit in self._names.get(relpath, {}).get(line, ()):
            if sc <= col0 < ec:
                return hit
        module, unit = rec.get("module") or "", rec.get("unit") or ""
        if line0 == 0 and col0 == 0:
            return DeclHit("module", relpath, module, "", 1, unit)
        member = self._innermost(relpath, line, include_def_line=True)
        if member is None:
            return None
        return DeclHit("value", relpath, module, member["qualname"], line, unit)

    def _innermost(self, relpath: str, line: int, include_def_line: bool) -> dict | None:
        best: dict | None = None
        best_key: tuple[int, int] | None = None
        for start, end, m in self._member_spans.get(relpath, ()):
            body = m.get("member_kind") == "module_body"
            if not (start <= line <= end):
                continue
            if not include_def_line and not body and line == start:
                continue
            key = (end - start, -start)
            if best_key is None or key < best_key:
                best, best_key = m, key
        return best

    def scope_member(self, relpath: str, line: int) -> dict | None:
        """The member whose code runs at a 1-based line (spec §4.3).

        A def line belongs to the enclosing scope: defaults, annotations and
        decorators run there. `<module>` is the answer at top level and in
        class bodies.
        """
        return self._innermost(relpath, line, include_def_line=False)

    def enclosing_classes(self, relpath: str, line: int) -> list[dict]:
        """Class records (not `<module>`) whose span holds a 1-based line, innermost first."""
        found = [(e - s, -s, c) for s, e, c in self._class_spans.get(relpath, ())
                 if s <= line <= e]
        return [c for _size, _neg, c in sorted(found, key=lambda t: (t[0], t[1]))]

    def file(self, relpath: str) -> dict | None:
        return self._files.get(relpath)

    def cls(self, relpath: str, qualname: str) -> dict | None:
        return self._classes.get((relpath, qualname))

    def member(self, relpath: str, qualname: str) -> dict | None:
        return self._members.get((relpath, qualname))

    def member_owner(self, relpath: str, qualname: str) -> str | None:
        """Qualname of the class record that lists the member (`<module>` for functions)."""
        return self._owner.get((relpath, qualname))

    def module_file(self, module: str) -> str | None:
        files = self._modules.get(module, [])
        return files[0] if len(files) == 1 else None

    def module_files(self, module: str) -> list[str]:
        return list(self._modules.get(module, []))

    def has_module(self, module: str) -> bool:
        """True when a scanned file is `module` or lies below it (namespace packages too)."""
        prefix = module + "."
        return any(m == module or m.startswith(prefix) for m in self._modules)

    def relpaths(self) -> list[str]:
        return sorted(self._files)

    def target(self, hit: DeclHit) -> Target:
        if hit.kind not in ("method", "class", "module"):
            raise ValueError(f"a {hit.kind} hit is not a target")
        return Target(unit=hit.unit, module=hit.module, qualname=hit.qualname,
                      relpath=hit.relpath, line=hit.line, kind=hit.kind)

    def source(self, relpath: str) -> str | None:
        """Decoded text of a scanned file, or None without a root or on read errors."""
        if relpath not in self._sources:
            text = None
            if self._root is not None and relpath in self._files:
                try:
                    with open(os.path.join(self._root, relpath), "rb") as f:
                        text = decode_source(f.read())
                except OSError:
                    text = None
            self._sources[relpath] = text
        return self._sources[relpath]

    def parsed(self, relpath: str) -> ast.Module | None:
        """ast of a scanned file; None when it cannot be read or parsed."""
        if relpath not in self._trees:
            text = self.source(relpath)
            tree = None
            if text is not None:
                try:
                    tree = ast.parse(text)
                except (SyntaxError, ValueError):
                    tree = None
            self._trees[relpath] = tree
        return self._trees[relpath]


@dataclass
class ClassifyContext:
    repo: str
    repo_root: str
    scanned: frozenset[str]
    typeshed: str
    env: Env
    dists: list[Dist]
    base_stdlib_dirs: tuple[str, ...]
    peer_roots: dict[str, tuple[str, str]]       # abs import root -> (peer repo, peer unit key)
    unit_keys: frozenset[str]
    unit_import_roots: dict[str, tuple[str, ...]]   # unit key -> abs import roots
    peer_repo_roots: dict[str, str] = field(default_factory=dict)   # peer repo -> abs repo root
    warnings: list[str] = field(default_factory=list)   # row 10 notes; sub-plan 08 prints them
    unit_roots: dict[str, str] = field(default_factory=dict)   # unit key -> abs unit root


@dataclass(frozen=True)
class Classified:
    kind: str            # builtin|stdlib|stub|installed|in-repo|peer|unscanned|unknown|stub-only
    path: str            # abs realpath
    line0: int
    col0: int
    relpath: str | None = None     # in-repo relpath (also after mapping a site-packages copy)
    dist: str | None = None
    peer_repo: str | None = None
    peer_relpath: str | None = None


@dataclass
class _Derived:
    repo: str
    scanned: dict[str, str]                       # realpath -> scanned relpath
    ts_stdlib: str
    ts_stubs: str
    ts_builtins: str
    site_dirs: tuple[str, ...]
    editable: tuple[tuple[str, Dist], ...]        # third-party editable roots outside the repo
    base_stdlib: tuple[str, ...]
    peers: tuple[tuple[str, str, str], ...]       # (realpath root, peer repo, unit), deepest first
    peer_repo_roots: dict[str, str]
    by_file: dict[str, Dist]
    unit_roots: dict[str, str]                    # unit key -> realpath unit root
    warned: set[str]                              # paths already reported by row 10


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _posix(rel: str) -> str:
    return rel.replace(os.sep, "/")


def _derived(ctx: ClassifyContext) -> _Derived:
    """Realpaths and owner maps of a context, computed once.

    The result is kept in the instance dict; a context is treated as fixed
    after its first use.
    """
    d = ctx.__dict__.get("_derived")
    if d is None:
        d = _derive(ctx)
        ctx.__dict__["_derived"] = d
    return d


def _derive(ctx: ClassifyContext) -> _Derived:
    real = os.path.realpath
    repo = real(ctx.repo_root)
    scanned: dict[str, str] = {}
    for rel in sorted(ctx.scanned):
        scanned.setdefault(real(os.path.join(ctx.repo_root, rel)), rel)
    ts = real(ctx.typeshed)
    sites = [real(p) for p in ctx.env.site_packages]
    if ctx.env.kind == "pep582":                  # extra_paths holds the __pypackages__ lib (03)
        sites += [real(p) for p in ctx.env.extra_paths]
    peers = tuple(sorted(((real(r), name, unit) for r, (name, unit) in ctx.peer_roots.items()),
                         key=lambda t: (-len(t[0]), t[0])))
    by_file: dict[str, Dist] = {}
    editable: list[tuple[str, Dist]] = []
    for dist in ctx.dists:
        for f in dist.files:
            by_file.setdefault(f, dist)
        for root in dist.editable_roots:
            rr = real(root)
            if not _under(rr, repo) and not any(_under(rr, p[0]) for p in peers):
                editable.append((rr, dist))
    editable.sort(key=lambda t: (-len(t[0]), t[0]))
    return _Derived(
        repo=repo, scanned=scanned,
        ts_stdlib=os.path.join(ts, "stdlib"), ts_stubs=os.path.join(ts, "stubs"),
        ts_builtins=os.path.join(ts, "stdlib", "builtins.pyi"),
        site_dirs=tuple(sorted(set(sites), key=lambda p: (-len(p), p))),
        editable=tuple(editable),
        base_stdlib=tuple(real(p) for p in ctx.base_stdlib_dirs),
        peers=peers,
        peer_repo_roots={k: real(v) for k, v in ctx.peer_repo_roots.items()},
        by_file=by_file, unit_roots={k: real(v) for k, v in ctx.unit_roots.items()},
        warned=set())


def _site_dir(path: str, d: _Derived) -> str | None:
    for sp in d.site_dirs:
        if _under(path, sp):
            return sp
    return None


def _owner(path: str, sp: str, d: _Derived) -> Dist | None:
    """Distribution that installed a site-packages file (RECORD).

    A file `<name>-stubs/<rest>.pyi` belongs to the distribution whose
    RECORD has `<name>/<rest>.py` or `<name>/<rest>.pyi`, else to the stub
    distribution itself (spec §5.3 row 5), file by file.
    """
    top, _, rest = os.path.relpath(path, sp).partition(os.sep)
    if top.endswith("-stubs") and rest:
        stem = os.path.splitext(os.path.join(sp, top[:-len("-stubs")], rest))[0]
        for ext in (".py", ".pyi"):
            runtime = d.by_file.get(stem + ext)
            if runtime is not None:
                return runtime
    return d.by_file.get(path)


def _repo_url(direct_url: dict | None, repo: str) -> str | None:
    """Realpath of a direct_url.json file:// URL under the repo (dir_info or archive_info)."""
    if not isinstance(direct_url, dict):
        return None
    if "dir_info" not in direct_url and "archive_info" not in direct_url:
        return None
    parsed = urlparse(str(direct_url.get("url", "")))
    if parsed.scheme != "file":
        return None
    path = os.path.realpath(unquote(parsed.path))
    return path if _under(path, repo) else None


def _copy_unit(owner: Dist | None, ctx: ClassifyContext, d: _Derived) -> str | None:
    """Key of the in-repo unit a site-packages copy came from (spec §5.3 row 4), else None.

    Units named like the distribution are its key and `<key>@<root>` (03 keys
    a second same-named unit that way). With two or more of them the copy is
    never mapped: it stays installed, and G5 handles the duplicate providers.
    A dir_info URL must lie inside the unit's root; an archive URL (a wheel
    built from the unit) needs no root.
    """
    if owner is None:
        return None
    url = _repo_url(owner.direct_url, d.repo)
    named = [k for k in ctx.unit_keys if k == owner.key or k.startswith(owner.key + "@")]
    if url is None or len(named) != 1:
        return None
    if "dir_info" in owner.direct_url:
        root = d.unit_roots.get(named[0])
        if root is None or not _under(url, root):
            return None
    return named[0]


def _copy_source(path: str, sp: str, unit_key: str, ctx: ClassifyContext,
                 d: _Derived) -> str | None:
    """Scanned relpath of the unit source file a site-packages copy came from."""
    rel = os.path.relpath(path, sp)
    names = [rel, rel[:-1]] if rel.endswith(".pyi") else [rel]
    for root in ctx.unit_import_roots.get(unit_key, ()):
        for name in names:
            hit = d.scanned.get(os.path.realpath(os.path.join(root, name)))
            if hit is not None:
                return hit
    return None


def classify(loc: Location, ctx: ClassifyContext) -> Classified:
    """Spec §5.3: the first matching row wins."""
    path = os.path.realpath(loc[0])
    line0, col0 = loc[1], loc[2]
    d = _derived(ctx)
    if path == d.ts_builtins:
        return Classified("builtin", path, line0, col0)
    if _under(path, d.ts_stdlib):
        return Classified("stdlib", path, line0, col0, dist="stdlib")
    if _under(path, d.ts_stubs):
        folder = os.path.relpath(path, d.ts_stubs).split(os.sep)[0]
        return Classified("stub", path, line0, col0, dist=normalize_dist(folder))
    sp = _site_dir(path, d)
    if sp is not None:
        owner = _owner(path, sp, d)
        unit = _copy_unit(owner, ctx, d)
        if unit is not None:
            # Row 4 copy that normalize_locations() could not map to a node.
            source = _copy_source(path, sp, unit, ctx, d)
            if source is None:
                return Classified("unscanned", path, line0, col0, dist=owner.key)
            return Classified("in-repo", path, NO_POSITION, NO_POSITION,
                              relpath=source, dist=owner.key)
        return Classified("installed", path, line0, col0,
                          dist=owner.key if owner is not None else None)
    for root, dist in d.editable:
        if _under(path, root):
            return Classified("installed", path, line0, col0, dist=dist.key)
    if any(_under(path, b) for b in d.base_stdlib):
        return Classified("stdlib", path, line0, col0, dist="stdlib")
    for root, peer_repo, _unit in d.peers:
        if _under(path, root):
            base = d.peer_repo_roots.get(peer_repo)
            rel = _posix(os.path.relpath(path, base)) if base and _under(path, base) else None
            return Classified("peer", path, line0, col0, peer_repo=peer_repo, peer_relpath=rel)
    rel = d.scanned.get(path)
    if rel is not None:
        return Classified("in-repo", path, line0, col0, relpath=rel)
    if _under(path, d.repo):
        kind = "stub-only" if path.endswith(".pyi") else "unscanned"
        return Classified(kind, path, line0, col0, relpath=_posix(os.path.relpath(path, d.repo)))
    if path not in d.warned:
        d.warned.add(path)
        ctx.warnings.append(
            f"pyright answered with {path}, which is outside the repo, the bundled typeshed, "
            f"the environment and the peers; the environment looks wrong (spec §5.3 row 10)")
    return Classified("unknown", path, line0, col0)


def module_of_path(path: str, root: str) -> str | None:
    """Dotted module of a .py/.pyi file under root; `<name>-stubs` reads as `<name>`."""
    rel = os.path.relpath(path, root)
    if rel == os.curdir or rel.startswith(os.pardir):
        return None
    parts = rel.split(os.sep)
    stem, ext = os.path.splitext(parts[-1])
    if ext not in (".py", ".pyi"):
        return None
    parts[-1] = stem
    if parts[-1] == "__init__":
        parts.pop()
    if parts and parts[0].endswith("-stubs"):
        parts[0] = parts[0][:-len("-stubs")]
    return ".".join(parts) if parts else None


_TEXTS: dict[tuple[str, int, int], str | None] = {}


def _stamp(path: str) -> tuple[str, int, int] | None:
    """Cache key of a file version: (path, mtime_ns, size)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (path, st.st_mtime_ns, st.st_size)


def _read_text(stamp: tuple[str, int, int]) -> str | None:
    if stamp not in _TEXTS:
        try:
            with open(stamp[0], "rb") as f:
                _TEXTS[stamp] = decode_source(f.read())
        except OSError:
            _TEXTS[stamp] = None
    return _TEXTS[stamp]


def _cp_index(line: str, col16: int) -> int:
    units = 0
    for i, ch in enumerate(line):
        if units >= col16:
            return i
        units += 2 if ord(ch) > 0xFFFF else 1
    return len(line)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _module_variable(content: str, line0: int, col0: int) -> str | None:
    """Name of a module-level variable declared at the position, else None.

    pyright answers `Generic`, `Protocol` or `TypedDict` with a variable in
    typing.pyi (`Protocol: _SpecialForm`). The name must start the statement
    and every enclosing block must be an if/try/with/for/while/match block.
    """
    lines = _LINE_BREAK.split(content)
    if not 0 <= line0 < len(lines):
        return None
    text = lines[line0]
    start = _cp_index(text, col0)
    m = _IDENT.match(text, start)
    if m is None or start != _indent(text) or not _DECL_TAIL.match(text, m.end()):
        return None
    level = start
    i = line0
    while level > 0:
        i -= 1
        if i < 0:
            return None
        above = lines[i]
        stripped = above.strip()
        if not stripped or stripped.startswith("#") or _indent(above) >= level:
            continue
        if not _BLOCK_HEAD.match(stripped):
            return None
        level = _indent(above)
    return m.group(0)


_QUALNAMES: dict[tuple, str | None] = {}


def _qualname_in(path: str, line0: int, col0: int) -> str | None:
    """Qualname of the def/class, or module-level variable, declared at a position.

    Cached per file version, because qualname_at parses the whole file on
    every call.
    """
    stamp = _stamp(path)
    if stamp is None:
        return None
    key = (stamp, line0, col0)
    if key not in _QUALNAMES:
        content = _read_text(stamp)
        name = None
        if content is not None:
            hit = qualname_at(content, line0 + 1, col0)
            name = hit[0] if hit is not None else _module_variable(content, line0, col0)
        _QUALNAMES[key] = name
    return _QUALNAMES[key]


def external_symbol(path: str, root: str, line0: int, col0: int) -> tuple[str, str] | None:
    """(module, qualname) of the declaration at a location outside this repo.

    The module comes from the path below root (site-packages, typeshed,
    a peer import root); the qualname from the def/class whose name range
    holds the position, or from a module-level variable declared there.
    (0, 0) is the module itself, qualname "".
    """
    module = module_of_path(path, root)
    if module is None:
        return None
    if line0 == 0 and col0 == 0:
        return module, ""
    qualname = _qualname_in(path, line0, col0)
    return (module, qualname) if qualname else None


def _symbol_root(c: Classified, ctx: ClassifyContext) -> str | None:
    d = _derived(ctx)
    if c.kind in ("builtin", "stdlib"):
        if _under(c.path, d.ts_stdlib):
            return d.ts_stdlib
        return next((b for b in d.base_stdlib if _under(c.path, b)), None)
    if c.kind == "stub":
        folder = os.path.relpath(c.path, d.ts_stubs).split(os.sep)[0]
        return os.path.join(d.ts_stubs, folder)
    if c.kind == "installed":
        sp = _site_dir(c.path, d)
        if sp is not None:
            return sp
        return next((r for r, _dist in d.editable if _under(c.path, r)), None)
    if c.kind == "peer":
        return next((r for r, _repo, _unit in d.peers if _under(c.path, r)), None)
    return None


def classified_symbol(c: Classified, ctx: ClassifyContext) -> tuple[str, str] | None:
    """(module, qualname) of an external, builtin or peer location (spec §5.3)."""
    root = _symbol_root(c, ctx)
    if root is None:
        return None
    return external_symbol(c.path, root, c.line0, c.col0)


def external_fq(c: Classified, ctx: ClassifyContext) -> str | None:
    """Dotted full name such as "typing.Generic" or "builtins.property.setter"."""
    sym = classified_symbol(c, ctx)
    return fq(*sym) if sym else None


def _decl_location(decls: DeclIndex, relpath: str, qualname: str, path: str) -> Location | None:
    """Location of a node's first name range, for answers mapped from a copy."""
    if qualname == "":
        return (path, 0, 0, 0, 0)
    m = decls.member(relpath, qualname)
    if m is not None and m.get("name_ranges"):
        sl, sc, el, ec = m["name_ranges"][0]
        return (path, sl - 1, sc, el - 1, ec)
    c = decls.cls(relpath, qualname)
    if c is not None and c["kind"] != "module" and c["name_ranges"]:
        sl, sc, el, ec = c["name_ranges"][0]
        return (path, sl - 1, sc, el - 1, ec)
    return None


def _map_to_source(loc: Location, decls: DeclIndex, ctx: ClassifyContext,
                   d: _Derived) -> Location | None:
    """Rewrite a stub or site-packages copy of in-repo code to the source node.

    Two cases (spec §4.4, §5.3 row 4): an in-repo .pyi beside a scanned .py,
    and a site-packages copy of an in-repo unit with direct_url.json
    evidence. The qualname must exist in the scanned file; a name match on
    the distribution alone is never enough.
    """
    path = loc[0]
    sp = _site_dir(path, d)
    if sp is None:
        if not (path.endswith(".pyi") and _under(path, d.repo)):
            return None
        py = os.path.realpath(path[:-1])
        rel = d.scanned.get(py)
        if rel is None:
            return None
    else:
        unit = _copy_unit(_owner(path, sp, d), ctx, d)
        if unit is None:
            return None
        rel = _copy_source(path, sp, unit, ctx, d)
        if rel is None:
            return None
        py = os.path.realpath(os.path.join(ctx.repo_root, rel))
    if loc[1:] == (0, 0, 0, 0):
        return (py, 0, 0, 0, 0)
    qualname = _qualname_in(path, loc[1], loc[2])
    if qualname is None:
        return None
    return _decl_location(decls, rel, qualname, py)


def _fold_key(loc: Location, decls: DeclIndex, ctx: ClassifyContext, d: _Derived) -> tuple:
    rel = d.scanned.get(loc[0])
    if rel is not None:
        hit = decls.at(rel, loc[1], loc[2])
        if hit is not None and hit.kind in ("method", "class"):
            return ("node", rel, hit.qualname)
        if hit is not None and hit.kind == "module" and loc[1:] == (0, 0, 0, 0):
            return ("module", rel)
        return ("loc",) + tuple(loc)
    c = classify(loc, ctx)
    sym = classified_symbol(c, ctx) if c.kind in (
        "builtin", "stdlib", "stub", "installed", "peer") else None
    if sym is None:
        return ("loc",) + tuple(loc)
    module, qualname = sym
    if c.kind in ("builtin", "stdlib"):
        return ("std", "os.path" if module in STDLIB_PATH_TWINS else module, qualname)
    if c.kind == "peer":
        return ("peer", c.peer_repo, module, qualname)
    return ("3p", module, qualname)


def normalize_locations(locs: list[Location], decls: DeclIndex,
                        ctx: ClassifyContext) -> list[Location]:
    """Spec §5.2 step 2: realpath, map copies, fold overloads and stub pairs.

    One location stays per target. Overload groups and merged definitions
    fold into one node; a stub and its source fold into one (the in-repo
    source, else the stub); ntpath and posixpath count as one stdlib target.
    """
    d = _derived(ctx)
    seen: set[Location] = set()
    flat: list[Location] = []
    for raw in locs:
        loc = (os.path.realpath(raw[0]), raw[1], raw[2], raw[3], raw[4])
        loc = _map_to_source(loc, decls, ctx, d) or loc
        if loc not in seen:
            seen.add(loc)
            flat.append(loc)
    groups: dict[tuple, list[Location]] = {}
    for loc in flat:
        groups.setdefault(_fold_key(loc, decls, ctx, d), []).append(loc)
    out: list[Location] = []
    for members in groups.values():
        stubs = [m for m in members if m[0].endswith(".pyi")]
        out.append(stubs[0] if stubs and not d.scanned.get(members[0][0]) else members[0])
    return out
