import functools
from typing import overload

from iryo.kernel.tracing import as_audit_step, registered, retry, traced


class FeeCalculator:
    @overload
    def calculate(self, a: int, b: int) -> int: ...

    @overload
    def calculate(self, a: float, b: float) -> float: ...

    def calculate(self, a: float, b: float) -> float:
        return a + b

    def __call__(self, a: int, b: int) -> int:
        return int(self.calculate(a, b))

    @traced
    def scaled(self, value: int) -> int:
        return value * 2

    @functools.lru_cache(maxsize=None)
    def cached(self, value: int) -> int:
        return value + 1

    @registered
    def base_points(self) -> int:
        return 288

    def total(self, points: list[int]) -> int:
        return sum(points)


def add_tax(amount: int, rate: int = 10) -> int:
    return amount + amount * rate // 100


@as_audit_step
def round_total(amount: int) -> int:
    return amount // 10 * 10


@retry(times=2)
def submit_claim(claim_id: str) -> str:
    return "送信 " + claim_id


@functools.singledispatch
def render_amount(value: object) -> str:
    return "金額 " + str(value)
