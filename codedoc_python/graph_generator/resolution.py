"""Phase 1.6: resolve every call site with pyright and write resolutions.json (spec §5).

Orchestration follows codedoc_csharp's resolution.py: one session per group,
heaviest group first, at most max_sessions sessions at once, one serial retry
for a session whose start timed out during the parallel wave, per-site
degradation, an atomic artifact. Python specifics:
  - wave 1 resolves every `base` site of every group before any call, so the
    class model (MRO, constructors, subclass index) sees all resolved bases;
    it also records each decorator site's target (H4) and each metaclass;
  - wave 2 resolves `import` sites, then every other site kind, per file;
  - a crashed group (a dead server, or five requests in a row that time out)
    restarts once and continues from the next file; a second failure, or a
    server that cannot start, puts the group in import-table mode (§5.9) with
    a loud warning;
  - every file is hashed before it is opened and again after the waves: a
    file that changed during the run makes its records, and the records that
    point into it, `unresolved` with reason "stale".
Per site (§5.2): definition -> normalize -> classify -> declaration lookup ->
rules -> upgrade -> receiver union check -> gates; an empty answer is labelled
by the import table; a rule-only site kind that no rule resolves is
unresolved with reason "no-rule"; a timed-out site is unresolved with reason
"timeout".
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shlex
import shutil
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from . import py_envs
from .lsp_client import LspConnectionError, LspError, LspTimeout
from .py_classify import (
    Classified,
    ClassifyContext,
    DeclHit,
    DeclIndex,
    classified_symbol,
    classify,
    normalize_locations,
)
from .py_gates import BindingIndex, GateContext, apply_gates, record_site
from .py_importtable import ImportTable
from .py_layout import visible_peers
from .py_model import (
    ENTITIES_VERSION,
    RESOLUTIONS_VERSION,
    Discovery,
    Env,
    External,
    Layout,
    Peer,
    SessionGroup,
    SiteRecord,
    Target,
)
from .py_rules import RuleContext, apply_rules, apply_upgrade, apply_with, receiver_union_check
from .py_semantics import ClassModel, ClassRef, transparent
from .py_session import PyrightSession
from .py_units import assign_files, dependency_closure, module_name, origin_of
from .treesitter_parser import SiteFilters, decode_source, parse_entities

PINNED_PYRIGHT = "1.1.414"
RULE_SITE_KINDS = frozenset({"operator", "subscript", "with", "attribute_get", "attribute_set"})
MAX_CONSECUTIVE_TIMEOUTS = 5
_EVIDENCE = {"builtin": "location", "stdlib": "location", "stub": "stub",
             "installed": "installed", "peer": "location"}
_UNRESOLVED = {"unscanned": "unscanned", "unknown": "unknown-location", "stub-only": "stub-only"}


@dataclass
class ResolutionConfig:
    command: list[str]
    index_timeout: float
    request_timeout: float
    max_sessions: int


class StaleEntitiesError(RuntimeError):
    """Entities whose sha256 no longer matches the file on disk (spec §2.6 rule 4)."""

    def __init__(self, relpaths: list[str]) -> None:
        shown = ", ".join(relpaths[:10]) + (" ..." if len(relpaths) > 10 else "")
        super().__init__(f"entities out of date for {len(relpaths)} file(s): {shown}")
        self.relpaths = list(relpaths)


def lsp_command(setting: str) -> list[str]:
    """PY_LSP_COMMAND as argv. A bare executable name is taken from this interpreter's
    bin dir first (the tool venv holds the pinned pyright), then from PATH."""
    argv = shlex.split(setting)
    if argv and os.sep not in argv[0]:
        local = shutil.which(argv[0], path=os.path.dirname(sys.executable))
        if local:
            argv[0] = local
    return argv


def write_resolutions(artifact: dict, path: str) -> None:
    """Write resolutions.json atomically (spec §5.10)."""
    write_json_atomic(artifact, path)


def write_json_atomic(data: dict, path: str) -> None:
    """Write JSON (ASCII only) to a temp file in the same directory, then os.replace it over path."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, f".{os.path.basename(path)}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=True, indent=1)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def resolutions_hash(artifact: dict) -> str:
    """Hash Phase 9's graph checkpoint compares to restart edge writing (spec §5.10).

    "stats" is left out: elapsed_seconds changes on every run (contract C6).
    """
    stable = {key: value for key, value in artifact.items() if key != "stats"}
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


# ---------------------------------------------------------------------
# records
# ---------------------------------------------------------------------


def _lsp_record(site: dict, answers: list[Classified], hits: list[DeclHit | None],
                shared: _Shared, cctx: ClassifyContext) -> SiteRecord:
    """The record for pyright's classified answers when no rule fired.

    It is built in its safe form: several targets are ambiguous (G1), in-repo
    mixed with anything else is ambiguous (G2), a variable, parameter or
    attribute target is dynamic (G7), a location without a node is
    no-declaration (G8). Only one plain in-repo target is resolved. A module
    hit counts only for an `import` site; elsewhere (0, 0) is a variable.
    External answers are kept only when they agree (see _external_record) and
    nothing else was answered: beside an unusable location or one without a
    node they are ambiguous/mixed with no target, candidate or external.
    """
    targets: list[Target] = []
    externals: list[tuple[str, External, Target | None]] = []
    reasons: list[str] = []
    no_declaration = False
    value = False
    for answer, hit in zip(answers, hits):
        if answer.kind == "in-repo":
            if hit is None:
                no_declaration = True
            elif hit.kind == "value" or (hit.kind == "module" and site["kind"] != "import"):
                value = True
            else:
                target = shared.decls.target(hit)
                if target not in targets:
                    targets.append(target)
        elif answer.kind in _EVIDENCE:
            found = _external(answer, shared, cctx)
            if found not in externals:
                externals.append(found)
        else:
            reasons.append(_UNRESOLVED.get(answer.kind, "unknown-location"))
    if targets:
        others = externals or reasons
        if len(targets) == 1 and not (others or value or no_declaration):
            return SiteRecord(site=site, status="resolved", via="lsp", target=targets[0])
        reason = "mixed" if others else ("union" if len(targets) > 1 and not value
                                          and not no_declaration else "ambiguous")
        return SiteRecord(site=site, status="ambiguous", via="lsp", candidates=targets,
                          external=externals[0][1] if externals else None, reason=reason)
    if value:
        return SiteRecord(site=site, status="dynamic", via="lsp")
    if externals and (reasons or no_declaration):
        return SiteRecord(site=site, status="ambiguous", via="lsp", reason="mixed")
    if externals:
        return _external_record(site, externals)
    if no_declaration:
        return SiteRecord(site=site, status="unresolved", via="none", reason="no-declaration")
    return SiteRecord(site=site, status="unresolved", via="none",
                      reason=reasons[0] if reasons else "unknown-location")


def _external_record(site: dict, externals: list[tuple[str, External, Target | None]]) -> SiteRecord:
    """Only external answers: one distribution gives external/builtin, anything else is ambiguous.

    Two or more peer targets are a union; a peer target beside any other
    answer, or answers from different distributions (a builtin counts as
    stdlib), are mixed. Those ambiguous records carry no target, candidate or
    external, so nothing downstream can pick one of them.
    """
    peer_targets: list[Target] = []
    for _, _, target in externals:
        if target is not None and target not in peer_targets:
            peer_targets.append(target)
    if len(peer_targets) > 1:
        return SiteRecord(site=site, status="ambiguous", via="lsp", reason="union")
    dists = {"stdlib" if kind == "builtin" else ext.dist for kind, ext, _ in externals}
    if (peer_targets and len(externals) > 1) or len(dists) > 1:
        return SiteRecord(site=site, status="ambiguous", via="lsp", reason="mixed")
    builtin = all(kind == "builtin" for kind, _, _ in externals)
    _, ext, peer_target = next(e for e in externals if builtin or e[0] != "builtin")
    return SiteRecord(site=site, status="builtin" if builtin else "external", via="lsp",
                      external=ext, target=peer_target)


def _external(answer: Classified, shared: _Shared,
              cctx: ClassifyContext) -> tuple[str, External, Target | None]:
    """External for a non-repo answer; a peer answer also carries its {repo, relpath, qualname} target."""
    if answer.kind == "peer":
        index = shared.peer_decls.get(answer.peer_repo or "")
        root = shared.peer_repo_roots.get(answer.peer_repo or "")
        relpath = (os.path.relpath(answer.path, root).replace(os.sep, "/")
                   if root and answer.path.startswith(root + os.sep) else answer.peer_relpath)
        hit = (index.at(relpath, answer.line0, answer.col0)
               if index is not None and relpath else None)
        if hit is None:
            return "peer", External(dist=answer.dist, evidence="location"), None
        ext = External(dist=answer.dist or hit.unit, evidence="location",
                       module=hit.module or None,
                       qualname=hit.qualname if hit.kind in ("method", "class") else None)
        if hit.kind not in ("method", "class", "module"):
            return "peer", ext, None
        return "peer", ext, replace(index.target(hit), repo=answer.peer_repo)
    symbol = classified_symbol(answer, cctx)
    module, qualname = symbol if symbol else (None, None)
    return answer.kind, External(dist=None if answer.kind == "builtin" else answer.dist,
                                 evidence=_EVIDENCE[answer.kind], module=module,
                                 qualname=qualname or None), None


def _no_rule(site: dict) -> SiteRecord:
    """A rule-only site kind that no rule resolved: never pyright's raw answer (master C1)."""
    return SiteRecord(site=dict(site), status="unresolved", via="none", reason="no-rule")


def _identity(record: SiteRecord) -> Target | str | None:
    """What a decorator site names, for H4: an in-repo target, an external fq name, or unknown."""
    if (record.status == "resolved" and record.target is not None and not record.candidates
            and record.target.repo is None):
        return record.target
    if record.status in ("external", "builtin") and record.external and record.external.module:
        qual = record.external.qualname
        return f"{record.external.module}.{qual}" if qual else record.external.module
    return None


def _class_ref(record: SiteRecord | None) -> ClassRef:
    """A base or metaclass for the class model, built as 06 builds refs: in-repo
    ClassRef(True, qualname, relpath); external "module.qualname" with its dist;
    anything not certain ClassRef(False, "")."""
    if (record is not None and record.status == "resolved" and record.target is not None
            and record.target.kind == "class" and record.target.repo is None):
        t = record.target
        return ClassRef(in_repo=True, qualname=t.qualname, relpath=t.relpath)
    if (record is not None and record.status in ("external", "builtin")
            and record.external is not None and record.external.module):
        qual = record.external.qualname
        name = f"{record.external.module}.{qual}" if qual else record.external.module
        return ClassRef(in_repo=False, qualname=name, dist=record.external.dist)
    return ClassRef(in_repo=False, qualname="")


def _needs_rules(site: dict, answers: list[Classified], hits: list[DeclHit | None]) -> bool:
    """Spec §5.2 step 5: a class, variable, parameter or empty target, a builtin, or a rule-only site kind.

    A module hit is a variable outside `import` sites (06).
    """
    if site["kind"] in RULE_SITE_KINDS:
        return True
    if site["kind"] in ("import", "base"):
        return False
    if not answers:
        return True
    for answer, hit in zip(answers, hits):
        if answer.kind == "builtin":
            return True
        if answer.kind == "in-repo" and (hit is None or hit.kind in ("class", "value", "module")):
            return True
    return False


def _abstract_target(record: SiteRecord, decls: DeclIndex) -> bool:
    t = record.target
    if record.status != "resolved" or t is None or t.repo is not None or t.kind != "method":
        return False
    member = decls.member(t.relpath, t.qualname)
    return bool(member and member.get("is_abstract"))


def _points_into(record: SiteRecord, changed: set[tuple[str | None, str]]) -> bool:
    """True when the record's target, static target or a candidate lies in a changed (repo, relpath)."""
    found = [record.target, record.static_target, *record.candidates]
    return any(t is not None and (t.repo, t.relpath) in changed for t in found)


def _metaclass_site(cls: dict, record: dict) -> dict:
    """A C2-shaped `base` site for a class's `metaclass=` keyword, so the gates can check it.

    02 records the keyword at its last name and gives it no site. The block is
    unknown (G3 then checks every binding of the name), and a syntax error
    anywhere in the class makes it an error region (G9), as 02 flags the
    sites of a broken header.
    """
    meta = cls["metaclass"]
    name = meta["text"].split("(")[0].split("[")[0].rsplit(".", 1)[-1].strip()
    errors = record.get("syntax_errors") or []
    return {"kind": "base", "name": name, "line": meta["line"], "col": meta["col"],
            "end_col": meta["col"] + _utf16_len(name), "dotted": meta["text"],
            "receiver": None, "receiver_pos": None, "receiver_shape": None, "operator": None,
            "operands": [], "args_literal": [], "key_literal": None, "access": "load",
            "block_id": None, "callee_shape": None, "result_called": False,
            "class_body": None,
            "error_region": any(cls.get("start_line", 1) <= line <= cls.get("end_line", meta["line"])
                                for line in errors)}


def _stats(records: list[dict], elapsed: float) -> dict:
    by_reason = Counter(r["reason"] for r in records if r["reason"])
    external = Counter((r["external"] or {}).get("dist") or "unattributed"
                       for r in records if r["status"] == "external")
    return {
        "by_status": dict(sorted(Counter(r["status"] for r in records).items())),
        "by_via": dict(sorted(Counter(r["via"] for r in records).items())),
        "by_reason": dict(sorted(by_reason.items())),
        "external_by_distribution": dict(sorted(external.items())),
        "sites_total": len(records),
        "elapsed_seconds": round(elapsed, 3),
        "timeouts": by_reason.get("timeout", 0),
    }


def _sites(record: dict) -> Iterator[tuple[dict, dict]]:
    for cls in record.get("classes", []):
        for member in cls.get("members", []):
            for site in member.get("sites", []):
                yield member, site


def _heaviest_first(groups: list[SessionGroup], entities: dict[str, dict]) -> list[SessionGroup]:
    def weight(group: SessionGroup) -> tuple[int, int, str]:
        sites = sum(1 for rel in group.files for _ in _sites(entities.get(rel) or {}))
        return (-sites, -len(group.files), group.group_id)
    return sorted(groups, key=weight)


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _match_span(span: dict, positions: list[tuple[int, int]]) -> int | None:
    """Index of the site position that belongs to a bases[]/decorators[] entry, or None.

    02 anchors both at the same last name, so only an exact (line, col) match
    counts. A call base (`make_base()`) has a call site instead of a base
    site, so it matches nothing and stays unknown.
    """
    for i, (line, col) in enumerate(positions):
        if (line, col) == (span["line"], span["col"]):
            return i
    return None


def _read(path: str) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _disk_hash(path: str) -> str | None:
    """pipeline.source_hash of a file (SHA-256 of its raw bytes, spec §2.6), None when it is gone."""
    from .pipeline import source_hash

    try:
        return source_hash(path)
    except OSError:
        return None


# ---------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------


def run_resolution(entities: dict[str, dict], disc: Discovery, layout: Layout,
                   peers: list[Peer], out_dir: str, cfg: ResolutionConfig, *,
                   session_factory: Callable[[SessionGroup], Any] | None = None) -> dict:
    """Resolve every site of this repo's entities; write out_dir/resolutions.json and return the artifact.

    Raises StaleEntitiesError, before any session starts, when an entity's
    sha256 differs from pipeline.source_hash of its file (spec §2.6 rule 4).
    """
    stale = _stale_files(entities, disc.repo_root)
    if stale:
        raise StaleEntitiesError(stale)
    factory = session_factory or (lambda group: PyrightSession(
        group, command=cfg.command, index_timeout=cfg.index_timeout,
        request_timeout=cfg.request_timeout))
    started = time.perf_counter()
    shared = _Shared.build(entities, disc, layout, peers)
    runners = [_GroupRunner(group, shared, factory)
               for group in _heaviest_first(layout.groups, entities)]
    ungrouped = sorted(set(entities) - {rel for r in runners for rel in r.files})
    if ungrouped:
        shared.warn(f"{len(ungrouped)} file(s) belong to no session group; their sites stay "
                    f"unresolved: {', '.join(ungrouped[:5])}")
    asyncio.run(_run_waves(runners, shared, cfg.max_sessions))
    _mark_stale(shared)
    if shared.version not in (None, PINNED_PYRIGHT):
        shared.warn(f"pyright {shared.version} answered, but codedoc_python is verified "
                    f"with {PINNED_PYRIGHT} only")
    artifact = _artifact(shared, runners, time.perf_counter() - started)
    write_resolutions(artifact, os.path.join(out_dir, "resolutions.json"))
    return artifact


@dataclass
class _Shared:
    entities: dict[str, dict]
    disc: Discovery
    layout: Layout
    decls: DeclIndex
    bindings: BindingIndex
    table: ImportTable
    peer_entities: dict[tuple[str, str], dict]
    peer_decls: dict[str, DeclIndex]
    peer_roots: dict[str, tuple[str, str]]
    peer_repo_roots: dict[str, str]
    import_roots: dict[str, tuple[str, ...]]
    unit_dirs: dict[str, str]
    typeshed: str
    model: ClassModel | None = None
    decorators_ready: bool = False
    version: str | None = None
    records: dict[tuple, list[SiteRecord]] = field(default_factory=dict)
    decorators: dict[str, list[tuple[int, int, Target | str | None]]] = field(default_factory=dict)
    metaclasses: dict[tuple[str, str], ClassRef | None] = field(default_factory=dict)
    stale: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)
    stdlib_by_version: dict[str, frozenset[str]] = field(default_factory=dict)
    dists_by_env: dict[Env, list] = field(default_factory=dict)

    @classmethod
    def build(cls, entities: dict[str, dict], disc: Discovery, layout: Layout,
              peers: list[Peer]) -> "_Shared":
        typeshed = py_envs.typeshed_dir()
        stdlib = py_envs.stdlib_modules(disc.python_version, typeshed)
        decls = DeclIndex.from_entities(entities, disc.repo_root)
        peer_entities = _peer_entities(peers)
        import_roots = {u.key: tuple(os.path.realpath(os.path.join(disc.repo_root, r))
                                     for r in u.import_roots) for u in disc.units}
        peer_roots = {os.path.realpath(os.path.join(p.root, r)): (p.name, u.key)
                      for p in peers for u in p.units for r in u.import_roots}
        by_repo: dict[str, dict[str, dict]] = {}
        for (repo, rel), record in peer_entities.items():
            by_repo.setdefault(repo, {})[rel] = record
        table = ImportTable(disc, entities, decls, stdlib=stdlib,
                            stub_dists=py_envs.stub_distributions(typeshed),
                            visible_roots=_visible_roots(disc, peers, import_roots),
                            duplicates=layout.duplicates)
        return cls(entities=entities, disc=disc, layout=layout, decls=decls,
                   bindings=BindingIndex(entities, decls, peer_entities), table=table,
                   peer_entities=peer_entities,
                   peer_decls={p.name: DeclIndex.from_entities(by_repo.get(p.name, {}),
                                                               os.path.realpath(p.root))
                               for p in peers},
                   peer_roots=peer_roots,
                   peer_repo_roots={p.name: os.path.realpath(p.root) for p in peers},
                   import_roots=import_roots,
                   unit_dirs={u.key: os.path.realpath(os.path.join(disc.repo_root, u.root))
                              for u in disc.units},
                   typeshed=typeshed, stdlib_by_version={disc.python_version: stdlib})

    def stdlib(self, version: str) -> frozenset[str]:
        """Top-level stdlib module names for one target version (G4), read once per version."""
        if version not in self.stdlib_by_version:
            self.stdlib_by_version[version] = py_envs.stdlib_modules(version, self.typeshed)
        return self.stdlib_by_version[version]

    def dists(self, env: Env) -> list:
        """Installed distributions of one env (classification rows 4-5), read once per env."""
        if env not in self.dists_by_env:
            self.dists_by_env[env] = py_envs.read_dists(env)
        return self.dists_by_env[env]

    def warn(self, message: str) -> None:
        self.warnings.append(message)
        print(f"[Phase 1.6] WARNING: {message}", flush=True)

    def store(self, relpath: str, site: dict, records: list[SiteRecord]) -> None:
        self.records[_key(relpath, site)] = records

    def base_record(self, relpath: str, base: dict) -> SiteRecord | None:
        found = [(key[1], key[2], records[0]) for key, records in self.records.items()
                 if key[0] == relpath and key[3] == "base"]
        i = _match_span(base, [(line, col) for line, col, _ in found])
        return None if i is None else found[i][2]

    def decorator_identity(self, relpath: str, dec: dict) -> Target | str | None:
        found = self.decorators.get(relpath, [])
        i = _match_span(dec, [(line, col) for line, col, _ in found])
        return None if i is None else found[i][2]

    def decorated_ok(self, target: Target) -> bool:
        """G6 input: True when the target function runs its body when called (H4).

        Until wave 1 has recorded every decorator site, a decorated target is unknown.
        """
        if target.kind != "method" or target.repo is not None:
            return True
        member = self.decls.member(target.relpath, target.qualname)
        if member is None:
            return False
        decorators = member.get("decorators") or []
        if not decorators:
            return True
        if not self.decorators_ready:
            return False
        return transparent(decorators, target.relpath, self.decls,
                           lambda dec: self.decorator_identity(target.relpath, dec))


class _GroupRunner:
    def __init__(self, group: SessionGroup, shared: _Shared,
                 factory: Callable[[SessionGroup], Any]) -> None:
        disc = shared.disc
        self.group = group
        self.shared = shared
        self.factory = factory
        self.session: Any = None
        self.failures = 0
        self.timeouts = 0
        self.warned_unknown = False
        self.warned_error = False
        self.mode = "lsp"
        self.deferred = False
        self.done: dict[int, set[str]] = {1: set(), 2: set()}
        self.files = sorted(rel for rel in group.files if rel in shared.entities)
        self.cctx = ClassifyContext(
            repo=disc.repo, repo_root=disc.repo_root, scanned=frozenset(shared.entities),
            typeshed=shared.typeshed, env=group.env, dists=shared.dists(group.env),
            base_stdlib_dirs=py_envs.base_stdlib_dirs(group.env), peer_roots=shared.peer_roots,
            unit_keys=frozenset(u.key for u in disc.units),
            unit_import_roots=shared.import_roots, peer_repo_roots=shared.peer_repo_roots,
            unit_roots=shared.unit_dirs)

    @property
    def status(self) -> str:
        if self.mode == "import-table":
            return "import-table"
        return "restarted" if self.failures else "ok"

    async def run_wave(self, wave: int, solo: bool) -> None:
        for rel in self.files:
            if rel in self.done[wave]:
                continue
            if not _has_work(self.shared.entities[rel], wave):
                self.done[wave].add(rel)
                continue
            if not await self._ready(solo) and self.deferred:
                return
            if self.mode == "import-table":
                self._table_file(rel, wave)
            else:
                try:
                    await self._lsp_file(rel, wave)
                except LspConnectionError as e:
                    await self._crashed(f"{rel}: {e}")
                    self._unanswered(rel, wave)
            self.done[wave].add(rel)

    async def release(self) -> None:
        if self.session is not None:
            await _quiet_stop(self.session)
            self.session = None

    async def _ready(self, solo: bool) -> bool:
        while self.mode == "lsp":
            if self.session is not None:
                if self.session.is_alive:
                    return True
                await self._crashed("pyright exited")
                continue
            session = self.factory(self.group)
            try:
                await session.start()
            except LspTimeout as e:
                await _quiet_stop(session)
                if not solo:
                    self.deferred = True
                    return False
                self._to_import_table(f"not ready on the serial retry: {e}")
            except (LspConnectionError, LspError, OSError) as e:
                await _quiet_stop(session)
                self._fail(f"start: {e}")
            else:
                self.session = session
                self.timeouts = 0
                if self.shared.version is None:
                    self.shared.version = session.version
                return True
        return False

    async def _crashed(self, reason: str) -> None:
        """A session that died or stopped answering: stop what is left of it, then count it."""
        session, self.session = self.session, None
        if session is not None:
            await _quiet_stop(session)
        self._fail(reason)

    def _fail(self, reason: str) -> None:
        self.failures += 1
        self.session = None
        if self.failures >= 2:
            self._to_import_table(reason)
        else:
            self.shared.warn(f"group {self.group.group_id}: pyright failed ({reason}); "
                             "restarting once and continuing from the next file")

    def _to_import_table(self, reason: str) -> None:
        self.mode = "import-table"
        self.session = None
        self.shared.warn(f"group {self.group.group_id} (units {', '.join(self.group.units)}): "
                         f"pyright failed again ({reason}); the remaining sites use "
                         "import-table mode")

    def _guard(self) -> None:
        """Spec §5.1 "Crash": MAX_CONSECUTIVE_TIMEOUTS requests in a row that time out count as one."""
        if self.timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
            self.timeouts = 0
            raise LspConnectionError(f"{MAX_CONSECUTIVE_TIMEOUTS} requests in a row timed out")

    def _gate_ctx(self, record: dict) -> GateContext:
        disc = self.shared.disc
        return GateContext(
            decls=self.shared.decls, bindings=self.shared.bindings, layout=self.shared.layout,
            unit=record.get("unit") or "", stdlib=self.shared.stdlib(self.group.python_version),
            version=self.group.python_version, version_known=disc.python_version_known,
            platform=disc.platform, syntax_errors=list(record.get("syntax_errors") or []),
            decorated_ok=self.shared.decorated_ok)

    async def _lsp_file(self, rel: str, wave: int) -> None:
        shared = self.shared
        record = shared.entities[rel]
        path = os.path.realpath(os.path.join(shared.disc.repo_root, rel))
        raw = _read(path) if _disk_hash(path) == record.get("sha256") else None
        if raw is None:
            shared.stale.add(rel)
            self._unanswered(rel, wave, "stale")
            return
        session = self.session
        await session.open(path, decode_source(raw))
        try:
            if wave == 1:
                for member, site in _sites(record):
                    if site["kind"] == "base":
                        shared.store(rel, site, await self._site(rel, path, record, member, site, 1))
                    elif site["kind"] == "decorator":
                        ident = _identity((await self._site(rel, path, record, member, site, 1))[0])
                        shared.decorators.setdefault(rel, []).append((site["line"], site["col"], ident))
                    else:
                        continue
                    self._guard()
                for cls in record.get("classes", []):
                    if cls.get("metaclass"):
                        shared.metaclasses[(rel, cls["qualname"])] = await self._metaclass(
                            rel, path, record, cls)
                        self._guard()
            else:
                for member, site in _wave2_sites(record):
                    shared.store(rel, site, await self._site(rel, path, record, member, site, 2))
                    self._guard()
        finally:
            if session.is_alive:
                try:
                    await session.close(path)
                except LspConnectionError:
                    pass

    async def _answers(self, path: str, line: int,
                       col: int) -> tuple[list[Classified], list[DeclHit | None], int]:
        """Classified answers, their declaration hits, and the raw location count (H5)."""
        raw = await self.session.definition(path, line - 1, col)
        locs = normalize_locations(raw, self.shared.decls, self.cctx)
        answers = [classify(loc, self.cctx) for loc in locs]
        self._warn_unknown(answers)
        hits = [self.shared.decls.at(a.relpath, a.line0, a.col0)
                if a.kind == "in-repo" and a.relpath else None for a in answers]
        return answers, hits, len(set(raw))

    def _warn_unknown(self, answers: list[Classified]) -> None:
        """Spec §5.3 row 10: one warning per group, at its first location of kind `unknown`."""
        unknown = [a.path for a in answers if a.kind == "unknown"]
        if unknown and not self.warned_unknown:
            self.warned_unknown = True
            self.shared.warn(f"group {self.group.group_id}: pyright answered {unknown[0]}, which "
                             "is outside the repo, its environment, typeshed and every peer; the "
                             "environment looks wrong. Such sites stay unresolved "
                             "(unknown-location); later ones in this group are not repeated")

    async def _site(self, rel: str, path: str, record: dict, member: dict, site: dict,
                    wave: int) -> list[SiteRecord]:
        """The final record(s) of one site; a `with` or `augmented` site can give two.

        Any exception other than a dead session (a bug in a lower layer) makes
        this site unresolved (no-answer) and the run goes on.
        """
        sj = record_site(record, member, site)
        try:
            out = await self._decide(rel, path, record, member, site, sj, wave)
        except LspConnectionError:
            raise
        except Exception as e:
            self._site_failed(e, rel, site)
            out = [SiteRecord(site=dict(sj), status="unresolved", via="none", reason="no-answer")]
        for result in out:
            result.site = dict(sj)
        return out

    async def _decide(self, rel: str, path: str, record: dict, member: dict, site: dict,
                      sj: dict, wave: int) -> list[SiteRecord]:
        """pyright's answer, then rules, upgrade, union check and gates; a timeout or an
        error reply anywhere in the site gives timeout or no-answer (spec §5.1)."""
        gctx = self._gate_ctx(record)
        try:
            answers, hits, count = await self._answers(path, site["line"], site["col"])
            if wave == 1:
                results = [self._plain(rel, member, site, sj, answers, hits)]
            else:
                results = await self._ruled(rel, path, record, member, site, sj, answers, hits,
                                            count)
            out = []
            for result in results:
                result.site = dict(sj)
                out.append(apply_gates(result, site, rel, gctx))
        except LspTimeout:
            self.timeouts += 1
            return [SiteRecord(site=dict(sj), status="unresolved", via="none", reason="timeout")]
        except LspError:
            out = [apply_gates(SiteRecord(site=dict(sj), status="unresolved", via="none",
                                          reason="no-answer"), site, rel, gctx)]
        self.timeouts = 0
        return out

    def _site_failed(self, error: Exception, rel: str, site: dict) -> None:
        """A bug in a lower layer stays visible: one warning per group, naming the first failing site."""
        if not self.warned_error:
            self.warned_error = True
            self.shared.warn(f"group {self.group.group_id}: {type(error).__name__}: {error} at "
                             f"{rel}:{site['line']}:{site['col']}; such sites stay unresolved "
                             "(no-answer); later ones in this group are not repeated")

    def _plain(self, rel: str, member: dict, site: dict, sj: dict, answers: list[Classified],
               hits: list[DeclHit | None]) -> SiteRecord:
        """pyright's answer without a rule: its safe-form record, or the import table's label when empty."""
        if answers:
            return _lsp_record(dict(sj), answers, hits, self.shared, self.cctx)
        return self.shared.table.label_empty(rel, member, site)

    async def _ruled(self, rel: str, path: str, record: dict, member: dict, site: dict, sj: dict,
                     answers: list[Classified], hits: list[DeclHit | None],
                     count: int) -> list[SiteRecord]:
        """Wave 2: the rules (§5.2 step 5), the upgrade (U1) and the receiver union check (A1).

        A `with` site or an `augmented` subscript/attribute can give several
        records (07's apply_with); a rule-only kind never falls back to the answer.
        The rules get the group's stdlib names and the import table's module
        lookup over the importing unit's visible roots (R11), and pyright's raw
        location count at the site (H5), so they need not ask again.
        """
        shared = self.shared
        rctx = RuleContext(session=self.session, decls=shared.decls, model=shared.model,
                           bindings=shared.bindings, classify_ctx=self.cctx, relpath=rel,
                           path=path, file_record=record, member=member,
                           stdlib=shared.stdlib(self.group.python_version),
                           definition_count=count, module_file=shared.table.module_file)
        if site["kind"] == "with" or site.get("access") == "augmented":
            results = await apply_with(rctx, site) or [_no_rule(sj)]
        elif _needs_rules(site, answers, hits):
            rule = await apply_rules(rctx, site, answers, hits)
            if rule is not None:
                results = [rule]
            elif site["kind"] in RULE_SITE_KINDS:
                results = [_no_rule(sj)]
            else:
                results = [self._plain(rel, member, site, sj, answers, hits)]
        else:
            results = [self._plain(rel, member, site, sj, answers, hits)]
        out = []
        for result in results:
            result.site = dict(sj)
            if _abstract_target(result, shared.decls):
                result = await apply_upgrade(rctx, site, result)
                result.site = dict(sj)
            result = await receiver_union_check(rctx, site, result)
            result.site = dict(sj)
            out.append(result)
        return out

    async def _metaclass(self, rel: str, path: str, record: dict, cls: dict) -> ClassRef:
        """ClassRef of a `metaclass=` keyword, resolved and gated like a base site."""
        site = _metaclass_site(cls, record)
        member = self.shared.decls.scope_member(rel, site["line"]) or {"qualname": "<module>"}
        return _class_ref((await self._site(rel, path, record, member, site, 1))[0])

    def _table_file(self, rel: str, wave: int) -> None:
        """Import-table mode (§5.9): ImportTable.resolve (it applies H3 itself), then the gates."""
        shared = self.shared
        record = shared.entities[rel]
        gctx = self._gate_ctx(record)
        pairs = ([p for p in _sites(record) if p[1]["kind"] in ("base", "decorator")]
                 if wave == 1 else _wave2_sites(record))
        for member, site in pairs:
            try:
                result = shared.table.resolve(rel, member, site)
                result.site = record_site(record, member, site)
                result = apply_gates(result, site, rel, gctx)
            except Exception as e:
                self._site_failed(e, rel, site)
                result = SiteRecord(site={}, status="unresolved", via="none", reason="no-answer")
            result.site = record_site(record, member, site)
            if wave == 1 and site["kind"] == "decorator":
                shared.decorators.setdefault(rel, []).append(
                    (site["line"], site["col"], _identity(result)))
            else:
                shared.store(rel, site, [result])

    def _unanswered(self, rel: str, wave: int, reason: str = "no-answer") -> None:
        record = self.shared.entities[rel]
        pairs = ([p for p in _sites(record) if p[1]["kind"] == "base"]
                 if wave == 1 else _wave2_sites(record))
        for member, site in pairs:
            if _key(rel, site) not in self.shared.records:
                self.shared.store(rel, site, [SiteRecord(
                    site=record_site(record, member, site), status="unresolved", via="none",
                    reason=reason)])


async def _run_waves(runners: list[_GroupRunner], shared: _Shared, max_sessions: int) -> None:
    limit = max(1, max_sessions)
    keep = len(runners) <= limit
    try:
        for wave in (1, 2):
            sem = asyncio.Semaphore(limit)

            async def one(runner: _GroupRunner) -> None:
                async with sem:
                    await runner.run_wave(wave, solo=False)
                    if not keep and not runner.deferred:
                        await runner.release()

            await asyncio.gather(*(one(r) for r in runners))
            for runner in runners:
                if runner.deferred:
                    runner.deferred = False
                    await runner.run_wave(wave, solo=True)
                    if not keep:
                        await runner.release()
            if wave == 1:
                shared.model = _build_model(shared)
                shared.decorators_ready = True
    finally:
        for runner in runners:
            await runner.release()


def _mark_stale(shared: _Shared) -> None:
    """Spec §2.6 rule 4 after the waves: re-hash every file (peers too). A record in a file
    that changed during the run, or pointing into one, becomes unresolved with reason "stale"."""
    changed: set[tuple[str | None, str]] = {(None, rel) for rel in shared.stale}
    changed |= {(None, rel) for rel in _stale_files(shared.entities, shared.disc.repo_root)}
    for (repo, rel), record in sorted(shared.peer_entities.items()):
        if _disk_hash(os.path.join(shared.peer_repo_roots[repo], rel)) != record.get("sha256"):
            changed.add((repo, rel))
    if not changed:
        return
    shared.stale |= {rel for repo, rel in changed if repo is None}
    names = sorted(f"{repo}:{rel}" if repo else rel for repo, rel in changed)
    shared.warn(f"{len(names)} file(s) changed during Phase 1.6; their records and the records "
                f"pointing into them are unresolved (stale): {', '.join(names[:5])}"
                + (" ..." if len(names) > 5 else ""))
    for key, records in shared.records.items():
        for i, record in enumerate(records):
            if (None, key[0]) in changed or _points_into(record, changed):
                records[i] = SiteRecord(site=record.site, status="unresolved", via="none",
                                        reason="stale")


def _build_model(shared: _Shared) -> ClassModel:
    """Class model over the whole repo from wave 1: resolved bases, metaclasses, class decorators.

    Every class with a `metaclass=` keyword gets an entry; one wave 1 could not
    resolve (a crash, import-table mode, a stale file) is ClassRef(False, ""),
    never a missing key that could read as "no metaclass".
    """
    bases: dict[tuple[str, str], list[ClassRef]] = {}
    metaclasses: dict[tuple[str, str], ClassRef | None] = {}
    decorators: dict[tuple[str, str], list[Target | str | None]] = {}
    for rel, record in shared.entities.items():
        for cls in record.get("classes", []):
            if cls.get("kind") == "module":
                continue
            key = (rel, cls["qualname"])
            bases[key] = [_class_ref(shared.base_record(rel, base))
                          for base in cls.get("bases") or []]
            if cls.get("metaclass"):
                metaclasses[key] = shared.metaclasses.get(key) or ClassRef(in_repo=False, qualname="")
            decorators[key] = [shared.decorator_identity(rel, dec)
                               for dec in cls.get("class_decorators") or []]
    return ClassModel(shared.decls, bases, metaclasses, decorators)


def _artifact(shared: _Shared, runners: list[_GroupRunner], elapsed: float) -> dict:
    disc = shared.disc
    files: dict[str, dict] = {}
    for rel in sorted(shared.entities):
        record = shared.entities[rel]
        buckets: dict[str, list[SiteRecord]] = {"calls": [], "imports": [], "bases": []}
        for member, site in _sites(record):
            results = shared.records.get(_key(rel, site)) or [SiteRecord(
                site=record_site(record, member, site), status="unresolved", via="none",
                reason="stale" if rel in shared.stale else "no-answer")]
            buckets[_bucket(site["kind"])].extend(results)
        files[rel] = {"sha256": record.get("sha256")}
        for name, items in buckets.items():
            items.sort(key=lambda r: (r.site["line"], r.site["col"], r.site["kind"]))
            files[rel][name] = [r.to_json() for r in items]
    with_files = [r for r in runners if r.files]
    if with_files and all(r.mode == "import-table" for r in with_files):
        mode = "import-table"
    elif any(r.group.env.kind != "empty" for r in runners):
        mode = "env"
    else:
        mode = "no-env"
    flat = [r for f in files.values() for name in ("calls", "imports", "bases") for r in f[name]]
    return {
        "version": RESOLUTIONS_VERSION,
        "engine": {"name": "pyright", "version": shared.version,
                   "config_hash": _config_hash(shared.layout),
                   "entities_version": ENTITIES_VERSION, "mode": mode,
                   "python_version": {"value": disc.python_version,
                                      "known": disc.python_version_known},
                   "platform": disc.platform},
        "repo": disc.repo,
        "units": {key: {"group": r.group.group_id, "status": r.status}
                  for r in runners for key in r.group.units},
        "files": files,
        "stats": _stats(flat, elapsed),
    }


def _config_hash(layout: Layout) -> str:
    digest = hashlib.sha256()
    for group in sorted(layout.groups, key=lambda g: g.group_id):
        digest.update(group.group_id.encode() + b"\0")
        digest.update((_read(os.path.join(group.config_dir, "pyrightconfig.json")) or b"") + b"\0")
    return "sha256:" + digest.hexdigest()


def _has_work(record: dict, wave: int) -> bool:
    """Wave 1 needs base or decorator sites or a metaclass; wave 2 needs any other site."""
    kinds = {site["kind"] for _, site in _sites(record)}
    if wave == 1:
        return bool(kinds & {"base", "decorator"}) or any(
            cls.get("metaclass") for cls in record.get("classes", []))
    return bool(kinds - {"base"})


def _wave2_sites(record: dict) -> list[tuple[dict, dict]]:
    pairs = list(_sites(record))
    return ([p for p in pairs if p[1]["kind"] == "import"]
            + [p for p in pairs if p[1]["kind"] not in ("import", "base")])


def _bucket(kind: str) -> str:
    return {"import": "imports", "base": "bases"}.get(kind, "calls")


def _key(relpath: str, site: dict) -> tuple:
    return (relpath, site["line"], site["col"], site["kind"])


def _stale_files(entities: dict[str, dict], repo_root: str) -> list[str]:
    """Relpaths whose entity sha256 differs from pipeline.source_hash of the file, or whose file is gone."""
    return [rel for rel, record in sorted(entities.items())
            if _disk_hash(os.path.join(repo_root, rel)) != record.get("sha256")]


def _visible_roots(disc: Discovery, peers: list[Peer],
                   import_roots: dict[str, tuple[str, ...]]) -> dict[str, list[str]]:
    """unit key -> absolute roots in spec §3.3 order: own, in-repo dependencies, visible peers."""
    closure = dependency_closure(disc.units)
    peer_units = {(p.name, u.key): (p, u) for p in peers for u in p.units}
    seen_peers = visible_peers(disc, peers)
    out: dict[str, list[str]] = {}
    for unit in disc.units:
        roots = list(import_roots[unit.key])
        for dep in closure.get(unit.key, ()):
            roots += [r for r in import_roots.get(dep, ()) if r not in roots]
        for repo, key in seen_peers.get(unit.key, []):
            if (repo, key) in peer_units:
                peer, peer_unit = peer_units[(repo, key)]
                roots += [os.path.realpath(os.path.join(peer.root, r))
                          for r in peer_unit.import_roots]
        out[unit.key] = roots
    return out


def _peer_entities(peers: list[Peer]) -> dict[tuple[str, str], dict]:
    """Every peer file parsed eagerly with empty site filters (spec §7.2 rule 6).

    Files come from pipeline.scan_source_files (Phase 1's skip, symlink,
    non-UTF-8 and unreadable-file rules). Each record's sha256 is
    source_hash's value, taken before the read, so a file that changes in
    between is caught after the waves.
    """
    from .pipeline import scan_source_files

    empty = SiteFilters(dunders=frozenset(), properties=frozenset())
    out: dict[tuple[str, str], dict] = {}
    for peer in peers:
        root = os.path.realpath(peer.root)
        files = scan_source_files(peer.root)
        units = {u.key: u for u in peer.units}
        unit_of = assign_files(list(peer.units), files)
        for rel in files:
            unit = units.get(unit_of.get(rel, ""))
            digest = _disk_hash(os.path.join(root, rel))
            raw = _read(os.path.join(root, rel))
            if unit is None or digest is None or raw is None:
                continue
            record = parse_entities(rel, decode_source(raw), module=module_name(rel, unit),
                                    unit=unit.key, origin=origin_of(rel, unit), filters=empty)
            record["sha256"] = digest
            out[(peer.name, rel)] = record
    return out


async def _quiet_stop(session: Any) -> None:
    try:
        await session.stop()
    except Exception:
        pass
