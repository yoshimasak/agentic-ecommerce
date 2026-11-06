import base64
import json
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import pytest

from sre_common.github import (
    GitHubAppTokenProvider,
    GitHubClient,
    GitHubError,
    git_auth_env,
    is_draft_unsupported,
    parse_github_credential,
)


def test_requests_carry_bearer_and_accept_headers():
    request_headers = {}

    def mock_handler(request: httpx.Request):
        nonlocal request_headers
        request_headers = dict(request.headers)
        return httpx.Response(200, json={"sha": "abc123"})

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    client.head_sha()

    assert request_headers["authorization"] == "Bearer ghp_test"
    assert request_headers["accept"] == "application/vnd.github+json"


def test_get_pull_maps_fields_and_404_is_none():
    def mock_handler(request: httpx.Request):
        if "/pulls/7" in str(request.url):
            return httpx.Response(200, json={
                "number": 7,
                "html_url": "https://github.com/yoshimasak/agentic-ecommerce/pull/7",
                "title": "Refactor API",
                "state": "closed",
                "draft": False,
                "merged_at": "2026-11-02T10:00:00Z",
                "merge_commit_sha": "abc123def",
                "head": {
                    "ref": "feature/refactor",
                    "sha": "def456abc"
                }
            })
        elif "/pulls/999" in str(request.url):
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(500)

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    pr = client.get_pull(7)
    assert pr is not None
    assert pr.number == 7
    assert pr.head_ref == "feature/refactor"
    assert pr.merged_at == datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
    assert pr.merge_commit_sha == "abc123def"

    pr_none = client.get_pull(999)
    assert pr_none is None


def test_error_status_raises_github_error_with_message():
    def mock_handler(request: httpx.Request):
        return httpx.Response(422, json={
            "message": "Validation Failed",
            "errors": []
        })

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    with pytest.raises(GitHubError) as exc_info:
        client.head_sha()

    assert exc_info.value.status == 422
    assert exc_info.value.message == "Validation Failed"


def test_draft_refusal_is_detected_from_nested_errors():
    # Test by sending the 422 body through the client
    def mock_handler_nested(request: httpx.Request):
        return httpx.Response(422, json={
            "message": "Validation Failed",
            "errors": [
                {
                    "resource": "PullRequest",
                    "code": "custom",
                    "message": "Draft pull requests are not supported in this repository."
                }
            ]
        })

    transport = httpx.MockTransport(mock_handler_nested)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    try:
        client.head_sha()
        assert False, "Should have raised GitHubError"
    except GitHubError as err1:
        assert is_draft_unsupported(err1) is True

    # Top-level message
    def mock_handler_top(request: httpx.Request):
        return httpx.Response(422, json={
            "message": "Draft pull requests are not supported in this repository.",
            "errors": []
        })

    transport = httpx.MockTransport(mock_handler_top)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    try:
        client.head_sha()
        assert False, "Should have raised GitHubError"
    except GitHubError as err2:
        assert is_draft_unsupported(err2) is True

    # Different 422 error
    def mock_handler_different(request: httpx.Request):
        return httpx.Response(422, json={
            "message": "Validation Failed",
            "errors": [
                {
                    "message": "A pull request already exists for yoshimasak:sre-agent/inc-20261102-093000-a1b2c3."
                }
            ]
        })

    transport = httpx.MockTransport(mock_handler_different)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    try:
        client.head_sha()
        assert False, "Should have raised GitHubError"
    except GitHubError as err3:
        assert is_draft_unsupported(err3) is False


def test_ensure_label_treats_422_as_existing():
    call_count = 0

    def mock_handler(request: httpx.Request):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # First call returns 201 (created)
            return httpx.Response(201, json={"name": "label1"})
        else:
            # Second call returns 422 (already exists)
            return httpx.Response(422, json={
                "message": "Validation Failed",
                "errors": [{"code": "already_exists"}]
            })

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    # Both should succeed
    client.ensure_label("label1", "ff0000", "Test label 1")
    client.ensure_label("label2", "00ff00", "Test label 2")


def test_list_issues_sends_label_since_and_skips_pull_requests():
    def mock_handler(request: httpx.Request):
        assert "labels=sre-agent" in str(request.url)
        assert "state=all" in str(request.url)
        # URL may or may not have colons encoded
        assert ("since=2026-11-02T09:30:00Z" in str(request.url) or
                "since=2026-11-02T09%3A30%3A00Z" in str(request.url))
        assert "per_page=100" in str(request.url)

        return httpx.Response(200, json=[
            {
                "number": 1,
                "html_url": "https://github.com/test/repo/issues/1",
                "title": "Issue 1",
                "body": "Body 1",
                "state": "open"
            },
            {
                "number": 2,
                "html_url": "https://github.com/test/repo/pull/2",
                "title": "PR 2",
                "body": "Body 2",
                "state": "open",
                "pull_request": {"url": "https://api.github.com/repos/test/repo/pulls/2"}
            },
            {
                "number": 3,
                "html_url": "https://github.com/test/repo/issues/3",
                "title": "Issue 3",
                "body": "Body 3",
                "state": "closed"
            }
        ])

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    issues = client.list_issues(
        label="sre-agent",
        since=datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
    )

    assert len(issues) == 2
    assert issues[0].number == 1
    assert issues[1].number == 3


def test_pulls_for_commit_parses_list():
    def mock_handler(request: httpx.Request):
        # Assert the correct path is used
        assert "/repos/yoshimasak/agentic-ecommerce/commits/abc123/pulls" in str(request.url)
        return httpx.Response(200, json=[
            {
                "number": 5,
                "html_url": "https://github.com/test/repo/pull/5",
                "title": "PR 5",
                "state": "closed",
                "draft": False,
                "merged_at": "2026-11-01T12:00:00Z",
                "merge_commit_sha": "merge123",
                "head": {
                    "ref": "feature/a",
                    "sha": "head123"
                }
            }
        ])

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    pulls = client.pulls_for_commit("abc123")
    assert len(pulls) == 1
    assert pulls[0].number == 5


def test_git_auth_env_uses_command_scope_extraheader():
    env = git_auth_env("ghp_test")

    expected_auth = base64.b64encode(b"x-access-token:ghp_test").decode()
    assert env["GIT_CONFIG_VALUE_0"] == f"AUTHORIZATION: basic {expected_auth}"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert env["GIT_CONFIG_COUNT"] == "1"


def test_find_open_pull_uses_query_params_and_filters_by_branch():
    """Test that find_open_pull uses query params and only returns matching branch."""
    def mock_handler(request: httpx.Request):
        # Assert query params are used (not JSON body on GET)
        url_str = str(request.url)
        assert "state=open" in url_str
        assert "head=yoshimasak:sre-agent/inc-20261102-093000-a1b2c3" in url_str or \
               "head=yoshimasak%3Asre-agent%2Finc-20261102-093000-a1b2c3" in url_str
        assert request.method == "GET"

        # Return multiple PRs including one with different branch
        return httpx.Response(200, json=[
            {
                "number": 99,
                "html_url": "https://github.com/test/repo/pull/99",
                "title": "Unrelated PR",
                "state": "open",
                "draft": False,
                "head": {
                    "ref": "feature/unrelated",
                    "sha": "xyz789"
                }
            },
            {
                "number": 100,
                "html_url": "https://github.com/test/repo/pull/100",
                "title": "SRE Agent PR",
                "state": "open",
                "draft": True,
                "head": {
                    "ref": "sre-agent/inc-20261102-093000-a1b2c3",
                    "sha": "abc123"
                }
            }
        ])

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    pr = client.find_open_pull("sre-agent/inc-20261102-093000-a1b2c3")
    assert pr is not None
    assert pr.number == 100
    assert pr.head_ref == "sre-agent/inc-20261102-093000-a1b2c3"


def test_3xx_response_raises_error():
    """Test that 3xx responses are treated as errors."""
    def mock_handler(request: httpx.Request):
        return httpx.Response(307, headers={"Location": "https://api.github.com/moved"})

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    with pytest.raises(GitHubError) as exc_info:
        client.head_sha()

    assert exc_info.value.status == 307


def test_html_502_error_handled():
    """Test that HTML 502 error is handled gracefully."""
    def mock_handler(request: httpx.Request):
        return httpx.Response(
            502,
            content=b"<html><body>Bad Gateway</body></html>",
            headers={"content-type": "text/html"}
        )

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    with pytest.raises(GitHubError) as exc_info:
        client.head_sha()

    assert exc_info.value.status == 502
    # Message should fall back to response text since body isn't JSON
    assert "Bad Gateway" in exc_info.value.message or "html" in exc_info.value.message.lower()


def test_resolve_commit_returns_none_for_422_no_commit_found():
    """Test that resolve_commit returns None for 422 'No commit found' errors."""
    def mock_handler(request: httpx.Request):
        return httpx.Response(422, json={
            "message": "No commit found for SHA: abc123nonexistent",
            "errors": []
        })

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    result = client.resolve_commit("abc123nonexistent")
    assert result is None


def test_string_errors_array_entry():
    """Test that string-form entries in errors[] are handled."""
    def mock_handler(request: httpx.Request):
        return httpx.Response(422, json={
            "message": "Validation Failed",
            "errors": [
                "String error 1",
                {"message": "Dict error"},
                "String error 2"
            ]
        })

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    with pytest.raises(GitHubError) as exc_info:
        client.head_sha()

    assert exc_info.value.status == 422
    assert "String error 1" in exc_info.value.errors
    assert "Dict error" in exc_info.value.errors
    assert "String error 2" in exc_info.value.errors
    assert len(exc_info.value.errors) == 3


def test_null_errors_and_message():
    """Test that null errors and message values are handled."""
    def mock_handler_null_errors(request: httpx.Request):
        return httpx.Response(422, json={
            "message": "Valid message",
            "errors": None
        })

    transport = httpx.MockTransport(mock_handler_null_errors)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    with pytest.raises(GitHubError) as exc_info:
        client.head_sha()

    assert exc_info.value.status == 422
    assert exc_info.value.message == "Valid message"
    assert exc_info.value.errors == []

    # Test null message
    def mock_handler_null_message(request: httpx.Request):
        return httpx.Response(422, json={
            "message": None,
            "errors": []
        })

    transport = httpx.MockTransport(mock_handler_null_message)
    http = httpx.Client(transport=transport)
    client = GitHubClient(repo="yoshimasak/agentic-ecommerce", token="ghp_test", http=http)

    with pytest.raises(GitHubError) as exc_info:
        client.head_sha()

    assert exc_info.value.status == 422
    # Should fall back to response.text
    assert exc_info.value.message is not None
    assert isinstance(exc_info.value.message, str)


def _generate_test_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


def test_github_app_token_provider_mints_caches_and_resolves_bot_author():
    """GitHub App の秘密鍵から Installation Access Token を動的発行・キャッシュし、Bot 名義を解決することを検証する。"""
    pem = _generate_test_pem()
    now = datetime(2026, 11, 6, 14, 0, tzinfo=UTC)
    calls: list[tuple[str, str, str, object]] = []
    mint_count = 0

    def mock_handler(request: httpx.Request):
        nonlocal mint_count
        auth = request.headers.get("authorization", "")
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, auth, body))
        if request.url.path == "/repos/yoshimasak/agentic-ecommerce/installation":
            return httpx.Response(
                200,
                json={"id": 889900, "app_slug": "cymbal-sre-agent"},
            )
        if request.url.path == "/app/installations/889900/access_tokens":
            mint_count += 1
            expires = (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
            return httpx.Response(
                201,
                json={"token": f"ghs_app_token_{mint_count}", "expires_at": expires},
            )
        if request.url.path in (
            "/users/cymbal-sre-agent[bot]",
            "/users/cymbal-sre-agent%5Bbot%5D",
        ):
            return httpx.Response(200, json={"id": 246810, "login": "cymbal-sre-agent[bot]"})
        if request.url.path == "/repos/yoshimasak/agentic-ecommerce/git/refs/heads/main":
            return httpx.Response(200, json={"sha": "deadbeef"})
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(mock_handler))
    raw_json = json.dumps({"app_id": "123456", "private_key": pem})
    provider = parse_github_credential(
        raw_json,
        repo="yoshimasak/agentic-ecommerce",
        http=http,
        permissions={"contents": "read", "issues": "read", "pull_requests": "read"},
        clock=lambda: now,
    )
    assert isinstance(provider, GitHubAppTokenProvider)
    assert pem not in repr(provider)

    client = GitHubClient("yoshimasak/agentic-ecommerce", provider, http)
    assert client.uses_github_app is True
    assert client.head_sha() == "deadbeef"
    # 2 回目の呼び出しはキャッシュされた ghs_ トークンを再利用する
    assert client.head_sha() == "deadbeef"
    assert mint_count == 1
    assert client.git_author(("fallback", "fallback@example.com")) == (
        "cymbal-sre-agent[bot]",
        "246810+cymbal-sre-agent[bot]@users.noreply.github.com",
    )

    # トークン発行時に permissions と repositories が指定されていることを確認
    token_calls = [c for c in calls if c[1] == "/app/installations/889900/access_tokens"]
    assert len(token_calls) == 1
    assert token_calls[0][3] == {
        "repositories": ["agentic-ecommerce"],
        "permissions": {"contents": "read", "issues": "read", "pull_requests": "read"},
    }

    # 有効期限の 5 分前（min_valid_s=600 未満）に進めると再発行される
    now = now + timedelta(minutes=55)
    assert client.token == "ghs_app_token_2"
    assert mint_count == 2
