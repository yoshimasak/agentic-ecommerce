def pixi_tool(value: int) -> str:
    return "pixi:" + str(value)


def run() -> str:
    return pixi_tool(6)


if __name__ == "__main__":
    print(run())
