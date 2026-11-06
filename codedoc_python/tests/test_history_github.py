"""History layer from the GitHub API (graph_generator.history): pull requests and issues read
page by page, the merge rules that join them to git's history, closing keywords, the fallback
to git alone when the API cannot be used, and the IDs that outside writers recompute. GitHub
is an httpx.MockTransport; git and Spanner are fakes."""
from __future__ import annotations

import hashlib
import re
import sys

import httpx
import pytest

from graph_generator import __main__ as m
from graph_generator import config, history, pipeline
from graph_generator.history import (GithubUnavailable, closing_issues, derive_history_rows,
                                     github_fetch)
from graph_generator.pipeline import _edge_id, _make_id
from graph_generator.py_model import CommitInfo, IssueInfo, PrInfo
from graph_generator.setup_spanner_graph import write_columns
from tests.conftest import FakeSpannerDb

URL = "https://github.com/octo/web"
API = "https://api.github.com/repos/octo/web"
MERGED = "2026-01-01T18:03:00Z"
NO_MARKS = {"FROM Commits": []}           # read_marks finds no snapshot mark


def sha(name: str) -> str:
    return hashlib.sha1(name.encode()).hexdigest()


def commit(name: str, parent: str = "", *, subject: str = "", message: str = "",
           position: int = 1) -> CommitInfo:
    subject = subject or f"Change {name}"
    return CommitInfo(sha=sha(name), parent=sha(parent) if parent else "", position=position,
                      author="Ann Author", committed_at=f"2026-01-01T18:0{position}:00Z",
                      subject=subject, message=message or subject, files=[], numstat={},
                      hunks=[], pr_number=history.pr_number(subject))


def api_pr(number: int, *, state: str = "closed", merged_at=None, merge_sha=None, body=None,
           user: str | None = "octo") -> dict:
    """A pull request as GET /repos/{o}/{r}/pulls lists it."""
    return {"number": number, "title": f"PR {number}", "state": state,
            "user": {"login": user} if user else None, "merged_at": merged_at,
            "merge_commit_sha": merge_sha, "html_url": f"{URL}/pull/{number}", "body": body}


def api_issue(number: int, *, state: str = "open", closed_at=None, labels=(), body=None,
              pull_request: bool = False) -> dict:
    """An item as GET /repos/{o}/{r}/issues lists it; a pull request has `pull_request`."""
    item = {"number": number, "title": f"Issue {number}", "state": state,
            "labels": list(labels), "created_at": "2026-01-02T00:00:00Z",
            "closed_at": closed_at, "html_url": f"{URL}/issues/{number}", "body": body}
    if pull_request:
        item["pull_request"] = {"url": f"{API}/pulls/{number}"}
    return item


def github(pulls: list, issues: list, seen: list | None = None):
    """A MockTransport handler for the two list endpoints. A page is a JSON list (200, with a
    Link rel="next" while more pages follow), an HTTP status, or an exception to raise."""
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        pages = {"pulls": pulls, "issues": issues}[request.url.path.rsplit("/", 1)[-1]]
        index = int(request.url.params.get("page", "1")) - 1
        page = pages[index]
        if isinstance(page, Exception):
            raise page
        if isinstance(page, int):
            return httpx.Response(page, json={"message": "Bad credentials"})
        headers = {}
        if index + 1 < len(pages):
            nxt = request.url.copy_set_param("page", str(index + 2))
            last = request.url.copy_set_param("page", str(len(pages)))
            headers["Link"] = f'<{nxt}>; rel="next", <{last}>; rel="last"'
        return httpx.Response(200, json=page, headers=headers)
    return handler


def run_history_command(monkeypatch, db, commits, handler, *flags, token="tok"):
    """`history /src --repo-name web <flags>` on *db*: git walks *commits*, the origin remote
    is on GitHub (and must not be read when --github is given), GITHUB_TOKEN is *token* and
    GitHub answers through *handler*."""
    fetch = history.github_fetch
    monkeypatch.setattr(pipeline, "_get_spanner_db", lambda: db)
    monkeypatch.setattr(history, "git_commits", lambda repo_dir, *, rev, max_commits: commits)
    monkeypatch.setattr(history, "github_url",
                        pytest.fail if "--github" in flags else lambda repo_dir: URL)
    monkeypatch.setattr(config, "GITHUB_TOKEN", token)
    monkeypatch.setattr(history, "github_fetch", lambda owner_repo, tok: fetch(
        owner_repo, tok, client=httpx.Client(transport=httpx.MockTransport(handler))))
    monkeypatch.setattr(sys, "argv", ["prog", "history", "/src", "--repo-name", "web", *flags])
    m.main()                                       # returns: exit status 0


def stored(db: FakeSpannerDb, table: str) -> list[dict]:
    return [dict(zip(db.columns[table], row)) for row in db.mutations.get(table, [])]


def as_dicts(rows: dict[str, list[list]], table: str) -> list[dict]:
    return [dict(zip(write_columns(table), row)) for row in rows[table]]


def pid(number: int) -> str:
    return _make_id("pull_request", "web", str(number), "")


def cid(info: CommitInfo) -> str:
    return _make_id("commit", "web", info.sha, "")


def test_github_fetch_paginates_and_maps_prs_and_issues(monkeypatch):
    seen: list[httpx.Request] = []
    client = httpx.Client(transport=httpx.MockTransport(github(
        pulls=[[api_pr(3, merged_at=MERGED, merge_sha=sha("m3"), body="Fixes #2"),
                api_pr(2, state="open", merge_sha=sha("test-merge"), user=None)],
               [api_pr(1)]],                                    # closed without a merge
        issues=[[api_issue(4, labels=[{"name": "bug"}, "infra"], body="キューが無い"),
                 api_issue(3, pull_request=True)],              # pull request 3: not an issue
                [api_issue(2, state="closed", closed_at="2026-01-05T00:00:00Z")]],
        seen=seen)))
    prs, issues = github_fetch("octo/web", "tok", client=client)
    assert prs == {
        3: PrInfo(3, "PR 3", "merged", "octo", MERGED, sha("m3"), f"{URL}/pull/3", "Fixes #2",
                  "github"),
        2: PrInfo(2, "PR 2", "open", "", "", "", f"{URL}/pull/2", "", "github"),
        1: PrInfo(1, "PR 1", "closed", "octo", "", "", f"{URL}/pull/1", "", "github")}
    assert issues == [
        IssueInfo(4, "Issue 4", "open", ["bug", "infra"], "2026-01-02T00:00:00Z", "",
                  f"{URL}/issues/4", "キューが無い"),
        IssueInfo(2, "Issue 2", "closed", [], "2026-01-02T00:00:00Z", "2026-01-05T00:00:00Z",
                  f"{URL}/issues/2", "")]
    # Two pages per endpoint, joined by Link rel="next"; every request carries the token.
    assert [str(r.url) for r in seen] == [
        f"{API}/pulls?state=all&per_page=100", f"{API}/pulls?state=all&per_page=100&page=2",
        f"{API}/issues?state=all&per_page=100", f"{API}/issues?state=all&per_page=100&page=2"]
    assert {(r.method, r.headers["Authorization"], r.headers["Accept"]) for r in seen} == {
        ("GET", "Bearer tok", "application/vnd.github+json")}
    # max_pages keeps the first pages, the newest items.
    seen.clear()
    prs, issues = github_fetch("octo/web", "tok", client=client, max_pages=1)
    assert sorted(prs) == [2, 3] and [i.number for i in issues] == [4] and len(seen) == 2
    # An answer of another shape raises GithubUnavailable too: a body that is no JSON array,
    # an error page that is not JSON, an item without its fields.
    for answer, reason in (
            (httpx.Response(200, json={"message": "Moved"}),
             "GET /repos/octo/web/pulls returned no JSON array"),
            (httpx.Response(502, text="<html>Bad gateway</html>"),
             "HTTP 502 Bad Gateway from GET /repos/octo/web/pulls"),
            (httpx.Response(200, json=[{"number": 1}]), "unexpected answer: KeyError('title')")):
        with pytest.raises(GithubUnavailable, match=re.escape(reason)):
            github_fetch("octo/web", "tok", client=httpx.Client(
                transport=httpx.MockTransport(lambda request, answer=answer: answer)))
    # Without a client it opens its own, with a timeout, and closes it.
    real_client, made = httpx.Client, []

    def own_client(**kwargs):
        made.append(real_client(transport=httpx.MockTransport(github([[]], [[]])), **kwargs))
        return made[-1]

    monkeypatch.setattr(httpx, "Client", own_client)
    assert github_fetch("octo/web", "tok") == ({}, [])
    assert len(made) == 1 and made[0].is_closed and made[0].timeout.read == 30.0


def test_api_pr_replaces_git_pr_and_links_rebase_merges_by_merge_sha(monkeypatch, capsys):
    root = commit("c", position=1)
    rebased = commit("r", "c", subject="Retry the enqueue", position=2)    # names no number
    merge = commit("m", "r", subject="Merge pull request #5 from octo/guard", position=3,
                   message="Merge pull request #5 from octo/guard\n\nAdd guard")
    prs = {5: PrInfo(5, "Add a guard", "merged", "octo", MERGED, merge.sha, f"{URL}/pull/5",
                     "本文", "github"),
           6: PrInfo(6, "Retry", "merged", "ann", MERGED, rebased.sha, f"{URL}/pull/6", "",
                     "github"),
           7: PrInfo(7, "Draft", "open", "bob", "", root.sha, f"{URL}/pull/7", "", "github")}
    rows = derive_history_rows("web", [merge, rebased, root], {}, {}, prs, URL, issues=[])
    by_number = {r["number"]: r for r in as_dicts(rows, "PullRequests")}
    assert sorted(by_number) == [5, 6, 7]
    assert by_number[5] == {"pr_id": pid(5), "number": 5, "title": "Add a guard",
                            "state": "merged", "author": "octo", "merged_at": MERGED,
                            "merge_sha": merge.sha, "url": f"{URL}/pull/5", "body": "本文",
                            "source": "github", "repo": "web"}
    # The merge commit links #5 once (its subject and the API's merge sha agree); the rebased
    # commit links #6 by merge sha alone; an unmerged pull request links no commit.
    assert rows["CommitInPullRequest"] == [
        [_edge_id("CommitInPullRequest", cid(merge), pid(5)), cid(merge), pid(5)],
        [_edge_id("CommitInPullRequest", cid(rebased), pid(6)), cid(rebased), pid(6)]]
    # From git alone: the merge commit's pull request, with no author and no body.
    git_only = derive_history_rows("web", [merge, rebased, root], {}, {}, {}, URL)
    assert [(r["number"], r["source"], r["author"], r["title"])
            for r in as_dicts(git_only, "PullRequests")] == [(5, "git", "", "Add guard")]
    assert [r[1] for r in git_only["CommitInPullRequest"]] == [cid(merge)]
    # The command writes the API's rows. --github names the repository instead of origin.
    db = FakeSpannerDb(NO_MARKS)
    run_history_command(monkeypatch, db, [merge, rebased, root], github(
        pulls=[[api_pr(6, merged_at=MERGED, merge_sha=rebased.sha),
                api_pr(5, merged_at=MERGED, merge_sha=merge.sha, body="本文")]],
        issues=[[]]), "--github", "octo/web")
    assert [(r["number"], r["source"]) for r in stored(db, "PullRequests")] == [
        (5, "github"), (6, "github")]
    assert [r["pr_id"] for r in stored(db, "CommitInPullRequest")] == [pid(5), pid(6)]
    assert "GitHub skipped" not in capsys.readouterr().out
    # --github takes OWNER/NAME; anything else stops before git runs: exit 2, nothing written.
    db.mutations.clear()
    monkeypatch.setattr(history, "git_commits", pytest.fail)
    monkeypatch.setattr(sys, "argv", ["prog", "history", "/src", "--github", "web"])
    with pytest.raises(SystemExit) as stop:
        m.main()
    assert stop.value.code == 2 and db.mutations == {}
    assert "Error: --github web needs OWNER/NAME" in capsys.readouterr().out


def test_closing_keywords_link_existing_issues_only():
    # The nine keywords in any case, an optional colon, then #N of the same repository.
    assert closing_issues("Fixes: #3, closes #9 and RESOLVED #4") == [3, 9, 4]
    assert closing_issues("close #1 closed #2 fix #5 fixed #6 resolve #7 resolves #8 "
                          "Closes: #10 CLOSES #11 CLOSES: #12") == [1, 2, 5, 6, 7, 8, 10, 11, 12]
    assert closing_issues("fixes #3, then fixes #3 again") == [3]
    assert closing_issues("closest #1, prefix #2, fixes octo/other#3, fixes #4x, see #5") == []
    issue3 = IssueInfo(3, "Queue missing", "closed", ["bug", "障害"], "2026-01-01T00:00:00Z",
                       "2026-01-02T00:00:00Z", f"{URL}/issues/3", "キューが無い")
    issue4 = IssueInfo(4, "Retry", "open", [], "2026-01-01T00:00:00Z", "", f"{URL}/issues/4", "")
    squash = commit("s", subject="Retry the enqueue (#2)",
                    message="Retry the enqueue (#2)\n\nresolves #4")      # a merge-commit message
    prs = {1: PrInfo(1, "Guard", "merged", "octo", MERGED, sha("x"), f"{URL}/pull/1",
                     "Fixes: #3", "github"),
           8: PrInfo(8, "Rename", "merged", "octo", MERGED, sha("y"), f"{URL}/pull/8",
                     "closes #9", "github")}                         # 9 is no issue
    rows = derive_history_rows("web", [squash], {}, {}, prs, URL, issues=[issue4, issue3])
    iid = {n: _make_id("issue", "web", str(n), "") for n in (3, 4)}
    assert rows["PullRequestClosesIssue"] == [
        [_edge_id("PullRequestClosesIssue", pid(1), iid[3]), pid(1), iid[3]],
        [_edge_id("PullRequestClosesIssue", pid(2), iid[4]), pid(2), iid[4]]]
    assert as_dicts(rows, "Issues")[0] == {
        "issue_id": iid[3], "number": 3, "title": "Queue missing", "state": "closed",
        "labels": '["bug", "障害"]', "created_at": "2026-01-01T00:00:00Z",
        "closed_at": "2026-01-02T00:00:00Z", "url": f"{URL}/issues/3", "body": "キューが無い",
        "repo": "web"}
    assert [r["number"] for r in as_dicts(rows, "Issues")] == [3, 4]
    assert list(rows) == ["Commits", "PullRequests", "Issues", "CommitModifiesFile",
                          "CommitModifiesClass", "CommitModifiesMethod", "CommitInPullRequest",
                          "PullRequestClosesIssue"]
    # Without the API's issues neither table is derived, whatever the keywords say.
    assert "Issues" not in derive_history_rows("web", [squash], {}, {}, prs, URL)


@pytest.mark.parametrize("failure", [401, 403, 429, 503, httpx.ConnectError("refused"), None],
                         ids=["401", "403", "429", "503", "connect-error", "no-token"])
def test_github_errors_degrade_to_git_only(failure, monkeypatch, capsys):
    root = commit("c", position=1)
    merge = commit("m", "c", subject="Merge pull request #5 from octo/guard", position=2,
                   message="Merge pull request #5 from octo/guard\n\nAdd guard\n\nFixes #3")
    seen: list[httpx.Request] = []
    # The pull requests arrive whole, over two pages; then the issues fail. Keeping what came
    # before the failure would write API rows.
    handler = github(pulls=[[api_pr(5, merged_at=MERGED, merge_sha=merge.sha, body="Fixes #3")],
                            [api_pr(4, merged_at=MERGED, merge_sha=root.sha)]],
                     issues=[failure if failure is not None else [api_issue(3)]], seen=seen)
    db = FakeSpannerDb(NO_MARKS)
    run_history_command(monkeypatch, db, [merge, root], handler,
                        token=None if failure is None else "tok")
    out = capsys.readouterr().out
    skipped = [line for line in out.splitlines() if "GitHub skipped" in line]
    assert len(skipped) == 1 and skipped[0].startswith("[History] GitHub skipped: ")
    if failure is None:
        assert skipped[0] == "[History] GitHub skipped: GITHUB_TOKEN is not set" and seen == []
    else:
        assert len(seen) == 3 and str(seen[-1].url).startswith(f"{API}/issues?")
        assert (str(failure) if isinstance(failure, int) else "refused") in skipped[0]
    assert [(r["number"], r["source"], r["author"]) for r in stored(db, "PullRequests")] == [
        (5, "git", "")]
    assert "Issues" not in db.mutations and "PullRequestClosesIssue" not in db.mutations
    assert ("[History] 2 commits (0 indexed), 1 pull requests; wrote {'Commits': 2, "
            "'PullRequests': 1, 'CommitModifiesFile': 0, 'CommitModifiesClass': 0, "
            "'CommitModifiesMethod': 0, 'CommitInPullRequest': 1}") in out
    assert len(db.dml) == 2                        # the embedding step still runs


def test_long_pr_and_issue_bodies_are_cut_to_4000_chars(monkeypatch, capsys):
    long_body = "障害" * 25_000                     # 50,000 characters
    merge = commit("m", subject="Merge pull request #5 from octo/guard")

    class _Db(FakeSpannerDb):
        """Records which history rows were already written when embedding started."""

        def __init__(self):
            super().__init__(NO_MARKS)
            self.rows_at_embedding: list[dict] = []

        def run_in_transaction(self, fn):
            self.rows_at_embedding.append(
                {t: len(self.mutations.get(t, [])) for t in ("PullRequests", "Issues")})
            return super().run_in_transaction(fn)

    db = _Db()
    run_history_command(monkeypatch, db, [merge], github(
        pulls=[[api_pr(5, merged_at=MERGED, merge_sha=merge.sha, body=long_body)]],
        issues=[[api_issue(3, body=long_body)]]))
    [pr], [issue] = stored(db, "PullRequests"), stored(db, "Issues")
    assert len(long_body) == 50_000
    assert pr["body"] == long_body[:4000] and len(pr["body"]) == 4000
    assert issue["body"] == long_body[:4000] and len(issue["body"]) == 4000
    assert ("wrote {'Commits': 1, 'PullRequests': 1, 'Issues': 1, 'CommitModifiesFile': 0, "
            "'CommitModifiesClass': 0, 'CommitModifiesMethod': 0, 'CommitInPullRequest': 1, "
            "'PullRequestClosesIssue': 0}") in capsys.readouterr().out
    # Embedding runs last: both tables already hold their rows.
    assert db.rows_at_embedding == [{"PullRequests": 1, "Issues": 1}] * 2


def test_history_ids_match_published_vectors(monkeypatch):
    # Opaque test data: the values an outside incident writer recomputes with the same formula.
    monkeypatch.setattr(config, "ID_PREFIX", "a")
    commit_id = _make_id("commit", "agentic-sre", "0123456789abcdef0123456789abcdef01234567", "")
    incident_id = _make_id("incident", "agentic-sre", "issue-12", "")
    pr_id = _make_id("pull_request", "agentic-sre", "12", "")
    assert commit_id == "a_ee6d8a4c4603f7f0"
    assert incident_id == "a_340ea6b7b5dae716"
    assert pr_id == "a_c59250336fba7929"
    assert _make_id("method", "agentic-sre@0123456789ab", "svc/api/tasks.py",
                    "CloudTasksEnqueuer.enqueue") == "a_462778c6301d10c7"
    assert _edge_id("IncidentFixedBy", incident_id, pr_id) == "a_6ffed0f3fce7add3"
