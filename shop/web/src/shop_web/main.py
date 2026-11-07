"""shop-web: Cymbal Store のストアフロント BFF（Backend for Frontend）。

- ``GET  /`` と ``/static/*``        フレームワーク不使用の静的フロントエンドを配信
- ``/api/products`` ほか              shop-api（``API_URL``）へのプロキシ（メソッド・ボディ・クエリ・ステータスを透過）
- ``/api/demo/*``                     プレゼンター用 Demo Drawer API（フォルト操作・バースト注文の起動と進捗）

ブラウザは shop-api に直接アクセスせず、常に同一オリジンの本サービスを経由する。
全レスポンスに CSP 等のセキュリティヘッダーを付与し、インラインスクリプトは許可しない。
"""

import argparse
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from shop_common import (
    configure_logging,
    id_token_headers_provider,
    log_context,
    trace_from_headers,
)
from shop_common.models import BRAND_NAME
from shop_scenarios import burst

from shop_web.config import Settings, load_settings

logger = logging.getLogger(__name__)

SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

# ブラウザ → shop-api へ透過するリクエストヘッダー（それ以外は転送しない）
_FORWARD_HEADERS = ("traceparent", "x-cloud-trace-context", "content-type", "accept")

BurstRunner = Callable[[argparse.Namespace], dict[str, Any]]
JobState = Literal["running", "done", "failed"]


class BurstRequest(BaseModel):
    """Demo Drawer からのバースト注文リクエスト。"""

    scenario: Literal[1, 2, 3]
    normal: int = Field(default=15, ge=0, le=200)
    abnormal: int = Field(default=5, ge=0, le=200)


class JobRegistry:
    """バックグラウンドで実行するバーストジョブの状態（プロセス内）。"""

    def __init__(self, max_jobs: int = 20) -> None:
        self._jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self._max_jobs = max_jobs

    def create(self, scenario: int) -> dict[str, Any]:
        job = {
            "job_id": uuid4().hex[:12],
            "state": "running",
            "scenario": scenario,
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "summary": None,
            "error": None,
        }
        with self._lock:
            self._jobs[job["job_id"]] = job
            while len(self._jobs) > self._max_jobs:
                self._jobs.popitem(last=False)
        return dict(job)

    def finish(self, job_id: str, *, summary: dict[str, Any] | None, error: str | None) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job["state"] = "failed" if error else "done"
            job["summary"] = summary
            job["error"] = error
            job["finished_at"] = datetime.now(UTC).isoformat()

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def has_running(self) -> bool:
        with self._lock:
            return any(job["state"] == "running" for job in self._jobs.values())


def create_app(
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
    *,
    burst_runner: BurstRunner | None = None,
    auth_headers: Callable[[], dict[str, str]] | None = None,
) -> FastAPI:
    """依存を注入してアプリを組み立てる（テストでは ``http_client`` に MockTransport を渡す）。"""
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=settings.proxy_timeout_s)
    get_auth_headers = auth_headers or id_token_headers_provider(settings.api_url)
    jobs = JobRegistry()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if owns_client:
            await client.aclose()

    app = FastAPI(title="shop-web", description=f"{BRAND_NAME} Storefront BFF", lifespan=lifespan)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response: Response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response

    # ---- 静的フロントエンド ------------------------------------------------------------

    index_html = settings.static_dir / "index.html"
    app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(index_html, media_type="text/html")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "shop-web"}

    # ---- shop-api プロキシ ---------------------------------------------------------------

    async def proxy(request: Request, upstream_path: str, extra_headers: dict[str, str] | None = None) -> Response:
        """リクエストを shop-api へ転送し、ステータスコードとボディをそのまま返す。"""
        headers = {name: request.headers[name] for name in _FORWARD_HEADERS if name in request.headers}
        headers.update(get_auth_headers())
        if extra_headers:
            headers.update(extra_headers)
        body = await request.body()
        with log_context(trace=trace_from_headers(request.headers, settings.project), upstream=upstream_path):
            try:
                upstream = await client.request(
                    request.method,
                    f"{settings.api_url}{upstream_path}",
                    params=request.query_params.multi_items(),
                    content=body if body else None,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                logger.error("upstream_unavailable", extra={"cause": repr(exc), "api_url": settings.api_url})
                return JSONResponse(
                    status_code=503,
                    content={"detail": "注文 API に接続できません。時間をおいて再度お試しください。"},
                )
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type", "application/json"),
        )

    @app.get("/api/products")
    async def products(request: Request) -> Response:
        return await proxy(request, "/v1/products")

    @app.get("/api/customers/{customer_id}")
    async def customer(customer_id: str, request: Request) -> Response:
        return await proxy(request, f"/v1/customers/{customer_id}")

    @app.post("/api/cart/quote")
    async def quote(request: Request) -> Response:
        return await proxy(request, "/v1/cart/quote")

    @app.api_route("/api/orders", methods=["GET", "POST"])
    async def orders(request: Request) -> Response:
        return await proxy(request, "/v1/orders")

    @app.get("/api/orders/{order_id}")
    async def order(order_id: str, request: Request) -> Response:
        return await proxy(request, f"/v1/orders/{order_id}")

    # ---- Demo Drawer（プレゼンター操作） ---------------------------------------------------

    if settings.demo_drawer_enabled:
        _register_demo_routes(app, settings, proxy, jobs, burst_runner or burst.run)

    return app


def _register_demo_routes(
    app: FastAPI,
    settings: Settings,
    proxy: Callable[..., Any],
    jobs: JobRegistry,
    run_burst: BurstRunner,
) -> None:
    """``/api/demo/*`` を登録する。``DEMO_DRAWER_ENABLED=false`` のときは呼ばれない（404 になる）。"""
    admin_headers = {"X-Demo-Admin-Token": settings.demo_admin_token} if settings.demo_admin_token else {}

    @app.get("/api/demo/scenarios")
    def scenarios() -> list[dict[str, Any]]:
        return [
            {
                "id": scenario_id,
                "name": meta["name"],
                "title": meta["title"],
                "faults": meta["faults"].model_dump(exclude_defaults=True),
            }
            for scenario_id, meta in sorted(burst.SCENARIOS.items())
        ]

    @app.api_route("/api/demo/faults", methods=["GET", "PUT"])
    async def faults(request: Request) -> Response:
        return await proxy(request, "/internal/faults", admin_headers)

    @app.post("/api/demo/burst", status_code=202)
    def start_burst(body: BurstRequest) -> dict[str, Any]:
        if jobs.has_running():
            raise HTTPException(status_code=409, detail="別のバースト注文を実行中です。完了を待ってから再度実行してください。")
        job = jobs.create(body.scenario)
        args = argparse.Namespace(
            scenario=body.scenario,
            api_url=settings.api_url,
            intake_url=settings.intake_url,
            project=settings.project,
            revision=settings.revision,
            normal=body.normal,
            abnormal=body.abnormal,
            settle_s=90.0,
            fault_settle_s=2.5,
            timeout_s=30.0,
            auth=settings.intake_auth,
            no_alert=False,
            keep_faults=True,
        )

        def worker() -> None:
            with log_context(job_id=job["job_id"], scenario=body.scenario):
                logger.info("demo_burst_started", extra={"normal": body.normal, "abnormal": body.abnormal})
                try:
                    summary = run_burst(args)
                except Exception as exc:  # noqa: BLE001 - ジョブ状態として呼び出し元に返す
                    logger.exception("demo_burst_failed")
                    jobs.finish(job["job_id"], summary=None, error=f"{type(exc).__name__}: {exc}")
                    return
                logger.info("demo_burst_finished", extra={"summary": summary})
                jobs.finish(job["job_id"], summary=summary, error=None)

        threading.Thread(target=worker, name=f"burst-{job['job_id']}", daemon=True).start()
        return {"job_id": job["job_id"], "state": "running", "scenario": body.scenario}

    @app.get("/api/demo/jobs/{job_id}")
    def job_status(job_id: str) -> dict[str, Any]:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job


def build_app() -> FastAPI:
    """uvicorn ``--factory`` 用のエントリポイント。"""
    configure_logging("shop-web")
    settings = load_settings()
    logger.info(
        "shop_web_mode",
        extra={
            "api_url": settings.api_url,
            "intake_url": settings.intake_url or None,
            "demo_drawer_enabled": settings.demo_drawer_enabled,
            "static_dir": str(settings.static_dir),
        },
    )
    return create_app(settings)
