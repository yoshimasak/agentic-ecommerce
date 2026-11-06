import os
from dataclasses import replace

import pytest

from graph_generator.py_classify import NO_POSITION, Classified, ClassifyContext, classify
from graph_generator.py_model import Dist, Env


def _touch(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _world(tmp_path):
    """A repo, a typeshed, an env, a base stdlib and a peer, all under tmp_path."""
    repo = tmp_path / "repo"
    ts = tmp_path / "typeshed"
    sp = tmp_path / "env" / "lib" / "python3.12" / "site-packages"
    base = tmp_path / "base" / "lib" / "python3.12"
    peer = tmp_path / "peer"
    p = {
        "builtins": _touch(ts / "stdlib" / "builtins.pyi"),
        "os_path": _touch(ts / "stdlib" / "os" / "path.pyi"),
        "yaml_stub": _touch(ts / "stubs" / "PyYAML" / "yaml" / "__init__.pyi"),
        "fee": _touch(repo / "libs" / "billing" / "src" / "iryo" / "billing" / "fee.py"),
        "gen": _touch(repo / "build" / "gen.py"),
        "only_pyi": _touch(repo / "libs" / "billing" / "src" / "iryo" / "billing" / "only.pyi"),
        "fee_copy": _touch(sp / "iryo" / "billing" / "fee.py"),
        "gone_copy": _touch(sp / "iryo" / "billing" / "gone.py"),
        "requests": _touch(sp / "requests" / "api.py"),
        "twin": _touch(sp / "iryo_kernel" / "log.py"),
        "nobody": _touch(sp / "loose.py"),
        "yaml_rt": _touch(sp / "yaml" / "__init__.py"),
        "yaml_stubs": _touch(sp / "yaml-stubs" / "__init__.pyi"),
        "yaml_stubs_only": _touch(sp / "yaml-stubs" / "extra.pyi"),
        "editable": _touch(tmp_path / "checkouts" / "otherlib" / "src" / "otherlib" / "core.py"),
        "json": _touch(base / "json" / "__init__.py"),
        "peer_util": _touch(peer / "src" / "shared" / "util.py"),
        "elsewhere": _touch(tmp_path / "elsewhere" / "x.py"),
    }
    wheel = (repo / "_wheels" / "iryo_billing-0.1-py3-none-any.whl").as_uri()
    dists = [
        Dist("iryo-billing", "iryo-billing",
             frozenset({str(p["fee_copy"]), str(p["gone_copy"])}),
             direct_url={"url": wheel, "archive_info": {}}),
        Dist("iryo-kernel", "iryo-kernel", frozenset({str(p["twin"])})),
        Dist("requests", "requests", frozenset({str(p["requests"])})),
        Dist("PyYAML", "pyyaml", frozenset({str(p["yaml_rt"])})),
        Dist("types-PyYAML", "types-pyyaml",
             frozenset({str(p["yaml_stubs"]), str(p["yaml_stubs_only"])})),
        Dist("otherlib", "otherlib", frozenset(),
             editable_roots=(str(tmp_path / "checkouts" / "otherlib" / "src"),)),
    ]
    env = Env(prefix=str(tmp_path / "env"), kind="venv", source="unit-venv",
              python_version="3.12", site_packages=(str(sp),))
    ctx = ClassifyContext(
        repo="iryo", repo_root=str(repo),
        scanned=frozenset({"libs/billing/src/iryo/billing/fee.py"}),
        typeshed=str(ts), env=env, dists=dists, base_stdlib_dirs=(str(base),),
        peer_roots={str(peer / "src"): ("shared", "iryo-shared")},
        unit_keys=frozenset({"iryo-billing", "iryo-kernel"}),
        unit_import_roots={"iryo-billing": (str(repo / "libs" / "billing" / "src"),)},
        peer_repo_roots={"shared": str(peer)},
        unit_roots={"iryo-billing": str(repo / "libs" / "billing")})
    return ctx, p


@pytest.mark.parametrize("name,expected", [
    ("builtins", dict(kind="builtin", dist=None)),
    ("os_path", dict(kind="stdlib", dist="stdlib")),
    ("yaml_stub", dict(kind="stub", dist="pyyaml")),
    ("fee_copy", dict(kind="in-repo", relpath="libs/billing/src/iryo/billing/fee.py",
                      dist="iryo-billing", line0=NO_POSITION, col0=NO_POSITION)),
    ("gone_copy", dict(kind="unscanned", dist="iryo-billing", relpath=None)),
    ("twin", dict(kind="installed", dist="iryo-kernel")),
    ("requests", dict(kind="installed", dist="requests")),
    ("nobody", dict(kind="installed", dist=None)),
    ("yaml_stubs", dict(kind="installed", dist="pyyaml")),
    ("yaml_stubs_only", dict(kind="installed", dist="types-pyyaml")),
    ("editable", dict(kind="installed", dist="otherlib")),
    ("json", dict(kind="stdlib", dist="stdlib")),
    ("peer_util", dict(kind="peer", peer_repo="shared", peer_relpath="src/shared/util.py")),
    ("fee", dict(kind="in-repo", relpath="libs/billing/src/iryo/billing/fee.py")),
    ("gen", dict(kind="unscanned", relpath="build/gen.py")),
    ("only_pyi", dict(kind="stub-only", relpath="libs/billing/src/iryo/billing/only.pyi")),
    ("elsewhere", dict(kind="unknown", relpath=None)),
])
def test_rows_first_match_wins(tmp_path, name, expected):
    ctx, p = _world(tmp_path)
    got = classify((str(p[name]), 3, 4, 3, 9), ctx)
    assert got.path == os.path.realpath(p[name])
    for field, value in expected.items():
        assert getattr(got, field) == value, field
    if "line0" not in expected:
        assert (got.line0, got.col0) == (3, 4)


def test_row4_needs_a_file_url_under_the_repo(tmp_path):
    ctx, p = _world(tmp_path)
    ctx.dists[0] = Dist("iryo-billing", "iryo-billing", frozenset({str(p["fee_copy"])}),
                        direct_url={"url": "https://files.example/iryo_billing.whl",
                                    "archive_info": {}})
    assert classify((str(p["fee_copy"]), 0, 4, 0, 7), ctx).kind == "installed"


def test_symlinked_repo_root_and_directories_map_to_the_scanned_relpath(tmp_path):
    real = tmp_path / "real-repo"
    target = _touch(real / "pkg_real" / "mod.py")
    os.symlink(real / "pkg_real", real / "pkg")
    outside = _touch(tmp_path / "outside" / "z.py")
    os.symlink(tmp_path / "outside", real / "ext")
    os.symlink(real, tmp_path / "link-to-repo")
    ctx = ClassifyContext(
        repo="r", repo_root=str(tmp_path / "link-to-repo"), scanned=frozenset({"pkg/mod.py"}),
        typeshed=str(tmp_path / "ts"), env=Env(str(tmp_path / "e"), "empty", "empty", "3.12"),
        dists=[], base_stdlib_dirs=(), peer_roots={}, unit_keys=frozenset(),
        unit_import_roots={})
    assert classify((str(target), 1, 4, 1, 7), ctx) == Classified(
        "in-repo", str(target.resolve()), 1, 4, relpath="pkg/mod.py")
    via_link = str(tmp_path / "link-to-repo" / "pkg" / "mod.py")
    assert classify((via_link, 1, 4, 1, 7), ctx).relpath == "pkg/mod.py"
    assert classify((str(real / "ext" / "z.py"), 0, 0, 0, 0), ctx).kind == "unknown"
    assert classify((str(outside), 0, 0, 0, 0), ctx).kind == "unknown"


def test_row10_reports_each_unknown_path_once(tmp_path):
    ctx, p = _world(tmp_path)
    for _ in range(2):
        assert classify((str(p["elsewhere"]), 0, 4, 0, 5), ctx).kind == "unknown"
    assert len(ctx.warnings) == 1
    assert os.path.realpath(p["elsewhere"]) in ctx.warnings[0]
    assert "environment looks wrong" in ctx.warnings[0]
    classify((str(p["fee"]), 0, 4, 0, 5), ctx)
    assert len(ctx.warnings) == 1


def test_pep582_lib_is_row_5_only_in_a_pep582_env(tmp_path):
    repo = tmp_path / "repo"
    lib = repo / "app" / "__pypackages__" / "3.12" / "lib"
    six = _touch(lib / "six.py")
    empty = tmp_path / "out" / "lsp" / "empty-env-3.12"
    (empty / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    env = Env(prefix=str(empty), kind="pep582", source="pdm-python", python_version="3.12",
              site_packages=(str(empty / "lib" / "python3.12" / "site-packages"),),
              extra_paths=(str(lib),))
    ctx = ClassifyContext(
        repo="r", repo_root=str(repo), scanned=frozenset(), typeshed=str(tmp_path / "ts"),
        env=env, dists=[Dist("six", "six", frozenset({str(six.resolve())}))],
        base_stdlib_dirs=(), peer_roots={}, unit_keys=frozenset({"app"}), unit_import_roots={})
    assert classify((str(six), 0, 4, 0, 7), ctx) == Classified(
        "installed", str(six.resolve()), 0, 4, dist="six")
    venv = replace(ctx, env=replace(env, kind="venv"))
    assert classify((str(six), 0, 4, 0, 7), venv).kind == "unscanned"


def _same_named(tmp_path, unit_keys, url_dir, info, roots=True):
    repo = tmp_path / "repo"
    sp = tmp_path / "env" / "site-packages"
    _touch(repo / "tool" / "src" / "tool" / "core.py")
    _touch(repo / "tools" / "b" / "tool" / "core.py")
    copy = _touch(sp / "tool" / "core.py")
    dist = Dist("tool", "tool", frozenset({str(copy)}),
                direct_url={"url": url_dir.as_uri(), info: {}})
    ctx = ClassifyContext(
        repo="r", repo_root=str(repo),
        scanned=frozenset({"tool/src/tool/core.py", "tools/b/tool/core.py"}),
        typeshed=str(tmp_path / "ts"),
        env=Env(str(tmp_path / "env"), "venv", "unit-venv", "3.12", site_packages=(str(sp),)),
        dists=[dist], base_stdlib_dirs=(), peer_roots={}, unit_keys=frozenset(unit_keys),
        unit_import_roots={"tool": (str(repo / "tool" / "src"),),
                           "tool@tools/b": (str(repo / "tools" / "b"),)},
        unit_roots={"tool": str(repo / "tool"), "tool@tools/b": str(repo / "tools" / "b")}
        if roots else {})
    return classify((str(copy), 0, 4, 0, 8), ctx)


@pytest.mark.parametrize("unit_keys,url,info,roots,expected", [
    ({"tool"}, "tool", "dir_info", True, ("in-repo", "tool/src/tool/core.py")),
    ({"tool"}, "_wheels/tool-1.0-py3-none-any.whl", "archive_info", True,
     ("in-repo", "tool/src/tool/core.py")),
    ({"tool"}, "tools/b", "dir_info", True, ("installed", None)),
    ({"tool"}, "tool", "dir_info", False, ("installed", None)),
    ({"tool", "tool@tools/b"}, "tools/b", "dir_info", True, ("installed", None)),
    ({"tool", "tool@tools/b"}, "_wheels/tool-1.0-py3-none-any.whl", "archive_info", True,
     ("installed", None)),
])
def test_row4_maps_only_one_same_named_unit_holding_the_url(tmp_path, unit_keys, url, info,
                                                            roots, expected):
    got = _same_named(tmp_path, unit_keys, tmp_path / "repo" / url, info, roots)
    assert (got.kind, got.relpath) == expected
    assert got.dist == "tool"
