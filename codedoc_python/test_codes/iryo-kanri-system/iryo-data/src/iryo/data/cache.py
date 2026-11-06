from typing import Generic, TypeVar

T = TypeVar("T")


class ChartCache(Generic[T]):
    def __init__(self, item: T) -> None:
        self.item = item
        self.slots: dict[str, T] = {}

    def get(self) -> T:
        return self.item

    def __getitem__(self, key: str) -> T:
        return self.slots.get(key, self.item)

    def __setitem__(self, key: str, value: T) -> None:
        self.slots[key] = value


class Stack[T]:
    def __init__(self) -> None:
        self.items: list[T] = []

    def push(self, item: T) -> None:
        self.items.append(item)

    def pop(self) -> T:
        return self.items.pop()


def first_of[T](items: list[T]) -> T:
    return items[0]
