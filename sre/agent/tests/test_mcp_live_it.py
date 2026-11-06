"""Live checks against Google Cloud; they run only with SRE_IT=1.

The user's ADC must hold Token Creator on sre-reader and sre-agent. With
GITHUB_READ_TOKEN empty or unset, the server check skips github, with a warning.
"""

import os
import warnings

import httpx
import pytest
from google.cloud import spanner
from shop_knowledge.incidents import similar_incidents

from sre_agent.config import load_settings
from sre_agent.mcp import McpCredentials, build_specs
from sre_agent.selfcheck import check_servers, reader_write_denied
from sre_agent.tokens import mint_reader_token

pytestmark = pytest.mark.integration

# The deterministic values; non-empty environment variables override them.
# Langfuse is reachable only inside the VPC and is not checked here.
LIVE_DEFAULTS = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "READER_SA_EMAIL": "sre-reader@demo-project.iam.gserviceaccount.com",
    "ORCHESTRATOR_URL": "https://sre-orchestrator-425394763663.asia-northeast1.run.app",
    "AGENT_URL": "https://sre-agent-425394763663.asia-northeast1.run.app",
    "TASKS_SA_EMAIL": "sre-tasks@demo-project.iam.gserviceaccount.com",
    "GITHUB_READ_TOKEN": "unset",
    "LANGFUSE_PUBLIC_KEY": "unused",
    "LANGFUSE_SECRET_KEY": "unused",
}
QUERY = "チャット画面の文字化け"
ML_PREDICT_SQL = (
    "SELECT ARRAY_LENGTH(embeddings.values) AS dims "
    "FROM ML.PREDICT(MODEL HistoryEmbedding, "
    f"(SELECT '{QUERY}' AS content, 'RETRIEVAL_QUERY' AS task_type))"
)


@pytest.fixture(scope="module")
def live_settings():
    return load_settings(
        {**LIVE_DEFAULTS, **{k: v for k, v in os.environ.items() if v}}
    )


@pytest.fixture(scope="module")
def reader_token(live_settings):
    # A run needs its timeout plus five minutes of token life.
    return mint_reader_token(
        live_settings.reader_sa_email,
        min_valid_s=live_settings.investigation_timeout_s + 300,
    )


def graph_as(settings, token):
    """The knowledge graph database, opened with *token*'s credentials."""
    _, project, _, instance, _, database = settings.knowledge_database.split("/")
    # Built-in metrics would try to write to Cloud Monitoring as *token*'s account.
    client = spanner.Client(
        project=project, credentials=token.credentials(), disable_builtin_metrics=True
    )
    return client.instance(instance).database(database)


@pytest.mark.anyio
async def test_google_and_github_servers_list_their_allowlists_it(
    live_settings, reader_token
):
    specs = [s for s in build_specs(live_settings) if s.name != "langfuse"]
    if not os.environ.get("GITHUB_READ_TOKEN"):
        warnings.warn("GITHUB_READ_TOKEN is empty: github not checked", stacklevel=1)
        specs = [s for s in specs if s.name != "github"]
    creds = McpCredentials(
        google_token=reader_token.token,
        langfuse_basic="",
        github_token=live_settings.github_read_token,
    )

    checks = await check_servers(specs, creds)

    for c in checks:
        print(
            f"{c.name}: ok={c.ok} missing={c.missing_allowlisted} "
            f"exposed={c.write_tools_exposed} error={c.error} tools={c.tools}"
        )
    assert [c.name for c in checks if not c.ok] == []


def test_reader_cannot_write_firestore_it(live_settings, reader_token):
    with httpx.Client(timeout=30.0) as http:
        denied = reader_write_denied(
            reader_token.token, project=live_settings.google_cloud_project, http=http
        )
    assert denied is True


@pytest.mark.parametrize("account", ["sre-reader", "sre-agent"])
def test_ml_predict_runs_as_reader_and_agent_it(live_settings, account):
    email = f"{account}@{live_settings.google_cloud_project}.iam.gserviceaccount.com"
    token = mint_reader_token(email, min_valid_s=300)

    with graph_as(live_settings, token).snapshot() as snapshot:
        rows = [list(row) for row in snapshot.execute_sql(ML_PREDICT_SQL)]

    assert rows == [[768]]


def test_similar_incidents_runs_as_reader_it(live_settings, reader_token):
    # The graph may hold no incidents yet: this checks the code path only.
    assert isinstance(
        similar_incidents(graph_as(live_settings, reader_token), QUERY), list
    )
