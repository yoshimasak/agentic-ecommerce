"""フォルトスイッチ（カオス注入設定）を表示・設定・クリアする。

    python -m shop_scenarios.faults show
    python -m shop_scenarios.faults set coupon_bug_enabled=true
    python -m shop_scenarios.faults set payment_latency_ms=20000 bypass_idempotency_lock=true
    python -m shop_scenarios.faults clear

shop-api の ``/internal/faults`` を経由するため、ローカル（インメモリ）でも Cloud Run
（Firestore ``ops/faults``）でも同じコマンドで操作できる。
"""

import argparse
import json
import sys
from typing import Any

from pydantic import ValidationError
from shop_common.faults import Faults

from shop_scenarios import make_client

DEFAULT_API_URL = "http://127.0.0.1:8081"


def parse_assignments(args: list[str]) -> dict[str, Any]:
    """``KEY=VALUE`` 文字列を ``Faults`` のフィールド型に合わせて解釈する。"""
    raw: dict[str, str] = {}
    for arg in args:
        key, equals, value = arg.partition("=")
        if not equals:
            raise ValueError(f"KEY=VALUE 形式で指定してください: {arg!r}")
        if key not in Faults.model_fields:
            known = ", ".join(Faults.model_fields)
            raise ValueError(f"不明なフォルト {key!r}（指定可能: {known}）")
        raw[key] = value
    try:
        faults = Faults.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(f"{e['loc'][0]}={e['input']!r}: {e['msg']}" for e in exc.errors())
        raise ValueError(f"不正な値: {problems}") from None
    return faults.model_dump(include=set(raw))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api-url", default=DEFAULT_API_URL)
    parser.add_argument("--auth", action="store_true", help="Cloud Run 向け ID トークンを付与する")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show")
    set_parser = sub.add_parser("set")
    set_parser.add_argument("assignments", nargs="+", metavar="KEY=VALUE")
    sub.add_parser("clear")
    args = parser.parse_args(argv)

    with make_client(args.api_url, auth=args.auth) as http:
        if args.command == "show":
            current = http.get("/internal/faults").raise_for_status().json()
        elif args.command == "set":
            try:
                updates = parse_assignments(args.assignments)
            except ValueError as exc:
                print(f"faults: {exc}", file=sys.stderr)
                return 2
            current = http.get("/internal/faults").raise_for_status().json()
            current = http.put("/internal/faults", json={**current, **updates}).raise_for_status().json()
        else:
            current = http.put("/internal/faults", json=Faults().model_dump()).raise_for_status().json()
    print(json.dumps(current, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
