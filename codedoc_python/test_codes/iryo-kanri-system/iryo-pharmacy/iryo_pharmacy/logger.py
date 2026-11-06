class Logger:
    recorded: tuple[str, ...] = ()

    def log(self, message: str) -> None:
        self.recorded = self.recorded + ("[調剤] " + message,)

    def lines(self) -> list[str]:
        return list(self.recorded)
