import os
from dataclasses import dataclass, field


@dataclass
class Settings:
    clinic_name: str = "いりょう診療所"
    tax_rate: int = 10
    open_hours: tuple[int, int] = (9, 18)
    departments: list[str] = field(default_factory=lambda: ["内科", "外科", "小児科"])

    def is_open(self, hour: int) -> bool:
        start, end = self.open_hours
        return start <= hour < end

    def department_count(self) -> int:
        return len(self.departments)


def load_settings(environ: dict[str, str] | None = None) -> Settings:
    env = environ if environ is not None else dict(os.environ)
    settings = Settings()
    if "IRYO_CLINIC" in env:
        settings.clinic_name = env["IRYO_CLINIC"]
    if "IRYO_TAX" in env:
        settings.tax_rate = int(env["IRYO_TAX"])
    return settings
