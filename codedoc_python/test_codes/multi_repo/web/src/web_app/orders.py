from iryo_shared.log import Logger
from iryo_shared.money import Price, money_round


class OrderService:
    def __init__(self) -> None:
        self.logger = Logger("注文")

    def total(self, base_yen: int, tax_yen: int) -> int:
        base = Price(base_yen)
        tax = Price(tax_yen)
        summed = base.add(tax)
        self.logger.info("合計 " + str(summed.amount()))
        return money_round(summed.amount())
