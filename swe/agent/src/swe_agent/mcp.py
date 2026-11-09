"""SWE Agent が利用する読み取り専用 MCP サーバー設定（Spanner Graph + GitHub）とトークン発行。"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

import google.auth
import google.oauth2.credentials
from google.antigravity.types import McpStdioServer, McpStreamableHttpServer
from google.auth import impersonated_credentials
from google.auth.transport.requests import Request

from swe_agent.config import Settings

CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"
TOKEN_LIFETIME_S = 3600
MAX_MIN_VALID_S = TOKEN_LIFETIME_S - 300


class TokenLifetimeError(RuntimeError):
    """発行されたリーダートークンの有効期限が実行タイムアウトを下回る場合の例外。"""


@dataclass(frozen=True)
class ReaderToken:
    token: str = field(repr=False)
    expiry: datetime


def mint_reader_token(
    target_sa: str,
    *,
    min_valid_s: int,
    source=None,
    request=None,
    now: datetime | None = None,
) -> ReaderToken:
    """読み取り専用サービスアカウント（``sre-reader``）の短期アクセストークンを借用発行する。"""
    if min_valid_s > MAX_MIN_VALID_S:
        raise ValueError(f"min_valid_s={min_valid_s} exceeds {MAX_MIN_VALID_S}")
    if source is None:
        source, _ = google.auth.default(scopes=[CLOUD_PLATFORM])
    creds = impersonated_credentials.Credentials(
        source_credentials=source,
        target_principal=target_sa,
        target_scopes=[CLOUD_PLATFORM],
        lifetime=TOKEN_LIFETIME_S,
    )
    creds.refresh(request if request is not None else Request())
    if now is None:
        now = datetime.now(UTC)
    expiry = creds.expiry
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    left = (expiry - now).total_seconds()
    if left < min_valid_s:
        raise TokenLifetimeError(
            f"token for {target_sa} expires in {left:.0f} s, run needs {min_valid_s} s"
        )
    return ReaderToken(token=creds.token, expiry=expiry)


@dataclass(frozen=True)
class McpServerSpec:
    """SWE エージェントが接続する読み取り専用 MCP サーバー仕様。"""

    name: str
    url: str | None
    auth: Literal["google", "github"]
    enabled_tools: tuple[str, ...] | None
    command: tuple[str, ...] | None = None


@dataclass(frozen=True)
class McpCredentials:
    google_token: str = field(repr=False)
    github_token: str = field(repr=False)


def build_specs(settings: Settings) -> tuple[McpServerSpec, ...]:
    """SWE エージェントが使用する MCP サーバー一覧（Spanner Graph と GitHub のみ・読み取り専用）。"""
    return (
        McpServerSpec(
            name="spanner",
            url="https://spanner.googleapis.com/mcp",
            auth="google",
            enabled_tools=("create_session", "execute_sql_readonly"),
        ),
        McpServerSpec(
            name="github",
            url=None,
            auth="github",
            enabled_tools=None,
            command=(
                settings.github_mcp_command,
                "stdio",
                "--read-only",
                "--toolsets",
                "repos,issues,pull_requests",
            ),
        ),
    )


def server_headers(spec: McpServerSpec, creds: McpCredentials) -> dict[str, str]:
    if spec.auth == "google":
        return {"Authorization": f"Bearer {creds.google_token}"}
    return {}


def build_mcp_servers(
    specs: Iterable[McpServerSpec], creds: McpCredentials
) -> list[McpStreamableHttpServer | McpStdioServer]:
    """Antigravity SDK に渡す MCP サーバー設定オブジェクトを構築する。"""
    servers: list[McpStreamableHttpServer | McpStdioServer] = []
    for spec in specs:
        enabled = list(spec.enabled_tools) if spec.enabled_tools is not None else None
        if spec.url is not None:
            servers.append(
                McpStreamableHttpServer(
                    name=spec.name,
                    url=spec.url,
                    headers=server_headers(spec, creds),
                    timeout=30.0,
                    sse_read_timeout=300.0,
                    enabled_tools=enabled,
                )
            )
        else:
            assert spec.command is not None
            servers.append(
                McpStdioServer(
                    name=spec.name,
                    command=spec.command[0],
                    args=list(spec.command[1:]),
                    env={"GITHUB_PERSONAL_ACCESS_TOKEN": creds.github_token},
                    enabled_tools=enabled,
                )
            )
    return servers
