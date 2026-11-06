"""Phase 1 scan: skip rules, environment dirs, symlink rule, hashes (spec §2.6)."""

import hashlib
import os

import pytest

from graph_generator.pipeline import PipelineData, phase1_scan, scan_source_files, source_hash
from tests.conftest import write_tree

EXPECTED = ["my dir/#x%.py", "pkg/__init__.py", "pkg/a.py", "tools/keep.py", "会計/計算.py"]


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    outside = tmp_path / "outside"
    write_tree(root, {
        "pkg/__init__.py": "", "pkg/a.py": "x = 1\n", "pkg/b.pyi": "x: int\n",
        "README.md": "# r\n", "会計/計算.py": "y = 2\n", "my dir/#x%.py": "z = 3\n",
        ".venv/lib/python3.12/site-packages/dep.py": "", "venv/bin/tool.py": "",
        "build/lib/pkg/a.py": "", "iryo.egg-info/top.py": "", "__pycache__/a.py": "",
        "node_modules/x/y.py": "", ".pixi/envs/default/lib/python3.12/os.py": "",
        "tools/myenv/pyvenv.cfg": "home = /usr/bin\n", "tools/myenv/bin/act.py": "",
        "tools/conda/conda-meta/history": "", "tools/conda/lib/python3.12/os.py": "",
        "tools/keep.py": "k = 1\n",
    })
    write_tree(outside, {"ext.py": "e = 1\n", "lib/mod.py": "m = 1\n"})
    os.symlink(root / "pkg", root / "linkdir")              # directory link inside
    os.symlink(root / "pkg" / "a.py", root / "alias.py")    # file link inside
    os.symlink(outside / "lib", root / "extlib")            # directory link outside
    os.symlink(outside / "ext.py", root / "ext.py")         # file link outside
    os.symlink(root / "nowhere.py", root / "broken.py")     # dangling link
    return root


def test_scan_rules(repo, out_dir):
    data = PipelineData(target_dir=str(repo))
    phase1_scan(data)
    assert sorted(data.file_hashes) == EXPECTED
    assert sorted(os.path.relpath(fp, data.target_dir) for fp in data.file_list) == EXPECTED
    assert all(os.path.realpath(fp) == fp for fp in data.file_list)
    assert data.file_hashes["pkg/a.py"] == hashlib.sha256(b"x = 1\n").hexdigest()
    assert data.repo == "repo"


def test_scan_source_files_for_a_peer_root(repo, tmp_path):
    link = tmp_path / "peerlink"
    os.symlink(repo, link)
    assert scan_source_files(str(repo)) == EXPECTED
    assert scan_source_files(str(link)) == EXPECTED  # no checkpoints, no discovery


def test_root_reached_through_symlink(repo, tmp_path, out_dir):
    link = tmp_path / "rootlink"
    os.symlink(repo, link)
    data = PipelineData(target_dir=str(link))
    phase1_scan(data)
    assert data.target_dir == os.path.realpath(repo)
    assert sorted(data.file_hashes) == EXPECTED
    assert data.repo == "rootlink"  # same default name as the CLI's --repo-name


def test_source_hash_is_over_raw_bytes(tmp_path):
    raw = "# -*- coding: cp932 -*-\r\nname = '会計'\r\n".encode("cp932")
    path = tmp_path / "legacy.py"
    path.write_bytes(raw)
    assert source_hash(str(path)) == hashlib.sha256(raw).hexdigest()


def test_non_utf8_and_unreadable_files_are_skipped_with_a_warning(repo, out_dir, capsys):
    bad = os.path.join(os.fsencode(str(repo)), b"pkg", b"caf\xe9.py")  # Latin-1 byte in the name
    with open(bad, "wb") as f:
        f.write(b"x = 1\n")
    locked = repo / "pkg" / "locked.py"
    locked.write_text("y = 2\n", encoding="utf-8")
    os.chmod(locked, 0)
    data = PipelineData(target_dir=str(repo))
    try:
        phase1_scan(data)
    finally:
        os.chmod(locked, 0o644)
    out = capsys.readouterr().out
    root_user = os.geteuid() == 0  # root can still open a mode-000 file
    assert sorted(data.file_hashes) == sorted(EXPECTED + (["pkg/locked.py"] if root_user else []))
    assert "caf\\udce9.py" in out and "the path is not valid UTF-8" in out
    if not root_user:
        assert "skipped pkg/locked.py" in out
        assert "(2 unreadable or non-UTF-8 paths skipped)" in out
