import json
import os

import pytest

import generate_manifest as gm
from conftest import write


def manifest_of(root):
    with open(os.path.join(root, "ground_truth", "manifest.json"), encoding="utf-8") as handle:
        return json.load(handle)


def test_writes_manifest_with_lines_and_utf16_columns(tiny, capsys):
    assert gm.main(["generate_manifest.py", tiny]) == 0
    assert "9 cases, 2 pins" in capsys.readouterr().out
    manifest = manifest_of(tiny)
    assert (manifest["version"], manifest["fixture"]) == (1, "tiny")
    assert (manifest["python_version"], manifest["platform"]) == ("3.12", "Linux")
    assert manifest["repos"] == [{"name": "tiny", "dir": "."}]
    cases = {c["id"]: c for c in manifest["cases"]}
    assert (cases["TWIN-001"]["line"], cases["TWIN-001"]["col"]) == (8, 19)
    assert (cases["DUN-001"]["line"], cases["DUN-001"]["col"]) == (8, 40)
    assert (cases["CLS-002"]["line"], cases["CLS-002"]["col"]) == (9, 26)


def test_targets_gain_module_qualname_and_def_line(tiny):
    gm.main(["generate_manifest.py", tiny])
    cases = {c["id"]: c for c in manifest_of(tiny)["cases"]}
    target = cases["DUN-001"]["expect"]["targets"][0]
    assert (target["module"], target["qualname"], target["line"]) == ("tinylib.core", "Greeter.title{get}", 20)
    decorated = cases["DEC-001"]["expect"]["targets"][0]
    assert (decorated["qualname"], decorated["line"]) == ("Greeter.shout", 24)
    module = cases["IMP-001"]["expect"]["targets"][0]
    assert (module["module"], module["qualname"]) == ("tinylib.core", "")
    pins = {p["fq"]: p for p in manifest_of(tiny)["decl_pins"]}
    assert pins["tinylib.core.traced.<locals>.wrapper"]["line"] == 6


def test_token_occurrence_and_identifier_boundaries():
    assert gm.token_offset("logger.log(log)", "log", 1) == 7
    assert gm.token_offset("logger.log(log)", "log", 2) == 11
    assert gm.token_offset("a + b + c", "+", 2) == 6
    assert gm.token_offset("logger.flush()", "log", 1) is None


def test_lambda_overload_and_redefinition_qualnames(tmp_path):
    path = tmp_path / "m.py"
    path.write_text(
        "from typing import overload\n"
        "class C:\n"
        "    @overload\n"
        "    def f(self, x: int) -> int: ...\n"
        "    @overload\n"
        "    def f(self, x: str) -> str: ...\n"
        "    def f(self, x):\n"
        "        return x\n"
        "def outer():\n"
        "    g = lambda v: v\n"
        "    def inner():\n"
        "        return 1\n"
        "    return g, inner\n"
        "def dup():\n"
        "    return 1\n"
        "def dup():\n"
        "    return 2\n", encoding="utf-8")
    defs = gm.definitions(str(path))
    assert defs["C.f"][0] == 7
    assert defs["outer.<locals>.<lambda@10>"][0] == 10
    assert defs["outer.<locals>.inner"][0] == 11
    assert defs["dup"][0] == 16


def test_duplicate_snippet_and_missing_target_fail(tiny, capsys):
    main_py = os.path.join(tiny, "app/src/tinyapp/main.py")
    with open(main_py, "a", encoding="utf-8") as handle:
        handle.write('\n\ndef again(greeter):\n    return greeter.greet("𠮷")\n')
    assert gm.main(["generate_manifest.py", tiny]) == 1
    out = capsys.readouterr().out
    assert "TWIN-001: snippet occurs 2 times" in out


def test_unknown_target_is_reported(tiny, capsys):
    cases_py = os.path.join(tiny, "ground_truth/cases.py")
    text = open(cases_py, encoding="utf-8").read().replace("Greeter.greet", "Greeter.wave")
    write(tiny, "ground_truth/cases.py", text)
    assert gm.main(["generate_manifest.py", tiny]) == 1
    assert "tinylib.core.Greeter.wave not defined" in capsys.readouterr().out


def test_unparsable_file_stops_with_a_clear_message(tmp_path):
    path = tmp_path / "broken.py"
    path.write_text("def broken(:\n    pass\n", encoding="utf-8")
    with pytest.raises(SystemExit) as info:
        gm.definitions(str(path))
    assert "cannot parse" in str(info.value) and "uv run --python 3.12" in str(info.value)
