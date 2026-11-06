import re

PATIENT_ID = re.compile(r"^P-\d{3,6}$")


class IdSequence:
    def __init__(self, prefix: str, start: int = 1) -> None:
        self.prefix = prefix
        self.current = start

    def next_id(self) -> str:
        value = self.prefix + "-" + str(self.current).zfill(3)
        self.current += 1
        return value

    def peek(self) -> str:
        return self.prefix + "-" + str(self.current).zfill(3)


def is_patient_id(value: str) -> bool:
    return PATIENT_ID.match(value) is not None


def check_digit(value: str) -> int:
    digits = [int(c) for c in value if c.isdigit()]
    return sum(d * (i + 1) for i, d in enumerate(digits)) % 10


def with_check_digit(value: str) -> str:
    return value + "-" + str(check_digit(value))
