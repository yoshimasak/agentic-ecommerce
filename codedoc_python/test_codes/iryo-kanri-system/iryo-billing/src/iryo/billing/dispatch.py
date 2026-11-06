def handle_cash(amount: int) -> str:
    return "現金 " + str(amount)


def handle_card(amount: int) -> str:
    return "カード " + str(amount)


HANDLERS = {"cash": handle_cash, "card": handle_card}

ROUTES = {"refund": handle_cash}
ROUTES["void"] = handle_card

PAYMENT_TABLE = {"insurance": handle_card}


def pay(method: str, amount: int) -> str:
    if method in HANDLERS:
        return HANDLERS[method](amount)
    return HANDLERS["cash"](amount)


def route(kind: str, amount: int) -> str:
    return ROUTES["refund"](amount)


def insurance_pay(amount: int) -> str:
    return PAYMENT_TABLE["insurance"](amount)
