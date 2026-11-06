"""crossref: discovery of ingested repos, peer and env-mode edges, drops, Spanner write.

Every test builds a fake OUTPUT_DIR/repos/* tree from hand-written JSON.
"""

import json
import os

import pytest

from graph_generator import config, crossref, pipeline
from graph_generator.py_model import ENTITIES_VERSION, ID_SCHEME, RESOLUTIONS_VERSION, UNITS_VERSION
from graph_generator.setup_spanner_graph import write_columns


def cls(qualname, members=(), bases=()):
    return {"name": qualname.rsplit(".", 1)[-1], "qualname": qualname,
            "kind": "module" if qualname == "<module>" else "class", "class_decorators": [],
            "bases": [{"text": t, "line": line, "col": col} for t, line, col in bases],
            "metaclass": None, "defines": [], "start_line": 1, "end_line": 40,
            "members": [{"name": m.rsplit(".", 1)[-1], "qualname": m, "member_kind": "method"}
                        for m in members]}


def entity(module, unit, classes):
    return {"sha256": "0", "module": module, "unit": unit, "origin": "package",
            "syntax_errors": [], "classes": classes, "imports": [], "bindings": {},
            "exports": [], "attribute_names": []}


def target(qualname, kind="method", repo="shared", module="iryo_shared.money",
           relpath="src/iryo_shared/money.py", unit="iryo-shared"):
    return {"unit": unit, "module": module, "qualname": qualname, "relpath": relpath, "line": 3,
            "kind": kind, "repo": repo}


def rec(kind, line, col, caller, *, status="external", tgt=None, external=None, candidates=()):
    return {"site": {"caller": caller, "kind": kind, "name": "x", "line": line, "col": col},
            "status": status, "via": "lsp", "target": tgt, "static_target": None,
            "external": external, "candidates": list(candidates), "syntactic_target": None,
            "reason": None}


def write_repo(out, name, target_dir, entities, files, units=(), *, id_scheme=ID_SCHEME,
               prefix=None, skip=()):
    d = out / "repos" / name
    d.mkdir(parents=True)
    docs = {
        "graph_meta.json": {"repo": name, "target_dir": str(target_dir), "id_scheme": id_scheme,
                            "id_prefix": config.ID_PREFIX if prefix is None else prefix},
        "entities.json": {"version": ENTITIES_VERSION, "repo": name, "entities": entities},
        "resolutions.json": {"version": RESOLUTIONS_VERSION, "repo": name,
                             "engine": {"name": "pyright", "version": "1.1.414"}, "units": {},
                             "files": files, "stats": {}},
        "units.json": {"version": UNITS_VERSION, "repo": name, "units": list(units)},
    }
    for fname, doc in docs.items():
        if fname not in skip:
            (d / fname).write_text(json.dumps(doc), encoding="utf-8")
    return d


MONEY = "src/iryo_shared/money.py"
BASE = "src/iryo_shared/base.py"
APP = "src/web/app.py"

SHARED_ENTITIES = {
    MONEY: entity("iryo_shared.money", "iryo-shared", [
        cls("<module>", ["<module>", "round_yen"]),
        cls("Price", ["Price.__init__", "Price.add"])]),
    BASE: entity("iryo_shared.base", "iryo-shared", [
        cls("<module>", ["<module>"]), cls("Repo", ["Repo.save"])]),
}
WEB_ENTITIES = {
    APP: entity("web.app", "web", [
        cls("<module>", ["<module>", "main"]),
        cls("Checkout", ["Checkout.total"], bases=[("base.Repo", 7, 15)])]),
}
WEB_FILES = {APP: {
    "sha256": "0",
    "imports": [rec("import", 1, 17, "web.app.<module>",
                    tgt=target("", kind="module"))],
    "bases": [rec("base", 7, 20, "web.app.<module>",
                  tgt=target("Repo", kind="class", module="iryo_shared.base", relpath=BASE))],
    "calls": [
        rec("call", 4, 8, "web.app.main", tgt=target("Price", kind="class")),
        rec("call", 5, 6, "web.app.main", tgt=target("Price.add")),
        rec("call", 6, 6, "web.app.main", tgt=target("Price.add")),
        rec("attribute_get", 6, 20, "web.app.main", tgt=target("Price.add")),
        rec("call", 9, 15, "web.app.Checkout.total", tgt=target("round_yen")),
        rec("call", 10, 4, "web.app.main", status="ambiguous",
            candidates=[target("Price.add")]),
        rec("call", 11, 4, "web.app.main", external={"dist": "stdlib", "evidence": "location",
                                                    "module": "json", "qualname": "dumps"}),
        rec("call", 12, 4, "web.app.main", tgt=target("Order", kind="class", repo="api",
                                                       module="api.order", relpath="api/order.py",
                                                       unit="api")),
        rec("call", 13, 4, "web.app.main", tgt=target("Price.gone")),
        rec("call", 14, 4, "web.app.Gone.run", tgt=target("Price.add")),
        rec("with", 15, 9, "web.app.main", tgt=target("Price", kind="class")),
        rec("with", 16, 9, "web.app.main", tgt=target("Order", kind="class", repo="api",
                                                       module="api.order", relpath="api/order.py",
                                                       unit="api")),
    ]}}


@pytest.fixture
def two_repos(tmp_path):
    out = tmp_path / "out"
    write_repo(out, "shared", tmp_path / "src" / "shared", SHARED_ENTITIES, {})
    write_repo(out, "web", tmp_path / "src" / "web", WEB_ENTITIES, WEB_FILES)
    return out


def _named(table, row):
    return dict(zip(write_columns(table), row))


def test_discover_repos_checks_scheme_prefix_and_versions(tmp_path):
    out = tmp_path / "out"
    write_repo(out, "good", tmp_path / "g", {}, {})
    write_repo(out, "old-scheme", tmp_path / "o", {}, {}, id_scheme=ID_SCHEME + 1)
    write_repo(out, "other-prefix", tmp_path / "p", {}, {}, prefix="zz")
    write_repo(out, "no-resolutions", tmp_path / "n", {}, {}, skip=("resolutions.json",))
    msgs = []
    repos = crossref.discover_repos(str(out), printer=msgs.append)
    assert [r["repo"] for r in repos] == ["good"]
    assert set(repos[0]) == {"repo", "target_dir", "entities", "resolutions", "units"}
    assert len(msgs) == 3


def test_index_lookups(tmp_path):
    out = tmp_path / "out"
    write_repo(out, "web", tmp_path / "web", WEB_ENTITIES, {},
               units=[{"key": "web", "env": {"prefix": "/envs/web", "source": "provisioned",
                                             "python_version": "3.12"}}])
    idx = crossref._index(crossref.discover_repos(str(out), printer=lambda *a: None)[0])
    assert {(APP, "<module>"), (APP, "Checkout")} <= idx.classes
    assert idx.owner[(APP, "main")] == "<module>"
    assert idx.owner[(APP, "Checkout.total")] == "Checkout"
    assert idx.by_module == {"web.app": [APP]}
    assert idx.env_prefix == {"web": "/envs/web"} and idx.unit_keys == {"web"}
    assert crossref._child_class(idx, APP, 7, 20) == "Checkout"
    assert crossref._child_class(idx, APP, 7, 14) is None
    assert crossref._caller_qualname("web.app", "web.app.Checkout.total") == "Checkout.total"
    assert crossref._caller_qualname("", "main") == "main"


def test_peer_targets_become_edges_with_node_ids(two_repos):
    repos = crossref.discover_repos(str(two_repos), printer=lambda *a: None)
    derived = crossref.derive_cross_repo(repos, printer=lambda *a: None)
    mid = lambda r, p, q: pipeline._make_id("method", r, p, q)
    cid = lambda r, p, q: pipeline._make_id("class", r, p, q)
    calls = {(c["caller_method"], c["callee_method"]): c
             for c in (_named("CrossRepoCalls", r) for r in derived["CrossRepoCalls"])}
    assert set(calls) == {(mid("web", APP, "main"), mid("shared", MONEY, "Price.add")),
                          (mid("web", APP, "Checkout.total"), mid("shared", MONEY, "round_yen"))}
    add = calls[(mid("web", APP, "main"), mid("shared", MONEY, "Price.add"))]
    assert (add["site_kind"], add["symbol"], add["source_repo"], add["target_repo"]) == \
        ("call", "iryo_shared.money.Price.add", "web", "shared")
    refs = {(r["kind"], r["source_class"], r["target_class"], r["symbol"])
            for r in (_named("CrossRepoRef", x) for x in derived["CrossRepoRef"])}
    assert refs == {
        ("import", cid("web", APP, "<module>"), cid("shared", MONEY, "<module>"), "iryo_shared.money"),
        ("new", cid("web", APP, "<module>"), cid("shared", MONEY, "Price"), "iryo_shared.money.Price"),
        ("extends", cid("web", APP, "Checkout"), cid("shared", BASE, "Repo"), "iryo_shared.base.Repo"),
    }


def test_drops_are_listed_with_reasons_and_ordinary_externals_ignored(two_repos):
    repos = crossref.discover_repos(str(two_repos), printer=lambda *a: None)
    derived = crossref.derive_cross_repo(repos, printer=lambda *a: None)
    assert derived["drops"] == [
        {"reason": "repo not ingested", "repo": "web", "source": "src/web/app.py:12:4",
         "target": "api:api/order.py:Order"},
        {"reason": "node missing", "repo": "web", "source": "src/web/app.py:13:4",
         "target": "shared:src/iryo_shared/money.py:Price.gone"},
        {"reason": "node missing", "repo": "web", "source": "src/web/app.py:14:4",
         "target": "shared:src/iryo_shared/money.py:Price.add"},
    ]
    assert derived["stats"]["drops_by_reason"] == {"no owner": 0, "two owners": 0,
                                                   "node missing": 2, "repo not ingested": 1}
    assert derived["stats"]["call_edges"] == 2 and derived["stats"]["ref_edges"] == 3
    assert derived["stats"]["external_records"] == 13
    assert (derived["stats"]["not_edge_kind"], derived["stats"]["not_cross_repo"]) == (2, 1)


def test_dedupe_keeps_first_site_kind_and_ref_kinds_stay_separate(two_repos):
    repos = crossref.discover_repos(str(two_repos), printer=lambda *a: None)
    derived = crossref.derive_cross_repo(repos, printer=lambda *a: None)
    kinds = [_named("CrossRepoCalls", r)["site_kind"] for r in derived["CrossRepoCalls"]]
    assert kinds == ["call", "call"]
    assert len({r[0] for r in derived["CrossRepoRef"]}) == 3


def test_same_simple_name_in_another_repo_is_never_matched(tmp_path):
    """A target names (repo, relpath, qualname); a same-named class elsewhere never matches."""
    out = tmp_path / "out"
    write_repo(out, "shared", tmp_path / "s", {
        "src/other.py": entity("other", "iryo-shared", [cls("<module>", ["<module>"]),
                                                        cls("Price", ["Price.add"])])}, {})
    write_repo(out, "web", tmp_path / "w", WEB_ENTITIES, {APP: {
        "calls": [rec("call", 5, 6, "web.app.main", tgt=target("Price.add"))],
        "imports": [], "bases": []}})
    derived = crossref.derive_cross_repo(crossref.discover_repos(str(out), print), print)
    assert derived["CrossRepoCalls"] == []
    assert derived["drops"][0]["reason"] == "node missing"


def _env(prefix, dist_name, direct_url):
    sp = prefix / "lib" / "python3.12" / "site-packages"
    info = sp / f"{dist_name.replace('-', '_')}-0.1.dist-info"
    info.mkdir(parents=True)
    (prefix / "pyvenv.cfg").write_text("home = /usr/bin\nversion = 3.12.3\n", encoding="utf-8")
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist_name}\nVersion: 0.1\n",
                                   encoding="utf-8")
    (info / "RECORD").write_text(f"{dist_name.replace('-', '_')}/__init__.py,,\n", encoding="utf-8")
    if direct_url is not None:
        (info / "direct_url.json").write_text(json.dumps(direct_url), encoding="utf-8")


def _installed(dist, module, qualname):
    return {"dist": dist, "evidence": "installed", "module": module, "qualname": qualname}


LEGACY = {"legacy/iryo_shared/money.py": entity("iryo_shared.money", "iryo-shared-legacy", [
    cls("<module>", ["<module>"]), cls("Price", ["Price.add"])])}


def _env_layout(tmp_path, direct_url, *, nested_owner=False, dist="iryo-shared",
                module="iryo_shared.money", in_web=False, legacy=False, legacy_only=False):
    shared_root = tmp_path / "work" / "shared"
    shared_root.mkdir(parents=True)
    web_root = tmp_path / "web"
    out = tmp_path / "out"
    shared_entities = LEGACY if legacy_only else {**SHARED_ENTITIES, **(LEGACY if legacy else {})}
    write_repo(out, "shared", shared_root, shared_entities, {})
    if nested_owner:
        write_repo(out, "work", tmp_path / "work", {}, {})
    prefix = tmp_path / "envs" / "web"
    root = web_root if in_web else shared_root
    _env(prefix, dist, direct_url(root) if callable(direct_url) else direct_url)
    write_repo(out, "web", web_root, WEB_ENTITIES, {APP: {
        "calls": [rec("call", 5, 6, "web.app.main", external=_installed(dist, module, "Price.add"))],
        "imports": [rec("import", 1, 17, "web.app.<module>", external=_installed(dist, module, ""))],
        "bases": []}},
        units=[{"key": "web", "env": {"prefix": str(prefix), "source": "provisioned",
                                      "python_version": "3.12"}}])
    return out


ENV_CASES = [
    ("dir_info inside one repo",
     lambda root: {"url": root.as_uri(), "dir_info": {"editable": True}}, {}, (1, 1, [])),
    ("archive_info wheel inside one repo",
     lambda root: {"url": (root / "_wheels" / "iryo_shared-0.1-py3-none-any.whl").as_uri(),
                   "archive_info": {}}, {}, (1, 1, [])),
    ("no direct_url", None, {}, (0, 0, ["no owner", "no owner"])),
    ("index URL is not an owner", {"url": "https://example.org/x.whl", "archive_info": {}}, {},
     (0, 0, ["no owner", "no owner"])),
    ("two owners", lambda root: {"url": root.as_uri(), "dir_info": {}}, {"nested_owner": True},
     (0, 0, ["two owners", "two owners"])),
    ("module not in the owner", lambda root: {"url": root.as_uri(), "dir_info": {}},
     {"module": "iryo_shared.nowhere"}, (0, 0, ["node missing", "node missing"])),
    ("installed from the source repo itself", lambda root: {"url": root.as_uri(), "dir_info": {}},
     {"in_web": True}, (0, 0, [])),
    ("same module in two owner units, narrowed by distribution",
     lambda root: {"url": root.as_uri(), "dir_info": {}}, {"legacy": True}, (1, 1, [])),
    ("module only in another unit of the owner",
     lambda root: {"url": root.as_uri(), "dir_info": {}}, {"legacy_only": True},
     (0, 0, ["node missing", "node missing"])),
    ("installed record without a module", lambda root: {"url": root.as_uri(), "dir_info": {}},
     {"module": None}, (0, 0, ["node missing", "node missing"])),
]


@pytest.mark.parametrize("name,direct_url,opts,want", ENV_CASES, ids=[c[0] for c in ENV_CASES])
def test_env_mode_targets_need_exactly_one_owner(tmp_path, name, direct_url, opts, want):
    out = _env_layout(tmp_path, direct_url, **opts)
    derived = crossref.derive_cross_repo(crossref.discover_repos(str(out), print), print)
    reasons = sorted(d["reason"] for d in derived["drops"])
    assert (len(derived["CrossRepoCalls"]), len(derived["CrossRepoRef"]), reasons) == want
    if want[0]:
        row = _named("CrossRepoCalls", derived["CrossRepoCalls"][0])
        assert row["callee_method"] == pipeline._make_id("method", "shared", MONEY, "Price.add")


def test_env_mode_call_answered_with_a_module_is_neither_edge_nor_drop(tmp_path):
    out = tmp_path / "out"
    write_repo(out, "shared", tmp_path / "shared", SHARED_ENTITIES, {})
    write_repo(out, "web", tmp_path / "web", WEB_ENTITIES, {APP: {
        "calls": [rec("call", 5, 6, "web.app.main",
                      external=_installed("iryo-shared", "iryo_shared.money", None))],
        "imports": [], "bases": []}})
    derived = crossref.derive_cross_repo(crossref.discover_repos(str(out), print), print)
    assert (derived["CrossRepoCalls"], derived["CrossRepoRef"], derived["drops"]) == ([], [], [])
    assert derived["stats"]["not_edge_kind"] == 1


def test_env_mode_reads_a_pep582_lib(tmp_path):
    shared_root = tmp_path / "shared"
    shared_root.mkdir()
    out = tmp_path / "out"
    write_repo(out, "shared", shared_root, SHARED_ENTITIES, {})
    prefix = tmp_path / "web" / "__pypackages__" / "3.12"
    info = prefix / "lib" / "iryo_shared-0.1.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: iryo-shared\nVersion: 0.1\n",
                                   encoding="utf-8")
    (info / "RECORD").write_text("iryo_shared/__init__.py,,\n", encoding="utf-8")
    (info / "direct_url.json").write_text(json.dumps({"url": shared_root.as_uri(), "dir_info": {}}),
                                          encoding="utf-8")
    write_repo(out, "web", tmp_path / "web", WEB_ENTITIES, {APP: {
        "calls": [rec("call", 5, 6, "web.app.main",
                      external=_installed("iryo-shared", "iryo_shared.money", "Price.add"))],
        "imports": [], "bases": []}},
        units=[{"key": "web", "env": {"prefix": str(prefix), "source": "pdm-python",
                                      "python_version": "3.12", "kind": "pep582"}}])
    derived = crossref.derive_cross_repo(crossref.discover_repos(str(out), print), print)
    assert [_named("CrossRepoCalls", r)["callee_method"] for r in derived["CrossRepoCalls"]] == [
        pipeline._make_id("method", "shared", MONEY, "Price.add")]


def test_peer_location_without_a_declaration_is_dropped(tmp_path):
    out = tmp_path / "out"
    write_repo(out, "shared", tmp_path / "shared", SHARED_ENTITIES, {},
               units=[{"key": "iryo-shared", "env": {}}])
    write_repo(out, "web", tmp_path / "web", WEB_ENTITIES, {APP: {
        "calls": [rec("call", 5, 6, "web.app.main",
                      external={"dist": "iryo-shared", "evidence": "location", "module": None,
                                "qualname": None}),
                  rec("call", 6, 6, "web.app.main",
                      external={"dist": "stdlib", "evidence": "location", "module": "json",
                                "qualname": "dumps"})],
        "imports": [], "bases": []}})
    derived = crossref.derive_cross_repo(crossref.discover_repos(str(out), print), print)
    assert derived["drops"] == [{"reason": "node missing", "repo": "web",
                                 "source": "src/web/app.py:5:6", "target": "iryo-shared:?"}]
    assert derived["stats"]["not_cross_repo"] == 1


def test_run_crossref_dry_run_writes_report_but_no_rows(two_repos, monkeypatch, fake_spanner):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(two_repos))
    out = []
    derived = crossref.run_crossref(printer=out.append, write=False)
    assert fake_spanner.mutations == {}
    report = json.loads((two_repos / "crossref_report.json").read_text(encoding="utf-8"))
    assert report == {"stats": derived["stats"], "drops": derived["drops"]}
    assert report["stats"]["repos"] == ["shared", "web"]
    assert report["stats"]["call_edges"] == len(derived["CrossRepoCalls"]) == 2
    assert any("repo not ingested: 1 site(s)" in line for line in out)


def test_run_crossref_writes_rows_through_batch_insert(two_repos, monkeypatch, fake_spanner):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(two_repos))
    derived = crossref.run_crossref(printer=lambda *a: None, write=True)
    assert fake_spanner.mutations["CrossRepoCalls"] == derived["CrossRepoCalls"]
    assert fake_spanner.mutations["CrossRepoRef"] == derived["CrossRepoRef"]
    assert fake_spanner.columns["CrossRepoRef"] == write_columns("CrossRepoRef")


def test_run_crossref_with_one_repo_still_writes_the_report(tmp_path, monkeypatch, fake_spanner):
    out = tmp_path / "out"
    write_repo(out, "web", tmp_path / "web", WEB_ENTITIES, WEB_FILES)
    monkeypatch.setattr(config, "OUTPUT_DIR", str(out))
    lines = []
    derived = crossref.run_crossref(printer=lines.append, write=True)
    assert derived["CrossRepoCalls"] == derived["CrossRepoRef"] == [] and fake_spanner.mutations == {}
    report = json.loads((out / "crossref_report.json").read_text(encoding="utf-8"))
    assert {d["reason"] for d in report["drops"]} == {"repo not ingested"}
    assert any("only one ingested repo (web)" in line for line in lines)


def test_run_crossref_without_repos(tmp_path, monkeypatch, fake_spanner):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "out"))
    lines = []
    derived = crossref.run_crossref(printer=lines.append, write=True)
    assert derived == {"CrossRepoCalls": [], "CrossRepoRef": [], "drops": [], "stats": {}}
    assert not (tmp_path / "out" / "crossref_report.json").exists()
    assert lines[0].startswith("  [crossref] no ingested repos under ")


def test_report_keeps_surrogate_escaped_paths(tmp_path, monkeypatch, fake_spanner):
    bad = "src/web/\udc82.py"
    out = tmp_path / "out"
    write_repo(out, "shared", tmp_path / "shared", SHARED_ENTITIES, {})
    write_repo(out, "web", tmp_path / "web", {bad: WEB_ENTITIES[APP]}, {bad: {
        "calls": [rec("call", 13, 4, "web.app.main", tgt=target("Price.gone"))],
        "imports": [], "bases": []}})
    monkeypatch.setattr(config, "OUTPUT_DIR", str(out))
    crossref.run_crossref(printer=lambda *a: None, write=False)
    report = json.loads((out / "crossref_report.json").read_text(encoding="utf-8"))
    assert report["drops"] == [{"reason": "node missing", "repo": "web",
                                "source": bad + ":13:4",
                                "target": "shared:src/iryo_shared/money.py:Price.gone"}]


def test_format_drops():
    assert crossref.format_drops([]) == "  (nothing dropped)"
    drops = [{"reason": "no owner", "repo": "web", "source": f"src/web/app.py:{n}:4",
              "target": "pyyaml:yaml.safe_load"} for n in range(3)]
    text = crossref.format_drops(drops, limit=2)
    assert text.splitlines() == ["  no owner: 3 site(s)",
                                 "    web src/web/app.py:0:4 -> pyyaml:yaml.safe_load",
                                 "    web src/web/app.py:1:4 -> pyyaml:yaml.safe_load",
                                 "    ... and 1 more"]


def _write_tree(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_BUILD = '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n'


@pytest.mark.lsp
@pytest.mark.parametrize("declared", [True, False])
def test_peer_calls_become_cross_repo_edges_with_real_pyright(tmp_path, monkeypatch, declared):
    """Two tiny repos through Phases 1-1.6 with real pyright, then crossref. A peer is
    visible only to a unit that declares its distribution (spec §7.2 rule 2)."""
    shared, web, out = tmp_path / "src" / "shared", tmp_path / "src" / "web", tmp_path / "out"
    _write_tree(shared, {
        "pyproject.toml": '[project]\nname = "iryo-shared"\nversion = "0.1"\n' + _BUILD,
        "src/iryo_shared/__init__.py": "",
        "src/iryo_shared/money.py": ("class Price:\n    def __init__(self, yen):\n"
                                     "        self.yen = yen\n\n    def add(self, other):\n"
                                     "        return Price(self.yen + other.yen)\n")})
    deps = '["iryo-shared"]' if declared else "[]"
    _write_tree(web, {
        "pyproject.toml": f'[project]\nname = "web"\nversion = "0.1"\ndependencies = {deps}\n' + _BUILD,
        "src/web/__init__.py": "",
        "src/web/app.py": ("from iryo_shared.money import Price\n\n\ndef main():\n"
                           "    p = Price(1)\n    return p.add(Price(2))\n")})
    monkeypatch.setattr(config, "PY_LSP_PYTHON_VERSION", "3.12")
    peers = {"shared": crossref.build_peer("shared", str(shared)),
             "web": crossref.build_peer("web", str(web))}
    for name, root in (("shared", shared), ("web", web)):
        monkeypatch.setattr(config, "OUTPUT_DIR", str(out / "repos" / name))
        data = pipeline.PipelineData(target_dir=str(root), repo=name)
        data.peers = [p for n, p in peers.items() if n != name]
        pipeline.phase1_scan(data)
        pipeline.phase1b_treesitter_entities(data)
        pipeline.phase1c_lsp_resolution(data)
        pipeline._write_graph_meta(data)
    monkeypatch.setattr(config, "OUTPUT_DIR", str(out))
    derived = crossref.run_crossref(printer=print, write=False)
    calls = {(r["caller_method"], r["callee_method"])
             for r in (_named("CrossRepoCalls", x) for x in derived["CrossRepoCalls"])}
    refs = {(r["kind"], r["source_class"], r["target_class"])
            for r in (_named("CrossRepoRef", x) for x in derived["CrossRepoRef"])}
    add = (pipeline._make_id("method", "web", "src/web/app.py", "main"),
           pipeline._make_id("method", "shared", "src/iryo_shared/money.py", "Price.add"))
    new = ("new", pipeline._make_id("class", "web", "src/web/app.py", "<module>"),
           pipeline._make_id("class", "shared", "src/iryo_shared/money.py", "Price"))
    imp = ("import", pipeline._make_id("class", "web", "src/web/app.py", "<module>"),
           pipeline._make_id("class", "shared", "src/iryo_shared/money.py", "<module>"))
    if declared:
        assert add in calls and new in refs and imp in refs
    else:
        assert calls == set() and refs == set()
