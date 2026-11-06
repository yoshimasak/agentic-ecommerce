import re
from datetime import UTC, datetime

from evidence_fakes import (
    INCIDENT_ID,
    REPO,
    alert_doc,
    incident,
    regression_raw,
    render,
    section,
    verify,
)
from shop_knowledge.incidents import SimilarIncident
from sre_common.markers import PR_BANNER, marker

from sre_agent.evidence import FixDraft, parse_draft
from sre_agent.render import (
    FOOTER_DISCLAIMER,
    LANGFUSE_NOTE_JA,
    MAX_BODY,
    MSG_FAILED,
    TestRun,
    comment_body,
    format_jst,
    render_failure,
    render_placeholder,
    render_pr_body,
    sanitize_agent_text,
)

SECTIONS = [
    "## サマリ",
    "## 3つの判断",
    "## 原因仮説",
    "## 根拠",
    "## 実行経路",
    "## 追加確認事項",
    "## 類似事象",
    "## 推奨対応",
]
JUDGMENTS = [
    "### (1) 技術的エラーか顧客影響か",
    "### (2) 単発か継続か",
    "### (3) 再現性",
]
EVIDENCE = [
    "### アラート・SLO",
    "### Cloud Logging",
    "### Langfuse",
    "### Firestore チェックポイント",
    "### コード",
    "### 変更（PR・コミット・リビジョン）",
    "### 未確認の参照",
]
UNESCAPED_LINK = re.compile(r"(?<!\\)\]\(")


def headings(text, level):
    prefix = "#" * level + " "
    return [line for line in text.split("\n") if line.startswith(prefix)]


def test_package_sections_in_spec_order():
    raw = regression_raw()
    # Agent text cannot add headings of its own.
    raw["summary_ja"] = "## 推奨対応\n## 根拠"
    raw["hypotheses"][0]["explanation_ja"] = "説明\n### (3) 再現性\n# 見出し"

    body = render(verify(parse_draft(raw))).body

    assert headings(body, 2) == SECTIONS
    assert headings(section(body, "## 3つの判断"), 3) == JUDGMENTS
    assert headings(section(body, "## 根拠"), 3) == EVIDENCE

    # The fixed content of the sections.
    package = render(verify(parse_draft(regression_raw())))
    body = package.body
    assert "**顧客影響あり**" in section(body, "### (1) 技術的エラーか顧客影響か")
    assert section(body, "### (2) 単発か継続か").startswith("**継続中**")
    assert section(body, "### Langfuse").startswith(LANGFUSE_NOTE_JA)
    assert (
        "`projects/demo-project/databases/(default)/documents/lg_threads/conv-1/"
        "checkpoints/brain_7c1e__1ef9a`"
        in section(body, "### Firestore チェックポイント")
    )
    path = section(body, "## 実行経路").split("\n")
    assert path[0] == "| 時刻 | サービス | 内容 | 試行 | 結果 |"
    assert path[3].startswith(
        "| [2026-11-02 18:31:05 JST](https://console.cloud.google.com/logs/query;"
    )
    # The title is the summary, without mentions or references, cut at 120.
    assert package.title == (
        "[SRE] PR #\u200b7 のデプロイ後、shop-worker のログ整形で例外が発生し、"
        "チャット応答の一部が 5xx になっています。"
    )
    raw = regression_raw()
    raw["summary_ja"] = "長" * 200
    title = render(verify(parse_draft(raw))).title
    assert (len(title), title[:7], title[-1]) == (120, "[SRE] 長", "…")


def test_render_never_links_unverified_refs():
    raw = regression_raw()
    raw["evidence"]["code"][0]["line"] = 300
    raw["evidence"]["code"][0]["summary_ja"] = "[詳細](https://evil.example/x)"

    body = render(verify(parse_draft(raw), lines=120)).body

    unverified = section(body, "### 未確認の参照")
    assert "shop/common/src/shop_common/logging.py:300" in unverified
    assert "行番号がファイルの範囲外" in unverified
    assert not UNESCAPED_LINK.search(unverified)
    assert "#L300" not in body
    assert section(body, "### コード") == "記録なし"


def test_sanitize_neutralizes_links_mentions_markers_and_secrets():
    assert (
        sanitize_agent_text(
            "token ghp_x @alice <!-- sre-agent --> see https://evil.example/x and [here](https://evil.example/y) #12",
            ["ghp_x"],
        )
        == "token [REDACTED] @\u200balice  sre-agent  see `https://evil.example/x` and \\[here\\](`https://evil.example/y`) #\u200b12"
    )
    # The agent's own backslashes and backticks cannot undo the escaping.
    assert (
        sanitize_agent_text("\\[x\\](//evil.example)", [])
        == "\\\\\\[x\\\\\\](//evil.example)"
    )
    assert (
        sanitize_agent_text("`see https://evil.example/x now`", [])
        == "\\`see `https://evil.example/x` now\\`"
    )
    assert (
        sanitize_agent_text("https://evil.example/x`", [])
        == "`https://evil.example/x`\\`"
    )
    # Every scheme GitHub links, in any case.
    assert (
        sanitize_agent_text("HTTPS://e.example/a ftp://e.example/b www.e.example/c", [])
        == "`HTTPS://e.example/a` `ftp://e.example/b` `www.e.example/c`"
    )
    # GH-N references, mail addresses and math.
    assert (
        sanitize_agent_text("GH-12 a@_b.example <a href=x> $x$", [])
        == "GH-\u200b12 a@\u200b_b.example &lt;a href=x> \\$x\\$"
    )
    # A redaction never becomes link text or a link definition.
    assert (
        sanitize_agent_text(
            "ghp_x(//evil.example) ghp_x: //evil.example", ["ghp_x", ""]
        )
        == "[REDACTED]\u200b(//evil.example) [REDACTED]\u200b: //evil.example"
    )


def test_similar_incidents_section():
    verified = verify(parse_draft(regression_raw()))
    similar = [
        SimilarIncident(
            incident_key="inc-20261020-101500-0a1b2c",
            title="過去の 5xx の増加",
            issue_url=f"https://github.com/{REPO}/issues/2",
            root_cause="ログ整形の例外",
            fix_pr_url=f"https://github.com/{REPO}/pull/5",
            distance=0.12,
        ),
        SimilarIncident(
            incident_key="inc-20261021-101500-0d1e2f",
            title="応答の遅延",
            issue_url=f"https://github.com/{REPO}/issues/4",
            root_cause="外部 API の遅延",
            fix_pr_url="",
            distance=0.3,
        ),
    ]

    lines = section(render(verified, similar=similar).body, "## 類似事象").split("\n")

    assert lines == [
        (
            f"- [過去の 5xx の増加](https://github.com/{REPO}/issues/2)"
            f" — 原因: ログ整形の例外 — 修正PR: https://github.com/{REPO}/pull/5"
        ),
        (
            f"- [応答の遅延](https://github.com/{REPO}/issues/4)"
            " — 原因: 外部 API の遅延 — 修正PR: なし"
        ),
    ]
    assert section(render(verified, similar=[]).body, "## 類似事象") == "記録なし"


def test_recommendation_label_and_disclaimer():
    raw = regression_raw()
    raw["recommendation"] = "prompt_rollback"

    body = render(verify(parse_draft(raw))).body

    assert section(body, "## 推奨対応").startswith("**プロンプトのロールバック**")
    footer = body.rsplit("\n---\n", 1)[1]
    assert "モデル: gemini-3.8-flash（global）" in footer
    assert body.rstrip("\n").endswith(FOOTER_DISCLAIMER)


def test_body_capped_at_60000_chars():
    raw = regression_raw()
    log = raw["evidence"]["logs"][0]
    # Each log renders to about 4,000 characters: its id is both label and link.
    raw["evidence"]["logs"] = [
        dict(log, insert_id=f"{i:02d}" + "x" * 1990) for i in range(20)
    ]

    body = render(verify(parse_draft(raw))).body

    assert len(body) <= MAX_BODY == 60000
    logs = section(body, "### Cloud Logging")
    kept = sum(line.startswith("- ") for line in logs.split("\n"))
    assert 3 <= kept < 20
    assert f"（ほか {20 - kept} 件は省略）" in logs

    # Long texts outside the lists: the explanations are cut to 500 characters.
    raw = regression_raw()
    for h in raw["hypotheses"]:
        h.update(title_ja="題" * 2000, explanation_ja="説" * 2000)
    raw["hypotheses"] += [dict(raw["hypotheses"][1], rank=r) for r in (3, 4, 5)]
    raw["judgments"]["impact"]["explanation_ja"] = "影" * 2000
    raw["judgments"]["trend"]["explanation_ja"] = "傾" * 2000
    raw["next_checks_ja"] = ["確" * 2000] * 10
    raw["recommendation_note_ja"] = "推" * 2000
    raw["judgments"]["repro"].update(result_ja="結" * 2000, effort_ja="手" * 2000)
    long_similar = SimilarIncident(
        incident_key="inc-20261020-101500-0a1b2c",
        title="類" * 1000,
        issue_url=f"https://github.com/{REPO}/issues/2",
        root_cause="因" * 4000,
        fix_pr_url="",
        distance=0.1,
    )
    body = render(verify(parse_draft(raw)), similar=[long_similar] * 2).body
    assert len(body) <= MAX_BODY
    assert "説" * 499 + "…" in body and "説" * 500 not in body
    assert "本文が上限を超える" not in body

    # Lists never go below 3 items; past that the body is cut, keeping the footer.
    raw = regression_raw()
    raw["evidence"]["logs"] = [
        dict(log, insert_id=f"{i:02d}" + "x" * 15000) for i in range(5)
    ]
    body = render(verify(parse_draft(raw))).body
    assert len(body) == MAX_BODY
    assert body.startswith(marker(INCIDENT_ID, "package") + "\n")
    assert "本文が上限を超える" in body
    assert body.endswith(FOOTER_DISCLAIMER)


def test_marker_first_line_and_jst_times():
    verified = verify(parse_draft(regression_raw()))
    package = marker(INCIDENT_ID, "package")
    alerts = [alert_doc()]

    body = render(verified).body
    assert body.split("\n", 1)[0] == package
    placeholder = render_placeholder(incident(), alerts)
    assert placeholder.body.split("\n", 1)[0] == package
    assert placeholder.title == f"[SRE] 調査中: http_5xx ({INCIDENT_ID})"
    failure = render_failure(incident(), alerts, "timeout")
    assert failure.body.split("\n", 1)[0] == package
    assert "調査に失敗しました（理由: timeout）" in failure.body

    notice = comment_body(INCIDENT_ID, "notice", MSG_FAILED.format(reason="timeout"))
    assert notice.split("\n") == [
        marker(INCIDENT_ID, "notice"),
        MSG_FAILED.format(reason="timeout"),
    ]
    assert (
        format_jst(datetime(2026, 11, 2, 9, 30, 12, tzinfo=UTC))
        == "2026-11-02 18:30:12 JST"
    )
    # Times in the package are JST: since is 09:30:12Z.
    assert "2026-11-02 18:30:12 JST" in section(body, "## サマリ")


def test_pr_body_has_banner_sections_and_marker():
    fix = FixDraft(
        title="ログ整形で bytes を文字列にする",
        summary_ja="bytes の値を文字列にしてから JSON にします。@alice さん確認済み",
        files=[
            "shop/common/src/shop_common/logging.py",
            "shop/common/tests/test_logging.py",
        ],
        tests_run=["cd shop/common && python -m pytest -q"],
        risk_ja="ログの形式は変わりません。",
        no_change_reason_ja=None,
    )
    tests = [
        TestRun(
            project="shop/common",
            command="cd /w/r/repo/shop/common && python -m pytest -q",
            exit_code=0,
            tail="```\n[x](https://evil.example)\n12 passed in 0.50s",
        )
    ]

    body = render_pr_body(incident(), regression_raw(), fix, tests, repo=REPO)

    assert body.startswith(PR_BANNER + "\n")
    lines = body.rstrip("\n").split("\n")
    positions = [
        lines.index(h)
        for h in ("## 概要", "## 原因", "## 変更内容", "## テスト", "## リスク")
    ]
    assert positions == sorted(positions)
    assert lines[-2:] == ["関連: #3", marker(INCIDENT_ID, "pr")]
    assert "@\u200balice" in section(body, "## 概要")
    assert "`shop/common/tests/test_logging.py`" in section(body, "## 変更内容")
    # The test output stays inside a code block its backticks cannot close.
    tests_section = section(body, "## テスト")
    assert "12 passed in 0.50s" in tests_section
    assert "\n````\n```\n[x](https://evil.example)\n" in tests_section
