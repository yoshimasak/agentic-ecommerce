"""デモ用インシデントシナリオのフォルトスイッチ（カオス注入設定）。

本番では Firestore ドキュメント ``ops/faults`` から、ローカル実行・単体テストでは
:class:`InMemoryFaultStore` から読み込む。どのスイッチも既定値は「障害なし」。
"""

import logging
import time
from typing import Any, Protocol

from pydantic import BaseModel, Field, ValidationError

logger = logging.getLogger(__name__)


class Faults(BaseModel):
    """各シナリオを ON/OFF するスイッチ群。

    - ``coupon_bug_enabled``: Scenario 1（デプロイ回帰）。クーポン/ポイント計算で ZeroDivisionError → HTTP 500。
    - ``payment_latency_ms``: Scenario 2（決済ワーカー遅延）。決済ゲートウェイ呼び出し前に注入するスリープ。
    - ``bypass_idempotency_lock``: Scenario 2（二重決済）。再配信時にべき等性ロックを無視して決済を再実行する。
    - ``silent_loyalty_bug``: Scenario 3（サイレント障害）。ポイント計算の例外を無ログで握り潰し 0pt にする。
    """

    coupon_bug_enabled: bool = False
    # 負値は time.sleep() が拒否するため不可。2 分超はタイプミス対策として不可。
    payment_latency_ms: int = Field(default=0, ge=0, le=120000)
    bypass_idempotency_lock: bool = False
    silent_loyalty_bug: bool = False


class FaultStore(Protocol):
    """フォルトスイッチの読み書き先（Firestore / インメモリ）。"""

    def read(self) -> dict[str, Any] | None:
        """保存済みの生データを返す。ドキュメントが無ければ ``None``。"""

    def write(self, data: dict[str, Any]) -> None:
        """生データを上書き保存する。"""


class InMemoryFaultStore:
    """ローカル実行・単体テスト用のプロセス内フォルトストア。"""

    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self._data: dict[str, Any] | None = dict(initial) if initial is not None else None

    def read(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None

    def write(self, data: dict[str, Any]) -> None:
        self._data = dict(data)


class FirestoreFaultStore:
    """Firestore ドキュメント（既定 ``ops/faults``）を読み書きするフォルトストア。"""

    def __init__(self, client: Any, path: str = "ops/faults") -> None:
        self._client = client
        self._path = path

    def read(self) -> dict[str, Any] | None:
        snapshot = self._client.document(self._path).get()
        return (snapshot.to_dict() or {}) if snapshot.exists else None

    def write(self, data: dict[str, Any]) -> None:
        self._client.document(self._path).set(data)


class FaultReader:
    """``ttl_s`` 秒に最大 1 回だけストアを読み、:class:`Faults` を返す。

    ドキュメント未作成は「障害なし」。不正なフィールドは既定値にフォールバックし WARNING を 1 行出す。
    読み取り失敗時も WARNING を 1 行出し、最後に成功した値を TTL の間だけ返す。
    """

    def __init__(self, store: FaultStore, ttl_s: float = 5.0) -> None:
        self._store = store
        self._ttl_s = ttl_s
        self._cached: tuple[float, Faults] | None = None  # (expires_at, faults)
        self._last_good = Faults()

    def get(self) -> Faults:
        now = time.monotonic()
        if self._cached is None or now >= self._cached[0]:
            self._cached = (now + self._ttl_s, self._read())
        return self._cached[1]

    def invalidate(self) -> None:
        """キャッシュを破棄し、次回 ``get()`` で必ずストアを再読込させる。"""
        self._cached = None

    def _read(self) -> Faults:
        try:
            data = self._store.read()
        # フォルトスイッチの障害でリクエストを失敗させてはならない
        except Exception as exc:  # noqa: BLE001
            logger.warning("フォルト設定を読めないため直前の値を使用します: %r", exc)
            return self._last_good
        self._last_good = self._parse(data) if data is not None else Faults()
        return self._last_good

    def _parse(self, data: dict[str, Any]) -> Faults:
        try:
            return Faults.model_validate(data)
        except ValidationError as exc:
            invalid = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
            logger.warning(
                "不正なフォルト設定フィールドを既定値にフォールバックします: %s",
                {name: data.get(name) for name in sorted(invalid)},
            )
            valid = {key: value for key, value in data.items() if key not in invalid}
            return Faults.model_validate(valid)
