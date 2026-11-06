from dateutil import parser as dtparser

from iryo.domain.visit import VisitStatus
from iryo.kernel.guard import require


class AppointmentBook:
    def __init__(self) -> None:
        self.slots: dict[str, VisitStatus] = {}

    def reserve(self, patient_id: str, when: str) -> str:
        require(patient_id, "patient_id")
        day = dtparser.isoparse(when).date().isoformat()
        self.slots[patient_id] = VisitStatus("booked")
        return patient_id + " " + day + " " + self.slots[patient_id].label()
