def pep582_tool(value: int) -> str:
    return "582:" + str(value)


def run() -> str:
    return pep582_tool(7)


if __name__ == "__main__":
    print(run())
