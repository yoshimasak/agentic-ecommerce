"""shop-worker の設定。"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    project: str = ""
    api_url: str = "http://127.0.0.1:8081"
    firestore_database: str = "(default)"
    faults_path: str = "ops/faults"
    # 決済ゲートウェイ（モック）の基本処理時間
    gateway_base_latency_ms: int = 120
    # べき等性クレームの保持期間
    claim_ttl_s: int = 600
    in_memory: bool = False


def load_settings() -> Settings:
    """環境変数から設定を読む。``SHOP_IN_MEMORY=1`` ならローカルモード。"""
    env = os.environ
    return Settings(
        project=env.get("GOOGLE_CLOUD_PROJECT", ""),
        api_url=env.get("API_URL", Settings.api_url).rstrip("/"),
        firestore_database=env.get("FIRESTORE_DATABASE", Settings.firestore_database),
        faults_path=env.get("FAULTS_PATH", Settings.faults_path),
        gateway_base_latency_ms=int(env.get("GATEWAY_BASE_LATENCY_MS", Settings.gateway_base_latency_ms)),
        claim_ttl_s=int(env.get("CLAIM_TTL_S", Settings.claim_ttl_s)),
        in_memory=env.get("SHOP_IN_MEMORY", "").lower() in ("1", "true", "yes"),
    )
