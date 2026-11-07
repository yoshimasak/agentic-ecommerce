"""shop-worker: Cloud Tasks から ``POST /invoke`` で決済タスクを受け取り処理する。

処理ステップ（``step_path`` に記録）: ``claim`` → ``authorize_capture`` → ``grant_points`` → ``notify_api``

Scenario 2（非同期決済ワーカーの遅延とリトライ嵐 / 二重決済）:
- ``faults.payment_latency_ms`` がディスパッチ期限を超えるとゲートウェイがタイムアウトし、
  このエンドポイントは 504 を返す。Cloud Tasks はそれを失敗とみなし再配信する（``attempt`` が増える）。
- 通常はべき等性クレームが再配信を吸収する（``duplicate_delivery_ignored`` / ``duplicate_delivery_in_progress``）。
- ``faults.bypass_idempotency_lock`` が ON のときはクレームを確認せずに決済を実行してしまうため、
  再配信のたびに請求が走り ``charge_count >= 2`` の二重決済が発生する。
"""

import logging
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import FastAPI, Header, Request, Response
from shop_common import (
    FaultReader,
    FaultStore,
    InMemoryFaultStore,
    configure_logging,
    id_token_headers_provider,
    log_context,
    trace_from_headers,
)
from shop_common.faults import FirestoreFaultStore
from shop_common.models import PaymentTask

from shop_worker.claims import ClaimStore, FirestoreClaimStore, InMemoryClaimStore
from shop_worker.config import Settings, load_settings
from shop_worker.payment import (
    FirestoreChargeLedger,
    GatewayTimeout,
    InMemoryChargeLedger,
    MockPaymentGateway,
)

logger = logging.getLogger(__name__)


class ApiNotifier:
    """決済結果を shop-api の ``/internal/complete`` に通知する。"""

    def __init__(
        self,
        api_url: str,
        http: httpx.Client | None = None,
        auth_headers: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._http = http or httpx.Client(timeout=10.0)
        self._auth_headers = auth_headers or id_token_headers_provider(self._api_url)

    def complete(self, payload: dict[str, Any], trace_header: str | None) -> None:
        headers = {**self._auth_headers()}
        if trace_header:
            headers["traceparent"] = trace_header
        response = self._http.post(f"{self._api_url}/internal/complete", json=payload, headers=headers)
        response.raise_for_status()


def create_app(
    claims: ClaimStore,
    gateway: MockPaymentGateway,
    notifier: ApiNotifier,
    fault_store: FaultStore,
    settings: Settings,
    *,
    faults_ttl_s: float = 2.0,
    dispatch_deadline_s: float | None = 15.0,
) -> FastAPI:
    app = FastAPI(title="shop-worker")
    fault_reader = FaultReader(fault_store, ttl_s=faults_ttl_s)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "shop-worker"}

    @app.post("/invoke")
    def invoke(
        task: PaymentTask,
        request: Request,
        response: Response,
        x_cloudtasks_taskretrycount: int = Header(default=0),
    ) -> dict[str, Any]:
        attempt = x_cloudtasks_taskretrycount
        trace_header = request.headers.get("traceparent")
        faults = fault_reader.get()
        step_path: list[str] = []
        with log_context(
            request_id=task.request_id,
            order_id=task.order_id,
            customer_id=task.customer_id,
            attempt=attempt,
            trace=trace_from_headers(request.headers, settings.project),
        ):
            logger.info("payment_task_received", extra={"amount_jpy": task.amount_jpy, "payment_method": task.payment_method})

            # --- claim -------------------------------------------------------
            if faults.bypass_idempotency_lock:
                # Scenario 2 の欠陥: 再配信でもクレームを確認せずに決済へ進む
                claimed = True
                step_path.append("claim_skipped")
            else:
                claimed = claims.claim(task.order_id)
                step_path.append("claim")
            if not claimed:
                state = claims.state(task.order_id)
                if state == "done":
                    logger.info("duplicate_delivery_ignored", extra={"step_path": step_path})
                    return {"status": "duplicate", "order_id": task.order_id, "attempt": attempt}
                logger.warning("duplicate_delivery_in_progress", extra={"step_path": step_path})
                response.status_code = 409
                return {"status": "in_progress", "order_id": task.order_id, "attempt": attempt}

            # --- authorize + capture ------------------------------------------
            try:
                auth_code, charge_count = gateway.charge(
                    task.order_id, task.amount_jpy, faults, dispatch_deadline_s
                )
            except GatewayTimeout:
                step_path.append("authorize_capture_timeout")
                if not faults.bypass_idempotency_lock:
                    claims.release(task.order_id)
                logger.error(
                    "payment_task_failed",
                    extra={"cause": "gateway_timeout", "step_path": step_path, "will_retry": True},
                )
                response.status_code = 504
                return {"status": "retry", "order_id": task.order_id, "attempt": attempt}
            step_path.append("authorize_capture")

            if charge_count > 1:
                logger.error(
                    "duplicate_charge_detected",
                    extra={"charge_count": charge_count, "amount_jpy": task.amount_jpy, "auth_code": auth_code},
                )

            # --- grant points & notify ----------------------------------------
            step_path.append("grant_points")
            payload = {
                "order_id": task.order_id,
                "request_id": task.request_id,
                "status": "completed",
                "charge_count": charge_count,
                "attempt": attempt,
                "step_path": step_path + ["notify_api"],
                "earned_points": task.earned_points,
            }
            try:
                notifier.complete(payload, trace_header)
            except httpx.HTTPError as exc:
                logger.error("api_notify_failed", extra={"cause": repr(exc), "step_path": step_path})
                # 決済は済んでいるので再配信させない（クレームは done にする）
            if not faults.bypass_idempotency_lock:
                claims.finish(task.order_id)
            logger.info(
                "payment_task_completed",
                extra={"charge_count": charge_count, "auth_code": auth_code, "step_path": step_path},
            )
            return {"status": "completed", "order_id": task.order_id, "attempt": attempt, "charge_count": charge_count}

    return app


def build_app() -> FastAPI:
    """uvicorn ``--factory`` 用のエントリポイント。"""
    configure_logging("shop-worker")
    settings = load_settings()
    deadline_s = 15.0
    if settings.in_memory or not settings.project:
        logger.info("shop_worker_mode", extra={"mode": "in-memory", "api_url": settings.api_url})
        return create_app(
            claims=InMemoryClaimStore(settings.claim_ttl_s),
            gateway=MockPaymentGateway(InMemoryChargeLedger(), settings.gateway_base_latency_ms),
            notifier=ApiNotifier(settings.api_url),
            fault_store=InMemoryFaultStore(),
            settings=settings,
            dispatch_deadline_s=deadline_s,
        )

    from google.cloud import firestore

    client = firestore.Client(project=settings.project, database=settings.firestore_database)
    logger.info("shop_worker_mode", extra={"mode": "firestore"})
    return create_app(
        claims=FirestoreClaimStore(client),
        gateway=MockPaymentGateway(FirestoreChargeLedger(client), settings.gateway_base_latency_ms),
        notifier=ApiNotifier(settings.api_url),
        fault_store=FirestoreFaultStore(client, settings.faults_path),
        settings=settings,
        dispatch_deadline_s=deadline_s,
    )
