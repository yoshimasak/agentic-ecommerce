"""sre-webhooks: the public relay from GitHub to sre-intake.

It is the project's only public service, so every request must carry a valid
``X-Hub-Signature-256``. ``issue_comment`` and ``pull_request`` deliveries become
commands, which go to sre-intake's ``POST /commands`` with an ID token. Every ignored
delivery logs ``github_event_ignored`` with its ``event``, ``reason`` and
``delivery_id``, so a drill can read why a comment started nothing.
"""

import json
import logging
from collections.abc import Callable
from typing import Any, Protocol

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from shop_common import configure_logging
from sre_common.orchestrator_api import id_token_provider

from sre_intake.config import WebhookSettings, load_webhook_settings
from sre_intake.github_events import (
    Ignored,
    command_from_issue_comment,
    command_from_issues,
    command_from_pull_request,
    verify_signature,
)

logger = logging.getLogger(__name__)

FORWARD_TIMEOUT_S = 10.0


class IntakeForwarder(Protocol):
    def forward(self, path: str, body: dict) -> dict: ...


class HttpIntakeForwarder:
    """POSTs JSON to sre-intake with an ID token; raises on a non-2xx answer."""

    def __init__(
        self, base_url: str, http: httpx.Client, id_token: Callable[[], str]
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http
        self.id_token = id_token

    def forward(self, path: str, body: dict) -> dict:
        response = self.http.post(
            f"{self.base_url}{path}",
            json=body,
            headers={"Authorization": f"Bearer {self.id_token()}"},
            timeout=FORWARD_TIMEOUT_S,
        )
        response.raise_for_status()
        return response.json()


def _ignored(event: str, reason: str, delivery_id: str) -> dict:
    logger.info(
        "github_event_ignored",
        extra={"event": event, "reason": reason, "delivery_id": delivery_id},
    )
    return {"status": "ignored", "reason": reason}


def create_app(settings: WebhookSettings, forwarder: IntakeForwarder) -> FastAPI:
    app = FastAPI(title="sre-webhooks")

    @app.post("/github")
    async def github(request: Request) -> Any:
        body = await request.body()
        event = request.headers.get("X-GitHub-Event", "")
        delivery_id = request.headers.get("X-GitHub-Delivery", "")
        signature = request.headers.get("X-Hub-Signature-256")
        if not verify_signature(settings.github_webhook_secret, body, signature):
            logger.warning(
                "github_signature_invalid",
                extra={"event": event, "delivery_id": delivery_id},
            )
            raise HTTPException(401, "invalid signature")
        if event == "ping":
            logger.info("github_ping", extra={"delivery_id": delivery_id})
            return {"status": "pong"}
        if event not in ("issue_comment", "pull_request", "issues"):
            return _ignored(event, "unsupported_event", delivery_id)
        # A signed body that is not the JSON GitHub sends (for example a webhook set
        # to form encoding) is a configuration error: 400 shows it under Recent
        # Deliveries. pydantic's ValidationError is a ValueError.
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise TypeError("the body is not a JSON object")
            if event == "issue_comment":
                result = command_from_issue_comment(payload, repo=settings.github_repo)
            elif event == "issues":
                result = command_from_issues(payload, repo=settings.github_repo)
            else:
                result = command_from_pull_request(payload, repo=settings.github_repo)
        except (ValueError, TypeError) as exc:
            logger.warning(
                "github_payload_invalid",
                extra={
                    "event": event,
                    "delivery_id": delivery_id,
                    "error_type": type(exc).__name__,
                },
            )
            raise HTTPException(400, "unexpected payload") from None
        if isinstance(result, Ignored):
            return _ignored(event, result.reason, delivery_id)
        command = result.model_copy(update={"delivery_id": delivery_id})
        try:
            answer = await run_in_threadpool(
                forwarder.forward, "/commands", command.model_dump(mode="json")
            )
        except Exception as exc:  # any failure to reach intake is a 502
            logger.exception(
                "intake_forward_failed",
                extra={
                    "event": event,
                    "delivery_id": delivery_id,
                    "error_type": type(exc).__name__,
                },
            )
            return JSONResponse(
                status_code=502, content={"detail": "intake unavailable"}
            )
        logger.info(
            "github_command_forwarded",
            extra={
                "event": event,
                "delivery_id": delivery_id,
                "kind": command.kind,
                "status": answer.get("status") if isinstance(answer, dict) else None,
            },
        )
        return answer

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def build_app() -> FastAPI:
    """The uvicorn factory: ``uvicorn sre_intake.webhooks:build_app --factory``."""
    configure_logging("sre-webhooks")
    # httpx logs every request at INFO; the relay logs its own outcome per delivery.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_webhook_settings()
    forwarder = HttpIntakeForwarder(
        settings.intake_url, httpx.Client(), id_token_provider(settings.intake_url)
    )
    return create_app(settings, forwarder)
