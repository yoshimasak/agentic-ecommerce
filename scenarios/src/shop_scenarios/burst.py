"""バースト注文 + 即時アラート Push（デモの Fast-Forward）。

    python -m shop_scenarios.burst --scenario 1 --api-url http://127.0.0.1:8081 \
        --intake-url http://127.0.0.1:8090 --project demo

1. 指定シナリオのフォルトスイッチを ON にする
2. 正常注文 ``--normal``（既定 15）件 + 異常経路の注文 ``--abnormal``（既定 5）件を実アプリへ送る
   → 実アプリが本物の構造化ログ（ERROR / スタックトレース / request_id / order_id）を出す
3. Cloud Monitoring の集計待ち（最短 1〜5 分）をスキップして、同一スキーマのアラートを
   sre-intake ``POST /alerts/pubsub`` へ直接 Push する（``--intake-url`` 省略時はスキップ）
4. 結果を 1 行 JSON で出力する

``--no-alert`` で Push を抑止、``--keep-faults`` を付けなければ終了時にフォルトを元に戻す。
Scenario 2 は決済ワーカーの非同期処理を含むため、``--settle-s`` 秒だけ注文の完了を待つ。
"""

import argparse
import json
import random
import sys
import time
from typing import Any

import httpx
from shop_common.alerts import build_monitoring_alert, wrap_as_pubsub_push
from shop_common.faults import Faults
from shop_common.models import CATALOG, DEMO_CUSTOMERS

from shop_scenarios import make_client

SCENARIOS: dict[int, dict[str, Any]] = {
    1: {
        "name": "deploy-regression",
        "title": "クーポン計算のデプロイ回帰（HTTP 500）",
        "faults": Faults(coupon_bug_enabled=True),
        "signal": "http_5xx",
        "service": "shop-api",
    },
    2: {
        "name": "payment-worker-retry-storm",
        "title": "決済ワーカーの遅延 → Cloud Tasks リトライ嵐 → 二重決済",
        "faults": Faults(payment_latency_ms=20000, bypass_idempotency_lock=True),
        "signal": "duplicate_charge",
        "service": "shop-worker",
    },
    3: {
        "name": "silent-loyalty-failure",
        "title": "VIP 会員の獲得ポイントが 0 になるサイレント障害（Observability Gap）",
        "faults": Faults(silent_loyalty_bug=True),
        "signal": "loyalty_points_zero",
        "service": "shop-api",
    },
}

_RNG = random.Random(20261106)


def _random_cart(max_lines: int = 2) -> list[dict[str, Any]]:
    products = _RNG.sample(CATALOG, k=_RNG.randint(1, max_lines))
    return [
        {"product_id": p.id, "sku": _RNG.choice(p.variants).sku, "quantity": 1}
        for p in products
    ]


def normal_order() -> dict[str, Any]:
    """クーポン無し・ポイント無しの一般会員注文（どのシナリオでも成功する）。"""
    customer = _RNG.choice([c for c in DEMO_CUSTOMERS if c.tier in ("regular", "silver", "gold")])
    return {
        "customer_id": customer.customer_id,
        "member_tier": customer.tier,
        "items": _random_cart(),
        "coupon_code": "",
        "points_to_use": 0,
        "payment_method": _RNG.choice(["credit_card", "apple_pay", "paypay"]),
    }


def abnormal_order(scenario: int) -> dict[str, Any]:
    """シナリオごとの障害経路を踏む注文。"""
    vip = next(c for c in DEMO_CUSTOMERS if c.tier == "vip")
    base = {
        "customer_id": vip.customer_id,
        "member_tier": "vip",
        "items": _random_cart(max_lines=2),
        "points_to_use": 0,
        "payment_method": "credit_card",
    }
    if scenario == 1:
        return {**base, "coupon_code": _RNG.choice(["VIP20", "AUTUMN10"])}
    if scenario == 2:
        return {**base, "coupon_code": "", "payment_method": "credit_card"}
    return {**base, "coupon_code": ""}


def send_orders(http: httpx.Client, orders: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
    """注文を順に送り、``{label, status, order_id, earned_points, elapsed_ms}`` を返す。"""
    results: list[dict[str, Any]] = []
    for body in orders:
        started = time.perf_counter()
        try:
            res = http.post("/v1/orders", json=body)
            status = res.status_code
            data = res.json() if res.headers.get("content-type", "").startswith("application/json") else {}
        except httpx.HTTPError as exc:
            status, data = 0, {"error": repr(exc)}
        results.append(
            {
                "label": label,
                "status": status,
                "order_id": data.get("order_id"),
                "earned_points": (data.get("quote") or {}).get("earned_points"),
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
            }
        )
    return results


def wait_for_settlement(http: httpx.Client, order_ids: list[str], settle_s: float) -> dict[str, Any]:
    """注文が ``completed`` / ``payment_failed`` になるまで最大 ``settle_s`` 秒待ち、集計を返す。"""
    deadline = time.monotonic() + settle_s
    final: dict[str, dict[str, Any]] = {}
    while time.monotonic() < deadline and len(final) < len(order_ids):
        for order_id in order_ids:
            if order_id in final:
                continue
            res = http.get(f"/v1/orders/{order_id}")
            if res.status_code != 200:
                continue
            order = res.json()
            if order["status"] in ("completed", "payment_failed"):
                final[order_id] = order
        if len(final) < len(order_ids):
            time.sleep(1.0)
    duplicate = sum(1 for o in final.values() if o.get("charge_count", 0) > 1)
    return {
        "settled": len(final),
        "pending": len(order_ids) - len(final),
        "duplicate_charges": duplicate,
        "max_attempt": max((o.get("attempt", 0) for o in final.values()), default=0),
    }


def push_alert(
    intake_url: str,
    *,
    signal: str,
    project: str,
    service: str,
    revision: str,
    observed: float,
    auth: bool,
) -> dict[str, Any]:
    alert = build_monitoring_alert(
        signal=signal,  # type: ignore[arg-type]
        project_id=project,
        service_name=service,
        revision_name=revision,
        observed_value=observed,
    )
    envelope = wrap_as_pubsub_push(alert, subscription=f"projects/{project}/subscriptions/sre-alerts")
    with make_client(intake_url, auth=auth) as http:
        res = http.post("/alerts/pubsub", json=envelope)
    return {"status": res.status_code, "incident_id": alert["incident"]["incident_id"], "policy": alert["incident"]["policy_name"]}


def run(args: argparse.Namespace) -> dict[str, Any]:
    scenario = SCENARIOS[args.scenario]
    summary: dict[str, Any] = {"scenario": args.scenario, "name": scenario["name"], "title": scenario["title"]}

    with make_client(args.api_url, auth=args.auth, timeout_s=args.timeout_s) as http:
        original = http.get("/internal/faults").raise_for_status().json()
        http.put("/internal/faults", json=scenario["faults"].model_dump()).raise_for_status()
        summary["faults"] = scenario["faults"].model_dump(exclude_defaults=True)
        # フォルトのキャッシュ TTL（2 秒）が切れるのを待つ
        time.sleep(args.fault_settle_s)

        orders: list[tuple[str, dict[str, Any]]] = [("normal", normal_order()) for _ in range(args.normal)]
        orders += [("abnormal", abnormal_order(args.scenario)) for _ in range(args.abnormal)]
        _RNG.shuffle(orders)
        results: list[dict[str, Any]] = []
        for label, body in orders:
            results.extend(send_orders(http, [body], label))

        summary["sent"] = len(results)
        summary["http_2xx"] = sum(1 for r in results if 200 <= r["status"] < 300)
        summary["http_4xx"] = sum(1 for r in results if 400 <= r["status"] < 500)
        summary["http_5xx"] = sum(1 for r in results if r["status"] >= 500 or r["status"] == 0)
        summary["zero_point_vip_orders"] = sum(
            1 for r in results if r["label"] == "abnormal" and r["status"] == 202 and r["earned_points"] == 0
        )
        accepted_ids = [r["order_id"] for r in results if r["order_id"]]
        if args.scenario == 2 and accepted_ids:
            summary["settlement"] = wait_for_settlement(http, accepted_ids, args.settle_s)

        if not args.keep_faults:
            http.put("/internal/faults", json=original).raise_for_status()
            summary["faults_restored"] = True

    if args.intake_url and not args.no_alert:
        observed = {
            1: float(summary["http_5xx"]),
            2: float(summary.get("settlement", {}).get("duplicate_charges", 0) or args.abnormal),
            3: float(summary["zero_point_vip_orders"]),
        }[args.scenario]
        summary["alert"] = push_alert(
            args.intake_url,
            signal=scenario["signal"],
            project=args.project,
            service=scenario["service"],
            revision=args.revision or f"{scenario['service']}-00042-demo",
            observed=observed,
            auth=args.auth,
        )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", type=int, choices=sorted(SCENARIOS), required=True)
    parser.add_argument("--api-url", default="http://127.0.0.1:8081")
    parser.add_argument("--intake-url", default="", help="sre-intake の URL。省略時はアラート Push をスキップ")
    parser.add_argument("--project", default="demo")
    parser.add_argument("--revision", default="", help="アラートに載せる Cloud Run リビジョン名")
    parser.add_argument("--normal", type=int, default=15)
    parser.add_argument("--abnormal", type=int, default=5)
    parser.add_argument("--settle-s", type=float, default=90.0)
    parser.add_argument("--fault-settle-s", type=float, default=2.5)
    parser.add_argument("--timeout-s", type=float, default=30.0)
    parser.add_argument("--auth", action="store_true")
    parser.add_argument("--no-alert", action="store_true")
    parser.add_argument("--keep-faults", action="store_true", help="終了後もフォルトを ON のままにする")
    args = parser.parse_args(argv)
    print(json.dumps(run(args), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
