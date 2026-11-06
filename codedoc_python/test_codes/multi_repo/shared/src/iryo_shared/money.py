from __future__ import annotations


class Price:
    def __init__(self, yen: int) -> None:
        self.yen = yen

    def add(self, other: Price) -> Price:
        return Price(self.yen + other.yen)

    def amount(self) -> int:
        return self.yen

    def format(self) -> str:
        return format(self.yen, ",") + "円"


def money_round(yen: int) -> int:
    return (yen + 5) // 10 * 10
