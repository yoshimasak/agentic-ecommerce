def bar(label: str, value: int, scale: int = 1) -> str:
    return label.ljust(6) + "#" * (value // scale)


def bar_chart(values: dict[str, int], scale: int = 1) -> list[str]:
    return [bar(label, value, scale) for label, value in sorted(values.items())]
