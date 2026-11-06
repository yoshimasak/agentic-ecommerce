"""No-GCP regression gate for codedoc_python (spec §8.4).

For each fixture under test_codes/ and each mode, `evaluate`:

1. recreates OUTPUT_DIR/eval_<fixture>[_env] (spec §2.6 rule 5);
2. ingests every repo of the fixture through Phases 1, 1.5 and 1.6 plus the
   pure node and edge builders, with Python 3.12 and Linux pinned and no GCP.
   In a multi-repo fixture every repo sees the others as peers, and crossref
   runs on the eval output;
3. gives each manifest case one verdict (correct, documented alternate,
   wrong, unanswered) and checks the gates of spec §8.4 for that fixture.

No-env mode gives every unit the synthesized empty environment. Env mode
provisions each unit's third-party packages with uv and installs the
fixture's own wheels (spec §3.7, evaluate-only step).
"""

from __future__ import annotations

import contextlib
import json
import os
import posixpath
import shutil
from collections import Counter
from typing import Any, Iterator

from . import config, pipeline
from .py_model import Peer, fq, normalize_dist
from .setup_spanner_graph import write_columns

FIXTURES: tuple[str, ...] = ("iryo-kanri-system", "py_layouts", "multi_repo")
PYTHON_VERSION = "3.12"
PLATFORM = "Linux"
METRICS: dict[str, tuple[str, ...]] = {        # gated metrics besides 0 wrong + completeness
    "iryo-kanri-system": ("node_coverage", "edge_rate", "qa"),
    "multi_repo": ("cross_repo",),
}
VERDICTS: tuple[str, ...] = ("correct", "alternate", "wrong", "unanswered")
_LISTS = ("calls", "imports", "bases")


# ═══════════════════════════════════════════════════════════════════
# Records at a case's site
# ═══════════════════════════════════════════════════════════════════


def _join(directory: str, rel: str) -> str:
    return posixpath.normpath(posixpath.join(directory or ".", rel))


def repo_dirs(manifest: dict) -> dict[str, str]:
    """Repo name -> fixture-relative directory ('.' for a single-repo fixture)."""
    return {r["name"]: posixpath.normpath(r.get("dir") or ".") for r in manifest["repos"]}


def _with_file(target: dict, repo: str, dirs: dict[str, str]) -> dict:
    directory = dirs.get(target.get("repo") or repo)
    return {**target, "file": _join(directory, target["relpath"]) if directory is not None else None}


def fixture_records(artifacts: dict[str, dict], dirs: dict[str, str],
                    dropped: frozenset[tuple[str, str]] = frozenset()) -> dict[str, dict]:
    """Every repo's resolutions.json `files`, keyed by fixture-relative path.

    Each target, static_target and candidate gains a fixture-relative "file"
    (a peer target's file is under its own repo's directory). Each record gains
    "_dir" (its repo's directory) and "_dropped" (crossref dropped its site;
    `dropped` holds (repo, "<relpath>:<line>:<col>") pairs from crossref's drops).
    """
    out: dict[str, dict] = {}
    for repo, artifact in artifacts.items():
        for rel, frec in artifact.get("files", {}).items():
            merged = {k: v for k, v in frec.items() if k not in _LISTS}
            for key in _LISTS:
                merged[key] = []
                for rec in frec.get(key, []):
                    rec = dict(rec)
                    for slot in ("target", "static_target"):
                        if rec.get(slot):
                            rec[slot] = _with_file(rec[slot], repo, dirs)
                    rec["candidates"] = [_with_file(c, repo, dirs) for c in rec.get("candidates", [])]
                    site = rec["site"]
                    rec["_dir"] = dirs[repo]
                    rec["_dropped"] = (repo, f"{rel}:{site['line']}:{site['col']}") in dropped
                    merged[key].append(rec)
            out[_join(dirs[repo], rel)] = merged
    return out


def records_at(case: dict, records: dict[str, dict]) -> list[dict]:
    """All records at the case's (file, line, col, site_kind); R7 `with` sites have two."""
    frec = records.get(case["file"]) or {}
    want = (case["line"], case["col"], case["site_kind"])
    return [r for key in _LISTS for r in frec.get(key, [])
            if (r["site"]["line"], r["site"]["col"], r["site"]["kind"]) == want]


# ═══════════════════════════════════════════════════════════════════
# Verdicts
# ═══════════════════════════════════════════════════════════════════


def _got_key(t: dict) -> tuple:
    return (fq(t["module"], t["qualname"]), t["unit"], t.get("kind", "method"), t.get("file"))


def _want_key(t: dict) -> tuple:
    return (t["fq"], normalize_dist(t["distribution"]), t.get("kind", "method"), t.get("file"))


def _want_dist(expect: dict) -> str | None:
    dist = (expect.get("external") or {}).get("dist")
    return normalize_dist(dist) if dist else None


def _is_peer(rec: dict) -> bool:
    return rec["status"] == "external" and bool((rec.get("target") or {}).get("repo"))


def _got_dist(rec: dict) -> str | None:
    """The record's distribution: `builtin` counts as stdlib; a peer target falls
    back to its unit; an unattributed external is None."""
    if rec["status"] == "builtin":
        return "stdlib"
    dist = (rec.get("external") or {}).get("dist")
    return dist or (rec["target"]["unit"] if _is_peer(rec) else None)


def _in_repo(file: str | None, directory: str) -> bool:
    return bool(file) and (directory == "." or file == directory or file.startswith(directory + "/"))


def _peer_edge_kind(site_kind: str, target_kind: str) -> bool:
    """Site and target kinds that crossref turns into a CrossRepo* row (sub-plan 13)."""
    if site_kind == "import":
        return True
    if site_kind == "base":
        return target_kind == "class"
    return target_kind == "method" or (target_kind == "class" and site_kind in ("call", "decorator"))


def _edge_target(rec: dict) -> dict | None:
    """The target a record turns into a graph edge (spec §6.3): MethodCalls for a
    resolved method target, ClassInherits for a resolved class at a `base` site,
    FileImports for a resolved `import`, CrossRepo* for a peer target crossref
    keeps. A constructor's class target and a dropped peer site make no edge."""
    target = rec.get("target")
    if not target:
        return None
    kind, tkind = rec["site"]["kind"], target.get("kind", "method")
    if rec["status"] == "resolved" and not target.get("repo"):
        if kind == "import":
            return target
        return target if tkind == ("class" if kind == "base" else "method") else None
    if _is_peer(rec) and not rec.get("_dropped") and _peer_edge_kind(kind, tkind):
        return target
    return None


def _claims(rec: dict) -> list[dict]:
    """Edge claims of a record: its edge target and, for a resolved record, U1's
    static target, which Phase 9 writes as a second MethodCalls row."""
    out = [t for t in (_edge_target(rec),) if t]
    if rec["status"] == "resolved" and rec.get("static_target"):
        out.append(rec["static_target"])
    return out


def _is_alternate(target: dict, expect: dict, node_counts: dict[str, int] | None = None) -> bool:
    """Documented alternates, accepted only for `resolved` cases (master C5):
    runtime_targets, the U1 static target, and the syntactic hop when its fq
    names exactly one node of the fixture (`node_counts`: fq -> node count)."""
    if expect["status"] != "resolved":
        return False
    keys = {_want_key(t) for t in expect.get("runtime_targets") or []}
    if expect.get("static_target"):
        keys.add(_want_key(expect["static_target"]))
    hop = expect.get("syntactic_target")
    hop_ok = hop is not None and (node_counts or {}).get(hop) == 1
    return _got_key(target) in keys or (hop_ok and fq(target["module"], target["qualname"]) == hop)


def _acceptable(target: dict, expect: dict, node_counts: dict[str, int] | None) -> bool:
    """A claimed target that is an expected target, the expected static target or an alternate."""
    ok = {_want_key(t) for t in expect.get("targets") or []}
    if expect.get("static_target"):
        ok.add(_want_key(expect["static_target"]))
    return _got_key(target) in ok or _is_alternate(target, expect, node_counts)


def _candidates_ok(expect: dict, recs: list[dict]) -> bool:
    """PHP subset rule: every returned candidate is an expected candidate."""
    allowed = {_want_key(c) for c in expect.get("candidates") or []}
    return {_got_key(c) for r in recs for c in r.get("candidates", [])} <= allowed


def _is_correct(expect: dict, recs: list[dict]) -> bool:
    want = expect["status"]
    statuses = {r["status"] for r in recs}
    targets = {_want_key(t) for t in expect.get("targets") or []}
    if want == "resolved":
        if statuses != {"resolved"} or not all(r.get("target") for r in recs) \
                or {_got_key(r["target"]) for r in recs} != targets:
            return False
        static = _want_key(expect["static_target"]) if expect.get("static_target") else None
        if any((_got_key(r["static_target"]) if r.get("static_target") else None) != static
               for r in recs):
            return False
        return _candidates_ok(expect, recs)
    if want == "external":
        if not statuses <= {"external", "builtin"} \
                or any(_got_dist(r) != _want_dist(expect) for r in recs):
            return False
        return not targets or (all(_is_peer(r) for r in recs)
                               and {_got_key(r["target"]) for r in recs} == targets)
    if want == "builtin":
        return statuses <= {"builtin", "external"} and all(_got_dist(r) == "stdlib" for r in recs)
    if want == "dynamic":
        return statuses == {"dynamic"}
    if want == "ambiguous":
        return statuses == {"ambiguous"} and _candidates_ok(expect, recs)
    if want == "unresolved":
        return not any(_claims(r) or (r["status"] == "external" and _got_dist(r) is None)
                       for r in recs)
    return False


def _is_wrong(expect: dict, rec: dict, node_counts: dict[str, int] | None = None) -> bool:
    """A definite answer that contradicts the expectation (spec §8.4 "Wrong")."""
    want = expect["status"]
    if any(not _acceptable(t, expect, node_counts) for t in _claims(rec)):
        return True
    if rec["status"] not in ("external", "builtin") or _is_peer(rec):
        return False
    dist = _got_dist(rec)
    if dist is None:
        return False
    if want == "external":
        return dist != _want_dist(expect)
    if want == "builtin":
        return dist != "stdlib"
    if want == "resolved":
        return True
    if want == "ambiguous":
        cands = expect.get("candidates") or []
        return bool(cands) and all(_in_repo(c.get("file"), rec.get("_dir", ".")) for c in cands)
    return False


def score_case(case: dict, records: dict[str, dict], *,
               node_counts: dict[str, int] | None = None) -> str:
    """One verdict per case: correct | alternate | wrong | unanswered.

    `records` is `fixture_records(...)`: fixture-relative path -> file record.
    `node_counts` (fq -> number of nodes in the fixture) lets a unique
    syntactic hop count as an alternate. A case with no record is unanswered.
    """
    recs = records_at(case, records)
    if not recs:
        return "unanswered"
    expect = case["expect"]
    if _is_correct(expect, recs):
        return "correct"
    if all(r["status"] == "resolved" and r.get("target")
           and _is_alternate(r["target"], expect, node_counts)
           and all(_acceptable(t, expect, node_counts) for t in _claims(r)) for r in recs):
        return "alternate"
    if any(_is_wrong(expect, r, node_counts) for r in recs):
        return "wrong"
    return "unanswered"


# ═══════════════════════════════════════════════════════════════════
# Metrics
# ═══════════════════════════════════════════════════════════════════


def completeness_min(n: int) -> int:
    """floor(0.85 * n) + 1, in integers."""
    return (85 * n) // 100 + 1


def meets_rate(num: int, den: int) -> bool:
    """num / den >= 0.85 without float rounding; an empty denominator passes."""
    return den == 0 or num * 100 >= 85 * den


def _named(table: str, row: list) -> dict:
    return dict(zip(write_columns(table), row))


def build_view(parts: list[tuple[str, dict, dict]]) -> dict:
    """In-memory graph from (repo dir, build_node_rows result, derive_edge_rows result) per repo."""
    view: dict[str, Any] = {"files": {}, "classes": {}, "methods": {},
                            "files_by_path": {}, "classes_by_fq": {}, "methods_by_fq": {},
                            "calls": [], "possibly": [], "inherits": [], "imports": []}
    for directory, built, derived in parts:
        for row in built["rows"].get("Files", []):
            r = _named("Files", row)
            view["files"][r["file_id"]] = _join(directory, r["path"])
            view["files_by_path"].setdefault(_join(directory, r["path"]), []).append(r["file_id"])
        for row in built["rows"].get("Classes", []):
            r = _named("Classes", row)
            view["classes"][r["class_id"]] = r
            view["classes_by_fq"].setdefault(r["fqcn"], []).append(r["class_id"])
        for row in built["rows"].get("Methods", []):
            r = _named("Methods", row)
            view["methods"][r["method_id"]] = r
            view["methods_by_fq"].setdefault(r["fqmn"], []).append(r["method_id"])
        for table, key, src, dst in (("MethodCalls", "calls", "caller_method", "callee_method"),
                                     ("PossiblyCalls", "possibly", "caller_method", "callee_method"),
                                     ("ClassInherits", "inherits", "child_class", "parent_class"),
                                     ("FileImports", "imports", "source_file", "target")):
            for row in derived["rows"].get(table, []):
                r = _named(table, row)
                view[key].append((r[src], r[dst]))
    return view


def node_coverage(pins: list[dict], view: dict) -> tuple[int, int]:
    """(declaration pins that exist as nodes, pins). A pin matches kind, fq name and file."""
    have = {("method", m["fqmn"], view["files"].get(m["file_id"])) for m in view["methods"].values()}
    have |= {("class", c["fqcn"], view["files"].get(c["file_id"])) for c in view["classes"].values()}
    return sum(1 for p in pins if (p["kind"], p["fq"], p["file"]) in have), len(pins)


def edge_rate(artifacts: dict[str, dict]) -> tuple[int, int]:
    """(call sites answered resolved or external, call sites that are not builtin)."""
    answered = total = 0
    for artifact in artifacts.values():
        for frec in artifact.get("files", {}).values():
            for key in _LISTS:
                for rec in frec.get(key, []):
                    if rec["site"]["kind"] != "call" or rec["status"] == "builtin":
                        continue
                    total += 1
                    answered += rec["status"] in ("resolved", "external")
    return answered, total


def answer_question(q: dict, view: dict) -> tuple[bool, str]:
    """Answer one qa_questions.json question from the derived rows."""
    check = q.get("check", {})
    ctype, subject = check.get("type", ""), check.get("subject", "")
    methods, classes, files = view["methods"], view["classes"], view["files"]
    if ctype == "node_exists":
        found = (subject in view["methods_by_fq"] or subject in view["classes_by_fq"]
                 or subject in view["files_by_path"])
        return _match(q, ["exists" if found else "missing"])
    mids = set(view["methods_by_fq"].get(subject, []))
    cids = set(view["classes_by_fq"].get(subject, []))
    if ctype == "callees_of":
        actual = [methods[t]["fqmn"] for s, t in view["calls"] if s in mids]
    elif ctype == "possibly_callees_of":
        actual = [methods[t]["fqmn"] for s, t in view["possibly"] if s in mids]
    elif ctype == "callers_of":
        actual = [methods[s]["fqmn"] for s, t in view["calls"] if t in mids]
    elif ctype == "cross_dist_callees_of":
        actual = [methods[t]["fqmn"] for s, t in view["calls"]
                  if s in mids and methods[t]["distribution"] != methods[s]["distribution"]]
    elif ctype == "parents_of":
        actual = [classes[p]["fqcn"] for c, p in view["inherits"] if c in cids]
    elif ctype == "children_of":
        actual = [classes[c]["fqcn"] for c, p in view["inherits"] if p in cids]
    elif ctype == "methods_of":
        actual = [m["name"] for m in methods.values() if m["class_id"] in cids]
    elif ctype == "class_file":
        actual = [files[classes[c]["file_id"]] for c in cids]
    elif ctype == "imports_of":
        fids = set(view["files_by_path"].get(subject, []))
        actual = [files[t] for s, t in view["imports"] if s in fids]
    else:
        return False, f"(unknown check type {ctype})"
    return _match(q, sorted(set(actual)))


def _match(q: dict, actual: list[str]) -> tuple[bool, str]:
    expected = q.get("expected", [])
    match = q.get("match", "contains_all")
    if match == "count_at_least":
        need = expected if isinstance(expected, int) else (expected[0] if expected else 1)
        ok = len(actual) >= int(need)
    else:
        want = set(expected if isinstance(expected, list) else [expected])
        ok = set(actual) == want if match in ("exact_set", "equals") else want <= set(actual)
    return ok, ", ".join(actual[:8]) or "(empty)"


def _node_id(kind: str, ref: str) -> str:
    repo, relpath, qualname = ref.split(":", 2)
    return pipeline._make_id(kind, repo, relpath, qualname)


def cross_repo_check(expected: list[dict], derived: dict, labels: dict[str, str]) -> dict:
    """Compare crossref rows with the manifest's cross_repo_edges as an exact set."""
    want: dict[tuple, str] = {}
    for e in expected:
        node = "method" if e["table"] == "CrossRepoCalls" else "class"
        kind = e.get("kind") if e["table"] == "CrossRepoRef" else None
        key = (e["table"], kind, _node_id(node, e["source"]), _node_id(node, e["target"]))
        want[key] = f"{e['table']}[{kind}] {e['source']} -> {e['target']}"
    got: set[tuple] = set()
    for row in derived.get("CrossRepoCalls", []):
        r = _named("CrossRepoCalls", row)
        got.add(("CrossRepoCalls", None, r["caller_method"], r["callee_method"]))
    for row in derived.get("CrossRepoRef", []):
        r = _named("CrossRepoRef", row)
        got.add(("CrossRepoRef", r["kind"], r["source_class"], r["target_class"]))

    def label(key: tuple) -> str:
        table, kind, src, dst = key
        return f"{table}[{kind}] {labels.get(src, src)} -> {labels.get(dst, dst)}"

    return {"expected": len(want), "actual": len(got),
            "missing": sorted(want[k] for k in set(want) - got),
            "extra": sorted(label(k) for k in got - set(want)),
            "pass": got == set(want)}


def node_labels(repo: str, entities: dict[str, dict]) -> dict[str, str]:
    """Node ID -> '<repo>:<relpath>:<qualname>' for every class and member of a repo."""
    out: dict[str, str] = {}
    for rel, rec in entities.items():
        for cls in rec.get("classes", []):
            out[pipeline._make_id("class", repo, rel, cls["qualname"])] = f"{repo}:{rel}:{cls['qualname']}"
            for m in cls.get("members", []):
                out[pipeline._make_id("method", repo, rel, m["qualname"])] = f"{repo}:{rel}:{m['qualname']}"
    return out


def _edge_counts(expect: dict, recs: list[dict],
                 node_counts: dict[str, int] | None = None) -> dict[str, int]:
    """Edge claims at one site for precision/recall: claims, good claims, expected, found."""
    want = {_want_key(t) for t in expect.get("targets") or []} \
        if expect["status"] in ("resolved", "external") else set()
    if expect["status"] == "resolved" and expect.get("static_target"):
        want.add(_want_key(expect["static_target"]))
    claims = [t for r in recs for t in _claims(r)]
    good = sum(1 for t in claims if _acceptable(t, expect, node_counts))
    return {"claims": len(claims), "good": good, "expected": len(want),
            "found": len({_got_key(t) for t in claims} & want)}


def per_category(results: list[dict]) -> dict[str, dict]:
    """Per category: total, complete (correct + alternate) and sound (not wrong) counts."""
    out: dict[str, dict] = {}
    for r in results:
        row = out.setdefault(r["category"], {"total": 0, "complete": 0, "sound": 0})
        row["total"] += 1
        row["complete"] += r["verdict"] in ("correct", "alternate")
        row["sound"] += r["verdict"] != "wrong"
    return out


def edge_precision_recall(results: list[dict]) -> dict[str, float]:
    """Precision: edge claims that match an expected target or a documented
    alternate. Recall: expected edges that were claimed."""
    claims = sum(r["edges"]["claims"] for r in results)
    good = sum(r["edges"]["good"] for r in results)
    expected = sum(r["edges"]["expected"] for r in results)
    found = sum(r["edges"]["found"] for r in results)
    return {"precision": good / claims if claims else 1.0,
            "recall": found / expected if expected else 1.0}


def _rate(num: int, den: int) -> dict:
    return {"value": num / den if den else 1.0, "pass": meets_rate(num, den)}


# ═══════════════════════════════════════════════════════════════════
# Ingest
# ═══════════════════════════════════════════════════════════════════


@contextlib.contextmanager
def pinned_settings() -> Iterator[None]:
    """While evaluate runs: Python 3.12 on Linux (spec §8.1), no interpreter
    override, no units manifest, no provisioning flag, no PEER_REPOS, and the
    fixtures' ground_truth/ directories left unscanned."""
    pinned = {"PY_LSP_PYTHON_VERSION": PYTHON_VERSION, "PY_LSP_PLATFORM": PLATFORM,
              "PY_ENV_INTERPRETER": None, "PY_ENV_UNITS": None, "PY_ENV_PROVISION": False,
              "PEER_REPOS": None, "SKIP_DIRS": config.SKIP_DIRS | {"ground_truth"}}
    saved = {k: getattr(config, k) for k in pinned}
    try:
        for k, v in pinned.items():
            setattr(config, k, v)
        yield
    finally:
        for k, v in saved.items():
            setattr(config, k, v)


def _use_empty_envs(data: pipeline.PipelineData, out_dir: str) -> None:
    """No-env mode: every unit gets the synthesized empty environment (spec §3.5)."""
    from .py_envs import make_empty_env

    empty = make_empty_env(os.path.join(out_dir, "lsp"), PYTHON_VERSION)
    for unit in data.discovery.units:
        data.discovery.envs[unit.key] = empty


def _provision(data: pipeline.PipelineData, peers: list[Peer], env_root: str,
               printer=print) -> dict[str, list[dict]]:
    """Env mode: sub-plan 14's provisioning under `env_root` (kept between runs, so
    environments are reused while their pins are unchanged), then the wheels of
    each unit and its in-repo dependencies (spec §3.7 evaluate-only step). A unit
    whose wheel cannot be built is recorded and skipped; the run continues."""
    from . import py_provision
    from .py_units import dependency_closure

    disc = data.discovery
    failures = {k: list(v) for k, v in
                py_provision.provision_envs(disc, peers, env_root, printer=printer).items()}
    wheels_dir = os.path.join(disc.repo_root, "_wheels")
    by_key: dict[str, str] = {}
    for unit in disc.units:
        try:
            built = py_provision.build_fixture_wheels(disc.repo_root, [unit], wheels_dir)
        except RuntimeError as exc:
            failures.setdefault(unit.key, []).append({"requirement": f"wheel:{unit.key}",
                                                      "reason": str(exc)})
            continue
        by_key.update((normalize_dist(os.path.basename(w).split("-")[0]), w) for w in built)
    closure = dependency_closure(disc.units)
    for unit in disc.units:
        keys = dict.fromkeys((unit.key, *closure.get(unit.key, ())))
        mine = [by_key[k] for k in keys if k in by_key]
        failures.setdefault(unit.key, []).extend(
            py_provision.install_wheels(disc.envs[unit.key], mine))
    for key, failed in sorted(failures.items()):
        for f in failed:
            printer(f"  [evaluate] {data.repo}/{key}: not installed: {f}")
    return failures


def _ingest(name: str, root: str, out_dir: str, *, peers: list[Peer], env_mode: bool,
            env_root: str = "", printer=print) -> dict:
    """Phases 1, 1.5, envs, 1.6, node and edge rows for one repo, with
    OUTPUT_DIR pointed at its eval directory; env mode provisions under env_root."""
    saved = config.OUTPUT_DIR
    config.OUTPUT_DIR = out_dir
    try:
        data = pipeline.PipelineData(target_dir=root)
        data.repo = name
        data.peers = list(peers)
        data.provision = False
        pipeline.phase1_scan(data)
        pipeline.phase1b_treesitter_entities(data)
        failures = _provision(data, peers, env_root, printer) if env_mode else {}
        if not env_mode:
            _use_empty_envs(data, out_dir)
        pipeline.phase1c_lsp_resolution(data)
        built = pipeline.build_node_rows(data)
        for key, value in built.items():
            if key.endswith("_id_map"):
                setattr(data, key, value)
        derived = pipeline.derive_edge_rows(data)
        pipeline._write_graph_meta(data)
    finally:
        config.OUTPUT_DIR = saved
    return {"data": data, "built": built, "derived": derived, "provision_failures": failures}


# ═══════════════════════════════════════════════════════════════════
# Fixture runner + report
# ═══════════════════════════════════════════════════════════════════


def _short(t: dict | None) -> dict | None:
    if not t:
        return None
    return {"fq": fq(t["module"], t["qualname"]), "distribution": t["unit"],
            "kind": t.get("kind"), "file": t.get("file")}


def compact_records(recs: list[dict]) -> dict:
    """The `got` side of a miss: each record at the site, targets in the manifest's shape."""
    return {"records": [{"status": r["status"], "via": r.get("via"),
                         "target": _short(r.get("target")),
                         "static_target": _short(r.get("static_target")),
                         "external": r.get("external"),
                         "candidates": [_short(c) for c in r.get("candidates", [])],
                         "reason": r.get("reason")} for r in recs]}


def describe_expect(expect: dict) -> str:
    want = expect["status"]
    if expect.get("targets"):
        return f"{want} " + ", ".join(f"{t['fq']}@{t['distribution']}" for t in expect["targets"])
    if want == "external":
        return f"external {_want_dist(expect)}"
    if want == "ambiguous":
        return f"ambiguous[{len(expect.get('candidates') or [])}]"
    return want


def describe_got(got: dict) -> str:
    parts = []
    for r in got["records"]:
        text = r["status"]
        if r["target"]:
            text += f" {r['target']['fq']}@{r['target']['distribution']}"
        elif r["status"] == "external":
            text += f" {(r['external'] or {}).get('dist')}"
        if r["candidates"]:
            text += f" [{len(r['candidates'])} candidates]"
        if r["reason"]:
            text += f" ({r['reason']})"
        parts.append(text)
    return "; ".join(parts) or "(no record at site)"


def evaluate_fixture(fixture: str, repo_root: str, *, env_mode: bool, printer=print,
                     dump_edges: bool = False) -> dict:
    """Ingest and score one fixture; returns the report of master C6 (or an error report)."""
    from . import crossref

    mode = "env" if env_mode else "no-env"
    fixture_dir = os.path.join(repo_root, "test_codes", fixture)
    manifest_path = os.path.join(fixture_dir, "ground_truth", "manifest.json")
    if not os.path.isfile(manifest_path):
        return {"fixture": fixture, "mode": mode, "pass": False,
                "error": f"manifest.json not found: {manifest_path}",
                "hint": f"uv run --python 3.12 python test_codes/_gt/generate_manifest.py test_codes/{fixture}"}
    if env_mode and shutil.which("uv") is None:
        return {"fixture": fixture, "mode": mode, "pass": False,
                "error": "uv not found on PATH (evaluate --env provisions with uv)",
                "hint": "install uv 0.11.x, or run evaluate without --env"}
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    dirs = repo_dirs(manifest)
    eval_dir = os.path.abspath(os.path.join(config.OUTPUT_DIR, f"eval_{fixture}"
                                            + ("_env" if env_mode else "")))
    shutil.rmtree(eval_dir, ignore_errors=True)
    os.makedirs(eval_dir)
    roots = {name: os.path.normpath(os.path.join(fixture_dir, d)) for name, d in dirs.items()}
    runs: dict[str, dict] = {}
    with pinned_settings():
        peers = ({name: crossref.build_peer(name, root) for name, root in roots.items()}
                 if len(roots) > 1 else {})
        for name, root in roots.items():
            runs[name] = _ingest(name, root, os.path.join(eval_dir, "repos", name),
                                 peers=[p for n, p in peers.items() if n != name],
                                 env_mode=env_mode,
                                 env_root=os.path.join(os.path.abspath(config.OUTPUT_DIR),
                                                       "eval_envs", fixture, name),
                                 printer=printer)
    cross = (crossref.derive_cross_repo(crossref.discover_repos(eval_dir, printer), printer)
             if len(roots) > 1 else None)

    artifacts = {name: run["data"].resolutions for name, run in runs.items()}
    dropped = frozenset((d["repo"], d["source"]) for d in (cross or {}).get("drops", []))
    records = fixture_records(artifacts, dirs, dropped)
    view = build_view([(dirs[name], run["built"], run["derived"]) for name, run in runs.items()])
    node_counts = Counter({fqn: len(ids) for fqn, ids in view["methods_by_fq"].items()})
    node_counts.update({fqn: len(ids) for fqn, ids in view["classes_by_fq"].items()})
    results, misses = [], []
    for case in manifest["cases"]:
        recs = records_at(case, records)
        verdict = score_case(case, records, node_counts=node_counts)
        results.append({"category": case["category"], "verdict": verdict,
                        "edges": _edge_counts(case["expect"], recs, node_counts)})
        if verdict != "correct":
            misses.append({"id": case["id"], "verdict": verdict, "expected": case["expect"],
                           "got": compact_records(recs)})
    counts = Counter(r["verdict"] for r in results)
    metrics = METRICS.get(fixture, ())
    report: dict[str, Any] = {
        "fixture": fixture, "mode": mode, "cases": len(results),
        "verdicts": {v: counts[v] for v in VERDICTS},
        "completeness": {"value": counts["correct"] + counts["alternate"],
                         "required": completeness_min(len(results))},
        "node_coverage": _rate(*node_coverage(manifest.get("decl_pins", []), view))
        if "node_coverage" in metrics else None,
        "edge_rate": _rate(*edge_rate(artifacts)) if "edge_rate" in metrics else None,
        "qa": _qa(fixture_dir, view) if "qa" in metrics else None,
        "cross_repo": None,
        "per_category": per_category(results),
        "edges": edge_precision_recall(results),
        "misses": misses,
    }
    report["completeness"]["pass"] = report["completeness"]["value"] >= report["completeness"]["required"]
    if "cross_repo" in metrics:
        labels: dict[str, str] = {}
        for name, run in runs.items():
            labels.update(node_labels(name, run["data"].extracted_entities))
        report["cross_repo"] = cross_repo_check(manifest.get("cross_repo_edges", []),
                                                cross or {}, labels)
    gated = [report[m] for m in ("node_coverage", "edge_rate", "qa", "cross_repo") if report[m]]
    report["pass"] = (counts["wrong"] == 0 and report["completeness"]["pass"]
                      and all(m["pass"] for m in gated))
    if env_mode:
        report["provision_failures"] = {name: run["provision_failures"] for name, run in runs.items()}
    if dump_edges:
        dump = {name: run["derived"]["rows"] for name, run in runs.items()}
        if cross is not None:
            dump["crossref"] = cross
        report["edges_path"] = os.path.join(eval_dir, "edges.json")
        with open(report["edges_path"], "w", encoding="utf-8") as f:
            json.dump(dump, f, ensure_ascii=True, indent=1)
    return report


def _qa(fixture_dir: str, view: dict) -> dict:
    """QA rate over ground_truth/qa_questions.json; a missing file fails the gate."""
    path = os.path.join(fixture_dir, "ground_truth", "qa_questions.json")
    if not os.path.isfile(path):
        return {"value": 0.0, "pass": False, "misses": []}
    with open(path, "r", encoding="utf-8") as f:
        questions = json.load(f).get("questions", [])
    misses = []
    for q in questions:
        ok, actual = answer_question(q, view)
        if not ok:
            misses.append({"id": q.get("id"), "question": q.get("question"), "actual": actual})
    return {**_rate(len(questions) - len(misses), len(questions)), "misses": misses}


def print_report(report: dict, printer=print, *, quiet_misses: bool = False) -> bool:
    """Print one fixture report; returns report["pass"]."""
    if "error" in report:
        printer(f"  ERROR [{report['fixture']}, {report['mode']}]: {report['error']}")
        if report.get("hint"):
            printer(f"  HINT:  {report['hint']}")
        return False
    mark = lambda ok: "[PASS]" if ok else "[FAIL]"
    v, c = report["verdicts"], report["completeness"]
    printer("=" * 70)
    printer(f"  EVALUATE — {report['fixture']}  (mode: {report['mode']})")
    printer("=" * 70)
    printer(f"  Cases: {report['cases']}  correct {v['correct']}  alternate {v['alternate']}  "
            f"wrong {v['wrong']}  unanswered {v['unanswered']}")
    printer(f"  {mark(v['wrong'] == 0)} Zero wrong     : {v['wrong']} wrong")
    printer(f"  {mark(c['pass'])} Completeness   : {c['value']}/{report['cases']} "
            f"(need >= {c['required']})")
    for key, label in (("node_coverage", "Node coverage  "), ("edge_rate", "Edge rate      "),
                       ("qa", "QA             ")):
        if report[key] is not None:
            printer(f"  {mark(report[key]['pass'])} {label}: {report[key]['value']:.3f} "
                    f"(need >= 0.85)")
    if report["cross_repo"] is not None:
        x = report["cross_repo"]
        printer(f"  {mark(x['pass'])} Cross-repo set : {x['actual']} actual / "
                f"{x['expected']} expected")
    printer(f"  Edges: precision {report['edges']['precision']:.3f}  "
            f"recall {report['edges']['recall']:.3f}")
    printer("  ── per category ──")
    printer(f"    {'category':<10} {'total':>5} {'complete':>8} {'sound':>5}")
    for cat, row in sorted(report["per_category"].items()):
        printer(f"    {cat:<10} {row['total']:>5} {row['complete']:>8} {row['sound']:>5}")
    for m in report["misses"]:
        if m["verdict"] == "wrong":
            printer(f"  WRONG {m['id']}: expected {describe_expect(m['expected'])}; "
                    f"got {describe_got(m['got'])}")
    if not quiet_misses:
        rest = [m for m in report["misses"] if m["verdict"] != "wrong"]
        if rest:
            printer("  ── misses ──")
            for m in rest:
                printer(f"    {m['id']:<10} {m['verdict']:<10} expected "
                        f"{describe_expect(m['expected'])}; got {describe_got(m['got'])}")
        for q in (report["qa"] or {}).get("misses", []):
            printer(f"  QA miss {q['id']}: {q['question']} -> {q['actual']}")
        if report["cross_repo"] is not None:
            for e in report["cross_repo"]["missing"]:
                printer(f"  missing cross-repo edge: {e}")
            for e in report["cross_repo"]["extra"]:
                printer(f"  extra cross-repo edge: {e}")
    if report.get("edges_path"):
        printer(f"  Edges written to {report['edges_path']}")
    printer(f"  RESULT: {'PASS' if report['pass'] else 'FAIL'}")
    return report["pass"]


def run_evaluation(fixtures: list[str], repo_root: str, *, env_mode: bool = False, printer=print,
                   dump_edges: bool = False, quiet_misses: bool = False) -> bool:
    """Evaluate every fixture in one mode; True when all of them pass their gates."""
    ok = True
    for fixture in fixtures:
        report = evaluate_fixture(fixture, repo_root, env_mode=env_mode, printer=printer,
                                  dump_edges=dump_edges)
        ok = print_report(report, printer, quiet_misses=quiet_misses) and ok
    return ok
