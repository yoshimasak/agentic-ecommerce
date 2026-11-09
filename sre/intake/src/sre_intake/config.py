"""Settings for sre-intake and the public relay sre-webhooks, read from the environment.

Each field is read from the environment variable of the same name in upper case, which
Terraform sets on the Cloud Run service. Fields without a default are required, and an
empty value counts as unset.

sre-intake polls Datadog monitor alerts only when ``DATADOG_SITE``,
``DATADOG_API_KEY`` and ``DATADOG_APP_KEY`` are all set. Terraform sets all three or
none, so a partial set or an unknown site is an operator error: the revision fails to
start, and the previous one keeps serving.
"""

import os
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, field, fields

# The Datadog sites with an API and an MCP endpoint (GOV sites excluded).
DATADOG_SITES = (
    "datadoghq.com",
    "us3.datadoghq.com",
    "us5.datadoghq.com",
    "datadoghq.eu",
    "ap1.datadoghq.com",
    "ap2.datadoghq.com",
    "uk1.datadoghq.com",
)
DATADOG_ENV = ("DATADOG_SITE", "DATADOG_API_KEY", "DATADOG_APP_KEY")


@dataclass(frozen=True)
class IntakeSettings:
    google_cloud_project: str
    tasks_sa_email: str
    agent_url: str
    orchestrator_url: str
    github_repo: str
    firestore_database: str = "sre-state"
    tasks_queue: str = "sre-work"
    resolve_queue: str = "sre-resolve"
    # SWE エージェント（別 Cloud Run サービス）の URL と Cloud Tasks キュー名。
    swe_agent_url: str = ""
    swe_tasks_queue: str = "swe-work"
    # Alerts received within this many seconds of the incident's last one join it.
    group_window_s: int = 1800
    # Pub/Sub messages published longer ago are acknowledged and ignored.
    max_alert_age_s: int = 3600
    # A merged fix PR is written back to the knowledge graph after this delay.
    resolve_delay_s: int = 300
    region: str = "asia-northeast1"
    # Datadog's API site and its read-only API and application keys.
    datadog_site: str = ""
    datadog_api_key: str = field(default="", repr=False)
    datadog_app_key: str = field(default="", repr=False)
    # Each Datadog poll reads this many seconds of monitor events, so it can pair a
    # recovery with the trigger that opened its cycle.
    datadog_context_s: int = 21600

    def __post_init__(self) -> None:
        values = (self.datadog_site, self.datadog_api_key, self.datadog_app_key)
        if self.datadog_site and self.datadog_site not in DATADOG_SITES:
            raise ValueError(
                f"DATADOG_SITE must be one of {', '.join(DATADOG_SITES)}, "
                f"got {self.datadog_site!r}"
            )
        if any(values) and not all(values):
            missing = next(name for name, value in zip(DATADOG_ENV, values) if not value)
            raise ValueError(
                f"{missing} is not set: set {', '.join(DATADOG_ENV)} together or not at all"
            )

    @property
    def datadog_enabled(self) -> bool:
        """Datadog monitor alerts are polled only with the site and both keys."""
        return bool(self.datadog_site and self.datadog_api_key and self.datadog_app_key)


@dataclass(frozen=True)
class WebhookSettings:
    intake_url: str
    github_repo: str
    github_webhook_secret: str = field(repr=False)


def _load[T](cls: type[T], env: Mapping[str, str]) -> T:
    """Build ``cls`` from ``env``; raises ValueError naming a missing or bad variable."""
    values: dict[str, object] = {}
    for f in fields(cls):
        name = f.name.upper()
        raw = env.get(name, "")
        if f.default is MISSING:
            if not raw:
                raise ValueError(f"required environment variable {name} is not set")
            values[f.name] = raw
        elif raw:
            kind = type(f.default)
            try:
                values[f.name] = kind(raw)
            except ValueError:
                raise ValueError(
                    f"{name} must be {kind.__name__}, got {raw!r}"
                ) from None
    return cls(**values)


def load_intake_settings(env: Mapping[str, str] = os.environ) -> IntakeSettings:
    return _load(IntakeSettings, env)


def load_webhook_settings(env: Mapping[str, str] = os.environ) -> WebhookSettings:
    return _load(WebhookSettings, env)
