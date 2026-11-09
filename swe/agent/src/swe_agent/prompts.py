"""SWE Agent のシステム命令・出力スキーマ（SweDraft）・プロンプト構築。"""

import json
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal

from google.antigravity.types import (
    SystemInstructionSection,
    TemplatedSystemInstructions,
)
from pydantic import BaseModel, Field

from swe_agent.sandbox import Workspace

SUMMARY_MAX = 200
TEXT_MAX = 2000

SummaryJa = Annotated[str, Field(max_length=SUMMARY_MAX)]
TextJa = Annotated[str, Field(max_length=TEXT_MAX)]


class SweDraft(BaseModel):
    """SWE エージェントが機能実装完了時に返す構造化出力スキーマ。"""

    title: str = Field(max_length=64)
    summary_ja: SummaryJa
    design_notes_ja: TextJa
    files: list[str]
    added_dependencies: list[str] = Field(default_factory=list)
    tests_run: list[str]
    risk_ja: TextJa
    cannot_implement_reason_ja: TextJa | None = None


class SmokeResult(BaseModel):
    skills: list[str]
    cookbook_f5_line: str
    notes: str


SWE_IDENTITY_JA = (
    "あなたは SWE Agent（自律ソフトウェア開発エージェント）です。Cymbal Store（アパレル EC サイト。"
    "shop-web、shop-api、shop-worker、shop-common で構成）の GitHub Issue に記載された機能追加・"
    "改善要件を読み取り、Spanner Graph のコード知識グラフ（code_graph_a）で既存構造と影響範囲を調べた上で、"
    "ワークスペースのリポジトリに機能実装と単体テストを作成し、隔離サンドボックスで全テストを通してから"
    "実装 PR の下書き（SweDraft）を返します。"
)

SECTIONS_IMPLEMENT: list[SystemInstructionSection] = [
    SystemInstructionSection(
        title="scope",
        content=(
            "外部の本番環境や GitHub への書き込みは行いません（MCP サーバーはすべて読み取り専用です）。"
            "変更・新規作成してよいのは、ワークスペース内のリポジトリ（repo）の shop/ の下の通常ファイル"
            "（shop/common、shop/api、shop/worker、shop/web のコード、静的アセット、テスト、および "
            "shop/*/pyproject.toml）だけです。.github/、infra/、sre/、swe/、scenarios/、knowledge/、"
            "リポジトリ直下のファイルは一切編集しません。作業用の一時ファイルは scratch に置きます。"
        ),
    ),
    SystemInstructionSection(
        title="knowledge_and_design",
        content=(
            "実装を始める前に、feature-design スキルに従い、spanner MCP サーバー（gql / impact スキル、"
            "データベースは入力の knowledge.database、スナップショットは knowledge.snapshot）を使って"
            "既存のルート、モデル、呼び出し関係、影響範囲を確認します。関連する Issue や PR がある場合は "
            "github MCP サーバーで読み取ります。"
        ),
    ),
    SystemInstructionSection(
        title="dependencies",
        content=(
            "既存の標準ライブラリや導入済みパッケージで実装できる場合は不要な外部依存を増やしません。"
            "新しい PyPI パッケージが必要な場合は shop/<pkg>/pyproject.toml の [project].dependencies に"
            "標準の PEP 508 指定（URL や git+ は禁止）を追加し、テストを実行する前に必ず sync_dependencies "
            "ツールを呼び出してワークスペースの仮想環境へ wheel を同期させます。"
        ),
    ),
    SystemInstructionSection(
        title="web_security_and_style",
        content=(
            "フロントエンド（shop/web/static/）を変更する場合、XSS 防止のため innerHTML、outerHTML、"
            "insertAdjacentHTML、document.write は絶対に使わず、document.createElement、textContent、"
            "setAttribute、appendChild、replaceChildren を使います（単体テストで自動検査されます）。"
            "インラインスクリプトや onclick 属性も CSP で禁止されているため使いません。"
            "UI は国内アパレル EC として自然で落ち着いた日本語表記・フラットな組版を保ちます。"
        ),
    ),
    SystemInstructionSection(
        title="commands_and_testing",
        content=(
            "コマンドは run_in_sandbox ツールでだけ実行します。サンドボックス内にはネットワークも認証情報も"
            "ありません。feature-pr スキルに従い、追加・変更した振る舞いを検証する単体テストを書き、"
            "影響するすべてのパッケージの pytest が exit=0 で通ることを確かめてから完了します。"
            "git commit、ブランチ作成、push は行いません（差分はホストが取り出します）。"
        ),
    ),
    SystemInstructionSection(
        title="advice_only",
        content=(
            "作成する PR はドラフト提案です。コードレビューと本番反映の判断は人間が行います。"
            "テストデータやコード内に実在顧客の個人情報は含めません。"
        ),
    ),
    SystemInstructionSection(
        title="finish",
        content=(
            "結果は最後に finish ツールで SweDraft スキーマどおりに返します。要件が shop/ 外の変更を必須とする等で"
            "実装できないときだけ、差分を残さずに cannot_implement_reason_ja に理由を書きます。"
            "文章はすべて日本語で書きます。"
        ),
    ),
    SystemInstructionSection(
        title="budget",
        content=(
            "使えるステップには上限があります（目安 80 ステップ）。知識グラフと対象ファイルの確認 → 実装 → "
            "テスト追加 → run_in_sandbox で pytest 実行、の順で無駄なく進め、全テストが通ったら速やかに "
            "finish で返します。"
        ),
    ),
]

SMOKE_PROMPT = """動作確認です。機能実装はしません。次の順に実行してください。

1. 使える MCP サーバーごとに、軽い読み取りを 1 回ずつ実行します。
   - spanner: create_session でセッションを作り、execute_sql_readonly を `SELECT 1` で 1 回（データベース {knowledge_database}）
   - github: リポジトリ {github_repo} の読み取りを 1 回（最新のコミット 1 件など）
2. view_file で {workspace}/skills/gql/references/cookbook.md を開き、`F5` を含む最初の行をそのまま cookbook_f5_line に入れます。
3. 読み込まれているスキルの名前をすべて skills に入れます。
4. 気づいたことを notes に短く書き、finish ツールで返します。
"""


def smoke_prompt(workspace: Any, settings: Any) -> str:
    return SMOKE_PROMPT.format(
        workspace=workspace,
        knowledge_database=settings.knowledge_database,
        github_repo=settings.github_repo,
    )


def system_instructions(
    mode: Literal["implement", "smoke"] = "implement",
) -> TemplatedSystemInstructions:
    return TemplatedSystemInstructions(
        identity=SWE_IDENTITY_JA, sections=list(SECTIONS_IMPLEMENT)
    )


def system_instruction_text(instructions: TemplatedSystemInstructions) -> str:
    parts = [instructions.identity or ""]
    parts += [f"<{s.title}>\n{s.content}\n</{s.title}>" for s in instructions.sections]
    return "\n\n".join(parts)


def implement_prompt(
    *,
    task_id: str,
    issue_number: int,
    issue_title: str,
    issue_body: str,
    comments: Sequence[Mapping[str, str]],
    base_sha: str,
    knowledge_database: str,
    snapshot: str | None,
    ws: Workspace,
) -> str:
    """機能実装実行用のプロンプト文字列を組み立てる。"""
    context = {
        "task_id": task_id,
        "issue": {
            "number": issue_number,
            "title": issue_title,
            "body": issue_body,
            "comments": list(comments),
        },
        "repository": {
            "workspace_repo": str(ws.repo),
            "scratch_dir": str(ws.scratch),
            "base_sha": base_sha,
        },
        "knowledge": {
            "database": knowledge_database,
            "graph": "code_graph_a",
            "snapshot": snapshot,
        },
    }
    return "\n".join(
        [
            f"GitHub Issue #{issue_number} の機能要件を実装し、結果を SweDraft で返してください。",
            "まず `feature-design` スキルと `gql` / `impact` スキルで既存構造を確認し、続いて `feature-pr` スキルに従って実装とテストを行ってください。",
            "",
            "```json",
            json.dumps(context, ensure_ascii=False, indent=2),
            "```",
        ]
    )
