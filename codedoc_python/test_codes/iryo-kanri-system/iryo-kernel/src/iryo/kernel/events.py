from collections.abc import Callable

Handler = Callable[[str], str]


class EventBus:
    def __init__(self) -> None:
        self.handlers: dict[str, list[Handler]] = {}
        self.history: list[str] = []

    def subscribe(self, topic: str, handler: Handler) -> None:
        self.handlers.setdefault(topic, []).append(handler)

    def publish(self, topic: str, payload: str) -> list[str]:
        self.history.append(topic)
        results = []
        for handler in self.handlers.get(topic, []):
            results.append(handler(payload))
        return results

    def topics(self) -> list[str]:
        return sorted(self.handlers)


def audit_handler(payload: str) -> str:
    return "監査記録: " + payload


def notice_handler(payload: str) -> str:
    return "通知: " + payload


def default_bus() -> EventBus:
    bus = EventBus()
    bus.subscribe("checkin", audit_handler)
    bus.subscribe("checkin", notice_handler)
    bus.subscribe("payment", audit_handler)
    return bus
