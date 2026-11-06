from iryo.domain.medication import Dosage


def dispensing_label(patient_name: str, dosage: Dosage) -> str:
    return patient_name + " 様\n" + dosage.instruction()


def label_lines(patient_name: str, dosages: list[Dosage]) -> list[str]:
    return [dispensing_label(patient_name, d) for d in dosages]
