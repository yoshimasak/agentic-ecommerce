from iryo.kernel._native import accelerate

__all__ = ["PathIndex", "checksum", "format_yen"]


def checksum(data: bytes) -> int:
    return accelerate(data)


def format_yen(amount: int) -> str:
    return "¥" + format(amount, ",")


class PathIndex:
    def __init__(self) -> None:
        self.paths: list[str] = []

    def walk(self, root: str) -> list[str]:
        return accelerate(root)
