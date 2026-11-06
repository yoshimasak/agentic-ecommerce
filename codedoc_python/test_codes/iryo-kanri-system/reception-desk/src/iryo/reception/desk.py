import argparse
import sys

from iryo.reception.badge import badge
from iryo.reception.flows import (
    accounting,
    billing_flow,
    check_in,
    daily_close,
    dispatch_flow,
    maintenance,
    pharmacy_flow,
    registration,
    report_flow,
)


def demo() -> list[str]:
    lines: list[str] = []
    lines.extend(daily_close.run())
    lines.extend(pharmacy_flow.run())
    lines.extend(accounting.run())
    lines.extend(check_in.run())
    lines.extend(dispatch_flow.run())
    lines.extend(maintenance.run())
    lines.extend(report_flow.run())
    lines.extend(registration.run())
    lines.extend(billing_flow.run())
    lines.append(badge("受付"))
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reception-desk")
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args(argv)
    if args.demo:
        for line in demo():
            print(line)
        print("=== 受付業務デモ完了 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
