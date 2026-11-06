from iryo.domain.entity import Entity


class PatientRecord(Entity):
    def __init__(self, record_id: int) -> None:
        self.record_id = record_id

    def describe(self) -> str:
        return "記録 " + str(self.record_id)
