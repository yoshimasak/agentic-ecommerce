"""Check the docs against the code.

Run from codedoc_python/:  .venv/bin/python -m scripts.doccheck

Checks, each owned by one function:
- relative links and #anchors resolve (README.md, CLAUDE.md, docs/*.md and
  every Markdown file of the skills in .claude/skills/);
- every CLI command path, flag, positional and choice of
  `python -m graph_generator` appears in README.md;
- every env key that graph_generator/config.py or graph_query_agent/config.py
  reads has a row in README's configuration section, and that section names
  no key nobody reads;
- docs/GRAPH_SCHEMA.md lists every NODE_SPEC / EDGE_SPEC table with all of
  its columns, and no other table;
- every GQL statement in the docs and the skills fits the schema
  (scripts.gql_lint);
- the Japanese docs and the skills carry no marketing words, emoji,
  exclamation marks or unfilled verification placeholders.
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
import unicodedata
from pathlib import Path

from scripts.gql_lint import gql_blocks, lint_gql

ROOT = Path(__file__).resolve().parents[1]
JA_DOCS = ("README.md", "docs/ARCHITECTURE.md", "docs/LSP_RESOLUTION.md",
           "docs/GRAPH_SCHEMA.md", "docs/CROSS_PROJECT.md")
LINKED_DOCS = JA_DOCS + ("CLAUDE.md",)
SKILLS_DIR = Path(".claude", "skills")
CONFIG_FILES = ("graph_generator/config.py", "graph_query_agent/config.py")
BANNED_WORDS = ("堅牢", "シームレス", "包括的", "強力", "網羅的")
PLACEHOLDER = "〔16で記入〕"
# Keys read outside the config modules: by the Gen AI SDK or by google-auth.
EXTERNAL_KEYS = frozenset({"GOOGLE_GENAI_USE_VERTEXAI", "GCE_METADATA_MTLS_MODE"})

_FENCE = re.compile(r"^```.*?^```[ \t]*$", re.MULTILINE | re.DOTALL)
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$", re.MULTILINE)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")


def _strip_code(text: str) -> str:
    """Markdown without fenced blocks and inline code spans."""
    return re.sub(r"`[^`\n]*`", "", _FENCE.sub("", text))


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces to '-'."""
    text = heading.strip().lower()
    text = "".join(ch for ch in text
                   if ch in " -_" or unicodedata.category(ch)[0] in "LNM")
    return text.replace(" ", "-")


def anchors(markdown: str) -> set[str]:
    seen: dict[str, int] = {}
    out = set()
    for m in _HEADING.finditer(_FENCE.sub("", markdown)):
        base = slug(re.sub(r"`", "", m.group(2)))
        n = seen.get(base, 0)
        seen[base] = n + 1
        out.add(base if n == 0 else f"{base}-{n}")
    return out


def check_links(root: Path, names: tuple[str, ...]) -> list[str]:
    errors = []
    for name in names:
        path = root / name
        if not path.exists():
            errors.append(f"{name}: missing")
            continue
        text = path.read_text(encoding="utf-8")
        for target in _LINK.findall(_strip_code(text)):
            if re.match(r"[a-z][a-z0-9+.-]*:", target):
                continue
            file_part, _, anchor = target.partition("#")
            dest = (path.parent / file_part).resolve() if file_part else path
            if not dest.exists():
                errors.append(f"{name}: broken link {target}")
            elif anchor and dest.suffix == ".md" and \
                    anchor not in anchors(dest.read_text(encoding="utf-8")):
                errors.append(f"{name}: missing anchor {target}")
    return errors


class _Captured(Exception):
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        super().__init__("parser captured")
        self.parser = parser


def cli_parser() -> argparse.ArgumentParser:
    """The parser `python -m graph_generator` builds, captured at parse_args()."""
    from graph_generator import __main__ as cli

    original = argparse.ArgumentParser.parse_args

    def _grab(self, *args, **kwargs):
        raise _Captured(self)

    argparse.ArgumentParser.parse_args = _grab
    try:
        cli.main()
    except _Captured as captured:
        return captured.parser
    finally:
        argparse.ArgumentParser.parse_args = original
    raise RuntimeError("graph_generator.__main__.main() did not call parse_args()")


def cli_surface(parser: argparse.ArgumentParser) -> dict[str, set]:
    surface: dict[str, set] = {"commands": set(), "flags": set(),
                               "positionals": set(), "choices": set()}

    def walk(p: argparse.ArgumentParser, path: tuple[str, ...]) -> None:
        for action in p._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    surface["commands"].add(" ".join(path + (name,)))
                    walk(sub, path + (name,))
            elif isinstance(action, argparse._HelpAction):
                continue
            elif action.option_strings:
                surface["flags"].update(o for o in action.option_strings if o.startswith("--"))
                surface["choices"].update(str(c) for c in action.choices or ())
            else:
                surface["positionals"].add(action.dest)

    walk(parser, ())
    return surface


def check_cli(readme: str, surface: dict[str, set]) -> list[str]:
    errors = []
    for cmd in sorted(surface["commands"]):
        if not re.search("`" + re.escape(cmd) + r"(?=[\s`\[])", readme):
            errors.append(f"README.md: command `{cmd}` not documented")
    for word in sorted(surface["flags"] | surface["positionals"] | surface["choices"]):
        if not re.search(r"(?<![\w-])" + re.escape(word) + r"(?![\w-])", readme):
            errors.append(f"README.md: CLI term {word} not documented")
    return errors


def config_keys(source: str) -> set[str]:
    """Env keys read by config.py: first argument of _env*() or os.environ.get()/os.getenv()."""
    keys = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else \
            func.attr if isinstance(func, ast.Attribute) else ""
        first = node.args[0]
        if (name.startswith("_env") or name in ("getenv", "get")) and \
                isinstance(first, ast.Constant) and isinstance(first.value, str) and \
                re.fullmatch(r"[A-Z][A-Z0-9_]+", first.value):
            if name == "get" and not (isinstance(func, ast.Attribute)
                                      and ast.unparse(func.value).endswith("environ")):
                continue
            keys.add(first.value)
    return keys


def module_constants(source: str) -> set[str]:
    return {t.id for node in ast.parse(source).body if isinstance(node, ast.Assign)
            for t in node.targets if isinstance(t, ast.Name) and t.id.isupper()}


def _section(markdown: str, heading: str) -> str:
    m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", markdown, re.MULTILINE | re.DOTALL)
    return m.group(1) if m else ""


def check_config(readme: str, keys: set[str], known: set[str]) -> list[str]:
    section = _section(readme, "設定リファレンス")
    if not section:
        return ["README.md: no '## 設定リファレンス' section"]
    rows = set(re.findall(r"^\|\s*`([A-Z][A-Z0-9_]+)`", section, re.MULTILINE))
    errors = [f"README.md: config key {k} has no row in 設定リファレンス" for k in sorted(keys - rows)]
    errors += [f"README.md: 設定リファレンス lists {k}, which nothing reads"
               for k in sorted(rows - keys - known)]
    return errors


def check_tables(schema_doc: str, node_spec: dict, edge_spec: dict) -> list[str]:
    errors = []
    listed: dict[str, str] = {}
    for title in ("2. ノード表", "3. エッジ表"):
        section = _section(schema_doc, title)
        if not section:
            errors.append(f"docs/GRAPH_SCHEMA.md: no '## {title}' section")
        for m in re.finditer(r"^\|\s*`?([A-Z][A-Za-z]+)`?\s*\|(.*)$", section, re.MULTILINE):
            listed[m.group(1)] = m.group(2)
    for table, spec in {**node_spec, **edge_spec}.items():
        if table not in listed:
            errors.append(f"docs/GRAPH_SCHEMA.md: table {table} not listed")
            continue
        for col, _type in spec[1]:
            if f"`{col}`" not in listed[table]:
                errors.append(f"docs/GRAPH_SCHEMA.md: {table}.{col} not listed")
    errors += [f"docs/GRAPH_SCHEMA.md: lists {t}, which is not in the schema"
               for t in sorted(set(listed) - set(node_spec) - set(edge_spec))]
    return errors


def check_prose(name: str, text: str) -> list[str]:
    errors = [f"{name}: unfilled placeholder {PLACEHOLDER}"] if PLACEHOLDER in text else []
    prose = re.sub(r"<!--.*?-->", "", _strip_code(text), flags=re.DOTALL)
    errors += [f"{name}: marketing word {w}" for w in BANNED_WORDS if w in prose]
    if _EMOJI.search(prose):
        errors.append(f"{name}: emoji")
    if "！" in prose or re.search(r"!(?![\[=])", prose):
        errors.append(f"{name}: exclamation mark")
    return errors


def check_gql(name: str, text: str, node_spec: dict, edge_spec: dict) -> list[str]:
    return [f"{name}: {e}" for block in gql_blocks(text)
            for e in lint_gql(block, node_spec, edge_spec)]


def skill_docs(root: Path) -> tuple[str, ...]:
    """Every Markdown file of the skills, repository-relative."""
    return tuple(sorted(p.relative_to(root).as_posix()
                        for p in (root / SKILLS_DIR).rglob("*.md")))


def run(root: Path = ROOT) -> list[str]:
    from graph_generator.setup_spanner_graph import EDGE_SPEC, NODE_SPEC

    skills = skill_docs(root)
    missing = [f"{name}: missing" for name in LINKED_DOCS if not (root / name).exists()]
    missing += [] if skills else [f"{SKILLS_DIR.as_posix()}: no skill files"]
    if missing:
        return missing
    errors = check_links(root, LINKED_DOCS + skills)
    readme = (root / "README.md").read_text(encoding="utf-8")
    errors += check_cli(readme, cli_surface(cli_parser()))
    sources = [(root / name).read_text(encoding="utf-8") for name in CONFIG_FILES]
    errors += check_config(readme, set().union(*map(config_keys, sources)),
                           set().union(*map(module_constants, sources)) | EXTERNAL_KEYS)
    schema_doc = (root / "docs" / "GRAPH_SCHEMA.md").read_text(encoding="utf-8")
    errors += check_tables(schema_doc, NODE_SPEC, EDGE_SPEC)
    for name in JA_DOCS + skills:
        text = (root / name).read_text(encoding="utf-8")
        errors += check_prose(name, text)
        errors += check_gql(name, text, NODE_SPEC, EDGE_SPEC)
    return errors


def main() -> int:
    errors = run()
    for e in errors:
        print(e)
    print(f"doccheck: {'FAIL' if errors else 'OK'} ({len(errors)} problems)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
