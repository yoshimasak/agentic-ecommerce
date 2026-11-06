def cfg_tool(value: int) -> int:
    return value + 1


class CfgFormatter:
    def render(self, value: int) -> str:
        return "cfg:" + str(cfg_tool(value))
