from __future__ import annotations


class Document:
    def __new__(cls, kind: str = "memo") -> Document:
        if cls is Document and kind == "karte":
            return super().__new__(Karte)
        return super().__new__(cls)

    def __init__(self, kind: str = "memo") -> None:
        self.kind = kind


class Karte(Document):
    def __init__(self, kind: str = "karte") -> None:
        super().__init__(kind)
        self.entries: list[str] = []


class Prescription:
    def __init__(self, drug: str, days: int) -> None:
        self.drug = drug
        self.days = days

    def renewed(self) -> Prescription:
        return type(self)(self.drug, self.days)

    def copied(self) -> Prescription:
        return self.__class__(self.drug, self.days)

    def label(self) -> str:
        return self.drug + " " + str(self.days) + "日分"


class ControlledPrescription(Prescription):
    def label(self) -> str:
        return "[麻] " + super().label()
