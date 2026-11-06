"""べき等性クレーム: 同じ注文の決済が Cloud Tasks の再配信で二重実行されないようにする。

``claim(order_id)`` は 1 注文につき 1 回だけ ``True`` を返す。既に処理中 / 処理済みなら
``False`` を返し、呼び出し元は ``duplicate_delivery_*`` として安全に応答する。
"""

import threading
import time
from typing import Any, Literal, Protocol

ClaimState = Literal["in_progress", "done"]


class ClaimStore(Protocol):
    def claim(self, order_id: str) -> bool:
        """クレームを取得できたら ``True``。既にあれば ``False``。"""

    def state(self, order_id: str) -> ClaimState | None: ...

    def finish(self, order_id: str) -> None: ...

    def release(self, order_id: str) -> None:
        """技術的エラーで決済が実行されなかった場合にクレームを返却し再試行を許可する。"""


class InMemoryClaimStore:
    """ローカル実行・単体テスト用。"""

    def __init__(self, ttl_s: int = 600) -> None:
        self._lock = threading.Lock()
        self._ttl_s = ttl_s
        self._claims: dict[str, tuple[ClaimState, float]] = {}

    def claim(self, order_id: str) -> bool:
        with self._lock:
            now = time.monotonic()
            existing = self._claims.get(order_id)
            if existing and now - existing[1] < self._ttl_s:
                return False
            self._claims[order_id] = ("in_progress", now)
            return True

    def state(self, order_id: str) -> ClaimState | None:
        with self._lock:
            existing = self._claims.get(order_id)
            return existing[0] if existing else None

    def finish(self, order_id: str) -> None:
        with self._lock:
            self._claims[order_id] = ("done", time.monotonic())

    def release(self, order_id: str) -> None:
        with self._lock:
            self._claims.pop(order_id, None)


class FirestoreClaimStore:
    """``payment_claims/{order_id}`` ドキュメントを ``create()`` で原子的に作成する。"""

    def __init__(self, client: Any, collection: str = "payment_claims") -> None:
        self._client = client
        self._collection = collection

    def _ref(self, order_id: str) -> Any:
        return self._client.collection(self._collection).document(order_id)

    def claim(self, order_id: str) -> bool:
        from google.api_core.exceptions import AlreadyExists
        from google.cloud import firestore

        try:
            self._ref(order_id).create({"state": "in_progress", "claimed_at": firestore.SERVER_TIMESTAMP})
        except AlreadyExists:
            return False
        return True

    def state(self, order_id: str) -> ClaimState | None:
        snapshot = self._ref(order_id).get()
        return (snapshot.to_dict() or {}).get("state") if snapshot.exists else None

    def finish(self, order_id: str) -> None:
        from google.cloud import firestore

        self._ref(order_id).set({"state": "done", "finished_at": firestore.SERVER_TIMESTAMP}, merge=True)

    def release(self, order_id: str) -> None:
        self._ref(order_id).delete()
