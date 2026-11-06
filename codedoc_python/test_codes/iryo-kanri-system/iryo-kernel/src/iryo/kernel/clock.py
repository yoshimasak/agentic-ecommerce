import datetime


class SystemClock:
    def now(self) -> str:
        return datetime.date.today().isoformat()


class FrozenClock:
    def now(self) -> str:
        return "2026-10-06"
