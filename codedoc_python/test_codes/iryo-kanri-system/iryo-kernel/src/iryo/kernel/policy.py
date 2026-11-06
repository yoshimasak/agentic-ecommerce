from abc import ABC


class PaymentPolicy(ABC):
    def fee(self, amount: int) -> int:
        return amount * 5 // 100

    def label(self) -> str:
        return "標準手数料"


class StandardPolicy(PaymentPolicy):
    pass


class UrgentPolicy(PaymentPolicy):
    def fee(self, amount: int) -> int:
        return amount * 25 // 100
