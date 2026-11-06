class Logger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, text: str) -> None:
        self.lines.append(text)


class LocalReporter:
    def __init__(self) -> None:
        self.logger = Logger()

    def report(self, text: str) -> str:
        self.logger.info(text)
        return "web:" + text
