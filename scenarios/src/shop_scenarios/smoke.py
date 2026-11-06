"""E2E スモークテスト: カタログ → 試算 → 注文 → 決済完了 までを 1 周する。

    python -m shop_scenarios.smoke --api-url http://127.0.0.1:8081

終了コード 0 = 成功。結果は 1 行 JSON で出力する。
"""

import argparse
import json
import sys
import time
from typing import Any

from shop_scenarios import make_client


def run(api_url: str, *, auth: bool, settle_s: float) -> dict[str, Any]:
    with make_client(api_url, auth=auth) as http:
        products = http.get("/v1/products").raise_for_status().json()
        product = products[0]
        variant = next(v for v in product["variants"] if v["stock"] > 0)
        body = {
            "customer_id": "cust-tanaka-vip",
            "member_tier": "vip",
            "items": [{"product_id": product["id"], "sku": variant["sku"], "quantity": 1}],
            "coupon_code": "VIP20",
            "points_to_use": 500,
            "payment_method": "credit_card",
        }
        quote = http.post("/v1/cart/quote", json=body).raise_for_status().json()
        accepted = http.post("/v1/orders", json=body).raise_for_status().json()
        order_id = accepted["order_id"]
        deadline = time.monotonic() + settle_s
        status = "pending"
        order: dict[str, Any] = {}
        while time.monotonic() < deadline and status not in ("completed", "payment_failed"):
            time.sleep(0.5)
            order = http.get(f"/v1/orders/{order_id}").raise_for_status().json()
            status = order["status"]
    ok = status == "completed" and order.get("charge_count") == 1 and quote["earned_points"] > 0
    return {
        "ok": ok,
        "order_id": order_id,
        "status": status,
        "charge_count": order.get("charge_count"),
        "total_jpy": quote["total_jpy"],
        "earned_points": quote["earned_points"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://127.0.0.1:8081")
    parser.add_argument("--auth", action="store_true")
    parser.add_argument("--settle-s", type=float, default=30.0)
    args = parser.parse_args(argv)
    result = run(args.api_url, auth=args.auth, settle_s=args.settle_s)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
