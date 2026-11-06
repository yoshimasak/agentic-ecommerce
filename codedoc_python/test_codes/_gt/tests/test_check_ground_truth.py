import json
import os

import pytest

import check_ground_truth as cg
import generate_manifest as gm
import gt_lib
from conftest import dedent, write


def generate(root):
    assert gm.main(["generate_manifest.py", root]) == 0


def check(root, capsys):
    code = cg.main(["check_ground_truth.py", root])
    return code, capsys.readouterr().out


def edit_manifest(root, change):
    path = os.path.join(root, "ground_truth", "manifest.json")
    with open(path, encoding="utf-8") as handle:
        manifest = json.load(handle)
    change(manifest)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False)


def test_clean_fixture_passes(tiny, capsys):
    generate(tiny)
    code, out = check(tiny, capsys)
    assert code == 0, out
    assert "ground truth OK: tiny: 9 cases, 2 pins, 2 units" in out


def test_source_edit_without_regeneration_is_caught(tiny, capsys):
    generate(tiny)
    main_py = os.path.join(tiny, "app/src/tinyapp/main.py")
    text = open(main_py, encoding="utf-8").read().replace("import json\n", "import json\nimport os\n")
    write(tiny, "app/src/tinyapp/main.py", text)
    code, out = check(tiny, capsys)
    assert code == 1
    assert "TWIN-001: snippet not on line 8" in out


def test_column_and_site_kind_are_checked(tiny, capsys):
    generate(tiny)

    def change(manifest):
        cases = {c["id"]: c for c in manifest["cases"]}
        cases["TWIN-001"]["col"] += 1
        cases["DUN-001"]["site_kind"] = "call"
    edit_manifest(tiny, change)
    code, out = check(tiny, capsys)
    assert code == 1
    assert "TWIN-001: column 20 but token is at UTF-16 column 19" in out
    assert "DUN-001: no call site at app/src/tinyapp/main.py:8:40" in out


def test_anchor_kind_and_distribution_are_checked(tiny, capsys):
    generate(tiny)

    def change(manifest):
        cases = {c["id"]: c for c in manifest["cases"]}
        cases["TWIN-001"]["expect"]["targets"][0]["line"] = 17
        cases["CTOR-002"]["expect"]["targets"][0]["distribution"] = "tiny-app"
    edit_manifest(tiny, change)
    code, out = check(tiny, capsys)
    assert code == 1
    assert "line 17 is not a def line of Greeter.greet" in out
    assert "belongs to unit tiny-lib, target says tiny-app" in out


def test_undeclared_in_repo_dependency_is_caught(tiny, capsys):
    generate(tiny)
    write(tiny, "app/pyproject.toml", '[project]\nname = "tiny-app"\nversion = "1.0"\n')
    code, out = check(tiny, capsys)
    assert code == 1
    assert "imports tinylib.core from unit(s) ['tiny-lib'] that unit tiny-app does not declare" in out


def test_id_bijection_is_checked(tiny, capsys):
    generate(tiny)
    edit_manifest(tiny, lambda m: m["cases"].pop())
    code, out = check(tiny, capsys)
    assert code == 1
    assert "is not in manifest.json (regenerate it)" in out


def test_two_cases_on_one_site_are_caught(tiny, capsys):
    with open(os.path.join(tiny, "ground_truth/cases.py"), "a", encoding="utf-8") as handle:
        handle.write('CASES.append({**CASES[0], "id": "TWIN-002"})\n')
    generate(tiny)
    code, out = check(tiny, capsys)
    assert code == 1
    assert "TWIN-002: same site as TWIN-001 (app/src/tinyapp/main.py:8:19 call)" in out


def test_expectation_schema_is_checked(tiny, capsys):
    generate(tiny)

    def change(manifest):
        cases = {c["id"]: c for c in manifest["cases"]}
        cases["CLS-002"]["expect"]["status"] = "ambiguous"
        cases["CLS-001"]["expect"]["external"]["dist"] = None
        cases["DEC-001"]["expect"]["syntactic_target"] = "functools.wraps"
    edit_manifest(tiny, change)
    code, out = check(tiny, capsys)
    assert code == 1
    assert "CLS-002: ambiguous case needs candidates and no targets" in out
    assert "CLS-001: external.dist must be 'stdlib' or a normalized distribution name, not None" in out
    assert "DEC-001: syntactic_target functools.wraps names 0 declarations in the fixture" in out


def test_xpr_file_pairs_must_be_byte_identical(tiny, capsys):
    write(tiny, "app/src/tinyapp/a.py", "x = 1\n")
    write(tiny, "app/src/tinyapp/b.py", "x = 2\n")
    cases_py = os.path.join(tiny, "ground_truth/cases.py")
    with open(cases_py, "a", encoding="utf-8") as handle:
        handle.write('XPR_PAIRS = [{"kind": "file", "files": ["app/src/tinyapp/a.py", "app/src/tinyapp/b.py"]}]\n')
    generate(tiny)
    code, out = check(tiny, capsys)
    assert code == 1
    assert "files are not byte-identical" in out


def test_qa_schema_and_subjects(tiny, capsys):
    generate(tiny)
    qa = {"version": 1, "fixture": "tiny", "language": "ja", "questions": [
        {"id": "QA-01", "question": "Greeter のファイルは？", "check": {"type": "class_file", "subject": "tinylib.core.Greeter"},
         "expected": ["lib/src/tinylib/core.py"], "match": "equals"},
        {"id": "QA-02", "question": "english only", "check": {"type": "callees_of", "subject": "tinyapp.main.run"},
         "expected": ["tinylib.core.Greeter.greet"], "match": "exact_set"},
        {"id": "QA-03", "question": "未知の型？", "check": {"type": "methods_of", "subject": "tinylib.core.Nope"},
         "expected": [], "match": "exact_set"},
    ]}
    write(tiny, "ground_truth/qa_questions.json", json.dumps(qa, ensure_ascii=False))
    code, out = check(tiny, capsys)
    assert code == 1
    assert "QA-02: question is not Japanese" in out
    assert "QA-03: subject tinylib.core.Nope resolves to 0 declarations" in out
    assert "QA-01" not in out


def test_oracle_entries_are_checked(tiny, capsys):
    generate(tiny)
    write(tiny, "ground_truth/oracle_entries.json",
          json.dumps([{"id": "other", "repo": ".", "cwd": "app", "argv": ["missing.py"], "pythonpath": []}]))
    code, out = check(tiny, capsys)
    assert code == 1
    assert "oracle entry other: script missing: missing.py" in out
    assert "TWIN-001: unknown oracle entry 'tiny'" in out


def test_environment_yml_reader(tmp_path):
    path = tmp_path / "environment.yml"
    path.write_text(dedent('''
        name: clinic
        channels:
          - conda-forge
        dependencies:
          - python=3.12
          - pip
          - pip:
              - -e ../iryo-kernel
              - python-dateutil==2.9.0.post0
        '''), encoding="utf-8")
    env = cg.read_environment_yml(str(path))
    assert env == {"name": "clinic", "dependencies": ["python=3.12", "pip"],
                   "pip": ["-e ../iryo-kernel", "python-dateutil==2.9.0.post0"]}


def test_site_locator_follows_extractor_conventions():
    source = dedent('''
        import a.b.c as d
        from .. import helpers
        from x.y import z


        @lib.deco(1)
        class K(base.Base, Mixin):
            pass


        def f(o, h, m, s):
            o.m(1)
            h["k"](2)
            getattr(o, "m")(3)
            m += m + 1
            s["k"] = s["j"]
            o.prop = o.prop
            with A() as a, B():
                pass
        ''')
    loc = gt_lib.SiteLocator(source)
    lines = source.splitlines()

    def at(kind, line, token, last=False):
        text = lines[line - 1]
        col = text.rindex(token) if last else text.index(token)
        return loc.find(kind, line, col) is not None

    assert at("import", 1, "c as d") and at("import", 2, "helpers") and at("import", 3, "y import")
    assert at("decorator", 6, "deco") and at("base", 7, "Base") and at("base", 7, "Mixin")
    assert at("call", 12, "m(1)") and at("call", 13, "h[") and at("call", 14, "getattr")
    assert not at("call", 14, '(3)')
    assert at("operator", 15, "+=") and at("operator", 15, "+ 1")
    assert at("subscript", 16, '["k"]') and at("subscript", 16, '["j"]')
    assert at("attribute_set", 17, "prop =") and at("attribute_get", 17, "prop", last=True)
    assert at("with", 18, "with") and at("with", 18, ", B")


def test_utf16_conversions():
    line = 'x = "𠮷田" + y'
    assert gt_lib.utf16_len(line[: line.index("y")]) == 12
    assert gt_lib.utf16_to_utf8(line, 12) == len(line[: line.index("y")].encode("utf-8"))
    assert gt_lib.utf8_to_utf16(line, len('x = "𠮷'.encode("utf-8"))) == 7
    assert gt_lib.split_lines("a\r\nb\rc\x0cd\ne") == ["a", "b", "c\x0cd", "e"]


def test_def_index_maps_first_lines():
    source = "@deco\n@other\ndef f():\n    g = lambda: 1\n    return g\n\nclass C:\n    @property\n    def p(self):\n        return 1\n"
    index = gt_lib.DefIndex(source)
    assert index.defs["f"] == [("function", 3, 1)]
    assert index.by_first_line[(1, "f")] == "f"
    assert index.by_first_line[(4, "<lambda>")] == "f.<locals>.<lambda@4>"
    assert index.by_first_line[(8, "p")] == "C.p{get}"
    with pytest.raises(SystemExit) as info:
        gt_lib.DefIndex("def broken(:\n    pass\n", "x.py")
    assert "cannot parse x.py" in str(info.value) and "uv run --python 3.12" in str(info.value)


def test_cross_repo_edges_follow_from_peer_cases(two_repos, capsys):
    generate(two_repos)
    code, out = check(two_repos, capsys)
    assert code == 0, out
    assert "3 cross-repo edges" in out
    cases_py = os.path.join(two_repos, "ground_truth/cases.py")
    text = open(cases_py, encoding="utf-8").read().replace(
        '"source": "app:src/apppkg/main.py:run"', '"source": "app:src/apppkg/main.py:<module>"')
    write(two_repos, "ground_truth/cases.py", text)
    generate(two_repos)
    code, out = check(two_repos, capsys)
    assert code == 1
    assert "lacks an edge implied by the peer cases" in out and "app:src/apppkg/main.py:run" in out
    assert "has an edge no peer case implies" in out


def test_peer_targets_name_their_repo(two_repos, capsys):
    generate(two_repos)

    def change(manifest):
        cases = {c["id"]: c for c in manifest["cases"]}
        del cases["XRP-001"]["expect"]["targets"][0]["repo"]
        cases["XRP-003"]["expect"]["targets"][0]["repo"] = "app"
    edit_manifest(two_repos, change)
    code, out = check(two_repos, capsys)
    assert code == 1
    assert "XRP-001: peer target libpkg.core lacks 'repo'" in out
    assert "lib/src/libpkg/core.py is in repo lib, target says app" in out
