"""SWE エージェントの Issue コメント・PR 本文の安全な Markdown レンダラ。"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import ClassVar

from sre_common.markers import SWE_PR_BANNER, swe_marker

from swe_agent.prompts import SweDraft

MSG_SWE_STARTED = (
    "機能実装を開始しました（{task_id}、試行 {attempt}）。"
    "コード知識グラフと既存実装を確認し、サンドボックスでのテスト通過後にドラフトPRを作成します。"
)
MSG_SWE_OPENED = (
    "実装PRを作成しました: #{number}（{mode}）。"
    "担当者がコードとテスト結果を確認して agent-draft ラベルを外すまで、マージしないでください。"
)
MSG_SWE_FAILED = "実装PRを作成できませんでした（理由: {reason}）。再度実行する場合は /implement とコメントしてください。"
MSG_SWE_CANNOT = "自動実装を見送りました: {reason}"
SWE_MODE_DRAFT = "ドラフト"
SWE_MODE_LABELLED = "agent-draft ラベル付き"
NONE_JA = "なし"
REDACTED = "[REDACTED]"
TEST_TAIL_CHARS = 4000
ZWSP = "\u200b"

_SLOT = "\ue000"
_URL = re.compile(r"(?:https?://|ftp://|www\.)[^\s()\[\]<>`\\]*", re.IGNORECASE)
_MENTION = re.compile(r"@(?=[A-Za-z0-9_-])")
_ISSUE_NUMBER = re.compile(r"#(?=\d)")
_GH_NUMBER = re.compile(r"\bGH-(?=\d)", re.IGNORECASE)
_SLOT_BEFORE_LINK = re.compile(_SLOT + r"(?=[(\[:])")
_BACKTICKS = re.compile(r"`+")
_BLOCK_STARTS = frozenset("#>-+*=_~|")


@dataclass(frozen=True)
class TestRun:
    """サンドボックスで実行したパッケージ単位の pytest 結果。"""

    __test__: ClassVar[bool] = False

    project: str
    command: str
    exit_code: int
    tail: str


def sanitize_agent_text(text: str, secrets: Iterable[str]) -> str:
    """エージェント生成文字列からシークレット・外部リンク・メンション・HTML タグを無害化する。"""
    text = _redact(text, secrets, _SLOT)
    text = text.replace("<!--", "").replace("-->", "").replace("<", "&lt;")
    text = text.replace("\\", "\\\\").replace("`", "\\`").replace("$", "\\$")
    text = _URL.sub(lambda m: f"`{m.group()}`", text)
    text = text.replace("[", "\\[").replace("]", "\\]")
    text = _MENTION.sub("@" + ZWSP, text)
    text = _ISSUE_NUMBER.sub("#" + ZWSP, text)
    text = _GH_NUMBER.sub(lambda m: m.group() + ZWSP, text)
    text = _SLOT_BEFORE_LINK.sub(REDACTED + ZWSP, text)
    return text.replace(_SLOT, REDACTED)


def swe_comment_body(task_id: str, kind: str, text: str) -> str:
    """無限ループ防止マーカーを先頭に付けた Issue コメント本文を返す。"""
    return f"{swe_marker(task_id, kind)}\n{text}"


def render_swe_pr_body(
    *,
    task_id: str,
    issue_number: int,
    draft: SweDraft,
    tests: Sequence[TestRun],
    secrets: Iterable[str] = (),
) -> str:
    """SWE エージェントが作成する機能実装 PR の本文を組み立てる。"""
    sec = tuple(s for s in secrets if s)
    lines = [
        SWE_PR_BANNER,
        "",
        "## 概要",
        "",
        _one_line(sanitize_agent_text(draft.summary_ja, sec), "<br>"),
        "",
        "## 設計・実装方針",
        "",
        _one_line(sanitize_agent_text(draft.design_notes_ja, sec), "<br>"),
        "",
        "## 変更ファイル",
        "",
    ]
    lines += [f"- {_code(path, sec)}" for path in draft.files] or [NONE_JA]
    lines += ["", "## 追加パッケージ（pyproject.toml）", ""]
    lines += (
        [f"- {_code(dep, sec)}" for dep in draft.added_dependencies]
        if draft.added_dependencies
        else [NONE_JA]
    )
    lines += ["", "## サンドボックステスト結果", ""]
    for run in tests:
        result = "成功" if run.exit_code == 0 else f"失敗（終了コード {run.exit_code}）"
        lines += [
            f"- {_code(run.project, sec)}: {result}",
            f"  - コマンド: {_code(run.command, sec)}",
            "",
            *_fence(_redact(run.tail[-TEST_TAIL_CHARS:], sec, REDACTED)),
            "",
        ]
    if draft.tests_run:
        lines += ["エージェント実行テスト:", ""]
        lines += [f"- {_code(cmd, sec)}" for cmd in draft.tests_run]
        lines.append("")
    if not tests and not draft.tests_run:
        lines += [NONE_JA, ""]
    lines += [
        "## 影響範囲・確認事項",
        "",
        _one_line(sanitize_agent_text(draft.risk_ja, sec), "<br>"),
        "",
        f"Closes #{issue_number}",
        swe_marker(task_id, "pr"),
    ]
    return "\n".join(lines) + "\n"


def fenced_detail(text: str, secrets: Iterable[str]) -> str:
    clean = _redact(text, tuple(s for s in secrets if s), REDACTED)
    return "\n".join(_fence(clean))


def _redact(text: str, secrets: Iterable[str], replacement: str) -> str:
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, replacement)
    return text


def _one_line(text: str, joiner: str) -> str:
    parts = [part.strip() for part in text.splitlines() if part.strip()]
    joined = joiner.join(parts)
    if joined[:1] in _BLOCK_STARTS:
        return "\\" + joined
    return joined or "-"


def _code(value: object, secrets: Sequence[str]) -> str:
    text = " ".join(_redact(str(value), secrets, REDACTED).split())
    if not text:
        return "-"
    longest = max((len(run) for run in _BACKTICKS.findall(text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _fence(text: str) -> list[str]:
    longest = current = 0
    for ch in text:
        current = current + 1 if ch == "`" else 0
        longest = max(longest, current)
    bar = "`" * max(3, longest + 1)
    return [bar, text, bar]
