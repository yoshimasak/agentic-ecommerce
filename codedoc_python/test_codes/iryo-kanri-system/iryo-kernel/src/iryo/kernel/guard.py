def require(value: object, name: str) -> object:
    if value is None:
        raise ValueError(name + " は必須です")
    return value


def ensure_positive(amount: int) -> int:
    if amount <= 0:
        raise ValueError("金額は正の数です")
    return amount
