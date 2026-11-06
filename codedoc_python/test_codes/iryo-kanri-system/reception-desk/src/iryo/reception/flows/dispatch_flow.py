import functools
import importlib
from collections.abc import Callable

from iryo.billing.dispatch import PAYMENT_TABLE, insurance_pay, pay, route
from iryo.billing.fee import add_tax
from iryo.billing.validator import Validator
from iryo.kernel.logging import Logger
from iryo.kernel.notify import MailNotifier
from iryo.scheduling.sms import SmsNotifier


def make_adder(n: int) -> Callable[[int], int]:
    def add(x: int) -> int:
        return x + n

    return add


def run_hooks(hook: Callable[[str], str], text: str) -> str:
    return hook(text)


def total_points(n: int) -> int:
    return n * 100


def run(urgent: bool = False) -> list[str]:
    ledger = Logger("会計")
    log_fn = ledger.log
    log_fn("別名呼び出し")
    if urgent:
        notify = MailNotifier().send
    else:
        notify = SmsNotifier().send
    step = functools.partial(add_tax, rate=8)
    step = functools.partial(add_tax, rate=10)
    add = make_adder(2)
    shout = lambda text: text + "!"
    validator = Validator()
    ok = getattr(validator, "validate")("H12345678")
    method_name = "validate"
    also = getattr(validator, method_name)("H99999999")
    codes = importlib.import_module("rezept.codes")
    module_name = "rezept." + "codes"
    dyn = importlib.import_module(module_name)
    lines = [
        notify("呼出"),
        str(step(500)),
        str(add(3)),
        shout("確認"),
        str(ok),
        str(also),
        codes.lookup("A001"),
        dyn.lookup("B001"),
        pay("cash", 1200),
        pay("card", 800),
        pay("point", 100),
        route("refund", 300),
        insurance_pay(500),
        str(len(PAYMENT_TABLE)),
        str(eval("total_points(3)")),
        run_hooks(str.upper, "hook"),
    ]
    return lines + ledger.lines()
