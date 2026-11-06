import argparse

from layout_consumer import classify, roots, shared
from layout_consumer.nested.deep import deep_report


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="layout-consumer")
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args(argv)
    if args.demo:
        for line in roots.all_roots() + shared.shared_lines() + classify.classify_lines() + [deep_report()]:
            print(line)
        print("=== レイアウト確認完了 ===")
    return 0
