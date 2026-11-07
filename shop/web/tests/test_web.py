"""shop-web の単体テスト（shop-api は httpx.MockTransport で代替）。"""

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from shop_web.config import Settings, load_settings
from shop_web.main import SECURITY_HEADERS, create_app

STATIC_DIR = Path(__file__).resolve().parents[1] / "static"


class FakeShopApi:
    """shop-api の最小モック。受け取ったリクエストを記録する。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.faults: dict[str, Any] = {"coupon_bug_enabled": False, "payment_latency_ms": 0}
        self.fail_connect = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail_connect:
            raise httpx.ConnectError("connection refused", request=request)
        path = request.url.path
        if path == "/v1/products":
            return httpx.Response(200, json=[{"id": "prd-1", "name": "Coat"}])
        if path == "/v1/customers/cust-tanaka-vip":
            return httpx.Response(200, json={"customer_id": "cust-tanaka-vip", "tier": "vip"})
        if path.startswith("/v1/customers/"):
            return httpx.Response(404, json={"detail": "customer not found"})
        if path == "/v1/cart/quote":
            body = json.loads(request.content)
            if body.get("coupon_code") == "NOPE":
                return httpx.Response(400, json={"detail": "無効なクーポンコードです: NOPE"})
            if body.get("coupon_code") == "BOOM":
                return httpx.Response(500, json={"detail": "pricing calculation failed"})
            return httpx.Response(200, json={"total_jpy": 1100, "earned_points": 100})
        if path == "/v1/orders" and request.method == "POST":
            return httpx.Response(202, json={"order_id": "ord-1", "status": "pending"})
        if path == "/v1/orders" and request.method == "GET":
            return httpx.Response(200, json=[{"order_id": "ord-1", "customer_id": request.url.params["customer_id"]}])
        if path == "/v1/orders/ord-1":
            return httpx.Response(200, json={"order_id": "ord-1", "status": "completed"})
        if path == "/internal/faults" and request.method == "GET":
            return httpx.Response(200, json=self.faults)
        if path == "/internal/faults" and request.method == "PUT":
            self.faults = json.loads(request.content)
            return httpx.Response(200, json=self.faults)
        return httpx.Response(404, json={"detail": "not found"})


@pytest.fixture
def fake() -> FakeShopApi:
    return FakeShopApi()


def make_client(fake: FakeShopApi, settings: Settings | None = None, **kwargs: Any) -> TestClient:
    settings = settings or Settings(api_url="http://shop-api.test", static_dir=STATIC_DIR)
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    return TestClient(create_app(settings, http, **kwargs))


# ---- 静的配信・セキュリティヘッダー ----------------------------------------------------


def test_index_serves_html_with_security_headers(fake: FakeShopApi) -> None:
    client = make_client(fake)
    res = client.get("/")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert "Cymbal Store" in res.text
    for name, value in SECURITY_HEADERS.items():
        assert res.headers[name] == value
    assert "'unsafe-inline'" not in res.headers["Content-Security-Policy"]


def test_static_assets_and_api_share_security_headers(fake: FakeShopApi) -> None:
    client = make_client(fake)
    for path in ("/static/app.js", "/static/styles.css", "/api/products", "/healthz"):
        res = client.get(path)
        assert res.status_code == 200, path
        assert res.headers["X-Frame-Options"] == "DENY"
        assert res.headers["X-Content-Type-Options"] == "nosniff"
        assert res.headers["Referrer-Policy"] == "no-referrer"


# ---- shop-api プロキシ ------------------------------------------------------------------


def test_proxy_get_and_status_passthrough(fake: FakeShopApi) -> None:
    client = make_client(fake)
    assert client.get("/api/products").json() == [{"id": "prd-1", "name": "Coat"}]
    assert client.get("/api/customers/cust-tanaka-vip").json()["tier"] == "vip"
    res = client.get("/api/customers/nobody")
    assert res.status_code == 404
    assert res.json()["detail"] == "customer not found"


def test_proxy_post_forwards_body_status_and_traceparent(fake: FakeShopApi) -> None:
    client = make_client(fake)
    trace = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    res = client.post("/api/cart/quote", json={"items": [], "coupon_code": ""}, headers={"traceparent": trace})
    assert res.status_code == 200
    assert res.json()["total_jpy"] == 1100
    upstream = fake.requests[-1]
    assert upstream.method == "POST"
    assert upstream.url == "http://shop-api.test/v1/cart/quote"
    assert upstream.headers["traceparent"] == trace
    assert json.loads(upstream.content) == {"items": [], "coupon_code": ""}

    assert client.post("/api/cart/quote", json={"coupon_code": "NOPE"}).status_code == 400
    assert client.post("/api/cart/quote", json={"coupon_code": "BOOM"}).status_code == 500

    res = client.post("/api/orders", json={"items": []})
    assert res.status_code == 202
    assert res.json()["order_id"] == "ord-1"
    assert client.get("/api/orders/ord-1").json()["status"] == "completed"


def test_proxy_forwards_query_string(fake: FakeShopApi) -> None:
    client = make_client(fake)
    res = client.get("/api/orders", params={"customer_id": "cust-sato-silver", "limit": 5})
    assert res.status_code == 200
    assert res.json()[0]["customer_id"] == "cust-sato-silver"
    assert fake.requests[-1].url.params["limit"] == "5"


def test_proxy_returns_503_when_upstream_unreachable(fake: FakeShopApi) -> None:
    client = make_client(fake)
    fake.fail_connect = True
    res = client.get("/api/products")
    assert res.status_code == 503
    assert "detail" in res.json()
    assert res.headers["X-Frame-Options"] == "DENY"


def test_proxy_attaches_id_token_authorization_header(fake: FakeShopApi) -> None:
    settings = Settings(api_url="https://shop-api.test", static_dir=STATIC_DIR)
    client = make_client(fake, settings, auth_headers=lambda: {"Authorization": "Bearer oidc-id-token"})
    res = client.get("/api/customers/cust-tanaka-vip")
    assert res.status_code == 200
    assert fake.requests[-1].headers["Authorization"] == "Bearer oidc-id-token"



# ---- Demo Drawer -------------------------------------------------------------------------


def test_demo_scenarios_and_faults_proxy_with_admin_token(fake: FakeShopApi) -> None:
    settings = Settings(api_url="http://shop-api.test", static_dir=STATIC_DIR, demo_admin_token="s3cret")
    client = make_client(fake, settings)
    scenarios = client.get("/api/demo/scenarios").json()
    assert [s["id"] for s in scenarios] == [1, 2, 3]
    assert scenarios[0]["faults"] == {"coupon_bug_enabled": True}
    assert scenarios[1]["faults"] == {"payment_latency_ms": 20000, "bypass_idempotency_lock": True}

    assert client.get("/api/demo/faults").json()["coupon_bug_enabled"] is False
    assert fake.requests[-1].headers["X-Demo-Admin-Token"] == "s3cret"
    res = client.put("/api/demo/faults", json={"coupon_bug_enabled": True, "payment_latency_ms": 0})
    assert res.status_code == 200
    assert res.json()["coupon_bug_enabled"] is True
    assert fake.requests[-1].method == "PUT"


def test_demo_burst_runs_job_in_background(fake: FakeShopApi) -> None:
    captured: list[argparse.Namespace] = []

    def fake_run(args: argparse.Namespace) -> dict[str, Any]:
        captured.append(args)
        return {"scenario": args.scenario, "sent": args.normal + args.abnormal, "http_5xx": 5}

    settings = Settings(api_url="http://shop-api.test", static_dir=STATIC_DIR, intake_url="http://intake.test", project="p")
    client = make_client(fake, settings, burst_runner=fake_run)
    res = client.post("/api/demo/burst", json={"scenario": 1, "normal": 3, "abnormal": 2})
    assert res.status_code == 202
    job_id = res.json()["job_id"]

    deadline = time.monotonic() + 5
    job = client.get(f"/api/demo/jobs/{job_id}").json()
    while job["state"] == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
        job = client.get(f"/api/demo/jobs/{job_id}").json()
    assert job["state"] == "done"
    assert job["error"] is None
    assert job["summary"] == {"scenario": 1, "sent": 5, "http_5xx": 5}

    args = captured[0]
    assert args.api_url == "http://shop-api.test"
    assert args.intake_url == "http://intake.test"
    assert args.project == "p"
    assert args.keep_faults is True
    assert args.no_alert is False
    assert args.settle_s == 90

    assert client.get("/api/demo/jobs/unknown").status_code == 404
    assert client.post("/api/demo/burst", json={"scenario": 9}).status_code == 422


def test_demo_burst_reports_failure(fake: FakeShopApi) -> None:
    def failing_run(args: argparse.Namespace) -> dict[str, Any]:
        raise RuntimeError("intake down")

    client = make_client(fake, burst_runner=failing_run)
    job_id = client.post("/api/demo/burst", json={"scenario": 2}).json()["job_id"]
    deadline = time.monotonic() + 5
    job = client.get(f"/api/demo/jobs/{job_id}").json()
    while job["state"] == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
        job = client.get(f"/api/demo/jobs/{job_id}").json()
    assert job["state"] == "failed"
    assert "intake down" in job["error"]


def test_demo_burst_uses_scenarios_run_by_default(fake: FakeShopApi, monkeypatch: pytest.MonkeyPatch) -> None:
    from shop_scenarios import burst

    monkeypatch.setattr(burst, "run", lambda args: {"scenario": args.scenario, "stubbed": True})
    client = make_client(fake)
    job_id = client.post("/api/demo/burst", json={"scenario": 3}).json()["job_id"]
    deadline = time.monotonic() + 5
    job = client.get(f"/api/demo/jobs/{job_id}").json()
    while job["state"] == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
        job = client.get(f"/api/demo/jobs/{job_id}").json()
    assert job == {**job, "state": "done", "summary": {"scenario": 3, "stubbed": True}}


def test_demo_routes_disabled(fake: FakeShopApi) -> None:
    settings = Settings(api_url="http://shop-api.test", static_dir=STATIC_DIR, demo_drawer_enabled=False)
    client = make_client(fake, settings)
    assert client.get("/api/demo/scenarios").status_code == 404
    assert client.get("/api/demo/faults").status_code == 404
    assert client.post("/api/demo/burst", json={"scenario": 1}).status_code == 404
    # 通常のストア機能は利用できる
    assert client.get("/api/products").status_code == 200


def test_load_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_URL", "http://api.internal/")
    monkeypatch.setenv("DEMO_DRAWER_ENABLED", "false")
    monkeypatch.setenv("INTAKE_AUTH", "1")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "my-proj")
    settings = load_settings()
    assert settings.api_url == "http://api.internal"
    assert settings.demo_drawer_enabled is False
    assert settings.intake_auth is True
    assert settings.project == "my-proj"
    assert settings.static_dir.is_dir()


# ---- 静的ファイルの検査（XSS 対策の規約） ------------------------------------------------


def test_app_js_avoids_html_string_injection() -> None:
    source = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    forbidden = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|javascript:")
    assert forbidden.search(source) is None, forbidden.search(source)


def test_index_html_has_no_inline_script_or_handlers() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    # インライン本文を持つ <script> は不可。外部ファイルの読み込みのみ許可。
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None
    for body in re.findall(r"<script[^>]*>(.*?)</script>", html, re.DOTALL):
        assert body.strip() == "", f"インラインスクリプトは禁止: {body[:60]!r}"
    assert re.search(r"<style\b", html) is None
    assert re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE) is None
    assert re.search(r"\sstyle\s*=", html, re.IGNORECASE) is None
    assert re.search(r"javascript:", html, re.IGNORECASE) is None
    assert re.search(r"https?://", html) is None, "外部 CDN / Web フォントは使用しない"
    assert '<script src="/static/app.js" defer></script>' in html
    assert '<link rel="stylesheet" href="/static/styles.css">' in html


def test_styles_css_has_no_external_resources() -> None:
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    assert re.search(r"@import|url\(\s*['\"]?https?:", css) is None
