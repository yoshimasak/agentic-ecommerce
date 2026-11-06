from dataclasses import dataclass

from iryo.kernel.guard import require


@dataclass(frozen=True)
class InsuranceCard:
    insurer_number: str
    symbol: str
    number: str
    copay_percent: int = 30

    def label(self) -> str:
        return self.symbol + "・" + self.number

    def is_valid(self) -> bool:
        return len(self.insurer_number) in (6, 8) and self.copay_percent in (10, 20, 30)


def parse_card(text: str) -> InsuranceCard:
    require(text, "text")
    insurer, symbol, number = text.split("/")
    return InsuranceCard(insurer, symbol, number)


def copay_for_age(age: int) -> int:
    if age < 6:
        return 20
    if age >= 75:
        return 10
    if age >= 70:
        return 20
    return 30
