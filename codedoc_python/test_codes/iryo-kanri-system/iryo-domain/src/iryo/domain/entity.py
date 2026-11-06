from __future__ import annotations


class Entity:
    def describe(self) -> str:
        return "エンティティ"

    def save(self) -> str:
        return "保存済み"

    def touch(self) -> str:
        return "更新"


class AuditMixin:
    def audit(self, note: str) -> str:
        return note + ":" + self.save()


class Patient(AuditMixin, Entity):
    def __init__(self, family: str = "山田", given: str = "太郎") -> None:
        self.family = family
        self.given = given

    def describe(self) -> str:
        return "患者 " + super().describe()

    @classmethod
    def create(cls) -> Patient:
        return cls()

    @staticmethod
    def normalize(text: str) -> str:
        return text.strip()

    @property
    def full_name(self) -> str:
        return self.family + " " + self.given

    @full_name.setter
    def full_name(self, value: str) -> None:
        self.family, self.given = value.split(" ", 1)

    def sort_key(self) -> str:
        return self.family


class Inpatient(Patient):
    def describe(self) -> str:
        return "入院患者"
