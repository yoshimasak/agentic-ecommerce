import sys

from api_service.billing import InvoiceService
from iryo_shared.money import Price


def main() -> int:
    service = InvoiceService()
    print(service.charge(Price(5000)))
    print(service.legacy(3000))
    return 0


if __name__ == "__main__":
    sys.exit(main())
