try:
    from iryo.kernel._accel import *
except ImportError:
    from iryo.kernel._pure import *


def yen_line(label: str, amount: int) -> str:
    return label + ": " + format_yen(amount)
