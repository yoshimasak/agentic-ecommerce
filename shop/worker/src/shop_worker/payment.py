"""モック決済ゲートウェイ。

実際の外部決済は行わず、``faults.payment_latency_ms`` の遅延注入と基本レイテンシだけを再現する。
呼び出し回数（``charge_count``）は :class:`ChargeLedger` に記録され、Scenario 2 の
二重決済検知に使われる。
"""

import logging
import threading
import time
from typing import Protocol
from uuid import uuid4

from shop_common.faults import Faults

logger = logging.getLogger(__name__)


class GatewayTimeout(Exception):
    """決済ゲートウェイが期限内に応答しなかった（Cloud Tasks 側で再配信される）。"""


class ChargeLedger(Protocol):
    def record_charge(self, order_id: str, amount_jpy: int, auth_code: str) -> int:
        """請求を記録し、その注文の累計請求回数を返す。"""

    def charge_count(self, order_id: str) -> int: ...


class InMemoryChargeLedger:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._charges: dict[str, list[tuple[int, str]]] = {}

    def record_charge(self, order_id: str, amount_jpy: int, auth_code: str) -> int:
        with self._lock:
            self._charges.setdefault(order_id, []).append((amount_jpy, auth_code))
            return len(self._charges[order_id])

    def charge_count(self, order_id: str) -> int:
        with self._lock:
            return len(self._charges.get(order_id, []))


class FirestoreChargeLedger:
    """``charges/{order_id}/entries/{auth_code}`` に請求を追記する。"""

    def __init__(self, client: object) -> None:
        self._client = client

    def record_charge(self, order_id: str, amount_jpy: int, auth_code: str) -> int:
        from google.cloud import firestore

        entries = self._client.collection("charges").document(order_id).collection("entries")  # type: ignore[attr-defined]
        entries.document(auth_code).set({"amount_jpy": amount_jpy, "charged_at": firestore.SERVER_TIMESTAMP})
        return self.charge_count(order_id)

    def charge_count(self, order_id: str) -> int:
        entries = self._client.collection("charges").document(order_id).collection("entries")  # type: ignore[attr-defined]
        return sum(1 for _ in entries.stream())


class MockPaymentGateway:
    """オーソリ＋売上確定を 1 回の ``charge()`` で行うモック。"""

    def __init__(self, ledger: ChargeLedger, base_latency_ms: int = 120) -> None:
        self._ledger = ledger
        self._base_latency_ms = base_latency_ms

    def charge(self, order_id: str, amount_jpy: int, faults: Faults, deadline_s: float | None) -> tuple[str, int]:
        """請求を実行し ``(auth_code, charge_count)`` を返す。

        合計レイテンシが ``deadline_s`` を超える場合は :class:`GatewayTimeout` を送出し、
        実際の請求は記録しない（Cloud Tasks の dispatch deadline で切られる状況を再現）。
        """
        total_latency_s = (self._base_latency_ms + faults.payment_latency_ms) / 1000
        if deadline_s is not None and total_latency_s > deadline_s:
            time.sleep(deadline_s)
            logger.warning(
                "payment_gateway_timeout",
                extra={"order_id": order_id, "latency_ms": int(total_latency_s * 1000), "deadline_ms": int(deadline_s * 1000)},
            )
            raise GatewayTimeout(order_id)
        time.sleep(total_latency_s)
        auth_code = f"AUTH-{uuid4().hex[:10].upper()}"
        count = self._ledger.record_charge(order_id, amount_jpy, auth_code)
        logger.info(
            "payment_charged",
            extra={"order_id": order_id, "amount_jpy": amount_jpy, "auth_code": auth_code, "charge_count": count, "latency_ms": int(total_latency_s * 1000)},
        )
        return auth_code, count
