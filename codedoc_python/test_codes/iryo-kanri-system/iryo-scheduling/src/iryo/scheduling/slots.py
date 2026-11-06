from dataclasses import dataclass


@dataclass(frozen=True)
class Slot:
    day: str
    hour: int
    minute: int = 0

    def label(self) -> str:
        return self.day + " " + str(self.hour).zfill(2) + ":" + str(self.minute).zfill(2)


class SlotTable:
    def __init__(self, day: str, first_hour: int = 9, last_hour: int = 12) -> None:
        self.free = [Slot(day, h, m) for h in range(first_hour, last_hour) for m in (0, 30)]
        self.taken: dict[Slot, str] = {}

    def book(self, patient_id: str) -> Slot | None:
        if not self.free:
            return None
        slot = self.free.pop(0)
        self.taken[slot] = patient_id
        return slot

    def cancel(self, slot: Slot) -> bool:
        if slot not in self.taken:
            return False
        del self.taken[slot]
        self.free.insert(0, slot)
        return True

    def occupancy(self) -> float:
        total = len(self.free) + len(self.taken)
        return len(self.taken) / total if total else 0.0
