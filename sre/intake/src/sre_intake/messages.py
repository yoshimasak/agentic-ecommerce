"""The comments sre-intake posts on GitHub, in Japanese.

Every comment starts with the SRE Agent marker on its own line. Comments that contain
the marker never start a command, so the ``/investigate`` hints below cannot either.
The text is Markdown, so it goes out HTML-escaped: GitHub would otherwise drop a
placeholder such as ``<ID>`` as an unknown tag instead of showing it.
"""

import html

from sre_common.incidents import Rejection
from sre_common.markers import marker, swe_marker

SWE_IN_PROGRESS = "このIssueの実装タスクを現在実行中です（{task_id}）。完了後に再実行する場合は再度 /implement とコメントしてください。"
SWE_DISABLED = "SWEエージェントが現在設定されていません（SWE_AGENT_URL 未設定）。"

NO_INCIDENT = "このIssueに紐づくインシデントがありません。会話を調べるには /investigate conversationId=<ID> とコメントしてください。"
INVESTIGATION_NOT_DONE = "調査が完了してから /draft-fix を実行してください。"
INVESTIGATION_IN_PROGRESS = "調査を実行中です。"
FIX_EXISTS = "修正PRはすでにあります: #{pr_number}。修正PRはインシデントごとに1件で、クローズされたPRも作り直しません。"
FIX_IN_PROGRESS = "修正案を作成中です。"
MANUAL_JOINED = (
    "同じ会話を調査中です（{incident_id}）。結果は #{issue_number} に投稿します。"
)
NEW_SIGNAL = "このインシデントに新しいシグナル {signal}（{policy}）が加わりました。調査し直すには、このIssueに /investigate とコメントしてください。"

REJECTIONS = {
    "no_incident": NO_INCIDENT,
    "investigation_not_done": INVESTIGATION_NOT_DONE,
    "investigation_in_progress": INVESTIGATION_IN_PROGRESS,
    "fix_exists": FIX_EXISTS,
    "fix_in_progress": FIX_IN_PROGRESS,
}


def notice(incident_id: str | None, text: str) -> str:
    """A comment body: the notice marker, then ``text`` as GitHub should show it."""
    return (
        f"{marker(incident_id or 'none', 'notice')}\n{html.escape(text, quote=False)}"
    )


def rejection(rejected: Rejection) -> str:
    text = REJECTIONS[rejected.reason].format(pr_number=rejected.pr_number)
    return notice(rejected.incident_id, text)


def manual_joined(incident_id: str, issue_number: int) -> str:
    """The answer on the requester's issue; ``issue_number`` is the incident's thread."""
    text = MANUAL_JOINED.format(incident_id=incident_id, issue_number=issue_number)
    return notice(incident_id, text)


def new_signal(incident_id: str, *, signal: str, policy: str) -> str:
    return notice(incident_id, NEW_SIGNAL.format(signal=signal, policy=policy))


def swe_notice(task_id: str, text: str) -> str:
    """SWE エージェント用の識別マーカー付き通知コメント本文を生成する。"""
    return f"{swe_marker(task_id, 'notice')}\n{html.escape(text, quote=False)}"


def swe_in_progress(task_id: str) -> str:
    return swe_notice(task_id, SWE_IN_PROGRESS.format(task_id=task_id))


def swe_disabled(task_id: str) -> str:
    return swe_notice(task_id, SWE_DISABLED)
