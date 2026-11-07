"""注文・在庫・顧客ポイント残高の永続化（Firestore / インメモリ）。"""

import threading
from datetime import UTC, datetime
from typing import Any, Protocol

from shop_common.models import (
    CATALOG,
    DEMO_CUSTOMERS,
    CustomerProfile,
    OrderRecord,
    OrderStatus,
)


class OrderStore(Protocol):
    """shop-api が利用する永続化インターフェース。"""

    def create_order(self, order: OrderRecord) -> None: ...

    def get_order(self, order_id: str) -> OrderRecord | None: ...

    def list_orders(self, customer_id: str, limit: int = 20) -> list[OrderRecord]: ...

    def update_order_status(
        self,
        order_id: str,
        status: OrderStatus,
        *,
        fallback_reason: str | None = None,
        charge_count: int | None = None,
        attempt: int | None = None,
        step_path: list[str] | None = None,
    ) -> OrderRecord | None: ...

    def get_stock(self) -> dict[str, int]: ...

    def reserve_stock(self, sku_quantities: dict[str, int]) -> None: ...

    def release_stock(self, sku_quantities: dict[str, int]) -> None: ...

    def get_customer(self, customer_id: str) -> CustomerProfile | None: ...

    def adjust_points(self, customer_id: str, delta: int) -> int: ...


class StockShortage(Exception):
    """在庫引当時に在庫が足りなかった。"""


def _now() -> datetime:
    return datetime.now(UTC)


class InMemoryOrderStore:
    """ローカル実行・単体テスト用のプロセス内ストア。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._orders: dict[str, OrderRecord] = {}
        self._stock: dict[str, int] = {v.sku: v.stock for p in CATALOG for v in p.variants}
        self._customers: dict[str, CustomerProfile] = {
            c.customer_id: c.model_copy() for c in DEMO_CUSTOMERS
        }

    def create_order(self, order: OrderRecord) -> None:
        with self._lock:
            self._orders[order.order_id] = order

    def get_order(self, order_id: str) -> OrderRecord | None:
        with self._lock:
            return self._orders.get(order_id)

    def list_orders(self, customer_id: str, limit: int = 20) -> list[OrderRecord]:
        with self._lock:
            orders = [o for o in self._orders.values() if o.customer_id == customer_id]
        orders.sort(key=lambda o: o.created_at, reverse=True)
        return orders[:limit]

    def update_order_status(
        self,
        order_id: str,
        status: OrderStatus,
        *,
        fallback_reason: str | None = None,
        charge_count: int | None = None,
        attempt: int | None = None,
        step_path: list[str] | None = None,
    ) -> OrderRecord | None:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                return None
            updates: dict[str, Any] = {"status": status, "updated_at": _now()}
            if fallback_reason is not None:
                updates["fallback_reason"] = fallback_reason
            if charge_count is not None:
                updates["charge_count"] = charge_count
            if attempt is not None:
                updates["attempt"] = attempt
            if step_path is not None:
                updates["step_path"] = step_path
            updated = order.model_copy(update=updates)
            self._orders[order_id] = updated
            return updated

    def get_stock(self) -> dict[str, int]:
        with self._lock:
            return dict(self._stock)

    def reserve_stock(self, sku_quantities: dict[str, int]) -> None:
        with self._lock:
            for sku, qty in sku_quantities.items():
                if self._stock.get(sku, 0) < qty:
                    raise StockShortage(sku)
            for sku, qty in sku_quantities.items():
                self._stock[sku] -= qty

    def release_stock(self, sku_quantities: dict[str, int]) -> None:
        with self._lock:
            for sku, qty in sku_quantities.items():
                self._stock[sku] = self._stock.get(sku, 0) + qty

    def get_customer(self, customer_id: str) -> CustomerProfile | None:
        with self._lock:
            return self._customers.get(customer_id)

    def adjust_points(self, customer_id: str, delta: int) -> int:
        with self._lock:
            customer = self._customers.get(customer_id)
            if customer is None:
                return 0
            new_balance = max(0, customer.available_points + delta)
            self._customers[customer_id] = customer.model_copy(
                update={"available_points": new_balance}
            )
            return new_balance


class FirestoreOrderStore:
    """Firestore 実装。

    - ``orders/{order_id}``: 注文レコード
    - ``inventory/{sku}``: ``{"stock": int}``（初回アクセス時にカタログ初期値で作成）
    - ``customers/{customer_id}``: 顧客プロフィール（初回アクセス時にデモ値で作成）
    """

    def __init__(self, client: Any) -> None:
        self._client = client

    def _orders(self) -> Any:
        return self._client.collection("orders")

    def create_order(self, order: OrderRecord) -> None:
        self._orders().document(order.order_id).set(order.model_dump(mode="json"))

    def get_order(self, order_id: str) -> OrderRecord | None:
        snapshot = self._orders().document(order_id).get()
        return OrderRecord.model_validate(snapshot.to_dict()) if snapshot.exists else None

    def list_orders(self, customer_id: str, limit: int = 20) -> list[OrderRecord]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        # 複合インデックス不要にするため単一フィールド条件で取得し、created_at 降順ソートはアプリ側で行う
        query = self._orders().where(filter=FieldFilter("customer_id", "==", customer_id))
        orders = [OrderRecord.model_validate(doc.to_dict()) for doc in query.stream()]
        orders.sort(key=lambda o: o.created_at, reverse=True)
        return orders[:limit]

    def update_order_status(
        self,
        order_id: str,
        status: OrderStatus,
        *,
        fallback_reason: str | None = None,
        charge_count: int | None = None,
        attempt: int | None = None,
        step_path: list[str] | None = None,
    ) -> OrderRecord | None:
        ref = self._orders().document(order_id)
        updates: dict[str, Any] = {"status": status, "updated_at": _now().isoformat()}
        if fallback_reason is not None:
            updates["fallback_reason"] = fallback_reason
        if charge_count is not None:
            updates["charge_count"] = charge_count
        if attempt is not None:
            updates["attempt"] = attempt
        if step_path is not None:
            updates["step_path"] = step_path
        snapshot = ref.get()
        if not snapshot.exists:
            return None
        ref.update(updates)
        return OrderRecord.model_validate({**snapshot.to_dict(), **updates})

    def _ensure_inventory(self) -> None:
        inventory = self._client.collection("inventory")
        existing = {doc.id for doc in inventory.stream()}
        batch = self._client.batch()
        for product in CATALOG:
            for variant in product.variants:
                if variant.sku not in existing:
                    batch.set(inventory.document(variant.sku), {"stock": variant.stock})
        batch.commit()

    def get_stock(self) -> dict[str, int]:
        self._ensure_inventory()
        return {
            doc.id: int((doc.to_dict() or {}).get("stock", 0))
            for doc in self._client.collection("inventory").stream()
        }

    def reserve_stock(self, sku_quantities: dict[str, int]) -> None:
        from google.cloud import firestore

        self._ensure_inventory()
        inventory = self._client.collection("inventory")

        @firestore.transactional
        def _reserve(transaction: Any) -> None:
            refs = {sku: inventory.document(sku) for sku in sku_quantities}
            current = {sku: int((ref.get(transaction=transaction).to_dict() or {}).get("stock", 0)) for sku, ref in refs.items()}
            for sku, qty in sku_quantities.items():
                if current[sku] < qty:
                    raise StockShortage(sku)
            for sku, qty in sku_quantities.items():
                transaction.update(refs[sku], {"stock": current[sku] - qty})

        _reserve(self._client.transaction())

    def release_stock(self, sku_quantities: dict[str, int]) -> None:
        from google.cloud import firestore

        inventory = self._client.collection("inventory")
        for sku, qty in sku_quantities.items():
            inventory.document(sku).update({"stock": firestore.Increment(qty)})

    def get_customer(self, customer_id: str) -> CustomerProfile | None:
        ref = self._client.collection("customers").document(customer_id)
        snapshot = ref.get()
        if snapshot.exists:
            return CustomerProfile.model_validate(snapshot.to_dict())
        seed = next((c for c in DEMO_CUSTOMERS if c.customer_id == customer_id), None)
        if seed is None:
            return None
        ref.set(seed.model_dump(mode="json"))
        return seed

    def adjust_points(self, customer_id: str, delta: int) -> int:
        from google.cloud import firestore

        customer = self.get_customer(customer_id)
        if customer is None:
            return 0
        ref = self._client.collection("customers").document(customer_id)
        new_balance = max(0, customer.available_points + delta)
        ref.update({"available_points": new_balance})
        _ = firestore  # 明示的に型解決（Increment は負値で下限保証できないため使用しない）
        return new_balance
