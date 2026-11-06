"""決済タスクを shop-worker へ届けるディスパッチャ。

本番は Cloud Tasks（OIDC トークン付き HTTP プッシュ）。ローカルでは Cloud Tasks の
再配信セマンティクスを模した :class:`LocalHttpDispatcher` がバックグラウンドスレッドで
ワーカーの ``POST /invoke`` を直接呼び、5xx / タイムアウト時に ``X-CloudTasks-TaskRetryCount``
をインクリメントして再送する。
"""

import json
import logging
import threading
import time
from datetime import timedelta
from typing import Any, Protocol

import httpx

from shop_api.config import Settings

logger = logging.getLogger(__name__)


class EnqueueError(Exception):
    """キューがタスクを受け付けなかった。"""


class TaskDispatcher(Protocol):
    def enqueue(self, task_id: str, payload: dict[str, Any], trace_header: str | None) -> None: ...


class CloudTasksDispatcher:
    """``{queue}/tasks/{task_id}`` という名前で 1 注文 1 タスクを作成する。"""

    def __init__(self, client: Any, settings: Settings) -> None:
        from google.cloud import tasks_v2

        self._tasks_v2 = tasks_v2
        self._client = client
        self._settings = settings
        self._queue_path = tasks_v2.CloudTasksClient.queue_path(
            settings.project, settings.region, settings.tasks_queue
        )

    def enqueue(self, task_id: str, payload: dict[str, Any], trace_header: str | None) -> None:
        from google.api_core.exceptions import GoogleAPICallError

        tasks_v2 = self._tasks_v2
        headers = {"Content-Type": "application/json"}
        if trace_header:
            headers["traceparent"] = trace_header
        task = tasks_v2.Task(
            name=f"{self._queue_path}/tasks/{task_id}",
            dispatch_deadline=timedelta(seconds=self._settings.task_dispatch_deadline_s),
            http_request=tasks_v2.HttpRequest(
                http_method=tasks_v2.HttpMethod.POST,
                url=f"{self._settings.worker_url}/invoke",
                headers=headers,
                body=json.dumps(payload, ensure_ascii=False).encode(),
                oidc_token=tasks_v2.OidcToken(
                    service_account_email=self._settings.tasks_sa_email,
                    audience=self._settings.worker_url,
                ),
            ),
        )
        try:
            self._client.create_task(parent=self._queue_path, task=task)
        except GoogleAPICallError as exc:
            raise EnqueueError(str(exc)) from exc


class LocalHttpDispatcher:
    """Cloud Tasks を使わないローカルモード用のディスパッチャ。

    ワーカー応答が 5xx またはタイムアウトなら、Cloud Tasks と同じく指数バックオフ
    （0.5s, 1s, 2s…）で ``max_attempts`` 回まで再配信する。4xx は再配信しない。
    """

    def __init__(
        self,
        worker_url: str,
        *,
        max_attempts: int = 3,
        dispatch_deadline_s: float = 15.0,
        base_backoff_s: float = 0.5,
    ) -> None:
        self._worker_url = worker_url.rstrip("/")
        self._max_attempts = max_attempts
        self._deadline_s = dispatch_deadline_s
        self._base_backoff_s = base_backoff_s

    def enqueue(self, task_id: str, payload: dict[str, Any], trace_header: str | None) -> None:
        thread = threading.Thread(
            target=self._deliver, args=(task_id, payload, trace_header), daemon=True
        )
        thread.start()

    def _deliver(self, task_id: str, payload: dict[str, Any], trace_header: str | None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        for attempt in range(self._max_attempts):
            headers = {
                "Content-Type": "application/json",
                "X-CloudTasks-TaskName": task_id,
                "X-CloudTasks-TaskRetryCount": str(attempt),
                "X-CloudTasks-TaskExecutionCount": str(attempt),
            }
            if trace_header:
                headers["traceparent"] = trace_header
            try:
                response = httpx.post(
                    f"{self._worker_url}/invoke",
                    content=body,
                    headers=headers,
                    timeout=self._deadline_s,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "local_dispatch_retry",
                    extra={"task_id": task_id, "attempt": attempt, "cause": repr(exc)},
                )
            else:
                if response.status_code < 500:
                    return
                logger.warning(
                    "local_dispatch_retry",
                    extra={"task_id": task_id, "attempt": attempt, "status": response.status_code},
                )
            time.sleep(self._base_backoff_s * (2**attempt))
        logger.error("local_dispatch_exhausted", extra={"task_id": task_id})
