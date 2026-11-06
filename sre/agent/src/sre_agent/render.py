"""The Japanese evidence package, issue placeholders, comments and the fix PR body.

Agent text can form no link: every agent string goes through
``sanitize_agent_text`` and becomes one Markdown line that cannot open a block, so
it adds no heading, list, quote or code fence either. Identifiers render as code
spans. The only links are verified references (``sre_agent.verify``) and URLs the
host knows: the incident's alerts, its issue and the knowledge graph's issues and
PRs.

Every agent-authored body starts with ``marker(incident_id, kind)``, except the PR
body, which starts with ``PR_BANNER`` and ends with the marker.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, ClassVar

from shop_knowledge.incidents import SimilarIncident
from sre_common.markers import PR_BANNER, marker

from sre_agent.evidence import CheckpointRef, FixDraft, parse_draft
from sre_agent.links import checkpoint_doc_id, checkpoint_resource_name
from sre_agent.verify import SHOP_DATABASE, RefCheck, VerifiedEvidence

H_SUMMARY = "## サマリ"
H_JUDGMENTS = "## 3つの判断"
H_HYPOTHESES = "## 原因仮説"
H_EVIDENCE = "## 根拠"
H_PATH = "## 実行経路"
H_NEXT_CHECKS = "## 追加確認事項"
H_SIMILAR = "## 類似事象"
H_RECOMMENDATION = "## 推奨対応"
SECTION_HEADINGS = (
    H_SUMMARY,
    H_JUDGMENTS,
    H_HYPOTHESES,
    H_EVIDENCE,
    H_PATH,
    H_NEXT_CHECKS,
    H_SIMILAR,
    H_RECOMMENDATION,
)
H_IMPACT = "### (1) 技術的エラーか顧客影響か"
H_TREND = "### (2) 単発か継続か"
H_REPRO = "### (3) 再現性"
JUDGMENT_HEADINGS = (H_IMPACT, H_TREND, H_REPRO)
H_ALERTS = "### アラート・SLO"
H_LOGS = "### Cloud Logging"
H_LANGFUSE = "### Langfuse"
H_CHECKPOINTS = "### Firestore チェックポイント"
H_CODE = "### コード"
H_CHANGES = "### 変更（PR・コミット・リビジョン）"
H_UNVERIFIED = "### 未確認の参照"
EVIDENCE_HEADINGS = (
    H_ALERTS,
    H_LOGS,
    H_LANGFUSE,
    H_CHECKPOINTS,
    H_CODE,
    H_CHANGES,
    H_UNVERIFIED,
)

RECOMMENDATION_JA = {
    "keep_watching": "経過観察",
    "switch_to_faq": "定型FAQへ切替",
    "hotfix": "ホットフィックス",
    "prompt_rollback": "プロンプトのロールバック",
}
IMPACT_JA = {
    "technical_only": "技術的エラーのみ（顧客影響なし）",
    "customer_impact": "顧客影響あり",
}
TREND_JA = {"one_off": "単発", "ongoing": "継続中"}
KIND_JA = {
    "deploy_regression": "デプロイによる回帰",
    "cloud_tasks_retry": "Cloud Tasks の再試行",
    "langgraph_state": "LangGraph の状態",
    "ai_asset": "AI アセット（プロンプト・モデル）",
    "configuration": "設定",
    "infrastructure": "インフラ",
    "unknown": "不明",
}
ROLE_JA = {"cause": "原因", "symptom": "症状", "context": "関連"}
REASON_JA = {
    "not_found": "見つかりません",
    "line_out_of_range": "行番号がファイルの範囲外です",
    "check_failed": "確認中にエラーが発生しました",
}
TRIGGER_JA = {"alert": "アラート", "manual": "手動調査", "drill": "ドリル"}

MSG_PLACEHOLDER = "調査中です。結果はこの本文に反映されます。"
MSG_STARTED = "調査を開始しました（{incident_id}）。結果はこのスレッドに投稿します。"
MSG_FAILED = "調査に失敗しました（理由: {reason}）。このIssueに /investigate とコメントすると再実行します。"
MSG_RERUN = "再調査の結果で本文を更新しました（試行 {attempt}）。"
MSG_RERUN_FAILED = (
    "再調査に失敗しました（試行 {attempt}、理由: {reason}）。本文は前回の調査結果のままです。"
)
MSG_FIX_STARTED = "修正案の作成を開始しました（{incident_id}）。"
MSG_FIX_OPENED = "修正PRを作成しました: #{number}（{mode}）。担当者が内容を確認して agent-draft ラベルを外すまで、マージしないでください。"
MSG_FIX_FAILED = "修正案を作成できませんでした（理由: {reason}）。"
MSG_NO_CHANGE = "コード修正は不要と判断しました: {reason}"
FIX_MODE_DRAFT = "ドラフト"
FIX_MODE_LABELLED = "agent-draft ラベル付き"
FOOTER_DISCLAIMER = "推奨対応は提案です。最終判断と本番変更は人が行います。"
LANGFUSE_NOTE_JA = "（Langfuse のリンクは、langfuse-vm への IAP トンネルで localhost:3000 を開いているときだけ表示できます）"
NONE_JA = "記録なし"
OMITTED_JA = "（ほか {count} 件は省略）"
TRUNCATED_JA = "（本文が上限を超えるため、ここから先は省略しました）"

MAX_BODY = 60000
TITLE_MAX = 120
# The cap drops items from these lists, longest list first, keeping at least
# CAP_MIN of each.
CAP_LISTS = ("logs", "traces", "execution_path", "code", "checkpoints")
CAP_MIN = 3
EXPLANATION_CUT = 500
TEST_TAIL_CHARS = 4000
REDACTED = "[REDACTED]"
JST = timezone(timedelta(hours=9), "JST")
ZWSP = "\u200b"

_SLOT = "\ue000"  # a private-use character holding a redacted secret's place
_URL = re.compile(r"(?:https?://|ftp://|www\.)[^\s()\[\]<>`\\]*", re.IGNORECASE)
_MENTION = re.compile(r"@(?=[A-Za-z0-9_-])")
_ISSUE_NUMBER = re.compile(r"#(?=\d)")
_GH_NUMBER = re.compile(r"\bGH-(?=\d)", re.IGNORECASE)
_SLOT_BEFORE_LINK = re.compile(_SLOT + r"(?=[(\[:])")
_BACKTICKS = re.compile(r"`+")
_SAFE_URL = re.compile(r"https://[^\s<>()\[\]`'\"\\]+")
# A line starting with one of these may open a block (heading, quote, list,
# thematic break, setext underline, fence or table).
_BLOCK_STARTS = frozenset("#>-+*=_~|")
_CAP_KINDS = {
    "logs": "log",
    "traces": "trace",
    "execution_path": "path_log",
    "code": "code",
    "checkpoints": "checkpoint",
}


@dataclass(frozen=True)
class RunMeta:
    model: str
    location: str
    duration_s: float
    tool_calls: int
    sandbox_calls: int
    attempt: int


@dataclass(frozen=True)
class RenderedIssue:
    title: str
    body: str


@dataclass(frozen=True)
class TestRun:
    """One sandboxed test run of a fix: the project, its command, the exit code
    and the end of its output."""

    __test__: ClassVar[bool] = False  # not a pytest class

    project: str
    command: str
    exit_code: int
    tail: str


def sanitize_agent_text(text: str, secrets: Iterable[str]) -> str:
    """*text* made safe to post: it forms no link, mention, issue reference, HTML
    or comment, and holds no secret. In order:

    1. each secret becomes a placeholder, so no later step can split it;
       ``[REDACTED]`` takes its place last, unescaped;
    2. ``<!--`` and ``-->`` are removed and every other ``<`` becomes ``&lt;``;
       then the text's own backslashes, backticks and dollar signs are escaped, so
       they can neither undo the escapes below, nor pair with the code spans of
       step 3, nor open math;
    3. bare URLs (``http://``, ``https://``, ``ftp://`` or ``www.``, in any case)
       become code spans: a URL runs to the next whitespace, ``(``, ``)``, ``[``,
       ``]``, ``<``, ``>``, backtick or backslash. GitHub never links inside code;
    4. ``[`` and ``]`` are escaped, so ``[text](url)`` cannot form a link;
    5. a zero-width space follows ``@`` before a name character, and ``#`` or
       ``GH-`` before a digit: no mention, and no ``#N``, ``owner/repo#N`` or
       ``GH-N`` autolink.

    A ``[REDACTED]`` right before ``(``, ``[`` or ``:`` gets a zero-width space
    too, so it is never link text or a link definition.
    """
    text = _redact(text, secrets, _SLOT)
    text = text.replace("<!--", "").replace("-->", "").replace("<", "&lt;")
    text = text.replace("\\", "\\\\").replace("`", "\\`").replace("$", "\\$")
    text = _URL.sub(lambda m: f"`{m.group()}`", text)
    text = text.replace("[", "\\[").replace("]", "\\]")
    text = _break_references(text)
    text = _SLOT_BEFORE_LINK.sub(REDACTED + ZWSP, text)
    return text.replace(_SLOT, REDACTED)


def comment_body(incident_id: str, kind: str, text: str) -> str:
    """A comment that starts with the marker, so it can never start a command."""
    return marker(incident_id, kind) + "\n" + text


def format_jst(dt: datetime) -> str:
    """*dt* as ``2026-11-02 18:30:12 JST``; a time without a zone is UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(JST).strftime("%Y-%m-%d %H:%M:%S JST")


def render_package(
    incident: Mapping[str, Any],
    verified: VerifiedEvidence,
    similar: Sequence[SimilarIncident],
    meta: RunMeta,
    *,
    repo: str,
    project: str,
    secrets: Iterable[str],
) -> RenderedIssue:
    """The evidence package as the issue title and body.

    Links come from *verified*'s checks, which already carry *repo*; *project*
    names the SLOs and checkpoint documents printed as text.

    The body stays within MAX_BODY characters. While it is longer, the last item
    of the longest of CAP_LISTS (never below CAP_MIN items) is dropped and counted
    in its subsection; then every ``explanation_ja`` is cut to EXPLANATION_CUT
    characters; as a last resort the body is cut, keeping the footer.
    """
    package = _Package(incident, verified, similar, meta, project, secrets)
    body = package.body()
    while len(body) > MAX_BODY:
        candidates = [n for n in CAP_LISTS if package.shown[n] > CAP_MIN]
        if not candidates:
            break
        # max() keeps the first of equals, so ties go in CAP_LISTS order.
        package.shown[max(candidates, key=lambda n: package.shown[n])] -= 1
        body = package.body()
    if len(body) > MAX_BODY:
        package.explanation_max = EXPLANATION_CUT
        body = package.body()
    if len(body) > MAX_BODY:
        footer = "\n".join(package.footer())
        room = MAX_BODY - len(footer) - len(TRUNCATED_JA) - 4
        body = f"{body[:room]}\n\n{TRUNCATED_JA}\n\n{footer}"
    return RenderedIssue(package.title(), body)


def render_placeholder(
    incident: Mapping[str, Any], alerts: Sequence[Mapping[str, Any]]
) -> RenderedIssue:
    """The issue as it reads while the investigation runs."""
    return _status_issue(incident, alerts, "調査中", MSG_PLACEHOLDER)


def render_failure(
    incident: Mapping[str, Any], alerts: Sequence[Mapping[str, Any]], reason: str
) -> RenderedIssue:
    """The issue after a failed investigation."""
    return _status_issue(incident, alerts, "調査失敗", MSG_FAILED.format(reason=reason))


def render_pr_body(
    incident: Mapping[str, Any],
    evidence: Mapping[str, Any],
    fix: FixDraft,
    tests: Sequence[TestRun],
    *,
    repo: str,
    secrets: Iterable[str] = (),
) -> str:
    """The fix PR's body. *evidence* is the incident's evidence draft as stored
    (``incident["evidence"]["draft"]``); it holds no verification state, so its
    references render as text. *repo* is accepted for symmetry with the package;
    the body needs no repository link."""
    md = _Markdown(secrets)
    draft = parse_draft(evidence)
    lines = [PR_BANNER, "", "## 概要", "", md.text(fix.summary_ja), "", "## 原因", ""]
    if draft.hypotheses:
        top = draft.hypotheses[0]
        lines += [
            f"**{md.line(top.title_ja)}**（確度 {_percent(top.confidence)}）",
            "",
            md.text(top.explanation_ja),
            "",
        ]
        lines += [
            f"- {md.code(f'{ref.path}:{ref.line}')}"
            + (f" {md.code(ref.qualname)}" if ref.qualname else "")
            for ref in draft.evidence.code
            if ref.role == "cause"
        ]
    else:
        lines.append(NONE_JA)
    lines += ["", "## 変更内容", ""]
    lines += [f"- {md.code(path)}" for path in fix.files] or [NONE_JA]
    lines += ["", "## テスト", ""]
    for run in tests:
        result = "成功" if run.exit_code == 0 else f"失敗（終了コード {run.exit_code}）"
        lines += [
            f"- {md.code(run.project)}: {result}",
            f"  - コマンド: {md.code(run.command)}",
            "",
            *_fence(md.redact(run.tail[-TEST_TAIL_CHARS:])),
            "",
        ]
    if fix.tests_run:
        lines += ["エージェントが実行したテスト:", ""]
        lines += [f"- {md.code(command)}" for command in fix.tests_run]
        lines.append("")
    if not tests and not fix.tests_run:
        lines += [NONE_JA, ""]
    lines += ["## リスク", "", md.text(fix.risk_ja), ""]
    if incident.get("issue_number") is not None:
        lines.append(f"関連: #{incident['issue_number']}")
    lines.append(marker(incident["incident_id"], "pr"))
    return "\n".join(lines) + "\n"


class _Markdown:
    """Markdown pieces that keep text from the agent or other sources inert."""

    def __init__(self, secrets: Iterable[str]) -> None:
        self.secrets = tuple(s for s in secrets if s)

    def text(self, value: str) -> str:
        """Agent text as one line; its line breaks become ``<br>``."""
        return _one_line(sanitize_agent_text(value, self.secrets), "<br>")

    def line(self, value: str) -> str:
        """Agent text as one line; its line breaks become spaces."""
        return _one_line(sanitize_agent_text(value, self.secrets), " ")

    def code(self, value: object) -> str:
        """*value* as a code span on one line, inside which nothing takes effect;
        ``-`` when empty."""
        text = " ".join(self.redact(str(value)).split())
        if not text:
            return "-"
        longest = max((len(run) for run in _BACKTICKS.findall(text)), default=0)
        fence = "`" * (longest + 1)
        pad = " " if text.startswith("`") or text.endswith("`") else ""
        return f"{fence}{pad}{text}{pad}{fence}"

    def redact(self, value: str) -> str:
        return _redact(value, self.secrets, REDACTED)


class _Package:
    """One render of the evidence package. ``shown`` and ``explanation_max`` are
    the cap's knobs."""

    def __init__(
        self,
        incident: Mapping[str, Any],
        verified: VerifiedEvidence,
        similar: Sequence[SimilarIncident],
        meta: RunMeta,
        project: str,
        secrets: Iterable[str],
    ) -> None:
        self.incident = incident
        self.verified = verified
        self.draft = verified.draft
        self.checks = verified.checks
        self.similar = similar
        self.meta = meta
        self.project = project
        self.md = _Markdown(secrets)
        self.incident_id = incident["incident_id"]
        ev = self.draft.evidence
        self.shown = {
            "logs": len(ev.logs),
            "traces": len(ev.traces),
            "execution_path": len(self.draft.execution_path),
            "code": len(ev.code),
            "checkpoints": len(ev.checkpoints),
        }
        self.explanation_max: int | None = None

    def title(self) -> str:
        text = self.md.redact(self.draft.summary_ja)
        # GitHub titles show Markdown escapes literally and form no links, so the
        # title only loses mentions and issue references.
        title = f"[SRE] {' '.join(_break_references(text).split())}"
        return title if len(title) <= TITLE_MAX else title[: TITLE_MAX - 1] + "…"

    def body(self) -> str:
        lines = [marker(self.incident_id, "package"), ""]
        for heading, section in (
            (H_SUMMARY, self._summary),
            (H_JUDGMENTS, self._judgments),
            (H_HYPOTHESES, self._hypotheses),
            (H_EVIDENCE, self._evidence),
            (H_PATH, self._path),
            (H_NEXT_CHECKS, self._next_checks),
            (H_SIMILAR, self._similar),
            (H_RECOMMENDATION, self._recommendation),
        ):
            lines += [heading, "", *section(), ""]
        return "\n".join(lines + self.footer())

    def footer(self) -> list[str]:
        meta = self.meta
        return [
            "---",
            "",
            (
                f"モデル: {meta.model}（{meta.location}）"
                f"・調査時間 {round(meta.duration_s)} 秒"
                f"・ツール呼び出し {meta.tool_calls} 回"
                f"（うちサンドボックス {meta.sandbox_calls} 回）"
                f"・試行 {meta.attempt}"
            ),
            "",
            FOOTER_DISCLAIMER,
        ]

    def _summary(self) -> list[str]:
        md, incident, draft = self.md, self.incident, self.draft
        trigger = incident.get("trigger")
        lines = [
            md.text(draft.summary_ja),
            "",
            f"- 発生時刻: {format_jst(draft.since)}",
            (
                f"- インシデント: {md.code(self.incident_id)}"
                f"（{TRIGGER_JA.get(trigger, str(trigger))}"
                f"、受付 {format_jst(incident['opened_at'])}）"
            ),
        ]
        if incident.get("signals"):
            lines.append("- シグナル: " + ", ".join(map(md.code, incident["signals"])))
        primary = incident.get("primary") or {}
        if primary.get("service"):
            serving = f"- 主なサービス: {md.code(primary['service'])}"
            if primary.get("revision"):
                serving += f"（リビジョン {md.code(primary['revision'])}）"
            lines.append(serving)
        if incident.get("conversation_id"):
            lines.append(f"- 会話: {md.code(incident['conversation_id'])}")
        if draft.example_request_id:
            lines.append(f"- 代表的なリクエスト: {md.code(draft.example_request_id)}")
        if self.verified.unverified_count:
            lines.append(
                f"- 未確認の参照: {self.verified.unverified_count} 件"
                f"（根拠の「{H_UNVERIFIED.removeprefix('### ')}」に一覧があります）"
            )
        return lines

    def _judgments(self) -> list[str]:
        md, judgments = self.md, self.draft.judgments
        impact, trend, repro = judgments.impact, judgments.trend, judgments.repro
        now = (
            "現在も発生しています" if trend.still_happening else "現在は収まっています"
        )
        replay = (
            "チェックポイントからリプレイしました"
            if repro.replayed
            else "リプレイはしていません"
        )
        checkpoint = (
            self._checkpoint_ref(("repro_checkpoint", 0), repro.checkpoint)
            if repro.checkpoint is not None
            else "なし"
        )
        return [
            H_IMPACT,
            "",
            f"**{IMPACT_JA[impact.kind]}**",
            "",
            f"- 影響を受けた会話: {_count(impact.affected_conversations)}",
            f"- 再試行で吸収: {_count(impact.retries_absorbed)}",
            f"- 定型FAQへのフォールバック: {_count(impact.faq_fallbacks)}",
            f"- 重複返信: {_count(impact.duplicate_replies)}",
            "",
            md.text(self._explanation(impact.explanation_ja)),
            "",
            H_TREND,
            "",
            f"**{TREND_JA[trend.kind]}**（初回 {format_jst(trend.first_seen)}、{now}）",
            "",
            md.text(self._explanation(trend.explanation_ja)),
            "",
            H_REPRO,
            "",
            f"**{replay}**",
            "",
            f"- チェックポイント: {checkpoint}",
            f"- 結果: {md.text(repro.result_ja)}",
            f"- 再現の手間: {md.text(repro.effort_ja)}",
        ]

    def _hypotheses(self) -> list[str]:
        md = self.md
        lines: list[str] = []
        for i, h in enumerate(self.draft.hypotheses):
            facts = [f"- 種別: {KIND_JA[h.kind]}（`{h.kind}`）"]
            if h.caused_by_pr is not None:
                facts.append(
                    f"- 原因PR: {self._pull_ref(('hypothesis_pr', i), h.caused_by_pr)}"
                )
            if h.caused_by_commit:
                ref = self._commit_ref(("hypothesis_commit", i), h.caused_by_commit)
                facts.append(f"- 原因コミット: {ref}")
            if h.lg_node:
                facts.append(f"- LangGraph ノード: {md.code(h.lg_node)}")
            if h.error_signature:
                facts.append(f"- エラー: {md.code(h.error_signature)}")
            lines += [
                f"### 仮説{i + 1}: {md.line(h.title_ja)}（確度 {_percent(h.confidence)}）",
                "",
                *facts,
                "",
                md.text(self._explanation(h.explanation_ja)),
                "",
            ]
        return lines[:-1] or [NONE_JA]

    def _evidence(self) -> list[str]:
        md, ev, project = self.md, self.draft.evidence, self.project
        alerts = []
        for i, a in enumerate(ev.alerts):
            if self._verified(("alert", i)):
                ref = self._link(("alert", i), md.code(a.alert_key))
                alerts.append(f"- アラート {ref} — {md.text(a.summary_ja)}")
        for i, s in enumerate(ev.slos):
            if self._verified(("slo", i)):
                name = f"projects/{project}/services/{s.service}/serviceLevelObjectives/{s.slo_id}"
                alerts.append(f"- SLO {md.code(name)} — {md.text(s.summary_ja)}")

        logs = [
            f"- {self._link(('log', i), md.code(entry.insert_id))}"
            f" {format_jst(entry.timestamp)} — {md.text(entry.summary_ja)}"
            for i, entry in enumerate(ev.logs[: self.shown["logs"]])
            if self._verified(("log", i))
        ]
        traces = [
            f"- {self._link(('trace', i), md.code(t.trace_id))}"
            + (f"（{md.code(t.observation_name)}）" if t.observation_name else "")
            + f" — {md.text(t.summary_ja)}"
            for i, t in enumerate(ev.traces[: self.shown["traces"]])
            if self._verified(("trace", i))
        ]
        checkpoints = []
        for i, c in enumerate(ev.checkpoints[: self.shown["checkpoints"]]):
            if self._verified(("checkpoint", i)):
                doc_id = checkpoint_doc_id(c.checkpoint_ns, c.checkpoint_id)
                name = checkpoint_resource_name(
                    project, SHOP_DATABASE, c.thread_id, doc_id
                )
                node = f"（ノード {md.code(c.node)}）" if c.node else ""
                checkpoints += [
                    f"- {self._checkpoint_ref(('checkpoint', i), c)}{node} — {md.text(c.summary_ja)}",
                    f"  - リソース名: {md.code(name)}",
                ]
        checkpoints += self._state_diff()
        code = []
        for i, ref in enumerate(ev.code[: self.shown["code"]]):
            if self._verified(("code", i)):
                qualname = f" {md.code(ref.qualname)}" if ref.qualname else ""
                code.append(
                    f"- {self._link(('code', i), md.code(f'{ref.path}:{ref.line}'))}{qualname}"
                    f"（{ROLE_JA[ref.role]}） — {md.text(ref.summary_ja)}"
                )
                if ref.graph_path:
                    code.append(f"  - グラフ上の経路: {md.code(ref.graph_path)}")
        changes = []
        for i, p in enumerate(ev.prs):
            if self._verified(("pr", i)):
                changes.append(
                    f"- PR {self._pull_ref(('pr', i), p.number)} — {md.text(p.summary_ja)}"
                )
        for i, c in enumerate(ev.commits):
            if self._verified(("commit", i)):
                changes.append(
                    f"- コミット {self._commit_ref(('commit', i), c.sha)} — {md.text(c.summary_ja)}"
                )
        for i, r in enumerate(ev.revisions):
            if self._verified(("revision", i)):
                ref = self._link(("revision", i), md.code(r.revision))
                changes.append(
                    f"- リビジョン {ref}（{md.code(r.service)}） — {md.text(r.summary_ja)}"
                )

        return [
            H_ALERTS,
            "",
            *(alerts or [NONE_JA]),
            "",
            H_LOGS,
            "",
            *self._listed(logs, "logs"),
            "",
            H_LANGFUSE,
            "",
            LANGFUSE_NOTE_JA,
            "",
            *self._listed(traces, "traces"),
            "",
            H_CHECKPOINTS,
            "",
            *self._listed(checkpoints, "checkpoints"),
            "",
            H_CODE,
            "",
            *self._listed(code, "code"),
            "",
            H_CHANGES,
            "",
            *(changes or [NONE_JA]),
            "",
            H_UNVERIFIED,
            "",
            *self._unverified(),
        ]

    def _state_diff(self) -> list[str]:
        refs = self.draft.evidence.state_diff
        if refs is None:
            return []
        good = self._checkpoint_ref(("state_diff", 0), refs.last_good)
        bad = self._checkpoint_ref(("state_diff", 1), refs.first_bad)
        lines = [f"- 状態の差分（直前の正常 {good} → 最初の異常 {bad}）:"]
        diff = self.verified.state_diff
        if diff is None:
            return [*lines, "  - チェックポイントを確認できないため、差分はありません"]
        if not diff:
            return [*lines, "  - 値の違いはありません"]
        # Values are described, never quoted: conversation state holds customer text.
        return lines + [
            f"  - {self.md.code(d['key'])}: {_shape(d['before'])} → {_shape(d['after'])}"
            for d in diff
        ]

    def _path(self) -> list[str]:
        md, hops = self.md, self.draft.execution_path
        rows = [
            "| 時刻 | サービス | 内容 | 試行 | 結果 |",
            "|---|---|---|---|---|",
        ]
        for i, hop in enumerate(hops[: self.shown["execution_path"]]):
            when = format_jst(hop.timestamp)
            if self._verified(("path_log", i)):
                when = self._link(("path_log", i), when)
            cells = (
                when,
                md.code(hop.service),
                md.text(hop.hop_ja),
                "-" if hop.attempt is None else str(hop.attempt),
                md.code(hop.status),
            )
            rows.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
        return self._listed(rows if len(rows) > 2 else [], "execution_path")

    def _next_checks(self) -> list[str]:
        items = [f"- {self.md.text(c)}" for c in self.draft.next_checks_ja if c.strip()]
        return items or [NONE_JA]

    def _similar(self) -> list[str]:
        md, lines = self.md, []
        for s in self.similar:
            title = md.line(s.title) or md.code(s.incident_key)
            url = _safe_url(s.issue_url)
            fix = _safe_url(s.fix_pr_url) or "なし"
            head = f"[{title}]({url})" if url else title
            lines.append(f"- {head} — 原因: {md.text(s.root_cause)} — 修正PR: {fix}")
        return lines or [NONE_JA]

    def _recommendation(self) -> list[str]:
        draft = self.draft
        return [
            f"**{RECOMMENDATION_JA[draft.recommendation]}**",
            "",
            self.md.text(draft.recommendation_note_ja),
        ]

    def _unverified(self) -> list[str]:
        lines = []
        for (kind, index), check in self.checks.items():
            if check.verified or self._omitted(kind, index):
                continue
            what, summary = self._describe(kind, index)
            line = f"- {what}（理由: {REASON_JA[check.reason]}）"
            lines.append(f"{line} — {self.md.text(summary)}" if summary else line)
        return lines or ["なし"]

    def _describe(self, kind: str, index: int) -> tuple[str, str]:
        """What a check was about, as text, and the agent's summary of it."""
        md, draft = self.md, self.draft
        ev = draft.evidence
        if kind == "alert":
            ref = ev.alerts[index]
            return f"アラート {md.code(ref.alert_key)}", ref.summary_ja
        if kind == "slo":
            ref = ev.slos[index]
            return f"SLO {md.code(ref.service)} / {md.code(ref.slo_id)}", ref.summary_ja
        if kind in ("log", "path_log"):
            ref = ev.logs[index] if kind == "log" else draft.execution_path[index].log
            where = "ログ" if kind == "log" else f"実行経路 {index + 1} 行目のログ"
            return (
                f"{where} {md.code(ref.insert_id)}（{format_jst(ref.timestamp)}）",
                ref.summary_ja,
            )
        if kind == "trace":
            ref = ev.traces[index]
            return f"トレース {md.code(ref.trace_id)}", ref.summary_ja
        if kind in ("checkpoint", "state_diff", "repro_checkpoint"):
            if kind == "checkpoint":
                where, ref = "チェックポイント", ev.checkpoints[index]
            elif kind == "state_diff":
                where = (
                    "状態差分の"
                    + ("直前の正常" if index == 0 else "最初の異常")
                    + "チェックポイント"
                )
                ref = (ev.state_diff.last_good, ev.state_diff.first_bad)[index]
            else:
                where, ref = (
                    "再現に使ったチェックポイント",
                    draft.judgments.repro.checkpoint,
                )
            return f"{where} {self._checkpoint_label(ref)}", ref.summary_ja
        if kind == "code":
            ref = ev.code[index]
            return (
                f"コード {md.code(f'{ref.path}:{ref.line}')}（コミット {md.code(ref.sha[:12])}）",
                ref.summary_ja,
            )
        if kind == "pr":
            ref = ev.prs[index]
            return f"PR {md.code(f'#{ref.number}')}", ref.summary_ja
        if kind == "commit":
            ref = ev.commits[index]
            return f"コミット {md.code(ref.sha)}", ref.summary_ja
        if kind == "revision":
            ref = ev.revisions[index]
            return (
                f"リビジョン {md.code(ref.revision)}（{md.code(ref.service)}）",
                ref.summary_ja,
            )
        hypothesis = draft.hypotheses[index]
        if kind == "hypothesis_pr":
            return (
                f"仮説{index + 1} の原因PR {md.code(f'#{hypothesis.caused_by_pr}')}",
                "",
            )
        return (
            f"仮説{index + 1} の原因コミット {md.code(hypothesis.caused_by_commit)}",
            "",
        )

    def _listed(self, items: list[str], name: str) -> list[str]:
        """*items*, or 記録なし, plus the cap's note on how many were left out."""
        lines = list(items) or [NONE_JA]
        omitted = self._full_length(name) - self.shown[name]
        return [*lines, "", OMITTED_JA.format(count=omitted)] if omitted else lines

    def _full_length(self, name: str) -> int:
        if name == "execution_path":
            return len(self.draft.execution_path)
        return len(getattr(self.draft.evidence, name))

    def _omitted(self, kind: str, index: int) -> bool:
        return any(
            kind == cap_kind and index >= self.shown[name]
            for name, cap_kind in _CAP_KINDS.items()
        )

    def _explanation(self, text: str) -> str:
        limit = self.explanation_max
        if limit is None or len(text) <= limit:
            return text
        return text[: limit - 1] + "…"

    def _verified(self, key: tuple[str, int]) -> bool:
        check = self.checks.get(key)
        return check is not None and check.verified

    def _link(self, key: tuple[str, int], label: str) -> str:
        """*label* linked to the check's URL when it is verified and has one."""
        check: RefCheck | None = self.checks.get(key)
        return (
            f"[{label}]({check.url})"
            if check and check.verified and check.url
            else label
        )

    def _checkpoint_label(self, ref: CheckpointRef) -> str:
        doc_id = checkpoint_doc_id(ref.checkpoint_ns, ref.checkpoint_id)
        return self.md.code(f"{ref.thread_id} / {doc_id}")

    def _checkpoint_ref(self, key: tuple[str, int], ref: CheckpointRef) -> str:
        label = self._link(key, self._checkpoint_label(ref))
        return label if self._verified(key) else f"{label}（未確認）"

    def _pull_ref(self, key: tuple[str, int], number: int) -> str:
        if not self._verified(key):
            return f"{self.md.code(f'#{number}')}（未確認）"
        ref = self._link(key, f"#{number}")
        pull = self.verified.pulls.get(number)
        if pull is None:
            return ref
        merged = (
            f"マージ {format_jst(pull.merged_at)}" if pull.merged_at else "未マージ"
        )
        return f"{ref} {self.md.line(pull.title)}（{merged}）"

    def _commit_ref(self, key: tuple[str, int], sha: str) -> str:
        if not self._verified(key):
            return f"{self.md.code(sha)}（未確認）"
        return self._link(key, self.md.code(sha[:12]))


def _status_issue(
    incident: Mapping[str, Any],
    alerts: Sequence[Mapping[str, Any]],
    state: str,
    message: str,
) -> RenderedIssue:
    incident_id = incident["incident_id"]
    signals = ", ".join(incident.get("signals") or []) or "-"
    body = [marker(incident_id, "package"), "", message, "", *_alert_table(alerts)]
    return RenderedIssue(f"[SRE] {state}: {signals} ({incident_id})", "\n".join(body))


def _alert_table(alerts: Sequence[Mapping[str, Any]]) -> list[str]:
    if not alerts:
        return ["アラート: なし"]
    md = _Markdown(())
    rows = [
        "| 開始 | シグナル | ポリシー | サービス | 状態 | リンク |",
        "|---|---|---|---|---|---|",
    ]
    for alert in sorted(alerts, key=lambda a: a["started_at"]):
        url = _safe_url(alert.get("url"))
        cells = (
            format_jst(alert["started_at"]),
            md.code(alert.get("signal", "")),
            md.code(alert.get("policy", "")),
            md.code((alert.get("resource_labels") or {}).get("service_name", "")),
            "解消" if alert.get("state") == "closed" else "発生中",
            f"[Monitoring]({url})" if url else "-",
        )
        rows.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    return rows


def _redact(text: str, secrets: Iterable[str], replacement: str) -> str:
    # Longest first, so a secret that contains another is replaced whole.
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, replacement)
    return text


def _break_references(text: str) -> str:
    text = _MENTION.sub("@" + ZWSP, text)
    text = _ISSUE_NUMBER.sub("#" + ZWSP, text)
    return _GH_NUMBER.sub(lambda m: m.group() + ZWSP, text)


def _one_line(text: str, joiner: str) -> str:
    text = joiner.join(part.strip() for part in text.splitlines() if part.strip())
    if text[:1] in _BLOCK_STARTS or text[:1].isdigit():
        return ZWSP + text  # the line cannot open a block
    return text


def _fence(text: str) -> list[str]:
    """*text* as a fenced code block its own backticks cannot close."""
    longest = max((len(run) for run in _BACKTICKS.findall(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [fence, *text.splitlines(), fence]


def _safe_url(url: str | None) -> str | None:
    return url if url and _SAFE_URL.fullmatch(url) else None


def _count(value: int | None) -> str:
    return "不明" if value is None else f"{value} 件"


def _percent(confidence: float) -> str:
    return f"{round(confidence * 100)}%"


def _shape(text: str | None) -> str:
    """A ``values_json`` preview described without its content."""
    if text is None:
        return "なし"
    try:
        value = json.loads(text)
    except ValueError:
        return f"プレビュー（{len(text)} 文字）"
    if value is None or isinstance(value, bool | int | float):
        return json.dumps(value)
    if isinstance(value, str):
        return f"文字列（{len(value)} 文字）"
    if isinstance(value, list):
        return f"配列（{len(value)} 件）"
    if isinstance(value, dict):
        return f"オブジェクト（{len(value)} キー）"
    return "値"
