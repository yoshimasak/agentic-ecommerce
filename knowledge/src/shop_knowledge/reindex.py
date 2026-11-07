"""Re-index driver: writes one complete codedoc snapshot of this repository per commit.

Runs inside the codedoc image (see run-reindex.sh), with the checkout mounted read-only on
`src` and a writable work root on `work`:

    python -m shop_knowledge.reindex setup | check | index SHA [--force] | wiki SHA
                                       | forget REPO [--yes]
"""

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable

from .ids import snapshot_name

REPO = "agentic-ecommerce"
MAX_COMMITS = 300
USAGE = "usage: reindex setup | check | index SHA [--force] | wiki SHA | forget REPO [--yes]"

Step = tuple[str, ...]


def index_plan(
    sha: str, *, complete: bool, force: bool, src: str = "/src", work: str = "/work"
) -> list[Step]:
    """The steps that index *sha*.

    A complete snapshot without *force* only refreshes the history rows. Otherwise the
    commit's `Commits` row is written first (in seconds), then the local checkpoint and the
    snapshot's rows are cleared, the snapshot is built, and the last history step marks it
    complete and writes its `CommitModifies*` edges. Raises ValueError for a SHA that is not
    40 lower-case hex digits.
    """
    snap = snapshot_name(REPO, sha)
    history = ("codedoc", "history", src, "--repo-name", REPO, "--rev", sha,
               "--max-commits", str(MAX_COMMITS))
    if complete and not force:
        return [history]
    return [
        history,
        ("export", sha, f"{work}/src"),
        ("clear", f"{work}/out/repos/{snap}"),
        ("codedoc", "forget", snap, "--yes"),
        ("codedoc", "generate", "graph", f"{work}/src", "--repo-name", REPO, "--revision", sha),
        history + ("--indexed", sha),
        ("codedoc", "validate"),
    ]


def snapshot_complete(sha: str) -> bool:
    """True when the commit's `Commits` row carries its snapshot mark.

    Reads the database named by GOOGLE_CLOUD_PROJECT, SPANNER_INSTANCE and SPANNER_DATABASE.
    The Spanner import is lazy, so the unit tests need no client library.
    """
    from google.cloud import spanner

    client = spanner.Client(project=os.environ["GOOGLE_CLOUD_PROJECT"],
                            disable_builtin_metrics=True)
    database = client.instance(os.environ.get("SPANNER_INSTANCE", "sre-knowledge")).database(
        os.environ.get("SPANNER_DATABASE", "shop-graph"))
    string = spanner.param_types.STRING
    with database.snapshot() as snapshot:
        rows = list(snapshot.execute_sql(
            "SELECT snapshot FROM Commits WHERE repo = @repo AND sha = @sha",
            params={"repo": REPO, "sha": sha}, param_types={"repo": string, "sha": string}))
    return any(row[0] for row in rows)


def _label(step: Step) -> str:
    """A short name for the log: the step kind, plus the codedoc command it runs."""
    if step[0] != "codedoc":
        return step[0]
    words = list(step[1:3]) if step[1] in ("generate", "setup") else [step[1]]
    if "--indexed" in step:
        words.append("--indexed")
    return " ".join(["codedoc", *words])


def _plan(argv: list[str], complete: Callable[[str], bool], src: str, work: str) -> list[Step]:
    """The steps of one subcommand. Raises ValueError for a bad SHA or bad arguments."""
    cmd, args = (argv[0], argv[1:]) if argv else ("", [])
    if cmd in ("setup", "check") and not args:
        if cmd == "setup":
            return [("codedoc", "setup", "spanner", "--skip-instance")]
        return [("git", "-C", src, "rev-parse", "HEAD")]
    if cmd == "index" and args and set(args[1:]) <= {"--force"}:
        sha, force = args[0], "--force" in args[1:]
        snapshot_name(REPO, sha)          # a bad SHA stops here, before any query
        is_complete = complete(sha)
        if is_complete and not force:
            print(f"snapshot {REPO}@{sha[:12]} is complete; refreshing history only", flush=True)
        return index_plan(sha, complete=is_complete, force=force, src=src, work=work)
    if cmd == "wiki" and len(args) == 1:
        snapshot_name(REPO, args[0])
        return [("export", args[0], f"{work}/src"),
                ("codedoc", "generate", "wiki", f"{work}/src", "--repo-name", REPO)]
    if cmd == "forget" and args and not args[0].startswith("-") and set(args[1:]) <= {"--yes"}:
        return [("codedoc", "forget", args[0], *(["--yes"] if "--yes" in args[1:] else []))]
    raise ValueError(USAGE)


def _execute(step: Step, run: Callable, env: dict[str, str], src: str) -> int:
    """Run one step; its exit code (0 for the in-process steps)."""
    kind = step[0]
    if kind == "export":
        _, sha, dest = step
        if os.path.lexists(dest):
            shutil.rmtree(dest)           # fails loudly rather than mix two revisions
        os.makedirs(dest)
        archive = f"{dest}.tar"
        code = run(["git", "-C", src, "archive", "-o", archive, sha, "shop"], env=env).returncode
        return code or run(["tar", "-x", "-f", archive, "-C", dest], env=env).returncode
    if kind == "clear":
        shutil.rmtree(step[1], ignore_errors=True)
        return 0
    if kind == "codedoc":
        return run([sys.executable, "-m", "graph_generator", *step[1:]], env=env).returncode
    return run(list(step), env=env).returncode


def _chown_tree(root: str, uid: int, gid: int) -> None:
    """Give *root* and everything below it to uid:gid; symlinks themselves, never targets."""
    for path, dirs, files in os.walk(root):
        for name in (path, *(os.path.join(path, n) for n in dirs + files)):
            try:
                os.chown(name, uid, gid, follow_symlinks=False)
            except OSError:
                pass


def main(
    argv: list[str] | None = None,
    *,
    run: Callable = subprocess.run,
    complete: Callable[[str], bool] = snapshot_complete,
    src: str = "/src",
    work: str = "/work",
) -> int:
    """Run one subcommand's steps in order; the first non-zero exit code stops the run.

    Exit 2 for bad arguments or a bad SHA, before any step runs. Every child gets
    OUTPUT_DIR=<work>/out and git's command-scope safe.directory=*, so git trusts the
    host-owned checkout without a config file. Afterwards, also after a failed step, <work>
    goes back to HOST_UID:HOST_GID when both are set.
    """
    try:
        steps = _plan(sys.argv[1:] if argv is None else argv, complete, src, work)
    except ValueError as e:
        print(f"reindex: {e}", file=sys.stderr)
        return 2
    env = {**os.environ, "OUTPUT_DIR": f"{work}/out", "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}
    try:
        for k, step in enumerate(steps, 1):
            name = f"[reindex] {k}/{len(steps)} {_label(step)}"
            print(name, flush=True)
            start = time.monotonic()
            code = _execute(step, run, env, src)
            elapsed = time.monotonic() - start
            if code:
                print(f"{name} failed with exit {code} after {elapsed:.1f}s", flush=True)
                return code
            print(f"{name}: {elapsed:.1f}s", flush=True)
        return 0
    finally:
        uid, gid = os.environ.get("HOST_UID", ""), os.environ.get("HOST_GID", "")
        if uid.isdigit() and gid.isdigit() and os.path.isdir(work):
            _chown_tree(work, int(uid), int(gid))


if __name__ == "__main__":
    sys.exit(main())
