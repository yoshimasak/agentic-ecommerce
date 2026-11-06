from dataclasses import dataclass, field

from iryo.reporting.karte import heading


@dataclass
class MonthlySummary:
    month: str
    visits: dict[str, int] = field(default_factory=dict)

    def add_visit(self, department: str) -> None:
        self.visits[department] = self.visits.get(department, 0) + 1

    def total(self) -> int:
        return sum(self.visits.values())

    def busiest(self) -> str:
        return max(self.visits, key=lambda d: self.visits[d]) if self.visits else "-"

    def render(self) -> list[str]:
        lines = [heading(self.month + " 来院数")]
        for department in sorted(self.visits):
            lines.append(department + ": " + str(self.visits[department]))
        lines.append("合計: " + str(self.total()))
        return lines
