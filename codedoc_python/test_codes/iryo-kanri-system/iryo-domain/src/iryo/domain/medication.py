from dataclasses import dataclass


@dataclass
class Drug:
    code: str
    name: str
    unit_price: int

    def price_for(self, quantity: int) -> int:
        return self.unit_price * quantity


@dataclass
class Dosage:
    drug: Drug
    per_day: int
    days: int

    def total_quantity(self) -> int:
        return self.per_day * self.days

    def total_price(self) -> int:
        return self.drug.price_for(self.total_quantity())

    def instruction(self) -> str:
        return self.drug.name + " 1日" + str(self.per_day) + "回 " + str(self.days) + "日分"


def sample_drugs() -> list[Drug]:
    return [Drug("620001", "アモキシシリン", 12), Drug("620002", "ロキソプロフェン", 10)]
