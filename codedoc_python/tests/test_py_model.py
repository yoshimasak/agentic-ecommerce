"""py_model: the shared contract types (master C1)."""

import dataclasses

import pytest

from graph_generator import py_model as pm


@pytest.mark.parametrize("raw,expected", [
    ("Foo_Bar.baz", "foo-bar-baz"),
    ("iryo--billing", "iryo-billing"),
    ("A-_.B", "a-b"),
    ("python-dateutil", "python-dateutil"),
    ("PyYAML", "pyyaml"),
])
def test_normalize_dist(raw, expected):
    assert pm.normalize_dist(raw) == expected


@pytest.mark.parametrize("module,qualname,expected", [
    ("iryo.billing.fee", "FeeCalculator.calculate", "iryo.billing.fee.FeeCalculator.calculate"),
    ("iryo.billing.fee", "", "iryo.billing.fee"),
    ("app", "<module>", "app.<module>"),
])
def test_fq(module, qualname, expected):
    assert pm.fq(module, qualname) == expected


def test_via_rule_known_and_unknown():
    assert pm.via_rule("init") == "convention:init"
    assert [pm.via_rule(r) for r in pm.RULES][-1] == "convention:import_literal"
    with pytest.raises(ValueError):
        pm.via_rule("magic")


def test_vocabularies_match_spec():
    assert pm.STATUSES == ("resolved", "external", "builtin", "ambiguous", "dynamic", "unresolved")
    assert "attribute_set" in pm.SITE_KINDS and len(pm.SITE_KINDS) == 9
    assert "name-heuristic" in pm.POSSIBLY_REASONS and len(pm.POSSIBLY_REASONS) == 11
    assert pm.UNRESOLVED_REASONS == (
        "timeout", "unscanned", "unknown-location", "no-declaration", "syntax-error",
        "stub-only", "shadowed", "no-answer", "stale", "no-rule")
    assert pm.FIXED_VIA == ("lsp", "iface-impl", "import-table", "none")
    assert (pm.ENTITIES_VERSION, pm.RESOLUTIONS_VERSION, pm.UNITS_VERSION, pm.ID_SCHEME) == (1, 1, 1, 1)


def _target(qualname, line=12, repo=None):
    return pm.Target(unit="iryo-billing", module="iryo.billing.fee", qualname=qualname,
                     relpath="libs/billing/src/iryo/billing/fee.py", line=line, repo=repo)


def test_site_record_json_round_trip():
    rec = pm.SiteRecord(
        site={"caller": "iryo.billing.fee.FeeCalculator.total", "kind": "call",
              "name": "calculate", "line": 41, "col": 15},
        status="resolved", via="iface-impl",
        target=_target("SqlRepo.save"), static_target=_target("Repo.save", line=3),
        external=pm.External(dist="stdlib", evidence="location", module="os", qualname="getcwd"),
        candidates=[_target("A.m"), _target("B.m", repo="shared")],
        syntactic_target="iryo.kernel.deco.logged", reason="override")
    data = rec.to_json()
    assert data["target"]["qualname"] == "SqlRepo.save"
    assert data["candidates"][1]["repo"] == "shared"
    assert pm.SiteRecord.from_json(data) == rec


def test_site_record_from_minimal_json():
    rec = pm.SiteRecord.from_json({"site": {"caller": "m.<module>", "kind": "call", "name": "f",
                                            "line": 1, "col": 0},
                                   "status": "unresolved", "via": "none"})
    assert rec.target is None and rec.candidates == [] and rec.reason is None


def test_discovery_unit_lookup():
    u = pm.Unit(key="iryo-billing", display_name="iryo_billing", root="libs/billing",
                managers=("pdm",), import_roots=("libs/billing/src",))
    disc = pm.Discovery(repo="iryo", repo_root="/abs/iryo", units=[u], unit_of_file={},
                        envs={}, python_version="3.12", python_version_known=False,
                        platform="Linux")
    assert disc.unit("iryo-billing") is u
    assert disc.warnings == []
    with pytest.raises(KeyError):
        disc.unit("missing")


def test_frozen_types_are_immutable():
    u = pm.Unit(key="k", display_name="k", root="", managers=("none",), import_roots=("",))
    with pytest.raises(dataclasses.FrozenInstanceError):
        u.key = "other"  # type: ignore[misc]
    assert hash(pm.Peer(name="shared", root="/abs/shared", units=(u,)))
