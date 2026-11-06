#!/usr/bin/env python3
"""Write the simulated environments of the py_layouts fixture (stdlib only).

Usage: uv run --python 3.12 python make_layout_envs.py <copy-of-py_layouts> [--home DIR]

Environment names hash absolute paths and editable installs record absolute
paths, so nothing here is committed: run this on a copy of the fixture (the
discovery tests copy it into tmp_path). Nothing is installed and nothing is
executed; every file is written as data. The script prints JSON that maps
each unit root to the environment discovery must pick (spec §3.2), using the
directory formulas of the package managers themselves:

  Poetry  <home>/.cache/pypoetry/virtualenvs/<name>-<hash8>-py3.12
          hash8 = urlsafe_b64(sha256(normcase(realpath(project dir))))[:8]
  Pipenv  <home>/.local/share/virtualenvs/<dir name>-<hash8>
          hash8 = urlsafe_b64(sha256(realpath(project dir) + "/Pipfile")[:6])
  Hatch   <home>/.local/share/hatch/env/virtual/<name>/<hash8>/<name>
          hash8 = urlsafe_b64(sha256(realpath(project dir)))[:8]

Pipenv and Hatch find the project by walking up from os.getcwd(), which holds
no symlinks, so they hash the physical path (pipenv 2026.8.0, checked on
2026-10-07). Sub-plan 03's py_envs uses the same three formulas.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path

PY = "3.12"
PY_FULL = "3.12.13"


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def b64_8(digest: bytes) -> str:
    return base64.urlsafe_b64encode(digest).decode()[:8]


def poetry_dir(name: str, project: Path, home: Path) -> Path:
    sanitized = re.sub(r'[ $`!*@"\\\r\n\t]', "_", normalize(name))[:42]
    cwd = os.path.normcase(os.path.realpath(project))
    base = f"{sanitized}-{b64_8(hashlib.sha256(cwd.encode()).digest())}"
    return home / ".cache" / "pypoetry" / "virtualenvs" / f"{base}-py{PY}"


def pipenv_dir(project: Path, home: Path) -> Path:
    real = os.path.realpath(project)
    sanitized = re.sub(r'[ &$`!*@"()\[\]\\\r\n\t]', "_", os.path.basename(real))[:42]
    digest = hashlib.sha256(os.path.join(real, "Pipfile").encode()).digest()[:6]
    return home / ".local" / "share" / "virtualenvs" / f"{sanitized}-{b64_8(digest)}"


def hatch_dir(name: str, project: Path, home: Path) -> Path:
    key = normalize(name)
    project_id = b64_8(hashlib.sha256(os.path.realpath(project).encode("utf-8")).digest())
    return home / ".local" / "share" / "hatch" / "env" / "virtual" / key / project_id / key


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def site(prefix: Path) -> Path:
    return prefix / "lib" / f"python{PY}" / "site-packages"


def venv(prefix: Path) -> Path:
    write(prefix / "pyvenv.cfg", "home = /usr/bin\nimplementation = CPython\nuv = 0.11.6\n"
          f"version_info = {PY_FULL}\ninclude-system-site-packages = false\n")
    site(prefix).mkdir(parents=True, exist_ok=True)
    return prefix


def conda(prefix: Path) -> Path:
    write(prefix / "conda-meta" / f"python-{PY_FULL}-h9ccd52b_0_cpython.json", "{}\n")
    write(prefix / "conda-meta" / "history", "")
    site(prefix).mkdir(parents=True, exist_ok=True)
    return prefix


def dist(sp: Path, name: str, version: str, files: dict[str, str], direct_url: dict | None = None) -> None:
    info = f"{name.replace('-', '_')}-{version}.dist-info"
    for rel, text in files.items():
        write(sp / rel, text)
    write(sp / info / "METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    extra = ["direct_url.json"] if direct_url else []
    if direct_url:
        write(sp / info / "direct_url.json", json.dumps(direct_url))
    rows = [f"{rel},," for rel in files] + [f"{info}/{n},," for n in ["METADATA"] + extra] + [f"{info}/RECORD,,"]
    write(sp / info / "RECORD", "\n".join(rows) + "\n")


def editable_url(path: Path) -> dict:
    return {"url": path.resolve().as_uri(), "dir_info": {"editable": True}}


def build(root: Path, home: Path) -> dict[str, dict]:
    expected: dict[str, dict] = {}

    def expect(unit: str, prefix: Path, source: str, kind: str = "venv", confidence: str = "high") -> None:
        expected[unit] = {"prefix": str(prefix), "source": source, "kind": kind,
                          "python_version": PY, "confidence": confidence}

    pc = venv(poetry_dir("layout-poetry-central", root / "poetry-central", home))
    expect("poetry-central", pc, "poetry-central")

    pe = venv(pipenv_dir(root / "pipenv-central", home))
    dist(site(pe), "six", "1.17.0", {"six.py": "def ensure_str(value):\n    return value\n"})
    expect("pipenv-central", pe, "pipenv")

    hc = venv(hatch_dir("layout-hatch-central", (root / "hatch-central").resolve(), home))
    expect("hatch-central", hc, "hatch")

    cn = conda(home / "miniforge3" / "envs" / "layout-conda")
    expect("conda-named", cn, "conda", kind="conda")

    px = conda(root / "pixi-local" / ".pixi" / "envs" / "default")
    expect("pixi-local", px, "pixi", kind="pixi")

    write(root / "pdm-pep582" / ".pdm-python", "/usr/bin/python3.12\n")
    lib = root / "pdm-pep582" / "__pypackages__" / PY / "lib"
    write(lib / "pep582dep" / "__init__.py", "def dep() -> int:\n    return 582\n")
    expect("pdm-pep582", lib.parent, "pdm-python", kind="pep582")

    ed = venv(root / "editables-app" / ".venv")
    sp = site(ed)
    write(sp / "_virtualenv.pth", "import _virtualenv\n")
    write(sp / "_virtualenv.py", "")
    flat = (root / "cfg-flat").resolve()
    finder = "__editable___layout_cfg_flat_1_0_0_finder"
    dist(sp, "layout-cfg-flat", "1.0.0", {
        f"{finder}.py": (f"MAPPING: dict[str, str] = {{'layout_flat': '{flat / 'layout_flat'}'}}\n"
                         "NAMESPACES: dict[str, list[str]] = {}\n"
                         "def install():\n    pass\n"),
        "__editable__.layout_cfg_flat-1.0.0.pth": f"import {finder}; {finder}.install()\n",
    }, editable_url(flat))
    exact = (root / "hatch-exact").resolve()
    dist(sp, "layout-hatch-exact", "1.0.0", {
        "_editable_impl_layout_hatch_exact.py": (
            "from editables.redirector import RedirectingFinder as F\nF.install()\n"
            f"F.map_module('layout_exact', '{exact / 'src' / 'layout_exact' / '__init__.py'}')\n"),
        "_layout_hatch_exact.pth": "import _editable_impl_layout_hatch_exact\n",
    }, editable_url(exact))
    pth = (root / "pth-lib").resolve()
    dist(sp, "layout-pth-lib", "1.0.0", {"layout_pth_lib.pth": f"{pth / 'src'}\n"}, editable_url(pth))
    expect("editables-app", ed, "unit-venv")

    ws = venv(root / "uv-ws" / ".venv")
    for member in ("ws-alpha", "ws-beta"):
        member_dir = (root / "uv-ws" / "packages" / member).resolve()
        dist(site(ws), member, "1.0.0", {f"_{member.replace('-', '_')}.pth": f"{member_dir / 'src'}\n"},
             editable_url(member_dir))
        expect(f"uv-ws/packages/{member}", ws, "uv-workspace")

    child = venv(root / "flit-flat" / "venv")
    expect("flit-flat", child, "child-pyvenv", confidence="low")
    return expected


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="make_layout_envs.py")
    parser.add_argument("fixture")
    parser.add_argument("--home", default=None)
    args = parser.parse_args(argv[1:])
    root = Path(args.fixture).absolute()
    if not (root / "ground_truth" / "cases.py").is_file() or not (root / "consumer").is_dir():
        print(f"not a py_layouts tree: {root}", file=sys.stderr)
        return 2
    home = Path(args.home).absolute() if args.home else root / ".fixture_home"
    print(json.dumps(build(root, home), indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
