import itertools
import os


def posix_label() -> str:
    return "posix-" + str(os.getpid() > 0)


def win_label() -> str:
    return "windows"


def posix_home() -> str:
    return os.path.expanduser("~")


def win_home() -> str:
    return os.environ.get("USERPROFILE", "C:\\")


def batched_native(items: list[int], size: int) -> list[tuple[int, ...]]:
    return list(itertools.batched(items, size))


def batched_compat(items: list[int], size: int) -> list[tuple[int, ...]]:
    return [tuple(items[i:i + size]) for i in range(0, len(items), size)]
