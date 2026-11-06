"""shop-web の設定。Cloud Run では Terraform が環境変数として注入する。"""

import os
from dataclasses import dataclass
from pathlib import Path


def _default_static_dir() -> Path:
    """静的ファイルのディレクトリを解決する。

    editable インストール（開発時）では ``shop/web/static``、
    通常インストール（Docker）ではパッケージ内に同梱した ``shop_web/static`` を使う。
    """
    package_dir = Path(__file__).resolve().parent
    bundled = package_dir / "static"
    if bundled.is_dir():
        return bundled
    return package_dir.parents[1] / "static"


@dataclass(frozen=True)
class Settings:
    # プロキシ先の shop-api
    api_url: str = "http://127.0.0.1:8081"
    # sre-intake の URL。空ならバースト実行時のアラート Push をスキップする
    intake_url: str = ""
    # true の場合 sre-intake 呼び出しに Google ID トークンを付与する
    intake_auth: bool = False
    # 設定されている場合 shop-api の /internal/faults 操作に X-Demo-Admin-Token を付与する
    demo_admin_token: str = ""
    project: str = "demo"
    # アラートに載せる Cloud Run リビジョン名（K_REVISION）
    revision: str = ""
    # false にするとプレゼンター用の /api/demo/* を公開しない（404）
    demo_drawer_enabled: bool = True
    static_dir: Path = _default_static_dir()
    # shop-api へのプロキシ呼び出しタイムアウト
    proxy_timeout_s: float = 30.0


def _truthy(value: str, default: bool) -> bool:
    if value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def load_settings() -> Settings:
    """環境変数から設定を読む。"""
    env = os.environ
    return Settings(
        api_url=env.get("API_URL", Settings.api_url).rstrip("/"),
        intake_url=env.get("INTAKE_URL", "").rstrip("/"),
        intake_auth=_truthy(env.get("INTAKE_AUTH", ""), False),
        demo_admin_token=env.get("DEMO_ADMIN_TOKEN", ""),
        project=env.get("GOOGLE_CLOUD_PROJECT", "") or Settings.project,
        revision=env.get("K_REVISION", ""),
        demo_drawer_enabled=_truthy(env.get("DEMO_DRAWER_ENABLED", ""), True),
        static_dir=Path(env.get("STATIC_DIR", "") or _default_static_dir()),
        proxy_timeout_s=float(env.get("PROXY_TIMEOUT_S", Settings.proxy_timeout_s)),
    )
