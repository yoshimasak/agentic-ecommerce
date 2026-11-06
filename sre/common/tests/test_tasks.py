from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import AlreadyExists, GoogleAPICallError
from google.cloud.tasks_v2 import Task

from sre_common.tasks import CloudTasksEnqueuer, EnqueueError


def test_enqueue_builds_named_oidc_task():
    client = MagicMock()
    created_task = None

    def capture_create_task(request):
        nonlocal created_task
        created_task = request
        return Task(name=request.task.name)

    client.create_task = capture_create_task
    client.queue_path.return_value = "projects/demo-project/locations/asia-northeast1/queues/sre-work"

    now = datetime(2026, 11, 2, 9, 30, 0, tzinfo=timezone.utc)

    def fixed_clock():
        return now

    enqueuer = CloudTasksEnqueuer(
        client=client,
        project="demo-project",
        region="asia-northeast1",
        target_url="https://sre-agent-425394763663.asia-northeast1.run.app",
        sa_email="sre-tasks@demo-project.iam.gserviceaccount.com",
        dispatch_deadline_s=1800,
        clock=fixed_clock
    )

    result = enqueuer.enqueue(
        queue="sre-work",
        path="/investigations",
        body={"incident_id": "inc-20261102-093000-a1b2c3"},
        task_id="investigation-inc-20261102-093000-a1b2c3-a1"
    )

    assert result == "created"
    assert created_task.parent == "projects/demo-project/locations/asia-northeast1/queues/sre-work"
    assert created_task.task.name == "projects/demo-project/locations/asia-northeast1/queues/sre-work/tasks/investigation-inc-20261102-093000-a1b2c3-a1"
    assert created_task.task.http_request.url == "https://sre-agent-425394763663.asia-northeast1.run.app/investigations"
    assert created_task.task.http_request.oidc_token.service_account_email == "sre-tasks@demo-project.iam.gserviceaccount.com"
    assert created_task.task.http_request.oidc_token.audience == "https://sre-agent-425394763663.asia-northeast1.run.app"
    assert created_task.task.dispatch_deadline.seconds == 1800


def test_enqueue_already_exists_returns_exists():
    client = MagicMock()
    client.create_task.side_effect = AlreadyExists("Task already exists")
    client.queue_path.return_value = "projects/demo-project/locations/asia-northeast1/queues/sre-work"

    enqueuer = CloudTasksEnqueuer(
        client=client,
        project="demo-project",
        region="asia-northeast1",
        target_url="https://sre-agent-425394763663.asia-northeast1.run.app",
        sa_email="sre-tasks@demo-project.iam.gserviceaccount.com"
    )

    result = enqueuer.enqueue(
        queue="sre-work",
        path="/investigations",
        body={"test": "data"},
        task_id="test-task"
    )

    assert result == "exists"


def test_schedule_in_sets_schedule_time():
    client = MagicMock()
    created_task = None

    def capture_create_task(request):
        nonlocal created_task
        created_task = request
        return Task(name=request.task.name)

    client.create_task = capture_create_task
    client.queue_path.return_value = "projects/demo-project/locations/asia-northeast1/queues/sre-work"

    now = datetime(2026, 11, 2, 9, 30, 0, tzinfo=timezone.utc)

    def fixed_clock():
        return now

    enqueuer = CloudTasksEnqueuer(
        client=client,
        project="demo-project",
        region="asia-northeast1",
        target_url="https://sre-agent-425394763663.asia-northeast1.run.app",
        sa_email="sre-tasks@demo-project.iam.gserviceaccount.com",
        clock=fixed_clock
    )

    result = enqueuer.enqueue(
        queue="sre-work",
        path="/investigations",
        body={"test": "data"},
        task_id="scheduled-task",
        schedule_in_s=300
    )

    expected_time = now + timedelta(seconds=300)
    # schedule_time is a timestamp protobuf message
    schedule_ts = created_task.task.schedule_time
    # Check the timestamp value (could be in seconds attribute or as timestamp)
    if hasattr(schedule_ts, 'seconds'):
        assert schedule_ts.seconds == int(expected_time.timestamp())
    else:
        # It's a DatetimeWithNanoseconds, convert to timestamp
        import calendar
        assert int(schedule_ts.timestamp()) == int(expected_time.timestamp())


def test_other_google_api_error_raises_enqueue_error():
    client = MagicMock()
    client.create_task.side_effect = GoogleAPICallError("Unknown error")
    client.queue_path.return_value = "projects/demo-project/locations/asia-northeast1/queues/sre-work"

    enqueuer = CloudTasksEnqueuer(
        client=client,
        project="demo-project",
        region="asia-northeast1",
        target_url="https://sre-agent-425394763663.asia-northeast1.run.app",
        sa_email="sre-tasks@demo-project.iam.gserviceaccount.com"
    )

    with pytest.raises(EnqueueError):
        enqueuer.enqueue(
            queue="sre-work",
            path="/test",
            body={},
            task_id="test-task"
        )
