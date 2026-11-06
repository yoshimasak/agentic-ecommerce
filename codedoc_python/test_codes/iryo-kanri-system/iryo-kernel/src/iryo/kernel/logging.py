import logging


class Logger:
    def __init__(self, owner: str = "既定") -> None:
        self.owner = owner
        self.recorded: list[str] = []
        self.backend = logging.getLogger("iryo." + owner)

    def log(self, message: str) -> None:
        self.recorded.append("[記録] " + message)

    def log_error(self, error: Exception) -> None:
        self.recorded.append("[例外] " + str(error))

    def lines(self) -> list[str]:
        return list(self.recorded)

    def flush(self) -> int:
        count = len(self.recorded)
        self.recorded.clear()
        return count
