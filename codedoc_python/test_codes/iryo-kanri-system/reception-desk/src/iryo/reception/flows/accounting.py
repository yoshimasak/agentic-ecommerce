import functools

from iryo.billing.fee import FeeCalculator, add_tax, render_amount, round_total, submit_claim
from iryo.billing.points import BonusPoints, Coupon, CoverageSet, Ledger, Points, combine
from iryo.billing.session import BillingSession, checkout_scope
from iryo.billing.text import ReceiptFormatter as BillingReceipt
from iryo.domain.money import Money
from iryo.interop.text import ReceiptFormatter as InteropReceipt
from iryo.kernel.policy import PaymentPolicy, StandardPolicy, UrgentPolicy
from rezept.text import ReceiptFormatter as LegacyReceipt


def charge(policy: PaymentPolicy, amount: int) -> int:
    return policy.fee(amount)


def apply_fee(fee: FeeCalculator, a: int, b: int) -> int:
    return fee(a, b)


def receipts(total: Money) -> list[str]:
    current = BillingReceipt()
    legacy = LegacyReceipt()
    interop = InteropReceipt()
    return [current.format(total.yen()), legacy.format(total.yen()), interop.format(total.yen())]


def money_ops() -> list[str]:
    consultation = Money(2880)
    medication = Money(1460)
    total = consultation + medication
    same = consultation == Money(2880)
    cheaper = medication < consultation
    return [total.yen(), str(same), str(cheaper)]


def point_ops() -> list[int]:
    base = Points(10)
    bonus = BonusPoints(5)
    mixed = base + bonus
    tally = Points(0)
    tally += Points(3)
    merged = combine(Points(1), Points(2))
    coverage = CoverageSet(["A001", "B001"])
    covered = "A001" in coverage
    ledger = Ledger(1000)
    return [mixed.value, tally.value, merged.value, int(covered), ledger.apply(Coupon(200))]


def fee_ops() -> list[int]:
    fee = FeeCalculator()
    standard = StandardPolicy()
    apply_tax = functools.partial(add_tax, rate=10)
    return [
        fee.calculate(288, 146),
        int(fee.calculate(70.5, 2.0)),
        apply_fee(fee, 1, 2),
        fee.scaled(3),
        fee.cached(5),
        fee.base_points(),
        standard.fee(10000),
        charge(UrgentPolicy(), 10000),
        charge(standard, 20000),
        apply_tax(1200),
        round_total(1234),
    ]


def session_ops() -> list[str]:
    with BillingSession("会計窓口") as session:
        charged = session.charge(4340)
    with checkout_scope("会計") as scope:
        scope.append(submit_claim("C-1"))
    return [charged, render_amount("4340")] + scope


def run() -> list[str]:
    lines = receipts(Money(4340)) + money_ops()
    lines += [str(v) for v in point_ops()]
    lines += [str(v) for v in fee_ops()]
    return lines + session_ops()
