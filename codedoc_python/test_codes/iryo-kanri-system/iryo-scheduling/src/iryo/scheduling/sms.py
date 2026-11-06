class SmsNotifier:
    def __init__(self, number: str = "090-0000-0000") -> None:
        self.number = number

    def send(self, message: str) -> str:
        return "SMS(" + self.number + "): " + message
