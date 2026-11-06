"""Fakes and fixtures shared by the sre-intake tests."""

import json
import logging
import os

import pytest
from shop_common import configure_logging
from sre_common.incidents import GroupResult, Rejection, RunTicket
from sre_common.orchestrator_api import CommentRef


def pytest_configure(config):
    config.addinivalue_line("markers", "integration: mark test as integration test")


@pytest.fixture
def fs_sre_test():
    """Client for the sre-state-test database. Integration tests never touch sre-state."""
    if os.environ.get("SRE_IT") != "1":
        pytest.skip("integration test: set SRE_IT=1 to run")
    from google.cloud import firestore

    return firestore.Client(project="demo-project", database="sre-state-test")


class FakeStore:
    """A scripted IncidentStore.

    Each method records its call in ``calls`` and returns what the test set up. With
    ``error`` set, every method raises it. ``record_command`` deduplicates by key.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.error: Exception | None = None
        self.group_result: GroupResult | None = None
        self.manual_result: GroupResult | None = None
        self.rerun_result: RunTicket | Rejection | None = None
        self.fix_result: RunTicket | Rejection | None = None
        self.incidents: dict[str, dict] = {}
        self.issues: dict[int, str] = {}
        self.commands: dict[str, dict] = {}

    def _call(self, name: str, **kwargs) -> None:
        self.calls.append((name, kwargs))
        if self.error is not None:
            raise self.error

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def group_alert(self, alert, *, received_at) -> GroupResult | None:
        self._call("group_alert", alert=alert, received_at=received_at)
        return self.group_result

    def open_manual(
        self, *, conversation_id, issue_number, issue_url, requested_by, received_at
    ) -> GroupResult | None:
        self._call(
            "open_manual",
            conversation_id=conversation_id,
            issue_number=issue_number,
            issue_url=issue_url,
            requested_by=requested_by,
            received_at=received_at,
        )
        return self.manual_result

    def record_command(self, key: str, command: dict) -> bool:
        self._call("record_command", key=key, command=command)
        if key in self.commands:
            return False
        self.commands[key] = command
        return True

    def get(self, incident_id: str) -> dict | None:
        self._call("get", incident_id=incident_id)
        return self.incidents.get(incident_id)

    def incident_for_issue(self, issue_number: int) -> str | None:
        self._call("incident_for_issue", issue_number=issue_number)
        return self.issues.get(issue_number)

    def request_rerun(self, incident_id: str) -> RunTicket | Rejection | None:
        self._call("request_rerun", incident_id=incident_id)
        return self.rerun_result

    def request_fix(
        self, incident_id: str, requested_by: str
    ) -> RunTicket | Rejection | None:
        self._call("request_fix", incident_id=incident_id, requested_by=requested_by)
        return self.fix_result


class FakeEnqueuer:
    """A TaskEnqueuer that records each call. A repeated task id answers ``exists``."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.error: Exception | None = None
        self._task_ids: set[str] = set()

    def enqueue(self, *, queue, path, body, task_id, schedule_in_s=0) -> str:
        self.calls.append(
            {
                "queue": queue,
                "path": path,
                "body": body,
                "task_id": task_id,
                "schedule_in_s": schedule_in_s,
            }
        )
        if self.error is not None:
            raise self.error
        if task_id in self._task_ids:
            return "exists"
        self._task_ids.add(task_id)
        return "created"


class FakeOrchestrator:
    """Records each comment as ``(issue_number, body)``; raises ``error`` when set."""

    def __init__(self) -> None:
        self.comments: list[tuple[int, str]] = []
        self.error: Exception | None = None

    def comment(self, number: int, body: str) -> CommentRef:
        self.comments.append((number, body))
        if self.error is not None:
            raise self.error
        comment_id = len(self.comments)
        url = f"https://github.com/yoshimasak/agentic-ecommerce/issues/{number}#issuecomment-{comment_id}"
        return CommentRef(id=comment_id, url=url)


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def enqueuer() -> FakeEnqueuer:
    return FakeEnqueuer()


@pytest.fixture
def orchestrator() -> FakeOrchestrator:
    return FakeOrchestrator()


class LogLines:
    """Reads the JSON lines the services' stdout handler wrote so far.

    ``logs()`` returns every line; ``logs("event")`` the lines whose message, up to
    any traceback, is that event name.
    """

    def __init__(self, capsys: pytest.CaptureFixture[str]) -> None:
        self._capsys = capsys
        self._lines: list[dict] = []

    def __call__(self, event: str | None = None) -> list[dict]:
        out = self._capsys.readouterr().out
        self._lines += [
            json.loads(line) for line in out.splitlines() if line[:1] == "{"
        ]
        if event is None:
            return list(self._lines)
        return [line for line in self._lines if line["message"].split("\n")[0] == event]


@pytest.fixture
def json_logs(capsys):
    """Install the JSON stdout handler, as build_app does, and remove it afterwards."""
    root = logging.getLogger()
    handlers, level = set(root.handlers), root.level
    configure_logging("sre-intake-test")
    yield LogLines(capsys)
    for handler in set(root.handlers) - handlers:
        root.removeHandler(handler)
    root.setLevel(level)
