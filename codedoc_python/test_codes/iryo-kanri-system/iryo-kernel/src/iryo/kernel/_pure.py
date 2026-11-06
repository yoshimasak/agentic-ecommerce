__all__ = ["PathIndex", "checksum", "format_yen"]


def checksum(data: bytes) -> int:
    return sum(data) % 9973


def format_yen(amount: int) -> str:
    return format(amount, ",") + "円"


class PathIndex:
    def __init__(self) -> None:
        self.paths: list[str] = []

    def walk(self, root: str) -> list[str]:
        self.paths.append(root)
        return [root + "/karte", root + "/rezept"]
