CODES = {"A001": "初診料", "A002": "再診料", "B001": "特定疾患療養管理料"}


def lookup(code: str) -> str:
    return CODES.get(code, "不明")
