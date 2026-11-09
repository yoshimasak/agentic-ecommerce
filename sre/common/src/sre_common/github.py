"""GitHub API client and GitHub App installation token provider."""

import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
from urllib.parse import quote

from google.auth import crypt, jwt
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


def _raise_github_error(response: httpx.Response) -> None:
    """HTTP エラー応答から GitHubError を送出する。"""
    try:
        body = response.json()
        if not isinstance(body, dict):
            body = {}
    except ValueError:
        body = {}

    message = body.get("message")
    if not isinstance(message, str):
        message = response.text or "Unknown error"

    errors: list[str] = []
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


class GitHubAppTokenProvider:
    """GitHub App の秘密鍵（PEM）から RS256 JWT を署名し、Installation Access Token を動的発行・キャッシュするプロバイダ。"""

    def __init__(
        self,
        *,
        repo: str,
        app_id: str | int,
        private_key: str,
        http: httpx.Client,
        permissions: dict[str, str] | None = None,
        installation_id: int | None = None,
        app_slug: str | None = None,
        bot_user_id: int | None = None,
        base_url: str = "https://api.github.com",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        min_valid_s: int = 600,
    ):
        self.repo = repo
        self.app_id = str(app_id).strip()
        self.private_key = private_key.strip()
        self._signer = crypt.RSASigner.from_string(self.private_key)
        self.http = http
        self.permissions = dict(permissions) if permissions else None
        self.installation_id = int(installation_id) if installation_id is not None else None
        self.app_slug = app_slug.strip() if app_slug else None
        self.bot_user_id = int(bot_user_id) if bot_user_id is not None else None
        self.base_url = base_url.rstrip("/")
        self.timeout = 20.0
        self._clock = clock
        self._min_valid_s = min_valid_s
        self._cached_token: str | None = None
        self._expires_at: datetime | None = None
        self._bot_author_resolved = False

    def __repr__(self) -> str:
        return (
            f"GitHubAppTokenProvider(repo={self.repo!r}, app_id={self.app_id!r}, "
            f"installation_id={self.installation_id!r})"
        )

    def _mint_jwt(self) -> str:
        """GitHub App 認証用の有効期間 10 分の RS256 JWT を生成する。"""
        now_ts = int(self._clock().timestamp())
        payload = {
            "iat": now_ts - 60,
            "exp": now_ts + 540,
            "iss": self.app_id,
        }
        encoded = jwt.encode(self._signer, payload)
        return encoded.decode("ascii") if isinstance(encoded, bytes) else str(encoded)

    def _app_request(
        self, method: str, path: str, *, bearer: str, json_body: dict | None = None
    ) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {bearer}",
            "Accept": "application/vnd.github+json",
        }
        response = self.http.request(
            method,
            f"{self.base_url}{path}",
            headers=headers,
            json=json_body,
            timeout=self.timeout,
        )
        if not response.is_success:
            _raise_github_error(response)
        return response

    def _ensure_installation(self, app_jwt: str) -> int:
        """対象リポジトリの Installation ID と App Slug を解決する。"""
        if self.installation_id is not None and self.app_slug:
            return self.installation_id
        response = self._app_request(
            "GET", f"/repos/{self.repo}/installation", bearer=app_jwt
        )
        data = response.json()
        if self.installation_id is None:
            self.installation_id = int(data["id"])
        if not self.app_slug and isinstance(data.get("app_slug"), str):
            self.app_slug = data["app_slug"]
        return self.installation_id

    def token(self, *, min_valid_s: int | None = None) -> str:
        """有効期限が十分に残っている Installation Access Token（ghs_...）を返す。"""
        margin = timedelta(
            seconds=self._min_valid_s if min_valid_s is None else min_valid_s
        )
        now = self._clock()
        if (
            self._cached_token is not None
            and self._expires_at is not None
            and self._expires_at - now > margin
        ):
            return self._cached_token

        app_jwt = self._mint_jwt()
        installation_id = self._ensure_installation(app_jwt)
        repo_name = self.repo.split("/", 1)[-1]
        body: dict[str, object] = {"repositories": [repo_name]}
        if self.permissions:
            body["permissions"] = self.permissions
        response = self._app_request(
            "POST",
            f"/app/installations/{installation_id}/access_tokens",
            bearer=app_jwt,
            json_body=body,
        )
        data = response.json()
        self._cached_token = str(data["token"])
        expires_raw = str(data["expires_at"]).replace("Z", "+00:00")
        self._expires_at = datetime.fromisoformat(expires_raw)
        return self._cached_token

    def __call__(self) -> str:
        return self.token()

    def git_author(self) -> tuple[str, str]:
        """GitHub App の Bot アカウントに対応する Git Author (name, email) を返す。"""
        access_token = self.token()
        slug = self.app_slug or "sre-agent"
        bot_login = f"{slug}[bot]"
        if self.bot_user_id is None and not self._bot_author_resolved:
            self._bot_author_resolved = True
            try:
                resp = self._app_request(
                    "GET",
                    f"/users/{quote(bot_login, safe='')}",
                    bearer=access_token,
                )
                user_data = resp.json()
                if isinstance(user_data.get("id"), int):
                    self.bot_user_id = user_data["id"]
            except GitHubError:
                pass
        if self.bot_user_id is not None:
            return (bot_login, f"{self.bot_user_id}+{bot_login}@users.noreply.github.com")
        return (bot_login, f"{bot_login}@users.noreply.github.com")


def parse_github_credential(
    raw: str,
    *,
    repo: str,
    http: httpx.Client,
    permissions: dict[str, str] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str | GitHubAppTokenProvider:
    """環境変数または Secret Manager の文字列を解釈し、固定トークンまたは GitHubAppTokenProvider を返す。

    JSON オブジェクト形式（``{"app_id": "...", "private_key": "-----BEGIN ..."}``）の場合は
    GitHubAppTokenProvider を構築し、それ以外の文字列はそのままトークンとして扱う。
    """
    stripped = raw.strip()
    if not stripped.startswith("{"):
        return stripped
    try:
        data = json.loads(stripped)
    except ValueError as exc:
        raise ValueError("GitHub credential JSON could not be parsed") from exc
    if not isinstance(data, dict) or not data.get("app_id") or not data.get("private_key"):
        raise ValueError("GitHub App credential JSON requires 'app_id' and 'private_key'")
    effective_perms = permissions or data.get("permissions")
    return GitHubAppTokenProvider(
        repo=repo,
        app_id=data["app_id"],
        private_key=str(data["private_key"]),
        http=http,
        permissions=effective_perms if isinstance(effective_perms, dict) else None,
        installation_id=data.get("installation_id"),
        app_slug=data.get("app_slug"),
        bot_user_id=data.get("bot_user_id"),
        clock=clock,
    )


class GitHubClient:
    """GitHub API client."""

    def __init__(
        self, repo: str, token: str | Callable[[], str], http: httpx.Client
    ):
        self.repo = repo
        self._token_source = token
        self.http = http
        self.base_url = "https://api.github.com"
        self.timeout = 20.0

    @property
    def token(self) -> str:
        """現在有効なベアラートークン文字列を返す（GitHub App の場合は必要に応じて自動更新）。"""
        if callable(self._token_source):
            return self._token_source()
        return self._token_source

    @token.setter
    def token(self, value: str | Callable[[], str]) -> None:
        self._token_source = value

    @property
    def uses_github_app(self) -> bool:
        """GitHub App トークンプロバイダで動作しているかどうかを返す。"""
        return isinstance(self._token_source, GitHubAppTokenProvider)

    def git_author(self, default: tuple[str, str]) -> tuple[str, str]:
        """GitHub App 利用時は Bot の (name, email)、固定トークン時は *default* を返す。"""
        if isinstance(self._token_source, GitHubAppTokenProvider):
            return self._token_source.git_author()
        return default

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
            _raise_github_error(response)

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

    def get_issue(self, number: int) -> IssueInfo | None:
        """指定した番号の GitHub Issue を取得する（存在しない場合や PR の場合は None）。"""
        try:
            response = self._request("GET", f"/repos/{self.repo}/issues/{number}")
        except GitHubError as e:
            if e.status == 404:
                return None
            raise
        data = response.json()
        if "pull_request" in data:
            return None
        return IssueInfo(
            number=data["number"],
            url=data["html_url"],
            title=data["title"],
            body=data.get("body") or "",
            state=data["state"],
        )

    def list_issue_comments(
        self, number: int, *, limit: int = 30
    ) -> list[dict[str, str]]:
        """指定した Issue のコメント一覧（author, body, created_at）を取得する。"""
        per_page = max(1, min(limit, 100))
        response = self._request(
            "GET",
            f"/repos/{self.repo}/issues/{number}/comments",
            params={"per_page": str(per_page)},
        )
        items = response.json()
        results: list[dict[str, str]] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            user = item.get("user") or {}
            results.append(
                {
                    "author": str(user.get("login") or ""),
                    "user_type": str(user.get("type") or ""),
                    "body": str(item.get("body") or ""),
                    "created_at": str(item.get("created_at") or ""),
                }
            )
        return results[:limit]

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
