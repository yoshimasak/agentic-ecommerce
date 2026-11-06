def local_banner() -> str:
    return "受付端末"


def today_label() -> str:
    return "2026-10-06"


def stamp_receipt(text: str, issued: str = today_label()) -> str:
    return text + " " + issued
