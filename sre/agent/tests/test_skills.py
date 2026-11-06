"""Lint for the SRE Agent's skills in sre/skills.

Front matter is read with a small local parser (``key: value`` lines between two
``---`` lines), so this test needs no YAML library.
"""

import re
import unicodedata
from pathlib import Path

from sre_agent.config import load_settings
from sre_agent.mcp import build_specs

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"
SKILL_NAMES = (
    "deploy-regression",
    "cloud-tasks",
    "observability-gap",
    "evidence-package",
    "fix-pr",
)
SECTIONS = ("## いつ使うか", "## 手順", "## 根拠として集めるもの", "## 結論の基準")
MUST_CONTAIN = {
    "deploy-regression": (
        "commit-sha",
        "resource.labels.revision_name",
        "H1",
        "H2",
        "F5",
        "pulls",
        "pricing_calculation_failed",
        "jsonPayload.sha",
        "jsonPayload.revision",
        "site-packages/shop_api/",
        "shop/api/src/shop_api/",
        "shop/common/src/shop_common/",
        "shop/api/tests",
        "agentic-ecommerce",
    ),
    "cloud-tasks": (
        "jsonPayload.attempt",
        "X-CloudTasks-TaskRetryCount",
        "duplicate_delivery_ignored",
        "duplicate_delivery_in_progress",
        "payment_task_failed",
        "duplicate_charge_detected",
        "cloudtasks.googleapis.com/queue/task_attempt_count",
        "charges/{order_id}/entries",
        "shop/worker/src/shop_worker/claims.py",
        "dispatch_deadline",
        "payment_latency_ms",
        "H5",
        (
            "同じ order_id に請求が2件以上あるときは、配信を処理するかどうかを判定する"
            "関数をコードから特定し、H5 でその関数を変更したコミットと PR を確認する。"
        ),
    ),
    "observability-gap": (
        "HTTP 200",
        "order_accepted",
        "earned_points",
        "except Exception",
        "compute_loyalty_points",
        "order_accepted_zero_points",
        "logger.warning",
        "shop/api/tests",
        "never_exclude",
        "F5",
        "H5",
    ),
    "evidence-package": (
        "keep_watching",
        "hotfix",
        "cymbal-shop-synthetic",
        "it-synthetic",
        "drill-",
        "never_exclude",
        "datadog:",
        "datadog/search_datadog_monitors",
        "datadog/search_datadog_slos",
        "datadog/get_datadog_metric",
    ),
    "fix-pr": (
        "shop/",
        "run_in_sandbox",
        '-m "not integration"',
        "PYTHONPATH=src:../common/src",
        "pyproject.toml",
        "uv.lock",
        ".github/",
    ),
}
JAPANESE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
# Text a YAML plain scalar may not hold, so a real YAML parser reads the same value.
YAML_UNSAFE = re.compile(r": | #|^[-?:,\[\]{}#&*!|>'\"%@`]|\s$")
# <server>/<tool>, not preceded by a word character, dot, slash or hyphen, so paths
# such as .github/ or shop/common/src are not read as tool names.
TOOL_REF = re.compile(r"(?<![\w./-])([a-z][a-z0-9_-]*)/([A-Za-z_][A-Za-z0-9_]*)")


def read_skill(name: str) -> tuple[dict[str, str], list[str]]:
    """The front matter as a dict, and the body's lines."""
    lines = (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "---", f"{name}: SKILL.md must start with front matter"
    end = lines.index("---", 1)
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(":")
        assert sep, f"{name}: front matter line without a colon: {line!r}"
        meta[key.strip()] = value.strip()
    return meta, lines[end + 1 :]


def skill_text(name: str) -> str:
    return (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")


def test_every_skill_has_frontmatter_and_sections():
    assert sorted(p.name for p in SKILLS_DIR.iterdir() if p.is_dir()) == sorted(
        SKILL_NAMES
    )
    for name in SKILL_NAMES:
        meta, body = read_skill(name)
        assert meta.get("name") == name
        description = meta.get("description", "")
        assert 0 < len(description) <= 1024, name
        assert JAPANESE.search(description), name
        assert re.search(r"とき|場合", description), f"{name}: say when to use it"
        assert not YAML_UNSAFE.search(description), name
        headings = [line.rstrip() for line in body]
        for section in SECTIONS:
            assert section in headings, f"{name}: missing {section}"
        positions = [headings.index(section) for section in SECTIONS]
        assert positions == sorted(positions), f"{name}: sections out of order"


def test_skill_tool_names_are_allowlisted(base_env):
    # Datadog on, so datadog/<tool> references are checked against DATADOG_TOOLS.
    base_env.setenv("DATADOG_SITE", "us5.datadoghq.com")
    base_env.setenv("DATADOG_API_KEY", "k1")
    base_env.setenv("DATADOG_APP_KEY", "k2")
    allowlists = {s.name: s.enabled_tools for s in build_specs(load_settings())}
    seen = set()
    for name in SKILL_NAMES:
        for server, tool in TOOL_REF.findall(skill_text(name)):
            if server not in allowlists:
                continue
            seen.add(f"{server}/{tool}")
            allowed = allowlists[server]
            # None: github, read-only through --read-only and the read-only token.
            if allowed is not None:
                assert tool in allowed, f"{name}: {server}/{tool} is not allowlisted"
    assert "logging/list_log_entries" in seen
    assert "datadog/search_datadog_slos" in seen


def test_skills_name_required_join_keys():
    for name, required in MUST_CONTAIN.items():
        text = skill_text(name)
        missing = [s for s in required if s not in text]
        assert not missing, f"{name}: missing {missing}"


def test_no_kddi_branding():
    files = [p for p in SKILLS_DIR.rglob("*") if p.is_file()]
    assert files
    for path in files:
        text = unicodedata.normalize("NFKC", path.read_text(encoding="utf-8"))
        # NFKC turns the full-width ＫＤＤＩ into KDDI.
        assert "kddi" not in text.casefold(), path
