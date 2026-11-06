"""evaluate.score_case: one verdict per case against hand-written records (no pyright)."""

import pytest

from graph_generator.evaluate import fixture_records, records_at, score_case

USE = "src/pkg/use.py"


def T(qualname, module="pkg.mod", unit="app", relpath="src/pkg/mod.py", kind="method", repo=None):
    return {"unit": unit, "module": module, "qualname": qualname, "relpath": relpath,
            "line": 1, "kind": kind, "repo": repo}


def W(fq, dist="app", kind="method", file="src/pkg/mod.py"):
    return {"fq": fq, "distribution": dist, "kind": kind, "file": file}


def R(status, target=None, *, static=None, external=None, candidates=(), kind="call", col=4,
      reason=None):
    return {"site": {"caller": "pkg.use.main", "kind": kind, "name": "x", "line": 5, "col": col},
            "status": status, "via": "lsp", "target": target, "static_target": static,
            "external": external, "candidates": list(candidates), "syntactic_target": None,
            "reason": reason}


def E(dist, evidence="location"):
    return {"dist": dist, "evidence": evidence, "module": None, "qualname": None}


def expect(status, targets=(), **extra):
    return {"status": status, "targets": list(targets), "candidates": [], "static_target": None,
            "syntactic_target": None, "runtime_targets": [], **extra}


def case(exp, kind="call", file=USE, col=4):
    return {"id": "C-001", "category": "C", "file": file, "line": 5, "col": col,
            "site_kind": kind, "expect": exp}


def records(recs, *, repo="app", rel=USE, dirs=None, dropped=frozenset()):
    return fixture_records({repo: {"files": {rel: {"sha256": "x", "calls": recs, "imports": [],
                                                   "bases": []}}}},
                           dirs or {repo: "."}, dropped)


F, G, H = W("pkg.mod.f"), W("pkg.mod.g"), W("pkg.mod.h")
ABS = W("pkg.base.Repo.save", file="src/pkg/base.py")
IMPL = W("pkg.sql.SqlRepo.save", file="src/pkg/sql.py")
T_ABS = T("Repo.save", module="pkg.base", relpath="src/pkg/base.py")
T_IMPL = T("SqlRepo.save", module="pkg.sql", relpath="src/pkg/sql.py")
ENTER = W("pkg.mod.Session.__enter__")
EXIT = W("pkg.mod.Session.__exit__")

CASES = [
    ("resolved correct", expect("resolved", [F]), [R("resolved", T("f"))], "correct"),
    ("other in-repo target", expect("resolved", [F]), [R("resolved", T("g"))], "wrong"),
    ("other distribution", expect("resolved", [F]), [R("resolved", T("f", unit="other"))], "wrong"),
    ("same fq in another file", expect("resolved", [F]),
     [R("resolved", T("f", relpath="vendor/pkg/mod.py"))], "wrong"),
    ("runtime alternate", expect("resolved", [F], runtime_targets=[G]), [R("resolved", T("g"))],
     "alternate"),
    ("syntactic hop alternate", expect("resolved", [F], syntactic_target="pkg.deco.wrapper"),
     [R("resolved", T("wrapper", module="pkg.deco", relpath="src/pkg/deco.py"))], "alternate"),
    ("syntactic hop naming two nodes is no alternate",
     expect("resolved", [F], syntactic_target="pkg.deco.twin"),
     [R("resolved", T("twin", module="pkg.deco", relpath="src/pkg/deco.py"))], "wrong"),
    ("U1 upgrade correct", expect("resolved", [IMPL], static_target=ABS),
     [R("resolved", T_IMPL, static=T_ABS)], "correct"),
    ("U1 not fired is the static alternate", expect("resolved", [IMPL], static_target=ABS),
     [R("resolved", T_ABS)], "alternate"),
    ("U1 two impls: resolved with candidates", expect("resolved", [ABS], candidates=[IMPL, F]),
     [R("resolved", T_ABS, candidates=[T_IMPL], reason="override")], "correct"),
    ("U1 with a wrong static target", expect("resolved", [IMPL], static_target=ABS),
     [R("resolved", T_IMPL, static=T("Other.save", module="pkg.base", relpath="src/pkg/base.py"))],
     "wrong"),
    ("static target where none is expected", expect("resolved", [IMPL]),
     [R("resolved", T_IMPL, static=T_ABS)], "wrong"),
    ("constructor class target where __init__ is expected writes no edge",
     expect("resolved", [W("pkg.mod.Cart.__init__")]), [R("resolved", T("Cart", kind="class"))],
     "unanswered"),
    ("constructor class target expected and returned",
     expect("resolved", [W("pkg.mod.Cart", kind="class")]), [R("resolved", T("Cart", kind="class"))],
     "correct"),
    ("external correct, dist normalized", expect("external", external={"dist": "PyYAML"}),
     [R("external", external=E("pyyaml", "stub"))], "correct"),
    ("external other distribution", expect("external", external={"dist": "pyyaml"}),
     [R("external", external=E("requests", "installed"))], "wrong"),
    ("external with null dist is unanswered", expect("external", external={"dist": "pyyaml"}),
     [R("external", external=E(None, "unattributed"))], "unanswered"),
    ("external where in-repo expected", expect("resolved", [F]),
     [R("external", external=E("stdlib"))], "wrong"),
    ("external null where in-repo expected", expect("resolved", [F]),
     [R("external", external=E(None, "unattributed"))], "unanswered"),
    ("builtin correct", expect("builtin"), [R("builtin", external=E("stdlib"))], "correct"),
    ("builtin meets an expected external stdlib", expect("external", external={"dist": "stdlib"}),
     [R("builtin", external=E(None))], "correct"),
    ("external stdlib meets an expected builtin", expect("builtin"),
     [R("external", external=E("stdlib"))], "correct"),
    ("builtin where another distribution is expected", expect("external", external={"dist": "pyyaml"}),
     [R("builtin", external=E(None))], "wrong"),
    ("builtin where in-repo expected", expect("resolved", [F]), [R("builtin")], "wrong"),
    ("in-repo edge where builtin expected", expect("builtin"), [R("resolved", T("f"))], "wrong"),
    ("ambiguous subset", expect("ambiguous", candidates=[F, G]),
     [R("ambiguous", candidates=[T("f")], reason="union")], "correct"),
    ("ambiguous without candidates", expect("ambiguous", candidates=[F, G]),
     [R("ambiguous", reason="mixed")], "correct"),
    ("ambiguous extra candidate", expect("ambiguous", candidates=[F, G]),
     [R("ambiguous", candidates=[T("f"), T("h")], reason="union")], "unanswered"),
    ("edge where ambiguous expected", expect("ambiguous", candidates=[F, G]),
     [R("resolved", T("f"))], "wrong"),
    ("external where only in-repo candidates are expected", expect("ambiguous", candidates=[F, G]),
     [R("external", external=E("requests", "installed"))], "wrong"),
    ("dynamic correct", expect("dynamic"), [R("dynamic")], "correct"),
    ("dynamic expected, unresolved returned", expect("dynamic"),
     [R("unresolved", reason="no-answer")], "unanswered"),
    ("unresolved met by unresolved", expect("unresolved"), [R("unresolved", reason="no-answer")],
     "correct"),
    ("unresolved met by dynamic", expect("unresolved"), [R("dynamic")], "correct"),
    ("unresolved met by external", expect("unresolved"), [R("external", external=E("stdlib"))],
     "correct"),
    ("external with null dist is never correct", expect("unresolved"),
     [R("external", external=E(None, "unattributed"))], "unanswered"),
    ("edge where unresolved expected", expect("unresolved"), [R("resolved", T("f"))], "wrong"),
    ("runtime targets are no alternate for ambiguous", expect("ambiguous", candidates=[F, G],
                                                             runtime_targets=[F]),
     [R("resolved", T("f"))], "wrong"),
    ("runtime targets are no alternate for dynamic", expect("dynamic", runtime_targets=[F]),
     [R("resolved", T("f"))], "wrong"),
    ("resolved record without a target makes no edge", expect("resolved", [F]),
     [R("resolved", None, candidates=[T("f"), T("g")])], "unanswered"),
    ("no record at the site", expect("resolved", [F]), [], "unanswered"),
    ("site kind must match", expect("resolved", [F]), [R("resolved", T("f"), kind="decorator")],
     "unanswered"),
    ("column must match", expect("resolved", [F]), [R("resolved", T("f"), col=9)], "unanswered"),
    ("with site: both records", expect("resolved", [ENTER, EXIT]),
     [R("resolved", T("Session.__enter__")), R("resolved", T("Session.__exit__"))], "correct"),
    ("with site: one record missing", expect("resolved", [ENTER, EXIT]),
     [R("resolved", T("Session.__enter__")), R("unresolved", reason="no-answer")], "unanswered"),
]


COUNTS = {"pkg.deco.wrapper": 1, "pkg.deco.twin": 2}


@pytest.mark.parametrize("name,exp,recs,verdict", CASES, ids=[c[0] for c in CASES])
def test_score_case(name, exp, recs, verdict):
    kind = "with" if name.startswith("with site") else "call"
    for r in recs:
        if r["site"]["kind"] == "call":
            r["site"]["kind"] = kind
    assert score_case(case(exp, kind=kind), records(recs), node_counts=COUNTS) == verdict


def test_syntactic_hop_needs_node_counts():
    exp = expect("resolved", [F], syntactic_target="pkg.deco.wrapper")
    recs = records([R("resolved", T("wrapper", module="pkg.deco", relpath="src/pkg/deco.py"))])
    assert score_case(case(exp), recs) == "wrong"


DIRS = {"web": "web", "shared": "shared"}
PRICE = W("iryo_shared.money.Price.add", dist="iryo-shared",
          file="shared/src/iryo_shared/money.py")


def _peer(qualname="Price.add"):
    return T(qualname, module="iryo_shared.money", unit="iryo-shared",
             relpath="src/iryo_shared/money.py", repo="shared")


PEER_CASES = [
    ("peer target correct", expect("external", [PRICE], external={"dist": "iryo-shared"}),
     [R("external", _peer(), external=E("iryo-shared"))], "correct"),
    ("peer target, other member", expect("external", [PRICE], external={"dist": "iryo-shared"}),
     [R("external", _peer("Price.sub"), external=E("iryo-shared"))], "wrong"),
    ("peer edge where unresolved expected", expect("unresolved"),
     [R("external", _peer(), external=E("iryo-shared"))], "wrong"),
    ("peer target matches a dist-only expectation", expect("external", external={"dist": "iryo-shared"}),
     [R("external", _peer(), external=E("iryo-shared"))], "correct"),
    ("peer record without external dist uses the target unit",
     expect("external", [PRICE], external={"dist": "iryo-shared"}), [R("external", _peer())], "correct"),
    ("peer edge where an in-repo target is expected",
     expect("resolved", [W("web.cart.add", dist="web", file="web/src/web/cart.py")]),
     [R("external", _peer(), external=E("iryo-shared"))], "wrong"),
    ("external where a peer candidate is expected too",
     expect("ambiguous", candidates=[W("web.text.banner", dist="web", file="web/src/web/text.py"),
                                     PRICE]),
     [R("external", external=E("requests", "installed"))], "unanswered"),
]


@pytest.mark.parametrize("name,exp,recs,verdict", PEER_CASES, ids=[c[0] for c in PEER_CASES])
def test_score_case_peer_targets(name, exp, recs, verdict):
    recs_by_file = records(recs, repo="web", rel="src/web/app.py", dirs=DIRS)
    assert score_case(case(exp, file="web/src/web/app.py"), recs_by_file) == verdict


def test_fixture_records_maps_repo_dirs_and_peer_files():
    recs = records([R("external", _peer(), external=E("iryo-shared"))], repo="web",
                   rel="src/web/app.py", dirs=DIRS)
    assert list(recs) == ["web/src/web/app.py"]
    target = recs["web/src/web/app.py"]["calls"][0]["target"]
    assert target["file"] == "shared/src/iryo_shared/money.py"
    single = records([R("resolved", T("f"))])
    assert single[USE]["calls"][0]["target"]["file"] == "src/pkg/mod.py"


def test_records_at_returns_every_record_at_the_key():
    recs = records([R("resolved", T("Session.__enter__"), kind="with"),
                    R("resolved", T("Session.__exit__"), kind="with"),
                    R("resolved", T("f"), col=9)])
    got = records_at(case(expect("resolved"), kind="with"), recs)
    assert [r["target"]["qualname"] for r in got] == ["Session.__enter__", "Session.__exit__"]


def test_a_peer_site_crossref_dropped_makes_no_edge():
    recs = [R("external", _peer("Price.gone"), external=E("iryo-shared"))]
    dropped = records(recs, repo="web", rel="src/web/app.py", dirs=DIRS,
                      dropped=frozenset({("web", "src/web/app.py:5:4")}))
    kept = records(recs, repo="web", rel="src/web/app.py", dirs=DIRS)
    unresolved = case(expect("unresolved"), file="web/src/web/app.py")
    assert score_case(unresolved, dropped) == "correct"
    assert score_case(unresolved, kept) == "wrong"
