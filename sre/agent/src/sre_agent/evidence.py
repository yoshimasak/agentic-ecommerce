"""What the agent returns: typed evidence, with no verification state.

The models say what the agent claims and cite; nothing in them says whether a
reference exists or where it links. The host checks every reference afterwards
(``sre_agent.verify``).

``parse_draft`` turns the agent's structured output into an ``EvidenceDraft``. It
first cuts over-long text and lists to the limits below (``clamp_draft``), so a
verbose answer is shortened rather than rejected, then validates.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, model_validator

SUMMARY_MAX = 200
TEXT_MAX = 2000
LIST_MAX = {
    "hypotheses": 5,
    "logs": 20,
    "traces": 10,
    "checkpoints": 10,
    "code": 15,
    "prs": 5,
    "commits": 5,
    "revisions": 10,
    "alerts": 20,
    "execution_path": 30,
    "next_checks_ja": 10,
}


def _utc(value: datetime) -> datetime:
    """A time without a zone is UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _lower(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


UtcTime = Annotated[datetime, AfterValidator(_utc)]
FullSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$"), BeforeValidator(_lower)]
SummaryJa = Annotated[str, Field(max_length=SUMMARY_MAX)]
TextJa = Annotated[str, Field(max_length=TEXT_MAX)]
HypothesisKind = Literal[
    "deploy_regression",
    "cloud_tasks_retry",
    "langgraph_state",
    "ai_asset",
    "configuration",
    "infrastructure",
    "unknown",
]
Recommendation = Literal["keep_watching", "switch_to_faq", "hotfix", "prompt_rollback"]


class AlertRef(BaseModel):
    """An alert of this incident, by its key in the investigation context."""

    alert_key: str
    summary_ja: SummaryJa


class SloRef(BaseModel):
    """A Cloud Monitoring SLO."""

    service: str
    slo_id: str
    summary_ja: SummaryJa


class LogRef(BaseModel):
    """A Cloud Logging entry."""

    insert_id: str
    timestamp: UtcTime
    summary_ja: SummaryJa


class TraceRef(BaseModel):
    """A Langfuse trace."""

    trace_id: str
    observation_name: str = ""
    summary_ja: SummaryJa


class CheckpointRef(BaseModel):
    """A LangGraph checkpoint in the shop database (lg_threads/<thread_id>)."""

    thread_id: str
    checkpoint_ns: str = ""
    checkpoint_id: str
    node: str = ""
    summary_ja: SummaryJa


class StateDiffRef(BaseModel):
    """The last good checkpoint and the first bad one."""

    last_good: CheckpointRef
    first_bad: CheckpointRef


class CodeRef(BaseModel):
    """A line of a file at a commit."""

    path: str
    line: int = Field(ge=1)
    sha: FullSha
    qualname: str = ""
    graph_path: str = ""
    role: Literal["cause", "symptom", "context"]
    summary_ja: SummaryJa


class PrRef(BaseModel):
    number: int
    summary_ja: SummaryJa


class CommitRef(BaseModel):
    sha: str
    summary_ja: SummaryJa


class RevisionRef(BaseModel):
    """A Cloud Run revision."""

    service: str
    revision: str
    summary_ja: SummaryJa


class Evidence(BaseModel):
    alerts: list[AlertRef] = Field(max_length=LIST_MAX["alerts"])
    slos: list[SloRef]
    logs: list[LogRef] = Field(max_length=LIST_MAX["logs"])
    traces: list[TraceRef] = Field(max_length=LIST_MAX["traces"])
    checkpoints: list[CheckpointRef] = Field(max_length=LIST_MAX["checkpoints"])
    code: list[CodeRef] = Field(max_length=LIST_MAX["code"])
    prs: list[PrRef] = Field(max_length=LIST_MAX["prs"])
    commits: list[CommitRef] = Field(max_length=LIST_MAX["commits"])
    revisions: list[RevisionRef] = Field(max_length=LIST_MAX["revisions"])
    state_diff: StateDiffRef | None


class Impact(BaseModel):
    """Technical errors only, or customer impact. A count is null when unknown."""

    kind: Literal["technical_only", "customer_impact"]
    affected_conversations: int | None
    retries_absorbed: int | None
    faq_fallbacks: int | None
    duplicate_replies: int | None
    explanation_ja: TextJa


class Trend(BaseModel):
    """A one-off, or still going on."""

    kind: Literal["one_off", "ongoing"]
    first_seen: UtcTime
    still_happening: bool
    explanation_ja: TextJa


class Repro(BaseModel):
    """Whether a checkpoint replay reproduced the failure."""

    replayed: bool
    checkpoint: CheckpointRef | None
    result_ja: TextJa
    effort_ja: TextJa


class Judgments(BaseModel):
    impact: Impact
    trend: Trend
    repro: Repro


class Hypothesis(BaseModel):
    """A ranked cause; rank 1 is the most likely."""

    rank: int
    title_ja: TextJa
    confidence: float = Field(ge=0, le=1)
    kind: HypothesisKind
    lg_node: str = ""
    caused_by_pr: int | None
    caused_by_commit: str | None
    error_signature: str = ""
    explanation_ja: TextJa


class PathHop(BaseModel):
    """One step of an example request through the services."""

    timestamp: UtcTime
    service: str
    hop_ja: TextJa
    attempt: int | None
    status: str
    log: LogRef | None


class EvidenceDraft(BaseModel):
    """The investigation result. Hypotheses are kept in rank order."""

    summary_ja: SummaryJa
    since: UtcTime
    judgments: Judgments
    hypotheses: list[Hypothesis] = Field(max_length=LIST_MAX["hypotheses"])
    evidence: Evidence
    example_request_id: str
    execution_path: list[PathHop] = Field(max_length=LIST_MAX["execution_path"])
    next_checks_ja: list[TextJa] = Field(max_length=LIST_MAX["next_checks_ja"])
    recommendation: Recommendation
    recommendation_note_ja: TextJa

    @model_validator(mode="after")
    def _rank_order(self) -> "EvidenceDraft":
        self.hypotheses.sort(key=lambda h: h.rank)  # stable for equal ranks
        return self


class FixDraft(BaseModel):
    """The fix run's result. ``no_change_reason_ja`` is set when no code change is
    needed."""

    title: str = Field(max_length=72)
    summary_ja: SummaryJa
    files: list[str]
    tests_run: list[str]
    risk_ja: TextJa
    no_change_reason_ja: TextJa | None


def clamp_draft(raw: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of *raw* with each list in LIST_MAX cut to its limit, ``summary_ja``
    to SUMMARY_MAX characters and every other ``*_ja`` text to TEXT_MAX, at any
    depth. Everything else is copied as it is, malformed values included, for
    validation to report."""
    return _clamp(raw, None)


def parse_draft(raw: Mapping[str, Any]) -> EvidenceDraft:
    """Clamp *raw*, then validate it. Raises pydantic.ValidationError."""
    return EvidenceDraft.model_validate(clamp_draft(raw))


def _clamp(value: Any, key: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _clamp(v, k) for k, v in value.items()}
    if isinstance(value, list):
        if key in LIST_MAX:
            value = value[: LIST_MAX[key]]
        # Items keep the list's key, so next_checks_ja's texts are cut too.
        return [_clamp(item, key) for item in value]
    if isinstance(value, str) and isinstance(key, str) and key.endswith("_ja"):
        return value[: SUMMARY_MAX if key == "summary_ja" else TEXT_MAX]
    return value
