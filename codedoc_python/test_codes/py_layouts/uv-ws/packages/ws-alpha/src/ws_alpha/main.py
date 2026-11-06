import sys

from ws_beta.api import beta_total


def alpha_report(values: list[int]) -> str:
    return "alpha:" + str(beta_total(values))


def main() -> int:
    print(alpha_report([1, 2, 3]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
