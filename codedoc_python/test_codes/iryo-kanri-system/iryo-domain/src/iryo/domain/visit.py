from enum import Enum
from typing import NamedTuple


class VisitStatus(Enum):
    BOOKED = "booked"
    ARRIVED = "arrived"
    DONE = "done"

    def label(self) -> str:
        return {"booked": "予約", "arrived": "来院", "done": "完了"}[self.value]


class VitalSign(NamedTuple):
    kind: str
    value: int

    def describe(self) -> str:
        return self.kind + "=" + str(self.value)
