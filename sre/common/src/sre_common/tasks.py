"""Cloud Tasks enqueueing."""

import json
from datetime import datetime, timezone
from typing import Literal, Protocol

from google.api_core.exceptions import AlreadyExists, GoogleAPICallError
from google.cloud import tasks_v2
from google.protobuf import duration_pb2, timestamp_pb2


class EnqueueError(Exception):
    """Error enqueueing a task."""


class TaskEnqueuer(Protocol):
    """Protocol for task enqueuers."""

    def enqueue(
        self,
        *,
        queue: str,
        path: str,
        body: dict,
        task_id: str,
        schedule_in_s: int = 0,
    ) -> Literal["created", "exists"]:
        """Enqueue a task."""
        ...


class CloudTasksEnqueuer:
    """Cloud Tasks task enqueuer."""

    def __init__(
        self,
        client: tasks_v2.CloudTasksClient,
        *,
        project: str,
        region: str,
        target_url: str,
        sa_email: str,
        dispatch_deadline_s: int = 1800,
        clock=None,
    ):
        self.client = client
        self.project = project
        self.region = region
        self.target_url = target_url.rstrip("/")
        self.sa_email = sa_email
        self.dispatch_deadline_s = dispatch_deadline_s
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def enqueue(
        self,
        *,
        queue: str,
        path: str,
        body: dict,
        task_id: str,
        schedule_in_s: int = 0,
    ) -> Literal["created", "exists"]:
        """Enqueue a task."""
        queue_path = self.client.queue_path(self.project, self.region, queue)
        task_name = f"{queue_path}/tasks/{task_id}"

        task = tasks_v2.Task(
            name=task_name,
            http_request=tasks_v2.HttpRequest(
                url=f"{self.target_url}{path}",
                http_method=tasks_v2.HttpMethod.POST,
                headers={"Content-Type": "application/json"},
                body=json.dumps(body).encode("utf-8"),
                oidc_token=tasks_v2.OidcToken(
                    service_account_email=self.sa_email,
                    audience=self.target_url,
                ),
            ),
            dispatch_deadline=duration_pb2.Duration(
                seconds=self.dispatch_deadline_s
            ),
        )

        if schedule_in_s > 0:
            now = self.clock()
            schedule_time = now.timestamp() + schedule_in_s
            task.schedule_time = timestamp_pb2.Timestamp(
                seconds=int(schedule_time)
            )

        try:
            request = tasks_v2.CreateTaskRequest(
                parent=queue_path,
                task=task
            )
            self.client.create_task(request=request)
            return "created"
        except AlreadyExists:
            return "exists"
        except GoogleAPICallError as e:
            raise EnqueueError(f"Failed to enqueue task: {e}") from e
