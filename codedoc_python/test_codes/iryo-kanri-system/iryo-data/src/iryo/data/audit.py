from iryo.kernel.events import EventBus
from iryo.kernel.logging import Logger


class AuditTrail:
    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self.logger = Logger("監査")
        self.entries: list[str] = []

    def record(self, action: str, subject: str) -> list[str]:
        line = action + ":" + subject
        self.entries.append(line)
        self.logger.log(line)
        return self.bus.publish(action, subject)

    def summary(self) -> str:
        return str(len(self.entries)) + "件 " + ",".join(self.entries)
