"""Per-run tokens for sre-reader, the read-only identity behind the MCP servers."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

import google.auth
import google.oauth2.credentials
from google.auth import impersonated_credentials
from google.auth.transport.requests import Request

CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"
# The org policy denies lifetime extension, so one hour is the most a token gets.
TOKEN_LIFETIME_S = 3600
# Refuse deadlines that leave less than five minutes of margin inside one lifetime.
MAX_MIN_VALID_S = TOKEN_LIFETIME_S - 300


class TokenLifetimeError(RuntimeError):
    """The minted token expires before the run's deadline."""


@dataclass(frozen=True)
class ReaderToken:
    token: str = field(repr=False)
    expiry: datetime

    def credentials(self) -> google.oauth2.credentials.Credentials:
        return google.oauth2.credentials.Credentials(token=self.token)


def mint_reader_token(
    target_sa: str,
    *,
    min_valid_s: int,
    source=None,
    request=None,
    now: datetime | None = None,
) -> ReaderToken:
    """Mint a fresh one-hour token for *target_sa* by impersonation.

    *source* defaults to ADC and *request* to a requests transport. Raises
    ValueError when *min_valid_s* exceeds MAX_MIN_VALID_S (before any network
    call), and TokenLifetimeError when the token expires less than *min_valid_s*
    seconds after *now* (default: the time the token arrived).
    """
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
    # google-auth reports expiry as naive UTC.
    expiry = creds.expiry
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    left = (expiry - now).total_seconds()
    if left < min_valid_s:
        raise TokenLifetimeError(
            f"token for {target_sa} expires in {left:.0f} s, run needs {min_valid_s} s"
        )
    return ReaderToken(token=creds.token, expiry=expiry)
