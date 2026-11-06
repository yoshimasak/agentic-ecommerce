"""Opt-in environment provisioning with uv, wheels only (spec §3.7).

Runs only with --provision-env or PY_ENV_PROVISION=1. Every install is
`uv pip install --no-build` with one requirement per command, so a package
without a wheel never blocks the others and no build code runs. In-repo units
and peer distributions are never installed; they resolve from source.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import config
from .py_envs import PROVISION_RECORD, read_env, read_provision_record, unit_python_version
from .py_model import Discovery, Env, Peer, Unit, normalize_dist
from .py_units import declared_requirements


# ---------------------------------------------------------------- constraints

def _release(version: str) -> list[int]:
    m = re.match(r"\d+(?:\.\d+)*", version)
    return [int(x) for x in m.group(0).split(".")] if m else []


def _caret(version: str) -> list[str]:
    parts = _release(version)
    if not parts:
        return []
    idx = next((i for i, n in enumerate(parts) if n != 0), len(parts) - 1)
    upper = parts[: idx + 1]
    upper[-1] += 1
    upper += [0] * (len(parts) - len(upper))
    return [f">={version}", "<" + ".".join(map(str, upper))]


def _tilde(version: str) -> list[str]:
    parts = _release(version)
    if not parts:
        return []
    upper = [parts[0] + 1] if len(parts) == 1 else [parts[0], parts[1] + 1]
    upper += [0] * (len(parts) - len(upper))
    return [f">={version}", "<" + ".".join(map(str, upper))]


def convert_constraint(spec: str, *, style: str) -> str:
    """Poetry (^, ~, bare versions) or Pipfile (*) constraint -> PEP 440 specifier ("" = any)."""
    spec = spec.strip()
    if style == "pipfile":
        return "" if spec in ("", "*") else spec.replace(" ", "")
    if style != "poetry":
        raise ValueError(f"unknown constraint style {style!r}")
    if spec in ("", "*") or "||" in spec or "|" in spec:
        return ""                            # alternatives have no PEP 440 form: install any
    out: list[str] = []
    for part in (p.strip() for p in re.split(r",|\s+(?=[<>=!~^])", spec)):
        if not part:
            continue
        if part.startswith("^"):
            out += _caret(part[1:].strip())
        elif part.startswith("~") and not part.startswith("~="):
            out += _tilde(part[1:].strip())
        elif part[0].isdigit():
            out.append("==" + part)
        else:
            out.append(part.replace(" ", ""))
    return ",".join(out)


# ---------------------------------------------------------------- pins

@dataclass
class PinSet:
    requirements: list[str]
    locked: bool
    source: str                    # uv.lock|poetry.lock|pdm.lock|Pipfile.lock|declared
    skipped: list[dict]            # {"name", "reason"}: in-repo, source:<kind>, conda-only


def _markers(values: list[str | None]) -> str | None:
    if not values or any(v is None for v in values):
        return None
    uniq = list(dict.fromkeys(values))
    return uniq[0] if len(uniq) == 1 else " or ".join(f"({v})" for v in uniq)


def _pin(name: str, version: str, marker: str | None) -> str:
    return f"{name}=={version}" + (f"; {marker}" if marker else "")


def _uv_lock(path: str, unit: Unit, drop: set[str]) -> PinSet:
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    pkgs = {normalize_dist(p["name"]): p for p in doc.get("package", []) if "name" in p}
    start = normalize_dist(unit.display_name)
    edges: dict[str, list[str | None]] = {}
    if start in pkgs:
        order, queue = [], [start]
        while queue:
            key = queue.pop(0)
            if key in order:
                continue
            order.append(key)
            p = pkgs.get(key, {})
            deps = list(p.get("dependencies", []))
            for table in ("optional-dependencies", "dev-dependencies"):
                for group in (p.get(table) or {}).values():
                    deps += group
            for d in deps:
                k = normalize_dist(d["name"])
                edges.setdefault(k, []).append(d.get("marker"))
                queue.append(k)
        reached = [k for k in order if k != start]
    else:
        reached = list(pkgs)
    reqs: list[str] = []
    skipped: list[dict] = []
    for key in reached:
        p = pkgs.get(key)
        if p is None:
            continue
        if key in drop:
            skipped.append({"name": p["name"], "reason": "in-repo"})
        elif "registry" not in (p.get("source") or {}):
            kind = next(iter(p.get("source") or {"unknown": 1}))
            skipped.append({"name": p["name"], "reason": f"source:{kind}"})
        else:
            reqs.append(_pin(p["name"], p["version"], _markers(edges.get(key, [None]))))
    return PinSet(reqs, True, "uv.lock", skipped)


def _poetry_lock(path: str, drop: set[str]) -> PinSet:
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    reqs: list[str] = []
    skipped: list[dict] = []
    for p in doc.get("package", []):
        source = (p.get("source") or {}).get("type")
        markers = p.get("markers")
        if isinstance(markers, dict):
            markers = _markers(list(markers.values()))
        if normalize_dist(p["name"]) in drop:
            skipped.append({"name": p["name"], "reason": "in-repo"})
        elif source in ("directory", "file", "git", "url"):
            skipped.append({"name": p["name"], "reason": f"source:{source}"})
        else:
            reqs.append(_pin(p["name"], p["version"], markers or None))
    return PinSet(reqs, True, "poetry.lock", skipped)


def _pdm_lock(path: str, drop: set[str]) -> PinSet:
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    reqs: list[str] = []
    skipped: list[dict] = []
    for p in doc.get("package", []):
        local = next((k for k in ("path", "url", "git") if k in p), None)
        if normalize_dist(p["name"]) in drop:
            skipped.append({"name": p["name"], "reason": "in-repo"})
        elif local or p.get("editable"):
            skipped.append({"name": p["name"], "reason": f"source:{local or 'editable'}"})
        else:
            reqs.append(_pin(p["name"], p["version"], p.get("marker")))
    return PinSet(reqs, True, "pdm.lock", skipped)


def _pipfile_lock(path: str, drop: set[str]) -> PinSet:
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    reqs: list[str] = []
    skipped: list[dict] = []
    for section in ("default", "develop"):
        for name, e in (doc.get(section) or {}).items():
            local = next((k for k in ("path", "file", "git") if k in e), None)
            if normalize_dist(name) in drop:
                skipped.append({"name": name, "reason": "in-repo"})
            elif local or not str(e.get("version", "")).startswith("=="):
                skipped.append({"name": name, "reason": f"source:{local or 'unpinned'}"})
            else:
                marker = e.get("markers")
                reqs.append(f"{name}{e['version']}" + (f"; {marker}" if marker else ""))
    return PinSet(reqs, True, "Pipfile.lock", skipped)


def _declared(unit: Unit, repo_root: str, drop: set[str]) -> PinSet:
    unit_dir = os.path.join(repo_root, unit.root) if unit.root else repo_root
    reqs: list[str] = []
    skipped: list[dict] = []
    seen: set[str] = set()
    for d in declared_requirements(unit_dir):
        if d["key"] is None or d["path"]:
            skipped.append({"name": d["name"] or d["path"], "reason": "source:path"})
            continue
        if d["url"]:                               # never install a VCS/URL dep by its bare name
            kind = "git" if d["url"].startswith("git+") else "url"
            if d["key"] not in seen:
                skipped.append({"name": d["name"], "reason": f"source:{kind}"})
            seen.add(d["key"])
            continue
        if d["key"] in drop or d["key"] in seen:
            if d["key"] in drop and d["key"] not in seen:
                skipped.append({"name": d["name"], "reason": "in-repo"})
            seen.add(d["key"])
            continue
        seen.add(d["key"])
        if d["style"] == "conda":
            skipped.append({"name": d["name"], "reason": "conda-only"})
            continue
        spec = d["spec"]
        if d["style"] in ("poetry", "pipfile"):
            spec = convert_constraint(spec, style=d["style"])
        reqs.append(d["name"] + spec + (f"; {d['marker']}" if d["marker"] else ""))
    return PinSet(reqs, False, "declared", skipped)


def collect_pins(unit: Unit, repo_root: str, drop_keys: set[str]) -> PinSet:
    """Requirements to install for one unit: the lockfile's full set, else declared deps."""
    drop = set(drop_keys) | {normalize_dist(unit.display_name)}
    if unit.lock_file:
        path = os.path.join(repo_root, unit.lock_file)
        name = os.path.basename(unit.lock_file)
        if name == "uv.lock":
            return _uv_lock(path, unit, drop)
        if name == "poetry.lock":
            return _poetry_lock(path, drop)
        if name == "pdm.lock":
            return _pdm_lock(path, drop)
        if name == "Pipfile.lock":
            return _pipfile_lock(path, drop)
    return _declared(unit, repo_root, drop)


def pins_hash(pins: PinSet, python_version: str) -> str:
    """Stable digest of what an environment was provisioned from."""
    payload = json.dumps({"version": 1, "python": python_version, "locked": pins.locked,
                          "source": pins.source, "requirements": pins.requirements,
                          "skipped": pins.skipped}, sort_keys=True)
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


# ---------------------------------------------------------------- uv

_CLEAN = ("VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "PYTHONPATH", "PYTHONHOME")


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _CLEAN}
    env.update({"NO_COLOR": "1", "UV_NO_PROGRESS": "1"})
    return subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)


def _reason(stderr: str) -> str:
    text = " ".join(stderr.split()).lower()
    if re.search(r"no (usable )?wheels|building from source is disabled|wheels are required", text):
        return "no-wheel"
    if "not found in the package registry" in text or "there is no version of" in text:
        return "not-found"
    if "no solution found" in text:
        return "conflict"
    return "error"


def _write_json(path: str, doc: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
    os.replace(tmp, path)


def provision_unit(unit: Unit, pins: PinSet, env_dir: str, python_version: str, *,
                   uv: str = "uv", runner=None, max_parallel: int = 8) -> tuple[Env, list[dict]]:
    """Create or reuse <env_dir> and install the pins one at a time (spec §3.7 steps 1–4)."""
    run = runner or _run
    digest = pins_hash(pins, python_version)
    record = read_provision_record(env_dir)
    if (record and record.get("pins_hash") == digest
            and not any(f.get("reason") == "error" for f in record.get("failures", []))
            and os.path.isfile(os.path.join(env_dir, "pyvenv.cfg"))):
        return (read_env(env_dir, kind="provisioned", source="provisioned"),
                list(record.get("failures", [])))
    found = run([uv, "python", "find", python_version])
    lines = (found.stdout or "").strip().splitlines()
    python = lines[-1] if found.returncode == 0 and lines else python_version
    made = run([uv, "venv", "--clear", "--python", python, env_dir])
    if made.returncode != 0:
        raise RuntimeError(f"uv venv failed for unit {unit.key}: {(made.stderr or '').strip()}")
    interp = os.path.join(env_dir, "bin", "python")

    def install(req: str) -> dict | None:
        cmd = [uv, "pip", "install", "--no-build", "--python", interp]
        res = run(cmd + (["--no-deps", req] if pins.locked else [req]))
        return None if res.returncode == 0 else {"requirement": req, "reason": _reason(res.stderr or "")}

    if pins.locked:
        with ThreadPoolExecutor(max_workers=max(1, max_parallel)) as pool:
            results = list(pool.map(install, pins.requirements))
    else:
        results = [install(r) for r in pins.requirements]
    failures = [{"requirement": s["name"], "reason": "conda-only"}
                for s in pins.skipped if s["reason"] == "conda-only"]
    failures += [r for r in results if r]
    _write_json(os.path.join(env_dir, PROVISION_RECORD), {
        "version": 1, "unit": unit.key, "pins_hash": digest, "python_version": python_version,
        "source": pins.source, "locked": pins.locked, "requirements": pins.requirements,
        "failures": failures})
    return read_env(env_dir, kind="provisioned", source="provisioned"), failures


def provision_envs(disc: Discovery, peers: list[Peer], out_dir: str, *, uv: str = "uv",
                   runner=None, printer=print) -> dict[str, list[dict]]:
    """Provision every unit of the repo and replace its entry in disc.envs (called by Phase 1.6)."""
    drop = {u.key for u in disc.units} | {u.key for p in peers for u in p.units}
    results: dict[str, list[dict]] = {}
    for u in disc.units:
        version = unit_python_version(disc, u.key)
        pins = collect_pins(u, disc.repo_root, drop)
        env_dir = os.path.join(os.path.abspath(out_dir), "envs", re.sub(r"[^A-Za-z0-9._-]+", "_", u.key))
        env, failures = provision_unit(u, pins, env_dir, version, uv=uv, runner=runner)
        disc.envs[u.key] = env
        results[u.key] = failures
        printer(f"[Phase 1.6] provisioned {u.key}: {len(pins.requirements)} pins from "
                f"{pins.source}, {len(failures)} failed")
    return results


# ---------------------------------------------------------------- evaluate-only wheels

def _tree_hash(unit_dir: str, exclude: str) -> str:
    h = hashlib.sha256()
    skip = set(config.SKIP_DIRS) | {"__pycache__"}
    for dp, dn, fn in os.walk(unit_dir):
        dn[:] = sorted(d for d in dn if d not in skip and not d.startswith(".")
                       and not d.endswith(".egg-info")
                       and os.path.realpath(os.path.join(dp, d)) != os.path.realpath(exclude))
        for name in sorted(fn):
            p = os.path.join(dp, name)
            h.update(os.path.relpath(p, unit_dir).replace(os.sep, "/").encode() + b"\0")
            with open(p, "rb") as f:
                h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def _wheels_of(wheels_dir: str, dist_key: str) -> list[str]:
    return sorted(n for n in os.listdir(wheels_dir)
                  if n.endswith(".whl") and normalize_dist(n.split("-")[0]) == dist_key)


def _buildable(unit_dir: str) -> bool:
    pp = os.path.join(unit_dir, "pyproject.toml")
    if os.path.isfile(pp):
        with open(pp, "rb") as f:
            try:
                if "build-system" in tomllib.load(f):
                    return True
            except tomllib.TOMLDecodeError:
                return False
    return any(os.path.isfile(os.path.join(unit_dir, n)) for n in ("setup.py", "setup.cfg"))


def _read_stamp(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _copy_ignore(wheels_dir: str):
    """copytree filter: skip and dot directories, *.egg-info and the wheels dir stay behind."""
    wheels = os.path.realpath(wheels_dir)
    skip = set(config.SKIP_DIRS) | {"__pycache__"}

    def ignore(directory: str, names: list[str]) -> set[str]:
        out: set[str] = set()
        for n in names:
            p = os.path.join(directory, n)
            if os.path.isdir(p) and (n in skip or n.startswith(".") or n.endswith(".egg-info")
                                     or os.path.realpath(p) == wheels):
                out.add(n)
        return out

    return ignore


def build_fixture_wheels(fixture_dir: str, units: list[Unit], wheels_dir: str, *,
                         uv: str = "uv", runner=None) -> list[str]:
    """evaluate --env only: `uv build --wheel` each in-repo unit into wheels_dir, rebuilt on change.

    Builds run in a temporary copy of the fixture, so backends that write build/ or
    *.egg-info/ beside the sources leave the committed tree untouched, while relative
    path dependencies still resolve inside the copy.
    """
    run = runner or _run
    wheels_dir = os.path.abspath(wheels_dir)
    os.makedirs(wheels_dir, exist_ok=True)
    out: list[str] = []
    with tempfile.TemporaryDirectory(prefix="codedoc-wheels-") as tmp:
        copy = None
        for u in units:
            unit_dir = os.path.join(fixture_dir, u.root) if u.root else fixture_dir
            if u.is_repo_unit or not _buildable(unit_dir):
                continue
            dist_key = normalize_dist(u.display_name)
            digest = _tree_hash(unit_dir, wheels_dir)
            stamp_path = os.path.join(wheels_dir, f"{dist_key}.stamp.json")
            stamp = _read_stamp(stamp_path)
            if stamp and stamp.get("hash") == digest and os.path.isfile(
                    os.path.join(wheels_dir, stamp.get("wheel", ""))):
                out.append(os.path.join(wheels_dir, stamp["wheel"]))
                continue
            if copy is None:
                copy = os.path.join(tmp, "fixture")
                shutil.copytree(fixture_dir, copy, symlinks=True, ignore=_copy_ignore(wheels_dir))
            for old in _wheels_of(wheels_dir, dist_key):
                os.remove(os.path.join(wheels_dir, old))
            res = run([uv, "build", "--wheel", "--out-dir", wheels_dir,
                       os.path.join(copy, u.root) if u.root else copy])
            built = _wheels_of(wheels_dir, dist_key)
            if res.returncode != 0 or not built:
                raise RuntimeError(f"uv build failed for unit {u.key}: {(res.stderr or '').strip()}")
            _write_json(stamp_path, {"hash": digest, "wheel": built[-1]})
            out.append(os.path.join(wheels_dir, built[-1]))
    return out


def install_wheels(env: Env, wheels: list[str], *, uv: str = "uv",
                   runner=None) -> list[dict]:
    """evaluate --env only: install built fixture wheels into a provisioned env, no deps."""
    run = runner or _run
    interp = os.path.join(env.prefix, "bin", "python")
    failures: list[dict] = []
    for wheel in wheels:
        res = run([uv, "pip", "install", "--no-build", "--no-deps", "--reinstall",
                   "--python", interp, wheel])
        if res.returncode != 0:
            failures.append({"requirement": wheel, "reason": _reason(res.stderr or "")})
    return failures
