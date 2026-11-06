"""Python environments of units, found and read from files only (spec §3.2–3.5).

No interpreter, package manager, setup.py or .pth line is ever run. Central
env directories of Poetry, Pipenv and Hatch are computed the way those tools
compute them (sources: poetry EnvManager.generate_env_name, pipenv
VenvLocator._get_virtualenv_hash, hatch Path.id + VirtualEnvironment).
"""
from __future__ import annotations

import ast
import base64
import csv
import glob
import hashlib
import importlib.util
import json
import os
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace

import yaml

from .py_model import UNITS_VERSION, Discovery, Dist, Env, Unit, normalize_dist
from .py_units import (
    _read_toml, assign_files, declared_requirements, discover_units, read_units_manifest,
    uv_workspace_root)

_VERSION = re.compile(r"(\d+)\.(\d+)")
_CONDA_PYTHON = re.compile(r"python-(\d+)\.(\d+)[^-]*-.+\.json")


def _vkey(version: str) -> tuple[int, int]:
    m = _VERSION.match(version.strip())
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _listdir(path: str) -> list[str]:
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def _read_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


# ---------------------------------------------------------------- reading an env

def env_python_version(prefix: str) -> str | None:
    """X.Y from pyvenv.cfg, conda-meta/python-*.json, a __pypackages__/X.Y dir, or lib/pythonX.Y."""
    cfg = os.path.join(prefix, "pyvenv.cfg")
    if os.path.isfile(cfg):
        try:
            with open(cfg, encoding="utf-8") as f:
                for line in f:
                    key, _, value = line.partition("=")
                    if key.strip().lower() in ("version", "version_info", "python-version"):
                        m = _VERSION.match(value.strip())
                        if m:
                            return f"{m.group(1)}.{m.group(2)}"
        except (OSError, UnicodeDecodeError):
            pass
    meta = os.path.join(prefix, "conda-meta")
    if os.path.isdir(meta):
        for name in sorted(os.listdir(meta)):
            m = _CONDA_PYTHON.fullmatch(name)
            if m:
                return f"{m.group(1)}.{m.group(2)}"
    base = os.path.basename(os.path.normpath(prefix))
    if os.path.basename(os.path.dirname(os.path.normpath(prefix))) == "__pypackages__":
        m = _VERSION.fullmatch(base)
        if m:
            return base
    found = [m for m in (re.fullmatch(r"python(\d+\.\d+)t?", n)
                         for n in _listdir(os.path.join(prefix, "lib"))) if m]
    if found:
        return max((m.group(1) for m in found), key=_vkey)
    return None


def _site_packages(prefix: str, version: str | None) -> list[str]:
    cands = sorted(glob.glob(os.path.join(glob.escape(prefix), "lib", "python3.*", "site-packages")),
                   key=lambda p: (os.path.basename(os.path.dirname(p)) != f"python{version}",
                                  [-x for x in _vkey(os.path.basename(os.path.dirname(p))[6:])]))
    out: list[str] = []
    for c in cands:
        r = os.path.realpath(c)
        if os.path.isdir(r) and r not in out:
            out.append(r)
    return out


def _cfg_value(prefix: str, key: str) -> str | None:
    try:
        with open(os.path.join(prefix, "pyvenv.cfg"), encoding="utf-8") as f:
            for line in f:
                k, _, v = line.partition("=")
                if k.strip().lower() == key:
                    return v.strip()
    except (OSError, UnicodeDecodeError):
        return None
    return None


def base_stdlib_dirs(env: Env) -> tuple[str, ...]:
    """Realpaths of the stdlib directory behind an env (spec §5.3 row 6); () without an interpreter.

    venvs name their base interpreter in pyvenv.cfg (base-prefix, else the parent of
    home); conda and pixi prefixes carry their own lib/pythonX.Y.
    """
    if env.kind in ("empty", "pep582") or not env.python_version:
        return ()
    bases: list[str] = []
    if env.kind in ("conda", "pixi"):
        bases.append(env.prefix)
    for key in ("base-prefix", "home"):
        value = _cfg_value(env.prefix, key)
        if value:
            bases.append(value if key == "base-prefix" else os.path.dirname(value))
    out: list[str] = []
    for base in bases:
        d = os.path.realpath(os.path.join(base, "lib", f"python{env.python_version}"))
        if os.path.isdir(d) and d not in out:
            out.append(d)
    return tuple(out)


# ---------------------------------------------------------------- editable installs

def _strip_name(path: str, name: str) -> str | None:
    """The directory above `name`'s components at the end of `path`, or None if they differ."""
    parts = name.split(".")
    comps = os.path.normpath(path).split(os.sep)
    if len(comps) > len(parts) and comps[-len(parts):] == parts:
        return os.sep.join(comps[:-len(parts)]) or os.sep
    return None


def _hook_roots(py_file: str) -> tuple[list[str], list[str]]:
    """(source roots, problems) of an editable finder: setuptools MAPPING/NAMESPACES, editables map_module.

    A mapping whose path does not end in the mapped name (a renamed package dir)
    cannot be offered as a root; it is reported as a problem instead.
    """
    try:
        with open(py_file, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=py_file)
    except (OSError, SyntaxError, ValueError, UnicodeDecodeError):
        return [], []
    roots: list[str] = []
    problems: list[str] = []
    for node in ast.walk(tree):
        target = value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        if isinstance(target, ast.Name) and target.id in ("MAPPING", "NAMESPACES"):
            try:
                lit = ast.literal_eval(value)
            except (ValueError, SyntaxError, TypeError):
                continue
            if isinstance(lit, dict):
                for name, v in lit.items():
                    for p in (v if isinstance(v, list) else [v]):
                        if not isinstance(name, str) or not isinstance(p, str):
                            continue
                        root = _strip_name(p, name)
                        if root is None:
                            problems.append(f"{target.id} maps {name!r} to {p!r}")
                        else:
                            roots.append(root)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "map_module" and len(node.args) == 2
                and all(isinstance(a, ast.Constant) and isinstance(a.value, str)
                        for a in node.args)):
            name, path = node.args[0].value, os.path.normpath(node.args[1].value)
            if os.path.basename(path) == "__init__.py":
                root = _strip_name(os.path.dirname(path), name)
            elif path.endswith(".py"):
                root = _strip_name(path[:-3], name)
            else:
                root = None
            if root is None:
                problems.append(f"map_module maps {name!r} to {path!r}")
            else:
                roots.append(root)
    return [os.path.realpath(r) for r in roots if os.path.isdir(r)], problems


def _pth_roots(sp: str, pth: str) -> tuple[list[str], list[str], list[str]]:
    """(path-line roots, import-hook roots, problems) of one .pth file; nothing is executed."""
    paths: list[str] = []
    hooks: list[str] = []
    problems: list[str] = []
    try:
        with open(pth, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return paths, hooks, problems
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("import ", "import\t")):
            m = re.match(r"import\s+([A-Za-z_][\w.]*)", line)
            found, issues = _hook_roots(os.path.join(sp, m.group(1) + ".py")) if m else ([], [])
            hooks += [r for r in found if r not in hooks]
            problems += [f"{os.path.basename(pth)}: {i}" for i in issues]
            if not found and not issues:
                problems.append(f"{os.path.basename(pth)}: cannot read the import hook {line!r}")
            continue
        p = line if os.path.isabs(line) else os.path.join(sp, line)
        if os.path.isdir(p):
            r = os.path.realpath(p)
            if r not in paths:
                paths.append(r)
    return paths, hooks, problems


def _scan_editables(sp: str) -> tuple[list[str], list[str]]:
    paths: list[str] = []
    hooks: list[str] = []
    for name in _listdir(sp):
        if name.endswith(".pth"):
            p, h, _ = _pth_roots(sp, os.path.join(sp, name))
            paths += [r for r in p if r not in paths]
            hooks += [r for r in h if r not in hooks]
    return paths, hooks


def editable_roots(site_packages_dir: str) -> list[str]:
    """Realpaths a site-packages dir adds through .pth path lines and editable import hooks.

    .pth files are read in sorted order, as site.py does; their lines are never run.
    """
    paths, hooks = _scan_editables(site_packages_dir)
    return paths + [h for h in hooks if h not in paths]


def read_env(prefix: str, *, kind: str, source: str, confidence: str = "high") -> Env:
    """Env for an existing prefix: version, site-packages and import-hook editable roots."""
    prefix = os.path.realpath(prefix)
    version = env_python_version(prefix)
    sps = _site_packages(prefix, version)
    extra: list[str] = []
    for sp in sps:
        for root in _scan_editables(sp)[1]:
            if root not in extra:
                extra.append(root)
    return Env(prefix=prefix, kind=kind, source=source, python_version=version,
               site_packages=tuple(sps), extra_paths=tuple(extra), confidence=confidence)


def _metadata_name(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.strip():
                    break
                if line.lower().startswith("name:"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        return None
    return None


def read_dists(env: Env) -> list[Dist]:
    """Installed distributions of an env from *.dist-info (METADATA, RECORD, direct_url.json)."""
    dirs = list(env.site_packages) + (list(env.extra_paths) if env.kind == "pep582" else [])
    out: list[Dist] = []
    for sp in dirs:
        for name in _listdir(sp):
            if not name.endswith(".dist-info"):
                continue
            info = os.path.join(sp, name)
            meta = _metadata_name(os.path.join(info, "METADATA")) or name.split("-")[0]
            files: set[str] = set()
            try:
                with open(os.path.join(info, "RECORD"), encoding="utf-8", newline="") as f:
                    for row in csv.reader(f):
                        if row and row[0]:
                            files.add(os.path.realpath(os.path.join(sp, row[0])))
            except (OSError, csv.Error, UnicodeDecodeError):
                pass
            roots: list[str] = []
            for f in sorted(files):
                if f.endswith(".pth") and os.path.dirname(f) == os.path.realpath(sp):
                    p, h, _ = _pth_roots(sp, f)
                    roots += [r for r in p + h if r not in roots]
            out.append(Dist(name=meta, key=normalize_dist(meta), files=frozenset(files),
                            direct_url=_read_json(os.path.join(info, "direct_url.json")),
                            editable_roots=tuple(roots)))
    return out


def make_empty_env(base_dir: str, python_version: str) -> Env:
    """<base_dir>/empty-env-<X.Y>: pyvenv.cfg + empty site-packages, no interpreter (spec §3.5)."""
    prefix = os.path.join(base_dir, f"empty-env-{python_version}")
    sp = os.path.join(prefix, "lib", f"python{python_version}", "site-packages")
    os.makedirs(sp, exist_ok=True)
    with open(os.path.join(prefix, "pyvenv.cfg"), "w", encoding="utf-8") as f:
        f.write(f"home = {os.path.join(os.path.realpath(prefix), 'bin')}\n"
                f"include-system-site-packages = false\nversion = {python_version}\n")
    return Env(prefix=os.path.realpath(prefix), kind="empty", source="empty",
               python_version=python_version, site_packages=(os.path.realpath(sp),))


# ---------------------------------------------------------------- central env formulas

def _b64_8(digest: bytes) -> str:
    return base64.urlsafe_b64encode(digest).decode()[:8]


def _poetry_base(project_name: str, project_dir: str) -> str:
    name = re.sub(r'[ $`!*@"\\\r\n\t]', "_", normalize_dist(project_name))[:42]
    cwd = os.path.normcase(os.path.realpath(project_dir))
    return f"{name}-{_b64_8(hashlib.sha256(cwd.encode('utf-8')).digest())}"


def poetry_venv_dir(project_name: str, project_dir: str, python_version: str,
                    venvs_path: str) -> str:
    """<venvs_path>/<name>-<hash8>-py<X.Y>, as Poetry's EnvManager names central envs."""
    return os.path.join(venvs_path, f"{_poetry_base(project_name, project_dir)}-py{python_version}")


def pipenv_venv_dir(project_dir: str, workon_home: str) -> str:
    """<workon_home>/<dir name>-<hash8>, hash over <realpath(dir)>/Pipfile.

    pipenv hashes the absolute path of the Pipfile it finds by walking up from
    os.getcwd(), which holds no symlinks; only the Pipfile itself may be a link.
    """
    real = os.path.realpath(project_dir)
    name = re.sub(r'[ &$`!*@"()\[\]\\\r\n\t]', "_", os.path.basename(real))[:42]
    digest = hashlib.sha256(os.path.join(real, "Pipfile").encode()).digest()[:6]
    return os.path.join(workon_home, f"{name}-{_b64_8(digest)}")


def hatch_venv_dir(project_name: str, project_dir: str, data_dir: str) -> str:
    """<data_dir>/env/virtual/<name>/<hash8>/<name> for Hatch's default environment."""
    name = normalize_dist(project_name)
    project_id = _b64_8(hashlib.sha256(os.path.realpath(project_dir).encode("utf-8")).digest())
    return os.path.join(data_dir, "env", "virtual", name, project_id, name)


# ---------------------------------------------------------------- interpreter detection

_CONDA_ROOTS = ("miniforge3", "miniconda3", "anaconda3", "mambaforge", "micromamba")


def _expand(path: str, home: str) -> str:
    if path == "~" or path.startswith("~/"):
        path = home + path[1:]
    return os.path.normpath(path)


def _is_venv(prefix: str) -> bool:
    return os.path.isfile(os.path.join(prefix, "pyvenv.cfg"))


def _is_conda(prefix: str) -> bool:
    return os.path.isdir(os.path.join(prefix, "conda-meta"))


def _build_backend(unit_dir: str) -> str:
    pp = _read_toml(os.path.join(unit_dir, "pyproject.toml"))
    return str(pp.get("build-system", {}).get("build-backend", "") or "")


def _workon_home(home: str, environ: Mapping[str, str]) -> str:
    if environ.get("WORKON_HOME"):
        return _expand(environ["WORKON_HOME"], home)
    return os.path.join(environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"),
                        "virtualenvs")


def _step_pdm_python(unit, unit_dir, repo_root, units, home, environ):
    f = os.path.join(unit_dir, ".pdm-python")
    if not os.path.isfile(f):
        return None
    with open(f, encoding="utf-8") as fh:
        text = fh.read().strip()
    if not text:
        return None
    interp = text if os.path.isabs(text) else os.path.join(unit_dir, text)
    prefix = os.path.dirname(os.path.dirname(interp))       # never resolve bin/python
    if _is_venv(prefix):
        return read_env(prefix, kind="venv", source="pdm-python")
    if _is_conda(prefix):
        return read_env(prefix, kind="conda", source="pdm-python")
    libs = sorted(glob.glob(os.path.join(glob.escape(unit_dir), "__pypackages__", "*", "lib")),
                  key=lambda p: _vkey(os.path.basename(os.path.dirname(p))))
    libs = [lib for lib in libs if _VERSION.fullmatch(os.path.basename(os.path.dirname(lib)))]
    if not libs:
        return None
    def ver(lib: str) -> str:
        return os.path.basename(os.path.dirname(lib))

    hits = [x for x in libs if re.search(rf"(?<![\d.]){re.escape(ver(x))}(?!\d)", interp)]
    if len(hits) == 1:
        lib, known = hits[0], True
    else:                                       # unclear which interpreter: version unknown
        lib, known = libs[-1], len(libs) == 1
    return Env(prefix=os.path.realpath(os.path.dirname(lib)), kind="pep582", source="pdm-python",
               python_version=ver(lib) if known else None, extra_paths=(os.path.realpath(lib),))


def _step_unit_venv(unit, unit_dir, repo_root, units, home, environ):
    p = os.path.join(unit_dir, ".venv")
    if os.path.isdir(p):
        return read_env(p, kind="venv", source="unit-venv") if _is_venv(p) else None
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as fh:
            text = fh.read().strip()
        if not text:
            return None
        if "/" in text or os.sep in text:
            target = text if os.path.isabs(text) else os.path.join(unit_dir, text)
        else:
            target = os.path.join(_workon_home(home, environ), text)
        if _is_venv(target):
            return read_env(target, kind="venv", source="unit-venv")
    return None


def _step_pixi(unit, unit_dir, repo_root, units, home, environ):
    p = os.path.join(unit_dir, ".pixi", "envs", "default")
    return read_env(p, kind="pixi", source="pixi") if _is_conda(p) else None


def _step_uv_workspace(unit, unit_dir, repo_root, units, home, environ):
    ws = uv_workspace_root(unit.root, repo_root)
    if ws is None:
        return None
    p = os.path.join(repo_root, ws, ".venv")
    return read_env(p, kind="venv", source="uv-workspace") if _is_venv(p) else None


def _step_poetry(unit, unit_dir, repo_root, units, home, environ):
    if "poetry" not in unit.managers and not _build_backend(unit_dir).startswith("poetry"):
        return None
    cfg_dir = environ.get("POETRY_CONFIG_DIR") or os.path.join(
        environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "pypoetry")
    glob_cfg = _read_toml(os.path.join(_expand(cfg_dir, home), "config.toml"))
    local = _read_toml(os.path.join(unit_dir, "poetry.toml"))
    cache = _expand(str(environ.get("POETRY_CACHE_DIR") or local.get("cache-dir")
                        or glob_cfg.get("cache-dir") or os.path.join(
                            environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"),
                            "pypoetry")), home)
    vpath = str(environ.get("POETRY_VIRTUALENVS_PATH")
                or local.get("virtualenvs", {}).get("path")
                or glob_cfg.get("virtualenvs", {}).get("path")
                or os.path.join(cache, "virtualenvs"))
    vpath = _expand(vpath.replace("{cache-dir}", cache), home)
    base = _poetry_base(unit.display_name, unit_dir)
    minor = _read_toml(os.path.join(vpath, "envs.toml")).get(base, {}).get("minor")
    if minor:
        cands = [poetry_venv_dir(unit.display_name, unit_dir, str(minor), vpath)]
    else:
        cands = sorted(glob.glob(os.path.join(glob.escape(vpath), glob.escape(base) + "-py*")),
                       key=lambda p: _vkey(p.rsplit("-py", 1)[-1]), reverse=True)
    for c in cands:
        if _is_venv(c):
            return read_env(c, kind="venv", source="poetry-central")
    return None


def _step_pipenv(unit, unit_dir, repo_root, units, home, environ):
    if not os.path.isfile(os.path.join(unit_dir, "Pipfile")):
        return None
    workon = _workon_home(home, environ)
    custom = environ.get("PIPENV_CUSTOM_VENV_NAME")
    p = os.path.join(workon, custom) if custom else pipenv_venv_dir(unit_dir, workon)
    return read_env(p, kind="venv", source="pipenv") if _is_venv(p) else None


def _step_hatch(unit, unit_dir, repo_root, units, home, environ):
    if not ("hatch" in unit.managers or _build_backend(unit_dir).startswith("hatchling")):
        return None
    pp = _read_toml(os.path.join(unit_dir, "pyproject.toml"))
    env_cfg = (pp.get("tool", {}).get("hatch", {}).get("envs", {}).get("default", {})
               or _read_toml(os.path.join(unit_dir, "hatch.toml")).get("envs", {}).get("default", {}))
    if env_cfg.get("path"):
        p = os.path.join(unit_dir, _expand(str(env_cfg["path"]), home))
        return read_env(p, kind="venv", source="hatch") if _is_venv(p) else None
    data = environ.get("HATCH_DATA_DIR")
    if not data:
        cfg_file = environ.get("HATCH_CONFIG") or os.path.join(
            environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "hatch", "config.toml")
        data = _read_toml(_expand(cfg_file, home)).get("dirs", {}).get("data") or os.path.join(
            environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "hatch")
    p = hatch_venv_dir(unit.display_name, unit_dir, _expand(str(data), home))
    return read_env(p, kind="venv", source="hatch") if _is_venv(p) else None


def _step_conda(unit, unit_dir, repo_root, units, home, environ):
    env_file = next((os.path.join(unit_dir, n) for n in ("environment.yml", "environment.yaml")
                     if os.path.isfile(os.path.join(unit_dir, n))), None)
    if env_file is None:
        return None
    try:
        with open(env_file, encoding="utf-8") as f:
            doc = yaml.safe_load(f)
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict):
        return None
    prefix = doc.get("prefix")
    if isinstance(prefix, str) and _is_conda(_expand(prefix, home)):
        return read_env(_expand(prefix, home), kind="conda", source="conda")
    name = doc.get("name")
    if not isinstance(name, str) or not name:
        return None
    cands: list[str] = []
    for var in ("CONDA_ENVS_PATH", "CONDA_ENVS_DIRS"):
        cands += [os.path.join(_expand(d, home), name)
                  for d in (environ.get(var) or "").split(os.pathsep) if d]
    txt = os.path.join(home, ".conda", "environments.txt")
    if os.path.isfile(txt):
        with open(txt, encoding="utf-8") as f:
            cands += [line.strip() for line in f
                      if line.strip() and os.path.basename(line.strip()) == name]
    cands.append(os.path.join(home, ".conda", "envs", name))
    cands += [os.path.join(home, r, "envs", name) for r in _CONDA_ROOTS]
    if environ.get("MAMBA_ROOT_PREFIX"):
        cands.append(os.path.join(_expand(environ["MAMBA_ROOT_PREFIX"], home), "envs", name))
    for c in cands:
        if _is_conda(c):
            return read_env(c, kind="conda", source="conda")
    return None


def _step_child_pyvenv(unit, unit_dir, repo_root, units, home, environ):
    names = ["venv", "env"] + [n for n in _listdir(unit_dir) if n not in ("venv", "env")]
    for n in names:
        p = os.path.join(unit_dir, n)
        if os.path.isdir(p) and _is_venv(p):
            return read_env(p, kind="venv", source="child-pyvenv", confidence="low")
    return None


_STEPS = (_step_pdm_python, _step_unit_venv, _step_pixi, _step_uv_workspace, _step_poetry,
          _step_pipenv, _step_hatch, _step_conda, _step_child_pyvenv)


def _override_env(path: str, source: str) -> Env:
    p = os.path.abspath(path)
    if os.path.isfile(p):                       # an interpreter binary was given
        p = os.path.dirname(os.path.dirname(p))
    return read_env(p, kind="conda" if _is_conda(p) else "venv", source=source)


def detect_env(unit: Unit, repo_root: str, units: list[Unit], *,
               override_prefix: str | None = None, home: str | None = None,
               environ: Mapping[str, str] | None = None) -> Env | None:
    """The unit's environment by the first matching step of spec §3.2, or None (step 11)."""
    if override_prefix:
        return _override_env(override_prefix, "override")
    repo_root = os.path.abspath(repo_root)
    unit_dir = os.path.join(repo_root, unit.root) if unit.root else repo_root
    home_dir = home or os.path.expanduser("~")
    env_vars = os.environ if environ is None else environ
    for step in _STEPS:
        env = step(unit, unit_dir, repo_root, units, home_dir, env_vars)
        if env is not None:
            return env
    return None


# ---------------------------------------------------------------- typeshed

def typeshed_dir() -> str:
    """Realpath of the typeshed-fallback bundled in the installed pyright package."""
    spec = importlib.util.find_spec("pyright")
    locations = list(spec.submodule_search_locations or []) if spec else []
    for pkg in locations:
        for parts in (("dist", "dist", "typeshed-fallback"), ("dist", "typeshed-fallback")):
            cand = os.path.join(pkg, *parts)
            if os.path.isfile(os.path.join(cand, "stdlib", "VERSIONS")):
                return os.path.realpath(cand)
    raise FileNotFoundError("pyright's bundled typeshed not found; install pyright[nodejs]==1.1.414")


def stdlib_modules(python_version: str, typeshed: str | None = None) -> frozenset[str]:
    """Top-level stdlib module names available in `python_version`, from typeshed stdlib/VERSIONS."""
    root = typeshed or typeshed_dir()
    want = _vkey(python_version)
    out: set[str] = set()
    with open(os.path.join(root, "stdlib", "VERSIONS"), encoding="utf-8") as f:
        for raw in f:
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            name, rng = (s.strip() for s in line.split(":", 1))
            if "." in name:
                continue
            lo, _, hi = rng.partition("-")
            if _vkey(lo) <= want and (not hi.strip() or want <= _vkey(hi)):
                out.add(name)
    return frozenset(out)


def stub_distributions(typeshed: str | None = None) -> dict[str, frozenset[str]]:
    """Normalized distribution -> top-level names of its bundled stubs (typeshed stubs/<Dist>/)."""
    root = os.path.join(typeshed or typeshed_dir(), "stubs")
    out: dict[str, frozenset[str]] = {}
    for dist in _listdir(root):
        d = os.path.join(root, dist)
        if not os.path.isdir(d):
            continue
        names = {e for e in _listdir(d) if os.path.isdir(os.path.join(d, e))
                 and not e.startswith(("@", "."))}
        names |= {e[:-4] for e in _listdir(d) if e.endswith(".pyi")}
        out[normalize_dist(dist)] = frozenset(names)
    return out


# ---------------------------------------------------------------- versions, discovery

DEFAULT_PYTHON_VERSION = "3.12"
PROVISION_RECORD = "codedoc-provision.json"


def _editable_warnings(env: Env) -> list[str]:
    out: list[str] = []
    for d in read_dists(env):
        if not ((d.direct_url or {}).get("dir_info") or {}).get("editable"):
            continue
        if not d.editable_roots:
            out.append(f"editable install {d.name} in {env.prefix} uses an import hook CodeDoc "
                       f"cannot read; its sources stay invisible to pyright")
        for f in sorted(d.files):
            if f.endswith(".pth"):
                out += [f"editable install {d.name}: {p}; that part stays invisible to pyright"
                        for p in _pth_roots(os.path.dirname(f), f)[2]]
    return out


def requires_python_floor(spec: str | None) -> str | None:
    """Lowest 3.Y a requires-python style string allows (>=, ~=, ==, ^, ~, >, bare), else None."""
    if not spec:
        return None
    floors: list[str] = []
    for clause in re.split(r"[,|]", spec):
        clause = clause.strip()
        if not clause or clause.startswith(("<", "!=")):
            continue
        m = re.match(r"(?:>=|~=|==|===|\^|~|>|=)?\s*v?(\d+)\.(\d+)", clause)
        if m and m.group(1) == "3":                # Python 3 only (spec §1); others are ignored
            floors.append(f"{m.group(1)}.{m.group(2)}")
    return min(floors, key=_vkey) if floors else None


def unit_python_version(disc: Discovery, unit_key: str) -> str:
    """Target Python version for one unit: the repo-wide value when known, else its env's."""
    if disc.python_version_known:
        return disc.python_version
    return disc.envs[unit_key].python_version or disc.python_version


def read_provision_record(prefix: str) -> dict | None:
    """The codedoc-provision.json record of a provisioned env, if any."""
    return _read_json(os.path.join(prefix, PROVISION_RECORD))


def _shared_name_warnings(root: str, units: list[Unit]) -> list[str]:
    """A dependency by name that two units share resolves to the first; say so."""
    names: dict[str, list[str]] = {}
    for u in units:
        names.setdefault(normalize_dist(u.display_name), []).append(u.key)
    shared = {n: keys for n, keys in names.items() if len(keys) > 1}
    out: list[str] = []
    for u in units if shared else []:
        seen: set[str] = set()
        for d in declared_requirements(os.path.join(root, u.root) if u.root else root):
            k = d["key"]
            if k in shared and not d["path"] and k != normalize_dist(u.display_name) and k not in seen:
                seen.add(k)
                out.append(f"unit {u.key}: dependency {d['name']!r} names {len(shared[k])} units "
                           f"({', '.join(shared[k])}); {shared[k][0]} is used")
    return out


def discover(repo_root: str, files: list[str], repo_name: str, *, out_dir: str,
             interpreter: str | None, units_manifest: str | None,
             python_version: str | None, platform: str) -> Discovery:
    """Units, file ownership, one Env per unit (empty env filled in) and the target version."""
    root = os.path.abspath(repo_root)
    manifest = read_units_manifest(units_manifest) if units_manifest else None
    units = discover_units(root, files, repo_name, manifest)
    warnings: list[str] = []
    mprefix = {e["key"]: str(e["env"]["prefix"]) for e in (manifest or {}).get("units", [])
               if isinstance(e.get("env"), dict) and e["env"].get("prefix")}
    detected: dict[str, Env | None] = {}
    for u in units:
        if u.key in mprefix:
            p = mprefix[u.key] if os.path.isabs(mprefix[u.key]) else os.path.join(root, mprefix[u.key])
            detected[u.key] = _override_env(p, "manifest")
        else:
            detected[u.key] = detect_env(u, root, units, override_prefix=interpreter or None)
    for u in units:
        env = detected[u.key]
        if env is not None and env.kind != "pep582" and not env.site_packages:
            warnings.append(f"unit {u.key}: environment {env.prefix} has no lib/python3.X/"
                            f"site-packages; the empty environment is used instead")
            env = None                          # pyright would fall back to the PATH interpreter
        if env is not None and env.python_version and _vkey(env.python_version)[0] != 3:
            env = replace(env, python_version=None)
        detected[u.key] = env
    versions: dict[str, str] = {}
    from_interpreter = True
    for u in units:
        env = detected[u.key]
        if python_version:
            versions[u.key] = python_version
        elif env is not None and env.python_version:
            versions[u.key] = env.python_version
        else:
            versions[u.key] = requires_python_floor(u.requires_python) or DEFAULT_PYTHON_VERSION
            from_interpreter = False
    if python_version:
        target, known = python_version, True
    else:
        counts = Counter(versions.values())
        target = max(counts, key=lambda v: (counts[v], _vkey(v))) if counts else DEFAULT_PYTHON_VERSION
        known = from_interpreter and len(counts) == 1
    lsp_dir = os.path.join(out_dir, "lsp")
    envs: dict[str, Env] = {}
    for u in units:
        env = detected[u.key]
        v = versions[u.key]
        if env is None:
            env = make_empty_env(lsp_dir, v)
        elif env.python_version is None:
            env = replace(env, python_version=v)
        envs[u.key] = env
        if env.confidence == "low":
            warnings.append(f"unit {u.key}: environment {env.prefix} found by scanning child "
                            f"directories (low confidence)")
        if "@" in u.key:
            warnings.append(f"unit name {u.display_name!r} at {u.root or '.'} repeats another "
                            f"unit's name; keyed {u.key!r}")
    warnings += _shared_name_warnings(root, units)
    for env in {e.prefix: e for e in envs.values() if e.kind != "empty"}.values():
        warnings += _editable_warnings(env)
    return Discovery(repo=repo_name, repo_root=root, units=units,
                     unit_of_file=assign_files(units, files), envs=envs, python_version=target,
                     python_version_known=known, platform=platform, warnings=warnings)


def discovery_json(disc: Discovery) -> dict:
    """units.json v1 content known after Phase 1 (layout fields empty; spec §3.8)."""
    units = []
    for u in disc.units:
        env = disc.envs[u.key]
        record = read_provision_record(env.prefix) if env.kind == "provisioned" else None
        units.append({
            "key": u.key, "display_name": u.display_name, "root": u.root,
            "managers": list(u.managers), "import_roots": list(u.import_roots),
            "in_repo_deps": list(u.in_repo_deps), "declared_deps": list(u.declared_deps),
            "env": {"prefix": env.prefix, "source": env.source,
                    "python_version": env.python_version, "kind": env.kind},
            "group": None, "provisioned": env.kind == "provisioned",
            "provision_failures": list((record or {}).get("failures", []))})
    return {"version": UNITS_VERSION, "repo": disc.repo,
            "python_version": {"value": disc.python_version, "known": disc.python_version_known},
            "units": units, "execution_environments": [], "peers": [],
            "hidden_peer_entries": [], "duplicate_packages": [], "views": [],
            "warnings": list(disc.warnings)}
