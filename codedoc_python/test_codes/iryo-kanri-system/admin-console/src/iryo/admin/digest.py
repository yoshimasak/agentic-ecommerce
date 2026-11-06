import functools

from iryo.billing.fee import add_tax
from iryo.billing.tariff import load_tariff
from iryo.domain.visit import VitalSign
from iryo.reporting.karte import heading
from iryo.reporting.vitals import VitalSequence
from iryo_pharmacy.dose import DoseCalculator


class TimedPartial(functools.partial):
    pass


def run() -> list[str]:
    tariff = load_tariff("A001: 288\nA002: 73\n")
    taxed = TimedPartial(add_tax, rate=10)
    sequence = VitalSequence([VitalSign("体温", 36), VitalSign("脈拍", 80)])
    dose = DoseCalculator()
    return [
        heading("管理"),
        str(tariff["A001"]),
        str(taxed(1000)),
        str(sequence.total()),
        str(dose.calculate(50, 2)),
    ]
