from dataclasses import dataclass, field

from iryo.billing.fee import add_tax
from iryo.billing.pointmath import PointMath
from iryo.domain.insurance import InsuranceCard


@dataclass
class LineItem:
    code: str
    label: str
    points: int

    def yen(self) -> int:
        return PointMath.to_yen(self.points)


@dataclass
class Invoice:
    patient_id: str
    items: list[LineItem] = field(default_factory=list)

    def add(self, code: str, label: str, points: int) -> None:
        self.items.append(LineItem(code, label, points))

    def total_points(self) -> int:
        return sum(item.points for item in self.items)

    def total_yen(self) -> int:
        return sum(item.yen() for item in self.items)

    def copay(self, card: InsuranceCard) -> int:
        share = self.total_yen() * card.copay_percent // 100
        return PointMath.round_to_10(share)

    def with_tax(self, amount: int) -> int:
        return add_tax(amount, rate=10)

    def lines(self) -> list[str]:
        return [item.code + " " + item.label + " " + str(item.points) + "点" for item in self.items]
