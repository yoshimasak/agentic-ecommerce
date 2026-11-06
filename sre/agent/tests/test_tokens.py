from datetime import timedelta

import pytest

from sre_agent.tokens import TokenLifetimeError, mint_reader_token

READER = "sre-reader@demo-project.iam.gserviceaccount.com"
CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"


def test_mint_uses_impersonation_with_one_hour_lifetime(
    fake_impersonation, monkeypatch
):
    source, request = object(), object()

    token = mint_reader_token(
        READER,
        min_valid_s=1500,
        source=source,
        request=request,
        now=fake_impersonation.now,
    )

    (creds,) = fake_impersonation.instances
    assert creds.kwargs == {
        "source_credentials": source,
        "target_principal": READER,
        "target_scopes": [CLOUD_PLATFORM],
        "lifetime": 3600,
    }
    assert creds.refreshed_with == [request]
    assert token.token == "minted-token-canary"
    assert token.expiry == fake_impersonation.now + timedelta(seconds=3600)
    assert token.credentials().token == "minted-token-canary"

    # Without a source, ADC is asked for cloud-platform credentials.
    adc, adc_calls = object(), []
    monkeypatch.setattr(
        "google.auth.default",
        lambda **kw: adc_calls.append(kw) or (adc, "some-project"),
    )
    mint_reader_token(
        READER, min_valid_s=1500, request=request, now=fake_impersonation.now
    )
    assert adc_calls == [{"scopes": [CLOUD_PLATFORM]}]
    assert fake_impersonation.instances[-1].kwargs["source_credentials"] is adc


def test_mint_refuses_token_that_expires_before_deadline(fake_impersonation):
    fake_impersonation.expiry_after_refresh = timedelta(seconds=1000)
    with pytest.raises(TokenLifetimeError):
        mint_reader_token(
            READER,
            min_valid_s=1500,
            source=object(),
            request=object(),
            now=fake_impersonation.now,
        )
    assert len(fake_impersonation.instances[0].refreshed_with) == 1

    fake_impersonation.instances.clear()
    with pytest.raises(ValueError, match="min_valid_s"):
        mint_reader_token(
            READER,
            min_valid_s=3400,
            source=object(),
            request=object(),
            now=fake_impersonation.now,
        )
    assert not any(c.refreshed_with for c in fake_impersonation.instances)
