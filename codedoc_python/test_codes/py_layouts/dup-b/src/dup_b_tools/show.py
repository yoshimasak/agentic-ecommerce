import sys

from sharedfmt import fmt


def show(value: int) -> str:
    return "[" + fmt(value) + "]"


if __name__ == "__main__":
    print(show(7))
    sys.exit(0)
