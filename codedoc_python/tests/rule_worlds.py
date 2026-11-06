"""Shared repo and call helper for the py_rules tests of sub-plan 07."""
from __future__ import annotations

from rules_support import World, binding, file_rec, klass, member, method, module_class, run, site

from graph_generator.py_rules import apply_rules

MODELS = "app/models.py"


def models_world(tmp_path, *, rebound=False):
    """Registry (own __init__), Plain (none), @dataclass Data(Registry), Sub(Registry) with
    its own __init__, the alias R = Registry (line 12), and use() (lines 14-21), whose
    call site `R()` (17, 4) is listed as real entities list it."""
    r_bindings = [binding("assign", 12)] + ([binding("assign", 13)] if rebound else [])
    sb = {} if rebound else {"R": {"rhs_kind": "name", "rhs_text": "Registry", "line": 12,
                                   "col": 0, "rhs_pos": [12, 4], "dict_items": None,
                                   "module": None}}
    rec = file_rec("app.models", classes=[
        module_class([member("use", line=14, end_line=21,
                             sites=[site(name="R", line=17, col=4)])], single_bindings=sb),
        klass("Registry", line=1, end_line=3, members=[method("Registry.__init__", line=2)]),
        klass("Plain", line=4, end_line=5),
        klass("Data", line=7, end_line=8, kind="dataclass", decorators=["dataclass"],
              bases=["Registry"]),
        klass("Sub", line=9, end_line=11, bases=["Registry"],
              members=[method("Sub.__init__", line=10)])],
        bindings={"Registry": [binding("class", 1)], "Plain": [binding("class", 4)],
                  "Data": [binding("class", 7)], "Sub": [binding("class", 9)], "R": r_bindings,
                  "use": [binding("def", 14)]})
    return World(tmp_path, {MODELS: rec}, bases={
        (MODELS, "Data"): [(MODELS, "Registry")], (MODELS, "Sub"): [(MODELS, "Registry")]})


MIX = "app/mix.py"


def mixin_world(tmp_path, *, dynamic):
    """Host.__add__ (1-2); Mixin.f does `self + v` on line 5; Combined (7) has the bases
    `make_mixin(), Host` when dynamic, else `Mixin, Host`; Vec.__radd__ (9-10); Solo.make
    calls cls() on line 15; Repo(ABC).save is abstract (17-19) and SqlRepo implements it
    (21-22); g(y: Repo) calls y.save() on line 29. A base written as a call makes the
    subclass index incomplete for every class."""
    rec = file_rec("app.mix", classes=[
        module_class([member("make_mixin", line=26),
                      member("g", line=28, params=("y",), end_line=29)]),
        klass("Host", line=1, end_line=2, members=[
            method("Host.__add__", line=2, params=("self", "other"), end_line=2)]),
        klass("Mixin", line=4, end_line=5, members=[
            method("Mixin.f", line=5, params=("self", "v"), end_line=5)]),
        klass("Combined", line=7, end_line=7,
              bases=["make_mixin()", "Host"] if dynamic else ["Mixin", "Host"]),
        klass("Vec", line=9, end_line=10, members=[
            method("Vec.__radd__", line=10, params=("self", "other"), end_line=10)]),
        klass("Solo", line=12, end_line=15, members=[
            method("Solo.__init__", line=13, end_line=13),
            method("Solo.make", line=15, kind="classmethod", params=("cls",), end_line=15)]),
        klass("Repo", line=17, end_line=19, kind="abc", bases=["ABC"], members=[
            method("Repo.save", line=19, is_abstract=True, decorators=("abstractmethod",),
                   end_line=19)]),
        klass("SqlRepo", line=21, end_line=22, bases=["Repo"],
              members=[method("SqlRepo.save", line=22, end_line=22)])],
        bindings={n: [binding("class", line)] for n, line in [
            ("Host", 1), ("Mixin", 4), ("Combined", 7), ("Vec", 9), ("Solo", 12), ("Repo", 17),
            ("SqlRepo", 21)]} | {"make_mixin": [binding("def", 26)], "g": [binding("def", 28)]})
    return World(tmp_path, {MIX: rec}, bases={
        (MIX, "Combined"): ["ext:", (MIX, "Host")] if dynamic else [(MIX, "Mixin"), (MIX, "Host")],
        (MIX, "Repo"): ["ext:abc.ABC"], (MIX, "SqlRepo"): [(MIX, "Repo")]})


def call(w, session, relpath, caller, s, *locs, **fields):
    """apply_rules for site `s` in member `caller`, with pyright's answer at `locs`;
    `fields` go to the RuleContext."""
    answers, hits = w.answers(*locs)
    return run(apply_rules(w.rule_ctx(session, relpath, caller, **fields), s, answers, hits))
