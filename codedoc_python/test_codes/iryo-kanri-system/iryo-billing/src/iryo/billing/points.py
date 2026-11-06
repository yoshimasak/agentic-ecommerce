from __future__ import annotations


class Points:
    def __init__(self, value: int) -> None:
        self.value = value

    def __add__(self, other: Points) -> Points:
        return Points(self.value + other.value)

    def __iadd__(self, other: Points) -> Points:
        self.value += other.value
        return self


class BonusPoints(Points):
    def __radd__(self, other: Points) -> BonusPoints:
        return BonusPoints(other.value + self.value * 2)


def combine(a: Points, b: Points) -> Points:
    return a + b


class Coupon:
    def __init__(self, value: int) -> None:
        self.value = value

    def __radd__(self, other: int) -> int:
        return other - self.value


class TotalsMixin:
    def apply(self, coupon: Coupon) -> int:
        return self + coupon


class LedgerHost:
    def __init__(self, value: int) -> None:
        self.value = value

    def __add__(self, other: Coupon) -> int:
        return self.value - other.value


class Ledger(TotalsMixin, LedgerHost):
    pass


class CoverageSet:
    def __init__(self, codes: list[str]) -> None:
        self.codes = set(codes)

    def __contains__(self, code: str) -> bool:
        return code in self.codes
