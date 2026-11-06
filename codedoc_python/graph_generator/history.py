"""History layer: commits, the code they changed, pull requests and issues, read from git
and the GitHub API.

`python -m graph_generator history <checkout>` walks the first-parent history of a git
checkout, newest first, and writes:

- one `Commits` row per commit, with `repo` set to the base repository name;
- one `PullRequests` row per pull request number that a commit subject names
  (`Merge pull request #N from ...`, or a trailing `(#N)`), linked by `CommitInPullRequest`;
- for a commit whose snapshot `<repo>@<sha12>` (py_model.snapshot_name) is complete, the
  `CommitModifiesFile`, `CommitModifiesClass` and `CommitModifiesMethod` edges into it.
  Code that the commit deleted points into the parent's snapshot when that one is complete.

A commit's snapshot is complete when its `Commits.snapshot` holds the snapshot name (its
mark). Marks come only from earlier runs and from `--indexed SHA`, never from the rows of a
snapshot, so a snapshot whose build crashed does not count as complete. `forget` clears
the mark of the snapshot it deletes.

With `GITHUB_TOKEN` set, the GitHub API adds what git cannot know (github_fetch): each pull
request's author, state and description, replacing the one read from git; the commit a
rebase merge put on the branch (`merge_commit_sha`); the repository's `Issues`; and the
`PullRequestClosesIssue` edges that closing keywords name. Without a token, or when the API
fails, `history` prints one warning and writes git's rows only. Last, the Spanner model
`HistoryEmbedding` embeds the pull requests and issues that have no embedding yet
(embed_history). `Incidents` and their edges are never written here: an outside tool writes
them.

map_changes and derive_history_rows are pure; git_commits takes the subprocess runner,
github_fetch an httpx client; run_history reads and writes Spanner.
"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from typing import NamedTuple

import httpx
from google.cloud import spanner

from . import config, pipeline
from .pipeline import _edge_id, _make_id, _row
from .py_model import CommitInfo, Hunk, IssueInfo, PrInfo, SpanSet, snapshot_name
from .setup_spanner_graph import EDGE_SPEC, HISTORY_MODEL, write_columns

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"   # git's empty tree: the root's parent
TEXT_MAX = 4000                                           # characters kept of message and body
HISTORY_TABLES = ("Commits", "PullRequests", "Issues", "CommitModifiesFile",
                  "CommitModifiesClass", "CommitModifiesMethod", "CommitInPullRequest",
                  "PullRequestClosesIssue")                 # write order: nodes first
GITHUB_TABLES = ("Issues", "PullRequestClosesIssue")      # only from the GitHub API
EMBEDDED_TABLES = ("PullRequests", "Issues")              # embed_history, in this order
SHALLOW = "shallow clone: fetch the full history (actions/checkout fetch-depth: 0)"
GITHUB_API = "https://api.github.com"
EMBED_SQL = """UPDATE {table} t SET embedding = (SELECT embeddings.values FROM ML.PREDICT(MODEL {model},
  (SELECT CONCAT(t.title, '\\n', t.body) AS content, 'RETRIEVAL_DOCUMENT' AS task_type)))
WHERE t.repo = @repo AND t.embedding IS NULL"""
_METHOD, _CLASS, _FILE = "CommitModifiesMethod", "CommitModifiesClass", "CommitModifiesFile"


class HistoryError(Exception):
    """git cannot give the history asked for. The CLI prints it and exits 2."""


class GithubUnavailable(Exception):
    """The GitHub API gave no usable answer: an HTTP status of 400 or more, a transport
    error, or a body of another shape. `history` then writes git's rows only."""


class Change(NamedTuple):
    table: str          # CommitModifiesFile | CommitModifiesClass | CommitModifiesMethod
    target_id: str      # file_id, class_id or method_id
    change: str         # py_model.CHANGE_KINDS (not written for files)
    lines_added: int
    lines_deleted: int


# ===================================================================
# git
# ===================================================================

_LOG_FORMAT = "%H%n%P%n%an%n%ct%n%s%n%B"
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_MERGE_PR = re.compile(r"^Merge pull request #(\d+) from ")
_SQUASH_PR = re.compile(r"\(#(\d+)\)\s*$")
_GITHUB_REMOTE = re.compile(r"(?:git@github\.com:|https://github\.com/)([\w.-]+)/([\w.-]+?)"
                            r"(?:\.git)?")
_OWNER_NAME = re.compile(r"[\w.-]+/[\w.-]+")
_CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#(\d+)\b",
                      re.IGNORECASE)


def _git(run, repo_dir, *args: str) -> str:
    """stdout of `git -C repo_dir <args>`; HistoryError with git's message when it fails."""
    done = run(["git", "-C", str(repo_dir), *args], capture_output=True, encoding="utf-8",
               errors="replace")
    if done.returncode != 0:
        detail = (done.stderr or "").strip() or f"exit status {done.returncode}"
        raise HistoryError(f"git {args[0]}: {detail}")
    return done.stdout


def _unquote(name: str) -> str:
    """A path as git prints it. With core.quotePath (the default) a path holding non-ASCII
    or special bytes is C-quoted: "svc/\\346\\227\\245.py"."""
    if len(name) < 2 or name[0] != '"' or name[-1] != '"':
        return name
    out, body, i = bytearray(), name[1:-1], 0
    while i < len(body):
        if body[i] == "\\" and i + 1 < len(body):
            if body[i + 1] in "01234567":
                out.append(int(body[i + 1:i + 4], 8) & 0xFF)
                i += 4
            else:
                out.append(_C_ESCAPES.get(body[i + 1], ord(body[i + 1]) & 0xFF))
                i += 2
        else:
            out += body[i].encode("utf-8")
            i += 1
    return out.decode("utf-8", "replace")


def _diff_path(text: str, prefix: str) -> str | None:
    """The path of a `--- ` or `+++ ` line: None for /dev/null. git ends the name with a tab
    when it holds a space."""
    text = text.rstrip("\t")
    if text == "/dev/null":
        return None
    path = _unquote(text)
    return path[len(prefix):] if path.startswith(prefix) else path


def parse_diff(text: str) -> list[Hunk]:
    """The hunks of a unified diff (`git diff -U0`), one per `@@` header, each with the path
    of its file: the new path, or the old one for a deleted file. The lines of a hunk are
    skipped by their counts, so a removed line that starts with `--` is never a header."""
    hunks: list[Hunk] = []
    old_path = new_path = None
    old_left = new_left = 0
    for line in text.splitlines():
        if old_left > 0 or new_left > 0:           # inside a hunk
            tag = line[:1]
            if tag == "-":
                old_left -= 1
            elif tag == "+":
                new_left -= 1
            elif tag != "\\":                      # a context line ("\ No newline ..." is none)
                old_left -= 1
                new_left -= 1
            continue
        if line.startswith("diff --git "):
            old_path = new_path = None
        elif line.startswith("--- "):
            old_path = _diff_path(line[4:], "a/")
        elif line.startswith("+++ "):
            new_path = _diff_path(line[4:], "b/")
        elif match := _HUNK.match(line):
            old_count = 1 if match.group(2) is None else int(match.group(2))
            new_count = 1 if match.group(4) is None else int(match.group(4))
            path = new_path or old_path
            if path is not None:
                hunks.append(Hunk(path, int(match.group(1)), old_count, int(match.group(3)),
                                  new_count))
            old_left, new_left = old_count, new_count
    return hunks


def _numstat(text: str) -> dict[str, tuple[int, int]]:
    """`git diff --numstat` as path -> (added, deleted); a binary file's `-` counts as 0."""
    out: dict[str, tuple[int, int]] = {}
    for line in text.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            added, deleted, path = parts
            out[_unquote(path)] = (int(added) if added.isdigit() else 0,
                                   int(deleted) if deleted.isdigit() else 0)
    return out


def _utc(stamp: str) -> str:
    return datetime.fromtimestamp(int(stamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_commits(repo_dir, *, rev: str = "HEAD", max_commits: int = 200,
                run=subprocess.run) -> list[CommitInfo]:
    """The first-parent history of *rev*, newest first, at most *max_commits* commits.

    `position` is the first-parent depth (`git rev-list --first-parent --count`, the root
    commit is 1). Each commit is diffed against its first parent (a merge too), the root
    commit against the empty tree: `--numstat` over every file gives `files` and `numstat`,
    and `-U0` over the `.py` files of the whole repository gives `hunks`. `--src-prefix` and
    `--dst-prefix` keep the `a/` and `b/` the parser expects whatever diff.srcPrefix,
    diff.dstPrefix or diff.noprefix say. A shallow clone (`actions/checkout` fetches one
    commit by default) raises HistoryError, and so does any failing git command.
    """
    if max_commits < 1:
        raise HistoryError(f"--max-commits must be at least 1, not {max_commits}")
    if _git(run, repo_dir, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise HistoryError(SHALLOW)
    position = int(_git(run, repo_dir, "rev-list", "--first-parent", "--count", rev, "--"))
    log = _git(run, repo_dir, "log", "--first-parent", "--no-show-signature", "-z",
               f"--max-count={max_commits}", f"--format={_LOG_FORMAT}", rev, "--")
    commits = []
    for record in filter(None, log.split("\0")):
        sha, parents, author, stamp, subject, message = record.split("\n", 5)
        parent = parents.split()[0] if parents.strip() else ""
        base = parent or EMPTY_TREE
        numstat = _numstat(_git(run, repo_dir, "diff", "--numstat", "--no-renames", base, sha))
        hunks = parse_diff(_git(run, repo_dir, "diff", "-U0", "--no-color", "--no-renames",
                                "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", base,
                                sha, "--", ":(top)*.py"))
        commits.append(CommitInfo(
            sha=sha, parent=parent, position=position, author=author,
            committed_at=_utc(stamp), subject=subject, message=message.rstrip("\n"),
            files=list(numstat), numstat=numstat, hunks=hunks, pr_number=pr_number(subject)))
        position -= 1
    return commits


def pr_number(subject: str) -> int:
    """The pull request a subject names: `Merge pull request #N from ...` (a merge commit) or
    a trailing `(#N)` (a squash commit); else 0. GitHub's documentation does not state these
    forms: they are its observed defaults, and the GitHub API is the authority."""
    match = _MERGE_PR.match(subject) or _SQUASH_PR.search(subject)
    return int(match.group(1)) if match else 0


def pr_title(commit: CommitInfo) -> str:
    """The pull request's title as git knows it: for a merge commit, the first non-empty
    line after the subject's paragraph (the subject when there is none); for a squash
    commit, the subject without ` (#N)`."""
    if _MERGE_PR.match(commit.subject):
        paragraphs = re.split(r"\n[ \t]*\n", commit.message.strip(), maxsplit=1)
        body = paragraphs[1] if len(paragraphs) == 2 else ""
        return next((line.strip() for line in body.splitlines() if line.strip()),
                    commit.subject)
    return _SQUASH_PR.sub("", commit.subject).rstrip()


def github_url(repo_dir, run=subprocess.run) -> str:
    """`https://github.com/<owner>/<name>` of an `origin` remote written
    `git@github.com:<owner>/<name>(.git)` or `https://github.com/<owner>/<name>(.git)`;
    "" for any other remote, or none."""
    try:
        url = _git(run, repo_dir, "remote", "get-url", "origin").strip()
    except HistoryError:
        return ""
    match = _GITHUB_REMOTE.fullmatch(url)
    return f"https://github.com/{match.group(1)}/{match.group(2)}" if match else ""


# ===================================================================
# GitHub API
# ===================================================================


def closing_issues(text: str) -> list[int]:
    """The issue numbers that closing keywords name in a pull request's description or a
    commit message, first mention first: close, closes, closed, fix, fixes, fixed, resolve,
    resolves or resolved, in any case, an optional colon, then `#N` (GitHub's "Linking a pull
    request to an issue"). `OWNER/REPO#N` names another repository and is not counted."""
    return list(dict.fromkeys(int(n) for n in _CLOSING.findall(text)))


def _one_line(text: object) -> str:
    return " ".join(str(text).split())


def _github_pages(client: httpx.Client, url: str, headers: dict, max_pages: int) -> list[dict]:
    """The items of a list endpoint, following `Link: rel="next"` for at most *max_pages*
    pages. GithubUnavailable on a status of 400 or more, or a body that is not a list."""
    items: list[dict] = []
    for _ in range(max_pages):
        response = client.get(url, headers=headers, follow_redirects=True)
        if response.status_code >= 400:
            try:
                detail = response.json().get("message", "")
            except (ValueError, AttributeError):
                detail = ""
            raise GithubUnavailable(_one_line(
                f"HTTP {response.status_code} {response.reason_phrase} from GET "
                f"{response.request.url.path}" + (f" ({detail})" if detail else "")))
        page = response.json()
        if not isinstance(page, list):
            raise GithubUnavailable(f"GET {response.request.url.path} returned no JSON array")
        items += page
        url = response.links.get("next", {}).get("url", "")
        if not url:
            break
    return items


def github_fetch(owner_repo: str, token: str, *, client: httpx.Client | None = None,
                 max_pages: int = 10) -> tuple[dict[int, PrInfo], list[IssueInfo]]:
    """The pull requests and issues of the GitHub repository *owner_repo* (`OWNER/NAME`):
    `GET /repos/{owner}/{name}/pulls?state=all&per_page=100` and the same for `issues`, whose
    items with a `pull_request` key are pull requests and are skipped. Each list follows
    `Link: rel="next"` for at most *max_pages* pages, newest first. The requests send
    `Authorization: Bearer <token>` and `Accept: application/vnd.github+json`; a
    fine-grained token needs read access to Pull requests and Issues.

    A pull request with `merged_at` is `merged`, else `open` or `closed`; its `merge_sha` is
    GitHub's `merge_commit_sha` once merged (the merge commit, the squashed commit or, for a
    rebase, the commit the branch moved to) and "" before. Texts are kept whole: the rows
    cut them (derive_history_rows). Any HTTP status of 400 or more, transport error or answer
    of another shape raises GithubUnavailable, so the caller gets all of it or nothing."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    http = httpx.Client(timeout=30.0) if client is None else client
    try:
        pulls = _github_pages(http, f"{GITHUB_API}/repos/{owner_repo}/pulls?state=all"
                                    "&per_page=100", headers, max_pages)
        items = _github_pages(http, f"{GITHUB_API}/repos/{owner_repo}/issues?state=all"
                                    "&per_page=100", headers, max_pages)
        prs = {}
        for pr in pulls:
            merged = bool(pr.get("merged_at"))
            prs[pr["number"]] = PrInfo(
                number=pr["number"], title=pr["title"] or "",
                state="merged" if merged else pr["state"],
                author=(pr.get("user") or {}).get("login") or "",
                merged_at=pr.get("merged_at") or "",
                merge_sha=(pr.get("merge_commit_sha") or "") if merged else "",
                url=pr["html_url"], body=pr.get("body") or "", source="github")
        issues = [IssueInfo(
            number=item["number"], title=item["title"] or "", state=item["state"],
            labels=[label if isinstance(label, str) else label.get("name") or ""
                    for label in item.get("labels") or []],
            created_at=item["created_at"], closed_at=item.get("closed_at") or "",
            url=item["html_url"], body=item.get("body") or "")
            for item in items if "pull_request" not in item]
    except httpx.HTTPError as exc:
        raise GithubUnavailable(_one_line(f"{type(exc).__name__}: {exc}")) from exc
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise GithubUnavailable(_one_line(f"unexpected answer: {exc!r}")) from exc
    finally:
        if client is None:
            http.close()
    return prs, issues


def _github(owner_repo: str, printer) -> tuple[dict[int, PrInfo], list[IssueInfo] | None]:
    """github_fetch with GITHUB_TOKEN; ({}, None) after one warning when there is no GitHub
    repository or no token, or the API fails."""
    if not owner_repo:
        reason = "the origin remote is not on github.com; pass --github OWNER/NAME"
    elif not config.GITHUB_TOKEN:
        reason = "GITHUB_TOKEN is not set"
    else:
        try:
            return github_fetch(owner_repo, config.GITHUB_TOKEN)
        except GithubUnavailable as exc:
            reason = str(exc)
    printer(f"[History] GitHub skipped: {reason}")
    return {}, None


# ===================================================================
# Changed lines -> code nodes (pure)
# ===================================================================


class _Spans:
    """One SpanSet, indexed by path: which node holds a line, and which nodes exist."""

    def __init__(self, spans: SpanSet):
        self.files = spans.files
        self.members: dict[str, list[tuple[int, int, str, str]]] = {}
        self.classes: dict[str, list[tuple[int, int, str, str]]] = {}
        self.module: dict[str, tuple[str, str]] = {}          # path -> the <module> member
        self.ids: dict[tuple[str, str, str], str] = {}        # (table, path, qualname) -> id
        for path, qualname, kind, start, end, method_id in spans.methods:
            self.ids[(_METHOD, path, qualname)] = method_id
            if kind == "module_body":
                self.module[path] = (qualname, method_id)
            else:
                self.members.setdefault(path, []).append((start, end, qualname, method_id))
        for path, qualname, start, end, class_id in spans.classes:
            self.ids[(_CLASS, path, qualname)] = class_id
            if qualname != "<module>":
                self.classes.setdefault(path, []).append((start, end, qualname, class_id))

    @staticmethod
    def _innermost(spans, line: int):
        held = [s for s in spans if s[0] <= line <= s[1]]
        # the shortest span; on a tie the later start, then the deeper qualname
        return min(held, key=lambda s: (s[1] - s[0], -s[0], -len(s[2]), s[2]), default=None)

    def container(self, path: str, line: int) -> tuple[str, str, str] | None:
        """(table, qualname, id) of the node that holds the line: the innermost member that
        is not module_body, else the innermost class other than `<module>`, else the file's
        `<module>` member; None for a file the snapshot does not hold."""
        member = self._innermost(self.members.get(path, ()), line)
        if member:
            return _METHOD, member[2], member[3]
        cls = self._innermost(self.classes.get(path, ()), line)
        if cls:
            return _CLASS, cls[2], cls[3]
        if path in self.module:
            return (_METHOD, *self.module[path])
        return None


def map_changes(commit: CommitInfo, new: SpanSet, old: SpanSet | None) -> list[Change]:
    """The code nodes a commit changed, with the lines it added and deleted in each.

    *new* holds the spans of the commit's snapshot, *old* those of its parent's (None when
    the parent has no complete snapshot).

    - A line the commit added counts for the node holding it in *new*: `added` when *old*
      is given and lacks that (path, qualname), else `modified`.
    - With *old*, a line it deleted counts for the node holding it in *old*: as `modified`
      for the node of the same (path, qualname) in *new* when there is one, else as
      `deleted` for the old node.
    - Without *old*, the deleted lines of a hunk count as `modified` for the node holding
      line max(new_start, 1) in *new*.
    - Files come from numstat: the file in *new*, else in *old* (the old file id). A path in
      neither (a non-.py file, or a file deleted while *old* is None) gets no change.

    Changes come in the order their nodes are first met, files last.
    """
    new_idx = _Spans(new)
    old_idx = _Spans(old) if old is not None else None
    totals: dict[tuple[str, str], list] = {}

    def count(table: str, target: str, change: str, added: int, deleted: int) -> None:
        entry = totals.setdefault((table, target), [change, 0, 0])
        entry[1] += added
        entry[2] += deleted

    for hunk in commit.hunks:
        for line in range(hunk.new_start, hunk.new_start + hunk.new_count):
            node = new_idx.container(hunk.path, line)
            if node:
                table, qualname, target = node
                added = old_idx is not None and (table, hunk.path, qualname) not in old_idx.ids
                count(table, target, "added" if added else "modified", 1, 0)
        if old_idx is None:
            node = new_idx.container(hunk.path, max(hunk.new_start, 1)) if hunk.old_count else None
            if node:
                count(node[0], node[2], "modified", 0, hunk.old_count)
            continue
        for line in range(hunk.old_start, hunk.old_start + hunk.old_count):
            node = old_idx.container(hunk.path, line)
            if node:
                table, qualname, target = node
                survivor = new_idx.ids.get((table, hunk.path, qualname))
                if survivor:
                    count(table, survivor, "modified", 0, 1)
                else:
                    count(table, target, "deleted", 0, 1)
    for path, (added, deleted) in commit.numstat.items():
        if path in new.files:
            change = "added" if old is not None and path not in old.files else "modified"
            count(_FILE, new.files[path], change, added, deleted)
        elif old is not None and path in old.files:
            count(_FILE, old.files[path], "deleted", added, deleted)
    return [Change(table, target, change, added, deleted)
            for (table, target), (change, added, deleted) in totals.items()]


def derive_history_rows(repo: str, commits: list[CommitInfo], spans: dict[str, SpanSet],
                        marks: dict[str, str], prs: dict[int, PrInfo], url: str, *,
                        issues: list[IssueInfo] | None = None) -> dict[str, list[list]]:
    """Rows of every history table, columns in write_columns() order. Pure.

    - Every commit gets a Commits row; `snapshot` is marks.get(sha, "").
    - A pull request read from git (state `merged`, merged at the commit's time by its sha,
      `url` + `/pull/N` or "", no author and no body) comes from the earliest commit that
      names its number; *prs* (the GitHub API) replaces those of the same number. Each
      naming commit links to it (CommitInPullRequest), and so does the commit that a merged
      pull request of *prs* names as its `merge_sha`: a rebase merge names no number.
    - Only a marked commit with spans gets CommitModifies* rows, against its parent's spans
      when the parent is marked (map_changes).
    - *issues* are the GitHub API's issues, None when the API was not read: then the tables
      are git's alone, without Issues and PullRequestClosesIssue. Otherwise every issue gets
      a row, and a pull request links an issue when closing keywords name it (closing_issues)
      in the pull request's body (*prs*) or in the message of a commit linked to the pull
      request, and the issue is one of *issues*.
    """
    tables = [table for table in HISTORY_TABLES
              if issues is not None or table not in GITHUB_TABLES]
    rows: dict[str, list[list]] = {table: [] for table in tables}
    columns = {table: write_columns(table) for table in tables}
    found: dict[int, PrInfo] = {}
    for commit in reversed(commits):                  # oldest first
        number = commit.pr_number
        if number and number not in found:
            found[number] = PrInfo(
                number=number, title=pr_title(commit), state="merged", author="",
                merged_at=commit.committed_at, merge_sha=commit.sha,
                url=f"{url}/pull/{number}" if url else "", body="", source="git")
    found.update(prs)
    merged_by = {pr.merge_sha: number for number, pr in prs.items()
                 if pr.state == "merged" and pr.merge_sha}
    closes = {number: closing_issues(pr.body) for number, pr in prs.items()}
    for commit in commits:
        commit_id = _make_id("commit", repo, commit.sha, "")
        snapshot = marks.get(commit.sha, "")
        rows["Commits"].append(_row(columns["Commits"], {
            "commit_id": commit_id, "sha": commit.sha, "short_sha": commit.sha[:12],
            "parent_sha": commit.parent, "position": commit.position, "author": commit.author,
            "committed_at": commit.committed_at, "subject": commit.subject,
            "message": commit.message[:TEXT_MAX],
            "files": json.dumps(commit.files, ensure_ascii=False),
            "pr_number": commit.pr_number, "snapshot": snapshot, "repo": repo}))
        for number in dict.fromkeys(n for n in (commit.pr_number, merged_by.get(commit.sha))
                                    if n):
            pr_id = _make_id("pull_request", repo, str(number), "")
            rows["CommitInPullRequest"].append(_row(columns["CommitInPullRequest"], {
                "edge_id": _edge_id("CommitInPullRequest", commit_id, pr_id),
                "commit_id": commit_id, "pr_id": pr_id}))
            closes.setdefault(number, []).extend(closing_issues(commit.message))
        new = spans.get(snapshot) if snapshot else None
        if new is None:
            continue
        old = spans.get(marks[commit.parent]) if commit.parent in marks else None
        for change in map_changes(commit, new, old):
            rows[change.table].append(_row(columns[change.table], {
                "edge_id": _edge_id(change.table, commit_id, change.target_id),
                "commit_id": commit_id, EDGE_SPEC[change.table][3][0]: change.target_id,
                "change": change.change, "lines_added": change.lines_added,
                "lines_deleted": change.lines_deleted}))
    for number in sorted(found):
        pr = found[number]
        rows["PullRequests"].append(_row(columns["PullRequests"], {
            "pr_id": _make_id("pull_request", repo, str(number), ""), "number": number,
            "title": pr.title, "state": pr.state, "author": pr.author,
            "merged_at": pr.merged_at, "merge_sha": pr.merge_sha, "url": pr.url,
            "body": pr.body[:TEXT_MAX], "source": pr.source, "repo": repo}))
    if issues is None:
        return rows
    issue_ids = {issue.number: _make_id("issue", repo, str(issue.number), "")
                 for issue in issues}
    for issue in sorted(issues, key=lambda i: i.number):
        rows["Issues"].append(_row(columns["Issues"], {
            "issue_id": issue_ids[issue.number], "number": issue.number, "title": issue.title,
            "state": issue.state, "labels": json.dumps(issue.labels, ensure_ascii=False),
            "created_at": issue.created_at, "closed_at": issue.closed_at, "url": issue.url,
            "body": issue.body[:TEXT_MAX], "repo": repo}))
    for number in sorted(closes):
        pr_id = _make_id("pull_request", repo, str(number), "")
        for issue_number in sorted(set(closes[number]) & issue_ids.keys()):
            rows["PullRequestClosesIssue"].append(_row(columns["PullRequestClosesIssue"], {
                "edge_id": _edge_id("PullRequestClosesIssue", pr_id, issue_ids[issue_number]),
                "pr_id": pr_id, "issue_id": issue_ids[issue_number]}))
    return rows


# ===================================================================
# Spanner
# ===================================================================


def _query(db, sql: str, **params: str) -> list[list]:
    """Every row of one query, read in its own snapshot (a snapshot allows one read)."""
    types = {name: spanner.param_types.STRING for name in params}
    with db.snapshot() as snap:
        return [list(row) for row in snap.execute_sql(sql, params=params, param_types=types)]


def read_marks(db, repo: str) -> dict[str, str]:
    """sha -> snapshot of every marked commit of the base repository *repo*."""
    return {sha: snapshot for sha, snapshot in _query(
        db, "SELECT sha, snapshot FROM Commits WHERE repo = @repo AND snapshot <> ''",
        repo=repo)}


def read_spans(db, snapshot: str) -> SpanSet:
    """The line spans of one snapshot's methods and classes (joined to Files for the
    path), and its files."""
    methods = _query(db, "SELECT f.path, m.qualname, m.member_kind, m.start_line, m.end_line, "
                         "m.method_id FROM Methods m JOIN Files f ON f.file_id = m.file_id "
                         "WHERE m.repo = @snapshot", snapshot=snapshot)
    classes = _query(db, "SELECT f.path, c.qualname, c.start_line, c.end_line, c.class_id "
                         "FROM Classes c JOIN Files f ON f.file_id = c.file_id "
                         "WHERE c.repo = @snapshot", snapshot=snapshot)
    files = _query(db, "SELECT path, file_id FROM Files WHERE repo = @snapshot",
                   snapshot=snapshot)
    return SpanSet(methods=[tuple(r) for r in methods], classes=[tuple(r) for r in classes],
                   files={path: file_id for path, file_id in files})


def embed_history(db, repo: str, printer=print) -> dict[str, int]:
    """Embed the PullRequests and Issues rows of the base repository *repo* that have no
    embedding yet, inside Spanner: ML.PREDICT with the model HistoryEmbedding on the title
    and the body (task type RETRIEVAL_DOCUMENT), one read-write transaction per table.
    Returns the rows updated per table. Any error (the model is missing, Vertex AI refused)
    prints one warning and returns what was done: the rows stay without an embedding, and
    the next run embeds them."""
    done: dict[str, int] = {}
    types = {"repo": spanner.param_types.STRING}
    try:
        for table in EMBEDDED_TABLES:
            sql = EMBED_SQL.format(table=table, model=HISTORY_MODEL)
            done[table] = db.run_in_transaction(
                lambda txn, sql=sql: txn.execute_update(sql, params={"repo": repo},
                                                        param_types=types))
    except Exception as exc:                  # any failure: one warning, and history goes on
        printer(f"[History] embeddings skipped ({_one_line(exc)}); run python -m "
                f"graph_generator setup spanner --skip-instance to create {HISTORY_MODEL}")
    return done


def run_history(repo_dir, *, repo: str, rev: str, max_commits: int, indexed: str | None,
                github: str | None = None, printer=print) -> dict[str, int]:
    """`history`: walk git, keep the marks that Commits holds, add snapshot_name(repo,
    indexed) for --indexed (that commit must be among the walked ones), read the spans of
    every snapshot the marked commits need, and write every history table, nodes first.
    git runs before the database is opened, so a refused walk writes nothing.

    *github* (`OWNER/NAME`) names the GitHub repository; by default it is the origin
    remote's (github_url). With GITHUB_TOKEN set, the API's pull requests and issues join
    git's (github_fetch, derive_history_rows). With no GitHub repository or no token, or when
    the API fails (GithubUnavailable), one warning `[History] GitHub skipped: <reason>` is
    printed and git's rows alone are written: the API's are used whole or not at all.
    Embedding comes last (embed_history). Returns the rows written per table."""
    mark: dict[str, str] = {}
    if indexed is not None:
        try:
            mark = {indexed: snapshot_name(repo, indexed)}
        except ValueError:
            raise HistoryError(f"--indexed {indexed} needs a full 40-character lower-case "
                               "commit SHA") from None
    if github is not None and not _OWNER_NAME.fullmatch(github):
        raise HistoryError(f"--github {github} needs OWNER/NAME, such as octo/web")
    commits = git_commits(repo_dir, rev=rev, max_commits=max_commits)
    if indexed is not None and indexed not in {c.sha for c in commits}:
        raise HistoryError(f"--indexed {indexed} is not among the {len(commits)} first-parent "
                           f"commits walked from {rev}")
    url = f"https://github.com/{github}" if github else github_url(repo_dir)
    prs, issues = _github(url.removeprefix("https://github.com/"), printer)
    db = pipeline._get_spanner_db()
    marks = {**read_marks(db, repo), **mark}
    needed = {marks[c.sha] for c in commits if c.sha in marks}
    needed |= {marks[c.parent] for c in commits if c.sha in marks and c.parent in marks}
    spans = {snapshot: read_spans(db, snapshot) for snapshot in sorted(needed)}
    rows = derive_history_rows(repo, commits, spans, marks, prs, url, issues=issues)
    written: dict[str, int] = {}
    for table, table_rows in rows.items():
        pipeline._batch_insert(db, table, write_columns(table), table_rows)
        written[table] = len(table_rows)
    indexed_count = sum(c.sha in marks for c in commits)
    printer(f"[History] {len(commits)} commits ({indexed_count} indexed), "
            f"{written['PullRequests']} pull requests; wrote {written}")
    embed_history(db, repo, printer)
    return written
