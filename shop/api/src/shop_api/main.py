"""shop-api: Cymbal Store の注文 API。

- ``GET  /v1/products``            カタログと現在庫
- ``GET  /v1/customers/{id}``      デモ顧客プロフィール（ランク・保有ポイント）
- ``POST /v1/cart/quote``          カート試算（割引・税・送料・獲得ポイント）
- ``POST /v1/orders``              注文確定 → 在庫引当 → 決済タスクをワーカーへ投入（202）
- ``GET  /v1/orders/{id}``         注文状態
- ``GET  /v1/orders?customer_id=`` 注文履歴
- ``POST /internal/complete``      ワーカーからの決済結果通知
- ``GET/PUT /internal/faults``     デモ用フォルトスイッチ（カオス注入）
"""

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from shop_common import (
    FaultReader,
    FaultStore,
    Faults,
    InMemoryFaultStore,
    configure_logging,
    log_context,
    trace_from_headers,
)
from shop_common.faults import FirestoreFaultStore
from shop_common.models import (
    BRAND_NAME,
    CATALOG,
    CustomerId,
    CustomerProfile,
    OrderCreateRequest,
    OrderRecord,
    OrderStatus,
    PaymentTask,
    QuoteBreakdown,
    QuoteRequest,
)

from shop_api.config import Settings, load_settings
from shop_api.pricing import PricingValidationError, calculate_order_pricing
from shop_api.store import FirestoreOrderStore, InMemoryOrderStore, OrderStore, StockShortage
from shop_api.tasks import (
    CloudTasksDispatcher,
    EnqueueError,
    LocalHttpDispatcher,
    TaskDispatcher,
)

logger = logging.getLogger(__name__)


class ProductView(BaseModel):
    """在庫を現在値で上書きした商品ビュー。"""

    id: str
    name: str
    subtitle: str
    gender: str
    category: str
    is_featured_knit: bool
    price_jpy: int
    material: str
    description: str
    badge: str
    rating: float
    review_count: int
    image_url: str
    svg_motif: str
    variants: list[dict[str, Any]]


class OrderAccepted(BaseModel):
    order_id: str
    request_id: str
    status: OrderStatus
    quote: QuoteBreakdown


class CompleteRequest(BaseModel):
    """ワーカーが決済処理の結果を報告する。"""

    order_id: str
    request_id: str
    status: OrderStatus
    fallback_reason: str | None = None
    charge_count: int = Field(ge=0)
    attempt: int = Field(ge=0)
    step_path: list[str] = []
    earned_points: int = Field(ge=0, default=0)


def _mask_payment_ref(method: str) -> str:
    return {
        "credit_card": "VISA •••• 4242",
        "apple_pay": "Apple Pay (•••• 4242)",
        "paypay": "PayPay 残高",
    }.get(method, "•••• 4242")


def create_app(
    store: OrderStore,
    dispatcher: TaskDispatcher,
    fault_store: FaultStore,
    settings: Settings,
    *,
    faults_ttl_s: float = 2.0,
) -> FastAPI:
    app = FastAPI(title="shop-api", description=f"{BRAND_NAME} Order API")
    fault_reader = FaultReader(fault_store, ttl_s=faults_ttl_s)

    def require_admin(x_demo_admin_token: str | None = Header(default=None)) -> None:
        if settings.demo_admin_token and x_demo_admin_token != settings.demo_admin_token:
            raise HTTPException(status_code=403, detail="forbidden")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "shop-api"}

    @app.get("/v1/products")
    def list_products() -> list[ProductView]:
        stock = store.get_stock()
        views: list[ProductView] = []
        for product in CATALOG:
            data = product.model_dump()
            for variant in data["variants"]:
                variant["stock"] = stock.get(variant["sku"], variant["stock"])
            views.append(ProductView.model_validate(data))
        return views

    @app.get("/v1/customers/{customer_id}")
    def get_customer(customer_id: CustomerId) -> CustomerProfile:
        customer = store.get_customer(customer_id)
        if customer is None:
            raise HTTPException(status_code=404, detail="customer not found")
        return customer

    @app.post("/v1/cart/quote")
    def quote(body: QuoteRequest, request: Request) -> QuoteBreakdown:
        request_id = uuid4().hex
        with log_context(
            request_id=request_id,
            customer_id=body.customer_id,
            trace=trace_from_headers(request.headers, settings.project),
        ):
            return _price_or_raise(body.items, body.member_tier, body.coupon_code, body.points_to_use)

    def _price_or_raise(items: Any, tier: Any, coupon: str, points: int) -> QuoteBreakdown:
        faults = fault_reader.get()
        try:
            return calculate_order_pricing(
                items=items,
                member_tier=tier,
                coupon_code=coupon,
                points_to_use=points,
                faults=faults,
                stock_lookup=store.get_stock(),
            )
        except PricingValidationError as exc:
            logger.info("pricing_rejected", extra={"reason": str(exc)})
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception:
            # Scenario 1: スタックトレース付きの ERROR ログ。Cloud Logging 上で ZeroDivisionError が見える。
            logger.exception(
                "pricing_calculation_failed",
                extra={"coupon_code": coupon.upper(), "points_to_use": points, "member_tier": tier},
            )
            raise HTTPException(status_code=500, detail="pricing calculation failed") from None

    @app.post("/v1/orders", status_code=202)
    def create_order(body: OrderCreateRequest, request: Request) -> OrderAccepted:
        request_id = uuid4().hex
        order_id = f"ord-{datetime.now(UTC):%Y%m%d}-{uuid4().hex[:8]}"
        trace = trace_from_headers(request.headers, settings.project)
        with log_context(
            request_id=request_id, order_id=order_id, customer_id=body.customer_id, trace=trace
        ):
            customer = store.get_customer(body.customer_id)
            if customer is None:
                raise HTTPException(status_code=404, detail="customer not found")
            if body.points_to_use > customer.available_points:
                raise HTTPException(status_code=400, detail="保有ポイントが不足しています。")

            quote = _price_or_raise(body.items, body.member_tier, body.coupon_code, body.points_to_use)

            sku_quantities: dict[str, int] = {}
            for item in body.items:
                sku_quantities[item.sku] = sku_quantities.get(item.sku, 0) + item.quantity
            try:
                store.reserve_stock(sku_quantities)
            except StockShortage as exc:
                logger.info("stock_reservation_failed", extra={"sku": str(exc)})
                raise HTTPException(status_code=409, detail=f"在庫を確保できませんでした: {exc}") from exc

            now = datetime.now(UTC)
            order = OrderRecord(
                order_id=order_id,
                request_id=request_id,
                customer_id=body.customer_id,
                member_tier=body.member_tier,
                status="pending",
                quote=quote,
                payment_method=body.payment_method,
                masked_payment_ref=_mask_payment_ref(body.payment_method),
                shipping_address_label=body.shipping_address_label,
                created_at=now,
                updated_at=now,
            )
            store.create_order(order)
            if quote.points_used:
                store.adjust_points(body.customer_id, -quote.points_used)

            task = PaymentTask(
                order_id=order_id,
                request_id=request_id,
                customer_id=body.customer_id,
                amount_jpy=quote.total_jpy,
                payment_method=body.payment_method,
                earned_points=quote.earned_points,
                items=body.items,
            )
            try:
                dispatcher.enqueue(order_id, task.model_dump(mode="json"), request.headers.get("traceparent"))
            except EnqueueError as exc:
                store.release_stock(sku_quantities)
                store.update_order_status(order_id, "payment_failed", fallback_reason="enqueue_failed")
                logger.error("payment_task_enqueue_failed", extra={"cause": str(exc)})
                raise HTTPException(status_code=503, detail="payment queue unavailable") from exc

            logger.info(
                "order_accepted",
                extra={
                    "total_jpy": quote.total_jpy,
                    "coupon_code": quote.coupon_code,
                    "points_used": quote.points_used,
                    "earned_points": quote.earned_points,
                    "member_tier": body.member_tier,
                    "payment_method": body.payment_method,
                    "item_count": sum(sku_quantities.values()),
                },
            )
            return OrderAccepted(order_id=order_id, request_id=request_id, status="pending", quote=quote)

    @app.get("/v1/orders/{order_id}")
    def get_order(order_id: str) -> OrderRecord:
        order = store.get_order(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        return order

    @app.get("/v1/orders")
    def list_orders(customer_id: CustomerId = Query(...), limit: int = Query(20, ge=1, le=100)) -> list[OrderRecord]:
        return store.list_orders(customer_id, limit)

    @app.post("/internal/complete")
    def complete(body: CompleteRequest) -> dict[str, str]:
        with log_context(request_id=body.request_id, order_id=body.order_id, attempt=body.attempt):
            order = store.get_order(body.order_id)
            if order is None:
                raise HTTPException(status_code=404, detail="order not found")
            previously_completed = order.status == "completed"
            updated = store.update_order_status(
                body.order_id,
                body.status,
                fallback_reason=body.fallback_reason,
                charge_count=body.charge_count,
                attempt=body.attempt,
                step_path=body.step_path,
            )
            if body.status == "completed" and not previously_completed and body.earned_points:
                store.adjust_points(order.customer_id, body.earned_points)
            if body.status in ("payment_failed",):
                sku_quantities: dict[str, int] = {}
                for line in order.quote.line_items:
                    sku_quantities[line.sku] = sku_quantities.get(line.sku, 0) + line.quantity
                store.release_stock(sku_quantities)
                if order.quote.points_used:
                    store.adjust_points(order.customer_id, order.quote.points_used)
            if body.charge_count > 1:
                logger.error(
                    "duplicate_charge_detected",
                    extra={"charge_count": body.charge_count, "customer_id": order.customer_id},
                )
            logger.info(
                "order_completed" if body.status == "completed" else "order_settled",
                extra={"status": body.status, "charge_count": body.charge_count, "fallback_reason": body.fallback_reason},
            )
            return {"status": updated.status if updated else body.status}

    @app.get("/internal/faults", dependencies=[Depends(require_admin)])
    def get_faults() -> Faults:
        fault_reader.invalidate()
        return fault_reader.get()

    @app.put("/internal/faults", dependencies=[Depends(require_admin)])
    def put_faults(body: Faults) -> Faults:
        fault_store.write(body.model_dump())
        fault_reader.invalidate()
        logger.warning("faults_updated", extra=body.model_dump())
        return fault_reader.get()

    return app


def build_app() -> FastAPI:
    """uvicorn ``--factory`` 用のエントリポイント。環境に応じてストアを選択する。"""
    configure_logging("shop-api")
    settings = load_settings()
    if settings.in_memory or not settings.project:
        logger.info("shop_api_mode", extra={"mode": "in-memory", "worker_url": settings.worker_url})
        return create_app(
            store=InMemoryOrderStore(),
            dispatcher=LocalHttpDispatcher(
                settings.worker_url,
                max_attempts=settings.local_max_attempts,
                dispatch_deadline_s=settings.task_dispatch_deadline_s,
            ),
            fault_store=InMemoryFaultStore(),
            settings=settings,
        )

    from google.cloud import firestore, tasks_v2

    client = firestore.Client(project=settings.project, database=settings.firestore_database)
    logger.info("shop_api_mode", extra={"mode": "firestore+cloud-tasks", "queue": settings.tasks_queue})
    return create_app(
        store=FirestoreOrderStore(client),
        dispatcher=CloudTasksDispatcher(tasks_v2.CloudTasksClient(), settings),
        fault_store=FirestoreFaultStore(client, settings.faults_path),
        settings=settings,
    )
