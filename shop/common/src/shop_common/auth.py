"""Cloud Run サービス間呼び出し用の Google OIDC ID トークン取得・キャッシュヘルパー。"""

import threading
import time
from collections.abc import Callable

# メタデータサーバーが発行する Google OIDC ID トークンの有効期限は 3600 秒（1 時間）。
# 安全マージンを見て 3000 秒（50 分）で再取得する。
_TOKEN_TTL_S = 3000.0


def id_token_headers_provider(
    audience: str,
    *,
    enabled: bool | None = None,
    fetcher: Callable[[str], str] | None = None,
    ttl_s: float = _TOKEN_TTL_S,
) -> Callable[[], dict[str, str]]:
    """指定 ``audience`` 向けの ``Authorization: Bearer <id_token>`` ヘッダーを返す関数を生成する。

    - ``enabled`` が明示されない場合、``audience`` が ``https://`` で始まるときのみ有効化する
      （ローカル開発の ``http://127.0.0.1:8081`` や単体テストの ``http://shop-api.test`` では空 dict を返す）。
    - 取得したトークンはプロセス内で ``ttl_s`` 秒間キャッシュし、リクエストごとのメタデータサーバー呼び出しを避ける。
    """
    clean_audience = audience.rstrip("/")
    use_auth = clean_audience.startswith("https://") if enabled is None else enabled
    if not use_auth:
        return lambda: {}

    lock = threading.Lock()
    state: dict[str, object] = {"token": "", "expires_at": 0.0}

    def _default_fetch(target_audience: str) -> str:
        import google.auth.transport.requests
        from google.oauth2 import id_token

        return id_token.fetch_id_token(google.auth.transport.requests.Request(), target_audience)

    fetch = fetcher or _default_fetch

    def get_headers() -> dict[str, str]:
        now = time.monotonic()
        with lock:
            token = str(state["token"])
            expires_at = float(state["expires_at"])  # type: ignore[arg-type]
            if not token or now >= expires_at:
                token = fetch(clean_audience)
                state["token"] = token
                state["expires_at"] = now + ttl_s
        return {"Authorization": f"Bearer {token}"}

    return get_headers
