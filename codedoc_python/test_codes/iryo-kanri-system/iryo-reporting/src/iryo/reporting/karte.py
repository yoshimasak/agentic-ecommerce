import io

from dateutil.relativedelta import relativedelta

from iryo.domain.entity import Patient


class AuditLog:
    def __init__(self) -> None:
        self.entries: list[str] = []

    def write(self, text: str) -> int:
        self.entries.append(text)
        return len(text)


def heading(title: str) -> str:
    return "== " + title + " =="


def write_summary(sink: AuditLog | io.StringIO, text: str) -> int:
    return sink.write(text)


def summarize(patients: list[Patient]) -> list[str]:
    return [p.describe() for p in patients]


def follow_up_months(months: int) -> str:
    return str(relativedelta(months=months).months) + "か月後"
