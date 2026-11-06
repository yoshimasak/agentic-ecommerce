from iryo.kernel.logging import Logger


class BookingConfig:
    def __init__(self, days_ahead: int = 30) -> None:
        self.days_ahead = days_ahead

    def validate(self) -> bool:
        return 0 < self.days_ahead <= 90


class BookingService:
    def __init__(self) -> None:
        self._config = BookingConfig()
        self.logger = Logger("予約")

    @property
    def config(self) -> BookingConfig:
        return self._config

    def check(self) -> bool:
        self.logger.log("設定確認")
        return self.config.validate()
