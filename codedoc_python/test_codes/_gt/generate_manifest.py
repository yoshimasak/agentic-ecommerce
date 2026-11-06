#!/usr/bin/env python3
"""Generate <fixture>/ground_truth/manifest.json from ground_truth/cases.py.

Usage: uv run --python 3.12 python generate_manifest.py <fixture-dir>

Each case points at a call site by file + a snippet that is unique in that
file + the callee token inside the snippet. This script finds the line, the
0-based UTF-16 column of the token, and fills module, qualname and def line
into every in-fixture target. Stdlib only; imports nothing from
graph_generator. It shares no code with check_ground_truth.py on purpose, so
the checker re-derives every value independently.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import sys

VERSION = 1
PYTHON_VERSION = "3.12"
PLATFORM = "Linux"
TARGET_LISTS = ("targets", "candidates", "runtime_targets")
REQUIRED = ("id", "category", "file", "snippet", "token", "site_kind", "expect", "why")


class ManifestError(Exception):
    pass


def load_cases(fixture_dir: str):
    sys.dont_write_bytecode = True
    path = os.path.join(fixture_dir, "ground_truth", "cases.py")
    spec = importlib.util.spec_from_file_location("gt_cases_generate", path)
    if spec is None or spec.loader is None:
        raise ManifestError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_lines(path: str) -> list[str]:
    with open(path, encoding="utf-8", newline="") as handle:
        text = handle.read()
    return re.split(r"\r\n|\r|\n", text)


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def token_offset(snippet: str, token: str, occurrence: int) -> int | None:
    """Character offset of the occurrence-th token inside snippet (1-based)."""
    if token.isidentifier():
        pattern = r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])"
    else:
        pattern = re.escape(token)
    hits = [m.start() for m in re.finditer(pattern, snippet)]
    if len(hits) < occurrence:
        return None
    return hits[occurrence - 1]


def locate(case: dict, fixture_dir: str) -> tuple[int, int]:
    path = os.path.join(fixture_dir, case["file"])
    if not os.path.isfile(path):
        raise ManifestError(f"{case['id']}: file not found: {case['file']}")
    lines = read_lines(path)
    hits = [i for i, line in enumerate(lines) if case["snippet"] in line]
    total = sum(line.count(case["snippet"]) for line in lines)
    if len(hits) != 1 or total != 1:
        raise ManifestError(f"{case['id']}: snippet occurs {total} times in {case['file']}: "
                            f"{case['snippet']!r}")
    line = lines[hits[0]]
    offset = token_offset(case["snippet"], case["token"], case.get("occurrence", 1))
    if offset is None:
        raise ManifestError(f"{case['id']}: token {case['token']!r} occurrence "
                            f"{case.get('occurrence', 1)} not in snippet")
    index = line.index(case["snippet"]) + offset
    return hits[0] + 1, utf16_len(line[:index])


def _accessor(node: ast.AST) -> str:
    for dec in getattr(node, "decorator_list", []):
        if isinstance(dec, ast.Name) and dec.id == "property":
            return "{get}"
        if isinstance(dec, ast.Attribute) and dec.attr in ("getter", "setter", "deleter"):
            return {"getter": "{get}", "setter": "{set}", "deleter": "{del}"}[dec.attr]
    return ""


def _is_overload(node: ast.AST) -> bool:
    for dec in getattr(node, "decorator_list", []):
        name = dec.attr if isinstance(dec, ast.Attribute) else getattr(dec, "id", "")
        if name == "overload":
            return True
    return False


class _Definitions(ast.NodeVisitor):
    """qualname -> def line, following spec §4.4 (outer.<locals>.inner,
    <lambda@L>, Class.prop{get}); the last non-@overload definition wins."""

    def __init__(self) -> None:
        self.stack: list[tuple[str, str]] = []
        self.lines: dict[str, tuple[int, bool, str]] = {}

    def _prefix(self) -> str:
        if not self.stack:
            return ""
        kind, qual = self.stack[-1]
        return qual + (".<locals>." if kind == "function" else ".")

    def _record(self, qual: str, line: int, overload: bool, kind: str) -> None:
        old = self.lines.get(qual)
        if old is None or not overload or old[1]:
            self.lines[qual] = (line, overload, kind)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for child in node.decorator_list + node.bases + [k.value for k in node.keywords]:
            self.visit(child)
        qual = self._prefix() + node.name
        self._record(qual, node.lineno, False, "class")
        self.stack.append(("class", qual))
        for stmt in node.body:
            self.visit(stmt)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for child in node.decorator_list + node.args.defaults + [d for d in node.args.kw_defaults if d]:
            self.visit(child)
        qual = self._prefix() + node.name
        self._record(qual + _accessor(node), node.lineno, _is_overload(node), "function")
        self.stack.append(("function", qual))
        for stmt in node.body:
            self.visit(stmt)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for child in node.args.defaults + [d for d in node.args.kw_defaults if d]:
            self.visit(child)
        qual = self._prefix() + f"<lambda@{node.lineno}>"
        self._record(qual, node.lineno, False, "lambda")
        self.stack.append(("function", qual))
        self.visit(node.body)
        self.stack.pop()


_DEFS_CACHE: dict[str, dict[str, tuple[int, bool, str]]] = {}


def definitions(path: str) -> dict[str, tuple[int, bool, str]]:
    if path not in _DEFS_CACHE:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as exc:
            raise SystemExit(f"ERROR: cannot parse {path} with Python {sys.version.split()[0]}: "
                             f"{exc.msg} (line {exc.lineno}). The fixtures need Python 3.12 or newer: run the tool with `uv run --python 3.12 python ...`.") from None
        visitor = _Definitions()
        visitor.visit(tree)
        _DEFS_CACHE[path] = visitor.lines
    return _DEFS_CACHE[path]


def resolve_target(owner: str, target: dict, fixture_dir: str) -> dict:
    for key in ("fq", "distribution", "kind", "file"):
        if not target.get(key):
            raise ManifestError(f"{owner}: target lacks {key!r}: {target}")
    path = os.path.join(fixture_dir, target["file"])
    if not os.path.isfile(path):
        raise ManifestError(f"{owner}: target file not found: {target['file']}")
    if target["kind"] == "module":
        return {**target, "module": target["fq"], "qualname": "", "line": 1}
    fq = target["fq"]
    if fq.endswith(".<module>"):
        return {**target, "module": fq[: -len(".<module>")], "qualname": "<module>", "line": 1}
    defs = definitions(path)
    matches = [q for q in defs if fq.endswith("." + q)]
    if not matches:
        raise ManifestError(f"{owner}: {fq} not defined in {target['file']}")
    qual = max(matches, key=len)
    line, _, kind = defs[qual]
    if (kind == "class") != (target["kind"] == "class"):
        raise ManifestError(f"{owner}: {fq} is a {kind}, case says {target['kind']}")
    return {**target, "module": fq[: -len(qual) - 1], "qualname": qual, "line": line}


def build_case(case: dict, fixture_dir: str) -> dict:
    missing = [k for k in REQUIRED if k not in case]
    if missing:
        raise ManifestError(f"{case.get('id', '?')}: missing keys {missing}")
    line, col = locate(case, fixture_dir)
    expect = dict(case["expect"])
    for key in TARGET_LISTS:
        expect[key] = [resolve_target(case["id"], t, fixture_dir) for t in expect.get(key) or []]
    if expect.get("static_target"):
        expect["static_target"] = resolve_target(case["id"], expect["static_target"], fixture_dir)
    else:
        expect["static_target"] = None
    expect.setdefault("syntactic_target", None)
    out = {key: case[key] for key in REQUIRED}
    out["occurrence"] = case.get("occurrence", 1)
    out["entry"] = case.get("entry")
    out["expect"] = expect
    out["line"] = line
    out["col"] = col
    return out


def build_manifest(fixture_dir: str) -> dict:
    module = load_cases(fixture_dir)
    fixture = os.path.basename(os.path.abspath(fixture_dir))
    cases = list(getattr(module, "CASES"))
    ids = [c.get("id") for c in cases]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ManifestError(f"duplicate case ids: {dupes}")
    problems: list[str] = []
    built = []
    for case in sorted(cases, key=lambda c: c["id"]):
        try:
            built.append(build_case(case, fixture_dir))
        except ManifestError as exc:
            problems.append(str(exc))
    pins = []
    for pin in getattr(module, "DECL_PINS", []):
        try:
            pins.append(resolve_target("pin", {"distribution": "-", **pin}, fixture_dir))
        except ManifestError as exc:
            problems.append(str(exc))
    if problems:
        raise ManifestError("\n".join(problems))
    for pin in pins:
        pin.pop("distribution", None)
    repos = getattr(module, "REPOS", None) or [{"name": fixture, "dir": "."}]
    return {
        "version": VERSION,
        "fixture": fixture,
        "python_version": PYTHON_VERSION,
        "platform": PLATFORM,
        "repos": [dict(r) for r in repos],
        "cases": built,
        "decl_pins": pins,
        "cross_repo_edges": [dict(e) for e in getattr(module, "CROSS_REPO_EDGES", [])],
        "xpr_pairs": [dict(p) for p in getattr(module, "XPR_PAIRS", [])],
    }


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: generate_manifest.py <fixture-dir>", file=sys.stderr)
        return 2
    fixture_dir = argv[1]
    try:
        manifest = build_manifest(fixture_dir)
    except ManifestError as exc:
        for line in str(exc).splitlines():
            print("ERROR:", line)
        return 1
    out = os.path.join(fixture_dir, "ground_truth", "manifest.json")
    with open(out, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=1)
        handle.write("\n")
    print(f"wrote {out}: {len(manifest['cases'])} cases, {len(manifest['decl_pins'])} pins, "
          f"{len(manifest['cross_repo_edges'])} cross-repo edges")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
