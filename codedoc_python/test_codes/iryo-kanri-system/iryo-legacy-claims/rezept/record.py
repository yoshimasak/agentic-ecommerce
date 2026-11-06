class RezeptRecord:
    def __init__(self, kind: str, fields: list[str]) -> None:
        self.kind = kind
        self.fields = fields

    def encode(self) -> str:
        return ",".join([self.kind] + self.fields)

    @classmethod
    def decode(cls, line: str) -> "RezeptRecord":
        kind, *fields = line.split(",")
        return cls(kind, fields)


def header_record(clinic_code: str, month: str) -> RezeptRecord:
    return RezeptRecord("IR", [clinic_code, month])


def patient_record(patient_id: str, insurer: str) -> RezeptRecord:
    return RezeptRecord("RE", [patient_id, insurer])
