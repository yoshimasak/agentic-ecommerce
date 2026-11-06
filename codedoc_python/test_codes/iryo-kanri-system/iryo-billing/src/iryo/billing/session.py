from collections.abc import Iterator
from contextlib import contextmanager


class BillingSession:
    def __init__(self, desk: str) -> None:
        self.desk = desk
        self.open = False

    def __enter__(self) -> "BillingSession":
        self.open = True
        return self

    def __exit__(self, *exc: object) -> None:
        self.open = False

    def charge(self, amount: int) -> str:
        return self.desk + " 請求 " + str(amount)


@contextmanager
def checkout_scope(desk: str) -> Iterator[list[str]]:
    lines = [desk + " 開始"]
    yield lines
    lines.append(desk + " 終了")
