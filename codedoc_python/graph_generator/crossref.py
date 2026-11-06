"""Cross-repo layer for codedoc_python (spec §7).

Two parts:

* Peers, the input to Phase 1.6 (§7.2). `build_peer` discovers a peer repo's
  units from files; the CLI (`__main__._peers_for`) turns `--repos`,
  `--peer [name=]path` and PEER_REPOS into peers and sets `data.peers`.
* Post-ingest edges (§7.3). `discover_repos` loads every ingested repo under
  OUTPUT_DIR/repos/*; `derive_cross_repo` turns peer targets and env-mode
  targets in resolutions.json into CrossRepoCalls / CrossRepoRef rows;
  `run_crossref` prints the drops, writes OUTPUT_DIR/crossref_report.json and
  writes the rows to Spanner.

Node IDs are recomputed with `pipeline._make_id(kind, repo, relpath,
qualname)`, exactly as Phase 8 wrote them. Matching never uses simple names:
a target is a (repo, relpath, qualname) triple or, in env mode, a
(distribution, module, qualname) triple whose installed copy direct_url.json
places inside exactly one ingested repo.
"""

from __future__ import annotations

import glob
import json
import os
from dataclasses import dataclass, field

from . import config, pipeline
from .lsp_client import uri_to_path
from .py_model import (ENTITIES_VERSION, ID_SCHEME, RESOLUTIONS_VERSION, UNITS_VERSION,
                       Env, Peer, fq)
from .setup_spanner_graph import write_columns

DROP_REASONS: tuple[str, ...] = ("no owner", "two owners", "node missing", "repo not ingested")
_NEW_KINDS = ("call", "decorator")


# ═══════════════════════════════════════════════════════════════════
# Peers (input to Phase 1.6)
# ═══════════════════════════════════════════════════════════════════


def build_peer(name: str, root: str) -> Peer:
    """Discover a peer repo's units from files only (§7.2 rule 1). The root is
    resolved once, as Phase 1 does for the repo itself."""
    from .py_units import discover_units

    root = os.path.realpath(root)
    if not os.path.isdir(root):
        raise ValueError(f"peer {name!r}: directory not found: {root}")
    files = pipeline.scan_source_files(root)
    return Peer(name=name, root=root, units=tuple(discover_units(root, files, name)))


# ═══════════════════════════════════════════════════════════════════
# Ingested repos
# ═══════════════════════════════════════════════════════════════════


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def discover_repos(output_dir: str, printer=print) -> list[dict]:
    """Every repo under <output_dir>/repos/*/ with graph_meta.json, entities.json,
    resolutions.json and units.json of the current versions, ingested under the
    current ID_SCHEME and ID_PREFIX (otherwise recomputed IDs would not match
    the written nodes)."""
    repos: list[dict] = []
    for meta_path in sorted(glob.glob(os.path.join(output_dir, "repos", "*", "graph_meta.json"))):
        rdir = os.path.dirname(meta_path)
        name = os.path.basename(rdir)
        try:
            meta = _read_json(meta_path)
            entities = _read_json(os.path.join(rdir, "entities.json"))
            resolutions = _read_json(os.path.join(rdir, "resolutions.json"))
            units = _read_json(os.path.join(rdir, "units.json"))
        except (OSError, json.JSONDecodeError) as exc:
            printer(f"  [crossref] skipping {name}: {exc}")
            continue
        if (meta.get("id_scheme") != ID_SCHEME
                or entities.get("version") != ENTITIES_VERSION
                or resolutions.get("version") != RESOLUTIONS_VERSION
                or units.get("version") != UNITS_VERSION):
            printer(f"  [crossref] skipping {name} (old ID scheme or artifact version; re-ingest)")
            continue
        if meta.get("id_prefix") != config.ID_PREFIX:
            printer(f"  [crossref] skipping {name} (ingested under ID_PREFIX="
                    f"{meta.get('id_prefix')!r}, current is {config.ID_PREFIX!r})")
            continue
        repos.append({"repo": meta.get("repo") or name,
                      "target_dir": meta.get("target_dir", ""),
                      "entities": entities.get("entities", {}),
                      "resolutions": resolutions,
                      "units": units})
    return repos


@dataclass
class _Index:
    """Node lookups for one repo, built from its entities.json."""
    repo: str
    root: str                                                  # realpath of the repo, "" if unknown
    entities: dict[str, dict]
    classes: set[tuple[str, str]] = field(default_factory=set)            # (relpath, class qualname)
    owner: dict[tuple[str, str], str] = field(default_factory=dict)       # (relpath, member) -> class
    bases: dict[tuple[str, int], list[tuple[int, int, str]]] = field(default_factory=dict)
    by_module: dict[str, list[str]] = field(default_factory=dict)         # module -> relpaths
    env_prefix: dict[str, str] = field(default_factory=dict)              # unit key -> env prefix
    env_entry: dict[str, dict] = field(default_factory=dict)              # unit key -> units.json env
    unit_keys: set[str] = field(default_factory=set)                      # every unit of units.json


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _index(repo: dict) -> _Index:
    target = repo.get("target_dir") or ""
    idx = _Index(repo=repo["repo"], root=os.path.realpath(target) if target else "",
                 entities=repo["entities"])
    for rel, rec in repo["entities"].items():
        idx.by_module.setdefault(rec.get("module") or "", []).append(rel)
        for cls in rec.get("classes", []):
            idx.classes.add((rel, cls["qualname"]))
            for base in cls.get("bases", []):
                idx.bases.setdefault((rel, base["line"]), []).append(
                    (base["col"], base["col"] + _utf16_len(base["text"]), cls["qualname"]))
            for member in cls.get("members", []):
                idx.owner[(rel, member["qualname"])] = cls["qualname"]
    for unit in repo.get("units", {}).get("units", []):
        idx.unit_keys.add(unit["key"])
        env = unit.get("env") or {}
        if env.get("prefix"):
            idx.env_prefix[unit["key"]] = env["prefix"]
            idx.env_entry[unit["key"]] = env
    return idx


def _child_class(idx: _Index, rel: str, line: int, col: int) -> str | None:
    """The class whose base list contains the base site at (line, col)."""
    hits = [q for start, end, q in idx.bases.get((rel, line), []) if start <= col < end]
    return hits[0] if len(hits) == 1 else None


def _caller_qualname(module: str, caller: str) -> str:
    """site["caller"] is 'module.qualname'; strip the file's module prefix."""
    prefix = module + "."
    return caller[len(prefix):] if module and caller.startswith(prefix) else caller


# ═══════════════════════════════════════════════════════════════════
# Pure derivation
# ═══════════════════════════════════════════════════════════════════


def _row(table: str, **values) -> list:
    return [values[c] for c in write_columns(table)]


class _Drop(Exception):
    """A cross-repo target that cannot become an edge (reason is one of DROP_REASONS)."""

    def __init__(self, reason: str, target: str) -> None:
        super().__init__(reason)
        self.reason, self.target = reason, target


def _edge_kind(site_kind: str, target_kind: str) -> bool:
    """Whether a site kind and a target kind can make a cross-repo edge (spec §7.3)."""
    if site_kind == "import":
        return True
    if site_kind == "base":
        return target_kind == "class"
    return target_kind == "method" or (target_kind == "class" and site_kind in _NEW_KINDS)


def _target(src: _Index, ent: dict, rec: dict, index: dict[str, _Index],
            cache: dict[str, dict]) -> tuple[_Index, str, str, str, str] | str:
    """(target repo, relpath, qualname, kind, drop label) of a cross-repo target,
    or why the record is skipped: "not_edge_kind" (a site and target pair that
    makes no edge) or "not_cross_repo" (stdlib, stubs, third-party without an
    owner check, the source repo itself). Raises _Drop for every other target."""
    target = rec.get("target") or {}
    ext = rec.get("external") or {}
    site_kind = rec["site"]["kind"]
    if target.get("repo"):
        if not _edge_kind(site_kind, target["kind"]):
            return "not_edge_kind"
        label = f"{target['repo']}:{target['relpath']}:{target['qualname'] or '<module>'}"
        dst = index.get(target["repo"])
        if dst is None:
            raise _Drop("repo not ingested", label)
        if dst is src:
            return "not_cross_repo"
        return dst, target["relpath"], target["qualname"], target["kind"], label
    dist, module, qualname = ext.get("dist"), ext.get("module"), ext.get("qualname") or ""
    label = f"{dist}:{fq(module or '?', qualname)}"
    if ext.get("evidence") == "location" and dist and any(
            dist in i.unit_keys for i in index.values() if i is not src):
        raise _Drop("node missing", label)          # a peer location no declaration holds
    if ext.get("evidence") != "installed" or not dist:
        return "not_cross_repo"
    if module and not qualname and site_kind != "import":
        return "not_edge_kind"
    owners = _owners(src, ent.get("unit", ""), dist, index, cache)
    if len(owners) != 1:
        raise _Drop("two owners" if owners else "no owner", label)
    dst = owners[0]
    if dst is src:
        return "not_cross_repo"
    rels = [r for r in dst.by_module.get(module or "", []) if dst.entities[r].get("unit") == dist]
    if len(rels) != 1:
        raise _Drop("node missing", label)
    rel = rels[0]
    kind = "module" if not qualname else "class" if (rel, qualname) in dst.classes else "method"
    if not _edge_kind(site_kind, kind):
        return "not_edge_kind"
    return dst, rel, qualname, kind, label


def _edge(src: _Index, rel: str, module: str, site: dict, dst: _Index, trel: str, tq: str,
          tkind: str, label: str) -> tuple[str, str | None, str, str, str]:
    """(table, CrossRepoRef kind or None, source id, target id, symbol column) for a
    pair `_target` accepted; a source or target node absent from the entities is
    dropped as `node missing`."""
    tmodule = (dst.entities.get(trel) or {}).get("module")
    missing = _Drop("node missing", label)
    if tmodule is None:
        raise missing

    def ref(scls: str | None, tcls: str | None, kind: str):
        if scls is None or tcls is None or (rel, scls) not in src.classes \
                or (trel, tcls) not in dst.classes:
            raise missing
        return ("CrossRepoRef", kind, pipeline._make_id("class", src.repo, rel, scls),
                pipeline._make_id("class", dst.repo, trel, tcls),
                tmodule if tcls == "<module>" else fq(tmodule, tcls))

    if site["kind"] == "import":
        tcls = {"module": "<module>", "class": tq}.get(tkind) or dst.owner.get((trel, tq))
        return ref("<module>", tcls, "import")
    if site["kind"] == "base":
        return ref(_child_class(src, rel, site["line"], site["col"]), tq, "extends")
    caller = _caller_qualname(module, site["caller"])
    if (rel, caller) not in src.owner:
        raise missing
    if tkind == "class":
        return ref(src.owner[(rel, caller)], tq, "new")
    if (trel, tq) not in dst.owner:
        raise missing
    return ("CrossRepoCalls", None, pipeline._make_id("method", src.repo, rel, caller),
            pipeline._make_id("method", dst.repo, trel, tq), fq(tmodule, tq))


def derive_cross_repo(repos: list[dict], printer=print) -> dict:
    """{"CrossRepoCalls": rows, "CrossRepoRef": rows, "drops": [...], "stats": {...}}.

    Only `external` records become edges, and only when their target is a
    node of another ingested repo: a peer target {repo, relpath, qualname}, or
    an env-mode target whose installed distribution lies inside exactly one
    ingested repo. Other cross-repo targets are dropped, one entry per site:
    {"reason", "repo", "source": "<relpath>:<line>:<col>", "target"}.
    Ambiguous records never produce edges. Rows are deduplicated per
    (caller, callee) for CrossRepoCalls, keeping the first site's site_kind,
    and per (source, target, kind) for CrossRepoRef.
    """
    index = {r["repo"]: _index(r) for r in repos}
    rows: dict[str, list[list]] = {"CrossRepoCalls": [], "CrossRepoRef": []}
    seen: set[tuple] = set()
    drops: list[dict] = []
    stats = {"repos": sorted(index), "external_records": 0, "call_edges": 0, "ref_edges": 0,
             "not_edge_kind": 0, "not_cross_repo": 0}
    cache: dict[str, dict] = {}
    for repo in sorted(repos, key=lambda r: r["repo"]):
        src = index[repo["repo"]]
        files = repo["resolutions"].get("files", {})
        for rel in sorted(files):
            ent = src.entities.get(rel)
            if ent is None:
                continue
            records = [r for key in ("calls", "imports", "bases") for r in files[rel].get(key, [])]
            for rec in sorted(records, key=lambda r: (r["site"]["line"], r["site"]["col"])):
                if rec.get("status") != "external":
                    continue
                stats["external_records"] += 1
                site = rec["site"]
                try:
                    hit = _target(src, ent, rec, index, cache)
                    if isinstance(hit, str):
                        stats[hit] += 1
                        continue
                    table, kind, sid, did, symbol = _edge(src, rel, ent.get("module") or "",
                                                          site, *hit)
                except _Drop as d:
                    drops.append({"reason": d.reason, "repo": src.repo,
                                  "source": f"{rel}:{site['line']}:{site['col']}",
                                  "target": d.target})
                    continue
                if (table, kind, sid, did) in seen:
                    continue
                seen.add((table, kind, sid, did))
                if table == "CrossRepoCalls":
                    rows[table].append(_row(
                        table, edge_id=pipeline._edge_id(table, sid, did), caller_method=sid,
                        callee_method=did, source_repo=src.repo, target_repo=hit[0].repo,
                        symbol=symbol, site_kind=site["kind"]))
                    stats["call_edges"] += 1
                else:
                    rows[table].append(_row(
                        table, edge_id=pipeline._edge_id(f"{table}:{kind}", sid, did),
                        source_class=sid, target_class=did, source_repo=src.repo,
                        target_repo=hit[0].repo, symbol=symbol, kind=kind))
                    stats["ref_edges"] += 1
    stats["drops_by_reason"] = {r: sum(d["reason"] == r for d in drops) for r in DROP_REASONS}
    return {"CrossRepoCalls": rows["CrossRepoCalls"], "CrossRepoRef": rows["CrossRepoRef"],
            "drops": drops, "stats": stats}


# ═══════════════════════════════════════════════════════════════════
# Env-mode owners (direct_url.json)
# ═══════════════════════════════════════════════════════════════════


def _inside(path: str, root: str) -> bool:
    return bool(root) and (path == root or path.startswith(root.rstrip(os.sep) + os.sep))


def _owners(src: _Index, unit: str, dist: str, index: dict[str, _Index],
            cache: dict[str, dict]) -> list[_Index]:
    """Ingested repos whose path holds the direct_url.json location of `dist`
    as installed in the caller unit's environment (§7.3 env-mode rule)."""
    from .py_envs import read_dists, read_env

    prefix = src.env_prefix.get(unit)
    if not prefix:
        return []
    if prefix not in cache:
        entry = src.env_entry[unit]
        kind, source = entry.get("kind") or "venv", entry.get("source") or "manifest"
        if kind == "pep582":   # <unit>/__pypackages__/X.Y: distributions live in its lib/
            env = Env(prefix=prefix, kind=kind, source=source, python_version=None,
                      extra_paths=(os.path.join(prefix, "lib"),))
        else:
            env = read_env(prefix, kind=kind, source=source)
        cache[prefix] = {d.key: d for d in read_dists(env)}
    dist_info = cache[prefix].get(dist)
    url = ((dist_info.direct_url or {}).get("url") if dist_info else None) or ""
    try:
        path = os.path.realpath(uri_to_path(url))
    except ValueError:
        return []
    return [i for i in index.values() if _inside(path, i.root)]


# ═══════════════════════════════════════════════════════════════════
# Report + write
# ═══════════════════════════════════════════════════════════════════


def format_drops(drops: list[dict], limit: int = 20) -> str:
    """Console view of what was not edged and why: a count per reason, then the sites."""
    if not drops:
        return "  (nothing dropped)"
    lines = []
    for reason in DROP_REASONS:
        mine = [d for d in drops if d["reason"] == reason]
        if not mine:
            continue
        lines.append(f"  {reason}: {len(mine)} site(s)")
        for d in mine[:limit]:
            lines.append(f"    {d['repo']} {d['source']} -> {d['target']}")
        if len(mine) > limit:
            lines.append(f"    ... and {len(mine) - limit} more")
    return "\n".join(lines)


def run_crossref(printer=print, write: bool = True) -> dict:
    """Discover ingested repos, derive cross-repo edges, print the drops, write
    OUTPUT_DIR/crossref_report.json and (unless write=False) the Spanner rows.
    Rows are upserted only: rows of an earlier ingest are never deleted."""
    out_root = os.path.abspath(config.OUTPUT_DIR)
    repos = discover_repos(out_root, printer)
    if not repos:
        printer(f"  [crossref] no ingested repos under {out_root}/repos/")
        return {"CrossRepoCalls": [], "CrossRepoRef": [], "drops": [], "stats": {}}
    if len(repos) == 1:
        printer(f"  [crossref] only one ingested repo ({repos[0]['repo']}); targets in other "
                "repos are dropped as 'repo not ingested'")
    printer(f"  [crossref] repos: {', '.join(r['repo'] for r in repos)}")
    derived = derive_cross_repo(repos, printer)
    st = derived["stats"]
    printer(f"  [crossref] {st['call_edges']} CrossRepoCalls + {st['ref_edges']} CrossRepoRef edges")
    printer("  [crossref] dropped:")
    printer(format_drops(derived["drops"]))
    report = {"stats": st, "drops": derived["drops"]}
    with open(os.path.join(out_root, "crossref_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=True, indent=1)
    if write and (derived["CrossRepoRef"] or derived["CrossRepoCalls"]):
        db = pipeline._get_spanner_db()
        for table in ("CrossRepoRef", "CrossRepoCalls"):
            if derived[table]:
                pipeline._batch_insert(db, table, write_columns(table), derived[table])
                printer(f"  [crossref] wrote {len(derived[table])} {table} edges")
    return derived
