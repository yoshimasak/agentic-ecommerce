"""The agent skills: the gql skill's generated parts follow the schema, every skill is
copied byte for byte to .agents/skills/, ADK loads each folder, and the skills' text, paths,
commands, recipes and client configs are checked against the code."""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml
from google.adk.skills import load_skill_from_dir

from graph_generator import __main__ as cli
from graph_generator import crossref, skill
from graph_generator.py_model import FIXED_VIA, POSSIBLY_REASONS, RULES, SITE_KINDS, Unit
from graph_generator.py_units import origin_of
from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC
from graph_generator.treesitter_parser import SiteFilters, parse_entities
from graph_query_agent import agent
from graph_query_agent.config import SPANNER_MCP_URL
from scripts import cookbook_live, doccheck
from scripts.gql_lint import gql_blocks, lint_gql

ROOT = Path(__file__).resolve().parents[1]
CLAUDE = ROOT / ".claude" / "skills"
AGENTS = ROOT / ".agents" / "skills"
GQL = CLAUDE / "gql"
SKILL_FILES = sorted(p for p in CLAUDE.rglob("*.md"))
TEXT_FILES = SKILL_FILES + sorted(AGENTS.rglob("*.md")) + [
    ROOT / ".mcp.json", ROOT / ".claude" / "settings.json", ROOT / ".agents" / "mcp_config.json"]
WRITE_TOOLS = ["execute_sql", "commit", "update_database_schema", "create_database",
               "create_instance", "update_instance"]
REPO_PREFIXES = ("graph_generator/", "graph_query_agent/", "scripts/", "docs/", "tests/",
                 "test_codes/", "webapp/", ".claude/", ".agents/")
ROOT_FILES = {"README.md", "CLAUDE.md", ".env.example", "requirements.txt", ".mcp.json",
              "pytest.ini", "Dockerfile", "sample_prompt.txt"}
NAMED_NOT_PRESENT = {"graph_query_agent/.env"}     # named only to forbid it


def _all_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in SKILL_FILES)


# -- the generated parts and the copies ---------------------------------------

def test_rendered_parts_and_copies_are_up_to_date():
    # Fails after a schema or skill change until `python -m graph_generator skill` has run.
    assert skill.stale() == []


def test_skill_check_command(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["graph_generator", "skill", "--check"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 0
    assert "skill: up to date" in capsys.readouterr().out


def test_render_rewrites_stale_parts_and_mirrors_the_copies(tmp_path, capsys):
    for name in skill.SKILLS:
        shutil.copytree(CLAUDE / name, tmp_path / skill.CLAUDE_SKILLS / name)
    reference = tmp_path / skill.CLAUDE_SKILLS / "gql" / skill.SCHEMA_REFERENCE
    reference.write_text("old\n", encoding="utf-8")
    stray = tmp_path / skill.AGENTS_SKILLS / "setup" / "stray.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("not in .claude\n", encoding="utf-8")
    assert skill.skill_command(check=True, root=tmp_path) == 1
    out = capsys.readouterr().out
    assert "stale: .claude/skills/gql/references/schema.md" in out
    assert "stale: .agents/skills/setup/stray.md" in out and "STALE" in out
    assert skill.skill_command(root=tmp_path) == 0
    assert skill.stale(tmp_path) == [] and not stray.exists()
    assert reference.read_text(encoding="utf-8") == skill.schema_reference()
    copied = tmp_path / skill.AGENTS_SKILLS / "gql" / "SKILL.md"
    assert copied.read_bytes() == (tmp_path / skill.CLAUDE_SKILLS / "gql" / "SKILL.md").read_bytes()
    assert skill.render(tmp_path) == []          # nothing left to write


def test_skill_md_needs_the_markers():
    with pytest.raises(ValueError):
        skill.skill_md("# no markers\n")
    text = f"intro\n{skill.FACTS_BEGIN}\nold\n{skill.FACTS_END}\nrest\n"
    assert skill.skill_md(text) == f"intro\n{skill.schema_facts()}\nrest\n"


def test_no_symlinks_and_both_places_hold_the_four_skills():
    for top in (ROOT / ".claude", ROOT / ".agents"):
        assert [p for p in top.rglob("*") if p.is_symlink()] == []
    assert sorted(p.name for p in CLAUDE.iterdir() if p.is_dir()) == sorted(skill.SKILLS)
    assert sorted(p.name for p in AGENTS.iterdir() if p.is_dir()) == sorted(skill.SKILLS)


# -- the schema reference follows the code -----------------------------------

def test_every_table_column_and_value_is_in_the_reference():
    text = skill.schema_reference()
    for table, (pk, cols) in NODE_SPEC.items():
        assert f"### `{table}`" in text and f"Key: `{pk}`" in text, table
    for table, (_pk, _cols, (_sc, src), (_dc, dst)) in EDGE_SPEC.items():
        assert f"### `{table}`: `{src}` → `{dst}`" in text, table
    for table, spec in {**NODE_SPEC, **EDGE_SPEC}.items():
        section = text.split(f"### `{table}`", 1)[1].split("\n### ", 1)[0]
        assert all(f"| `{col}` |" in section for col, _type in spec[1]), table
    for key, values in skill.VALUES.items():
        assert all(f"- `{v}`: " in text for v in values) or "The same values as" in text, key


def test_notes_name_real_tables_and_columns():
    specs = {**NODE_SPEC, **EDGE_SPEC}
    assert set(skill.TABLES) == set(specs)
    columns = {col for spec in specs.values() for col, _t in spec[1]}
    for key in (*skill.COLUMNS, *skill.VALUES):
        table, _, column = key.rpartition(".")
        assert (column in dict(specs[table][1])) if table else column in columns, key
    assert all(dict(specs[t][1]).get(c) for t, c in (k.split(".") for k in skill.READABLE_KEYS))


def test_values_follow_the_code():
    assert list(skill.REASONS) == list(POSSIBLY_REASONS)
    assert set(skill.RESOLUTIONS) == ({v for v in FIXED_VIA if v != "none"}
                                      | {f"convention:{r}" for r in RULES})
    assert list(skill.CALL_SITE_KINDS) == [k for k in SITE_KINDS if k not in ("base", "import")]
    rec = parse_entities("pkg/mod.py", KINDS_SOURCE, module="pkg.mod", unit="pkg",
                         origin="package", filters=SiteFilters(frozenset(), frozenset()))
    assert {c["kind"] for c in rec["classes"]} == set(skill.CLASS_KINDS)
    assert {m["member_kind"] for c in rec["classes"] for m in c["members"]} == \
        set(skill.MEMBER_KINDS)
    unit = Unit(key="pkg", display_name="pkg", root="", managers=("pip",), import_roots=("src",))
    assert [origin_of(p, unit) for p in ("src/pkg/a.py", "tools/run.py", "tests/test_a.py")] == \
        list(skill.ORIGINS)
    source = Path(crossref.__file__).read_text(encoding="utf-8").splitlines()
    kinds = {re.search(r'"(\w+)"\)$', line.rstrip()).group(1) for line in source
             if line.strip().startswith("return ref(")}
    assert kinds == set(skill.VALUES["CrossRepoRef.kind"])


KINDS_SOURCE = '''import abc, dataclasses, enum
from typing import NamedTuple, Protocol, TypedDict
class Plain:
    def m(self): pass
    @classmethod
    def c(cls): pass
    @staticmethod
    def s(): pass
    @property
    def p(self): return 1
    @p.setter
    def p(self, v): pass
    @p.deleter
    def p(self): pass
class P(Protocol): pass
class A(abc.ABC): pass
@dataclasses.dataclass
class D: pass
class E(enum.Enum): pass
class N(NamedTuple): pass
class T(TypedDict): pass
class BadError(Exception): pass
def f():
    g = lambda: 1
    def inner(): pass
'''


# -- the skill folders ---------------------------------------------------------

def _frontmatter(path: Path) -> dict:
    found = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.DOTALL)
    assert found, f"{path}: no frontmatter"
    return yaml.safe_load(found.group(1))


@pytest.mark.parametrize("top", [CLAUDE, AGENTS], ids=["claude", "agents"])
@pytest.mark.parametrize("name", skill.SKILLS)
def test_adk_loads_every_skill_folder(top, name):
    loaded = load_skill_from_dir(top / name)
    meta = _frontmatter(top / name / "SKILL.md")
    assert loaded.frontmatter.name == name == meta["name"]
    assert set(meta) == {"name", "description"}
    assert 0 < len(loaded.frontmatter.description) <= 1024


def test_the_query_skill_loads_its_references_and_the_others_are_japanese():
    assert set(load_skill_from_dir(GQL).resources.references) == {
        "connect.md", "cookbook.md", "schema.md"}
    assert not re.search(r"[぀-ヿ一-鿿]", (GQL / "SKILL.md").read_text(encoding="utf-8"))
    for name in ("setup", "analysis", "impact"):
        meta = _frontmatter(CLAUDE / name / "SKILL.md")
        assert re.search(r"[぀-ヿ一-鿿]", meta["description"]), name


@pytest.mark.parametrize("term", [
    *POSSIBLY_REASONS, *skill.CALL_SITE_KINDS, *skill.MEMBER_KINDS, *skill.CLASS_KINDS,
    *(v for v in FIXED_VIA if v != "none"), *(f"convention:{r}" for r in RULES),
    "external", "builtin", "dynamic", "<module>", "<locals>", "<lambda@L>", "Cls.prop{get}",
    "Files.module", "distribution", "TYPE_CHECKING", "__init__", "create_session",
    "execute_sql_readonly", "code_graph_a", "codedoc-python", "codedoc-instance"])
def test_the_gql_skill_explains_the_python_representation(term):
    text = (GQL / "SKILL.md").read_text(encoding="utf-8") + skill.schema_reference()
    assert term in text


def test_each_reason_is_explained_on_its_own_line():
    for reason in POSSIBLY_REASONS:
        assert re.search(rf"^- `{re.escape(reason)}`: \S", skill.schema_reference(), re.MULTILINE)


def test_modules_are_topics_not_python_modules():
    text = (GQL / "SKILL.md").read_text(encoding="utf-8")
    assert "Files.module" in text and "topic" in text.lower()


def test_text_rules():
    for path in TEXT_FILES:
        text = path.read_text(encoding="utf-8")
        assert not re.search("[\u2014\u2015]", text), path
        assert "/home/" not in text, path
        for gone in ("mcp_server", "ask_codebase", "codedoc-query", "codedoc_go"):
            assert not re.search(rf"\b{gone}\b", text), (path, gone)   # Codex's mcp_servers stays


def _spans(path: Path):
    """(text as written, path it names) for links and backticked repository paths."""
    text = path.read_text(encoding="utf-8")
    for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", doccheck._strip_code(text)):
        if not re.match(r"^[a-z]+:", target):
            yield target, path.parent / target
    for span in re.findall(r"`([^`\n]+)`", text):
        span = span.split("#", 1)[0].strip()
        if not span or any(c in span for c in " <>*{}$|"):
            continue
        if span.startswith("../"):
            yield span, path.parent / span
        elif span.startswith(("references/", "resources/")):
            yield span, path.parents[1 if path.parent.name in ("references", "resources") else 0] / span
        elif span.startswith(REPO_PREFIXES) or span in ROOT_FILES:
            yield span, ROOT / span


def test_every_link_and_repository_path_in_the_skills_exists():
    missing = []
    for path in SKILL_FILES:
        for written, target in _spans(path):
            rel = Path(target).resolve().relative_to(ROOT.resolve()).as_posix() \
                if Path(target).resolve().is_relative_to(ROOT.resolve()) else str(target)
            if not Path(target).exists() and rel not in NAMED_NOT_PRESENT:
                missing.append((path.relative_to(ROOT).as_posix(), written))
    assert missing == []


def test_every_command_in_the_skills_exists():
    surface = doccheck.cli_surface(doccheck.cli_parser())
    text = _all_text()
    for cmd in re.findall(r"python -m graph_generator ((?:[a-z]+ ?)+)", text):
        words = cmd.split()
        assert any(" ".join(words[:n]) in surface["commands"] for n in (1, 2)), cmd
    for module in re.findall(r"python -m scripts\.(\w+)", text):
        assert (ROOT / "scripts" / f"{module}.py").is_file(), module


def test_every_gql_block_in_the_skills_fits_the_schema():
    errors = [f"{p.name}: {e}" for p in SKILL_FILES
              for block in gql_blocks(p.read_text(encoding="utf-8"))
              for e in lint_gql(block, NODE_SPEC, EDGE_SPEC)]
    assert errors == []


def test_recipes_parse_and_every_parameter_has_a_sample():
    items = cookbook_live.load_recipes()
    assert {r.source for r in items} == {"cookbook.md", "impact-recipes.md"}
    for source in ("cookbook.md", "impact-recipes.md"):
        ids = [r.id for r in items if r.source == source]
        assert len(ids) == len(set(ids)) and ids, source
    params = {p for r in items for p in r.params}
    assert params <= set(cookbook_live.SEEDS) | set(cookbook_live.FIXED), params
    for r in items:
        assert lint_gql(r.sql, NODE_SPEC, EDGE_SPEC) == [] or not r.sql.lstrip().startswith(
            "GRAPH"), r.id


def test_the_cookbook_covers_every_edge_and_the_old_recipes():
    sql = "\n".join(r.sql for r in cookbook_live.load_recipes() if r.source == "cookbook.md")
    for edge in EDGE_SPEC:
        assert f":{edge}]" in sql, edge
    assert re.search(r"\[:ClassInherits\]->\{1,\d\}", sql)       # subclasses, ancestors
    assert re.search(r"\[:FileDependsOn\]->\{\d,\d\}", sql)      # dependents, cycles
    assert re.search(r"\.distribution\s*<>\s*\w+\.distribution", sql)


# -- client configs --------------------------------------------------------------

def test_claude_code_reaches_the_spanner_server_and_denies_writes():
    server = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert list(server) == ["spanner"]
    assert server["spanner"]["type"] == "http" and server["spanner"]["url"] == SPANNER_MCP_URL
    helper = server["spanner"]["headersHelper"]
    assert "gcloud auth print-access-token" in helper and "x-goog-user-project" in helper
    assert not re.search(r"ya29\.|Bearer [A-Za-z0-9]", helper)
    deny = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert deny["permissions"]["deny"] == [f"mcp__spanner__{t}" for t in WRITE_TOOLS]


def test_antigravity_sees_only_the_read_tools():
    server = json.loads((ROOT / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    spanner = server["mcpServers"]["spanner"]
    assert spanner == {"serverUrl": SPANNER_MCP_URL, "authProviderType": "google_credentials",
                       "enabledTools": agent.READ_TOOLS}
