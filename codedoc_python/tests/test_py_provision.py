import json
import os
import shutil
import subprocess
import threading

import pytest

from graph_generator.py_provision import convert_constraint


@pytest.mark.parametrize("spec,style,expected", [
    ("^1.2.3", "poetry", ">=1.2.3,<2.0.0"),
    ("^1.2", "poetry", ">=1.2,<2.0"),
    ("^1", "poetry", ">=1,<2"),
    ("^0.2.3", "poetry", ">=0.2.3,<0.3.0"),
    ("^0.0.3", "poetry", ">=0.0.3,<0.0.4"),
    ("^0.0", "poetry", ">=0.0,<0.1"),
    ("^0", "poetry", ">=0,<1"),
    ("~1.2.3", "poetry", ">=1.2.3,<1.3.0"),
    ("~1.2", "poetry", ">=1.2,<1.3"),
    ("~1", "poetry", ">=1,<2"),
    ("~=1.4", "poetry", "~=1.4"),
    ("1.2.3", "poetry", "==1.2.3"),
    ("1.2.*", "poetry", "==1.2.*"),
    (">= 1.2, < 1.5", "poetry", ">=1.2,<1.5"),
    (">=1.2 <1.5", "poetry", ">=1.2,<1.5"),
    ("^1.2 || ^2.0", "poetry", ""),
    ("*", "poetry", ""),
    ("*", "pipfile", ""),
    ("==2.31.0", "pipfile", "==2.31.0"),
    ("", "pipfile", ""),
])
def test_convert_constraint(spec, style, expected):
    assert convert_constraint(spec, style=style) == expected


def test_convert_constraint_rejects_unknown_style():
    with pytest.raises(ValueError):
        convert_constraint("^1", style="conda")


from graph_generator.py_model import Unit
from graph_generator.py_provision import PinSet, collect_pins, pins_hash
from graph_generator.py_units import discover_units

# Trimmed from lockfiles generated on 2026-10-06 by uv 0.11.6, Poetry 2.5.1,
# PDM and Pipenv 2026.8.0 (hashes and file lists removed).
UV_LOCK = """version = 1
revision = 3
requires-python = ">=3.12"

[manifest]
members = ["alpha", "beta", "ws-root"]

[[package]]
name = "alpha"
version = "0.1.0"
source = { editable = "packages/alpha" }
dependencies = [
    { name = "beta" },
    { name = "colorama", marker = "sys_platform == 'win32'" },
    { name = "six" },
]

[package.optional-dependencies]
yaml = [{ name = "pyyaml" }]

[package.dev-dependencies]
dev = [{ name = "idna" }]

[[package]]
name = "beta"
version = "0.1.0"
source = { editable = "packages/beta" }
dependencies = [{ name = "certifi" }]

[[package]]
name = "certifi"
version = "2026.7.22"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "colorama"
version = "0.4.6"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "idna"
version = "3.7"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "pyyaml"
version = "6.0.3"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "six"
version = "1.17.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "unrelated"
version = "1.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "ws-root"
version = "0.1.0"
source = { virtual = "." }
dependencies = [{ name = "alpha" }, { name = "unrelated" }]
"""

POETRY_LOCK = """[[package]]
name = "colorama"
version = "0.4.6"
optional = false
python-versions = ">=2.7"
groups = ["main"]
markers = "sys_platform == \\"win32\\""

[[package]]
name = "idna"
version = "3.7"
optional = false
python-versions = ">=3.5"
groups = ["dev"]

[[package]]
name = "iryo-kernel"
version = "0.1.0"
optional = false
python-versions = "*"
groups = ["main"]

[[package]]
name = "sharedpkg"
version = "0.1.0"
optional = false
python-versions = "*"
groups = ["main"]
develop = true

[package.source]
type = "directory"
url = "../shared"

[[package]]
name = "six"
version = "1.17.0"
optional = false
python-versions = ">=2.7"
groups = ["main", "dev"]
markers = {main = "python_version >= \\"3.8\\"", dev = "sys_platform == \\"linux\\""}

[metadata]
lock-version = "2.1"
python-versions = "^3.12"
"""

PDM_LOCK = """[metadata]
groups = ["default", "dev"]
lock_version = "4.5.1"

[[package]]
name = "colorama"
version = "0.4.6"
groups = ["default"]
marker = "sys_platform == \\"win32\\""

[[package]]
name = "idna"
version = "3.7"
groups = ["dev"]

[[package]]
name = "sharedpkg"
version = "0.1.0"
path = "../shared"
groups = ["default"]

[[package]]
name = "six"
version = "1.17.0"
groups = ["default"]
"""

PIPFILE_LOCK = {
    "_meta": {"pipfile-spec": 6},
    "default": {
        "sharedpkg": {"editable": True, "path": "../shared"},
        "six": {"hashes": [], "index": "pypi",
                "markers": "python_version >= '2.7'", "version": "==1.17.0"},
        "loose": {"index": "pypi"}},
    "develop": {"idna": {"hashes": [], "index": "pypi", "version": "==3.7"}},
}


def write(root, rel, text=""):
    path = os.path.join(str(root), rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def unit_at(repo, root):
    files = []
    for dp, dn, fn in os.walk(str(repo)):
        files += [os.path.relpath(os.path.join(dp, f), str(repo)).replace(os.sep, "/")
                  for f in fn if f.endswith(".py")]
    return next(u for u in discover_units(str(repo), files, "repo") if u.root == root)


def test_pins_from_uv_lock_follow_the_unit_and_its_markers(tmp_path):
    write(tmp_path, "pyproject.toml", '[tool.uv.workspace]\nmembers = ["packages/*"]\n')
    write(tmp_path, "uv.lock", UV_LOCK)
    write(tmp_path, "packages/alpha/pyproject.toml", '[project]\nname = "alpha"\n')
    write(tmp_path, "packages/alpha/alpha/__init__.py")
    alpha = unit_at(tmp_path, "packages/alpha")
    assert alpha.lock_file == "uv.lock"
    pins = collect_pins(alpha, str(tmp_path), {"alpha", "beta"})
    assert (pins.locked, pins.source) == (True, "uv.lock")
    assert pins.requirements == ["colorama==0.4.6; sys_platform == 'win32'", "six==1.17.0",
                                 "pyyaml==6.0.3", "idna==3.7", "certifi==2026.7.22"]
    assert pins.skipped == [{"name": "beta", "reason": "in-repo"}]


def test_pins_from_uv_lock_without_the_unit_take_every_registry_package(tmp_path):
    write(tmp_path, "uv.lock", UV_LOCK)
    write(tmp_path, "pyproject.toml", '[project]\nname = "other"\n')
    write(tmp_path, "o.py")
    pins = collect_pins(unit_at(tmp_path, ""), str(tmp_path), {"beta"})
    assert [r.split("==")[0] for r in pins.requirements] == [
        "certifi", "colorama", "idna", "pyyaml", "six", "unrelated"]
    assert {s["reason"] for s in pins.skipped} == {"in-repo", "source:editable", "source:virtual"}


def test_pins_from_poetry_lock(tmp_path):
    write(tmp_path, "poetry.lock", POETRY_LOCK)
    write(tmp_path, "pyproject.toml", '[tool.poetry]\nname = "app"\n')
    write(tmp_path, "app.py")
    pins = collect_pins(unit_at(tmp_path, ""), str(tmp_path), {"iryo-kernel"})
    assert pins.requirements == [
        'colorama==0.4.6; sys_platform == "win32"', "idna==3.7",
        'six==1.17.0; (python_version >= "3.8") or (sys_platform == "linux")']
    assert pins.skipped == [{"name": "iryo-kernel", "reason": "in-repo"},
                            {"name": "sharedpkg", "reason": "source:directory"}]


def test_pins_from_pdm_and_pipfile_locks(tmp_path):
    write(tmp_path, "a/pdm.lock", PDM_LOCK)
    write(tmp_path, "a/pyproject.toml", '[project]\nname = "a"\n')
    write(tmp_path, "a/a.py")
    pins = collect_pins(unit_at(tmp_path, "a"), str(tmp_path), set())
    assert pins.requirements == ['colorama==0.4.6; sys_platform == "win32"', "idna==3.7", "six==1.17.0"]
    assert pins.skipped == [{"name": "sharedpkg", "reason": "source:path"}]
    write(tmp_path, "b/Pipfile.lock", json.dumps(PIPFILE_LOCK))
    write(tmp_path, "b/Pipfile", "[packages]\n")
    write(tmp_path, "b/b.py")
    pins = collect_pins(unit_at(tmp_path, "b"), str(tmp_path), set())
    assert (pins.source, pins.requirements) == (
        "Pipfile.lock", ["six==1.17.0; python_version >= '2.7'", "idna==3.7"])
    assert pins.skipped == [{"name": "sharedpkg", "reason": "source:path"},
                            {"name": "loose", "reason": "source:unpinned"}]


def test_pins_from_declared_requirements(tmp_path):
    write(tmp_path, "u/pyproject.toml",
          '[tool.poetry]\nname = "u"\n[tool.poetry.dependencies]\npython = "^3.12"\n'
          'attrs = "^23.1"\nkernel = {path = "../kernel"}\n'
          'gitdep = {git = "https://example.org/gitdep.git"}\n')
    write(tmp_path, "u/Pipfile", '[packages]\nflask = "*"\nrequests = {version = ">=2", markers = "os_name == \'posix\'"}\n')
    write(tmp_path, "u/requirements.txt", "iryo-shared>=1\nsix==1.16\nsix==1.17\n"
                                          "urldep @ https://example.org/urldep-1.0-py3-none-any.whl\n")
    write(tmp_path, "u/environment.yml",
          "name: e\ndependencies:\n  - numpy=1.26\n  - pip:\n    - python-dateutil>=2.8\n")
    write(tmp_path, "u/u.py")
    pins = collect_pins(unit_at(tmp_path, "u"), str(tmp_path), {"iryo-shared"})
    assert (pins.locked, pins.source) == (False, "declared")
    assert pins.requirements == ["attrs>=23.1,<24.0", "flask",
                                 "requests>=2; os_name == 'posix'", "six==1.16",
                                 "python-dateutil>=2.8"]
    assert pins.skipped == [{"name": "kernel", "reason": "source:path"},
                            {"name": "gitdep", "reason": "source:git"},
                            {"name": "iryo-shared", "reason": "in-repo"},
                            {"name": "urldep", "reason": "source:url"},
                            {"name": "numpy", "reason": "conda-only"}]


def test_pins_hash_is_stable_and_sensitive():
    a = PinSet(["six==1.17.0"], True, "uv.lock", [])
    assert pins_hash(a, "3.12") == pins_hash(PinSet(["six==1.17.0"], True, "uv.lock", []), "3.12")
    assert pins_hash(a, "3.12").startswith("sha256:")
    assert pins_hash(a, "3.12") != pins_hash(a, "3.13")
    assert pins_hash(a, "3.12") != pins_hash(PinSet(["six==1.16.0"], True, "uv.lock", []), "3.12")


from graph_generator.py_provision import _reason, provision_unit

UV_NO_WHEEL = ("  × No solution found when resolving dependencies:\n  ╰─▶ Because docopt==0.6.2 has no "
               "usable wheels and you require\n      docopt==0.6.2, we can conclude that your "
               "requirements are unsatisfiable.\n")
UV_NOT_FOUND = ("  × No solution found when resolving dependencies:\n  ╰─▶ Because nonexistent-pkg "
                "was not found in the package registry\n      and you require nonexistent-pkg==1.0, "
                "we can conclude that your\n      requirements are unsatisfiable.\n")
UV_NO_VERSION = ("  × No solution found when resolving dependencies:\n  ╰─▶ Because there is no "
                 "version of six==99.0 and you require six==99.0, we\n      can conclude that your "
                 "requirements are unsatisfiable.\n")
UV_CONFLICT = ("  × No solution found when resolving dependencies:\n  ╰─▶ Because requests==2.31.0 "
               "depends on urllib3>=1.21.1,<3 and you require requests==2.31.0, we can conclude that "
               "you require urllib3>=1.21.1,<3.\n")


class FakeUv:
    """Stands in for the uv binary: records commands and fakes their effects."""

    def __init__(self, fail=None, find_ok=True, build_fail=False):
        self.fail = fail or {}
        self.find_ok = find_ok
        self.build_fail = build_fail
        self.calls = []
        self._lock = threading.Lock()

    def __call__(self, cmd):
        with self._lock:
            self.calls.append(list(cmd))
        if cmd[1:3] == ["python", "find"]:
            if self.find_ok:
                return subprocess.CompletedProcess(cmd, 0, "/opt/cpython-3.12/bin/python3.12\n", "")
            return subprocess.CompletedProcess(cmd, 2, "", "error: No interpreter found")
        if cmd[1] == "venv":
            env_dir = cmd[-1]
            if os.path.isdir(env_dir):
                shutil.rmtree(env_dir)
            write(env_dir, "pyvenv.cfg", "version_info = 3.12.13\n")
            os.makedirs(os.path.join(env_dir, "lib", "python3.12", "site-packages"))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[1:3] == ["pip", "install"]:
            req = cmd[-1]
            if req in self.fail:
                return subprocess.CompletedProcess(cmd, 1, "", self.fail[req])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[1] == "build":
            if self.build_fail:
                return subprocess.CompletedProcess(cmd, 1, "", "backend failed")
            out_dir, unit_dir = cmd[cmd.index("--out-dir") + 1], cmd[-1]
            name = os.path.basename(unit_dir).replace("-", "_")
            write(out_dir, f"{name}-0.1.0-py3-none-any.whl", "wheel")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"unexpected command {cmd}")

    def installs(self):
        return [c for c in self.calls if c[1:3] == ["pip", "install"]]


UNIT = Unit(key="app", display_name="app", root="", managers=("uv",), import_roots=("",))


@pytest.mark.parametrize("stderr,reason", [
    (UV_NO_WHEEL, "no-wheel"), (UV_NOT_FOUND, "not-found"), (UV_NO_VERSION, "not-found"),
    (UV_CONFLICT, "conflict"), ("error: Failed to fetch: network unreachable", "error"),
    ("x has no wheels with a matching platform tag", "no-wheel"),
])
def test_failure_reasons_from_uv_messages(stderr, reason):
    assert _reason(stderr) == reason


def test_provision_locked_pins_one_at_a_time_without_deps(tmp_path):
    uv = FakeUv(fail={"docopt==0.6.2": UV_NO_WHEEL, "ghost==1.0": UV_NOT_FOUND})
    pins = PinSet(["six==1.17.0", "docopt==0.6.2", "ghost==1.0"], True, "uv.lock",
                  [{"name": "numpy", "reason": "conda-only"}, {"name": "kernel", "reason": "in-repo"}])
    env_dir = str(tmp_path / "envs" / "app")
    env, failures = provision_unit(UNIT, pins, env_dir, "3.12", uv="uvx", runner=uv, max_parallel=3)
    assert uv.calls[0] == ["uvx", "python", "find", "3.12"]
    assert uv.calls[1] == ["uvx", "venv", "--clear", "--python", "/opt/cpython-3.12/bin/python3.12", env_dir]
    py = os.path.join(env_dir, "bin", "python")
    assert sorted(uv.installs()) == sorted(
        ["uvx", "pip", "install", "--no-build", "--python", py, "--no-deps", r] for r in pins.requirements)
    assert failures == [{"requirement": "numpy", "reason": "conda-only"},
                        {"requirement": "docopt==0.6.2", "reason": "no-wheel"},
                        {"requirement": "ghost==1.0", "reason": "not-found"}]
    assert (env.kind, env.source, env.python_version) == ("provisioned", "provisioned", "3.12")
    assert env.prefix == os.path.realpath(env_dir)
    with open(os.path.join(env_dir, "codedoc-provision.json"), encoding="utf-8") as f:
        record = json.load(f)
    assert record["pins_hash"] == pins_hash(pins, "3.12") and record["failures"] == failures


def test_provision_declared_pins_in_order_with_resolution(tmp_path):
    uv = FakeUv(fail={"requests==2.31.0": UV_CONFLICT}, find_ok=False)
    pins = PinSet(["attrs>=23", "requests==2.31.0", "six"], False, "declared", [])
    env, failures = provision_unit(UNIT, pins, str(tmp_path / "e"), "3.12", runner=uv)
    assert uv.calls[1][:5] == ["uv", "venv", "--clear", "--python", "3.12"]
    assert [c[-1] for c in uv.installs()] == ["attrs>=23", "requests==2.31.0", "six"]
    assert all("--no-deps" not in c for c in uv.installs())
    assert failures == [{"requirement": "requests==2.31.0", "reason": "conflict"}]


def test_provision_reuses_env_while_pins_hash_is_unchanged(tmp_path):
    pins = PinSet(["six==1.17.0"], True, "uv.lock", [])
    env_dir = str(tmp_path / "e")
    first = FakeUv(fail={"six==1.17.0": UV_NO_WHEEL})
    env1, f1 = provision_unit(UNIT, pins, env_dir, "3.12", runner=first)
    again = FakeUv()
    env2, f2 = provision_unit(UNIT, pins, env_dir, "3.12", runner=again)
    assert again.calls == [] and env2 == env1 and f2 == f1
    changed = FakeUv()
    provision_unit(UNIT, PinSet(["six==1.16.0"], True, "uv.lock", []), env_dir, "3.12", runner=changed)
    assert any(c[1] == "venv" for c in changed.calls)


def test_provision_does_not_reuse_a_record_with_errors(tmp_path):
    pins = PinSet(["six==1.17.0"], True, "uv.lock", [])
    env_dir = str(tmp_path / "e")
    provision_unit(UNIT, pins, env_dir, "3.12",
                   runner=FakeUv(fail={"six==1.17.0": "error: Failed to fetch: network unreachable"}))
    again = FakeUv()
    env, failures = provision_unit(UNIT, pins, env_dir, "3.12", runner=again)
    assert any(c[1] == "venv" for c in again.calls) and failures == []


def test_provision_raises_when_uv_venv_fails(tmp_path):
    def runner(cmd):
        if cmd[1] == "venv":
            return subprocess.CompletedProcess(cmd, 2, "", "error: no python")
        return subprocess.CompletedProcess(cmd, 1, "", "")
    with pytest.raises(RuntimeError, match="uv venv failed for unit app"):
        provision_unit(UNIT, PinSet([], True, "uv.lock", []), str(tmp_path / "e"), "3.12", runner=runner)


@pytest.mark.network
def test_real_uv_installs_wheels_and_records_failures(tmp_path):
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    pins = PinSet(["six==1.17.0", "docopt==0.6.2", "nonexistent-pkg-zzq-4471==1.0"], True,
                  "uv.lock", [])
    env, failures = provision_unit(UNIT, pins, str(tmp_path / "env"), "3.12", uv=uv)
    assert any(os.path.isfile(os.path.join(sp, "six.py")) for sp in env.site_packages)
    assert failures == [{"requirement": "docopt==0.6.2", "reason": "no-wheel"},
                        {"requirement": "nonexistent-pkg-zzq-4471==1.0", "reason": "not-found"}]


from graph_generator.py_envs import discover, discovery_json
from graph_generator.py_model import Peer
from graph_generator.py_provision import provision_envs

MANAGER_VARS = ("POETRY_CONFIG_DIR", "POETRY_CACHE_DIR", "POETRY_VIRTUALENVS_PATH", "WORKON_HOME",
                "PIPENV_CUSTOM_VENV_NAME", "HATCH_DATA_DIR", "HATCH_CONFIG", "XDG_CONFIG_HOME",
                "XDG_CACHE_HOME", "XDG_DATA_HOME", "CONDA_ENVS_PATH", "CONDA_ENVS_DIRS",
                "MAMBA_ROOT_PREFIX")


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in MANAGER_VARS:
        monkeypatch.delenv(var, raising=False)
    return home


def test_provision_envs_replaces_envs_and_records_failures(tmp_path, fake_home):
    repo = tmp_path / "repo"
    write(repo, "libs/a/pyproject.toml",
          '[project]\nname = "a"\ndependencies = ["b", "shared-dist", "six==1.17.0", "docopt"]\n')
    write(repo, "libs/a/a/__init__.py")
    write(repo, "libs/b/pyproject.toml", '[project]\nname = "b"\n')
    write(repo, "libs/b/b/__init__.py")
    files = ["libs/a/a/__init__.py", "libs/b/b/__init__.py"]
    out = tmp_path / "out"
    disc = discover(str(repo), files, "repo", out_dir=str(out), interpreter=None,
                    units_manifest=None, python_version="3.12", platform="Linux")
    peer = Peer(name="shared", root=str(tmp_path / "shared"),
                units=(Unit(key="shared-dist", display_name="shared-dist", root="",
                            managers=("none",), import_roots=("src",)),))
    uv = FakeUv(fail={"docopt": UV_NO_WHEEL})
    printed = []
    results = provision_envs(disc, [peer], str(out), runner=uv, printer=printed.append)
    assert results == {"a": [{"requirement": "docopt", "reason": "no-wheel"}], "b": []}
    assert [c[-1] for c in uv.installs()] == ["six==1.17.0", "docopt"]
    assert disc.envs["a"].prefix == os.path.realpath(str(out / "envs" / "a"))
    assert {e.kind for e in disc.envs.values()} == {"provisioned"}
    assert disc.python_version_known is True
    assert len(printed) == 2
    doc = discovery_json(disc)
    a = next(u for u in doc["units"] if u["key"] == "a")
    assert a["provisioned"] is True and a["provision_failures"] == results["a"]
    assert a["env"]["source"] == "provisioned"


from graph_generator.py_model import Env
from graph_generator.py_provision import build_fixture_wheels, install_wheels


def tree_snapshot(root, skip):
    found = {}
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if os.path.join(dp, d) != skip]
        for n in dn:
            found[os.path.relpath(os.path.join(dp, n), root)] = None
        for n in fn:
            with open(os.path.join(dp, n), "rb") as f:
                found[os.path.relpath(os.path.join(dp, n), root)] = f.read()
    return found


def test_build_fixture_wheels_builds_once_and_rebuilds_on_change(tmp_path):
    fixture = tmp_path / "fixture"
    write(fixture, "libs/kernel/pyproject.toml",
          '[project]\nname = "iryo-kernel"\n[build-system]\nbuild-backend = "uv_build"\n')
    write(fixture, "libs/kernel/src/iryo/kernel/__init__.py", "X = 1\n")
    write(fixture, "libs/rezept/setup.py", "from setuptools import setup\nsetup(name='rezept')\n")
    write(fixture, "libs/rezept/rezept/__init__.py")
    write(fixture, "apps/plain/requirements.txt", "six\n")
    write(fixture, "apps/plain/main.py")
    write(fixture, "tools/loose.py")
    files = ["libs/kernel/src/iryo/kernel/__init__.py", "libs/rezept/rezept/__init__.py",
             "libs/rezept/setup.py", "apps/plain/main.py", "tools/loose.py"]
    units = discover_units(str(fixture), files, "fixture")
    wheels_dir = str(fixture / "_wheels")
    uv = FakeUv()

    def fake_build(cmd):
        if cmd[1] == "build":
            src = cmd[-1]
            assert not src.startswith(str(fixture)) and os.path.isdir(src)
            name = {"kernel": "iryo_kernel", "rezept": "rezept"}[os.path.basename(src)]
            os.makedirs(os.path.join(src, "build", "lib"))
            os.makedirs(os.path.join(src, f"{name}.egg-info"))
            write(cmd[cmd.index("--out-dir") + 1], f"{name}-0.1.0-py3-none-any.whl", "w")
            uv.calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return uv(cmd)

    before = tree_snapshot(str(fixture), wheels_dir)
    built = build_fixture_wheels(str(fixture), units, wheels_dir, runner=fake_build)
    assert tree_snapshot(str(fixture), wheels_dir) == before
    assert sorted(os.path.basename(w) for w in built) == [
        "iryo_kernel-0.1.0-py3-none-any.whl", "rezept-0.1.0-py3-none-any.whl"]
    assert len([c for c in uv.calls if c[1] == "build"]) == 2
    uv.calls.clear()
    assert build_fixture_wheels(str(fixture), units, wheels_dir, runner=fake_build) == built
    assert uv.calls == []
    write(fixture, "libs/kernel/src/iryo/kernel/__init__.py", "X = 2\n")
    before = tree_snapshot(str(fixture), wheels_dir)
    build_fixture_wheels(str(fixture), units, wheels_dir, runner=fake_build)
    assert tree_snapshot(str(fixture), wheels_dir) == before
    assert [os.path.basename(c[-1]) for c in uv.calls] == ["kernel"]
    with pytest.raises(RuntimeError, match="uv build failed"):
        write(fixture, "libs/rezept/rezept/__init__.py", "changed\n")
        build_fixture_wheels(str(fixture), units, wheels_dir, runner=FakeUv(build_fail=True))


def test_install_wheels_reinstalls_without_deps(tmp_path):
    env = Env(prefix=str(tmp_path / "e"), kind="provisioned", source="provisioned", python_version="3.12")
    uv = FakeUv(fail={"/w/bad.whl": "error: invalid wheel"})
    failures = install_wheels(env, ["/w/good.whl", "/w/bad.whl"], runner=uv)
    py = os.path.join(str(tmp_path / "e"), "bin", "python")
    assert uv.installs() == [
        ["uv", "pip", "install", "--no-build", "--no-deps", "--reinstall", "--python", py, w]
        for w in ("/w/good.whl", "/w/bad.whl")]
    assert failures == [{"requirement": "/w/bad.whl", "reason": "error"}]
