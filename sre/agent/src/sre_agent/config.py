"""Settings for the SRE Agent service, read from the environment."""

import os
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, field, fields

# MODEL_MODE -> (Vertex AI location, model)
MODEL_MODES = {
    "global": ("global", "gemini-3.8-flash"),
    "tokyo": ("asia-northeast1", "gemini-3.5-flash"),
}

# The Datadog sites with a remote MCP endpoint (the GOV sites have none).
DATADOG_SITES = (
    "datadoghq.com",
    "us3.datadoghq.com",
    "us5.datadoghq.com",
    "datadoghq.eu",
    "ap1.datadoghq.com",
    "ap2.datadoghq.com",
    "uk1.datadoghq.com",
)
# Set all three to turn on the optional datadog MCP server, or none of them.
DATADOG_ENV = ("DATADOG_SITE", "DATADOG_API_KEY", "DATADOG_APP_KEY")


@dataclass(frozen=True)
class Settings:
    """Each field is read from the environment variable of the same name in upper
    case. Fields without a default are required. Secrets stay out of repr()."""

    google_cloud_project: str
    reader_sa_email: str
    orchestrator_url: str
    agent_url: str
    tasks_sa_email: str
    github_read_token: str = field(repr=False)

    model_mode: str = "global"
    # Langfuse は任意。両方のキーが設定されたときだけ langfuse MCP サーバーを使う
    # （Cymbal Store 版では Terraform が Langfuse の環境変数を渡さない）。
    langfuse_public_key: str = ""
    langfuse_secret_key: str = field(default="", repr=False)
    github_repo: str = "yoshimasak/agentic-ecommerce"
    # GitHub's open-source MCP server binary; the sre-agent image ships it.
    github_mcp_command: str = "github-mcp-server"
    langfuse_base_url: str = "http://10.10.1.10:3000"
    langfuse_ui_base: str = "http://localhost:3000/project/cymbal-shop"
    firestore_database: str = "sre-state"
    shop_firestore_database: str = "(default)"
    # 空のときは load_settings が GOOGLE_CLOUD_PROJECT から
    # projects/<project>/instances/sre-knowledge/databases/shop-graph を組み立てる。
    knowledge_database: str = ""
    tasks_queue: str = "sre-work"
    region: str = "asia-northeast1"
    # A fix run's worst case (1080 s of agent time + 420 s of tests + clone, patch
    # and PR) stays inside the 1800 s request and dispatch deadline.
    investigation_timeout_s: int = 1500
    fix_timeout_s: int = 1080
    fix_test_budget_s: int = 420
    fix_test_project_s: int = 240
    lease_seconds: int = 120
    workspace_root: str = "/workspace"
    skills_dir: str = "/app/skills"
    replay_harness: str = "/app/tools/replay.py"
    shop_venv: str = "/opt/shop-venv"
    auto_fix_min_confidence: float = 0.8
    auto_fix_max_pr_age_h: int = 24
    # false（既定）のとき、直近マージ PR が特定できなくても hotfix 推奨かつ検証済み原因コードが shop/ にあれば自動で修正 PR を起票する。
    auto_fix_require_pr: bool = False
    # The optional datadog MCP server (DATADOG_ENV): all three set, or none.
    datadog_site: str = ""
    datadog_api_key: str = field(default="", repr=False)
    datadog_app_key: str = field(default="", repr=False)

    @property
    def model_location(self) -> str:
        return MODEL_MODES[self.model_mode][0]

    @property
    def model_name(self) -> str:
        return MODEL_MODES[self.model_mode][1]

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def datadog_enabled(self) -> bool:
        return bool(self.datadog_site and self.datadog_api_key and self.datadog_app_key)


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    """Build Settings from *env*. An empty value counts as unset.

    Raises ValueError naming the variable when a required one is missing,
    MODEL_MODE is not a key of MODEL_MODES, DATADOG_SITE is set but not one of
    DATADOG_SITES, or only some of DATADOG_ENV are set (it then names the first
    missing one). Terraform sets all three or none, so a partial set is an
    operator error and the revision refuses to start.
    """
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
    site = values.get("datadog_site", "")
    if site and site not in DATADOG_SITES:
        raise ValueError(f"DATADOG_SITE must be one of {DATADOG_SITES}, got {site!r}")
    if not values.get("knowledge_database"):
        values["knowledge_database"] = (
            f"projects/{values['google_cloud_project']}/instances/sre-knowledge"
            "/databases/shop-graph"
        )
    datadog_set = [name for name in DATADOG_ENV if values.get(name.lower())]
    if datadog_set and len(datadog_set) < len(DATADOG_ENV):
        missing = next(name for name in DATADOG_ENV if name not in datadog_set)
        raise ValueError(
            f"{missing} is not set: set all of {', '.join(DATADOG_ENV)} or none"
        )
    return Settings(**values)


def agent_secrets(settings: Settings) -> tuple[str, ...]:
    """The non-empty secrets the agent holds, for redaction and the disk scan.

    Empty values are dropped: an empty string matches every text and every file.
    """
    values = (
        settings.github_read_token,
        settings.langfuse_public_key,
        settings.langfuse_secret_key,
        settings.datadog_api_key,
        settings.datadog_app_key,
    )
    return tuple(v for v in values if v)
