from typing import Protocol

__all__ = ["MailNotifier", "Notifier"]


class Notifier(Protocol):
    def send(self, message: str) -> str: ...


class MailNotifier:
    def __init__(self, address: str = "desk@iryo.example") -> None:
        self.address = address

    def send(self, message: str) -> str:
        return "メール(" + self.address + "): " + message
