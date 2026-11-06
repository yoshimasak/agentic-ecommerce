"""Entry point: python -m graph_generator <command> [args]

Commands:
    init                        Interactive .env setup
    setup spanner               Create Spanner instance + database + tables + graph

    analyze <target_dir>        Run full pipeline: docs + graph (Phases 1-10)
    generate wiki <target_dir>  Generate documentation only (Phases 1-6)
    generate graph <target_dir> Generate the Spanner graph (Phases 1, 1.5, 1.6, 1.7, 8-10)
                                (analyze and generate graph take --revision SHA: ingest
                                the commit as the snapshot repo <repo>@<first 12 hex>)

    validate                    Validate Spanner graph data
    forget <repo> [--yes]       Delete one repo's nodes and the edges that touch them
    history <target_dir>        Commits, the code they changed and pull requests, from git
                                (--rev, --max-commits; --indexed SHA marks its snapshot complete;
                                with GITHUB_TOKEN also the GitHub API, --github OWNER/NAME)
    crossref [--dry-run]        Cross-repo edges, after every repo is ingested
    evaluate [--fixture NAME]   No-GCP regression gate on test_codes/
    skill [--check]             Render the gql skill's schema parts, copy skills to .agents/
"""

import argparse
import asyncio
import contextlib
import dataclasses
import json
import os
import pickle
import sys
import time

from .pipeline import (
    PipelineData, _get_spanner_db, _load_summaries_from_disk, phase1_scan,
    phase1b_treesitter_entities, run_docs_pipeline, run_graph_pipeline,
)
from .py_model import Peer, snapshot_name
from . import config

EVAL_FIXTURES = ("iryo-kanri-system", "py_layouts", "multi_repo")


def _print_timing_report(data, total_elapsed: float):
    """Print timing report and statistics."""
    print("\n" + "=" * 70)
    print("  TIMING REPORT")
    print("=" * 70)

    phase_order = [
        ("phase1_scan", "Phase 1: File Scanning"),
        ("phase1b_treesitter", "Phase 1.5: Tree-sitter Entities"),
        ("phase1c_lsp_resolution", "Phase 1.6: pyright Resolution"),
        ("phase1d_frameworks", "Phase 1.7: Framework Layer"),
        ("phase2_file_summaries", "Phase 2: File Summaries"),
        ("phase3_dir_summaries", "Phase 3: Dir Summaries"),
        ("phase4_topics", "Phase 4: Topic Extraction"),
        ("phase5_topic_summaries", "Phase 5: Topic Summaries"),
        ("phase6_index", "Phase 6: Index Assembly"),
        ("phase8_write_nodes", "Phase 8: Write Graph Nodes"),
        ("phase9_write_edges", "Phase 9: Write Graph Edges"),
        ("phase10_embeddings", "Phase 10: Generate Embeddings"),
    ]

    for key, label in phase_order:
        if key in data.timings:
            t = data.timings[key]
            mins = int(t // 60)
            secs = t % 60
            if mins > 0:
                print(f"  {label:<35} {mins}m {secs:05.2f}s")
            else:
                print(f"  {label:<35} {secs:.2f}s")

    print("  " + "-" * 45)
    total_mins = int(total_elapsed // 60)
    total_secs = total_elapsed % 60
    if total_mins > 0:
        print(f"  {'TOTAL':<35} {total_mins}m {total_secs:05.2f}s")
    else:
        print(f"  {'TOTAL':<35} {total_secs:.2f}s")
    print("=" * 70)

    print(f"\n  Files summarized:    {len(data.file_summaries)}")
    print(f"  Dirs summarized:     {len(data.dir_summaries)}")
    print(f"  Topics extracted:    {len(data.topics)}")
    print(f"  Entities extracted:  {len(data.extracted_entities)}")
    print(f"  Graph nodes:         files={len(data.file_id_map)}, classes={len(data.class_id_map)}, methods={len(data.method_id_map)}")
    print(f"  Graph modules:       {len(data.module_id_map)}, dirs={len(data.dir_id_map)}")

    # Save timing report
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    os.makedirs(out_root, exist_ok=True)
    report = {
        "target_dir": data.target_dir,
        "model": config.MODEL,
        "concurrency": config.GEMINI_CONCURRENCY,
        "total_seconds": total_elapsed,
        "timings": data.timings,
        "statistics": {
            "files_summarized": len(data.file_summaries),
            "dirs_summarized": len(data.dir_summaries),
            "topics_extracted": len(data.topics),
            "entities_extracted": len(data.extracted_entities),
            "graph_files": len(data.file_id_map),
            "graph_classes": len(data.class_id_map),
            "graph_methods": len(data.method_id_map),
            "graph_modules": len(data.module_id_map),
            "graph_dirs": len(data.dir_id_map),
        },
    }
    report_path = os.path.join(out_root, "timing_report.json")
    with open(report_path, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\n  Timing report saved: {report_path}")


def _pipeline_data_path() -> str:
    return os.path.join(os.getcwd(), config.OUTPUT_DIR, "pipeline_data.pkl")


def _save_pipeline_data(data: PipelineData):
    path = _pipeline_data_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        pickle.dump(data, f)
    print(f"  Pipeline data saved: {path}")


def _load_pipeline_data(target_dir: str, repo: str) -> PipelineData | None:
    """The pickle a `generate wiki` run left in this repo's output dir.

    Ignored (None) when it cannot be read, is not PipelineData, or belongs to
    another target directory or repo. Phases 1 and 1.5 still run afterwards,
    so files edited since the pickle was written are re-extracted (spec §2.6).
    """
    path = _pipeline_data_path()
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as f:
            data = pickle.load(f)
    except Exception as e:
        print(f"  Ignoring unreadable pipeline data ({type(e).__name__}): {path}")
        return None
    if not isinstance(data, PipelineData):
        print(f"  Ignoring pipeline data of type {type(data).__name__}: {path}")
        return None
    # Pickle restores __dict__ only — a pkl written by an older version lacks
    # fields added since. Backfill dataclass defaults.
    for f in dataclasses.fields(PipelineData):
        if not hasattr(data, f.name):
            if f.default is not dataclasses.MISSING:
                setattr(data, f.name, f.default)
            elif f.default_factory is not dataclasses.MISSING:  # type: ignore[misc]
                setattr(data, f.name, f.default_factory())
    if (os.path.realpath(data.target_dir) != os.path.realpath(target_dir)
            or (data.repo and data.repo != repo)):
        print(f"  Ignoring pipeline data of {data.target_dir} (repo {data.repo!r}); "
              f"this run is {target_dir} (repo {repo!r})")
        return None
    return data


def _project_label() -> str:
    """GOOGLE_CLOUD_PROJECT, else the ADC / gcloud default project as resolved
    by google.auth. There is no hardcoded default (master Global Constraints)."""
    if config.GCP_PROJECT:
        return config.GCP_PROJECT
    try:
        import google.auth
        _credentials, project = google.auth.default()
    except Exception:
        project = None
    return f"{project} (ADC / gcloud default)" if project else "ADC / gcloud default (unresolved)"


def _check_config():
    """Print the GCP project this run uses. GOOGLE_CLOUD_PROJECT has no default:
    when it is unset, the Google client libraries use the ADC / gcloud project."""
    print(f"  Project:     {_project_label()}")


def cmd_init(args):
    """Interactive setup — generate .env from template."""
    env_path = os.path.join(os.getcwd(), ".env")

    if os.path.exists(env_path) and not getattr(args, "force", False):
        print(f".env already exists at {env_path}")
        print("  Use --force to overwrite")
        return

    print("=" * 60)
    print("  CodeDoc Setup")
    print("=" * 60)

    project = input(f"  GCP Project ID [{_project_label()}]: ").strip()
    project = project or config.GCP_PROJECT or ""

    instance = input(f"  Spanner Instance [{config.SPANNER_INSTANCE}]: ").strip()
    instance = instance or config.SPANNER_INSTANCE

    database = input(f"  Spanner Database [{config.SPANNER_DATABASE}]: ").strip()
    database = database or config.SPANNER_DATABASE

    lines = [
        "# CodeDoc Configuration (auto-generated by 'init')",
        f"GOOGLE_CLOUD_PROJECT={project}" if project else
        "# GOOGLE_CLOUD_PROJECT=  (unset: the ADC / gcloud default project is used)",
        "GOOGLE_GENAI_USE_VERTEXAI=true",
        "",
        f"SPANNER_INSTANCE={instance}",
        f"SPANNER_DATABASE={database}",
        "",
        "# Uncomment to fix SSL issues on GCE:",
        "# GCE_METADATA_MTLS_MODE=none",
    ]

    with open(env_path, "w") as f:
        f.write("\n".join(lines) + "\n")

    print(f"\n  .env written to {env_path}")
    print(f"  You can now run: python -m graph_generator analyze <dir>")


def _print_banner(label: str, target_dir: str):
    print("=" * 70)
    print(f"  CodeDoc — {label}")
    print("=" * 70)
    print(f"  Target:      {os.path.abspath(target_dir)}")
    print(f"  Model:       {config.MODEL}")
    print(f"  Concurrency: {config.GEMINI_CONCURRENCY}")
    print(f"  Output:      {config.OUTPUT_DIR}")
    print("=" * 70)


# ── Peers and provisioning (spec §7.2, §3.7) ──────────────────────

def _peers_for(repo: str, target_dir: str, args) -> list[Peer]:
    """Peers of one repo (spec §7.2): every other --repos entry under its manifest
    name, then --peer values, then PEER_REPOS (os.pathsep-separated), each with
    its units discovered from files (crossref.build_peer).

    `[name=]path`; the name defaults to the directory name as given (a path
    reached through a link keeps the link's name, as repo names do) and must
    equal the name that repo is, or will be, ingested under (crossref finds nodes
    by it). A leading part holding a path separator belongs to the path. These
    stop the run: a name given for two paths (duplicate manifest names
    included), one path under two names, a --peer or PEER_REPOS entry that is
    the repo being ingested (under any name), an empty path, a missing directory.
    The repo's own --repos entry is skipped.
    """
    from .crossref import build_peer

    specs = ([(n, p, True) for n, p in _load_repos_manifest(args.repos)]
             if getattr(args, "repos", None) else [])
    raw = list(getattr(args, "peer", None) or [])
    if config.PEER_REPOS:
        raw += config.PEER_REPOS.split(os.pathsep)
    for spec in (s.strip() for s in raw):
        if spec:
            name, sep, path = spec.partition("=")
            if not sep or "/" in name or os.sep in name:
                name, path = "", spec
            specs.append((name.strip(), path.strip(), False))
    own = os.path.realpath(target_dir)
    roots: dict[str, str] = {}
    names: dict[str, str] = {}
    try:
        for name, path, listed in specs:
            if not path:
                raise ValueError(f"peer {name or '?'!r} has no path")
            given = os.path.abspath(os.path.expanduser(path))
            root = os.path.realpath(given)
            name = name or os.path.basename(given.rstrip(os.sep))
            if root == own and not listed:
                raise ValueError(f"peer {name!r} is the repo being ingested ({target_dir})")
            if roots.setdefault(name, root) != root:
                raise ValueError(f"peer name {name!r} names two paths: {roots[name]} and {root}")
            if names.setdefault(root, name) != name:
                raise ValueError(f"{root} is given under two names: {names[root]!r} and {name!r}")
        if roots.get(repo, own) != own:
            raise ValueError(f"peer name {repo!r} is the repo being ingested ({target_dir})")
        return [build_peer(name, root) for name, root in roots.items() if root != own]
    except ValueError as exc:
        print(f"Error: {exc}")
        sys.exit(1)


def _provision_from_args(args) -> bool:
    """--provision-env, or PY_ENV_PROVISION=1."""
    return bool(getattr(args, "provision_env", False)) or config.PY_ENV_PROVISION


# ── Multi-repo helpers ────────────────────────────────────────────

def _resolve_repo_name(target_dir, args) -> str:
    """Repo name for a target: --repo-name if given, else the dir basename."""
    name = getattr(args, "repo_name", None)
    if name:
        return name
    return os.path.basename(os.path.abspath(target_dir).rstrip(os.sep)) or "repo"


@contextlib.contextmanager
def _repo_output_dir(repo):
    """Isolate a repo's checkpoints/outputs under OUTPUT_DIR/repos/<repo> so
    repos ingested into the same graph never clobber each other's state."""
    base = config.OUTPUT_DIR
    config.OUTPUT_DIR = os.path.join(base, "repos", repo)
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    try:
        yield
    finally:
        config.OUTPUT_DIR = base


def _load_repos_manifest(path):
    """Parse a --repos manifest: a JSON list of {name?, path} (bare path
    strings also accepted). Returns [(name, abs_path)]."""
    with open(path, "r", encoding="utf-8") as f:
        entries = json.load(f)
    out = []
    for e in entries:
        p = e if isinstance(e, str) else e["path"]
        name = None if isinstance(e, str) else e.get("name")
        p_abs = os.path.abspath(p)
        out.append((name or os.path.basename(p_abs.rstrip(os.sep)) or "repo", p_abs))
    return out


def _iter_repos(args):
    """Yield (repo_name, abs_path) for a command — either the single
    positional target or each entry of a --repos manifest. With --revision SHA
    (analyze, generate graph) the one target is ingested as the snapshot repo
    snapshot_name(<repo name>, SHA), so its outputs go to repos/<repo>@<sha12>/."""
    revision = getattr(args, "revision", None)
    if getattr(args, "repos", None):
        if revision is not None:
            print("Error: --revision takes one target directory, not --repos")
            sys.exit(1)
        yield from _load_repos_manifest(args.repos)
        return
    target = getattr(args, "target_dir", None)
    if not target:
        print("Error: provide a target directory, or --repos <manifest.json>")
        sys.exit(1)
    repo = _resolve_repo_name(target, args)
    if revision is not None:
        try:
            repo = snapshot_name(repo, revision)
        except ValueError:
            print("Error: --revision needs a full 40-character lower-case commit SHA")
            sys.exit(1)
    yield repo, os.path.abspath(target)


def cmd_docs(args):
    """Run docs generation pipeline only (Phases 1-6), per repo."""
    _check_config()
    for repo, target_dir in _iter_repos(args):
        if not os.path.isdir(target_dir):
            print(f"Error: Directory not found: {target_dir}")
            sys.exit(1)
        with _repo_output_dir(repo):
            _print_banner(f"Docs Generation (repo: {repo})", target_dir)
            total_start = time.perf_counter()
            data = asyncio.run(run_docs_pipeline(target_dir, repo=repo))
            _print_timing_report(data, time.perf_counter() - total_start)
            _save_pipeline_data(data)  # for a later `generate graph`


def cmd_graph(args):
    """Run the graph track (Phases 1, 1.5, 1.6, 1.7, 8-10), per repo.

    A pickle from `generate wiki` supplies summaries and topics. Phases 1 and
    1.5 always run, so edited files are re-extracted before resolution.
    """
    _check_config()
    provision = _provision_from_args(args)
    for repo, target_dir in _iter_repos(args):
        if not os.path.isdir(target_dir):
            print(f"Error: Directory not found: {target_dir}")
            sys.exit(1)
        peers = _peers_for(repo, target_dir, args)
        with _repo_output_dir(repo):
            print("=" * 70)
            print("  CodeDoc — Graph Generation")
            print("=" * 70)
            print(f"  Repo:     {repo}")
            print(f"  Target:   {target_dir}")
            print(f"  Spanner:  {config.SPANNER_INSTANCE}/{config.SPANNER_DATABASE}")
            print("=" * 70)

            total_start = time.perf_counter()
            data = _load_pipeline_data(target_dir, repo)
            if data is not None:
                print(f"  Loaded saved pipeline data ({len(data.file_summaries)} summaries)")
            else:
                print("  No saved pipeline data — scanning")
                data = PipelineData(target_dir=target_dir, repo=repo)
            data.peers, data.provision = peers, provision
            phase1_scan(data)
            phase1b_treesitter_entities(data)
            _load_summaries_from_disk(data)

            print()
            run_graph_pipeline(data)
            _print_timing_report(data, time.perf_counter() - total_start)


def cmd_analyze(args):
    """Run full pipeline (docs + graph) for each repo, into the shared graph."""
    _check_config()
    provision = _provision_from_args(args)
    for repo, target_dir in _iter_repos(args):
        if not os.path.isdir(target_dir):
            print(f"Error: Directory not found: {target_dir}")
            sys.exit(1)
        peers = _peers_for(repo, target_dir, args)  # before any Gemini call
        with _repo_output_dir(repo):
            _print_banner(f"Full Pipeline (repo: {repo})", target_dir)
            total_start = time.perf_counter()
            data = asyncio.run(run_docs_pipeline(target_dir, repo=repo))
            data.peers, data.provision = peers, provision
            _save_pipeline_data(data)
            run_graph_pipeline(data)
            _print_timing_report(data, time.perf_counter() - total_start)


def cmd_setup_spanner(args):
    """Create Spanner instance, database, tables, and property graph."""
    _check_config()
    from .setup_spanner_graph import create_instance, create_database, verify

    project = config.GCP_PROJECT
    instance = getattr(args, "instance", None) or config.SPANNER_INSTANCE
    database = getattr(args, "database", None) or config.SPANNER_DATABASE
    region = getattr(args, "region", None) or "asia-northeast1"

    print("=" * 60)
    print("  Setup Spanner Graph")
    print("=" * 60)
    print(f"  Project:  {_project_label()}")
    print(f"  Instance: {instance}")
    print(f"  Database: {database}")
    print(f"  Region:   {region}")
    print("=" * 60)

    if not getattr(args, "skip_instance", False):
        print("\nStep 1: Creating Spanner instance...")
        create_instance(project, instance, region)
    else:
        print("\nStep 1: Skipping instance creation (--skip-instance)")

    print("\nStep 2: Creating database + tables + property graph...")
    create_database(project, instance, database)

    print("\nStep 3: Verifying...")
    verify(project, instance, database)
    print("\nSpanner setup complete.")


def cmd_crossref(args):
    """Derive + write cross-repo dependency edges and print the coupling matrix."""
    _check_config()
    from .crossref import run_crossref
    print("=" * 70)
    print("  CodeDoc — Cross-Repository Analysis")
    print("=" * 70)
    run_crossref(printer=print, write=not getattr(args, "dry_run", False))
    print("=" * 70)


def cmd_evaluate(args):
    """Score the resolver against the committed fixtures (local, no GCP)."""
    from .evaluate import FIXTURES, run_evaluation

    fixtures = list(FIXTURES) if args.fixture == "all" else [args.fixture]
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ok = run_evaluation(fixtures, repo_root, env_mode=getattr(args, "env", False),
                        dump_edges=getattr(args, "dump_edges", False),
                        quiet_misses=getattr(args, "quiet_misses", False))
    sys.exit(0 if ok else 1)


def cmd_skill(args):
    """Render the gql skill's schema reference and facts block, then copy every skill
    folder to .agents/skills/ (local, no GCP)."""
    from .skill import skill_command
    sys.exit(skill_command(check=getattr(args, "check", False)))


def cmd_forget(args):
    """Delete one repo's nodes and every edge that touches them, after showing the
    counts and asking on stdin unless --yes (setup_spanner_graph.forget_repo).
    Exits 1 when the deletion was not confirmed. Local outputs are kept."""
    from .setup_spanner_graph import forget_repo

    _check_config()
    print(f"  Spanner:     {config.SPANNER_INSTANCE}/{config.SPANNER_DATABASE}")
    if not forget_repo(_get_spanner_db(), args.repo, confirm=args.yes, ask=input):
        sys.exit(1)
    local = os.path.join(config.OUTPUT_DIR, "repos", args.repo)
    print(f"  Before ingesting {args.repo!r} again, delete {local}: its graph_checkpoint.json "
          "can make Phases 8-10 skip their writes.")


def cmd_history(args):
    """Write the history layer of one git checkout (history.run_history). A HistoryError (a
    shallow clone, a failing git command, an --indexed SHA that was not walked, a --github
    that is not OWNER/NAME) exits 2 before anything is written. A GitHub API that cannot be
    used is no error: one warning, and git's rows alone."""
    from .history import HistoryError, run_history

    _check_config()
    repo = _resolve_repo_name(args.target_dir, args)
    print(f"  Spanner:     {config.SPANNER_INSTANCE}/{config.SPANNER_DATABASE}")
    print(f"  Repo:        {repo}")
    try:
        run_history(args.target_dir, repo=repo, rev=args.rev, max_commits=args.max_commits,
                    indexed=args.indexed, github=args.github)
    except HistoryError as exc:
        print(f"Error: {exc}")
        sys.exit(2)


def cmd_validate(args):
    """Validate Spanner graph data: row counts, nodes per repo, orphan edges and
    cross-repo coupling. Every table comes from NODE_SPEC / EDGE_SPEC."""
    from .setup_spanner_graph import EDGE_TABLES, NODE_TABLES, cross_repo_tables, orphan_checks

    db = _get_spanner_db()
    print("=" * 70)
    print("  GRAPH VALIDATION")
    print("=" * 70)
    _check_config()

    for table in NODE_TABLES + EDGE_TABLES:
        with db.snapshot() as snap:
            rows = list(snap.execute_sql(f"SELECT COUNT(*) FROM {table}"))
            count = rows[0][0] if rows else 0
            print(f"  {table:<25} {count:>10,}")

    # Per-repo node counts — surfaces an accidental cross-repo merge (a repo
    # missing, or two repos sharing a name) at a glance.
    print("\n  Nodes by repo:")
    for table in NODE_TABLES:
        with db.snapshot() as snap:
            rows = list(snap.execute_sql(
                f"SELECT repo, COUNT(*) AS n FROM {table} GROUP BY repo ORDER BY repo"))
            if rows:
                summary = ", ".join(f"{r[0] or '(none)'}={r[1]:,}" for r in rows)
                print(f"  {table:<25} {summary}")

    # Both endpoints of every edge must be a node (upserts never delete rows,
    # so renamed or deleted code can leave orphans behind).
    print("\n  Orphan checks:")
    for label, query in orphan_checks():
        with db.snapshot() as snap:
            rows = list(snap.execute_sql(query))
            count = rows[0][0] if rows else 0
            status = "OK" if count == 0 else f"WARNING: {count} orphans"
            print(f"  {label:<45} {status}")

    print("\n  Cross-repo coupling:")
    coupling: dict[tuple[str, str], dict[str, int]] = {}
    for table in cross_repo_tables():
        with db.snapshot() as snap:
            for row in snap.execute_sql(
                    f"SELECT source_repo, target_repo, COUNT(*) FROM {table} "
                    "GROUP BY source_repo, target_repo"):
                if len(row) >= 3:
                    coupling.setdefault((row[0], row[1]), {})[table] = row[2]
    if coupling:
        for (src, tgt) in sorted(coupling):
            counts = ", ".join(f"{t}={n}" for t, n in sorted(coupling[(src, tgt)].items()))
            print(f"    {src} → {tgt} :  {counts}")
    else:
        print("    (none — run `crossref` after ingesting 2+ repos)")

    print("=" * 70)


def main():
    parser = argparse.ArgumentParser(
        prog="python -m graph_generator",
        description="CodeDoc (Python): documentation and a code graph for Python 3 repositories",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    def _add_repo_flags(p, revision=False):
        # target_dir optional so a run can be driven entirely by --repos manifest
        p.add_argument("target_dir", nargs="?", help="Source code directory (one repo)")
        p.add_argument("--repo-name", help="Repository name in the graph (default: dir basename)")
        p.add_argument("--repos", metavar="MANIFEST",
                       help="JSON manifest of repos [{name?, path}] to ingest into the same graph")
        if revision:
            p.add_argument("--revision", metavar="SHA",
                           help="Ingest target_dir as the snapshot of this commit, repo "
                                "<repo name>@<first 12 hex of SHA> (a full 40-character "
                                "lower-case SHA; one target directory, not --repos)")

    def _add_resolution_flags(p):
        p.add_argument("--peer", action="append", default=[], metavar="[NAME=]PATH",
                       help="Peer repo whose import roots Phase 1.6 may resolve into "
                            "(repeatable; NAME defaults to the directory name)")
        p.add_argument("--provision-env", action="store_true",
                       help="Install third-party wheels with uv before resolution "
                            "(same as PY_ENV_PROVISION=1)")

    # init
    p_init = subparsers.add_parser("init", help="Setup: generate .env configuration")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing .env")

    # analyze — full pipeline
    p = subparsers.add_parser("analyze", help="Run full pipeline: docs + graph (Phases 1-10)")
    _add_repo_flags(p, revision=True)
    _add_resolution_flags(p)

    # generate — subcommands
    p_gen = subparsers.add_parser("generate", help="Generate docs or graph")
    gen_sub = p_gen.add_subparsers(dest="gen_command")
    p_gw = gen_sub.add_parser("wiki", help="Generate documentation (Phases 1-6)")
    _add_repo_flags(p_gw)
    p_gg = gen_sub.add_parser("graph",
                              help="Generate Spanner graph (Phases 1, 1.5, 1.6, 1.7, 8-10)")
    _add_repo_flags(p_gg, revision=True)
    _add_resolution_flags(p_gg)

    # setup — subcommands
    p_setup = subparsers.add_parser("setup", help="Create Spanner resources")
    setup_sub = p_setup.add_subparsers(dest="setup_command")
    p_ss = setup_sub.add_parser("spanner", help="Create Spanner instance + database + tables + graph")
    p_ss.add_argument("--instance", help="Spanner instance ID")
    p_ss.add_argument("--database", help="Spanner database ID")
    p_ss.add_argument("--region", help="Spanner region (default: asia-northeast1)")
    p_ss.add_argument("--skip-instance", action="store_true", help="Skip instance creation")

    # validate
    subparsers.add_parser("validate", help="Validate Spanner graph data")

    # forget — delete one repository's rows
    p_fg = subparsers.add_parser(
        "forget", help="Delete one repo's nodes and every edge that touches them")
    p_fg.add_argument("repo", help="Repository name in the graph, e.g. web or web@0123456789ab")
    p_fg.add_argument("--yes", action="store_true",
                      help="Delete without asking (otherwise type 'yes' on stdin)")

    # history — commits, the code they changed and pull requests, from git
    p_hi = subparsers.add_parser(
        "history", help="Write commits, the code they changed and pull requests from git")
    p_hi.add_argument("target_dir", help="Root of the repository's git checkout")
    p_hi.add_argument("--repo-name", help="Repository name in the graph (default: dir basename)")
    p_hi.add_argument("--rev", default="HEAD",
                      help="Commit whose first-parent history is walked (default: HEAD)")
    p_hi.add_argument("--max-commits", type=int, default=200,
                      help="Commits walked, newest first (default: 200)")
    p_hi.add_argument("--indexed", metavar="SHA",
                      help="Mark the snapshot <repo name>@<first 12 hex of SHA> of this walked "
                           "commit complete (a full 40-character lower-case SHA)")
    p_hi.add_argument("--github", metavar="OWNER/NAME",
                      help="GitHub repository whose pull requests and issues the API adds when "
                           "GITHUB_TOKEN is set (default: the origin remote's)")

    # crossref — cross-repository dependency + coupling analysis
    p_xr = subparsers.add_parser(
        "crossref", help="Analyze cross-repo dependencies + coupling (run after ingesting repos)")
    p_xr.add_argument("--dry-run", action="store_true",
                      help="Derive + print the coupling matrix without writing edges")

    # evaluate (local, no GCP)
    p_eval = subparsers.add_parser(
        "evaluate", help="Evaluate extractor+resolver against test_codes/ fixtures (local, no GCP)")
    p_eval.add_argument("--fixture", choices=[*EVAL_FIXTURES, "all"], default="all",
                        help="Fixture to evaluate (default: all)")
    p_eval.add_argument("--env", action="store_true",
                        help="Env mode: provision third-party wheels and install the "
                             "fixtures' own wheels (network on first run)")
    p_eval.add_argument("--dump-edges", action="store_true",
                        help="Include derived MethodCalls/PossiblyCalls/ClassInherits in the report")
    p_eval.add_argument("--quiet-misses", action="store_true",
                        help="Hide per-case miss details")

    # skill (local, no GCP)
    p_skill = subparsers.add_parser(
        "skill", help="Render the gql skill's schema reference and copy skills to .agents/skills/")
    p_skill.add_argument("--check", action="store_true",
                         help="Write nothing; exit 1 when a rendered part or a copy is stale")

    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(1)
    elif args.command == "init":
        cmd_init(args)
    elif args.command == "setup":
        if args.setup_command == "spanner":
            cmd_setup_spanner(args)
        else:
            p_setup.print_help()
    elif args.command == "analyze":
        cmd_analyze(args)
    elif args.command == "generate":
        if args.gen_command == "wiki":
            cmd_docs(args)
        elif args.gen_command == "graph":
            cmd_graph(args)
        else:
            p_gen.print_help()
    elif args.command == "evaluate":
        cmd_evaluate(args)
    elif args.command == "crossref":
        cmd_crossref(args)
    elif args.command == "validate":
        cmd_validate(args)
    elif args.command == "forget":
        cmd_forget(args)
    elif args.command == "history":
        cmd_history(args)
    elif args.command == "skill":
        cmd_skill(args)


if __name__ == "__main__":
    main()
