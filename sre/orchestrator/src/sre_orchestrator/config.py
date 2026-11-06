"""Settings for sre-orchestrator, read from the environment that Terraform sets."""

import os
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, field, fields


@dataclass(frozen=True)
class Settings:
    """Each field is read from the environment variable of the same name in upper
    case. Fields without a default are required. The token stays out of repr()."""

    google_cloud_project: str
    github_repo: str
    github_write_token: str = field(repr=False)
    knowledge_database: str
    pr_base_branch: str = "main"
    git_author_name: str = "sre-agent"
    # The noreply address of yoshimasak, who owns the write token and the repository, so GitHub
    # links fix commits to that account. Never sre-agent@users.noreply.github.com: that
    # is the noreply namespace of an unrelated GitHub organization named sre-agent.
    git_author_email: str = "yoshimasak@users.noreply.github.com"


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    """Build Settings from *env*. An empty value counts as unset.

    GITHUB_WRITE_TOKEN is stripped: a secret version added by pasting into
    ``gcloud secrets versions add --data-file=-`` usually ends with a newline, which
    would break both the Authorization header and git's extraheader.

    Raises ValueError naming the variable when a required one is missing.
    """
    values: dict[str, str] = {}
    for f in fields(Settings):
        name = f.name.upper()
        raw = env.get(name, "")
        if f.name == "github_write_token":
            raw = raw.strip()
        if raw:
            values[f.name] = raw
        elif f.default is MISSING:
            raise ValueError(f"required environment variable {name} is not set")
    return Settings(**values)
