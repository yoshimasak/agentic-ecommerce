"""Cymbal Store デモのシナリオ CLI 群。

- ``python -m shop_scenarios.faults  show|set|clear``  フォルトスイッチの操作
- ``python -m shop_scenarios.burst   --scenario 1|2|3`` バースト注文 + 即時アラート Push
- ``python -m shop_scenarios.smoke``                   E2E スモークテスト

いずれも ``--api-url``（shop-api の URL）を取り、``--auth`` 指定時は Cloud Run 向けの
Google ID トークンを付与する。shop-web の ``/api`` プロキシはパスが異なるため使えない。
"""

import os

import httpx


def id_token_headers(audience: str) -> dict[str, str]:
    """``audience`` 向けの Google ID トークンを ``Authorization`` ヘッダーにして返す。

    サービスアカウント（鍵ファイル / impersonation / メタデータサーバー）からのみ発行できる。
    ユーザー ADC では発行できないため、その場合は ``gcloud run services proxy`` を使い
    ``--no-auth`` で呼び出す。
    """
    import google.auth.transport.requests
    from google.oauth2 import id_token

    token = id_token.fetch_id_token(google.auth.transport.requests.Request(), audience)
    return {"Authorization": f"Bearer {token}"}


def admin_headers() -> dict[str, str]:
    """``DEMO_ADMIN_TOKEN`` が設定されていれば ``X-Demo-Admin-Token`` を付与する。"""
    token = os.environ.get("DEMO_ADMIN_TOKEN", "")
    return {"X-Demo-Admin-Token": token} if token else {}


def make_client(base_url: str, *, auth: bool, timeout_s: float = 30.0) -> httpx.Client:
    """共通の HTTP クライアントを作成する。"""
    headers = {**admin_headers()}
    if auth:
        headers.update(id_token_headers(base_url))
    return httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout_s)
