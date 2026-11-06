"""Pure helpers of resolution.py: records, identities, class refs, stats, files, command."""

import hashlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

from graph_generator import resolution
from graph_generator.py_classify import Classified, DeclHit
from graph_generator.py_model import Env, External, SessionGroup, SiteRecord, Target
from graph_generator.py_semantics import ClassRef
from graph_generator.resolution import (
    _class_ref,
    _heaviest_first,
    _identity,
    _lsp_record,
    _match_span,
    _metaclass_site,
    _needs_rules,
    _no_rule,
    _points_into,
    _stats,
    lsp_command,
    resolutions_hash,
    write_json_atomic,
    write_resolutions,
)

SITE = {"caller": "app.main.<module>", "kind": "call", "name": "f", "line": 3, "col": 0}
TS = "/ts/typeshed-fallback"
SP = "/env/lib/python3.12/site-packages"


def hit(qualname, kind="method", relpath="app/util.py"):
    return DeclHit(kind=kind, relpath=relpath, module="app.util", qualname=qualname, line=1, unit="app")


def target(qualname, kind="method", relpath="app/util.py", repo=None):
    return Target(unit="app", module="app.util", qualname=qualname, relpath=relpath, line=1,
                  kind=kind, repo=repo)


def in_repo(relpath="app/util.py", line0=0, col0=4):
    return Classified(kind="in-repo", path="/repo/" + relpath, line0=line0, col0=col0, relpath=relpath)


def ext(kind, path, dist=None, **kw):
    return Classified(kind=kind, path=path, line0=0, col0=4, dist=dist, **kw)


class Decls:
    """DeclIndex stand-in: target() refuses value hits, as sub-plan 06's does."""

    def __init__(self, hits=None):
        self.hits = hits or {}

    def target(self, h):
        if h.kind not in ("method", "class", "module"):
            raise ValueError(f"a {h.kind} hit is not a target")
        return Target(unit=h.unit, module=h.module, qualname=h.qualname, relpath=h.relpath,
                      line=h.line, kind=h.kind)

    def at(self, relpath, line0, col0):
        return self.hits.get((relpath, line0, col0))


SHARED = SimpleNamespace(decls=Decls(), typeshed=TS, peer_repo_roots={"shared": "/peers/shared"}, peer_decls={
    "shared": Decls({("libs/core.py", 0, 4): DeclHit(kind="class", relpath="libs/core.py",
                                                     module="core", qualname="Core", line=1,
                                                     unit="iryo-shared"),
                     ("libs/core.py", 5, 4): DeclHit(kind="class", relpath="libs/core.py",
                                                     module="core", qualname="Other", line=6,
                                                     unit="iryo-shared"),
                     ("libs/conf.py", 0, 4): DeclHit(kind="value", relpath="libs/conf.py",
                                                     module="conf", qualname="<module>", line=1,
                                                     unit="iryo-shared")})})
SYMBOLS = {
    TS + "/stdlib/builtins.pyi": ("builtins", "print"),
    TS + "/stdlib/json/__init__.pyi": ("json", "loads"),
    TS + "/stdlib/io.pyi": ("io", "open"),
    "/usr/lib/python3.12/json/decoder.py": ("json.decoder", "JSONDecoder"),
    TS + "/stubs/PyYAML/yaml/__init__.pyi": ("yaml", "safe_load"),
    SP + "/dateutil/parser.py": ("dateutil.parser", "parse"),
}
CCTX = SimpleNamespace(base_stdlib_dirs=("/usr/lib/python3.12",),
                       env=Env(prefix="/env", kind="venv", source="unit-venv",
                               python_version="3.12", site_packages=(SP,)))


@pytest.fixture(autouse=True)
def fake_classified_symbol(monkeypatch):
    monkeypatch.setattr(resolution, "classified_symbol", lambda c, ctx: SYMBOLS.get(c.path))


def test_one_in_repo_target_is_resolved_by_lsp():
    rec = _lsp_record(SITE, [in_repo()], [hit("helper")], SHARED, CCTX)
    assert (rec.status, rec.via, rec.target, rec.candidates) == ("resolved", "lsp", target("helper"), [])


def test_repeated_answers_fold_to_one_target():
    rec = _lsp_record(SITE, [in_repo(), in_repo(col0=5)], [hit("helper"), hit("helper")], SHARED, CCTX)
    assert (rec.status, rec.target) == ("resolved", target("helper"))


def test_several_in_repo_targets_are_ambiguous_union():
    rec = _lsp_record(SITE, [in_repo(), in_repo(line0=9)], [hit("a"), hit("b")], SHARED, CCTX)
    assert (rec.status, rec.via, rec.target, rec.reason) == ("ambiguous", "lsp", None, "union")
    assert rec.candidates == [target("a"), target("b")]


def test_a_variable_or_parameter_target_is_dynamic():
    rec = _lsp_record(SITE, [in_repo()], [hit("x", kind="value")], SHARED, CCTX)
    assert (rec.status, rec.via, rec.target, rec.candidates) == ("dynamic", "lsp", None, [])


def test_in_repo_mixed_with_external_is_ambiguous_mixed():
    rec = _lsp_record(SITE, [in_repo(), ext("stdlib", TS + "/stdlib/json/__init__.pyi", "stdlib")],
                      [hit("loads"), None], SHARED, CCTX)
    assert (rec.status, rec.reason, rec.candidates) == ("ambiguous", "mixed", [target("loads")])
    assert rec.external == External(dist="stdlib", evidence="location", module="json", qualname="loads")


@pytest.mark.parametrize("extra, extra_hit, reason", [
    (in_repo(line0=7), hit("x", kind="value"), "ambiguous"),
    (in_repo(line0=7), None, "ambiguous"),
    (ext("unknown", "/elsewhere/x.py"), None, "mixed"),
])
def test_one_target_with_any_doubt_is_ambiguous(extra, extra_hit, reason):
    rec = _lsp_record(SITE, [in_repo(), extra], [hit("f"), extra_hit], SHARED, CCTX)
    assert (rec.status, rec.candidates, rec.reason) == ("ambiguous", [target("f")], reason)


@pytest.mark.parametrize("kind, status", [("call", "dynamic"), ("import", "resolved")])
def test_a_module_hit_counts_only_for_import_sites(kind, status):
    rec = _lsp_record(dict(SITE, kind=kind), [in_repo(line0=0, col0=0)],
                      [hit("", kind="module")], SHARED, CCTX)
    assert rec.status == status
    assert rec.target == (target("", kind="module") if status == "resolved" else None)


def test_in_repo_location_without_a_node_is_no_declaration():
    rec = _lsp_record(SITE, [in_repo()], [None], SHARED, CCTX)
    assert (rec.status, rec.via, rec.reason) == ("unresolved", "none", "no-declaration")


@pytest.mark.parametrize("answer, status, external", [
    (ext("builtin", TS + "/stdlib/builtins.pyi"), "builtin",
     External(dist=None, evidence="location", module="builtins", qualname="print")),
    (ext("stdlib", "/usr/lib/python3.12/json/decoder.py", "stdlib"), "external",
     External(dist="stdlib", evidence="location", module="json.decoder", qualname="JSONDecoder")),
    (ext("stub", TS + "/stubs/PyYAML/yaml/__init__.pyi", "pyyaml"), "external",
     External(dist="pyyaml", evidence="stub", module="yaml", qualname="safe_load")),
    (ext("installed", SP + "/dateutil/parser.py", "python-dateutil"), "external",
     External(dist="python-dateutil", evidence="installed", module="dateutil.parser",
              qualname="parse")),
    (ext("installed", "/elsewhere/x.py", "x"), "external",
     External(dist="x", evidence="installed", module=None, qualname=None)),
])
def test_external_answers(answer, status, external):
    rec = _lsp_record(SITE, [answer], [None], SHARED, CCTX)
    assert (rec.status, rec.via, rec.external, rec.target) == (status, "lsp", external, None)


def test_builtin_and_stdlib_together_are_external_stdlib():
    answers = [ext("builtin", TS + "/stdlib/builtins.pyi"),
               ext("stdlib", TS + "/stdlib/io.pyi", "stdlib")]
    rec = _lsp_record(SITE, answers, [None, None], SHARED, CCTX)
    assert (rec.status, rec.external.module) == ("external", "io")


def peer(line0=0, relpath="libs/core.py"):
    return Classified(kind="peer", path="/peers/shared/" + relpath, line0=line0, col0=4,
                      peer_repo="shared", peer_relpath=relpath)


@pytest.mark.parametrize("answers, reason", [
    ([peer(), peer(line0=5)], "union"),
    ([peer(), ext("stdlib", TS + "/stdlib/io.pyi", "stdlib")], "mixed"),
    ([peer(), peer(relpath="libs/other.py")], "mixed"),
    ([ext("installed", SP + "/dateutil/parser.py", "python-dateutil"),
      ext("stub", TS + "/stubs/PyYAML/yaml/__init__.pyi", "pyyaml")], "mixed"),
    ([ext("builtin", TS + "/stdlib/builtins.pyi"),
      ext("installed", SP + "/dateutil/parser.py", "python-dateutil")], "mixed"),
])
def test_external_answers_that_disagree_are_ambiguous_without_a_pick(answers, reason):
    rec = _lsp_record(SITE, answers, [None] * len(answers), SHARED, CCTX)
    assert (rec.status, rec.via, rec.reason) == ("ambiguous", "lsp", reason)
    assert (rec.target, rec.candidates, rec.external) == (None, [], None)


@pytest.mark.parametrize("other, other_hit", [
    (ext("unknown", "/elsewhere/x.py"), None),
    (ext("unscanned", "/repo/build/x.py"), None),
    (ext("stub-only", "/repo/app/x.pyi"), None),
    (in_repo(line0=7), None),
])
def test_a_peer_target_beside_an_unusable_answer_is_mixed_without_a_pick(other, other_hit):
    rec = _lsp_record(SITE, [peer(), other], [None, other_hit], SHARED, CCTX)
    assert (rec.status, rec.via, rec.reason) == ("ambiguous", "lsp", "mixed")
    assert (rec.target, rec.candidates, rec.external) == (None, [], None)


def test_the_same_external_answer_twice_is_one_answer():
    answers = [peer(), Classified(kind="peer", path="/peers/shared/libs/core.py", line0=0,
                                  col0=4, peer_repo="shared", peer_relpath="libs/core.py")]
    rec = _lsp_record(SITE, answers, [None, None], SHARED, CCTX)
    assert (rec.status, rec.target.qualname, rec.target.repo) == ("external", "Core", "shared")


def test_peer_answer_with_a_declaration_carries_the_peer_target():
    answer = ext("peer", "/peers/shared/libs/core.py", peer_repo="shared",
                 peer_relpath="libs/core.py")
    rec = _lsp_record(SITE, [answer], [None], SHARED, CCTX)
    assert rec.status == "external"
    assert rec.target == Target(unit="iryo-shared", module="core", qualname="Core",
                                relpath="libs/core.py", line=1, kind="class", repo="shared")
    assert rec.external == External(dist="iryo-shared", evidence="location", module="core",
                                    qualname="Core")


@pytest.mark.parametrize("relpath, dist, module", [
    ("libs/other.py", None, None),
    ("libs/conf.py", "iryo-shared", "conf"),
])
def test_peer_answer_without_a_def_or_class_has_no_target(relpath, dist, module):
    answer = ext("peer", "/peers/shared/" + relpath, peer_repo="shared", peer_relpath=relpath)
    rec = _lsp_record(SITE, [answer], [None], SHARED, CCTX)
    assert (rec.status, rec.target) == ("external", None)
    assert (rec.external.dist, rec.external.module, rec.external.qualname) == (dist, module, None)


@pytest.mark.parametrize("kind, reason", [
    ("unscanned", "unscanned"), ("unknown", "unknown-location"), ("stub-only", "stub-only")])
def test_unusable_locations_are_unresolved_with_their_reason(kind, reason):
    rec = _lsp_record(SITE, [ext(kind, "/repo/build/x.py")], [None], SHARED, CCTX)
    assert (rec.status, rec.via, rec.reason) == ("unresolved", "none", reason)


@pytest.mark.parametrize("record, expected", [
    (SiteRecord(site=SITE, status="resolved", via="lsp", target=target("logged")), target("logged")),
    (SiteRecord(site=SITE, status="resolved", via="lsp", candidates=[target("a"), target("b")]), None),
    (SiteRecord(site=SITE, status="external", via="lsp",
                external=External(dist="stdlib", evidence="location", module="functools",
                                  qualname="cache")), "functools.cache"),
    (SiteRecord(site=SITE, status="builtin", via="lsp",
                external=External(dist=None, evidence="location", module="builtins",
                                  qualname="staticmethod")), "builtins.staticmethod"),
    (SiteRecord(site=SITE, status="external", via="lsp",
                external=External(dist="x", evidence="installed", module="x")), "x"),
    (SiteRecord(site=SITE, status="ambiguous", via="lsp", candidates=[target("a")]), None),
    (SiteRecord(site=SITE, status="unresolved", via="none", reason="no-answer"), None),
])
def test_decorator_identity(record, expected):
    assert _identity(record) == expected


@pytest.mark.parametrize("record, expected", [
    (SiteRecord(site=SITE, status="resolved", via="lsp", target=target("Base", kind="class")),
     ClassRef(in_repo=True, qualname="Base", relpath="app/util.py")),
    (SiteRecord(site=SITE, status="resolved", via="lsp", target=target("make")),
     ClassRef(in_repo=False, qualname="")),
    (SiteRecord(site=SITE, status="external", via="lsp",
                external=External(dist="stdlib", evidence="location", module="abc", qualname="ABC")),
     ClassRef(in_repo=False, qualname="abc.ABC", dist="stdlib")),
    (SiteRecord(site=SITE, status="builtin", via="lsp",
                external=External(dist=None, evidence="location", module="builtins",
                                  qualname="Exception")),
     ClassRef(in_repo=False, qualname="builtins.Exception")),
    (SiteRecord(site=SITE, status="external", via="lsp",
                target=target("Core", kind="class", repo="shared"),
                external=External(dist="iryo-shared", evidence="location", module="core",
                                  qualname="Core")),
     ClassRef(in_repo=False, qualname="core.Core", dist="iryo-shared")),
    (SiteRecord(site=SITE, status="ambiguous", via="lsp", candidates=[target("A", kind="class")]),
     ClassRef(in_repo=False, qualname="")),
    (None, ClassRef(in_repo=False, qualname="")),
])
def test_class_refs_for_the_class_model(record, expected):
    assert _class_ref(record) == expected


@pytest.mark.parametrize("kind, answers, hits, expected", [
    ("operator", [in_repo()], [hit("f")], True),
    ("attribute_get", [in_repo()], [hit("f")], True),
    ("import", [], [], False),
    ("base", [in_repo()], [hit("B", kind="class")], False),
    ("call", [], [], True),
    ("call", [ext("builtin", TS + "/stdlib/builtins.pyi")], [None], True),
    ("call", [in_repo()], [hit("C", kind="class")], True),
    ("call", [in_repo()], [hit("x", kind="value")], True),
    ("call", [in_repo()], [None], True),
    ("call", [in_repo(line0=0, col0=0)], [hit("", kind="module")], True),
    ("call", [in_repo()], [hit("f")], False),
    ("decorator", [in_repo()], [hit("f")], False),
    ("call", [ext("stdlib", TS + "/stdlib/os/__init__.pyi")], [None], False),
])
def test_rules_run_only_when_spec_5_2_step_5_asks(kind, answers, hits, expected):
    assert _needs_rules(dict(SITE, kind=kind), answers, hits) is expected


@pytest.mark.parametrize("span, positions, expected", [
    ({"text": "mod.Other", "line": 1, "col": 22}, [(1, 8), (1, 22), (1, 29)], 1),
    ({"text": "Generic[T]", "line": 1, "col": 25}, [(1, 18), (1, 25)], 1),
    ({"text": "make_base()", "line": 1, "col": 8}, [(1, 12)], None),
    ({"text": "Mystery", "line": 2, "col": 0}, [(1, 0)], None),
])
def test_bases_and_decorators_match_their_site_only_exactly(span, positions, expected):
    assert _match_span(span, positions) == expected


def test_stats_count_statuses_vias_reasons_and_distributions():
    recs = [SiteRecord(site=SITE, status="resolved", via="lsp", target=target("f")),
            SiteRecord(site=SITE, status="unresolved", via="none", reason="timeout"),
            SiteRecord(site=SITE, status="external", via="lsp",
                       external=External(dist="stdlib", evidence="location")),
            SiteRecord(site=SITE, status="external", via="import-table",
                       external=External(dist=None, evidence="unattributed"))]
    stats = _stats([r.to_json() for r in recs], 1.23456)
    assert stats == {
        "by_status": {"external": 2, "resolved": 1, "unresolved": 1},
        "by_via": {"import-table": 1, "lsp": 2, "none": 1},
        "by_reason": {"timeout": 1},
        "external_by_distribution": {"stdlib": 1, "unattributed": 1},
        "sites_total": 4, "elapsed_seconds": 1.235, "timeouts": 1}


def test_no_rule_record_is_unresolved_without_an_answer():
    rec = _no_rule(SITE)
    assert (rec.status, rec.via, rec.reason, rec.target, rec.external) == (
        "unresolved", "none", "no-rule", None, None)
    assert rec.site == SITE and rec.site is not SITE


@pytest.mark.parametrize("record, expected", [
    (SiteRecord(site=SITE, status="resolved", via="lsp", target=target("f", relpath="b.py")), True),
    (SiteRecord(site=SITE, status="resolved", via="convention:init",
                target=target("f", relpath="a.py"),
                static_target=target("g", relpath="b.py")), True),
    (SiteRecord(site=SITE, status="ambiguous", via="lsp",
                candidates=[target("f", relpath="a.py"), target("g", relpath="b.py")]), True),
    (SiteRecord(site=SITE, status="external", via="lsp",
                target=target("Core", kind="class", relpath="b.py", repo="shared")), False),
    (SiteRecord(site=SITE, status="resolved", via="lsp", target=target("f", relpath="a.py")), False),
    (SiteRecord(site=SITE, status="unresolved", via="none", reason="no-answer"), False),
])
def test_points_into_checks_target_static_target_and_candidates(record, expected):
    assert _points_into(record, {(None, "b.py"), ("shared", "c.py")}) is expected


def test_metaclass_site_is_a_base_site_at_the_keyword():
    cls = {"qualname": "M", "start_line": 3, "end_line": 5,
           "metaclass": {"text": "abc.ABCMeta", "line": 3, "col": 22}}
    site = _metaclass_site(cls, {"syntax_errors": [9]})
    assert (site["kind"], site["name"], site["line"], site["col"], site["end_col"]) == (
        "base", "ABCMeta", 3, 22, 29)
    assert (site["dotted"], site["block_id"], site["error_region"]) == ("abc.ABCMeta", None, False)
    assert _metaclass_site(cls, {"syntax_errors": [3]})["error_region"] is True
    assert _metaclass_site(cls, {"syntax_errors": [5, 9]})["error_region"] is True
    call = dict(cls, metaclass={"text": "make_meta(1)", "line": 3, "col": 18})
    assert _metaclass_site(call, {})["name"] == "make_meta"


def test_heaviest_group_first_by_sites_then_files():
    def record(n):
        return {"classes": [{"members": [{"sites": [{"kind": "call"}] * n}]}]}
    entities = {"a.py": record(1), "b.py": record(5), "c.py": record(2), "d.py": record(2)}
    env = Env(prefix="/e", kind="empty", source="empty", python_version="3.12")
    groups = [SessionGroup(group_id=g, env=env, python_version="3.12", units=[], exec_envs=[],
                           config_dir="/c", files=files)
              for g, files in (("g1", ["a.py"]), ("g2", ["b.py"]), ("g3", ["c.py", "d.py"]),
                               ("g4", ["a.py", "a.py"]))]
    assert [g.group_id for g in _heaviest_first(groups, entities)] == ["g2", "g3", "g4", "g1"]


def test_lsp_command_prefers_the_interpreter_bin_dir(tmp_path, monkeypatch):
    bindir = tmp_path / "venv bin"
    bindir.mkdir()
    exe = bindir / "pyright-langserver"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(bindir / "python"))
    assert lsp_command("pyright-langserver --stdio") == [str(exe), "--stdio"]
    assert lsp_command("/opt/x/pyright-langserver --stdio") == ["/opt/x/pyright-langserver", "--stdio"]
    assert lsp_command("'my server' --flag 'a b'")[1:] == ["--flag", "a b"]


def test_write_json_atomic_replaces_and_leaves_no_temp_file(tmp_path):
    path = tmp_path / "out dir" / "resolutions.json"
    write_resolutions({"version": 1, "x": "会計", "file": os.fsdecode(b"bad\xff.py")}, str(path))
    raw = path.read_bytes()
    assert raw.isascii() and b"\\u4f1a\\u8a08" in raw and b"\\udcff" in raw
    write_json_atomic({"version": 2}, str(path))
    assert json.loads(path.read_text(encoding="utf-8")) == {"version": 2}
    with pytest.raises(TypeError):
        write_json_atomic({"bad": object()}, str(path))
    assert json.loads(path.read_text(encoding="utf-8")) == {"version": 2}
    assert sorted(os.listdir(path.parent)) == ["resolutions.json"]


def test_resolutions_hash_is_the_sorted_json_sha256_without_stats():
    a = {"version": 1, "repo": "r", "files": {"x.py": {"calls": []}},
         "stats": {"elapsed_seconds": 1.5, "sites_total": 0}}
    b = {"files": {"x.py": {"calls": []}}, "repo": "r", "version": 1,
         "stats": {"elapsed_seconds": 9.0, "sites_total": 0}}
    expected = hashlib.sha256(json.dumps(
        {"files": {"x.py": {"calls": []}}, "repo": "r", "version": 1},
        sort_keys=True).encode()).hexdigest()
    assert resolutions_hash(a) == resolutions_hash(b) == expected
    assert resolutions_hash(dict(a, repo="s")) != expected
