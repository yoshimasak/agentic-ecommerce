def conda_tool(value: int) -> str:
    return "conda:" + str(value)


def run() -> str:
    return conda_tool(5)


if __name__ == "__main__":
    print(run())
