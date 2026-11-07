"""shop_common の単体テスト。"""

import json
import logging

import pytest

from shop_common import (
    FaultReader,
    Faults,
    InMemoryFaultStore,
    configure_logging,
    id_token_headers_provider,
    log_context,
    trace_from_headers,
    trace_id_from_headers,
)
from shop_common.models import (
    CATALOG,
    DEMO_CUSTOMERS,
    get_demo_customer,
    get_product,
    get_variant,
)


def test_faults_defaults_are_all_off() -> None:
    faults = Faults()
    assert faults.coupon_bug_enabled is False
    assert faults.payment_latency_ms == 0
    assert faults.bypass_idempotency_lock is False
    assert faults.silent_loyalty_bug is False


def test_fault_reader_returns_defaults_when_missing() -> None:
    reader = FaultReader(InMemoryFaultStore(), ttl_s=0)
    assert reader.get() == Faults()


def test_fault_reader_reads_store_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryFaultStore({"coupon_bug_enabled": True})
    reader = FaultReader(store, ttl_s=60)
    assert reader.get().coupon_bug_enabled is True
    store.write({"coupon_bug_enabled": False})
    # TTL 内はキャッシュが返る
    assert reader.get().coupon_bug_enabled is True
    reader.invalidate()
    assert reader.get().coupon_bug_enabled is False


def test_fault_reader_falls_back_invalid_fields(caplog: pytest.LogCaptureFixture) -> None:
    store = InMemoryFaultStore({"payment_latency_ms": -5, "silent_loyalty_bug": True})
    reader = FaultReader(store, ttl_s=0)
    with caplog.at_level(logging.WARNING):
        faults = reader.get()
    assert faults.payment_latency_ms == 0
    assert faults.silent_loyalty_bug is True
    assert any("payment_latency_ms" in record.getMessage() for record in caplog.records)


class _BrokenStore:
    def read(self) -> dict:
        raise RuntimeError("firestore unavailable")

    def write(self, data: dict) -> None:  # pragma: no cover
        raise RuntimeError("firestore unavailable")


def test_fault_reader_serves_last_good_on_error(caplog: pytest.LogCaptureFixture) -> None:
    reader = FaultReader(_BrokenStore(), ttl_s=0)
    with caplog.at_level(logging.WARNING):
        assert reader.get() == Faults()
    assert any("直前の値" in record.getMessage() for record in caplog.records)


def test_logging_emits_json_with_context(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("shop-test")
    logger = logging.getLogger("shop.test")
    with log_context(request_id="req-1", trace="projects/p/traces/abc"):
        logger.info("order_accepted", extra={"order_id": "ord-1"})
    out = capsys.readouterr().out.strip().splitlines()[-1]
    entry = json.loads(out)
    assert entry["severity"] == "INFO"
    assert entry["message"] == "order_accepted"
    assert entry["service"] == "shop-test"
    assert entry["request_id"] == "req-1"
    assert entry["order_id"] == "ord-1"
    assert entry["logging.googleapis.com/trace"] == "projects/p/traces/abc"


def test_trace_from_headers_prefers_traceparent() -> None:
    headers = {
        "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
        "X-Cloud-Trace-Context": "105445aa7843bc8bf206b12000100000/1;o=1",
    }
    assert trace_id_from_headers(headers) == "0af7651916cd43dd8448eb211c80319c"
    assert trace_from_headers({"X-Cloud-Trace-Context": "105445aa7843bc8bf206b12000100000/1;o=1"}, "p") == (
        "projects/p/traces/105445aa7843bc8bf206b12000100000"
    )
    assert trace_id_from_headers({}) is None


def test_catalog_has_unique_ids_and_skus() -> None:
    ids = [p.id for p in CATALOG]
    assert len(ids) == len(set(ids))
    skus = [v.sku for p in CATALOG for v in p.variants]
    assert len(skus) == len(set(skus))
    assert len(CATALOG) == 50
    assert all(p.image_url.startswith("/static/images/products/") for p in CATALOG)
    assert {p.gender for p in CATALOG} == {"women", "men", "unisex"}
    assert sum(1 for p in CATALOG if p.is_featured_knit) == 8


def test_lookup_helpers() -> None:
    product = get_product("prd-merino-knit")
    assert product is not None
    assert get_variant(product, "KNIT-IVR-M") is not None
    assert get_variant(product, "NOPE") is None
    assert get_product("missing") is None
    assert get_demo_customer(DEMO_CUSTOMERS[0].customer_id) == DEMO_CUSTOMERS[0]


def test_id_token_headers_provider_skips_http_and_caches_https() -> None:
    calls: list[str] = []

    def fake_fetch(audience: str) -> str:
        calls.append(audience)
        return f"tok-{len(calls)}"

    # http:// ではフェッチを実行せず空 dict を返す
    http_provider = id_token_headers_provider("http://127.0.0.1:8081/", fetcher=fake_fetch)
    assert http_provider() == {}
    assert calls == []

    # https:// では末尾スラッシュを落とした audience でフェッチし TTL 内はキャッシュを返す
    https_provider = id_token_headers_provider("https://shop-api.run.app/", fetcher=fake_fetch, ttl_s=60.0)
    assert https_provider() == {"Authorization": "Bearer tok-1"}
    assert https_provider() == {"Authorization": "Bearer tok-1"}
    assert calls == ["https://shop-api.run.app"]

    # TTL=0 なら毎回再取得する
    expiring_provider = id_token_headers_provider("https://shop-api.run.app", fetcher=fake_fetch, ttl_s=0.0)
    assert expiring_provider() == {"Authorization": "Bearer tok-2"}
    assert expiring_provider() == {"Authorization": "Bearer tok-3"}

