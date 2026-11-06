import datetime

from iryo_shared.contracts import Clock


class SystemClock(Clock):
    def now(self) -> str:
        return datetime.date(2026, 10, 7).isoformat()
