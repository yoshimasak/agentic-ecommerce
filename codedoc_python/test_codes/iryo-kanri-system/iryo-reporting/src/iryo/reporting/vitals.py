from __future__ import annotations

from collections.abc import Callable

from iryo.domain.visit import VitalSign


class VitalSequence:
    def __init__(self, signs: list[VitalSign]) -> None:
        self.signs = signs

    def filter(self, keep: Callable[[VitalSign], bool]) -> VitalSequence:
        return VitalSequence([s for s in self.signs if keep(s)])

    def map(self, change: Callable[[int], int]) -> VitalSequence:
        return VitalSequence([VitalSign(s.kind, change(s.value)) for s in self.signs])

    def total(self) -> int:
        return sum(s.value for s in self.signs)
