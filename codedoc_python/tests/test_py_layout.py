import json
import os

import pytest

from graph_generator.py_envs import discover, read_dists
from graph_generator.py_layout import _module_paths, provider_map, visible_peers
from graph_generator.py_model import Peer
from graph_generator.py_units import discover_units

SKIP = {".venv", "venv", "__pycache__", "build", "node_modules"}
STDLIB = frozenset({"logging", "json", "os", "typing"})
MANAGER_VARS = ("POETRY_CONFIG_DIR", "POETRY_CACHE_DIR", "POETRY_VIRTUALENVS_PATH", "WORKON_HOME",
                "PIPENV_CUSTOM_VENV_NAME", "HATCH_DATA_DIR", "HATCH_CONFIG", "XDG_CONFIG_HOME",
                "XDG_CACHE_HOME", "XDG_DATA_HOME", "CONDA_ENVS_PATH", "CONDA_ENVS_DIRS",
                "MAMBA_ROOT_PREFIX")


def write(root, rel, text=""):
    path = os.path.join(str(root), rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def py_files(root):
    out = []
    for dp, dn, fn in os.walk(str(root)):
        dn[:] = [d for d in dn if not d.startswith(".") and d not in SKIP]
        out += [os.path.relpath(os.path.join(dp, f), str(root)).replace(os.sep, "/")
                for f in fn if f.endswith(".py")]
    return sorted(out)


def mkvenv(prefix, version="3.12"):
    write(prefix, "pyvenv.cfg", f"version = {version}.1\n")
    sp = os.path.join(str(prefix), "lib", f"python{version}", "site-packages")
    os.makedirs(sp, exist_ok=True)
    return sp


def dist_info(sp, name, version, files, direct_url=None):
    info = f"{name}-{version}.dist-info"
    write(sp, f"{info}/RECORD", "".join(f"{f},,\n" for f in files + [f"{info}/RECORD"]))
    write(sp, f"{info}/METADATA", f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n")
    if direct_url is not None:
        write(sp, f"{info}/direct_url.json", json.dumps(direct_url))


def project(root, rel, name, deps=()):
    dep_list = ", ".join(f'"{d}"' for d in deps)
    write(root, os.path.join(rel, "pyproject.toml"),
          f'[project]\nname = "{name}"\ndependencies = [{dep_list}]\n')


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in MANAGER_VARS:
        monkeypatch.delenv(var, raising=False)
    return home


def disc_of(repo, out, python_version="3.12"):
    return discover(str(repo), py_files(repo), os.path.basename(str(repo)), out_dir=str(out),
                    interpreter=None, units_manifest=None, python_version=python_version,
                    platform="Linux")


def dists_of(disc):
    envs = {}
    for e in disc.envs.values():
        assert envs.setdefault(e.prefix, e) == e, f"two different envs share the prefix {e.prefix}"
    return {prefix: read_dists(e) for prefix, e in envs.items()}


def peer_of(root, name):
    return Peer(name=name, root=str(root),
                units=tuple(discover_units(str(root), py_files(root), name)))


def workspace_repo(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "pyproject.toml", '[tool.uv.workspace]\nmembers = ["packages/*"]\n')
    project(repo, "packages/alpha", "alpha", ["beta", "gamma"])
    write(repo, "packages/alpha/src/alpha/__init__.py")
    project(repo, "packages/beta", "beta")
    write(repo, "packages/beta/src/beta/__init__.py")
    project(repo, "packages/gamma", "gamma")
    write(repo, "packages/gamma/src/gamma/__init__.py")
    sp = mkvenv(repo / ".venv")
    write(sp, "_alpha.pth", str(repo / "packages" / "alpha" / "src") + "\n")
    write(sp, "_beta.pth", str(repo / "packages" / "beta" / "src") + "\n")
    write(sp, "gamma/__init__.py")
    wheel = repo / "_wheels" / "gamma-0.1-py3-none-any.whl"
    dist_info(sp, "gamma", "0.1", ["gamma/__init__.py"], {"url": wheel.as_uri(), "archive_info": {}})
    return repo


def pypi_copy_repo(tmp_path):
    repo = tmp_path / "repo"
    project(repo, "libs/a", "a", ["b"])
    write(repo, "libs/a/src/apkg/__init__.py")
    project(repo, "libs/b", "b")
    write(repo, "libs/b/src/bpkg/__init__.py")
    sp = mkvenv(repo / "libs" / "a" / ".venv")
    write(sp, "bpkg/__init__.py")
    dist_info(sp, "b", "9.9", ["bpkg/__init__.py"])
    write(sp, "other/__init__.py")
    dist_info(sp, "b2", "1.0", ["other/__init__.py"],
              {"url": (tmp_path / "elsewhere").as_uri(), "dir_info": {}})
    return repo, os.path.realpath(sp)


def peer_repos(tmp_path):
    repo = tmp_path / "web"
    project(repo, "", "web", ["iryo-shared"])
    write(repo, "web/__init__.py")
    shared = tmp_path / "shared"
    project(shared, "", "iryo_shared")
    write(shared, "src/iryo/shared/__init__.py")
    fork = tmp_path / "fork"
    project(fork, "", "iryo-shared")
    write(fork, "src/iryo/shared/__init__.py")
    other = tmp_path / "other"
    project(other, "", "undeclared")
    write(other, "src/undeclared/__init__.py")
    return repo, [peer_of(shared, "shared"), peer_of(fork, "fork"), peer_of(other, "other")]


def fork_repos(tmp_path, peer_package):
    """`service` declares iryo-shared; the repo also holds a fork unit with that key."""
    repo = tmp_path / "api"
    project(repo, "service", "service", ["iryo-shared"])
    write(repo, "service/src/service/__init__.py")
    project(repo, "forks/iryo-shared", "iryo-shared")
    write(repo, "forks/iryo-shared/src/iryo_shared_legacy/__init__.py")
    shared = tmp_path / "shared"
    project(shared, "", "iryo-shared")
    write(shared, f"src/{peer_package}/__init__.py")
    return repo, [peer_of(shared, "shared")]


def test_module_paths_enumeration(tmp_path):
    r = tmp_path / "root"
    write(r, "top.py")
    write(r, "pkg/__init__.py")
    write(r, "pkg/inner.py")
    write(r, "ns/mod.py")
    write(r, "ns/sub/__init__.py")
    write(r, "ns/deeper/leaf.py")
    write(r, "fast.cpython-312-x86_64-linux-gnu.so")
    write(r, "stubonly.pyi")
    write(r, "my-dir/x.py")
    write(r, ".hidden/h.py")
    write(r, "build/lib/b.py")
    write(r, "__pycache__/top.cpython-312.pyc")
    write(r, "nested_unit/n.py")
    write(r, "data/readme.txt")
    os.symlink(str(r / "ns"), str(r / "ns" / "loop"))
    found = _module_paths(str(r), frozenset({"build"}), frozenset({os.path.realpath(str(r / "nested_unit"))}))
    assert sorted(found) == ["fast", "ns.deeper.leaf", "ns.mod", "ns.sub", "pkg", "top"]
    assert found["pkg"] == str(r / "pkg") and found["top"] == str(r / "top.py")


def test_provider_map_own_deps_peers_and_site(tmp_path, fake_home):
    repo = tmp_path / "repo"
    project(repo, "libs/a", "a", ["b", "requests", "shared-dist"])
    write(repo, "libs/a/src/apkg/__init__.py")
    project(repo, "libs/b", "b")
    write(repo, "libs/b/src/bpkg/__init__.py")
    sp = mkvenv(repo / "libs" / "a" / ".venv")
    write(sp, "requests/__init__.py")
    dist_info(sp, "requests", "2.31.0", ["requests/__init__.py"])
    peer_root = tmp_path / "shared"
    project(peer_root, "", "shared-dist")
    write(peer_root, "src/sharedpkg/__init__.py")
    peer = peer_of(peer_root, "shared")
    disc = disc_of(repo, tmp_path / "out")
    pm = provider_map(disc, [peer], dists_of(disc))
    real_sp = os.path.realpath(sp)
    assert pm["a"] == {"apkg": ["unit:a"], "bpkg": ["unit:b"], "sharedpkg": ["peer:shared:shared-dist"],
                       "requests": [f"site:{real_sp}"]}
    assert pm["b"] == {"bpkg": ["unit:b"]}


def test_provider_map_collapses_pth_members_and_direct_url_copies(tmp_path, fake_home):
    repo = workspace_repo(tmp_path)
    disc = disc_of(repo, tmp_path / "out")
    pm = provider_map(disc, [], dists_of(disc))
    assert pm["alpha"]["beta"] == ["unit:beta"]
    assert pm["alpha"]["gamma"] == ["unit:gamma"]
    assert pm["gamma"]["alpha"] == ["unit:alpha"]
    assert pm["gamma"]["beta"] == ["unit:beta"]


def test_provider_map_keeps_a_same_named_pypi_copy_separate(tmp_path, fake_home):
    repo, real_sp = pypi_copy_repo(tmp_path)
    disc = disc_of(repo, tmp_path / "out")
    pm = provider_map(disc, [], dists_of(disc))
    assert pm["a"]["bpkg"] == ["unit:b", f"site:{real_sp}"]
    assert pm["a"]["other"] == [f"site:{real_sp}"]


def test_same_named_units_collapse_only_with_unambiguous_evidence(tmp_path, fake_home):
    repo = tmp_path / "repo"
    for unit, pkg in (("a", "tool_a"), ("b", "tool_b")):
        project(repo, f"tools/{unit}", "tool")
        write(repo, f"tools/{unit}/src/{pkg}/__init__.py")
    project(repo, "app1", "app1")
    write(repo, "app1/app1/__init__.py")
    sp1 = mkvenv(repo / "app1" / ".venv")
    write(sp1, "tool_b/__init__.py")
    dist_info(sp1, "tool", "0.1", ["tool_b/__init__.py"],
              {"url": (repo / "tools" / "b").as_uri(), "dir_info": {}})
    project(repo, "app2", "app2", ["tool"])
    write(repo, "app2/app2/__init__.py")
    sp2 = mkvenv(repo / "app2" / ".venv")
    write(sp2, "tool_a/__init__.py")
    dist_info(sp2, "tool", "0.1", ["tool_a/__init__.py"],
              {"url": (repo / "_wheels" / "tool-0.1-py3-none-any.whl").as_uri(), "archive_info": {}})
    disc = disc_of(repo, tmp_path / "out")
    pm = provider_map(disc, [], dists_of(disc))
    assert pm["app1"]["tool_b"] == ["unit:tool@tools/b"]
    assert pm["app2"]["tool_a"] == ["unit:tool", f"site:{os.path.realpath(sp2)}"]


def test_visible_peers_require_a_declared_dependency(tmp_path, fake_home):
    repo, peers = peer_repos(tmp_path)
    disc = disc_of(repo, tmp_path / "out")
    assert visible_peers(disc, peers) == {"web": [("shared", "iryo-shared"), ("fork", "iryo-shared")]}


def test_visible_peers_count_a_name_filed_under_an_in_repo_fork(tmp_path, fake_home):
    repo, peers = fork_repos(tmp_path, "iryo_shared")
    disc = disc_of(repo, tmp_path / "out")
    service = disc.unit("service")
    assert (service.in_repo_deps, service.declared_deps) == (("iryo-shared",), ())
    assert visible_peers(disc, peers) == {"iryo-shared": [], "service": [("shared", "iryo-shared")]}


from graph_generator.py_layout import build_layout, find_duplicates


def layout_of(disc, out, peers=(), stub_names=frozenset()):
    return build_layout(disc, list(peers), str(out), dists=dists_of(disc), stdlib=STDLIB,
                        stub_names=stub_names, skip_dirs=SKIP)


@pytest.mark.parametrize("mp,expected", [
    ({"x": ["unit:a", "site:/s"]}, {"x": ["unit:a", "site:/s"]}),
    ({"x": ["unit:a"], "y": ["unit:b"]}, {}),
    ({"ns.a": ["unit:a"], "ns.b": ["unit:b"]}, {}),
    ({"ns.mod": ["unit:a", "peer:r:k"]}, {"ns.mod": ["unit:a", "peer:r:k"]}),
    ({"foo": ["unit:a"], "foo.bar": ["unit:b"], "foobar": ["unit:c"]},
     {"foo": ["unit:a", "unit:b"], "foo.bar": ["unit:b", "unit:a"]}),
])
def test_find_duplicates(mp, expected):
    assert find_duplicates({"u": mp}) == ({"u": expected} if expected else {})


def test_collapsed_copies_make_no_duplicates(tmp_path, fake_home):
    repo = workspace_repo(tmp_path)
    disc = disc_of(repo, tmp_path / "out")
    layout = layout_of(disc, tmp_path / "out")
    assert layout.providers["alpha"]["beta"] == ["unit:beta"]
    assert layout.duplicates == {}


def test_same_named_pypi_copy_is_a_duplicate(tmp_path, fake_home):
    repo, real_sp = pypi_copy_repo(tmp_path)
    disc = disc_of(repo, tmp_path / "out")
    layout = layout_of(disc, tmp_path / "out")
    assert layout.duplicates["a"] == {"bpkg": ["unit:b", f"site:{real_sp}"]}


def test_forked_peer_distributions_are_duplicates(tmp_path, fake_home):
    repo, peers = peer_repos(tmp_path)
    disc = disc_of(repo, tmp_path / "out")
    layout = layout_of(disc, tmp_path / "out", peers)
    assert layout.duplicates["web"] == {"iryo.shared": ["peer:shared:iryo-shared", "peer:fork:iryo-shared"]}
    assert sorted(e["peer"] for e in layout.hidden_peer_entries) == ["fork:iryo-shared", "shared:iryo-shared"]


@pytest.mark.parametrize("peer_package,duplicates", [
    ("iryo_shared", {}),
    ("iryo_shared_legacy",
     {"service": {"iryo_shared_legacy": ["unit:iryo-shared", "peer:shared:iryo-shared"]}}),
], ids=["other-module-path", "same-module-path"])
def test_in_repo_fork_and_peer_duplicate_only_on_a_shared_module_path(tmp_path, fake_home,
                                                                       peer_package, duplicates):
    repo, peers = fork_repos(tmp_path, peer_package)
    disc = disc_of(repo, tmp_path / "out")
    layout = layout_of(disc, tmp_path / "out", peers)
    assert layout.providers["service"][peer_package][-1] == "peer:shared:iryo-shared"
    assert layout.duplicates == duplicates
    assert [(e["unit"], e["peer"], e["module"], e["why"]) for e in layout.hidden_peer_entries] == (
        [("service", "shared:iryo-shared", "iryo_shared_legacy", "duplicate")] if duplicates else [])


def test_peer_stdlib_names_hidden_and_stub_or_installed_duplicates(tmp_path, fake_home):
    repo = tmp_path / "api"
    project(repo, "", "api", ["toolbox"])
    write(repo, "api/__init__.py")
    sp = mkvenv(repo / ".venv")
    write(sp, "dateutil/__init__.py")
    dist_info(sp, "python-dateutil", "2.9", ["dateutil/__init__.py"])
    write(sp, "json/__init__.py")
    dist_info(sp, "json-backport", "1.0", ["json/__init__.py"])
    peer_root = tmp_path / "toolbox"
    project(peer_root, "", "toolbox")
    for name in ("logging", "yaml", "dateutil", "toolbox"):
        write(peer_root, f"src/{name}/__init__.py")
    write(peer_root, "src/iryo/tools.py")
    disc = disc_of(repo, tmp_path / "out")
    layout = layout_of(disc, tmp_path / "out", [peer_of(peer_root, "tb")],
                       stub_names=frozenset({"yaml"}))
    real_sp = os.path.realpath(sp)
    assert layout.duplicates["api"] == {
        "dateutil": ["peer:tb:toolbox", f"site:{real_sp}"], "yaml": ["peer:tb:toolbox", "stub:yaml"]}
    assert "logging" not in layout.providers["api"] and "json" not in layout.providers["api"]
    assert layout.providers["api"]["iryo.tools"] == ["peer:tb:toolbox"]
    assert sorted((e["module"], e["why"]) for e in layout.hidden_peer_entries) == [
        ("dateutil", "duplicate"), ("logging", "stdlib"), ("yaml", "duplicate")]
    assert {e["unit"] for e in layout.hidden_peer_entries} == {"api"}
    assert {e["peer"] for e in layout.hidden_peer_entries} == {"tb:toolbox"}


def test_groups_by_env_and_version(tmp_path, fake_home):
    repo = tmp_path / "repo"
    write(repo, "pyproject.toml", '[tool.uv.workspace]\nmembers = ["m/*"]\n')
    for name in ("one", "two"):
        project(repo, f"m/{name}", name)
        write(repo, f"m/{name}/{name}/__init__.py")
    mkvenv(repo / ".venv", "3.13")
    write(repo, "old/pyproject.toml", '[project]\nname = "old"\nrequires-python = ">=3.10"\n')
    write(repo, "old/old.py")
    write(repo, "new/pyproject.toml", '[project]\nname = "new"\n')
    write(repo, "new/new.py")
    write(repo, "p/pyproject.toml", '[project]\nname = "p"\n[tool.pdm]\n')
    write(repo, "p/.pdm-python", "/usr/bin/python3.12\n")
    write(repo, "p/p.py")
    (repo / "p" / "__pypackages__" / "3.12" / "lib").mkdir(parents=True)
    out = tmp_path / "out"
    disc = disc_of(repo, out, python_version=None)
    layout = layout_of(disc, out)
    got = {g.group_id: (sorted(g.units), g.python_version, g.env.kind) for g in layout.groups}
    assert got == {"g1": (["one", "two"], "3.13", "venv"), "g2": (["new"], "3.12", "empty"),
                   "g3": (["old"], "3.10", "empty"), "g4": (["p"], "3.12", "pep582")}
    g2 = layout.groups[1]
    assert g2.config_dir == os.path.join(os.path.abspath(str(out)), "lsp", "g2")
    assert g2.files == ["new/new.py"]
    g4 = layout.groups[3]
    p_env = next(e for e in g4.exec_envs if e.owner == "repo:p")
    assert p_env.extra_paths == (os.path.realpath(str(repo / "p" / "__pypackages__" / "3.12" / "lib")),)
    assert os.path.isfile(os.path.join(str(out), "lsp", "empty-env-3.12", "pyvenv.cfg"))


def test_exec_envs_order_reachable_units_and_loose_dirs(tmp_path, fake_home):
    repo = tmp_path / "repo"
    write(repo, "libs/a/pyproject.toml",
          '[project]\nname = "a"\ndependencies = ["b", "peerdist"]\n'
          '[build-system]\nbuild-backend = "hatchling.build"\n'
          '[tool.hatch.build.targets.wheel]\npackages = ["src/apkg", "extra/xpkg"]\n')
    write(repo, "libs/a/src/apkg/__init__.py")
    write(repo, "libs/a/extra/xpkg/__init__.py")
    write(repo, "libs/a/scripts/run.py")
    write(repo, "libs/a/tests/test_a.py")
    project(repo, "libs/b", "b", ["c"])
    write(repo, "libs/b/src/bpkg/__init__.py")
    project(repo, "libs/c", "c")
    write(repo, "libs/c/src/cpkg/__init__.py")
    sp = mkvenv(repo / "libs" / "a" / ".venv")
    hook_src = tmp_path / "ext" / "hooked"
    write(hook_src, "hooked/__init__.py")
    write(sp, "__editable__.hooked-1.pth", "import __editable___hooked_1_finder\n")
    write(sp, "__editable___hooked_1_finder.py",
          f"MAPPING = {{'hooked': '{hook_src / 'hooked'}'}}\n")
    peer_root = tmp_path / "peer"
    project(peer_root, "", "peerdist", ["peerlib"])
    write(peer_root, "src/peerpkg/__init__.py")
    project(peer_root, "lib", "peerlib")
    write(peer_root, "lib/src/peerlibpkg/__init__.py")
    peer = peer_of(peer_root, "pr")
    out = tmp_path / "out"
    disc = disc_of(repo, out)
    layout = layout_of(disc, out, [peer])
    g = next(g for g in layout.groups if "a" in g.units)
    envs = {e.root: e for e in g.exec_envs}
    R = str(repo)
    a_src, a_extra = f"{R}/libs/a/src", f"{R}/libs/a/extra"
    b_src, c_src = f"{R}/libs/b/src", f"{R}/libs/c/src"
    p_src, pl_src = f"{peer_root}/src", f"{peer_root}/lib/src"
    hook = os.path.realpath(str(hook_src))
    assert envs[a_src].extra_paths == (a_extra, b_src, c_src, p_src, hook)
    assert envs[a_extra].extra_paths == (a_src, b_src, c_src, p_src, hook)
    assert envs[f"{R}/libs/a/scripts"].extra_paths == (a_extra, a_src, b_src, c_src, p_src, hook)
    assert envs[f"{R}/libs/a/tests"].owner == "repo:a"
    assert envs[b_src].extra_paths == (c_src, hook) and envs[b_src].owner == "repo:b"
    assert envs[c_src].extra_paths == (hook,)
    assert envs[p_src].extra_paths == (pl_src,) and envs[p_src].owner == "pr:peerdist"
    assert envs[pl_src].owner == "pr:peerlib"
    depths = [len(e.root.split(os.sep)) for e in g.exec_envs]
    assert depths == sorted(depths, reverse=True)


def three_unit_repo(tmp_path):
    repo = tmp_path / "proj"
    project(repo, "unitA", "unit-a", ["unit-b", "unit-c"])
    write(repo, "unitA/src/apkg/__init__.py")
    write(repo, "unitA/src/apkg/use.py",
          "import common.util\nfrom bpkg.factory import make\n\n\ndef run():\n"
          "    make().go()\n    common.util.tool()\n")
    project(repo, "unitB", "unit-b")
    write(repo, "unitB/src/bpkg/__init__.py")
    write(repo, "unitB/src/bpkg/factory.py",
          "from common.engine import Engine\n\n\ndef make():\n    return Engine()\n")
    write(repo, "unitB/src/common/__init__.py")
    write(repo, "unitB/src/common/engine.py", "class Engine:\n    def go(self):\n        return 1\n")
    write(repo, "unitB/src/common/util.py", "def tool():\n    return 2\n")
    write(repo, "unitB/src/nsx/b_part.py", "X = 1\n")
    project(repo, "unitC", "unit-c")
    write(repo, "unitC/src/common/__init__.py")
    write(repo, "unitC/src/common/util.py", "def tool():\n    return 3\n")
    write(repo, "unitC/src/nsx/b_part.py", "X = 2\n")
    write(repo, "unitC/src/nsx/c_part.py", "Y = 1\n")
    return repo


def test_views_hide_duplicates_and_get_their_own_environment(tmp_path, fake_home):
    repo = three_unit_repo(tmp_path)
    out = tmp_path / "out"
    disc = disc_of(repo, out)
    layout = layout_of(disc, out)
    assert layout.duplicates["unit-a"] == {
        "common": ["unit:unit-b", "unit:unit-c"], "nsx.b_part": ["unit:unit-b", "unit:unit-c"]}
    g = layout.groups[0]
    views = {v["provider"]: v for v in layout.views if v["unit"] == "unit-a"}
    assert set(views) == {"unit:unit-b", "unit:unit-c"}
    vb = views["unit:unit-b"]
    assert vb["root"] == f"{repo}/unitB/src" and vb["hidden"] == ["common", "nsx.b_part"]
    assert vb["group"] == "g1"
    assert vb["dir"].startswith(os.path.join(g.config_dir, "views", "unit-a", "unit_unit-b") + os.sep)
    envs = {e.root: e for e in g.exec_envs}
    a_env = envs[f"{repo}/unitA/src"]
    assert a_env.extra_paths == (vb["dir"], views["unit:unit-c"]["dir"])
    assert envs[vb["dir"]].extra_paths[0] == f"{repo}/unitB/src"
    assert envs[vb["dir"]].owner == "proj:unit-b"
    assert envs[f"{repo}/unitB/src"].extra_paths == ()


def test_peer_view_hides_stdlib_names(tmp_path, fake_home):
    repo = tmp_path / "api"
    project(repo, "", "api", ["toolbox"])
    write(repo, "api/__init__.py")
    peer_root = tmp_path / "toolbox"
    project(peer_root, "", "toolbox")
    write(peer_root, "src/logging/__init__.py")
    write(peer_root, "src/toolbox/__init__.py")
    out = tmp_path / "out"
    disc = disc_of(repo, out)
    layout = layout_of(disc, out, [peer_of(peer_root, "tb")])
    (view,) = layout.views
    assert (view["unit"], view["provider"], view["hidden"]) == ("api", "peer:tb:toolbox", ["logging"])
    envs = {e.root: e for e in layout.groups[0].exec_envs}
    assert envs[view["dir"]].owner == "tb:toolbox"
    assert envs[view["dir"]].extra_paths == (f"{peer_root}/src",)


from graph_generator.py_layout import pyright_config, write_layout


def test_write_layout_symlinks_namespace_dirs_and_config(tmp_path, fake_home):
    repo = three_unit_repo(tmp_path)
    write(repo, "unitB/src/single.py")
    write(repo, "unitB/src/single.pyi")
    write(repo, "unitC/src/single.py")
    out = tmp_path / "out"
    disc = disc_of(repo, out)
    layout = layout_of(disc, out)
    vb = next(v for v in layout.views if v["provider"] == "unit:unit-b")
    os.makedirs(os.path.join(layout.groups[0].config_dir, "views", "stale"))
    write_layout(layout, disc, SKIP)
    d = vb["dir"]
    assert sorted(os.listdir(d)) == ["bpkg", "nsx"]
    assert os.path.islink(os.path.join(d, "bpkg"))
    assert os.path.realpath(os.path.join(d, "bpkg")) == os.path.realpath(f"{repo}/unitB/src/bpkg")
    assert not os.path.islink(os.path.join(d, "nsx")) and os.listdir(os.path.join(d, "nsx")) == []
    vc = next(v for v in layout.views if v["provider"] == "unit:unit-c")
    assert os.listdir(os.path.join(vc["dir"], "nsx")) == ["c_part.py"]
    assert not os.path.exists(os.path.join(layout.groups[0].config_dir, "views", "stale"))
    with open(os.path.join(layout.groups[0].config_dir, "pyrightconfig.json"), encoding="utf-8") as f:
        assert json.load(f) == pyright_config(layout.groups[0], disc.repo_root, SKIP, "Linux")


def test_pyright_config_paths(tmp_path, fake_home):
    repo = three_unit_repo(tmp_path)
    out = repo / "output_docs_pipeline" / "repos" / "proj"
    disc = disc_of(repo, out)
    layout = layout_of(disc, out)
    g = layout.groups[0]
    cfg = pyright_config(g, disc.repo_root, {".venv", "node_modules"}, "Darwin")
    assert cfg["include"] == ["../../../../../unitA/src", "../../../../../unitB/src",
                              "../../../../../unitC/src"]
    assert cfg["exclude"] == ["../../../../../**/.venv", "../../../../../**/node_modules",
                              "../../../../../**/.*"]
    assert (cfg["pythonVersion"], cfg["pythonPlatform"]) == ("3.12", "Darwin")
    assert os.path.join(cfg["venvPath"], cfg["venv"]) == g.env.prefix
    assert all(os.path.isabs(e["root"]) and all(os.path.isabs(p) for p in e["extraPaths"])
               for e in cfg["executionEnvironments"])
    assert len(cfg["executionEnvironments"]) == len(g.exec_envs)


def test_pep582_env_keeps_its_own_prefix_dists_and_group(tmp_path, fake_home):
    repo = tmp_path / "repo"
    project(repo, "plain", "plain")
    write(repo, "plain/plain/__init__.py")
    write(repo, "p/pyproject.toml", '[project]\nname = "p"\n[tool.pdm]\n')
    write(repo, "p/.pdm-python", "/usr/bin/python3.12\n")
    write(repo, "p/p.py")
    lib = repo / "p" / "__pypackages__" / "3.12" / "lib"
    write(lib, "six.py")
    dist_info(lib, "six", "1.17.0", ["six.py"])
    out = tmp_path / "out"
    disc = disc_of(repo, out)
    dists = dists_of(disc)
    p_env, plain_env = disc.envs["p"], disc.envs["plain"]
    assert p_env.prefix != plain_env.prefix and set(dists) == {p_env.prefix, plain_env.prefix}
    assert [d.key for d in dists[p_env.prefix]] == ["six"] and dists[plain_env.prefix] == []
    layout = layout_of(disc, out)
    assert layout.providers["p"]["six"] == [f"site:{os.path.realpath(str(lib))}"]
    (pg,) = [g for g in layout.groups if "p" in g.units]
    assert pg.units == ["p"] and pg.env == p_env
    cfg = pyright_config(pg, disc.repo_root, SKIP, "Linux")
    assert os.path.join(cfg["venvPath"], cfg["venv"]) == os.path.join(str(out), "lsp", "empty-env-3.12")


@pytest.mark.lsp
def test_real_pyright_follows_view_and_applies_its_environment(tmp_path, fake_home):
    import asyncio
    import shutil
    import sys

    from graph_generator.py_session import PyrightSession

    server = os.path.join(os.path.dirname(sys.executable), "pyright-langserver")
    if not os.path.exists(server):
        pytest.skip("pyright-langserver is not installed in this venv")
    repo = three_unit_repo(tmp_path)
    use = os.path.join(str(repo), "unitA", "src", "apkg", "use.py")
    with open(use, encoding="utf-8") as f:
        text = f.read()
    lines = text.split("\n")

    def at(fragment, token):
        line0 = next(i for i, line in enumerate(lines) if fragment in line)
        return line0, lines[line0].index(fragment) + fragment.index(token)

    async def ask(group):
        session = PyrightSession(group, command=[server, "--stdio"], index_timeout=120,
                                 request_timeout=30)
        await session.start()
        try:
            await session.open(use, text)
            answers = [await session.definition(use, *at(fragment, token)) for fragment, token in
                       (("make().go()", "make"), ("make().go()", "go"), ("common.util.tool()", "tool"))]
            await session.close(use)
        finally:
            await session.stop()
        return [[loc[0] for loc in a] for a in answers]

    def run(out):
        disc = disc_of(repo, out)
        layout = layout_of(disc, out)
        write_layout(layout, disc, SKIP)
        return layout, asyncio.run(ask(layout.groups[0]))

    layout, (make, go, tool) = run(tmp_path / "out1")
    assert layout.views
    assert make == [os.path.realpath(f"{repo}/unitB/src/bpkg/factory.py")]
    assert go == [os.path.realpath(f"{repo}/unitB/src/common/engine.py")]
    assert tool == []
    shutil.rmtree(f"{repo}/unitC/src/common")
    layout, (make, go, tool) = run(tmp_path / "out2")
    assert all("common" not in v["hidden"] for v in layout.views)
    assert tool == [os.path.realpath(f"{repo}/unitB/src/common/util.py")]


from graph_generator.py_layout import units_json


def test_units_json_adds_layout_fields(tmp_path, fake_home):
    repo = three_unit_repo(tmp_path)
    out = tmp_path / "out"
    disc = disc_of(repo, out)
    peer_root = tmp_path / "peer"
    project(peer_root, "", "peerdist")
    write(peer_root, "src/peerpkg/__init__.py")
    peers = [peer_of(peer_root, "pr")]
    layout = layout_of(disc, out, peers)
    doc = units_json(disc, layout, peers)
    assert doc["version"] == 1 and doc["python_version"] == {"value": "3.12", "known": True}
    assert {u["key"]: u["group"] for u in doc["units"]} == {"unit-a": "g1", "unit-b": "g1", "unit-c": "g1"}
    first = next(e for e in doc["execution_environments"] if e["root"] == "unitA/src")
    assert first["group"] == "g1" and first["owner"] == "proj:unit-a"
    assert all(p.startswith(str(out)) for p in first["extra_paths"])
    assert doc["peers"] == [{"name": "pr", "root": str(peer_root), "units": ["peerdist"]}]
    assert {(d["unit"], d["module"]) for d in doc["duplicate_packages"]} == {
        ("unit-a", "common"), ("unit-a", "nsx.b_part")}
    assert {v["root"] for v in doc["views"]} == {"unitB/src", "unitC/src"}
    assert doc["hidden_peer_entries"] == []


def test_units_json_lists_an_in_repo_fork_duplicate(tmp_path, fake_home):
    repo, peers = fork_repos(tmp_path, "iryo_shared_legacy")
    out = tmp_path / "out"
    disc = disc_of(repo, out)
    doc = units_json(disc, layout_of(disc, out, peers), peers)
    assert doc["duplicate_packages"] == [{"unit": "service", "module": "iryo_shared_legacy",
                                          "providers": ["unit:iryo-shared", "peer:shared:iryo-shared"]}]
    assert [e["module"] for e in doc["hidden_peer_entries"]] == ["iryo_shared_legacy"]


import shutil
import subprocess
import sys

from graph_generator import config, pipeline
from graph_generator.py_envs import detect_env

HERE = os.path.dirname(os.path.abspath(__file__))
F2 = os.path.join(HERE, "..", "test_codes", "py_layouts")
MAKE_ENVS = os.path.join(HERE, "..", "test_codes", "_gt", "make_layout_envs.py")
F2_IMPORT_ROOTS = {
    "cfg-pkgdir": ("cfg-pkgdir/lib",), "hatch-sources": ("hatch-sources/code",),
    "poetry-from": ("poetry-from/pysrc",), "pdm-pkgdir": ("pdm-pkgdir/source",),
    "flit-flat": ("flit-flat",), "uv-ws/packages/ws-alpha": ("uv-ws/packages/ws-alpha/src",),
    "uv-ws/packages/ws-beta": ("uv-ws/packages/ws-beta/src",), "ns-one": ("ns-one/src",),
    "ns-two": ("ns-two/src",), "dup-a": ("dup-a/src",), "dup-b": ("dup-b/src",),
    "stray-src": ("stray-src/src",), "poetry-central": ("poetry-central/src",),
    "pipenv-central": ("pipenv-central",), "hatch-central": ("hatch-central/src",),
    "conda-named": ("conda-named/src",), "pixi-local": ("pixi-local/src",),
    "pdm-pep582": ("pdm-pep582",), "cfg-flat": ("cfg-flat",), "hatch-exact": ("hatch-exact/src",),
    "pth-lib": ("pth-lib/src",), "editables-app": ("editables-app/src",),
    "consumer": ("consumer/src",),
}


def f2_copy(tmp_path):
    copy = tmp_path / "py_layouts"
    shutil.copytree(F2, copy, symlinks=True)
    home = tmp_path / "home"
    made = subprocess.run([sys.executable, "-I", MAKE_ENVS, str(copy), "--home", str(home)],
                          capture_output=True, text=True, check=True)
    root = os.path.realpath(str(copy))
    files = sorted(os.path.relpath(p, root).replace(os.sep, "/") for p in pipeline._scan_sources(root))
    return root, os.path.realpath(str(home)), files, json.loads(made.stdout)


def test_f2_import_roots_and_environments(tmp_path):
    root, home, files, expected = f2_copy(tmp_path)
    units = discover_units(root, files, "py_layouts")
    by_root = {u.root: u for u in units}
    for rel, roots in F2_IMPORT_ROOTS.items():
        assert by_root[rel].import_roots == roots, rel
    for u in units:
        env = detect_env(u, root, units, home=home, environ={})
        got = None if env is None else {"prefix": env.prefix, "source": env.source, "kind": env.kind,
                                        "python_version": env.python_version,
                                        "confidence": env.confidence}
        assert got == expected.get(u.root), u.root


def test_f2_layout_duplicates_views_groups_and_editables(tmp_path, monkeypatch):
    root, home, files, expected = f2_copy(tmp_path)
    monkeypatch.setenv("HOME", home)
    for var in MANAGER_VARS:
        monkeypatch.delenv(var, raising=False)
    out = tmp_path / "out"
    disc = discover(root, files, "py_layouts", out_dir=str(out), interpreter=None,
                    units_manifest=None, python_version="3.12", platform="Linux")
    skip = set(config.SKIP_DIRS)
    layout = build_layout(disc, [], str(out), dists=dists_of(disc), stdlib=STDLIB,
                          stub_names=frozenset(), skip_dirs=skip)
    assert layout.duplicates == {
        "layout-consumer": {"sharedfmt": ["unit:layout-dup-a", "unit:layout-dup-b"]}}
    assert sorted((v["unit"], v["provider"], tuple(v["hidden"])) for v in layout.views) == [
        ("layout-consumer", "unit:layout-dup-a", ("sharedfmt",)),
        ("layout-consumer", "unit:layout-dup-b", ("sharedfmt",))]
    assert layout.providers["ws-alpha"]["ws_beta"] == ["unit:ws-beta"]
    assert {m: ids for m, ids in layout.providers["editables-app"].items()
            if m.startswith("layout_") and m != "layout_editables"} == {
        "layout_flat": ["unit:layout-cfg-flat"], "layout_exact": ["unit:layout-hatch-exact"],
        "layout_pthlib": ["unit:layout-pth-lib"]}
    group_of = {k: g for g in layout.groups for k in g.units}
    assert group_of["ws-alpha"] is group_of["ws-beta"]
    assert group_of["ws-alpha"].env.source == "uv-workspace"
    pep582 = group_of["layout-pdm-pep582"]
    assert pep582.units == ["layout-pdm-pep582"] and pep582.env.kind == "pep582"
    assert pyright_config(pep582, root, skip, "Linux")["venv"] == "empty-env-3.12"
    assert group_of["editables-app"].units == ["editables-app"]
    app_env = next(e for e in group_of["editables-app"].exec_envs
                   if e.root == f"{root}/editables-app/src")
    assert app_env.extra_paths == (f"{root}/cfg-flat", f"{root}/hatch-exact/src", f"{root}/pth-lib/src")
    assert any("layout-flit-flat" in w and "low confidence" in w for w in disc.warnings)
    assert pyright_config(group_of["layout-consumer"], root, skip, "Linux")["venv"] == "empty-env-3.12"
