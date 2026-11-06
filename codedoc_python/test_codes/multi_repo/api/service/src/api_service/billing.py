from iryo_shared.log import Logger
from iryo_shared.money import Price
from iryo_shared_legacy.money import LegacyPrice


class InvoiceService:
    def __init__(self) -> None:
        self.logger = Logger("請求")

    def charge(self, amount: Price) -> str:
        self.logger.info("請求 " + amount.format())
        return amount.format()

    def legacy(self, yen: int) -> str:
        return LegacyPrice(yen).label()
