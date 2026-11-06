from rezept.codes import lookup
from rezept.record import RezeptRecord, header_record, patient_record


def build_batch(clinic_code: str, month: str, patients: dict[str, str]) -> list[str]:
    records = [header_record(clinic_code, month)]
    for patient_id, insurer in sorted(patients.items()):
        records.append(patient_record(patient_id, insurer))
    return [record.encode() for record in records]


def describe_codes(codes: list[str]) -> list[str]:
    return [code + ":" + lookup(code) for code in codes]


def roundtrip(line: str) -> str:
    return RezeptRecord.decode(line).encode()
