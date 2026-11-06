import sys

from web_app.checks import check_lines
from web_app.clock import SystemClock
from web_app.orders import OrderService


def main() -> int:
    service = OrderService()
    lines = [str(service.total(1000, 100)), SystemClock().now()] + check_lines()
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
