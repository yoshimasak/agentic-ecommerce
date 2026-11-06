from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from iryo.kernel.clock import FrozenClock as Clock
else:
    from iryo.kernel.clock import SystemClock as Clock


def stamp() -> str:
    clock = Clock()
    return clock.now()
