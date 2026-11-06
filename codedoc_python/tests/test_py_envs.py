import json
import os
import types

import pytest

from graph_generator.py_envs import (
    base_stdlib_dirs, editable_roots, env_python_version, make_empty_env, read_dists, read_env)
from graph_generator.py_model import Env


def write(root, rel, text=""):
    path = os.path.join(str(root), rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def mkvenv(prefix, version="3.12", key="version"):
    write(prefix, "pyvenv.cfg", f"home = /usr/bin\n{key} = {version}.4\n")
    os.makedirs(os.path.join(str(prefix), "lib", f"python{version}", "site-packages"), exist_ok=True)
    return os.path.realpath(str(prefix))


def mkconda(prefix, version="3.11"):
    write(prefix, f"conda-meta/python-{version}.9-h1234_0_cpython.json", "{}")
    write(prefix, f"conda-meta/python_abi-{version}-5_cp311.json", "{}")
    os.makedirs(os.path.join(str(prefix), "lib", f"python{version}", "site-packages"), exist_ok=True)
    return os.path.realpath(str(prefix))


def dist_info(sp, name, version, files, direct_url=None, meta_name=None):
    info = f"{name}-{version}.dist-info"
    rows = [f"{f},sha256=x,1" for f in files] + [f"{info}/RECORD,,"]
    write(sp, f"{info}/RECORD", "\n".join(rows) + "\n")
    write(sp, f"{info}/METADATA", f"Metadata-Version: 2.4\nName: {meta_name or name}\nVersion: {version}\n\nbody\nName: wrong\n")
    if direct_url is not None:
        write(sp, f"{info}/direct_url.json", json.dumps(direct_url))


def site_packages_with_editables(tmp_path):
    sp = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    src = {name: tmp_path / "ext" / name for name in ("static", "flat", "ns", "exact", "mod")}
    (src["static"] / "src").mkdir(parents=True)
    (src["flat"] / "flatpkg").mkdir(parents=True)
    (src["ns"] / "nsx").mkdir(parents=True)
    (src["exact"] / "src" / "exactpkg").mkdir(parents=True)
    (src["mod"] / "lib").mkdir(parents=True)
    write(sp, "_static.pth", f"# comment\n{src['static'] / 'src'}\n/does/not/exist\n")
    write(sp, "__editable__.flat-0.1.pth", "import __editable___flat_0_1_finder; __editable___flat_0_1_finder.install()\n")
    write(sp, "__editable___flat_0_1_finder.py",
          f"MAPPING: dict[str, str] = {{'flatpkg': '{src['flat'] / 'flatpkg'}'}}\n"
          f"NAMESPACES: dict[str, list[str]] = {{'nsx': ['{src['ns'] / 'nsx'}']}}\n")
    write(sp, "_editable_impl_exact.pth", "import _editable_impl_exact\n")
    write(sp, "_editable_impl_exact.py",
          "from editables.redirector import RedirectingFinder as F\nF.install()\n"
          f"F.map_module('exactpkg', '{src['exact'] / 'src' / 'exactpkg' / '__init__.py'}')\n"
          f"F.map_module('lone', '{src['mod'] / 'lib' / 'lone.py'}')\n"
          f"F.map_module('renamed', '{src['mod'] / 'lib' / 'other.py'}')\n")
    write(sp, "_virtualenv.pth", "import _virtualenv\n")
    write(sp, "_virtualenv.py", "")
    write(tmp_path / "venv", "pyvenv.cfg", "version = 3.12.1\n")
    return sp, src


@pytest.mark.parametrize("files,expected", [
    ({"pyvenv.cfg": "home = /usr/bin\nversion = 3.13.5\n"}, "3.13"),
    ({"pyvenv.cfg": "home = /x\nimplementation = CPython\nuv = 0.11.6\nversion_info = 3.12.13\n"}, "3.12"),
    ({"pyvenv.cfg": "python-version = 3.11\n"}, "3.11"),
    ({"conda-meta/python-dateutil-2.9.0-pyhd8ed1ab_0.json": "",
      "conda-meta/python_abi-3.10-5_cp310.json": "",
      "conda-meta/python-3.10.14-hd12c33a_0_cpython.json": ""}, "3.10"),
    ({"lib/python3.13t/site-packages/x.py": ""}, "3.13"),
    ({"bin/python": ""}, None),
])
def test_env_python_version(tmp_path, files, expected):
    for rel, text in files.items():
        write(tmp_path / "env", rel, text)
    assert env_python_version(str(tmp_path / "env")) == expected


def test_env_python_version_pep582_dir(tmp_path):
    lib = tmp_path / "proj" / "__pypackages__" / "3.12" / "lib"
    lib.mkdir(parents=True)
    assert env_python_version(str(lib.parent)) == "3.12"


def test_editable_roots_and_read_env(tmp_path):
    sp, src = site_packages_with_editables(tmp_path)
    real = {k: os.path.realpath(str(v)) for k, v in src.items()}
    assert editable_roots(str(sp)) == [
        os.path.join(real["static"], "src"), real["flat"], real["ns"],
        os.path.join(real["exact"], "src"), os.path.join(real["mod"], "lib")]
    env = read_env(str(tmp_path / "venv"), kind="venv", source="unit-venv")
    assert env.site_packages == (os.path.realpath(str(sp)),)
    assert env.extra_paths == (real["flat"], real["ns"], os.path.join(real["exact"], "src"),
                               os.path.join(real["mod"], "lib"))
    assert env.python_version == "3.12"


def test_read_dists_record_metadata_direct_url(tmp_path):
    sp, src = site_packages_with_editables(tmp_path)
    write(sp, "plainpkg/__init__.py")
    dist_info(sp, "plain_pkg", "1.0", ["plainpkg/__init__.py", "../../../bin/plain"],
              meta_name="Plain.Pkg")
    dist_info(sp, "flat", "0.1", ["__editable__.flat-0.1.pth", "__editable___flat_0_1_finder.py"],
              {"url": "file:///x/flat", "dir_info": {"editable": True}})
    env = read_env(str(tmp_path / "venv"), kind="venv", source="unit-venv")
    dists = {d.key: d for d in read_dists(env)}
    assert set(dists) == {"plain-pkg", "flat"}
    plain = dists["plain-pkg"]
    assert plain.name == "Plain.Pkg" and plain.direct_url is None and plain.editable_roots == ()
    assert os.path.realpath(str(sp / "plainpkg" / "__init__.py")) in plain.files
    assert os.path.realpath(str(tmp_path / "venv" / "bin" / "plain")) in plain.files
    flat = dists["flat"]
    assert flat.direct_url["dir_info"] == {"editable": True}
    assert flat.editable_roots == (os.path.realpath(str(src["flat"])), os.path.realpath(str(src["ns"])))


def test_read_dists_includes_pep582_lib(tmp_path):
    lib = tmp_path / "__pypackages__" / "3.12" / "lib"
    dist_info(lib, "six", "1.17.0", ["six.py"])
    env = Env(prefix=str(tmp_path / "empty"), kind="pep582", source="pdm-python",
              python_version="3.12", extra_paths=(str(lib),))
    assert [d.key for d in read_dists(env)] == ["six"]


def test_make_empty_env_is_idempotent(tmp_path):
    env = make_empty_env(str(tmp_path / "lsp"), "3.12")
    again = make_empty_env(str(tmp_path / "lsp"), "3.12")
    prefix = os.path.realpath(str(tmp_path / "lsp" / "empty-env-3.12"))
    assert env == again
    assert (env.prefix, env.kind, env.source, env.python_version) == (prefix, "empty", "empty", "3.12")
    assert env.site_packages == (os.path.join(prefix, "lib", "python3.12", "site-packages"),)
    assert os.listdir(env.site_packages[0]) == []
    assert env_python_version(prefix) == "3.12"
    assert not os.path.exists(os.path.join(prefix, "bin"))


def test_base_stdlib_dirs(tmp_path):
    base = tmp_path / "base"
    write(base, "lib/python3.12/os.py")
    write(tmp_path, "venv/pyvenv.cfg", f"home = {base / 'bin'}\nversion = 3.12.3\n")
    venv = read_env(str(tmp_path / "venv"), kind="venv", source="unit-venv")
    assert base_stdlib_dirs(venv) == (os.path.realpath(str(base / "lib" / "python3.12")),)
    other = tmp_path / "other"
    write(other, "lib/python3.12/os.py")
    write(tmp_path, "venv2/pyvenv.cfg", f"home = /nonexistent/bin\nbase-prefix = {other}\nversion_info = 3.12.1\n")
    venv2 = read_env(str(tmp_path / "venv2"), kind="venv", source="unit-venv")
    assert base_stdlib_dirs(venv2) == (os.path.realpath(str(other / "lib" / "python3.12")),)
    conda = mkconda(tmp_path / "conda", "3.11")
    write(conda, "lib/python3.11/os.py")
    env = read_env(conda, kind="conda", source="conda")
    assert base_stdlib_dirs(env) == (os.path.join(conda, "lib", "python3.11"),)
    assert base_stdlib_dirs(make_empty_env(str(tmp_path / "lsp"), "3.12")) == ()


from graph_generator.py_envs import hatch_venv_dir, pipenv_venv_dir, poetry_venv_dir


def test_central_env_formulas_match_real_tools():
    # Inputs and names from real runs on 2026-10-06: Poetry 2.5.1 `poetry env use`,
    # Pipenv 2026.8.0 `pipenv --python`, Hatch 1.18.1 `hatch env create` (Linux paths).
    assert poetry_venv_dir("My_Project.X", "/tmp/plan-plan-env/fx/poetry-proj", "3.13", "/v") \
        == "/v/my-project-x-DcZoNDwD-py3.13"
    assert pipenv_venv_dir("/tmp/plan-plan-env/fx/Pipenv Proj(1)", "/w") == "/w/Pipenv_Proj_1_-kTzrCZj8"
    assert hatch_venv_dir("My_Hatch.Proj", "/tmp/plan-plan-env/fx/hatch-proj", "/d") \
        == "/d/env/virtual/my-hatch-proj/xbEb4iGN/my-hatch-proj"


def test_central_env_formulas_use_the_realpath(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    for fn in (lambda d: poetry_venv_dir("p", d, "3.12", "/v"), lambda d: pipenv_venv_dir(d, "/w"),
               lambda d: hatch_venv_dir("p", d, "/d")):
        assert fn(str(tmp_path / "link")) == fn(str(real))


from graph_generator.py_envs import detect_env
from graph_generator.py_units import discover_units


def py_files(root):
    out = []
    for dp, dn, fn in os.walk(str(root)):
        dn[:] = [d for d in dn if not d.startswith(".") and d not in ("venv", "env", "envs")]
        out += [os.path.relpath(os.path.join(dp, f), str(root)).replace(os.sep, "/")
                for f in fn if f.endswith(".py")]
    return sorted(out)


def detect(repo, rel, home, environ=None):
    units = discover_units(str(repo), py_files(repo), "repo")
    unit = next(u for u in units if u.root == rel)
    return detect_env(unit, str(repo), units, home=str(home), environ=environ or {})


def test_override_prefix_and_interpreter_path(tmp_path):
    prefix = mkvenv(tmp_path / "custom", "3.11")
    write(tmp_path, "repo/requirements.txt", "six\n")
    write(tmp_path, "repo/m.py")
    units = discover_units(str(tmp_path / "repo"), ["m.py"], "repo")
    for given in (str(tmp_path / "custom"), str(tmp_path / "custom" / "bin" / "python")):
        if given.endswith("python"):
            write(tmp_path, "custom/bin/python")
        env = detect_env(units[0], str(tmp_path / "repo"), units, override_prefix=given,
                         home=str(tmp_path), environ={})
        assert (env.prefix, env.source, env.kind, env.python_version) == (prefix, "override", "venv", "3.11")


def test_pdm_python_venv_and_pep582(tmp_path):
    home = tmp_path / "home"
    venv = mkvenv(tmp_path / "repo" / "a" / ".venv", "3.12")
    write(tmp_path, "repo/a/pyproject.toml", '[project]\nname = "a"\n[tool.pdm]\n')
    write(tmp_path, "repo/a/.pdm-python", os.path.join(venv, "bin", "python") + "\n")
    write(tmp_path, "repo/a/a.py")
    env = detect(tmp_path / "repo", "a", home)
    assert (env.source, env.kind, env.prefix) == ("pdm-python", "venv", venv)
    write(tmp_path, "repo/b/pyproject.toml", '[project]\nname = "b"\n[tool.pdm]\n')
    write(tmp_path, "repo/b/.pdm-python", "/usr/bin/python3.11\n")
    write(tmp_path, "repo/b/b.py")
    for v in ("3.11", "3.12"):
        os.makedirs(tmp_path / "repo" / "b" / "__pypackages__" / v / "lib")
    env = detect(tmp_path / "repo", "b", home)
    lib = os.path.realpath(str(tmp_path / "repo" / "b" / "__pypackages__" / "3.11" / "lib"))
    assert (env.kind, env.source, env.python_version, env.extra_paths, env.site_packages) == \
        ("pep582", "pdm-python", "3.11", (lib,), ())
    assert env.prefix == os.path.dirname(lib)
    write(tmp_path, "repo/b/.pdm-python", "/opt/pythons/3.12.4/bin/python\n")
    assert detect(tmp_path / "repo", "b", home).python_version == "3.12"
    write(tmp_path, "repo/b/.pdm-python", "/usr/bin/python\n")
    env = detect(tmp_path / "repo", "b", home)
    assert env.python_version is None and env.extra_paths[0].endswith(os.path.join("3.12", "lib"))


def test_unit_venv_dir_symlink_and_file(tmp_path):
    home = tmp_path / "home"
    write(tmp_path, "repo/a/requirements.txt", "")
    write(tmp_path, "repo/a/a.py")
    venv = mkvenv(tmp_path / "repo" / "a" / ".venv")
    assert detect(tmp_path / "repo", "a", home).prefix == venv
    target = mkvenv(tmp_path / "elsewhere" / "env1")
    write(tmp_path, "repo/b/requirements.txt", "")
    write(tmp_path, "repo/b/b.py")
    (tmp_path / "repo" / "b" / ".venv").symlink_to(tmp_path / "elsewhere" / "env1")
    assert detect(tmp_path / "repo", "b", home).prefix == target
    write(tmp_path, "repo/c/requirements.txt", "")
    write(tmp_path, "repo/c/c.py")
    write(tmp_path, "repo/c/.venv", "../../elsewhere/env1\n")
    assert detect(tmp_path / "repo", "c", home).prefix == target
    named = mkvenv(tmp_path / "workon" / "myenv")
    write(tmp_path, "repo/d/requirements.txt", "")
    write(tmp_path, "repo/d/d.py")
    write(tmp_path, "repo/d/.venv", "myenv\n")
    env = detect(tmp_path / "repo", "d", home, {"WORKON_HOME": str(tmp_path / "workon")})
    assert (env.prefix, env.source) == (named, "unit-venv")


def test_pixi_and_uv_workspace(tmp_path):
    home = tmp_path / "home"
    write(tmp_path, "repo/px/pixi.toml", "[workspace]\n")
    write(tmp_path, "repo/px/p.py")
    pixi = mkconda(tmp_path / "repo" / "px" / ".pixi" / "envs" / "default", "3.12")
    env = detect(tmp_path / "repo", "px", home)
    assert (env.prefix, env.kind, env.source, env.python_version) == (pixi, "pixi", "pixi", "3.12")
    write(tmp_path, "ws/pyproject.toml", '[tool.uv.workspace]\nmembers = ["packages/*"]\n')
    write(tmp_path, "ws/packages/alpha/pyproject.toml", '[project]\nname = "alpha"\n')
    write(tmp_path, "ws/packages/alpha/alpha/__init__.py")
    root_venv = mkvenv(tmp_path / "ws" / ".venv", "3.13")
    env = detect(tmp_path / "ws", "packages/alpha", home)
    assert (env.prefix, env.source, env.python_version) == (root_venv, "uv-workspace", "3.13")


def poetry_unit(tmp_path, extra=""):
    write(tmp_path, "repo/p/pyproject.toml", '[tool.poetry]\nname = "My_App"\n' + extra)
    write(tmp_path, "repo/p/app.py")
    return str(tmp_path / "repo" / "p")


def test_poetry_central_env_variants(tmp_path):
    home = tmp_path / "home"
    proj = poetry_unit(tmp_path)
    default_dir = os.path.join(str(home), ".cache", "pypoetry", "virtualenvs")
    old = mkvenv(poetry_venv_dir("My_App", proj, "3.9", default_dir), "3.9")
    new = mkvenv(poetry_venv_dir("My_App", proj, "3.12", default_dir), "3.12")
    env = detect(tmp_path / "repo", "p", home)
    assert (env.prefix, env.source) == (new, "poetry-central")
    base = os.path.basename(new).rsplit("-py", 1)[0]
    write(default_dir, "envs.toml", f'[{base}]\nminor = "3.9"\npatch = "3.9.18"\n')
    assert detect(tmp_path / "repo", "p", home).prefix == old
    custom = tmp_path / "custom-venvs"
    chosen = mkvenv(poetry_venv_dir("My_App", proj, "3.11", str(custom)), "3.11")
    assert detect(tmp_path / "repo", "p", home, {"POETRY_VIRTUALENVS_PATH": str(custom)}).prefix == chosen
    write(home, ".config/pypoetry/config.toml",
          '[virtualenvs]\npath = "{cache-dir}/envs"\ncache-dir = "unused"\n')
    via_cfg = mkvenv(poetry_venv_dir("My_App", proj, "3.10",
                                     os.path.join(str(home), ".cache", "pypoetry", "envs")), "3.10")
    assert detect(tmp_path / "repo", "p", home).prefix == via_cfg
    write(proj, "poetry.toml", '[virtualenvs]\npath = "~/local-venvs"\n')
    local = mkvenv(poetry_venv_dir("My_App", proj, "3.12", os.path.join(str(home), "local-venvs")))
    assert detect(tmp_path / "repo", "p", home).prefix == local


def test_pipenv_central_env(tmp_path):
    home = tmp_path / "home"
    write(tmp_path, "repo/Pip App/Pipfile", "[packages]\n")
    write(tmp_path, "repo/Pip App/a.py")
    proj = str(tmp_path / "repo" / "Pip App")
    default = mkvenv(pipenv_venv_dir(proj, os.path.join(str(home), ".local", "share", "virtualenvs")))
    env = detect(tmp_path / "repo", "Pip App", home)
    assert (env.prefix, env.source) == (default, "pipenv")
    xdg = mkvenv(pipenv_venv_dir(proj, str(tmp_path / "xdg" / "virtualenvs")))
    assert detect(tmp_path / "repo", "Pip App", home, {"XDG_DATA_HOME": str(tmp_path / "xdg")}).prefix == xdg
    custom = mkvenv(tmp_path / "wh" / "chosen")
    env = detect(tmp_path / "repo", "Pip App", home,
                 {"WORKON_HOME": str(tmp_path / "wh"), "PIPENV_CUSTOM_VENV_NAME": "chosen"})
    assert env.prefix == custom


def test_hatch_central_env_and_path_option(tmp_path):
    home = tmp_path / "home"
    write(tmp_path, "repo/h/pyproject.toml",
          '[project]\nname = "Hatch.App"\n[build-system]\nbuild-backend = "hatchling.build"\n')
    write(tmp_path, "repo/h/h.py")
    proj = str(tmp_path / "repo" / "h")
    default = mkvenv(hatch_venv_dir("Hatch.App", proj, os.path.join(str(home), ".local", "share", "hatch")))
    env = detect(tmp_path / "repo", "h", home)
    assert (env.prefix, env.source) == (default, "hatch")
    data = mkvenv(hatch_venv_dir("Hatch.App", proj, str(tmp_path / "hd")))
    assert detect(tmp_path / "repo", "h", home, {"HATCH_DATA_DIR": str(tmp_path / "hd")}).prefix == data
    write(home, ".config/hatch/config.toml", f'[dirs]\ndata = "{tmp_path / "cfgdata"}"\n')
    via_cfg = mkvenv(hatch_venv_dir("Hatch.App", proj, str(tmp_path / "cfgdata")))
    assert detect(tmp_path / "repo", "h", home).prefix == via_cfg
    write(tmp_path, "repo/h/hatch.toml", '[envs.default]\npath = ".hatchenv"\n')
    with open(os.path.join(proj, "pyproject.toml"), "a", encoding="utf-8") as f:
        f.write('[tool.hatch.envs.default]\npath = ".envs/default"\n')
    option = mkvenv(tmp_path / "repo" / "h" / ".envs" / "default")
    assert detect(tmp_path / "repo", "h", home).prefix == option


def test_conda_prefix_name_lookup_order(tmp_path):
    home = tmp_path / "home"
    explicit = mkconda(tmp_path / "opt" / "explicit")
    write(tmp_path, "repo/c1/environment.yml", f"name: ignored\nprefix: {explicit}\n")
    write(tmp_path, "repo/c1/m.py")
    env = detect(tmp_path / "repo", "c1", home)
    assert (env.prefix, env.kind, env.source, env.python_version) == (explicit, "conda", "conda", "3.11")
    write(tmp_path, "repo/c2/environment.yaml", "name: iryo\ndependencies: [python=3.11]\n")
    write(tmp_path, "repo/c2/m.py")
    mini = mkconda(home / "miniconda3" / "envs" / "iryo")
    assert detect(tmp_path / "repo", "c2", home).prefix == mini
    user = mkconda(home / ".conda" / "envs" / "iryo")
    assert detect(tmp_path / "repo", "c2", home).prefix == user
    listed = mkconda(tmp_path / "anywhere" / "iryo")
    write(home, ".conda/environments.txt", f"{tmp_path / 'other'}\n{listed}\n")
    assert detect(tmp_path / "repo", "c2", home).prefix == listed
    via_var = mkconda(tmp_path / "envsdir" / "iryo")
    assert detect(tmp_path / "repo", "c2", home, {"CONDA_ENVS_PATH": str(tmp_path / "envsdir")}).prefix == via_var


def test_child_pyvenv_low_confidence_and_nothing(tmp_path):
    home = tmp_path / "home"
    write(tmp_path, "repo/a/requirements.txt", "")
    write(tmp_path, "repo/a/a.py")
    venv = mkvenv(tmp_path / "repo" / "a" / "myenv")
    env = detect(tmp_path / "repo", "a", home)
    assert (env.prefix, env.source, env.confidence) == (venv, "child-pyvenv", "low")
    write(tmp_path, "repo/b/requirements.txt", "")
    write(tmp_path, "repo/b/b.py")
    assert detect(tmp_path / "repo", "b", home) is None


def test_step_order_pdm_python_beats_venv_and_venv_beats_central(tmp_path):
    home = tmp_path / "home"
    poetry_unit(tmp_path, '[tool.pdm]\n')
    proj = str(tmp_path / "repo" / "p")
    mkvenv(poetry_venv_dir("My_App", proj, "3.12",
                           os.path.join(str(home), ".cache", "pypoetry", "virtualenvs")))
    in_project = mkvenv(tmp_path / "repo" / "p" / ".venv")
    assert detect(tmp_path / "repo", "p", home).source == "unit-venv"
    other = mkvenv(tmp_path / "pdmenv")
    write(proj, ".pdm-python", os.path.join(other, "bin", "python"))
    env = detect(tmp_path / "repo", "p", home)
    assert (env.prefix, env.source) == (other, "pdm-python")
    assert in_project != other


from graph_generator import py_envs
from graph_generator.py_envs import stdlib_modules, stub_distributions, typeshed_dir


def fake_typeshed(root):
    write(root, "stdlib/VERSIONS", "# comment\n\nasyncio: 3.4-\nasyncio.taskgroups: 3.11-\n"
                                   "distutils: 3.0-3.11\ntomllib: 3.11-\n_ast: 3.0-  # trailing\n")
    write(root, "stubs/PyYAML/METADATA.toml", "")
    write(root, "stubs/PyYAML/yaml/__init__.pyi")
    write(root, "stubs/pywin32/win32api.pyi")
    write(root, "stubs/pywin32/win32/__init__.pyi")
    write(root, "stubs/pywin32/@tests/stubtest_allowlist.txt")
    return str(root)


@pytest.mark.parametrize("version,expected", [
    ("3.10", {"asyncio", "distutils", "_ast"}),
    ("3.11", {"asyncio", "distutils", "tomllib", "_ast"}),
    ("3.12", {"asyncio", "tomllib", "_ast"}),
])
def test_stdlib_modules_by_version(tmp_path, version, expected):
    assert stdlib_modules(version, fake_typeshed(tmp_path / "ts")) == frozenset(expected)


def test_stub_distributions(tmp_path):
    assert stub_distributions(fake_typeshed(tmp_path / "ts")) == {
        "pyyaml": frozenset({"yaml"}), "pywin32": frozenset({"win32api", "win32"})}


def test_typeshed_dir_finds_bundled_copy(tmp_path, monkeypatch):
    pkg = tmp_path / "site" / "pyright"
    fake_typeshed(pkg / "dist" / "dist" / "typeshed-fallback")
    spec = types.SimpleNamespace(submodule_search_locations=[str(pkg)])
    monkeypatch.setattr(py_envs.importlib.util, "find_spec", lambda name: spec)
    assert typeshed_dir() == os.path.realpath(str(pkg / "dist" / "dist" / "typeshed-fallback"))
    assert "asyncio" in stdlib_modules("3.12")
    monkeypatch.setattr(py_envs.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(FileNotFoundError, match="pyright"):
        typeshed_dir()


@pytest.mark.lsp
def test_typeshed_dir_real_pyright():
    root = typeshed_dir()
    assert root.endswith("typeshed-fallback")
    assert {"os", "asyncio", "tomllib"} <= stdlib_modules("3.12", root)
    assert "distutils" not in stdlib_modules("3.12", root)
    assert "yaml" in stub_distributions(root)["pyyaml"]


from graph_generator.py_envs import (
    discover, discovery_json, read_provision_record, requires_python_floor, unit_python_version)

MANAGER_VARS = ("POETRY_CONFIG_DIR", "POETRY_CACHE_DIR", "POETRY_VIRTUALENVS_PATH", "WORKON_HOME",
                "PIPENV_CUSTOM_VENV_NAME", "HATCH_DATA_DIR", "HATCH_CONFIG", "XDG_CONFIG_HOME",
                "XDG_CACHE_HOME", "XDG_DATA_HOME", "CONDA_ENVS_PATH", "CONDA_ENVS_DIRS",
                "MAMBA_ROOT_PREFIX", "VIRTUAL_ENV", "CONDA_PREFIX")


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in MANAGER_VARS:
        monkeypatch.delenv(var, raising=False)
    return home


@pytest.mark.parametrize("spec,floor", [
    (">=3.10", "3.10"), (">=3.9,<4", "3.9"), ("~=3.11", "3.11"), ("==3.12.*", "3.12"),
    ("^3.10", "3.10"), ("3.11", "3.11"), (">3.8, !=3.9.*", "3.8"), ("<3.13", None),
    (">=3", None), (None, None), (">=3.12 || >=3.10", "3.10"),
    (">=2.7, !=3.0.*", None), ("~=2.7", None), (">=2.7,>=3.9", "3.9"),
])
def test_requires_python_floor(spec, floor):
    assert requires_python_floor(spec) == floor


def build_repo(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "libs/a/pyproject.toml", '[project]\nname = "a"\nrequires-python = ">=3.11"\n')
    write(repo, "libs/a/src/a/__init__.py")
    write(repo, "libs/b/pyproject.toml", '[project]\nname = "b"\n')
    write(repo, "libs/b/b/__init__.py")
    write(repo, "tools/run.py")
    return repo


def test_discover_empty_envs_and_versions(tmp_path, fake_home):
    repo = build_repo(tmp_path)
    out = tmp_path / "out"
    disc = discover(str(repo), py_files(repo), "Repo", out_dir=str(out), interpreter=None,
                    units_manifest=None, python_version=None, platform="Linux")
    assert [u.key for u in disc.units] == ["repo", "a", "b"]
    assert disc.unit_of_file == {"libs/a/src/a/__init__.py": "a", "libs/b/b/__init__.py": "b",
                                 "tools/run.py": "repo"}
    assert disc.envs["a"].prefix == os.path.realpath(str(out / "lsp" / "empty-env-3.11"))
    assert disc.envs["b"].prefix == os.path.realpath(str(out / "lsp" / "empty-env-3.12"))
    assert (disc.python_version, disc.python_version_known, disc.platform) == ("3.12", False, "Linux")
    assert unit_python_version(disc, "a") == "3.11"
    assert unit_python_version(disc, "b") == "3.12"


def test_discover_versions_from_interpreters_and_explicit(tmp_path, fake_home):
    repo = build_repo(tmp_path)
    for unit in ("a", "b"):
        mkvenv(repo / "libs" / unit / ".venv", "3.13")
    write(repo, "requirements.txt", "")
    mkvenv(repo / ".venv", "3.13")
    kwargs = dict(out_dir=str(tmp_path / "out"), interpreter=None, units_manifest=None,
                  platform="Darwin")
    disc = discover(str(repo), py_files(repo), "repo", python_version=None, **kwargs)
    assert (disc.python_version, disc.python_version_known) == ("3.13", True)
    assert {u.key: disc.envs[u.key].source for u in disc.units} == {
        "repo": "unit-venv", "a": "unit-venv", "b": "unit-venv"}
    disc = discover(str(repo), py_files(repo), "repo", python_version="3.12", **kwargs)
    assert (disc.python_version, disc.python_version_known) == ("3.12", True)
    assert disc.envs["a"].python_version == "3.13"
    assert unit_python_version(disc, "a") == "3.12"


def test_discover_pep582_override_manifest_and_warnings(tmp_path, fake_home):
    repo = tmp_path / "repo"
    write(repo, "p/pyproject.toml", '[project]\nname = "p"\n[tool.pdm]\n')
    write(repo, "p/.pdm-python", "/usr/bin/python3.12\n")
    write(repo, "p/p.py")
    (repo / "p" / "__pypackages__" / "3.12" / "lib").mkdir(parents=True)
    write(repo, "q/requirements.txt", "")
    write(repo, "q/q.py")
    mkvenv(repo / "q" / "oddname", "3.12")
    write(repo, "r/setup.py", "from setuptools import setup\nsetup(name='q')\n")
    write(repo, "r/r.py")
    manifest_env = mkvenv(tmp_path / "menv", "3.12")
    manifest = write(tmp_path, "units.json", json.dumps({"units": [
        {"key": "q@r", "env": {"prefix": str(tmp_path / "menv")}}]}))
    disc = discover(str(repo), py_files(repo), "repo", out_dir=str(tmp_path / "out"),
                    interpreter=None, units_manifest=manifest, python_version=None,
                    platform="Linux")
    p = disc.envs["p"]
    lib = os.path.realpath(str(repo / "p" / "__pypackages__" / "3.12" / "lib"))
    assert (p.kind, p.source, p.prefix, p.python_version) == (
        "pep582", "pdm-python", os.path.dirname(lib), "3.12")
    assert (p.extra_paths, p.site_packages) == ((lib,), ())
    assert (disc.envs["q@r"].source, disc.envs["q@r"].prefix) == ("manifest", manifest_env)
    assert disc.python_version_known is True
    assert any("low confidence" in w for w in disc.warnings)
    assert any("keyed 'q@r'" in w for w in disc.warnings)
    forced = mkvenv(tmp_path / "forced", "3.10")
    disc = discover(str(repo), py_files(repo), "repo", out_dir=str(tmp_path / "out"),
                    interpreter=str(tmp_path / "forced"), units_manifest=None,
                    python_version=None, platform="Linux")
    assert {e.prefix for e in disc.envs.values()} == {forced}
    assert {e.source for e in disc.envs.values()} == {"override"}


def test_discover_warns_on_unreadable_editable_hook(tmp_path, fake_home):
    repo = tmp_path / "repo"
    write(repo, "requirements.txt", "")
    write(repo, "m.py")
    sp = repo / ".venv" / "lib" / "python3.12" / "site-packages"
    write(repo, ".venv/pyvenv.cfg", "version = 3.12.0\n")
    write(sp, "__editable__.magic-1.0.pth", "import magic_hook; magic_hook.install()\n")
    dist_info(sp, "magic", "1.0", ["__editable__.magic-1.0.pth"],
              {"url": "file:///x/magic", "dir_info": {"editable": True}})
    disc = discover(str(repo), ["m.py"], "repo", out_dir=str(tmp_path / "out"), interpreter=None,
                    units_manifest=None, python_version=None, platform="Linux")
    assert any("editable install magic" in w for w in disc.warnings)


def test_discovery_json_and_provision_record(tmp_path, fake_home):
    repo = build_repo(tmp_path)
    disc = discover(str(repo), py_files(repo), "repo", out_dir=str(tmp_path / "out"),
                    interpreter=None, units_manifest=None, python_version="3.12", platform="Linux")
    prov = mkvenv(tmp_path / "out" / "envs" / "b")
    write(prov, "codedoc-provision.json", json.dumps({"failures": [{"requirement": "x", "reason": "no-wheel"}]}))
    disc.envs["b"] = Env(prefix=prov, kind="provisioned", source="provisioned", python_version="3.12")
    doc = discovery_json(disc)
    assert doc["version"] == 1 and doc["repo"] == "repo"
    assert doc["python_version"] == {"value": "3.12", "known": True}
    b = next(u for u in doc["units"] if u["key"] == "b")
    assert b == {"key": "b", "display_name": "b", "root": "libs/b", "managers": ["none"],
                 "import_roots": ["libs/b"], "in_repo_deps": [], "declared_deps": [],
                 "env": {"prefix": prov, "source": "provisioned", "python_version": "3.12",
                         "kind": "provisioned"},
                 "group": None, "provisioned": True,
                 "provision_failures": [{"requirement": "x", "reason": "no-wheel"}]}
    assert [k for k in doc if k not in ("version", "repo", "python_version", "units")] == [
        "execution_environments", "peers", "hidden_peer_entries", "duplicate_packages", "views",
        "warnings"]
    assert read_provision_record(str(tmp_path / "nowhere")) is None

def test_discover_replaces_envs_without_python3_site_packages(tmp_path, fake_home):
    repo = tmp_path / "repo"
    write(repo, "old/requirements.txt", "")
    write(repo, "old/m.py")
    write(repo, "old/.venv/pyvenv.cfg", "version = 2.7.18\n")
    os.makedirs(repo / "old" / ".venv" / "lib" / "python2.7" / "site-packages")
    disc = discover(str(repo), py_files(repo), "repo", out_dir=str(tmp_path / "out"),
                    interpreter=None, units_manifest=None, python_version=None, platform="Linux")
    env = disc.envs["old"]
    assert (env.kind, env.python_version) == ("empty", "3.12")
    assert env.prefix == os.path.realpath(str(tmp_path / "out" / "lsp" / "empty-env-3.12"))
    assert disc.python_version_known is False
    assert any("no lib/python3.X/site-packages" in w for w in disc.warnings)


def test_discover_warns_on_renamed_mapping_and_shared_names(tmp_path, fake_home):
    repo = tmp_path / "repo"
    write(repo, "tools/a/setup.py", "from setuptools import setup\nsetup(name='tool')\n")
    write(repo, "tools/a/a.py")
    write(repo, "tools/b/setup.py", "from setuptools import setup\nsetup(name='Tool')\n")
    write(repo, "tools/b/b.py")
    write(repo, "app/requirements.txt", "tool\n")
    write(repo, "app/m.py")
    lib = tmp_path / "ext" / "lib"
    lib.mkdir(parents=True)
    sp = repo / "app" / ".venv" / "lib" / "python3.12" / "site-packages"
    write(repo, "app/.venv/pyvenv.cfg", "version = 3.12.0\n")
    write(sp, "__editable__.ren-1.0.pth", "import __editable___ren_1_0_finder\n")
    write(sp, "__editable___ren_1_0_finder.py", f"MAPPING = {{'pkg': '{lib}'}}\n")
    dist_info(sp, "ren", "1.0", ["__editable__.ren-1.0.pth", "__editable___ren_1_0_finder.py"],
              {"url": "file:///x/ren", "dir_info": {"editable": True}})
    disc = discover(str(repo), py_files(repo), "repo", out_dir=str(tmp_path / "out"),
                    interpreter=None, units_manifest=None, python_version="3.12", platform="Linux")
    assert os.path.realpath(str(tmp_path / "ext")) not in disc.envs["app"].extra_paths
    assert any("editable install ren" in w and "MAPPING maps 'pkg'" in w for w in disc.warnings)
    assert any("dependency 'tool' names 2 units (tool, tool@tools/b); tool is used" in w
               for w in disc.warnings)
