from report_helpers import summarize

from layout_consumer.roots import all_roots


def main() -> None:
    print(summarize(all_roots()))


if __name__ == "__main__":
    main()
