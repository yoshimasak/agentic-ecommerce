"""What the flows run on: the services, the per-run factories and the lease heartbeat."""

import contextvars
import logging
import threading
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from google.cloud.spanner_v1 import param_types
from shop_knowledge.incidents import (
    SimilarIncident,
    nearest_snapshot,
    similar_incidents,
)
from sre_common.github import GitHubClient
from sre_common.incidents import IncidentStore, RunKind
from sre_common.orchestrator_api import OrchestratorClient
from sre_common.tasks import TaskEnqueuer

from sre_agent.runner import AgentRunner
from sre_agent.sandbox import Sandbox
from sre_agent.selfcheck import list_server_tools
from sre_agent.tokens import ReaderToken
from sre_agent.verify import Verifier
from sre_agent.workspace import Workspace

logger = logging.getLogger(__name__)

PR_INDEXED_SQL = (
    "SELECT pr_id FROM PullRequests WHERE repo = 'agentic-ecommerce' AND number = @n"
)
# The standalone query of Task 4's live test: an embedding of a fixed text.
PREDICT_DIMS_SQL = (
    "SELECT ARRAY_LENGTH(embeddings.values) AS dims "
    "FROM ML.PREDICT(MODEL HistoryEmbedding, "
    "(SELECT 'チャット画面の文字化け' AS content, 'RETRIEVAL_QUERY' AS task_type))"
)


class RunFailed(Exception):
    """A run stops: *reason* is what its failure notice names, *detail* what the
    notice quotes after it."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class KnowledgeReader(Protocol):
    def similar(
        self, text: str, k: int = 3, *, exclude_key: str | None = None
    ) -> list[SimilarIncident]: ...

    def nearest_snapshot(self, sha: str) -> str | None: ...

    def pr_indexed(self, number: int) -> bool: ...

    def predict_dims(self) -> int: ...


class SpannerKnowledgeReader:
    """``KnowledgeReader`` on the knowledge graph database, with the service's own
    credentials (sre-agent, ``spanner.databaseReader``)."""

    def __init__(
        self,
        database: Any,
        *,
        similar_fn: Callable[..., list[SimilarIncident]] = similar_incidents,
        nearest_fn: Callable[..., str | None] = nearest_snapshot,
    ) -> None:
        self.database = database
        self._similar_fn = similar_fn
        self._nearest_fn = nearest_fn

    def similar(
        self, text: str, k: int = 3, *, exclude_key: str | None = None
    ) -> list[SimilarIncident]:
        """The *k* past incidents closest to *text*, never *exclude_key*: one more
        is asked for, so dropping the incident itself still leaves *k*."""
        rows = self._similar_fn(self.database, text, k=k + 1)
        return [row for row in rows if row.incident_key != exclude_key][:k]

    def nearest_snapshot(self, sha: str) -> str | None:
        return self._nearest_fn(self.database, sha)

    def pr_indexed(self, number: int) -> bool:
        """True once the re-index has written the pull request's row."""
        with self.database.snapshot() as snapshot:
            rows = list(
                snapshot.execute_sql(
                    PR_INDEXED_SQL,
                    params={"n": number},
                    param_types={"n": param_types.INT64},
                )
            )
        return bool(rows)

    def predict_dims(self) -> int:
        with self.database.snapshot() as snapshot:
            rows = [list(row) for row in snapshot.execute_sql(PREDICT_DIMS_SQL)]
        return rows[0][0]


@dataclass
class AgentDeps:
    """The services the flows call and the factories of per-run resources.

    *github* holds the read token. *verifier_factory* takes the workspace, the
    reader token, the deploys and the alerts; *firestore_reader* makes a client on
    the ``shop`` database with the reader's credentials. *mcp_lister* lists a
    server's tools (``list_server_tools``); each investigation probes the optional
    MCP servers with it first.
    """

    store: IncidentStore
    runner: AgentRunner
    orchestrator: OrchestratorClient
    github: GitHubClient
    run_client: Any
    knowledge: KnowledgeReader
    enqueuer: TaskEnqueuer
    mint_token: Callable[[int], ReaderToken]
    sandbox_factory: Callable[[Workspace], Sandbox]
    cloner: Callable[[Workspace, str, str], None]
    verifier_factory: Callable[[Workspace, ReaderToken, dict, list[dict]], Verifier]
    firestore_reader: Callable[[ReaderToken], Any]
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    mcp_lister: Callable[..., Awaitable[Iterable[str]]] = list_server_tools


class Heartbeat:
    """Renews a claimed run's lease every ``lease_s / 3`` seconds until stopped.

    It runs in a thread, so blocking steps of the flow (clone, verification) never
    starve it, and it carries the caller's log context.
    """

    def __init__(
        self,
        store: IncidentStore,
        incident_id: str,
        kind: RunKind,
        attempt: int,
        lease_s: int,
    ) -> None:
        self._renew = lambda: store.renew_run(incident_id, kind, attempt, lease_s)
        self._interval = lease_s / 3
        self._stop = threading.Event()
        context = contextvars.copy_context()
        self._thread = threading.Thread(
            target=context.run, args=(self._loop,), daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=10)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                if not self._renew():
                    logger.warning("lease_lost")
                    return
            except Exception as exc:  # noqa: BLE001 - the next beat tries again
                logger.warning(
                    "lease_renew_failed", extra={"error_type": type(exc).__name__}
                )
