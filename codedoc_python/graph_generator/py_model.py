"""Shared types for codedoc_python discovery, resolution, the framework layer, revision
snapshots and the history layer.

Every module takes its data shapes from here so names stay identical across
the pipeline. On-disk JSON shapes are in the spec: units.json §3.8,
entities.json §4.1, resolutions.json §5.10; frameworks.json is
FrameworkFacts.to_json().
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Literal

Status = Literal["resolved", "external", "builtin", "ambiguous", "dynamic", "unresolved"]
STATUSES: tuple[str, ...] = (
    "resolved", "external", "builtin", "ambiguous", "dynamic", "unresolved")
SITE_KINDS: tuple[str, ...] = (
    "call", "decorator", "base", "import", "operator", "subscript", "with",
    "attribute_get", "attribute_set")
POSSIBLY_REASONS: tuple[str, ...] = (
    "ambiguous", "union", "mixed", "conditional-binding", "stdlib-shadow",
    "duplicate-package", "decorated", "dispatch", "override", "cls-dispatch",
    "name-heuristic")
UNRESOLVED_REASONS: tuple[str, ...] = (
    "timeout", "unscanned", "unknown-location", "no-declaration", "syntax-error",
    "stub-only", "shadowed", "no-answer", "stale", "no-rule")
RULES: tuple[str, ...] = (
    "init", "cls", "call_object", "partial", "alias", "dunder", "with",
    "property", "dispatch_literal", "getattr_literal", "import_literal")
FIXED_VIA: tuple[str, ...] = ("lsp", "iface-impl", "import-table", "none")

ENTITIES_VERSION = 1
RESOLUTIONS_VERSION = 1
UNITS_VERSION = 1
ID_SCHEME = 1

_SEP = re.compile(r"[-_.]+")


def normalize_dist(name: str) -> str:
    """PEP 503 normalized distribution name: runs of -_. become '-', lower case."""
    return _SEP.sub("-", name).lower()


def fq(module: str, qualname: str) -> str:
    """Dotted full name 'module.qualname'; the module alone when qualname is empty."""
    return f"{module}.{qualname}" if qualname else module


def via_rule(rule: str) -> str:
    """Provenance string for a convention rule, e.g. via_rule('init') == 'convention:init'."""
    if rule not in RULES:
        raise ValueError(f"unknown rule {rule!r}")
    return f"convention:{rule}"


@dataclass(frozen=True)
class Unit:
    key: str                                   # PEP 503 normalized name
    display_name: str
    root: str                                  # repo-relative POSIX dir; "" = repo root
    managers: tuple[str, ...]                  # first = primary: uv|poetry|pdm|hatch|pipenv|conda|pixi|setuptools|pip|none
    import_roots: tuple[str, ...]              # repo-relative POSIX dirs, deepest first
    in_repo_deps: tuple[str, ...] = ()         # direct in-repo dependencies (unit keys)
    declared_deps: tuple[str, ...] = ()        # normalized third-party names
    requires_python: str | None = None
    entry_points: tuple[tuple[str, str], ...] = ()   # (script name, "module:qualname")
    lock_file: str | None = None               # repo-relative primary lockfile
    is_repo_unit: bool = False                 # fallback unit for files under no root


@dataclass(frozen=True)
class Env:
    prefix: str                                # absolute env directory
    kind: str                                  # venv|conda|pixi|pep582|empty|provisioned
    source: str                                # override|manifest|pdm-python|unit-venv|pixi|uv-workspace|poetry-central|pipenv|hatch|conda|child-pyvenv|empty|provisioned
    python_version: str | None                 # "3.12"
    site_packages: tuple[str, ...] = ()        # absolute realpaths
    extra_paths: tuple[str, ...] = ()          # absolute: PEP 582 lib dir, editable source dirs
    confidence: str = "high"                   # high|low


@dataclass(frozen=True)
class Dist:
    name: str                                  # METADATA Name as written
    key: str                                   # normalized
    files: frozenset[str]                      # absolute realpaths from RECORD
    direct_url: dict | None = None             # parsed direct_url.json
    editable_roots: tuple[str, ...] = ()       # absolute realpaths (.pth lines, MAPPING, map_module)


@dataclass
class Discovery:
    repo: str
    repo_root: str                             # absolute
    units: list[Unit]
    unit_of_file: dict[str, str]               # repo-relative file -> unit key
    envs: dict[str, Env]                       # unit key -> Env (empty env filled in)
    python_version: str                        # target version, e.g. "3.12"
    python_version_known: bool
    platform: str                              # Linux|Windows|Darwin
    warnings: list[str] = field(default_factory=list)

    def unit(self, key: str) -> Unit:
        for u in self.units:
            if u.key == key:
                return u
        raise KeyError(key)


@dataclass(frozen=True)
class Peer:
    name: str                                  # repo name used at ingest
    root: str                                  # absolute
    units: tuple[Unit, ...]


@dataclass(frozen=True)
class ExecEnv:
    root: str                                  # absolute: import root, loose-file dir, or view dir
    extra_paths: tuple[str, ...]               # absolute, in search order
    owner: str                                 # "<repo>:<unit key>"


@dataclass
class SessionGroup:
    group_id: str                              # "g1", "g2", ...
    env: Env
    python_version: str
    units: list[str]                           # this repo's unit keys served here
    exec_envs: list[ExecEnv]
    config_dir: str                            # absolute; the workspace root
    files: list[str]                           # repo-relative files opened in this group


@dataclass
class Layout:
    groups: list[SessionGroup]
    providers: dict[str, dict[str, list[str]]]     # unit key -> module path -> provider ids
    duplicates: dict[str, dict[str, list[str]]]    # same shape, only paths with >= 2 providers
    hidden_peer_entries: list[dict] = field(default_factory=list)   # {"unit","peer","module","why"}
    views: list[dict] = field(default_factory=list)                 # {"unit","provider","dir","root"}


@dataclass(frozen=True)
class Target:
    unit: str
    module: str
    qualname: str                              # "" for a module target
    relpath: str                               # repo-relative (peer repo-relative when repo is set)
    line: int                                  # 1-based def/class line
    kind: str = "method"                       # method|class|module
    repo: str | None = None                    # set only for peer targets


@dataclass(frozen=True)
class External:
    dist: str | None                           # normalized distribution, "stdlib", or None
    evidence: str                              # location|stub|installed|name|declared-dependency|unattributed
    module: str | None = None
    qualname: str | None = None


@dataclass
class SiteRecord:
    site: dict[str, Any]                       # {"caller","kind","name","line","col"}; caller = fq(file module, caller member qualname), or the bare qualname when the module is None
    status: Status
    via: str                                   # FIXED_VIA member or via_rule(...)
    target: Target | None = None
    static_target: Target | None = None
    external: External | None = None
    candidates: list[Target] = field(default_factory=list)
    syntactic_target: str | None = None
    reason: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "site": dict(self.site),
            "status": self.status,
            "via": self.via,
            "target": asdict(self.target) if self.target else None,
            "static_target": asdict(self.static_target) if self.static_target else None,
            "external": asdict(self.external) if self.external else None,
            "candidates": [asdict(c) for c in self.candidates],
            "syntactic_target": self.syntactic_target,
            "reason": self.reason,
        }

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "SiteRecord":
        def _t(x: dict | None) -> Target | None:
            return Target(**x) if x else None
        return cls(
            site=dict(d["site"]), status=d["status"], via=d["via"],
            target=_t(d.get("target")), static_target=_t(d.get("static_target")),
            external=External(**d["external"]) if d.get("external") else None,
            candidates=[Target(**c) for c in d.get("candidates", [])],
            syntactic_target=d.get("syntactic_target"), reason=d.get("reason"))


# ===================================================================
# Framework layer (Phase 1.7): literal facts about LangGraph, FastAPI,
# Cloud Tasks and external resources, read by py_frameworks.
# ===================================================================

FRAMEWORKS_VERSION = 1

# (repo-relative path, qualname) of a Methods or Classes node
Ref = tuple[str, str]

LG_NODE_KINDS: tuple[str, ...] = ("function", "subgraph", "start", "end")
LG_EDGE_KINDS: tuple[str, ...] = ("static", "conditional")
LG_NODE_ROLES: tuple[str, ...] = ("action", "router")
HTTP_METHODS: tuple[str, ...] = (
    "GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "TRACE", "WEBSOCKET")
RESOURCE_KINDS: tuple[str, ...] = (
    "firestore_collection", "firestore_collection_group", "langfuse_prompt",
    "search_serving_config", "search_engine", "search_data_store", "tasks_queue", "env_var")
RESOURCE_APIS: tuple[str, ...] = (
    "collection", "document", "collection_group", "get_prompt", "create_prompt", "literal",
    "serving_config_path", "data_store_path", "queue_path", "environ", "environ.get", "getenv")
FRAMEWORK_NOT_LINKED: tuple[str, ...] = (
    "dynamic_node", "dynamic_action", "dynamic_router", "unknown_node", "unresolved_schema",
    "external_schema_base", "unknown_state_key", "ambiguous_subgraph_path",
    "dynamic_route_path", "dynamic_handler", "dynamic_task_url", "unmatched_task_target",
    "ambiguous_task_target", "dynamic_resource", "extraction_error")


@dataclass
class LgGraphFact:
    key: str                                   # "<relpath>|<holder>|<var>"
    relpath: str
    holder: str                                # qualname of the member that builds it
    name: str                                  # compile(name=...), else holder; module: variable
    state_schema: str                          # the schema argument as written
    schema: Ref | None
    line: int


@dataclass
class LgNodeFact:
    graph: str                                 # graph key
    name: str
    kind: str                                  # LG_NODE_KINDS
    line: int
    action: Ref | None = None
    invokes: str | None = None                 # key of the graph this node runs
    path: str = ""                             # "brain/retrieve" form


@dataclass
class LgEdgeFact:
    graph: str
    source: str                                # node names
    target: str
    kind: str                                  # LG_EDGE_KINDS
    branch: str                                # "" for static edges
    line: int
    router: Ref | None = None


@dataclass
class StateKeyFact:
    schema: Ref
    name: str
    type: str                                  # the annotation as written
    reducer: str                               # second argument of Annotated[...], else ""


@dataclass
class StateAccessFact:
    graph: str
    node: str
    key: str
    access: str                                # read|write
    line: int


@dataclass
class RouteFact:
    key: str                                   # "<relpath>|<scope>.<var>:<METHOD> <path>"
    relpath: str
    app: str                                   # "<scope>.<var>"
    method: str                                # HTTP_METHODS
    path: str
    line: int
    handler: Ref | None


@dataclass
class TaskSiteFact:
    relpath: str
    caller: str                                # qualname
    line: int
    http_method: str
    url_path: str
    queue: str
    route: str | None                          # route key


@dataclass
class ResourceFact:
    kind: str                                  # RESOURCE_KINDS
    name: str
    relpath: str
    caller: str                                # qualname
    api: str                                   # RESOURCE_APIS
    line: int


_FACT_LISTS: dict[str, type] = {
    "graphs": LgGraphFact, "nodes": LgNodeFact, "edges": LgEdgeFact,
    "state_keys": StateKeyFact, "state_access": StateAccessFact, "routes": RouteFact,
    "task_sites": TaskSiteFact, "resources": ResourceFact}


@dataclass
class FrameworkFacts:
    graphs: list[LgGraphFact] = field(default_factory=list)
    nodes: list[LgNodeFact] = field(default_factory=list)
    edges: list[LgEdgeFact] = field(default_factory=list)
    state_keys: list[StateKeyFact] = field(default_factory=list)
    state_access: list[StateAccessFact] = field(default_factory=list)
    routes: list[RouteFact] = field(default_factory=list)
    task_sites: list[TaskSiteFact] = field(default_factory=list)
    resources: list[ResourceFact] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FRAMEWORK_NOT_LINKED, 0))
    errors: list[str] = field(default_factory=list)   # "relpath: Type: message"

    def to_json(self) -> dict[str, Any]:
        """The frameworks.json form: a "version" key, and every Ref as a 2-item list."""
        out: dict[str, Any] = {"version": FRAMEWORKS_VERSION}
        for name in _FACT_LISTS:
            rows = []
            for fact in getattr(self, name):
                row = {}
                for f in fields(fact):
                    value = getattr(fact, f.name)
                    row[f.name] = list(value) if isinstance(value, tuple) else value
                rows.append(row)
            out[name] = rows
        out["stats"] = dict(self.stats)
        out["errors"] = list(self.errors)
        return out

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "FrameworkFacts":
        """Inverse of to_json: 2-item lists become Refs again."""
        lists = {}
        for name, kind in _FACT_LISTS.items():
            lists[name] = [kind(**{k: tuple(v) if isinstance(v, list) else v
                                   for k, v in item.items()}) for item in d.get(name, [])]
        stats = dict.fromkeys(FRAMEWORK_NOT_LINKED, 0)
        stats.update(d.get("stats", {}))
        return cls(**lists, stats=stats, errors=list(d.get("errors", [])))


# ===================================================================
# Revision snapshots: one commit of a repository ingested as a repo of
# its own (`--revision SHA` on analyze and generate graph).
# ===================================================================

_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


def snapshot_name(repo: str, sha: str) -> str:
    """Repo name of a revision snapshot: '<repo>@<first 12 hex digits of sha>'.

    sha must be a full 40-character lower-case hex commit SHA; anything else
    (a short or upper-case SHA, a trailing newline) raises ValueError.
    """
    if not isinstance(sha, str) or not _COMMIT_SHA.fullmatch(sha):
        raise ValueError(f"not a full 40-character lower-case commit SHA: {sha!r}")
    return f"{repo}@{sha[:12]}"


# ===================================================================
# History layer (`history`, graph_generator.history): commits on the
# first-parent history, the code they changed, pull requests and issues.
# Incidents and their edges are written by an outside tool, never by the
# pipeline; INCIDENT_STATUSES and INCIDENT_ROLES are their values.
# ===================================================================

CHANGE_KINDS: tuple[str, ...] = ("added", "modified", "deleted")
PR_SOURCES: tuple[str, ...] = ("git", "github")
PR_STATES: tuple[str, ...] = ("open", "closed", "merged")
INCIDENT_STATUSES: tuple[str, ...] = ("open", "resolved")     # Incidents.status
INCIDENT_ROLES: tuple[str, ...] = ("cause", "symptom")        # IncidentInvolves.role


@dataclass(frozen=True)
class Hunk:
    """One `@@` hunk of `git diff -U0`: the lines it removes from the old file and adds to
    the new one (a count of 0 means none, its start then being the line before)."""
    path: str                                  # repo-relative; the old path for a deleted file
    old_start: int
    old_count: int
    new_start: int
    new_count: int


@dataclass
class CommitInfo:
    sha: str                                   # 40 lower-case hex digits
    parent: str                                # first parent; "" for the root commit
    position: int                              # first-parent depth; the root commit is 1
    author: str                                # name only
    committed_at: str                          # UTC, YYYY-MM-DDTHH:MM:SSZ
    subject: str
    message: str                               # the whole message
    files: list[str]                           # every changed path, any extension
    numstat: dict[str, tuple[int, int]]        # path -> (lines added, lines deleted)
    hunks: list[Hunk]                          # .py files only
    pr_number: int                             # 0 = the subject names no pull request


@dataclass
class PrInfo:
    number: int
    title: str
    state: str                                 # PR_STATES
    author: str
    merged_at: str                             # UTC, YYYY-MM-DDTHH:MM:SSZ; "" when not merged
    merge_sha: str
    url: str
    body: str
    source: str                                # PR_SOURCES


@dataclass
class IssueInfo:
    """One issue read from the GitHub API (never a pull request)."""
    number: int
    title: str
    state: str                                 # open|closed
    labels: list[str]                          # label names
    created_at: str                            # UTC, YYYY-MM-DDTHH:MM:SSZ
    closed_at: str                             # UTC, YYYY-MM-DDTHH:MM:SSZ; "" when open
    url: str
    body: str


@dataclass
class SpanSet:
    """The line spans of one snapshot's code nodes, read from Spanner."""
    methods: list[tuple[str, str, str, int, int, str]] = field(default_factory=list)
    # (path, qualname, member_kind, start_line, end_line, method_id)
    classes: list[tuple[str, str, int, int, str]] = field(default_factory=list)
    # (path, qualname, start_line, end_line, class_id)
    files: dict[str, str] = field(default_factory=dict)   # path -> file_id
