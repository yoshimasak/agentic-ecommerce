#!/usr/bin/env python3
"""Standalone gate for a fixture's ground truth (stdlib only).

Usage: uv run --python 3.12 python check_ground_truth.py <fixture-dir>

Checks, without importing graph_generator and without sharing code with
generate_manifest.py:
  1. ID bijection between ground_truth/cases.py and manifest.json.
  2. Snippet round trip: the snippet is on the manifest line, occurs once in
     the file, and the token occurrence sits at the manifest column (UTF-16).
  3. The (line, col, site_kind) is a site under the extractor's conventions,
     and no two cases share a (file, line, col, site_kind) site (the scorer
     matches records by it; a result_called site carries one case at most).
  4. Anchors: every in-fixture target and declaration pin names a def, class
     or lambda of its file at its def line, with the right kind.
  5. Unit truthfulness: manifests parse, unit keys are unique, every target's
     module and distribution follow from the unit layout, and every in-repo
     import (including literal importlib.import_module) is declared.
  6. Expectation schema per status; an external case names "stdlib" or a
     normalized distribution, a peer target (an external case's target)
     names its repo, and a resolved case's syntactic_target names exactly one
     declaration of the fixture (the scorer accepts it only then).
  7. XPR pairs: line pairs are byte-identical lines with different targets;
     file pairs are byte-identical files.
  8. qa_questions.json schema and subjects, oracle_entries.json schema.
  9. CROSS_REPO_EDGES endpoints exist, and the set equals the edges the
     peer-target cases imply (calls from the enclosing member, new and
     extends from the owning class, import from <module>).
Exit code 0 means no problem.
"""
from __future__ import annotations

import ast
import configparser
import importlib.util
import json
import os
import re
import sys
import tomllib

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_lib  # noqa: E402

STATUSES = ("resolved", "external", "builtin", "ambiguous", "dynamic", "unresolved")
TARGET_KINDS = ("method", "class", "module")
QA_TYPES = ("node_exists", "callees_of", "possibly_callees_of", "callers_of", "parents_of",
            "children_of", "methods_of", "class_file", "imports_of", "cross_dist_callees_of")
QA_MATCHES = ("equals", "exact_set", "contains_all", "count_at_least")
EDGE_TABLES = ("CrossRepoCalls", "CrossRepoRef")
REF_KINDS = ("import", "extends", "new")
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "ground_truth", "_wheels", "node_modules", "build",
             "dist", "bin", "vendor", "tmp", "logs"}
JAPANESE = re.compile(r"[぀-ヿ一-鿿]")
_SEP = re.compile(r"[-_.]+")


def normalize(name: str) -> str:
    return _SEP.sub("-", name).lower()


class Checker:
    def __init__(self, fixture_dir: str) -> None:
        self.root = os.path.abspath(fixture_dir)
        self.problems: list[str] = []
        self._sources: dict[str, str | None] = {}
        self._defs: dict[str, gt_lib.DefIndex] = {}
        self._sites: dict[str, gt_lib.SiteLocator] = {}

    def problem(self, text: str) -> None:
        self.problems.append(text)

    # ------------------------------------------------------------- files
    def source(self, rel: str) -> str | None:
        if rel not in self._sources:
            path = os.path.join(self.root, rel)
            self._sources[rel] = gt_lib.read_source(path) if os.path.isfile(path) else None
        return self._sources[rel]

    def defs(self, rel: str) -> gt_lib.DefIndex | None:
        if rel not in self._defs:
            text = self.source(rel)
            if text is None:
                return None
            self._defs[rel] = gt_lib.DefIndex(text, rel)
        return self._defs[rel]

    def sites(self, rel: str) -> gt_lib.SiteLocator | None:
        if rel not in self._sites:
            text = self.source(rel)
            if text is None:
                return None
            self._sites[rel] = gt_lib.SiteLocator(text, rel)
        return self._sites[rel]

    def py_files(self, base: str) -> list[str]:
        out = []
        top = os.path.join(self.root, base)
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(filenames):
                if name.endswith(".py"):
                    out.append(os.path.relpath(os.path.join(dirpath, name), self.root).replace(os.sep, "/"))
        return out

    # ------------------------------------------------------------- units
    def discover(self, repos: list[dict]) -> None:
        self.units: list[dict] = []
        for repo in repos:
            base = os.path.normpath(repo.get("dir") or ".").replace(os.sep, "/")
            base = "" if base == "." else base
            found = []
            top = os.path.join(self.root, base)
            for dirpath, dirnames, filenames in os.walk(top):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
                rel = os.path.relpath(dirpath, self.root).replace(os.sep, "/")
                rel = "" if rel == "." else rel
                unit = self.read_unit(rel, set(filenames))
                if unit is not None:
                    unit["repo"] = repo["name"]
                    found.append(unit)
            keys = [u["key"] for u in found]
            for key in sorted({k for k in keys if keys.count(k) > 1}):
                self.problem(f"unit key {key!r} is not unique in repo {repo['name']}")
            self.units.extend(found)
            self.repo_fallback(repo["name"], base, found)

    def repo_fallback(self, repo: str, base: str, found: list[dict]) -> None:
        for rel in self.py_files(base):
            if not any(rel.startswith(u["root"] + "/") or u["root"] == "" for u in found if u["repo"] == repo):
                self.units.append({"key": normalize(repo), "root": base, "repo": repo,
                                   "import_roots": [base], "deps": set(), "path_deps": set(),
                                   "is_repo_unit": True})
                return

    def read_unit(self, rel: str, files: set[str]) -> dict | None:
        path = os.path.join(self.root, rel)
        pyproject: dict = {}
        marker = None
        if "pyproject.toml" in files:
            try:
                with open(os.path.join(path, "pyproject.toml"), "rb") as handle:
                    pyproject = tomllib.load(handle)
            except tomllib.TOMLDecodeError as exc:
                self.problem(f"{rel}/pyproject.toml does not parse: {exc}")
            tool = pyproject.get("tool", {})
            if "project" in pyproject or "build-system" in pyproject or \
                    any(k in tool for k in ("poetry", "hatch", "pdm", "pixi")):
                marker = "pyproject"
        cfg = configparser.ConfigParser()
        if "setup.cfg" in files:
            try:
                cfg.read(os.path.join(path, "setup.cfg"), encoding="utf-8")
            except configparser.Error as exc:
                self.problem(f"{rel}/setup.cfg does not parse: {exc}")
            if marker is None and cfg.has_section("metadata"):
                marker = "setup.cfg"
        setup_name = None
        if "setup.py" in files:
            setup_name = self.setup_py_name(os.path.join(path, "setup.py"), rel)
            marker = marker or "setup.py"
        env_files = [n for n in ("environment.yml", "environment.yaml") if n in files]
        reqs = sorted(n for n in files if re.fullmatch(r"requirements.*\.txt", n))
        for name in ("Pipfile", "pixi.toml"):
            if marker is None and name in files:
                marker = name
        if marker is None and env_files:
            marker = env_files[0]
        if marker is None and reqs:
            marker = reqs[0]
        if marker is None:
            return None
        tool = pyproject.get("tool", {})
        name = (pyproject.get("project", {}).get("name") or tool.get("poetry", {}).get("name")
                or (cfg.get("metadata", "name", fallback=None) if cfg.has_section("metadata") else None)
                or setup_name or os.path.basename(path))
        deps: set[str] = set()
        path_deps: set[str] = set()
        self.collect_deps(rel, path, files, pyproject, cfg, env_files, reqs, deps, path_deps)
        return {"key": normalize(name), "name": name, "root": rel, "marker": marker,
                "import_roots": self.import_roots(rel, path, pyproject, cfg),
                "deps": deps, "path_deps": path_deps, "is_repo_unit": False}

    def setup_py_name(self, path: str, rel: str) -> str | None:
        try:
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
        except SyntaxError as exc:
            self.problem(f"{rel}/setup.py does not parse: {exc}")
            return None
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "setup":
                for kw in node.keywords:
                    if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        return kw.value.value
        return None

    def import_roots(self, rel: str, path: str, pyproject: dict, cfg: configparser.ConfigParser) -> list[str]:
        tool = pyproject.get("tool", {})
        backend = pyproject.get("build-system", {}).get("build-backend", "")
        found: list[str] = []
        setuptools = tool.get("setuptools", {})
        packages = setuptools.get("packages")
        if isinstance(packages, dict):
            found += list(packages.get("find", {}).get("where", []))
        if "" in setuptools.get("package-dir", {}):
            found.append(setuptools["package-dir"][""])
        if cfg.has_section("options"):
            raw = cfg.get("options", "package_dir", fallback="")
            match = re.search(r"^\s*=\s*(\S+)", raw, re.M)
            if match:
                found.append(match.group(1))
        if cfg.has_section("options.packages.find"):
            found += cfg.get("options.packages.find", "where", fallback="").split()
        for package in tool.get("hatch", {}).get("build", {}).get("targets", {}).get("wheel", {}).get("packages", []):
            found.append(os.path.dirname(package.rstrip("/")) or ".")
        for package in tool.get("poetry", {}).get("packages", []):
            found.append(package.get("from", "."))
        if tool.get("pdm", {}).get("build", {}).get("package-dir"):
            found.append(tool["pdm"]["build"]["package-dir"])
        if backend == "uv_build":
            found.append(tool.get("uv", {}).get("build-backend", {}).get("module-root", "src"))
        if backend.startswith("flit_core"):
            module = tool.get("flit", {}).get("module", {}).get("name") or pyproject.get("project", {}).get("name", "")
            first = module.replace("-", "_").split(".")[0]
            found.append("src" if os.path.isdir(os.path.join(path, "src", first)) else ".")
        if not found:
            src = os.path.join(path, "src")
            found.append("src" if os.path.isdir(src) and any(
                n.endswith(".py") or os.path.isdir(os.path.join(src, n)) for n in os.listdir(src)) else ".")
        out = []
        for item in found:
            joined = os.path.normpath(os.path.join(rel, item)).replace(os.sep, "/")
            joined = "" if joined == "." else joined
            if joined not in out:
                out.append(joined)
        return sorted(out, key=lambda r: -r.count("/"))

    def collect_deps(self, rel, path, files, pyproject, cfg, env_files, reqs, deps, path_deps) -> None:
        def add(spec: str) -> None:
            spec = spec.strip()
            if not spec or spec.startswith("#"):
                return
            if spec.startswith("-e ") or spec.startswith("--editable "):
                add_path(spec.split(None, 1)[1])
                return
            if spec.startswith("-r "):
                read_requirements(os.path.join(path, spec.split(None, 1)[1]))
                return
            if spec.startswith(("file:", "./", "../", "/")):
                add_path(spec[5:] if spec.startswith("file:") else spec)
                return
            match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", spec)
            if match:
                deps.add(normalize(match.group(0)))

        def add_path(target: str) -> None:
            full = os.path.normpath(os.path.join(path, target))
            path_deps.add(os.path.relpath(full, self.root).replace(os.sep, "/"))

        def read_requirements(file: str) -> None:
            if os.path.isfile(file):
                with open(file, encoding="utf-8") as handle:
                    for line in handle:
                        add(line.split("#", 1)[0])

        project = pyproject.get("project", {})
        for spec in project.get("dependencies", []):
            add(spec)
        for group in project.get("optional-dependencies", {}).values():
            for spec in group:
                add(spec)
        tool = pyproject.get("tool", {})
        tables = [tool.get("poetry", {}).get("dependencies", {}),
                  tool.get("pixi", {}).get("pypi-dependencies", {})]
        for table in tables:
            for key, value in table.items():
                if key == "python":
                    continue
                if isinstance(value, dict) and "path" in value:
                    add_path(value["path"])
                deps.add(normalize(key))
        if cfg.has_section("options"):
            for line in cfg.get("options", "install_requires", fallback="").splitlines():
                add(line)
        if "Pipfile" in files:
            try:
                with open(os.path.join(path, "Pipfile"), "rb") as handle:
                    pipfile = tomllib.load(handle)
            except tomllib.TOMLDecodeError as exc:
                self.problem(f"{rel}/Pipfile does not parse: {exc}")
                pipfile = {}
            for section in ("packages", "dev-packages"):
                for key, value in pipfile.get(section, {}).items():
                    if isinstance(value, dict) and "path" in value:
                        add_path(value["path"])
                    deps.add(normalize(key))
        for name in env_files:
            env = read_environment_yml(os.path.join(path, name))
            if env is None:
                self.problem(f"{rel}/{name} does not parse")
                continue
            for spec in env["pip"]:
                add(spec)
        for name in reqs:
            read_requirements(os.path.join(path, name))

    def unit_of(self, rel: str) -> dict | None:
        best = None
        for unit in self.units:
            if unit.get("is_repo_unit"):
                continue
            root = unit["root"]
            if root == "" or rel.startswith(root + "/"):
                if best is None or len(root) > len(best["root"]):
                    best = unit
        if best is None:
            for unit in self.units:
                if unit.get("is_repo_unit") and (unit["root"] == "" or rel.startswith(unit["root"] + "/")):
                    return unit
        return best

    def module_of(self, rel: str) -> str:
        unit = self.unit_of(rel)
        for root in unit["import_roots"] if unit else []:
            prefix = root + "/" if root else ""
            if rel.startswith(prefix):
                parts = rel[len(prefix):][:-3].split("/")
                if parts[-1] == "__init__":
                    parts = parts[:-1]
                return ".".join(parts)
        return os.path.basename(rel)[:-3]

    def providers(self, module: str, repo: str) -> list[dict]:
        """Units whose import roots hold `module` as a file or regular package."""
        parts = module.split(".")
        out = []
        for unit in self.units:
            if unit["repo"] != repo:
                continue
            for root in unit["import_roots"]:
                base = os.path.join(self.root, root, *parts)
                if os.path.isfile(base + ".py") or os.path.isfile(os.path.join(base, "__init__.py")):
                    out.append(unit)
                    break
        return out

    def declared(self, unit: dict, other: dict) -> bool:
        return other["key"] in unit["deps"] or other["root"] in unit["path_deps"]

    def check_units(self) -> None:
        for unit in self.units:
            for root in unit["import_roots"]:
                if not os.path.isdir(os.path.join(self.root, root)):
                    self.problem(f"unit {unit['key']}: import root {root!r} is not a directory")
        for unit in self.units:
            base = unit["root"]
            for rel in self.py_files(base):
                if self.unit_of(rel) is not unit:
                    continue
                for module in self.imported_modules(rel):
                    found = self.providers(module, unit["repo"])
                    if not found or any(other is unit or self.declared(unit, other) for other in found):
                        continue
                    self.problem(f"{rel}: imports {module} from unit(s) "
                                 f"{sorted(o['key'] for o in found)} that unit {unit['key']} does not declare")

    def imported_modules(self, rel: str) -> list[str]:
        try:
            tree = ast.parse(self.source(rel) or "")
        except SyntaxError:
            return []
        out = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                out += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                out.append(node.module)
                out += [node.module + "." + alias.name for alias in node.names if alias.name != "*"]
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "import_module" and node.args \
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                out.append(node.args[0].value)
        return out

    # ------------------------------------------------------------- cases
    def check_target(self, owner: str, target: dict) -> None:
        for key in ("fq", "distribution", "kind", "file", "module", "qualname", "line"):
            if key not in target:
                self.problem(f"{owner}: target lacks {key!r}: {target}")
                return
        if target["kind"] not in TARGET_KINDS:
            self.problem(f"{owner}: bad target kind {target['kind']!r}")
        rel = target["file"]
        if self.source(rel) is None:
            self.problem(f"{owner}: target file missing: {rel}")
            return
        expect_fq = target["module"] + ("." + target["qualname"] if target["qualname"] else "")
        if expect_fq != target["fq"]:
            self.problem(f"{owner}: fq {target['fq']} != module + qualname {expect_fq}")
        module = self.module_of(rel)
        if module != target["module"]:
            self.problem(f"{owner}: {rel} is module {module!r} under its unit's import roots, "
                         f"target says {target['module']!r}")
        unit = self.unit_of(rel)
        if unit is not None and target.get("distribution") not in (None, "-") \
                and normalize(target["distribution"]) != unit["key"]:
            self.problem(f"{owner}: {rel} belongs to unit {unit['key']}, target says {target['distribution']}")
        if "repo" in target and unit is not None and target["repo"] != unit["repo"]:
            self.problem(f"{owner}: {rel} is in repo {unit['repo']}, target says {target['repo']}")
        if target["kind"] == "module" or target["qualname"] == "<module>":
            return
        index = self.defs(rel)
        entries = index.defs.get(target["qualname"]) if index else None
        if not entries:
            self.problem(f"{owner}: {target['qualname']} is not defined in {rel}")
            return
        kinds = {k for k, _, _ in entries}
        if (target["kind"] == "class") != ("class" in kinds):
            self.problem(f"{owner}: {target['qualname']} kind {sorted(kinds)} != {target['kind']}")
        if target["line"] not in {line for _, line, _ in entries}:
            self.problem(f"{owner}: line {target['line']} is not a def line of {target['qualname']}")
            return
        text = gt_lib.split_lines(self.source(rel))[target["line"] - 1]
        name = target["qualname"].rsplit(".", 1)[-1].split("{", 1)[0]
        if name.startswith("<lambda@"):
            ok = "lambda" in text
        else:
            ok = re.search(r"\b(def|class)\s+" + re.escape(name) + r"\b", text) is not None
        if not ok:
            self.problem(f"{owner}: anchor line {rel}:{target['line']} does not define {name}")

    def check_case(self, case: dict) -> None:
        cid = case.get("id", "?")
        for key in ("id", "category", "file", "snippet", "token", "occurrence", "site_kind",
                    "expect", "why", "line", "col"):
            if key not in case:
                self.problem(f"{cid}: missing {key!r}")
                return
        if not cid.startswith(case["category"] + "-"):
            self.problem(f"{cid}: id prefix does not match category {case['category']}")
        if case["site_kind"] not in gt_lib.SITE_KINDS:
            self.problem(f"{cid}: bad site_kind {case['site_kind']!r}")
        text = self.source(case["file"])
        if text is None:
            self.problem(f"{cid}: file missing: {case['file']}")
            return
        lines = gt_lib.split_lines(text)
        if not 1 <= case["line"] <= len(lines):
            self.problem(f"{cid}: line {case['line']} out of range")
            return
        line = lines[case["line"] - 1]
        count = sum(l.count(case["snippet"]) for l in lines)
        if count != 1:
            self.problem(f"{cid}: snippet occurs {count} times: {case['snippet']!r}")
        if case["snippet"] not in line:
            self.problem(f"{cid}: snippet not on line {case['line']}")
            return
        start = line.index(case["snippet"])
        token = case["token"]
        positions, at = [], 0
        while True:
            found = case["snippet"].find(token, at)
            if found < 0:
                break
            before = case["snippet"][found - 1] if found else ""
            after_index = found + len(token)
            after = case["snippet"][after_index] if after_index < len(case["snippet"]) else ""
            if not token.isidentifier() or not (before.isalnum() or before == "_" or after.isalnum() or after == "_"):
                positions.append(found)
            at = found + 1
        if len(positions) < case["occurrence"]:
            self.problem(f"{cid}: token {token!r} occurrence {case['occurrence']} not in snippet")
            return
        col = gt_lib.utf16_len(line[: start + positions[case["occurrence"] - 1]])
        if col != case["col"]:
            self.problem(f"{cid}: column {case['col']} but token is at UTF-16 column {col}")
        locator = self.sites(case["file"])
        if locator is not None and locator.find(case["site_kind"], case["line"], case["col"]) is None:
            self.problem(f"{cid}: no {case['site_kind']} site at {case['file']}:{case['line']}:{case['col']}")
        self.check_expect(cid, case["expect"])

    def check_expect(self, cid: str, expect: dict) -> None:
        status = expect.get("status")
        if status not in STATUSES:
            self.problem(f"{cid}: bad status {status!r}")
            return
        targets = expect.get("targets") or []
        candidates = expect.get("candidates") or []
        for slot in ("targets", "candidates", "runtime_targets"):
            for target in expect.get(slot) or []:
                self.check_target(f"{cid} {slot}", target)
        if expect.get("static_target"):
            self.check_target(f"{cid} static_target", expect["static_target"])
            if status != "resolved":
                self.problem(f"{cid}: static_target only belongs to resolved cases")
        if status == "resolved" and not targets:
            self.problem(f"{cid}: resolved case without targets")
        if status == "ambiguous" and (targets or not candidates):
            self.problem(f"{cid}: ambiguous case needs candidates and no targets")
        syntactic = expect.get("syntactic_target")
        if syntactic and status == "resolved":
            found = len(self.fq_index().get(syntactic, []))
            if found != 1:
                self.problem(f"{cid}: syntactic_target {syntactic} names {found} declarations in the fixture")
        if status == "external":
            dist = (expect.get("external") or {}).get("dist")
            if not isinstance(dist, str) or not dist or (dist != "stdlib" and dist != normalize(dist)):
                self.problem(f"{cid}: external.dist must be 'stdlib' or a normalized distribution name, not {dist!r}")
            if candidates:
                self.problem(f"{cid}: external case with candidates")
            for target in targets:
                if "repo" not in target:
                    self.problem(f"{cid}: peer target {target.get('fq')} lacks 'repo'")
        elif expect.get("external"):
            self.problem(f"{cid}: external block on a {status} case")
        if status in ("builtin", "dynamic", "unresolved") and (targets or candidates):
            self.problem(f"{cid}: {status} case must have no targets or candidates")

    # ------------------------------------------------------------- extras
    def check_xpr(self, pairs: list[dict], cases: dict[str, dict]) -> None:
        for pair in pairs:
            if pair.get("kind") == "line":
                ids = pair.get("cases", [])
                found = [cases.get(i) for i in ids]
                if len(ids) < 2 or not all(found):
                    self.problem(f"XPR pair {ids}: unknown case ids")
                    continue
                texts = {gt_lib.split_lines(self.source(c["file"]) or "")[c["line"] - 1] for c in found}
                if len(texts) != 1:
                    self.problem(f"XPR pair {ids}: lines are not byte-identical")
                outcomes = {json.dumps([(t["fq"], t["file"]) for t in c["expect"].get("targets", [])])
                            for c in found}
                if len(outcomes) != len(found):
                    self.problem(f"XPR pair {ids}: targets do not diverge")
            elif pair.get("kind") == "file":
                files = pair.get("files", [])
                blobs = []
                for rel in files:
                    path = os.path.join(self.root, rel)
                    if not os.path.isfile(path):
                        self.problem(f"XPR file pair: missing {rel}")
                        continue
                    with open(path, "rb") as handle:
                        blobs.append(handle.read())
                if len(files) < 2 or len(set(blobs)) != 1:
                    self.problem(f"XPR file pair {files}: files are not byte-identical")
            else:
                self.problem(f"XPR pair with unknown kind: {pair}")

    def fq_index(self) -> dict[str, list[tuple[str, str, set[str]]]]:
        index: dict[str, list[tuple[str, str, set[str]]]] = {}
        for unit in self.units:
            for rel in self.py_files(unit["root"]):
                if self.unit_of(rel) is not unit:
                    continue
                module = self.module_of(rel)
                defs = self.defs(rel)
                for qual, entries in (defs.defs.items() if defs else []):
                    index.setdefault(module + "." + qual, []).append((rel, qual, {k for k, _, _ in entries}))
        return index

    def check_qa(self, path: str, fixture: str) -> int:
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            self.problem(f"qa_questions.json: {exc}")
            return 0
        if data.get("version") != 1 or data.get("fixture") != fixture or data.get("language") != "ja":
            self.problem("qa_questions.json: version/fixture/language header is wrong")
        index = self.fq_index()
        seen = set()
        questions = data.get("questions", [])
        for q in questions:
            qid = q.get("id", "?")
            if qid in seen:
                self.problem(f"{qid}: duplicate question id")
            seen.add(qid)
            if not JAPANESE.search(q.get("question", "")):
                self.problem(f"{qid}: question is not Japanese")
            check = q.get("check", {})
            ctype, subject = check.get("type"), check.get("subject", "")
            if ctype not in QA_TYPES:
                self.problem(f"{qid}: bad check type {ctype!r}")
                continue
            if q.get("match") not in QA_MATCHES:
                self.problem(f"{qid}: bad match {q.get('match')!r}")
            expected = q.get("expected")
            if not isinstance(expected, list):
                self.problem(f"{qid}: expected must be a list")
                continue
            if q.get("match") == "count_at_least":
                if len(expected) != 1 or not isinstance(expected[0], int):
                    self.problem(f"{qid}: count_at_least expects [<int>]")
                expected = []
            if ctype == "imports_of":
                if self.source(subject) is None:
                    self.problem(f"{qid}: subject file missing: {subject}")
                for rel in expected:
                    if self.source(rel) is None:
                        self.problem(f"{qid}: expected file missing: {rel}")
                continue
            hits = index.get(subject, [])
            if len(hits) != 1:
                self.problem(f"{qid}: subject {subject} resolves to {len(hits)} declarations")
                continue
            rel, qual, kinds = hits[0]
            wants_class = ctype in ("parents_of", "children_of", "methods_of", "class_file")
            if wants_class and "class" not in kinds:
                self.problem(f"{qid}: subject {subject} is not a class")
            if ctype in ("callees_of", "possibly_callees_of", "callers_of", "cross_dist_callees_of") \
                    and "class" in kinds:
                self.problem(f"{qid}: subject {subject} is a class, not a function")
            if ctype == "class_file":
                if expected != [rel]:
                    self.problem(f"{qid}: class file is {rel}, expected {expected}")
            elif ctype == "methods_of":
                members = {q2.split(".")[-1].split("{")[0] for q2 in self.defs(rel).defs
                           if q2.startswith(qual + ".") and "<locals>" not in q2[len(qual) + 1:]
                           and q2.count(".") == qual.count(".") + 1}
                if set(expected) != members:
                    self.problem(f"{qid}: methods of {subject} are {sorted(members)}, expected {expected}")
            elif ctype == "node_exists":
                if expected not in (["exists"], ["missing"]):
                    self.problem(f"{qid}: node_exists expects ['exists'] or ['missing']")
            else:
                for fq in expected:
                    found = index.get(fq, [])
                    if len(found) != 1:
                        self.problem(f"{qid}: expected {fq} resolves to {len(found)} declarations")
        return len(questions)

    def check_entries(self, path: str, cases: list[dict]) -> int:
        try:
            with open(path, encoding="utf-8") as handle:
                entries = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            self.problem(f"oracle_entries.json: {exc}")
            return 0
        ids = set()
        for entry in entries:
            eid = entry.get("id", "?")
            if eid in ids:
                self.problem(f"oracle entry {eid}: duplicate id")
            ids.add(eid)
            for key in ("id", "repo", "cwd", "argv", "pythonpath"):
                if key not in entry:
                    self.problem(f"oracle entry {eid}: missing {key!r}")
            cwd = os.path.join(self.root, entry.get("cwd", ""))
            if not os.path.isdir(cwd):
                self.problem(f"oracle entry {eid}: cwd missing: {entry.get('cwd')}")
            for key in ("pythonpath", "sitepath"):
                for item in entry.get(key, []):
                    if not os.path.isdir(os.path.join(self.root, item)):
                        self.problem(f"oracle entry {eid}: {key} dir missing: {item}")
            argv = entry.get("argv", [])
            if not argv:
                self.problem(f"oracle entry {eid}: empty argv")
            elif argv[0] != "-m" and not os.path.isfile(os.path.join(cwd, argv[0])):
                self.problem(f"oracle entry {eid}: script missing: {argv[0]}")
        for case in cases:
            if case.get("entry") is not None and case["entry"] not in ids:
                self.problem(f"{case['id']}: unknown oracle entry {case['entry']!r}")
        return len(entries)

    def scope_at(self, rel: str, line: int) -> tuple[str, str]:
        """(member qualname, owning class qualname) of the code on `line`; "<module>" at top level."""
        tree = gt_lib.parse_source(self.source(rel) or "", rel)
        member, owner = "<module>", "<module>"

        def walk(body: list, prefix: str, in_function: bool, cls: str) -> None:
            nonlocal member, owner
            for node in body:
                if not hasattr(node, "end_lineno") or not node.lineno <= line <= node.end_lineno:
                    continue
                if isinstance(node, ast.ClassDef):
                    qual = prefix + node.name
                    owner = qual if not in_function else cls
                    walk(node.body, qual + ".", in_function, owner)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = prefix + node.name + gt_lib.accessor_suffix(node)
                    if line < node.body[0].lineno:
                        return
                    member = qual
                    walk(node.body, prefix + node.name + ".<locals>.", True, cls)
                else:
                    walk([c for c in ast.iter_child_nodes(node) if isinstance(c, ast.stmt)], prefix, in_function, cls)
            return

        walk(tree.body, "", False, "<module>")
        return member, owner

    def derived_edges(self, cases: list[dict], repos: list[dict]) -> set[tuple]:
        dirs = {r["name"]: os.path.normpath(r.get("dir") or ".").replace(os.sep, "/") for r in repos}

        def ref(path: str) -> tuple[str, str] | None:
            for name, base in dirs.items():
                if path.startswith(base + "/"):
                    return name, path[len(base) + 1:]
            return None

        out = set()
        for case in cases:
            expect = case["expect"]
            if expect["status"] != "external":
                continue
            src = ref(case["file"])
            for target in expect.get("targets") or []:
                dst = ref(target["file"])
                if src is None or dst is None or src[0] == dst[0]:
                    continue
                member, owner = self.scope_at(case["file"], case["line"])
                tq = target["qualname"] or "<module>"
                if case["site_kind"] == "import":
                    out.add(("CrossRepoRef", "import", f"{src[0]}:{src[1]}:<module>", f"{dst[0]}:{dst[1]}:<module>"))
                elif case["site_kind"] == "base":
                    out.add(("CrossRepoRef", "extends", f"{src[0]}:{src[1]}:{owner}", f"{dst[0]}:{dst[1]}:{tq}"))
                elif target["kind"] == "class":
                    out.add(("CrossRepoRef", "new", f"{src[0]}:{src[1]}:{owner}", f"{dst[0]}:{dst[1]}:{tq}"))
                else:
                    out.add(("CrossRepoCalls", None, f"{src[0]}:{src[1]}:{member}", f"{dst[0]}:{dst[1]}:{tq}"))
        return out

    def check_edges(self, edges: list[dict], repos: list[dict], cases: list[dict] | None = None) -> None:
        dirs = {r["name"]: (os.path.normpath(r.get("dir") or ".")) for r in repos}
        if cases is not None:
            given = {(e.get("table"), e.get("kind"), e.get("source"), e.get("target")) for e in edges}
            derived = self.derived_edges(cases, repos)
            for edge in sorted(derived - given, key=str):
                self.problem(f"CROSS_REPO_EDGES lacks an edge implied by the peer cases: {edge}")
            for edge in sorted(given - derived, key=str):
                self.problem(f"CROSS_REPO_EDGES has an edge no peer case implies: {edge}")
        for edge in edges:
            if edge.get("table") not in EDGE_TABLES:
                self.problem(f"cross-repo edge with bad table: {edge}")
            if edge.get("table") == "CrossRepoRef" and edge.get("kind") not in REF_KINDS:
                self.problem(f"CrossRepoRef with bad kind: {edge}")
            for end in ("source", "target"):
                parts = str(edge.get(end, "")).split(":", 2)
                if len(parts) != 3 or parts[0] not in dirs:
                    self.problem(f"cross-repo edge {end} is not <repo>:<relpath>:<qualname>: {edge}")
                    continue
                rel = os.path.normpath(os.path.join(dirs[parts[0]], parts[1])).replace(os.sep, "/")
                if parts[2] == "<module>":
                    if self.source(rel) is None:
                        self.problem(f"cross-repo edge {end} file missing: {rel}")
                    continue
                index = self.defs(rel)
                if index is None or parts[2] not in index.defs:
                    self.problem(f"cross-repo edge {end} not defined: {edge[end]}")

    # ------------------------------------------------------------- main
    def run(self) -> int:
        manifest_path = os.path.join(self.root, "ground_truth", "manifest.json")
        try:
            with open(manifest_path, encoding="utf-8") as handle:
                manifest = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"MISMATCH: manifest.json unreadable: {exc}")
            return 1
        fixture = os.path.basename(self.root)
        if manifest.get("version") != 1 or manifest.get("fixture") != fixture:
            self.problem("manifest.json: version or fixture name is wrong")
        if manifest.get("python_version") != "3.12" or manifest.get("platform") != "Linux":
            self.problem("manifest.json: python_version must be 3.12 and platform Linux")
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            "gt_cases_check", os.path.join(self.root, "ground_truth", "cases.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source_ids = [c["id"] for c in module.CASES]
        manifest_ids = [c["id"] for c in manifest.get("cases", [])]
        for cid in sorted({i for i in source_ids if source_ids.count(i) > 1}):
            self.problem(f"cases.py repeats id {cid}")
        for cid in sorted(set(source_ids) - set(manifest_ids)):
            self.problem(f"cases.py case {cid} is not in manifest.json (regenerate it)")
        for cid in sorted(set(manifest_ids) - set(source_ids)):
            self.problem(f"manifest.json case {cid} is not in cases.py")
        repos = manifest.get("repos") or [{"name": fixture, "dir": "."}]
        self.discover(repos)
        self.check_units()
        by_id = {}
        sites: dict[tuple, str] = {}
        for case in manifest.get("cases", []):
            self.check_case(case)
            by_id[case.get("id")] = case
            site = (case.get("file"), case.get("line"), case.get("col"), case.get("site_kind"))
            if site in sites:
                self.problem(f"{case.get('id')}: same site as {sites[site]} ({site[0]}:{site[1]}:{site[2]} {site[3]})")
            sites.setdefault(site, case.get("id"))
        pin_keys = {(p["fq"], p["file"]) for p in getattr(module, "DECL_PINS", [])}
        if pin_keys != {(p["fq"], p["file"]) for p in manifest.get("decl_pins", [])}:
            self.problem("decl_pins in manifest.json differ from cases.py (regenerate it)")
        for pin in manifest.get("decl_pins", []):
            self.check_target(f"pin {pin.get('fq')}", {"distribution": None, **pin})
        self.check_xpr(manifest.get("xpr_pairs", []), by_id)
        self.check_edges(manifest.get("cross_repo_edges", []), repos, manifest.get("cases", []))
        qa_path = os.path.join(self.root, "ground_truth", "qa_questions.json")
        questions = self.check_qa(qa_path, fixture) if os.path.isfile(qa_path) else 0
        entries_path = os.path.join(self.root, "ground_truth", "oracle_entries.json")
        entries = self.check_entries(entries_path, manifest.get("cases", [])) \
            if os.path.isfile(entries_path) else 0
        if self.problems:
            for text in self.problems:
                print("MISMATCH:", text)
            print(f"{len(self.problems)} problem(s)")
            return 1
        print(f"ground truth OK: {fixture}: {len(manifest_ids)} cases, "
              f"{len(manifest.get('decl_pins', []))} pins, {len(self.units)} units, "
              f"{questions} questions, {entries} oracle entries, "
              f"{len(manifest.get('cross_repo_edges', []))} cross-repo edges")
        return 0


def read_environment_yml(path: str) -> dict | None:
    """The few environment.yml keys the checker needs: name, dependencies, pip."""
    out: dict = {"name": None, "dependencies": [], "pip": []}
    section = None
    pip_indent = None
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return None
    for raw in lines:
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        top = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if indent == 0 and top:
            section = top.group(1)
            pip_indent = None
            if section == "name":
                out["name"] = top.group(2).strip() or None
            continue
        item = re.match(r"^\s*-\s*(.*)$", line)
        if section != "dependencies" or not item:
            if indent == 0:
                return None
            continue
        value = item.group(1).strip()
        if pip_indent is not None and indent > pip_indent:
            out["pip"].append(value)
            continue
        pip_indent = None
        if value == "pip:":
            pip_indent = indent
        else:
            out["dependencies"].append(value)
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_ground_truth.py <fixture-dir>", file=sys.stderr)
        return 2
    return Checker(argv[1]).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
