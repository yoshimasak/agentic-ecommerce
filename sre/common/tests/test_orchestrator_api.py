import json

import httpx
import pytest

from sre_common.orchestrator_api import (
    OrchestratorClient,
    OrchestratorError,
    PullRequestCreate,
)


def test_client_posts_json_with_id_token():
    request_data = {}

    def mock_handler(request: httpx.Request):
        nonlocal request_data
        request_data = {
            "url": str(request.url),
            "method": request.method,
            "headers": dict(request.headers),
            "body": request.content.decode(),
            "json": json.loads(request.content.decode())
        }
        return httpx.Response(200, json={
            "number": 42,
            "url": "https://github.com/test/repo/pull/42",
            "draft": True,
            "branch": "sre-agent/inc-test",
            "head_sha": "abc123",
            "created": True
        })

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)

    token_calls = []

    def id_token_provider():
        token_calls.append(True)
        return "tok"

    client = OrchestratorClient(
        base_url="https://sre-orchestrator-test.run.app",
        http=http,
        id_token=id_token_provider
    )

    pr_create = PullRequestCreate(
        incident_id="inc-test",
        issue_number=10,
        base_sha="base123",
        title="Test PR",
        body="Test body",
        patch="diff --git a/shop/test.py"
    )

    result = client.create_pull_request(pr_create)

    assert request_data["url"] == "https://sre-orchestrator-test.run.app/v1/pull-requests"
    assert request_data["method"] == "POST"
    assert request_data["headers"]["authorization"] == "Bearer tok"
    # Assert the posted JSON body
    assert request_data["json"] == {
        "incident_id": "inc-test",
        "issue_number": 10,
        "base_sha": "base123",
        "title": "Test PR",
        "body": "Test body",
        "patch": "diff --git a/shop/test.py"
    }
    assert len(token_calls) == 1
    assert result.number == 42


def test_client_raises_orchestrator_error_on_422():
    def mock_handler(request: httpx.Request):
        return httpx.Response(422, json={"detail": "Patch policy violation"})

    transport = httpx.MockTransport(mock_handler)
    http = httpx.Client(transport=transport)

    client = OrchestratorClient(
        base_url="https://test.run.app",
        http=http,
        id_token=lambda: "tok"
    )

    pr_create = PullRequestCreate(
        incident_id="inc-test",
        issue_number=10,
        base_sha="base123",
        title="Test PR",
        body="Test body",
        patch="diff --git a/infra/bad.tf"
    )

    with pytest.raises(OrchestratorError) as exc_info:
        client.create_pull_request(pr_create)

    assert exc_info.value.status == 422
    assert "Patch policy violation" in exc_info.value.detail


def test_id_token_provider_caches_for_50_minutes():
    """Test that id_token_provider caches tokens for exactly 50 minutes (3000s)."""
    import time

    # Mock the fetch_id_token function
    original_fetch = __import__('google.oauth2.id_token', fromlist=['fetch_id_token']).fetch_id_token

    call_count = 0
    def mock_fetch(request, audience):
        nonlocal call_count
        call_count += 1
        return f"token-{call_count}"

    # Patch it
    import google.oauth2.id_token
    google.oauth2.id_token.fetch_id_token = mock_fetch

    try:
        from sre_common.orchestrator_api import id_token_provider

        provider = id_token_provider("https://test.run.app")

        # Fresh import - should fetch
        token1 = provider()
        assert token1 == "token-1"
        assert call_count == 1

        # Immediate re-call - should use cache
        token2 = provider()
        assert token2 == "token-1"
        assert call_count == 1

        # Get the cache dict from closure
        cache = None
        for cell in provider.__closure__:
            obj = cell.cell_contents
            if isinstance(obj, dict) and "token" in obj and "fetch_time" in obj:
                cache = obj
                break

        assert cache is not None

        # Simulate 2999s later (should still use cache)
        cache["fetch_time"] = time.time() - 2999
        token3 = provider()
        assert token3 == "token-1"
        assert call_count == 1

        # Simulate 3000s later (exactly at boundary - should refetch)
        cache["fetch_time"] = time.time() - 3000
        token4 = provider()
        assert token4 == "token-2"
        assert call_count == 2

    finally:
        # Restore original
        google.oauth2.id_token.fetch_id_token = original_fetch
