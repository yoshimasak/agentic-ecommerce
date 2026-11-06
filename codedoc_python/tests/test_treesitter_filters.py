"""scan_definitions (the first pass behind SiteFilters) and qualname_at."""

import dataclasses

import pytest

from graph_generator.treesitter_parser import SiteFilters, qualname_at, scan_definitions

MONEY = '''class Money:
    def __add__(self, other):
        return Money()

    def __radd__(self, other):
        return self

    __eq__ = object.__eq__

    @property
    def amount(self):
        return 1

    @amount.setter
    def amount(self, value):
        pass

    def __init__(self):
        def __inner__():
            pass


def __getattr__(name):
    return name


class Registry:
    @staticmethod
    def __class_getitem__(item):
        return item
'''


def test_scan_definitions_returns_class_dunder_methods_and_property_names():
    dunders, properties = scan_definitions(MONEY)
    assert dunders == frozenset({"__add__", "__radd__", "__init__", "__class_getitem__"})
    assert properties == frozenset({"amount"})


def test_a_setter_on_an_inherited_property_counts_as_a_property():
    src = "class Child(Base):\n    @Base.total.setter\n    def total(self, value):\n        pass\n"
    assert scan_definitions(src) == (frozenset(), frozenset({"total"}))
    assert qualname_at(src, 3, 8) == ("Child.total{set}", "method")


def test_scan_definitions_of_plain_module_is_empty():
    assert scan_definitions("def helper():\n    return 1\n") == (frozenset(), frozenset())


def test_site_filters_is_frozen_and_hashable():
    filters = SiteFilters(frozenset({"__add__"}), frozenset({"amount"}))
    assert filters == SiteFilters(frozenset({"__add__"}), frozenset({"amount"}))
    assert hash(filters) == hash(SiteFilters(frozenset({"__add__"}), frozenset({"amount"})))
    with pytest.raises(dataclasses.FrozenInstanceError):
        filters.dunders = frozenset()


FEE = '''class FeeCalculator:
    def calculate(self, a):
        def helper():
            return a
        return helper()

    @property
    def total(self):
        return 1


def 計算(値):
    return 値
'''


@pytest.mark.parametrize("line, col, expected", [
    (1, 6, ("FeeCalculator", "class")),
    (1, 18, ("FeeCalculator", "class")),
    (1, 19, None),
    (2, 8, ("FeeCalculator.calculate", "method")),
    (3, 12, ("FeeCalculator.calculate.<locals>.helper", "method")),
    (8, 8, ("FeeCalculator.total{get}", "method")),
    (12, 4, ("計算", "method")),
    (12, 5, ("計算", "method")),
    (1, 0, None),
    (5, 15, None),
])
def test_qualname_at(line, col, expected):
    assert qualname_at(FEE, line, col) == expected


def test_qualname_at_counts_lines_like_cpython():
    assert qualname_at("class A:\r    def m(self):\r        pass\r", 2, 8) == ("A.m", "method")
