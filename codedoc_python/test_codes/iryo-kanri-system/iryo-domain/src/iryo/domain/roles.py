class Staff:
    def duty(self) -> list[str]:
        return ["勤務"]


class Doctor(Staff):
    def duty(self) -> list[str]:
        return ["診察"] + super().duty()


class Nurse(Staff):
    def duty(self) -> list[str]:
        return ["看護"] + super().duty()


class ChiefResident(Doctor, Nurse):
    pass
