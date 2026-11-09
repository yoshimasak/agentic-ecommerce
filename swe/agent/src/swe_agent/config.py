"""SWE Agent サービスの設定読み込みモジュール。"""

import os
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, field, fields

MODEL_MODES = {
    "global": ("global", "gemini-3.8-flash"),
    "tokyo": ("asia-northeast1", "gemini-3.5-flash"),
}


@dataclass(frozen=True)
class Settings:
    """環境変数（大文字スネークケース）から読み込む不変設定オブジェクト。"""

    google_cloud_project: str
    reader_sa_email: str
    orchestrator_url: str
    github_read_token: str = field(repr=False)

    model_mode: str = "global"
    github_repo: str = "yoshimasak/agentic-ecommerce"
    github_mcp_command: str = "github-mcp-server"
    firestore_database: str = "sre-state"
    knowledge_database: str = ""
    region: str = "asia-northeast1"
    # Cloud Run リクエスト上限（1800 秒）内に収まるよう実行時間とテスト予算を設定する
    implement_timeout_s: int = 1200
    test_budget_s: int = 420
    test_project_s: int = 240
    lease_seconds: int = 120
    workspace_root: str = "/workspace"
    skills_dir: str = "/app/skills"
    shop_venv: str = "/opt/shop-venv"

    @property
    def model_location(self) -> str:
        return MODEL_MODES[self.model_mode][0]

    @property
    def model_name(self) -> str:
        return MODEL_MODES[self.model_mode][1]


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    """環境変数辞書から ``Settings`` を構築する。"""
    values: dict[str, object] = {}
    for f in fields(Settings):
        name = f.name.upper()
        raw = env.get(name, "")
        if f.default is MISSING:
            if not raw:
                raise ValueError(f"required environment variable {name} is not set")
            values[f.name] = raw
        elif raw:
            kind = type(f.default)
            if kind is bool:
                lowered = raw.strip().lower()
                if lowered in ("true", "1", "yes"):
                    values[f.name] = True
                elif lowered in ("false", "0", "no"):
                    values[f.name] = False
                else:
                    raise ValueError(f"{name} must be bool, got {raw!r}")
                continue
            try:
                values[f.name] = kind(raw)
            except ValueError:
                raise ValueError(
                    f"{name} must be {kind.__name__}, got {raw!r}"
                ) from None

    mode = values.get("model_mode", "global")
    if mode not in MODEL_MODES:
        raise ValueError(
            f"MODEL_MODE must be one of {sorted(MODEL_MODES)}, got {mode!r}"
        )
    if not values.get("knowledge_database"):
        values["knowledge_database"] = (
            f"projects/{values['google_cloud_project']}/instances/sre-knowledge"
            "/databases/shop-graph"
        )
    return Settings(**values)


def agent_secrets(settings: Settings) -> tuple[str, ...]:
    """ログ・出力秘匿化およびディスク漏洩スキャン対象のシークレット一覧。"""
    return tuple(v for v in (settings.github_read_token,) if v)
