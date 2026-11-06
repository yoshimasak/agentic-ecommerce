import json
import os

import pytest

from graph_generator.py_units import declared_requirements, setup_py_literals


def write(root, rel, text=""):
    path = os.path.join(str(root), rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def test_declared_requirements_every_format(tmp_path):
    write(tmp_path, "u/pyproject.toml", """
[project]
name = "u"
requires-python = ">=3.11"
dependencies = ["Requests[socks]>=2.0 ; python_version >= '3.8'", "local @ file:///${PROJECT_ROOT}/../lib",
                "urldep @ https://example.org/urldep-1.0-py3-none-any.whl"]
[project.optional-dependencies]
yaml = ["PyYAML"]
[dependency-groups]
dev = ["pytest", {include-group = "other"}]
[tool.poetry.dependencies]
python = "^3.11"
attrs = "^23.1"
shared = {path = "../shared", develop = true}
gitdep = {git = "https://example.org/gitdep.git", branch = "main"}
[tool.poetry.group.test.dependencies]
hypothesis = [{version = "^6", python = "<3.13"}, {version = "^5", python = ">=3.13"}]
[tool.pdm.dev-dependencies]
lint = ["ruff", "-e file:///${PROJECT_ROOT}/../tools#egg=tools"]
[tool.hatch.envs.default]
dependencies = ["coverage"]
extra-dependencies = ["mypy"]
[tool.uv]
dev-dependencies = ["black"]
[tool.uv.sources]
Requests = {path = "../vendored/requests"}
""")
    write(tmp_path, "u/Pipfile", '[packages]\nflask = "*"\n[dev-packages]\nsibling = {path = "../sib", editable = true}\n')
    write(tmp_path, "u/setup.cfg", "[metadata]\nname = u\n[options]\ninstall_requires =\n    click>=8\n"
                                   "[options.extras_require]\ncli =\n    rich\n")
    write(tmp_path, "u/setup.py", "from setuptools import setup\nsetup(install_requires=['toml'],"
                                  " extras_require={'x': ['ujson']})\n")
    write(tmp_path, "u/requirements.txt", "-r requirements-base.txt\n-c constraints.txt\n"
                                          "--index-url https://example.org/simple\n"
                                          "six==1.16 \\\n  --hash=sha256:abc\n# comment\n"
                                          "-e ../editable_dir\n./wheel_dir\n"
                                          "git+https://example.org/x.git\n"
                                          "git+https://example.org/v.git#egg=vcsdep\n")
    write(tmp_path, "u/requirements-base.txt", "idna  # inline comment\n")
    write(tmp_path, "u/environment.yml",
          "name: e\ndependencies:\n  - python=3.12\n  - pip\n  - conda-forge::numpy>=1.26\n"
          "  - pip:\n    - python-dateutil\n    - -e ../condapip\n")
    deps = declared_requirements(str(tmp_path / "u"))
    named = {d["key"]: d for d in deps if d["key"]}
    for key in ("requests", "local", "urldep", "gitdep", "vcsdep", "pyyaml", "pytest", "attrs",
                "shared", "hypothesis", "ruff",
                "tools", "coverage", "mypy", "black", "flask", "sibling", "click", "rich", "toml",
                "ujson", "idna", "six", "numpy", "python-dateutil"):
        assert key in named, key
    assert "python" not in named and "pip" not in named
    base = str(tmp_path)
    assert named["requests"]["path"] == os.path.join(base, "vendored", "requests")
    assert named["requests"]["marker"] == "python_version >= '3.8'"
    assert named["requests"]["spec"] == ">=2.0"
    assert named["local"]["path"] == os.path.join(base, "lib")
    assert named["shared"]["path"] == os.path.join(base, "shared")
    assert named["tools"]["path"] == os.path.join(base, "tools")
    assert named["sibling"]["path"] == os.path.join(base, "sib")
    assert named["attrs"]["style"] == "poetry" and named["attrs"]["spec"] == "^23.1"
    assert named["flask"]["style"] == "pipfile" and named["flask"]["spec"] == "*"
    assert named["numpy"]["style"] == "conda"
    assert named["six"]["spec"] == "==1.16"
    assert named["gitdep"]["url"] == "git+https://example.org/gitdep.git"
    assert named["urldep"]["url"] == "https://example.org/urldep-1.0-py3-none-any.whl"
    assert named["vcsdep"]["url"] == "git+https://example.org/v.git#egg=vcsdep"
    assert named["local"]["url"] is None and named["requests"]["url"] is None
    nameless = sorted(d["path"] for d in deps if d["key"] is None)
    assert nameless == [os.path.join(base, "condapip"), os.path.join(base, "editable_dir"),
                        os.path.join(base, "u", "wheel_dir")]


@pytest.mark.parametrize("line,expected", [
    ("-r base.txt", [("idna", None)]),
    ("-rbase.txt", [("idna", None)]),
    ("--requirement=base.txt", [("idna", None)]),
    ("-c pins.txt", []),
    ("-e ../lib", [(None, "lib")]),
    ("--editable=../lib#egg=libdist", [("libdist", "lib")]),
    ("--index-url https://example.org/simple", []),
    ("git+https://example.org/x.git", []),
    ("git+https://example.org/x.git#egg=vcs", [("vcs", None)]),
    ("pkg @ file:///${PROJECT_ROOT}/../lib", [("pkg", "lib")]),
    ("six==1.16 --hash=sha256:abc", [("six", None)]),
])
def test_requirement_option_forms(tmp_path, line, expected):
    write(tmp_path, "u/requirements.txt", line + "\n")
    write(tmp_path, "u/base.txt", "idna\n")
    got = [(d["key"], os.path.basename(d["path"]) if d["path"] else None)
           for d in declared_requirements(str(tmp_path / "u"))]
    assert got == expected


def test_setup_py_literals_are_read_never_executed(tmp_path):
    marker = tmp_path / "executed"
    path = write(tmp_path, "p/setup.py",
                 f"open({str(marker)!r}, 'w').write('x')\nfrom setuptools import setup\n"
                 "setup(name='lit', install_requires=['six>=1'], python_requires='>=3.10',\n"
                 "      version=open('V').read())\n")
    assert setup_py_literals(path) == {"name": "lit", "install_requires": ["six>=1"],
                                       "python_requires": ">=3.10"}
    assert setup_py_literals(str(tmp_path / "missing.py")) == {}
    write(tmp_path, "bad/setup.py", "setup(name=\n")
    assert setup_py_literals(str(tmp_path / "bad" / "setup.py")) == {}
    assert not marker.exists()


from graph_generator.py_model import Unit
from graph_generator.py_units import (
    assign_files, dependency_closure, discover_units, read_units_manifest, uv_workspace_root)


def py_files(root):
    out = []
    for dp, dn, fn in os.walk(str(root)):
        dn[:] = [d for d in dn if not d.startswith(".")]
        out += [os.path.relpath(os.path.join(dp, f), str(root)).replace(os.sep, "/")
                for f in fn if f.endswith(".py")]
    return sorted(out)


def units_of(root, repo="repo", manifest=None):
    return discover_units(str(root), py_files(root), repo, manifest)


@pytest.mark.parametrize("marker,text,is_unit", [
    ("pyproject.toml", '[project]\nname = "a"\n', True),
    ("pyproject.toml", '[tool.poetry]\nname = "a"\n', True),
    ("pyproject.toml", "[tool.hatch.build]\n", True),
    ("pyproject.toml", "[tool.pdm]\n", True),
    ("pyproject.toml", "[tool.pixi.workspace]\n", True),
    ("pyproject.toml", '[build-system]\nrequires = ["setuptools"]\n', True),
    ("pyproject.toml", "[tool.ruff]\nline-length = 100\n", False),
    ("pyproject.toml", '[tool.uv.workspace]\nmembers = ["x/*"]\n', False),
    ("setup.cfg", "[metadata]\nname = a\n", True),
    ("setup.cfg", "[flake8]\nmax-line-length = 100\n", False),
    ("setup.py", "from setuptools import setup\nsetup()\n", True),
    ("Pipfile", "[packages]\n", True),
    ("environment.yml", "name: a\n", True),
    ("environment.yaml", "name: a\n", True),
    ("pixi.toml", "[workspace]\n", True),
    ("requirements-dev.txt", "pytest\n", True),
])
def test_unit_root_markers(tmp_path, marker, text, is_unit):
    write(tmp_path, f"proj/{marker}", text)
    write(tmp_path, "proj/mod.py")
    units = units_of(tmp_path, repo="My_Repo")
    roots = {u.root: u for u in units}
    assert ("proj" in roots) is is_unit
    if not is_unit:
        assert roots[""].is_repo_unit and roots[""].key == "my-repo"


def test_ownership_deepest_root_and_repo_unit(tmp_path):
    write(tmp_path, "libs/a/pyproject.toml", '[project]\nname = "a"\n')
    write(tmp_path, "libs/a/a/x.py")
    write(tmp_path, "libs/a/plugins/b/setup.py", "from setuptools import setup\nsetup(name='b')\n")
    write(tmp_path, "libs/a/plugins/b/b.py")
    write(tmp_path, "tools/run.py")
    units = units_of(tmp_path, repo="iryo")
    owner = assign_files(units, py_files(tmp_path))
    assert owner == {"libs/a/a/x.py": "a", "libs/a/plugins/b/b.py": "b",
                     "libs/a/plugins/b/setup.py": "b", "tools/run.py": "iryo"}
    repo_unit = next(u for u in units if u.is_repo_unit)
    assert (repo_unit.root, repo_unit.display_name, repo_unit.managers) == ("", "iryo", ("none",))


def test_no_repo_unit_when_root_is_a_unit(tmp_path):
    write(tmp_path, "requirements.txt", "six\n")
    write(tmp_path, "app/main.py")
    units = units_of(tmp_path)
    assert [(u.root, u.is_repo_unit, u.managers) for u in units] == [("", False, ("pip",))]


@pytest.mark.parametrize("files,expected", [
    ({"pyproject.toml": '[project]\nname = "From.Project"\n[tool.poetry]\nname = "x"\n',
      "setup.cfg": "[metadata]\nname = y\n"}, "From.Project"),
    ({"pyproject.toml": '[tool.poetry]\nname = "From_Poetry"\n',
      "setup.cfg": "[metadata]\nname = y\n"}, "From_Poetry"),
    ({"setup.cfg": "[metadata]\nname = from-cfg\n",
      "setup.py": "from setuptools import setup\nsetup(name='z')\n"}, "from-cfg"),
    ({"setup.cfg": "[metadata]\nname = attr: pkg.NAME\n",
      "setup.py": "from setuptools import setup\nsetup(name='from_setup_py')\n"}, "from_setup_py"),
    ({"setup.py": "from setuptools import setup\nNAME = 'n'\nsetup(name=NAME)\n"}, "Dir_Name"),
    ({"requirements.txt": "six\n"}, "Dir_Name"),
])
def test_name_chain(tmp_path, files, expected):
    for rel, text in files.items():
        write(tmp_path, f"Dir_Name/{rel}", text)
    write(tmp_path, "Dir_Name/m.py")
    unit = next(u for u in units_of(tmp_path) if u.root == "Dir_Name")
    assert unit.display_name == expected
    assert unit.key == expected.lower().replace("_", "-").replace(".", "-")


def test_setup_py_unit_is_read_never_executed(tmp_path):
    marker = tmp_path / "executed"
    write(tmp_path, "p/setup.py",
          f"open({str(marker)!r}, 'w').write('x')\nfrom setuptools import setup\n"
          "setup(name='lit', install_requires=['six>=1'], python_requires='>=3.10')\n")
    unit = next(u for u in units_of(tmp_path) if u.root == "p")
    assert (unit.key, unit.declared_deps, unit.requires_python) == ("lit", ("six",), ">=3.10")
    assert not marker.exists()


def test_duplicate_unit_names_get_distinct_keys(tmp_path):
    write(tmp_path, "tools/a/setup.py", "from setuptools import setup\nsetup(name='tool')\n")
    write(tmp_path, "tools/b/setup.py", "from setuptools import setup\nsetup(name='Tool')\n")
    keys = [u.key for u in units_of(tmp_path)]
    assert keys == ["tool", "tool@tools/b"]


@pytest.mark.parametrize("files,expected", [
    ({"uv.lock": "", "pyproject.toml": '[project]\nname = "a"\n[tool.poetry]\n'}, ("uv", "poetry")),
    ({"poetry.lock": "", "pyproject.toml": '[project]\nname = "a"\n'}, ("poetry",)),
    ({".pdm-python": "/x/bin/python", "pyproject.toml": '[project]\nname = "a"\n'}, ("pdm",)),
    ({"pyproject.toml": '[project]\nname = "a"\n[tool.pdm]\n'}, ("pdm",)),
    ({"pyproject.toml": '[project]\nname = "a"\n[tool.hatch.envs.default]\n'}, ("hatch",)),
    ({"Pipfile": "[packages]\n", "requirements.txt": ""}, ("pipenv", "pip")),
    ({"environment.yml": "name: e\n"}, ("conda",)),
    ({"pixi.toml": "[workspace]\n", "pixi.lock": ""}, ("pixi",)),
    ({"setup.py": "", "setup.cfg": "[metadata]\nname = a\n"}, ("setuptools",)),
    ({"requirements.txt": "six\n"}, ("pip",)),
    ({"pyproject.toml": '[project]\nname = "a"\n'}, ("none",)),
])
def test_managers_recorded_in_order(tmp_path, files, expected):
    for rel, text in files.items():
        write(tmp_path, f"u/{rel}", text)
    write(tmp_path, "u/m.py")
    unit = next(u for u in units_of(tmp_path) if u.root == "u")
    assert unit.managers == expected


def test_uv_workspace_members_excludes_and_lock(tmp_path):
    write(tmp_path, "pyproject.toml",
          '[tool.uv.workspace]\nmembers = ["packages/*"]\nexclude = ["packages/legacy"]\n')
    write(tmp_path, "uv.lock", "version = 1\n")
    for name in ("alpha", "legacy"):
        write(tmp_path, f"packages/{name}/pyproject.toml", f'[project]\nname = "{name}"\n')
        write(tmp_path, f"packages/{name}/{name}/__init__.py")
    write(tmp_path, "packages/alpha/deep/x/pyproject.toml", '[project]\nname = "deep"\n')
    write(tmp_path, "packages/alpha/deep/x/d.py")
    write(tmp_path, "scripts/release.py")
    units = {u.key: u for u in units_of(tmp_path)}
    assert set(units) == {"alpha", "legacy", "deep", "repo"}
    assert uv_workspace_root("packages/alpha", str(tmp_path)) == ""
    assert uv_workspace_root("packages/legacy", str(tmp_path)) is None
    assert uv_workspace_root("packages/alpha/deep/x", str(tmp_path)) is None
    assert units["alpha"].managers == ("uv",) and units["alpha"].lock_file == "uv.lock"
    assert units["legacy"].managers == ("none",) and units["legacy"].lock_file is None
    assert units["repo"].is_repo_unit


def test_in_repo_deps_by_name_and_by_path(tmp_path):
    write(tmp_path, "libs/kernel/pyproject.toml", '[project]\nname = "iryo_kernel"\n')
    write(tmp_path, "libs/kernel/k.py")
    write(tmp_path, "libs/shared/setup.cfg", "[metadata]\nname = renamed-shared\n")
    write(tmp_path, "libs/shared/s.py")
    write(tmp_path, "apps/web/pyproject.toml",
          '[project]\nname = "web"\ndependencies = ["iryo-kernel>=1", "requests", "web"]\n'
          '[tool.poetry.dependencies]\nanything = {path = "../../libs/shared"}\n')
    write(tmp_path, "apps/web/w.py")
    write(tmp_path, "apps/cli/requirements.txt", "-e ../web\nclick\n")
    write(tmp_path, "apps/cli/c.py")
    units = {u.key: u for u in units_of(tmp_path)}
    assert units["web"].in_repo_deps == ("iryo-kernel", "renamed-shared")
    assert units["web"].declared_deps == ("requests",)
    assert units["cli"].in_repo_deps == ("web",)
    assert units["cli"].declared_deps == ("click",)
    assert dependency_closure(list(units.values()))["cli"] == ("web", "iryo-kernel", "renamed-shared")


def test_named_path_deps_outside_the_units_are_declared(tmp_path):
    other = (tmp_path / "elsewhere" / "other").as_uri()
    write(tmp_path, "repo/app/pyproject.toml",
          f'[project]\nname = "app"\ndependencies = ["peerlib", "other @ {other}"]\n'
          '[tool.uv.sources]\npeerlib = {path = "../../peer/peerlib"}\n'
          '[tool.poetry.dependencies]\npoetrypeer = {path = "../../peer/poetrypeer"}\n')
    write(tmp_path, "repo/app/app.py")
    unit = next(u for u in units_of(tmp_path / "repo") if u.root == "app")
    assert unit.declared_deps == ("other", "peerlib", "poetrypeer")
    assert unit.in_repo_deps == ()


def test_requires_python_sources(tmp_path):
    write(tmp_path, "a/pyproject.toml", '[tool.poetry]\nname = "a"\n[tool.poetry.dependencies]\npython = "^3.10"\n')
    write(tmp_path, "b/setup.cfg", "[metadata]\nname = b\n[options]\npython_requires = >=3.9\n")
    write(tmp_path, "c/Pipfile", '[requires]\npython_version = "3.11"\n')
    write(tmp_path, "d/environment.yml", "name: d\ndependencies:\n  - python=3.12\n  - python-dateutil\n")
    for d in "abcd":
        write(tmp_path, f"{d}/m.py")
    got = {u.root: u.requires_python for u in units_of(tmp_path) if not u.is_repo_unit}
    assert got == {"a": "^3.10", "b": ">=3.9", "c": "3.11", "d": "3.12"}


def test_entry_points_from_project_scripts(tmp_path):
    write(tmp_path, "u/pyproject.toml", '[project]\nname = "u"\n[project.scripts]\nrun = "u.cli:main"\n'
                                        '[project.gui-scripts]\nwin = "u.gui:App.run [gui]"\n')
    write(tmp_path, "u/u/cli.py")
    unit = next(u for u in units_of(tmp_path) if u.root == "u")
    assert unit.entry_points == (("run", "u.cli:main"), ("win", "u.gui:App.run"))


def test_fallback_import_roots(tmp_path):
    write(tmp_path, "a/pyproject.toml", '[project]\nname = "a"\n')
    write(tmp_path, "a/src/a/__init__.py")
    write(tmp_path, "b/pyproject.toml", '[project]\nname = "b"\n')
    write(tmp_path, "b/src/__init__.py")
    write(tmp_path, "b/src/m.py")
    roots = {u.root: u.import_roots for u in units_of(tmp_path)}
    assert roots == {"a": ("a/src",), "b": ("b",)}


def test_dependency_closure_breadth_first_with_cycle():
    def unit(key, deps):
        return Unit(key=key, display_name=key, root=key, managers=("none",),
                    import_roots=(key,), in_repo_deps=deps)
    units = [unit("a", ("b", "c")), unit("b", ("d",)), unit("c", ("a", "d")), unit("d", ("b",))]
    assert dependency_closure(units) == {"a": ("b", "c", "d"), "b": ("d",),
                                         "c": ("a", "d", "b"), "d": ("b",)}


def test_units_manifest_overrides_and_adds(tmp_path):
    write(tmp_path, "libs/a/pyproject.toml", '[project]\nname = "a"\n')
    write(tmp_path, "libs/a/a.py")
    write(tmp_path, "weird/place/b/b.py")
    write(tmp_path, "weird/place/b/inner/c.py")
    manifest_path = write(tmp_path, "units.json", json.dumps({"units": [
        {"key": "A", "display_name": "Alpha", "import_roots": ["libs/a/"], "in_repo_deps": ["B_Unit"]},
        {"key": "b_unit", "root": "weird/place/b", "import_roots": ["weird/place"]}]}))
    manifest = read_units_manifest(manifest_path)
    units = {u.key: u for u in units_of(tmp_path, manifest=manifest)}
    assert set(units) == {"a", "b-unit"}
    assert units["a"].display_name == "Alpha" and units["a"].in_repo_deps == ("b-unit",)
    assert units["a"].import_roots == ("libs/a",)
    assert units["b-unit"].root == "weird/place/b" and units["b-unit"].import_roots == ("weird/place",)
    owner = assign_files(list(units.values()), py_files(tmp_path))
    assert owner["weird/place/b/inner/c.py"] == "b-unit"


@pytest.mark.parametrize("doc,message", [
    ([], "expected an object"),
    ({"units": [{"root": "x"}]}, "needs a string 'key'"),
])
def test_units_manifest_validation(tmp_path, doc, message):
    path = write(tmp_path, "m.json", json.dumps(doc))
    with pytest.raises(ValueError, match=message):
        read_units_manifest(path)


def test_units_manifest_new_unit_needs_root(tmp_path):
    write(tmp_path, "a.py")
    with pytest.raises(ValueError, match="needs a 'root'"):
        units_of(tmp_path, manifest={"units": [{"key": "ghost"}]})


@pytest.mark.parametrize("files,expected", [
    ({"pyproject.toml": '[build-system]\nbuild-backend = "setuptools.build_meta"\n'
                        '[project]\nname = "p"\n[tool.setuptools.packages.find]\nwhere = ["lib"]\n',
      "lib/p/__init__.py": ""}, ("u/lib",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "setuptools.build_meta"\n'
                        '[project]\nname = "p"\n[tool.setuptools.package-dir]\n"" = "code"\n',
      "code/p/__init__.py": ""}, ("u/code",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "setuptools.build_meta"\n'
                        '[project]\nname = "p"\n[tool.setuptools.package-dir]\np = "renamed"\n',
      "renamed/__init__.py": ""}, ("u",)),
    ({"pyproject.toml": '[project]\nname = "p"\n[tool.setuptools.packages.find]\nwhere = ["lib"]\n',
      "lib/p/__init__.py": ""}, ("u/lib",)),
    ({"setup.cfg": "[metadata]\nname = p\n[options]\npackage_dir =\n    = src\n",
      "setup.py": "", "src/p/__init__.py": ""}, ("u/src",)),
    ({"setup.cfg": "[metadata]\nname = p\n[options.packages.find]\nwhere = py\n",
      "py/p/__init__.py": ""}, ("u/py",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "hatchling.build"\n[project]\nname = "p"\n'
                        '[tool.hatch.build.targets.wheel]\npackages = ["src/a/p", "other/q"]\n',
      "src/a/p/__init__.py": "", "other/q/__init__.py": ""}, ("u/src/a", "u/other")),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "hatchling.build"\n[project]\nname = "p"\n'
                        '[tool.hatch.build.targets.wheel.sources]\n"lib" = ""\n',
      "lib/p/__init__.py": ""}, ("u/lib",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "hatchling.build"\n[project]\nname = "p"\n'
                        '[tool.hatch.build]\nsources = ["code"]\n',
      "code/p/__init__.py": ""}, ("u/code",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "poetry.core.masonry.api"\n'
                        '[tool.poetry]\nname = "p"\npackages = [{include = "p", from = "lib"},'
                        ' {include = "tests", format = "sdist"}]\n',
      "lib/p/__init__.py": "", "tests/t.py": ""}, ("u/lib",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "pdm.backend"\n[project]\nname = "p"\n'
                        '[tool.pdm.build]\npackage-dir = "pkgs"\n',
      "pkgs/p/__init__.py": ""}, ("u/pkgs",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "uv_build"\n[project]\nname = "p"\n',
      "src/p/__init__.py": ""}, ("u/src",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "uv_build"\n[project]\nname = "p"\n'
                        '[tool.uv.build-backend]\nmodule-root = ""\n',
      "p/__init__.py": "", "src/other.py": ""}, ("u",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "flit_core.buildapi"\n'
                        '[project]\nname = "flit-mod"\n',
      "src/flit_mod.py": ""}, ("u/src",)),
    ({"pyproject.toml": '[project]\nname = "p"\nimport-names = ["np; private"]\n',
      "np/__init__.py": "", "src/zzz.py": ""}, ("u",)),
    ({"pyproject.toml": '[project]\nname = "p"\n', "src/p/__init__.py": ""}, ("u/src",)),
    ({"pyproject.toml": '[project]\nname = "p"\n', "src/__init__.py": "",
      "src/m.py": ""}, ("u",)),
    ({"pyproject.toml": '[build-system]\nbuild-backend = "pdm.backend"\n[project]\nname = "p"\n'
                        '[tool.pdm.build]\npackage-dir = "missing"\n',
      "p/__init__.py": ""}, ("u",)),
])
def test_import_roots_per_backend(tmp_path, files, expected):
    for rel, text in files.items():
        write(tmp_path, f"u/{rel}", text)
    unit = next(u for u in units_of(tmp_path) if u.root == "u")
    assert unit.import_roots == expected


from graph_generator.py_units import module_name, origin_of, script_module_name

U = Unit(key="u", display_name="u", root="libs/u", managers=("none",),
         import_roots=("libs/u/src", "libs/u"))


@pytest.mark.parametrize("relpath,module,origin", [
    ("libs/u/src/iryo/billing/fee.py", "iryo.billing.fee", "package"),
    ("libs/u/src/iryo/billing/__init__.py", "iryo.billing", "package"),
    ("libs/u/top.py", "top", "package"),
    ("libs/u/src/my-dir/x.py", None, "script"),
    ("libs/u/src/class/x.py", None, "script"),
    ("libs/u/src/iryo/tests/test_fee.py", "iryo.tests.test_fee", "test"),
    ("libs/u/src/iryo/fee_test.py", "iryo.fee_test", "test"),
    ("libs/u/conftest.py", "conftest", "test"),
    ("other/run.py", None, "script"),
])
def test_module_name_and_origin(relpath, module, origin):
    assert module_name(relpath, U) == module
    assert origin_of(relpath, U) == origin


def test_script_module_name():
    assert script_module_name("scripts/run_job.py") == "run_job"
    assert script_module_name("tool.py") == "tool"
