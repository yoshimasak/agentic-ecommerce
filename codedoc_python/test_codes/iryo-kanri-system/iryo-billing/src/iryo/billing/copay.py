from iryo.domain.insurance import InsuranceCard, copay_for_age


def monthly_cap(age: int, income_level: str) -> int:
    if age >= 70:
        return 18000 if income_level == "一般" else 57600
    return 80100 if income_level == "一般" else 167400


def patient_share(total_yen: int, age: int, card: InsuranceCard) -> int:
    rate = min(card.copay_percent, copay_for_age(age))
    return total_yen * rate // 100


def capped_share(total_yen: int, age: int, card: InsuranceCard, income_level: str = "一般") -> int:
    return min(patient_share(total_yen, age, card), monthly_cap(age, income_level))
