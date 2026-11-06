from iryo.domain.medication import Drug


class Stock:
    def __init__(self) -> None:
        self.quantities: dict[str, int] = {}
        self.drugs: dict[str, Drug] = {}

    def receive(self, drug: Drug, quantity: int) -> int:
        self.drugs[drug.code] = drug
        self.quantities[drug.code] = self.quantities.get(drug.code, 0) + quantity
        return self.quantities[drug.code]

    def dispense(self, code: str, quantity: int) -> bool:
        if self.quantities.get(code, 0) < quantity:
            return False
        self.quantities[code] -= quantity
        return True

    def valuation(self) -> int:
        return sum(self.drugs[code].price_for(qty) for code, qty in self.quantities.items())

    def low_stock(self, threshold: int) -> list[str]:
        return sorted(code for code, qty in self.quantities.items() if qty < threshold)
