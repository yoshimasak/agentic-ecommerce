import json
import os
import sys

import pytest

import generate_manifest as gm
import trace_oracle as to
from conftest import write

pytestmark = pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="the oracle runs on Python 3.12")


def run_oracle(root):
    lines = []
    code = to.Oracle(root, printer=lines.append).run()
    return code, "\n".join(lines)


def prepared(root, change=None):
    assert gm.main(["generate_manifest.py", root]) == 0
    if change:
        path = os.path.join(root, "ground_truth", "manifest.json")
        with open(path, encoding="utf-8") as handle:
            manifest = json.load(handle)
        change({c["id"]: c for c in manifest["cases"]})
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False)
    return root


def test_tiny_fixture_confirms_every_case(tiny):
    code, out = run_oracle(prepared(tiny))
    assert code == 0, out
    assert "entry tiny: ok" in out
    assert "  OK      DEC-001   tinylib.core.Greeter.shout" in out
    assert "summary: 9 cases: 9 confirmed, 0 missed, 0 not run by their entry, 0 without entry" in out


def test_wrong_target_is_a_miss(tiny):
    def change(cases):
        cases["TWIN-001"]["expect"]["targets"][0]["qualname"] = "Greeter.__init__"
    code, out = run_oracle(prepared(tiny, change))
    assert code == 1
    assert "MISS    TWIN-001" in out


def test_undocumented_runtime_target_is_a_miss(tiny):
    def change(cases):
        cases["CTOR-003"]["expect"]["runtime_targets"] = []
        cases["CTOR-002"]["expect"]["runtime_targets"] = [cases["TWIN-001"]["expect"]["targets"][0]]
    code, out = run_oracle(prepared(tiny, change))
    assert code == 1
    assert "MISS    CTOR-003  undocumented runtime target tinylib.core.Odd.__new__" in out
    assert "MISS    CTOR-002  runtime target tinylib.core.Greeter.greet not observed at the site" in out


def test_dynamic_and_unresolved_cases_document_what_runs(tiny):
    def change(cases):
        greet, init = cases["TWIN-001"]["expect"]["targets"][0], cases["CTOR-001"]["expect"]["targets"][0]
        for cid, status, runtime in (("TWIN-001", "dynamic", []), ("CTOR-001", "unresolved", [init])):
            cases[cid]["expect"] = {"status": status, "targets": [], "candidates": [], "static_target": None,
                                    "syntactic_target": None, "runtime_targets": runtime}
    code, out = run_oracle(prepared(tiny, change))
    assert code == 1
    assert "MISS    TWIN-001  undocumented runtime target tinylib.core.Greeter.greet" in out
    assert "OK      CTOR-001  observed tinylib.core.Greeter (lib/src/tinylib/core.py), tinylib.core.Greeter.__init__" in out


def test_syntactic_target_must_be_entered_first(tiny):
    def change(cases):
        cases["DEC-001"]["expect"]["syntactic_target"] = "tinylib.core.traced"
    code, out = run_oracle(prepared(tiny, change))
    assert code == 1
    assert "MISS    DEC-001   syntactic target tinylib.core.traced not entered first" in out


def test_external_distribution_is_checked(tiny):
    def change(cases):
        cases["CLS-001"]["expect"]["external"] = {"dist": "six"}
        cases["CLS-002"]["expect"]["status"] = "external"
        cases["CLS-002"]["expect"]["external"] = {"dist": "stdlib"}
    code, out = run_oracle(prepared(tiny, change))
    assert code == 1
    assert "MISS    CLS-001   expected external six" in out
    assert "MISS    CLS-002   expected external stdlib" in out


def test_unexecuted_cases_are_listed_and_not_run_fails(tiny):
    main_py = os.path.join(tiny, "app/src/tinyapp/main.py")
    with open(main_py, "a", encoding="utf-8") as handle:
        handle.write('\n\ndef unused(g: Greeter) -> str:\n    return g.greet("nobody")\n')
    cases_py = os.path.join(tiny, "ground_truth/cases.py")
    with open(cases_py, "a", encoding="utf-8") as handle:
        handle.write('CASES.append({**CASES[0], "id": "TWIN-002", "snippet": \'g.greet("nobody")\'})\n'
                     'CASES.append({**CASES[0], "id": "TWIN-003", "snippet": \'g.greet("nobody")\', '
                     '"token": "g", "site_kind": "call", "entry": None})\n')

    def change(cases):
        cases["TWIN-003"]["token"] = "greet"
        cases["TWIN-003"]["col"] = cases["TWIN-002"]["col"]
    code, out = run_oracle(prepared(tiny, change))
    assert code == 1
    assert "NOT-RUN TWIN-002  site not reached" in out
    assert "UNEXEC  TWIN-003 (no entry)" in out


def test_failing_entry_is_reported(tiny):
    write(tiny, "ground_truth/oracle_entries.json", json.dumps(
        [{"id": "tiny", "repo": ".", "cwd": "app", "argv": ["-m", "tinyapp.absent"], "pythonpath": ["app/src"]}]))
    code, out = run_oracle(prepared(tiny))
    assert code == 1
    assert "entry tiny: FAILED" in out
    assert "No module named tinyapp.absent" in out


def test_main_usage():
    assert to.main(["trace_oracle.py"]) == 2


def test_peer_targets_and_sitepath(two_repos):
    code, out = run_oracle(prepared(two_repos))
    assert code == 0, out
    assert "summary: 4 cases: 4 confirmed" in out


def test_peer_constructor_init_must_be_documented(two_repos):
    def change(cases):
        cases["XRP-002"]["expect"]["runtime_targets"] = []
    code, out = run_oracle(prepared(two_repos, change))
    assert code == 1
    assert "MISS    XRP-002   undocumented runtime target libpkg.core.Thing.__init__" in out
