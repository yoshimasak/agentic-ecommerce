"""A two-unit sample repo with hand-written entities.json records (master C2)
and helpers that build resolutions.json records (master C4) from py_model."""

from graph_generator.pipeline import PipelineData, phase1_scan
from graph_generator.py_model import Discovery, SiteRecord, Target, Unit, fq
from tests.conftest import write_tree

INIT = "libs/billing/src/iryo/billing/__init__.py"
BASE = "libs/billing/src/iryo/billing/base.py"
FEE = "libs/billing/src/iryo/billing/fee.py"
AUDIT = "libs/billing/src/iryo/billing/audit.py"
CLI = "apps/desk/src/desk/cli.py"

SOURCES = {
    INIT: "",
    BASE: ("from abc import ABC, abstractmethod\n\n\n"
           "class BaseCalculator(ABC):\n"
           "    @abstractmethod\n"
           "    def calculate(self, a): ...\n\n"
           "    def log(self, msg):\n"
           "        print(msg)\n"),
    FEE: ("from typing import TYPE_CHECKING\n"
          "from iryo.billing.base import BaseCalculator\n"
          "if TYPE_CHECKING:\n"
          "    from iryo.billing.audit import Auditor\n\n\n"
          "class FeeCalculator(BaseCalculator):\n"
          "    def calculate(self, a: int) -> int:\n"
          "        return round(a * 1.1)\n\n"
          "    def total(self, a):\n"
          "        return self.calculate(a) + helper(a)\n\n"
          "    @property\n"
          "    def rate(self) -> float:\n"
          "        return 1.1\n\n\n"
          "def helper(a):\n"
          "    return (lambda x: x + 1)(a)\n"),
    AUDIT: "class Auditor:\n    def log(self, msg):\n        return msg\n",
    CLI: ("from iryo.billing.fee import FeeCalculator\n\n\n"
          "def main():\n"
          "    calc = FeeCalculator()\n"
          "    print(calc.total(3))\n"
          "    calc.log(\"done\")\n"),
}


def _member(name, qualname, kind, line, end, *, params=(), returns=None, decorators=()):
    return {"name": name, "qualname": qualname, "member_kind": kind,
            "decorators": [{"text": d, "line": line - 1, "col": 4} for d in decorators],
            "is_async": False, "is_abstract": "abstractmethod" in decorators, "overloads": 0,
            "params": [{"name": n, "annotation": a, "has_default": d} for n, a, d in params],
            "returns": returns, "name_ranges": [[line, 8, line, 8 + len(name)]],
            "definitions": 1, "start_line": line, "end_line": end, "sites": [],
            "local_names": [], "single_bindings": {}}


def _module_class(end, *members):
    return {"name": "<module>", "qualname": "<module>", "kind": "module",
            "class_decorators": [], "bases": [], "metaclass": None,
            "defines": [m["name"] for m in members], "start_line": 1, "end_line": end,
            "members": [_member("<module>", "<module>", "module_body", 1, end), *members]}


def _class(name, kind, line, end, members, bases=(), decorators=(), metaclass=None):
    return {"name": name, "qualname": name, "kind": kind,
            "class_decorators": [{"text": d, "line": line - 1, "col": 0} for d in decorators],
            "bases": [{"text": text, "line": line, "col": col} for text, col in bases],
            "metaclass": metaclass, "defines": [m["name"] for m in members],
            "start_line": line, "end_line": end, "members": members}


def _import(module, line, col=0, context="top", type_checking=False):
    return {"module": module, "level": 0, "names": [], "line": line, "col": col,
            "context": context,
            "condition": "TYPE_CHECKING" if context == "type_checking" else None,
            "block_id": None, "type_checking": type_checking or context == "type_checking"}


def _record(module, unit, classes, imports=()):
    return {"sha256": "", "module": module, "unit": unit, "origin": "package",
            "syntax_errors": [], "classes": classes, "imports": list(imports),
            "bindings": {}, "exports": [], "attribute_names": [], "annotation_calls": 0}


def sample_entities() -> dict[str, dict]:
    """Fresh C2 FileRecords for SOURCES (sha256 is filled by sample_data)."""
    self_param = ("self", None, False)
    return {
        INIT: _record("iryo.billing", "iryo-billing", [_module_class(1)]),
        BASE: _record("iryo.billing.base", "iryo-billing", [
            _module_class(9),
            _class("BaseCalculator", "abc", 4, 9, [
                _member("calculate", "BaseCalculator.calculate", "method", 6, 6,
                        params=(self_param, ("a", None, False)), decorators=("abstractmethod",)),
                _member("log", "BaseCalculator.log", "method", 8, 9,
                        params=(self_param, ("msg", None, False))),
            ], bases=[("ABC", 21)]),
        ], imports=[_import("abc", 1)]),
        FEE: _record("iryo.billing.fee", "iryo-billing", [
            _module_class(
                20,
                _member("helper", "helper", "function", 19, 20, params=(("a", None, False),)),
                _member("<lambda@20>", "helper.<locals>.<lambda@20>", "lambda", 20, 20,
                        params=(("x", None, False),))),
            _class("FeeCalculator", "class", 7, 16, [
                _member("calculate", "FeeCalculator.calculate", "method", 8, 9,
                        params=(self_param, ("a", "int", False)), returns="int"),
                _member("total", "FeeCalculator.total", "method", 11, 12,
                        params=(self_param, ("a", None, False))),
                _member("rate", "FeeCalculator.rate{get}", "property_get", 15, 16,
                        params=(self_param,), returns="float", decorators=("property",)),
            ], bases=[("BaseCalculator", 20)]),
        ], imports=[_import("typing", 1), _import("iryo.billing.base", 2),
                    _import("iryo.billing.audit", 4, col=4, context="type_checking")]),
        AUDIT: _record("iryo.billing.audit", "iryo-billing", [
            _module_class(3),
            _class("Auditor", "class", 1, 3, [
                _member("log", "Auditor.log", "method", 2, 3,
                        params=(self_param, ("msg", None, False)))]),
        ]),
        CLI: _record("desk.cli", "desk", [
            _module_class(7, _member("main", "main", "function", 4, 7)),
        ], imports=[_import("iryo.billing.fee", 1)]),
    }


def sample_discovery(root: str) -> Discovery:
    billing = Unit(key="iryo-billing", display_name="iryo_billing", root="libs/billing",
                   managers=("pdm",), import_roots=("libs/billing/src",))
    desk = Unit(key="desk", display_name="desk", root="apps/desk", managers=("uv",),
                import_roots=("apps/desk/src",), in_repo_deps=("iryo-billing",),
                entry_points=(("iryo-desk", "desk.cli:main"), ("desk-gui", "desk.cli:main [gui]")))
    unit_of = {rel: ("desk" if rel == CLI else "iryo-billing") for rel in SOURCES}
    return Discovery(repo="iryo", repo_root=root, units=[billing, desk], unit_of_file=unit_of,
                     envs={}, python_version="3.12", python_version_known=True, platform="Linux")


def sample_data(tmp_path, repo: str = "iryo") -> PipelineData:
    """Scanned sample repo with entities, discovery and one topic (needs out_dir)."""
    root = write_tree(tmp_path / "iryo", SOURCES)
    data = PipelineData(target_dir=root, repo=repo)
    phase1_scan(data)
    data.extracted_entities = sample_entities()
    for rel, ent in data.extracted_entities.items():
        ent["sha256"] = data.file_hashes[rel]
    data.discovery = sample_discovery(data.target_dir)
    data.topics = [{"name": "会計", "linked_files": ["fee.py", "__init__.py"]}]
    return data


def target(rel: str, qualname: str, kind: str = "method", line: int = 1,
           repo: str | None = None, module: str | None = None) -> Target:
    module = module or sample_entities().get(rel, {}).get("module", "")
    unit = "desk" if rel == CLI else "iryo-billing"
    return Target(unit=unit, module=module, qualname=qualname, relpath=rel, line=line,
                  kind=kind, repo=repo)


def record(rel: str, caller: str, name: str, line: int, col: int, status: str, *,
           kind: str = "call", via: str = "lsp", target: Target | None = None,
           static_target: Target | None = None, candidates=(), reason: str | None = None):
    """One resolutions.json record; `caller` is the member qualname (written as
    module.qualname, like the resolver writes site.caller)."""
    module = sample_entities()[rel]["module"]
    return SiteRecord(site={"caller": fq(module, caller), "kind": kind, "name": name,
                            "line": line, "col": col},
                      status=status, via=via, target=target, static_target=static_target,
                      candidates=list(candidates), reason=reason).to_json()


def resolutions(files: dict[str, dict]) -> dict:
    """A resolutions.json artifact: {relpath: {"calls"/"imports"/"bases": [...]}}."""
    return {"version": 1, "repo": "iryo", "units": {}, "stats": {},
            "engine": {"name": "pyright", "version": "1.1.414", "mode": "no-env"},
            "files": {rel: {"sha256": "", "calls": [], "imports": [], "bases": [], **parts}
                      for rel, parts in files.items()}}
