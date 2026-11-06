from __future__ import annotations

from abc import ABC, abstractmethod

from iryo.domain.entity import Patient
from iryo.kernel.logging import Logger


class Repository(ABC):
    @abstractmethod
    def find(self, key: int) -> Patient | None: ...

    def save(self, patient: Patient) -> str:
        raise NotImplementedError

    def count(self) -> int:
        return 0


class SqlPatientRepository(Repository):
    def __init__(self, logger: Logger | None = None) -> None:
        self.logger = logger or Logger("SQL")
        self.rows: dict[int, Patient] = {1: Patient(), 2: Patient("佐藤", "花子")}

    def find(self, key: int) -> Patient | None:
        self.logger.log("検索 " + str(key))
        return self.rows.get(key)

    def save(self, patient: Patient) -> str:
        self.rows[len(self.rows) + 1] = patient
        return "SQL保存"

    def ping(self) -> bool:
        return True


class ReadOnlyRepository(Repository):
    def find(self, key: int) -> Patient | None:
        return None


class MemoryStore:
    def __init__(self) -> None:
        self.items: list[Patient] = []

    def find(self, key: int) -> Patient | None:
        return self.items[key] if key < len(self.items) else None

    def save(self, patient: Patient) -> str:
        self.items.append(patient)
        return "メモリ保存"
