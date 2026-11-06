import argparse
import sys

from iryo.admin import daily_batch, digest, monthly_report, stock_check
from iryo.admin.badge import badge


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="admin-console")
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args(argv)
    if args.demo:
        lines = daily_batch.run() + digest.run() + monthly_report.run() + stock_check.run()
        for line in lines + [badge("管理")]:
            print(line)
        print("=== 管理タスク完了 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
