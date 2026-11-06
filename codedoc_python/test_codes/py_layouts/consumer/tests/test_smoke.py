from layout_consumer.shared import shared_lines


def test_shared_lines() -> None:
    assert len(shared_lines()) == 4


if __name__ == "__main__":
    test_shared_lines()
    print("smoke ok")
