from iryo.billing import PointMath, Validator
from iryo.kernel.logging import Logger


def run() -> list[str]:
    lines = ["-- 日次締め --"]
    ledger = Logger()
    ledger.log("日次点検")
    lines.append(ledger.lines()[0])
    check = Validator()
    lines.append("様式判定: " + str(check.validate("H12345678")))
    yen = PointMath.to_yen(15)
    lines.append("換算: " + str(yen) + "円")
    return lines
