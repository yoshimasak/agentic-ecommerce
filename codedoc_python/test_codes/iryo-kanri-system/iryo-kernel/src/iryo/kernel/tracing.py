import functools
from collections.abc import Callable
from typing import Any

REGISTRY: list[str] = []


def traced(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        REGISTRY.append("trace:" + fn.__name__)
        return fn(*args, **kwargs)

    return wrapper


def registered(fn: Callable[..., Any]) -> Callable[..., Any]:
    REGISTRY.append("register:" + fn.__name__)
    return fn


def retry(times: int) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            for attempt in range(times):
                try:
                    return fn(*args, **kwargs)
                except ConnectionError:
                    REGISTRY.append("retry:" + str(attempt))
            return fn(*args, **kwargs)

        return wrapper

    return decorate


class AuditStep:
    def __init__(self, fn: Callable[..., Any]) -> None:
        self.fn = fn
        self.calls = 0

    def __call__(self, *args: Any) -> Any:
        self.calls += 1
        return self.fn(*args)


def as_audit_step(fn: Callable[..., Any]) -> AuditStep:
    return AuditStep(fn)
