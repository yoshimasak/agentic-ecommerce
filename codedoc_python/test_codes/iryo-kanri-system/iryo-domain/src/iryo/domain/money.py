from __future__ import annotations

from dataclasses import dataclass


@dataclass(eq=False)
class Money:
    amount: int

    def __add__(self, other: Money) -> Money:
        return Money(self.amount + other.amount)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Money) and other.amount == self.amount

    def __lt__(self, other: Money) -> bool:
        return self.amount < other.amount

    def yen(self) -> str:
        return str(self.amount) + "円"
