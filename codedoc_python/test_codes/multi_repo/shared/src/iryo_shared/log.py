class Logger:
    def __init__(self, name: str) -> None:
        self.name = name
        self.lines: list[str] = []

    def info(self, text: str) -> None:
        self.lines.append(self.name + ": " + text)
