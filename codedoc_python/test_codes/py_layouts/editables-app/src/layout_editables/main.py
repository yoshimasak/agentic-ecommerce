from layout_exact import exact_tool
from layout_flat import flat_tool
from layout_pthlib import pth_tool


def run() -> list[str]:
    return [flat_tool(1), exact_tool(2), pth_tool(3)]


if __name__ == "__main__":
    print(run())
