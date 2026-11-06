"""Units of a Python repo, found from files only (spec §3.1).

A unit is one distribution, or a loose project without metadata. Nothing here
runs project code: setup.py is parsed with ast and never executed, and no
package manager is called.
"""
from __future__ import annotations

import ast
import configparser
import glob
import json
import keyword
import os
import posixpath
import re
import tomllib
from dataclasses import replace
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import unquote, urlparse

import yaml

from .py_model import Unit, normalize_dist

_NAME = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")


# ---------------------------------------------------------------- file readers

def _read_toml(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _read_cfg(path: str) -> configparser.ConfigParser | None:
    if not os.path.isfile(path):
        return None
    cfg = configparser.ConfigParser(interpolation=None)
    try:
        cfg.read(path, encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError):
        return None
    return cfg


def _read_yaml(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f)
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def setup_py_literals(path: str) -> dict[str, Any]:
    """Literal keyword arguments of the setup(...) call in setup.py, read with ast.

    The file is parsed, never executed. Keywords whose value is not a literal
    are left out.
    """
    try:
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=path)
    except (OSError, SyntaxError, ValueError, UnicodeDecodeError):
        return {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else (
            func.attr if isinstance(func, ast.Attribute) else None)
        if name != "setup":
            continue
        out: dict[str, Any] = {}
        for kw in node.keywords:
            if kw.arg is None:
                continue
            try:
                out[kw.arg] = ast.literal_eval(kw.value)
            except (ValueError, SyntaxError, TypeError):
                continue
        return out
    return {}


def _environment_yml(unit_dir: str) -> str | None:
    for name in ("environment.yml", "environment.yaml"):
        p = os.path.join(unit_dir, name)
        if os.path.isfile(p):
            return p
    return None


# ---------------------------------------------------------------- dependencies

def _parse_requirement(text: str) -> dict | None:
    """PEP 508 string -> {"name", "spec", "marker", "url"}; None if it has no name."""
    req, _, marker = text.partition(";")
    m = _NAME.match(req)
    if not m:
        return None
    rest = req[m.end():].strip()
    if rest.startswith("["):
        rest = rest[rest.find("]") + 1:].strip() if "]" in rest else ""
    url = None
    if rest.startswith("@"):
        url, rest = rest[1:].strip(), ""
    spec = rest.strip().strip("()").replace(" ", "")
    return {"name": m.group(1), "spec": spec, "marker": marker.strip() or None, "url": url}


def _url_path(url: str, unit_dir: str) -> str | None:
    """Local filesystem path of a file: URL or a bare relative/absolute path, else None."""
    url = url.replace("${PROJECT_ROOT}", unit_dir.replace(os.sep, "/"))
    if url.startswith("file:"):
        path = unquote(urlparse(url).path) if url.startswith("file://") else unquote(url[5:])
        if url.startswith("file://"):
            path = "/" + path.lstrip("/")
        path = path.split("#", 1)[0]
    elif url.startswith((".", "/", os.sep)):
        path = url.split("#", 1)[0]
    else:
        return None
    return os.path.normpath(path if os.path.isabs(path) else os.path.join(unit_dir, path))


def _dep(name: str | None, spec: str, marker: str | None, style: str, path: str | None,
         source: str, url: str | None = None) -> dict:
    return {"name": name, "key": normalize_dist(name) if name else None, "spec": spec,
            "marker": marker, "style": style, "path": path, "url": url, "source": source}


def _pep508_deps(items: Any, unit_dir: str, source: str) -> list[dict]:
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, str):
            continue
        r = _parse_requirement(item)
        if r is None:
            continue
        path = _url_path(r["url"], unit_dir) if r["url"] else None
        url = r["url"] if r["url"] and path is None else None
        out.append(_dep(r["name"], r["spec"], r["marker"], "pep508", path, source, url))
    return out


def _table_deps(table: Any, unit_dir: str, style: str, source: str) -> list[dict]:
    """Poetry and Pipfile dependency tables: name -> "spec" | {version, path, markers, ...}."""
    out: list[dict] = []
    if not isinstance(table, dict):
        return out
    for name, val in table.items():
        if style == "poetry" and str(name).lower() == "python":
            continue
        for v in (val if isinstance(val, list) else [val]):
            if isinstance(v, str):
                out.append(_dep(str(name), v, None, style, None, source))
            elif isinstance(v, dict):
                path = v.get("path") or v.get("file")
                abs_path = os.path.normpath(os.path.join(unit_dir, str(path))) if path else None
                url = f"git+{v['git']}" if v.get("git") else (str(v["url"]) if v.get("url") else None)
                out.append(_dep(str(name), str(v.get("version", "")), v.get("markers"),
                                style, abs_path, source, url))
    return out


_OPTION = re.compile(r"(--requirement|--editable|--constraint|-r|-e|-c)\s*=?\s*(.*)$")


def _requirement_lines(lines: list[str], base_dir: str, unit_dir: str, source: str,
                       seen: set[str]) -> list[dict]:
    """Requirements-file lines (also a conda pip: list); -r is followed, -c and options skipped."""
    out: list[dict] = []
    for raw in lines:
        line = re.sub(r"(^|\s)#.*$", "", str(raw)).strip()
        if not line:
            continue
        opt = _OPTION.match(line)
        if opt and opt.group(1) in ("-r", "--requirement"):
            out += _requirements_file(os.path.join(base_dir, opt.group(2).strip()), unit_dir, seen)
            continue
        if opt and opt.group(1) in ("-c", "--constraint"):
            continue
        if opt:
            line = opt.group(2).strip()            # -e / --editable target
        elif line.startswith("-"):
            continue                               # -i, --index-url, --hash, ...
        line = re.split(r"\s+--?(?=[A-Za-z])", line, maxsplit=1)[0]   # per-line options (--hash)
        if "://" in line and not line.startswith("file:") and " @ " not in line:
            egg = re.search(r"#egg=([A-Za-z0-9._-]+)", line)
            if egg:                                # a VCS/URL line names its distribution by #egg=
                out.append(_dep(egg.group(1), "", None, "pep508", None, source, line))
            continue
        local = _url_path(line, base_dir)
        if local is not None:
            egg = re.search(r"#egg=([A-Za-z0-9._-]+)", line)
            out.append(_dep(egg.group(1) if egg else None, "", None, "pep508", local, source))
            continue
        r = _parse_requirement(line)
        if r is not None:
            rpath = _url_path(r["url"], base_dir) if r["url"] else None
            url = r["url"] if r["url"] and rpath is None else None
            out.append(_dep(r["name"], r["spec"], r["marker"], "pep508", rpath, source, url))
    return out


def _requirements_file(path: str, unit_dir: str, seen: set[str]) -> list[dict]:
    real = os.path.realpath(path)
    if real in seen or not os.path.isfile(path):
        return []
    seen.add(real)
    try:
        with open(path, encoding="utf-8") as f:
            text = re.sub(r"\\\r?\n", " ", f.read())
    except (OSError, UnicodeDecodeError):
        return []
    source = os.path.relpath(path, unit_dir).replace(os.sep, "/")
    return _requirement_lines(text.splitlines(), os.path.dirname(path), unit_dir, source, seen)


def _conda_deps(env_file: str, unit_dir: str) -> list[dict]:
    out: list[dict] = []
    for item in _read_yaml(env_file).get("dependencies", []) or []:
        if isinstance(item, dict):
            out += _requirement_lines(list(item.get("pip", []) or []), unit_dir, unit_dir,
                                      "conda-pip", set())
        elif isinstance(item, str):
            spec = item.split("::")[-1].strip()
            m = _NAME.match(spec)
            if m and m.group(1).lower() not in ("python", "pip"):
                out.append(_dep(m.group(1), spec[m.end():].strip(), None, "conda", None, "conda"))
    return out


def declared_requirements(unit_dir: str) -> list[dict]:
    """Every declared dependency of the unit at `unit_dir`, in file order.

    Each entry: {"name", "key", "spec", "marker", "style", "path", "url", "source"}.
    style is pep508|poetry|pipfile|conda; path is the absolute target of a
    path dependency, url a non-file URL (git+…, https://…); both else None;
    name is None for a nameless path line.
    """
    out: list[dict] = []
    pp = _read_toml(os.path.join(unit_dir, "pyproject.toml"))
    project = pp.get("project", {})
    tool = pp.get("tool", {})
    out += _pep508_deps(project.get("dependencies"), unit_dir, "project")
    for items in (project.get("optional-dependencies") or {}).values():
        out += _pep508_deps(items, unit_dir, "project")
    for items in (pp.get("dependency-groups") or {}).values():
        out += _pep508_deps(items, unit_dir, "dependency-groups")
    poetry = tool.get("poetry", {})
    out += _table_deps(poetry.get("dependencies"), unit_dir, "poetry", "poetry")
    out += _table_deps(poetry.get("dev-dependencies"), unit_dir, "poetry", "poetry")
    for group in (poetry.get("group") or {}).values():
        out += _table_deps(group.get("dependencies"), unit_dir, "poetry", "poetry")
    for items in (tool.get("pdm", {}).get("dev-dependencies") or {}).values():
        for item in items or []:
            if isinstance(item, str) and item.startswith(("-e ", "--editable ")):
                target = item.split(None, 1)[1]
                egg = re.search(r"#egg=([A-Za-z0-9._-]+)", target)
                local = _url_path(target, unit_dir)
                out.append(_dep(egg.group(1) if egg else None, "", None, "pep508", local, "pdm",
                                None if local else target))
            else:
                out += _pep508_deps([item], unit_dir, "pdm")
    for env in (tool.get("hatch", {}).get("envs") or {}).values():
        if isinstance(env, dict):
            out += _pep508_deps(env.get("dependencies"), unit_dir, "hatch")
            out += _pep508_deps(env.get("extra-dependencies"), unit_dir, "hatch")
    out += _pep508_deps(tool.get("uv", {}).get("dev-dependencies"), unit_dir, "uv")
    sources = {normalize_dist(str(k)): v for k, v in (tool.get("uv", {}).get("sources") or {}).items()}
    for d in out:
        src = sources.get(d["key"]) if d["key"] else None
        if isinstance(src, dict) and src.get("path") and not d["path"]:
            d["path"] = os.path.normpath(os.path.join(unit_dir, str(src["path"])))
    pipfile = _read_toml(os.path.join(unit_dir, "Pipfile"))
    out += _table_deps(pipfile.get("packages"), unit_dir, "pipfile", "Pipfile")
    out += _table_deps(pipfile.get("dev-packages"), unit_dir, "pipfile", "Pipfile")
    cfg = _read_cfg(os.path.join(unit_dir, "setup.cfg"))
    if cfg is not None:
        out += _pep508_deps(cfg.get("options", "install_requires", fallback="").splitlines(),
                            unit_dir, "setup.cfg")
        if cfg.has_section("options.extras_require"):
            for _, value in cfg.items("options.extras_require"):
                out += _pep508_deps(value.splitlines(), unit_dir, "setup.cfg")
    lits = setup_py_literals(os.path.join(unit_dir, "setup.py"))
    if isinstance(lits.get("install_requires"), (list, tuple)):
        out += _pep508_deps(list(lits["install_requires"]), unit_dir, "setup.py")
    if isinstance(lits.get("extras_require"), dict):
        for items in lits["extras_require"].values():
            if isinstance(items, (list, tuple)):
                out += _pep508_deps(list(items), unit_dir, "setup.py")
    seen: set[str] = set()
    for req in sorted(glob.glob(os.path.join(glob.escape(unit_dir), "requirements*.txt"))):
        out += _requirements_file(req, unit_dir, seen)
    env_file = _environment_yml(unit_dir)
    if env_file:
        out += _conda_deps(env_file, unit_dir)
    return out


LOCK_FILES: tuple[str, ...] = ("uv.lock", "poetry.lock", "pdm.lock", "Pipfile.lock")
_PROJECT_TOOLS = ("poetry", "hatch", "pdm", "pixi")


# ---------------------------------------------------------------- unit roots

def _is_unit_root(unit_dir: str) -> bool:
    pp_path = os.path.join(unit_dir, "pyproject.toml")
    pp = _read_toml(pp_path) if os.path.isfile(pp_path) else {}
    tool = pp.get("tool", {})
    if "workspace" in tool.get("uv", {}) and "project" not in pp:
        return False                      # a virtual uv workspace root is never a unit
    if "project" in pp or "build-system" in pp or any(t in tool for t in _PROJECT_TOOLS):
        return True
    cfg = _read_cfg(os.path.join(unit_dir, "setup.cfg"))
    if cfg is not None and cfg.has_section("metadata"):
        return True
    for name in ("setup.py", "Pipfile", "pixi.toml"):
        if os.path.isfile(os.path.join(unit_dir, name)):
            return True
    if _environment_yml(unit_dir):
        return True
    return bool(glob.glob(os.path.join(glob.escape(unit_dir), "requirements*.txt")))


def _contains(root: str, relpath: str) -> bool:
    return root == "" or relpath == root or relpath.startswith(root + "/")


def _depth_key(rel: str) -> tuple[int, str]:
    return (-(rel.count("/") + 1) if rel else 0, rel)


def _norm_rel(path: str) -> str:
    p = posixpath.normpath(path.replace("\\", "/")).strip("/")
    return "" if p in (".", "") else p


def _glob_match(path: str, pattern: str) -> bool:
    """Match a repo-relative POSIX path against a uv workspace glob ('*' stays in one segment)."""
    pat = [s for s in pattern.strip("/").split("/") if s not in ("", ".")]
    parts = [s for s in path.split("/") if s]

    def rec(i: int, j: int) -> bool:
        if i == len(pat):
            return j == len(parts)
        if pat[i] == "**":
            return any(rec(i + 1, k) for k in range(j, len(parts) + 1))
        return j < len(parts) and fnmatchcase(parts[j], pat[i]) and rec(i + 1, j + 1)

    return rec(0, 0)


def uv_workspace_root(unit_root: str, repo_root: str) -> str | None:
    """Repo-relative root of the uv workspace that lists `unit_root` as a member, else None."""
    if unit_root == "":
        return None
    parent = posixpath.dirname(unit_root)
    while True:
        pp = _read_toml(os.path.join(repo_root, parent, "pyproject.toml"))
        ws = pp.get("tool", {}).get("uv", {}).get("workspace")
        if isinstance(ws, dict):
            rel = unit_root[len(parent) + 1:] if parent else unit_root
            members = ws.get("members", []) or []
            excludes = ws.get("exclude", []) or []
            if any(_glob_match(rel, m) for m in members) and not any(
                    _glob_match(rel, x) for x in excludes):
                return parent
            return None
        if parent == "":
            return None
        parent = posixpath.dirname(parent)


def _import_roots(repo_root: str, root: str, pp: dict, cfg: configparser.ConfigParser | None,
                  owned: list[str]) -> tuple[str, ...]:
    """Import roots of the unit at `root`, deepest first (spec §3.1).

    Backend configuration first; else `<unit>/src` if it holds packages; else the unit root.
    """
    unit_dir = os.path.join(repo_root, root)
    found: list[str] = []
    for rel in _config_roots(unit_dir, pp, cfg):
        r = _norm_rel(posixpath.join(root, _norm_rel(rel))) if rel else root
        if os.path.isdir(os.path.join(repo_root, r)) and r not in found:
            found.append(r)
    if not found:
        src = posixpath.join(root, "src") if root else "src"
        holds = any(f.startswith(src + "/") for f in owned)
        if holds and not os.path.isfile(os.path.join(repo_root, src, "__init__.py")):
            found = [src]
        else:
            found = [root]
    return tuple(sorted(found, key=_depth_key))


# ---------------------------------------------------------------- one unit

def _requires_python(unit_dir: str, pp: dict, cfg: configparser.ConfigParser | None,
                     lits: dict) -> str | None:
    rp = pp.get("project", {}).get("requires-python")
    if not rp:
        py = pp.get("tool", {}).get("poetry", {}).get("dependencies", {}).get("python")
        rp = py if isinstance(py, str) else None
    if not rp and cfg is not None:
        rp = cfg.get("options", "python_requires", fallback=None)
    if not rp and isinstance(lits.get("python_requires"), str):
        rp = lits["python_requires"]
    if not rp:
        req = _read_toml(os.path.join(unit_dir, "Pipfile")).get("requires", {})
        rp = req.get("python_full_version") or req.get("python_version")
    if not rp:
        env_file = _environment_yml(unit_dir)
        for item in (_read_yaml(env_file).get("dependencies", []) if env_file else []) or []:
            if isinstance(item, str) and re.match(r"(\w+::)?python\b(?!-)", item.strip()):
                rp = re.sub(r"^(\w+::)?python\s*=?", "", item.strip()) or None
                break
    return str(rp).strip() if rp else None


def _managers(unit_dir: str, pp: dict, ws_dir: str | None) -> tuple[str, ...]:
    tool = pp.get("tool", {})

    def has(name: str) -> bool:
        return os.path.isfile(os.path.join(unit_dir, name))

    found: list[str] = []
    if has("uv.lock") or (ws_dir is not None and os.path.isfile(os.path.join(ws_dir, "uv.lock"))):
        found.append("uv")
    if has("poetry.lock") or "poetry" in tool:
        found.append("poetry")
    if has("pdm.lock") or has(".pdm-python") or "pdm" in tool:
        found.append("pdm")
    if "hatch" in tool or has("hatch.toml"):
        found.append("hatch")
    if has("Pipfile"):
        found.append("pipenv")
    if _environment_yml(unit_dir):
        found.append("conda")
    if has("pixi.toml") or has("pixi.lock") or "pixi" in tool:
        found.append("pixi")
    if has("setup.py") or has("setup.cfg"):
        found.append("setuptools")
    if glob.glob(os.path.join(glob.escape(unit_dir), "requirements*.txt")):
        found.append("pip")
    return tuple(found) or ("none",)


def _lock_file(repo_root: str, root: str, ws_root: str | None) -> str | None:
    for name in LOCK_FILES:
        if os.path.isfile(os.path.join(repo_root, root, name)):
            return posixpath.join(root, name) if root else name
    if ws_root is not None and os.path.isfile(os.path.join(repo_root, ws_root, "uv.lock")):
        return posixpath.join(ws_root, "uv.lock") if ws_root else "uv.lock"
    return None


def _unit_at(repo_root: str, root: str, owned: list[str]) -> tuple[Unit, list[dict]]:
    unit_dir = os.path.join(repo_root, root) if root else repo_root
    pp = _read_toml(os.path.join(unit_dir, "pyproject.toml"))
    cfg = _read_cfg(os.path.join(unit_dir, "setup.cfg"))
    lits = setup_py_literals(os.path.join(unit_dir, "setup.py"))
    cfg_name = cfg.get("metadata", "name", fallback=None) if cfg is not None else None
    if cfg_name and cfg_name.startswith(("attr:", "file:")):
        cfg_name = None
    name = (pp.get("project", {}).get("name") or pp.get("tool", {}).get("poetry", {}).get("name")
            or cfg_name or (lits["name"] if isinstance(lits.get("name"), str) else None)
            or os.path.basename(os.path.normpath(unit_dir)))
    ws = uv_workspace_root(root, repo_root)
    ws_dir = os.path.join(repo_root, ws) if ws is not None else None
    project = pp.get("project", {})
    scripts = {**(project.get("scripts") or {}), **(project.get("gui-scripts") or {})}
    unit = Unit(
        key=normalize_dist(str(name)), display_name=str(name), root=root,
        managers=_managers(unit_dir, pp, ws_dir),
        import_roots=_import_roots(repo_root, root, pp, cfg, owned),
        requires_python=_requires_python(unit_dir, pp, cfg, lits),
        entry_points=tuple((str(k), str(v).split("[")[0].strip()) for k, v in scripts.items()),
        lock_file=_lock_file(repo_root, root, ws))
    return unit, declared_requirements(unit_dir)


def _owner_root(roots: list[str], relpath: str) -> str | None:
    best = None
    for r in roots:
        if _contains(r, relpath) and (best is None or len(r) > len(best)):
            best = r
    return best


# ---------------------------------------------------------------- public API

def read_units_manifest(path: str) -> dict:
    """Load a PY_ENV_UNITS manifest: {"units": [{"key", ...overrides}]} (spec §3.8)."""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if not isinstance(doc, dict) or not isinstance(doc.get("units"), list):
        raise ValueError(f"units manifest {path}: expected an object with a 'units' list")
    units = []
    for i, e in enumerate(doc["units"]):
        if not isinstance(e, dict) or not isinstance(e.get("key"), str) or not e["key"]:
            raise ValueError(f"units manifest {path}: units[{i}] needs a string 'key'")
        units.append({**e, "key": normalize_dist(e["key"])})
    return {**doc, "units": units}


def discover_units(repo_root: str, files: list[str], repo_name: str,
                   manifest: dict | None = None) -> list[Unit]:
    """Units of the repo, sorted by root (spec §3.1); `files` are repo-relative POSIX paths."""
    repo_root = os.path.abspath(repo_root)
    cands = {""}
    for f in files:
        d = posixpath.dirname(f)
        while d:
            cands.add(d)
            d = posixpath.dirname(d)
    roots = sorted(d for d in cands if _is_unit_root(os.path.join(repo_root, d)))
    owned: dict[str, list[str]] = {r: [] for r in roots}
    for f in files:
        r = _owner_root(roots, f)
        if r is not None:
            owned[r].append(f)
    built = [_unit_at(repo_root, r, owned[r]) for r in roots]
    units: list[Unit] = []
    reqs: dict[str, list[dict]] = {}
    base_of: dict[str, str] = {}               # unit key -> PEP 503 name it was derived from
    first_key: dict[str, str] = {}             # PEP 503 name -> key of the first unit with it
    for unit, deps in built:
        key = unit.key if unit.key not in first_key else f"{unit.key}@{unit.root or '.'}"
        first_key.setdefault(unit.key, key)
        base_of[key] = unit.key
        units.append(replace(unit, key=key))
        reqs[key] = deps
    by_root = {os.path.realpath(os.path.join(repo_root, u.root)): u.key for u in units}
    linked: list[Unit] = []
    for u in units:
        in_repo: list[str] = []
        third: set[str] = set()
        for d in reqs[u.key]:
            if d["path"]:
                k = by_root.get(os.path.realpath(d["path"]))
                if k and k != u.key and k not in in_repo:
                    in_repo.append(k)
                elif k is None and d["key"] and d["key"] != base_of[u.key]:
                    third.add(d["key"])            # e.g. a peer checkout (spec §7.2 rule 2)
                continue
            k = first_key.get(d["key"]) if d["key"] else None
            if k and k != u.key:
                if k not in in_repo:
                    in_repo.append(k)
            elif d["key"] and d["key"] != base_of[u.key]:
                third.add(d["key"])
        linked.append(replace(u, in_repo_deps=tuple(in_repo), declared_deps=tuple(sorted(third))))
    units = linked
    if manifest:
        units = _apply_manifest(repo_root, units, manifest, files)
    if any(_owner_root([u.root for u in units], f) is None for f in files):
        key = normalize_dist(repo_name)
        if key in {u.key for u in units}:
            key = f"{key}@."
        taken = [u.root for u in units]
        loose = [f for f in files if _owner_root(taken, f) is None]
        units.append(Unit(key=key, display_name=repo_name, root="", managers=("none",),
                          import_roots=_import_roots(repo_root, "", {}, None, loose),
                          is_repo_unit=True))
    return sorted(units, key=lambda u: (u.root, u.is_repo_unit))


def _apply_manifest(repo_root: str, units: list[Unit], manifest: dict,
                    files: list[str]) -> list[Unit]:
    out = list(units)
    for e in manifest.get("units", []):
        fields: dict[str, Any] = {}
        if "root" in e:
            fields["root"] = _norm_rel(str(e["root"]))
        if "display_name" in e:
            fields["display_name"] = str(e["display_name"])
        if "import_roots" in e:
            fields["import_roots"] = tuple(sorted({_norm_rel(str(r)) for r in e["import_roots"]},
                                                  key=_depth_key))
        if "in_repo_deps" in e:
            fields["in_repo_deps"] = tuple(normalize_dist(str(d)) for d in e["in_repo_deps"])
        idx = next((i for i, u in enumerate(out) if u.key == e["key"]), None)
        if idx is None:
            if "root" not in fields:
                raise ValueError(f"units manifest: new unit {e['key']!r} needs a 'root'")
            base, _ = _unit_at(repo_root, fields["root"],
                               [f for f in files if _contains(fields["root"], f)])
            out.append(replace(base, key=e["key"], **fields))
            continue
        unit = out[idx]
        if "root" in fields and "import_roots" not in fields and fields["root"] != unit.root:
            pp = _read_toml(os.path.join(repo_root, fields["root"], "pyproject.toml"))
            cfg = _read_cfg(os.path.join(repo_root, fields["root"], "setup.cfg"))
            fields["import_roots"] = _import_roots(
                repo_root, fields["root"], pp, cfg,
                [f for f in files if _contains(fields["root"], f)])
        out[idx] = replace(unit, **fields)
    return out


def assign_files(units: list[Unit], files: list[str]) -> dict[str, str]:
    """repo-relative file -> key of the deepest unit root holding it (the repo unit otherwise)."""
    real = [u for u in units if not u.is_repo_unit]
    fallback = next((u.key for u in units if u.is_repo_unit), None)
    out: dict[str, str] = {}
    for f in files:
        best = None
        for u in real:
            if _contains(u.root, f) and (best is None or len(u.root) > len(best.root)):
                best = u
        key = best.key if best else fallback
        if key is not None:
            out[f] = key
    return out


def dependency_closure(units: list[Unit]) -> dict[str, tuple[str, ...]]:
    """unit key -> transitive in-repo dependencies, breadth first, without the unit itself."""
    by_key = {u.key: u for u in units}
    out: dict[str, tuple[str, ...]] = {}
    for u in units:
        seen: list[str] = []
        queue = list(u.in_repo_deps)
        while queue:
            k = queue.pop(0)
            if k == u.key or k in seen or k not in by_key:
                continue
            seen.append(k)
            queue.extend(by_key[k].in_repo_deps)
        out[u.key] = tuple(seen)
    return out


# ---------------------------------------------------------------- import roots per backend

def _package_dir_root(key: str, value: str) -> str | None:
    value = _norm_rel(value)
    if key == "":
        return value
    tail = key.replace(".", "/")
    if value == tail:
        return ""
    if value.endswith("/" + tail):
        return value[: -len(tail) - 1]
    return None                            # a renamed package dir cannot be an import root


def _cfg_mapping(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _locate_top(unit_dir: str, names: list[str]) -> list[str]:
    out: list[str] = []
    for name in names:
        top = name.split(".")[0]
        if not top:
            continue
        for cand in ("src", ""):
            base = os.path.join(unit_dir, cand, top)
            if os.path.isdir(base) or os.path.isfile(base + ".py"):
                out.append(cand)
                break
    return out


def _config_roots(unit_dir: str, pp: dict, cfg: configparser.ConfigParser | None) -> list[str]:
    """Import roots (relative to the unit dir) declared by the build backend's config."""
    tool = pp.get("tool", {})
    backend = str(pp.get("build-system", {}).get("build-backend", "") or "")
    has_setup = cfg is not None or os.path.isfile(os.path.join(unit_dir, "setup.py"))
    out: list[str] = []
    if backend.startswith("setuptools") or (not backend and (has_setup or "setuptools" in tool)):
        st = tool.get("setuptools", {})
        pkgs = st.get("packages")
        if isinstance(pkgs, dict):
            out += [str(w) for w in pkgs.get("find", {}).get("where", []) or []]
        for k, v in (st.get("package-dir") or {}).items():
            r = _package_dir_root(str(k), str(v))
            if r is not None:
                out.append(r)
        if cfg is not None:
            for k, v in _cfg_mapping(cfg.get("options", "package_dir", fallback="")).items():
                r = _package_dir_root(k, v)
                if r is not None:
                    out.append(r)
            out += cfg.get("options.packages.find", "where", fallback="").split()
    elif backend.startswith("hatchling"):
        build = tool.get("hatch", {}).get("build", {})
        tables = (build.get("targets", {}).get("wheel", {}), build)
        for t in tables:
            if t.get("packages"):
                out += [posixpath.dirname(_norm_rel(str(p))) for p in t["packages"]]
                break
        for t in tables:
            src = t.get("sources")
            if isinstance(src, list):
                out += [str(s) for s in src]
            elif isinstance(src, dict):
                for k, v in src.items():
                    k, v = _norm_rel(str(k)), _norm_rel(str(v))
                    if v == "":
                        out.append(k)
                    elif posixpath.basename(k) == v:
                        out.append(posixpath.dirname(k))
            if src:
                break
    elif backend.startswith("poetry") or (not backend and "poetry" in tool):
        for e in tool.get("poetry", {}).get("packages", []) or []:
            if not isinstance(e, dict) or "include" not in e:
                continue
            fmt = e.get("format")
            fmts = fmt if isinstance(fmt, list) else ([fmt] if fmt else ["wheel"])
            if "wheel" in fmts:
                out.append(str(e.get("from", "")))
    elif backend.startswith("pdm"):
        pd = tool.get("pdm", {}).get("build", {}).get("package-dir")
        if pd is not None:
            out.append(str(pd))
    elif backend.startswith("uv_build"):
        out.append(str(tool.get("uv", {}).get("build-backend", {}).get("module-root", "src")))
    elif backend.startswith("flit"):
        mod = str(tool.get("flit", {}).get("module", {}).get("name")
                  or str(pp.get("project", {}).get("name", "")).replace("-", "_"))
        out += _locate_top(unit_dir, [mod])
    project = pp.get("project", {})
    names = list(project.get("import-names", []) or []) + list(
        project.get("import-namespaces", []) or [])
    out += _locate_top(unit_dir, [str(n).split(";")[0].strip() for n in names])
    return out


def module_name(relpath: str, unit: Unit) -> str | None:
    """Dotted module name of a .py file under one of the unit's import roots, else None."""
    if not relpath.endswith(".py"):
        return None
    for root in unit.import_roots:
        if not _contains(root, relpath) or relpath == root:
            continue
        rel = relpath[len(root) + 1:] if root else relpath
        parts = rel[:-3].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(p.isidentifier() and not keyword.iskeyword(p) for p in parts):
            return ".".join(parts)
        return None
    return None


def script_module_name(relpath: str) -> str:
    """A loose script's module name: its file stem."""
    return posixpath.splitext(posixpath.basename(relpath))[0]


def origin_of(relpath: str, unit: Unit) -> str:
    """package | script | test (spec §4.1)."""
    parts = relpath.split("/")
    base = parts[-1]
    if (any(p in ("tests", "test") for p in parts[:-1]) or base.startswith("test_")
            or base.endswith("_test.py") or base == "conftest.py"):
        return "test"
    return "script" if module_name(relpath, unit) is None else "package"
