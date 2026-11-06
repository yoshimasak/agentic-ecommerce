from iryo.billing import FeeCalculator
from iryo.billing.validator import Validator as InsuranceValidator
from iryo.kernel.logging import Logger as HouseLogger
from iryo_pharmacy.dose import DoseCalculator
from iryo_pharmacy.logger import Logger
from iryo_pharmacy.validator import Validator


def run() -> list[str]:
    house_log = HouseLogger("薬局窓口")
    house_log.log("処方箋受領")
    dispense_log = Logger()
    dispense_log.log("処方箋受領")
    rx = Validator()
    insurance = InsuranceValidator()
    dose = DoseCalculator()
    fee = FeeCalculator()
    return [
        str(rx.validate("Rp) アモキシシリン 250mg")),
        str(insurance.validate("H12345678")),
        str(dose.calculate(30, 10)),
        str(fee.calculate(30, 10)),
        house_log.lines()[0],
        dispense_log.lines()[0],
    ]
