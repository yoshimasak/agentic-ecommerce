"""GitHub API client."""

import base64
from dataclasses import dataclass
from datetime import datetime

import httpx


class GitHubError(Exception):
    """GitHub API error."""

    def __init__(self, status: int, message: str, errors: list[str]):
        self.status = status
        self.message = message
        self.errors = errors
        super().__init__(f"GitHub API error {status}: {message}")


@dataclass(frozen=True)
class PullInfo:
    """Pull request information."""

    number: int
    url: str
    title: str
    state: str
    draft: bool
    merged_at: datetime | None
    merge_commit_sha: str | None
    head_ref: str
    head_sha: str


@dataclass(frozen=True)
class IssueInfo:
    """Issue information."""

    number: int
    url: str
    title: str
    body: str
    state: str


@dataclass(frozen=True)
class CommentInfo:
    """Comment information."""

    id: int
    url: str


def is_draft_unsupported(err: GitHubError) -> bool:
    """Check if error indicates draft PRs are not supported."""
    if err.status != 422:
        return False

    check_text = "draft pull requests are not supported"

    if check_text in err.message.lower():
        return True

    for error_msg in err.errors:
        if check_text in error_msg.lower():
            return True

    return False


def git_auth_env(token: str) -> dict[str, str]:
    """Generate git environment variables for authentication."""
    auth_value = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {auth_value}",
    }


class GitHubClient:
    """GitHub API client."""

    def __init__(self, repo: str, token: str, http: httpx.Client):
        self.repo = repo
        self.token = token
        self.http = http
        self.base_url = "https://api.github.com"
        self.timeout = 20.0

    def _request(
        self, method: str, path: str, *, json: dict | None = None, params: dict | None = None
    ) -> httpx.Response:
        """Make an authenticated request."""
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
        }
        url = f"{self.base_url}{path}"
        response = self.http.request(
            method, url, headers=headers, json=json, params=params, timeout=self.timeout
        )

        if not response.is_success:
            # Parse body defensively
            try:
                body = response.json()
                if not isinstance(body, dict):
                    body = {}
            except ValueError:
                # Non-JSON body (e.g., HTML 502/503 page)
                body = {}

            # Get message, handling null or non-string values
            message = body.get("message")
            if not isinstance(message, str):
                message = response.text or "Unknown error"

            # Keep both dict and string entries in errors, handling null
            errors = []
            errors_value = body.get("errors")
            if isinstance(errors_value, list):
                for err in errors_value:
                    if isinstance(err, dict):
                        err_msg = err.get("message")
                        if isinstance(err_msg, str):
                            errors.append(err_msg)
                    elif isinstance(err, str):
                        errors.append(err)

            raise GitHubError(response.status_code, message, errors)

        return response

    def head_sha(self, ref: str = "main") -> str:
        """Get the SHA of a ref."""
        response = self._request("GET", f"/repos/{self.repo}/git/refs/heads/{ref}")
        data = response.json()
        # Handle both ref object format and direct sha format
        if "object" in data:
            return data["object"]["sha"]
        return data["sha"]

    def resolve_commit(self, ref: str) -> str | None:
        """Resolve a ref to a commit SHA, or None if not found."""
        try:
            response = self._request("GET", f"/repos/{self.repo}/commits/{ref}")
            data = response.json()
            return data["sha"]
        except GitHubError as e:
            if e.status == 404:
                return None
            # GitHub returns 422 for unknown commits with 'No commit found' message
            if e.status == 422 and e.message.startswith("No commit found"):
                return None
            raise

    def get_pull(self, number: int) -> PullInfo | None:
        """Get pull request info, or None if not found."""
        try:
            response = self._request("GET", f"/repos/{self.repo}/pulls/{number}")
        except GitHubError as e:
            if e.status == 404:
                return None
            raise

        data = response.json()
        merged_at = None
        if data.get("merged_at"):
            merged_at = datetime.fromisoformat(
                data["merged_at"].replace("Z", "+00:00")
            )

        return PullInfo(
            number=data["number"],
            url=data["html_url"],
            title=data["title"],
            state=data["state"],
            draft=data.get("draft", False),
            merged_at=merged_at,
            merge_commit_sha=data.get("merge_commit_sha"),
            head_ref=data["head"]["ref"],
            head_sha=data["head"]["sha"],
        )

    def pulls_for_commit(self, sha: str) -> list[PullInfo]:
        """Get PRs associated with a commit."""
        response = self._request("GET", f"/repos/{self.repo}/commits/{sha}/pulls")
        data = response.json()

        pulls = []
        for item in data:
            merged_at = None
            if item.get("merged_at"):
                merged_at = datetime.fromisoformat(
                    item["merged_at"].replace("Z", "+00:00")
                )

            pulls.append(
                PullInfo(
                    number=item["number"],
                    url=item["html_url"],
                    title=item["title"],
                    state=item["state"],
                    draft=item.get("draft", False),
                    merged_at=merged_at,
                    merge_commit_sha=item.get("merge_commit_sha"),
                    head_ref=item["head"]["ref"],
                    head_sha=item["head"]["sha"],
                )
            )

        return pulls

    def find_open_pull(self, branch: str) -> PullInfo | None:
        """Find open PR for a branch."""
        owner = self.repo.split("/")[0]
        response = self._request(
            "GET",
            f"/repos/{self.repo}/pulls",
            params={"state": "open", "head": f"{owner}:{branch}"},
        )
        data = response.json()

        # Filter to ensure head.ref matches (GitHub's head param is a prefix match)
        for item in data:
            if item["head"]["ref"] == branch:
                return PullInfo(
                    number=item["number"],
                    url=item["html_url"],
                    title=item["title"],
                    state=item["state"],
                    draft=item.get("draft", False),
                    merged_at=None,
                    merge_commit_sha=None,
                    head_ref=item["head"]["ref"],
                    head_sha=item["head"]["sha"],
                )

        return None

    def list_issues(
        self, *, label: str, since: datetime
    ) -> list[IssueInfo]:
        """List issues with a label since a timestamp."""
        # Build URL with proper encoding
        since_str = since.isoformat().replace("+00:00", "Z")
        url = f"/repos/{self.repo}/issues?labels={label}&state=all&since={since_str}&per_page=100"
        response = self._request("GET", url)
        data = response.json()

        issues = []
        for item in data:
            # Skip pull requests
            if "pull_request" in item:
                continue

            issues.append(
                IssueInfo(
                    number=item["number"],
                    url=item["html_url"],
                    title=item["title"],
                    body=item.get("body", ""),
                    state=item["state"],
                )
            )

        return issues

    def create_issue(
        self, title: str, body: str, labels: list[str]
    ) -> IssueInfo:
        """Create a new issue."""
        response = self._request(
            "POST",
            f"/repos/{self.repo}/issues",
            json={"title": title, "body": body, "labels": labels},
        )
        data = response.json()
        return IssueInfo(
            number=data["number"],
            url=data["html_url"],
            title=data["title"],
            body=data.get("body", ""),
            state=data["state"],
        )

    def update_issue(
        self, number: int, *, title: str | None = None, body: str
    ) -> None:
        """Update an issue."""
        payload = {"body": body}
        if title is not None:
            payload["title"] = title
        self._request("PATCH", f"/repos/{self.repo}/issues/{number}", json=payload)

    def create_comment(self, number: int, body: str) -> CommentInfo:
        """Create a comment on an issue."""
        response = self._request(
            "POST",
            f"/repos/{self.repo}/issues/{number}/comments",
            json={"body": body},
        )
        data = response.json()
        return CommentInfo(id=data["id"], url=data["html_url"])

    def add_labels(self, number: int, labels: list[str]) -> None:
        """Add labels to an issue."""
        self._request(
            "POST",
            f"/repos/{self.repo}/issues/{number}/labels",
            json={"labels": labels},
        )

    def ensure_label(
        self, name: str, color: str, description: str
    ) -> None:
        """Ensure a label exists (create or already exists)."""
        try:
            self._request(
                "POST",
                f"/repos/{self.repo}/labels",
                json={"name": name, "color": color, "description": description},
            )
        except GitHubError as e:
            # 422 means label already exists
            if e.status != 422:
                raise

    def create_pull(
        self,
        *,
        title: str,
        body: str,
        head: str,
        base: str,
        draft: bool,
    ) -> PullInfo:
        """Create a pull request."""
        response = self._request(
            "POST",
            f"/repos/{self.repo}/pulls",
            json={
                "title": title,
                "body": body,
                "head": head,
                "base": base,
                "draft": draft,
            },
        )
        data = response.json()
        return PullInfo(
            number=data["number"],
            url=data["html_url"],
            title=data["title"],
            state=data["state"],
            draft=data.get("draft", False),
            merged_at=None,
            merge_commit_sha=None,
            head_ref=data["head"]["ref"],
            head_sha=data["head"]["sha"],
        )

    def close_issue(self, number: int) -> None:
        """Close an issue."""
        self._request(
            "PATCH",
            f"/repos/{self.repo}/issues/{number}",
            json={"state": "closed"},
        )

    def close_pull(self, number: int) -> None:
        """Close a pull request."""
        self._request(
            "PATCH",
            f"/repos/{self.repo}/pulls/{number}",
            json={"state": "closed"},
        )

    def delete_branch(self, branch: str) -> None:
        """Delete a branch."""
        self._request("DELETE", f"/repos/{self.repo}/git/refs/heads/{branch}")
