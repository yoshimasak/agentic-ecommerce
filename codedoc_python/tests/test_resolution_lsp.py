"""run_resolution against real pyright 1.1.414 (run with -m lsp)."""

import time

import pytest

from graph_generator.resolution import ResolutionConfig, lsp_command, run_resolution

from tests.resolution_fakes import extract, one_unit_repo, write_pyright_config, write_tree

SJIS = ('# -*- coding: cp932 -*-\n'
        'def 登録(x):\n'
        '    return x\n'
        '\n'
        '\n'
        'def 確認(): return 登録(1)\n'
        '\n'
        '\n'
        'class 患者:\n'
        '    def 名前(self):\n'
        '        return "山田" + 登録("a")\n')
SJIS_ASCII = ('# coding: shift_jis\n'
              'MESSAGE = "受付を開始します"\n'
              '\n'
              '\n'
              'def greet(name):\n'
              '    return MESSAGE + name\n'
              '\n'
              '\n'
              'def run():\n'
              '    return greet("患者")\n')
BOM = ('\ufeffdef first():\n'
       '    return 1\n'
       '\n'
       '\n'
       'def second():\n'
       '    return first()\n')
MAIN = ('from pkg.sjis import 登録, 患者, 確認\n'
        'from pkg.sjis_ascii import greet, run\n'
        'from pkg.bom import first, second\n'
        '\n'
        '登録(2)\n'
        '患者().名前()\n'
        '確認()\n'
        'greet("x")\n'
        'run()\n'
        'first()\n'
        'second()\n')

EXPECTED = {
    ("pkg/sjis.py", "登録"): ("pkg/sjis.py", "登録"),
    ("pkg/sjis_ascii.py", "greet"): ("pkg/sjis_ascii.py", "greet"),
    ("pkg/bom.py", "first"): ("pkg/bom.py", "first"),
    ("main.py", "登録"): ("pkg/sjis.py", "登録"),
    ("main.py", "患者"): ("pkg/sjis.py", "患者"),
    ("main.py", "名前"): ("pkg/sjis.py", "患者.名前"),
    ("main.py", "確認"): ("pkg/sjis.py", "確認"),
    ("main.py", "greet"): ("pkg/sjis_ascii.py", "greet"),
    ("main.py", "run"): ("pkg/sjis_ascii.py", "run"),
    ("main.py", "first"): ("pkg/bom.py", "first"),
    ("main.py", "second"): ("pkg/bom.py", "second"),
}


def config(**overrides):
    values = {"command": lsp_command("pyright-langserver --stdio"), "index_timeout": 300.0,
              "request_timeout": 15.0, "max_sessions": 2}
    values.update(overrides)
    return ResolutionConfig(**values)


@pytest.mark.lsp
def test_cp932_and_bom_sources_are_resolved_or_unresolved_never_wrong(tmp_path):
    root = write_tree(str(tmp_path / "repo"), {
        "pkg/__init__.py": "", "pkg/sjis.py": SJIS.encode("cp932"),
        "pkg/sjis_ascii.py": SJIS_ASCII.encode("shift_jis"),
        "pkg/bom.py": BOM.encode("utf-8"), "main.py": MAIN})
    entities = extract(root, ["main.py", "pkg/__init__.py", "pkg/bom.py", "pkg/sjis.py",
                              "pkg/sjis_ascii.py"])
    disc, layout = one_unit_repo(tmp_path, root, entities)
    write_pyright_config(layout, disc.repo_root)
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), config())
    assert artifact["engine"]["version"] == "1.1.414"
    assert artifact["units"]["app"]["status"] == "ok"
    resolved = {}
    for rel, entry in artifact["files"].items():
        for rec in entry["calls"]:
            if rec["status"] != "resolved":
                continue
            target = (rec["target"]["relpath"], rec["target"]["qualname"])
            assert EXPECTED.get((rel, rec["site"]["name"])) == target, (rel, rec)
            resolved[(rel, rec["site"]["name"])] = target
    for key in [("pkg/sjis.py", "登録"), ("pkg/sjis_ascii.py", "greet"), ("pkg/bom.py", "first"),
                ("main.py", "greet"), ("main.py", "second")]:
        assert resolved.get(key) == EXPECTED[key], key


def _scale_repo(packages=40, modules=50, functions=10_000):
    files = {}
    for p in range(packages):
        files[f"pkg{p:02d}/__init__.py"] = ""
        for m in range(modules):
            prev = f"from pkg{p:02d}.mod{m - 1:02d} import f{m - 1}\n" if m else ""
            call = f"f{m - 1}(x)" if m else "x"
            files[f"pkg{p:02d}/mod{m:02d}.py"] = (
                f"{prev}\n\ndef f{m}(x):\n    return {call}\n\n\n"
                f"class C{m}:\n    def run(self):\n        return f{m}(1)\n")
    body = ["def f0(x):\n    return x\n"]
    body += [f"def f{i}(x):\n    return f{i - 1}(x)\n" for i in range(1, functions)]
    files["big.py"] = "\n".join(body)
    return files


@pytest.mark.lsp
def test_scale_2000_files_and_a_30000_line_module(tmp_path):
    files = _scale_repo()
    assert sum(1 for rel in files if rel.endswith(".py")) == 2041
    assert files["big.py"].count("\n") + 1 >= 30_000
    root = write_tree(str(tmp_path / "repo"), files)
    entities = extract(root, sorted(files))
    disc, layout = one_unit_repo(tmp_path, root, entities)
    write_pyright_config(layout, disc.repo_root)
    started = time.perf_counter()
    artifact = run_resolution(entities, disc, layout, [], str(tmp_path / "out"), config())
    wall = time.perf_counter() - started
    stats = artifact["stats"]
    print(f"\nscale: {stats['sites_total']} sites, {stats['by_status']}, "
          f"{stats['timeouts']} timeouts, elapsed {stats['elapsed_seconds']}s (wall {wall:.1f}s)")
    assert artifact["units"]["app"]["status"] == "ok"
    assert stats["elapsed_seconds"] > 0
    assert stats["timeouts"] == stats["by_reason"].get("timeout", 0)
    for rel, entry in artifact["files"].items():
        for rec in entry["calls"]:
            if rec["status"] == "resolved":
                name = rec["site"]["name"]
                assert rec["target"]["qualname"] == name, (rel, rec)
            elif rec["status"] == "unresolved":
                assert rec["reason"] in ("timeout", "no-answer"), (rel, rec)
    big = artifact["files"]["big.py"]["calls"]
    assert len(big) == 9_999
    assert sum(r["status"] == "resolved" for r in big) + stats["timeouts"] >= 9_999
    assert wall < 600
