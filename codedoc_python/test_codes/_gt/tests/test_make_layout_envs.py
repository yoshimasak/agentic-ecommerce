import ast
import json
import os
import shutil
from pathlib import Path

import make_layout_envs as mle

FIXTURE = Path(__file__).resolve().parents[2] / "py_layouts"
CANON = Path("/home/admin/dev/code/codedoc_python/test_codes/py_layouts")


def test_formulas_match_the_package_managers():
    home = Path("/H")
    assert mle.poetry_dir("layout-poetry-central", CANON / "poetry-central", home) == \
        home / ".cache/pypoetry/virtualenvs/layout-poetry-central-Sb8q_fCC-py3.12"
    assert mle.pipenv_dir(CANON / "pipenv-central", home) == \
        home / ".local/share/virtualenvs/pipenv-central-UUmIMhsR"
    assert mle.hatch_dir("layout-hatch-central", CANON / "hatch-central", home) == \
        home / ".local/share/hatch/env/virtual/layout-hatch-central/Ea_4uUQ9/layout-hatch-central"


def test_pipenv_and_hatch_hash_the_physical_path(tmp_path):
    real = tmp_path / "real" / "proj"
    real.mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    via_link, home = tmp_path / "link" / "proj", tmp_path / "home"
    assert mle.pipenv_dir(via_link, home) == mle.pipenv_dir(real, home)
    assert mle.hatch_dir("proj", via_link, home) == mle.hatch_dir("proj", real, home)
    assert mle.poetry_dir("proj", via_link, home) == mle.poetry_dir("proj", real, home)


def test_build_writes_every_layout(tmp_path, capsys):
    root = tmp_path / "py_layouts"
    shutil.copytree(FIXTURE, root)
    home = tmp_path / "home"
    assert mle.main(["make_layout_envs.py", str(root), "--home", str(home)]) == 0
    expected = json.loads(capsys.readouterr().out)
    assert sorted(expected) == ["conda-named", "editables-app", "flit-flat", "hatch-central", "pdm-pep582",
                                "pipenv-central", "pixi-local", "poetry-central", "uv-ws/packages/ws-alpha",
                                "uv-ws/packages/ws-beta"]
    sources = {unit: e["source"] for unit, e in expected.items()}
    assert sources["poetry-central"] == "poetry-central" and sources["pdm-pep582"] == "pdm-python"
    assert expected["flit-flat"]["confidence"] == "low"
    for unit, entry in expected.items():
        prefix = Path(entry["prefix"])
        if entry["kind"] == "venv":
            assert "version_info = 3.12.13" in (prefix / "pyvenv.cfg").read_text()
        elif entry["kind"] in ("conda", "pixi"):
            assert list((prefix / "conda-meta").glob("python-3.12.13-*.json"))
        else:
            assert prefix.name == "3.12" and (prefix / "lib" / "pep582dep" / "__init__.py").is_file()
    assert Path(expected["poetry-central"]["prefix"]).is_relative_to(home)
    assert Path(expected["pixi-local"]["prefix"]) == root / "pixi-local" / ".pixi" / "envs" / "default"


def test_editable_files_are_data_with_absolute_paths(tmp_path, capsys):
    root = tmp_path / "py_layouts"
    shutil.copytree(FIXTURE, root)
    mle.main(["make_layout_envs.py", str(root), "--home", str(tmp_path / "home")])
    capsys.readouterr()
    sp = root / "editables-app" / ".venv" / "lib" / "python3.12" / "site-packages"
    finder = ast.parse((sp / "__editable___layout_cfg_flat_1_0_0_finder.py").read_text())
    mapping = next(n.value for n in finder.body if isinstance(n, ast.AnnAssign) and n.target.id == "MAPPING")
    assert ast.literal_eval(mapping) == {"layout_flat": str((root / "cfg-flat" / "layout_flat").resolve())}
    impl = (sp / "_editable_impl_layout_hatch_exact.py").read_text()
    assert f"F.map_module('layout_exact', '{(root / 'hatch-exact' / 'src' / 'layout_exact' / '__init__.py').resolve()}')" in impl
    assert (sp / "layout_pth_lib.pth").read_text().strip() == str((root / "pth-lib" / "src").resolve())
    url = json.loads((sp / "layout_cfg_flat-1.0.0.dist-info" / "direct_url.json").read_text())
    assert url == {"url": (root / "cfg-flat").resolve().as_uri(), "dir_info": {"editable": True}}
    record = (sp / "layout_pth_lib-1.0.0.dist-info" / "RECORD").read_text().splitlines()
    assert "layout_pth_lib.pth,," in record


def test_refuses_a_tree_that_is_not_py_layouts(tmp_path, capsys):
    assert mle.main(["make_layout_envs.py", str(tmp_path)]) == 2
    assert "not a py_layouts tree" in capsys.readouterr().err
