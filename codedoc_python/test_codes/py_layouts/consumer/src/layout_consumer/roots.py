from layout_cfg.tools import CfgFormatter, cfg_tool
from layout_exact import exact_tool
from layout_flat import flat_tool
from layout_flit import flit_tool
from layout_hatch.core import hatch_tool
from layout_hatch_central import hc_tool
from layout_pc import pc_tool
from layout_pdm.core import PdmCounter
from layout_poetry import poetry_tool
from layout_pthlib import pth_tool
from ws_alpha.main import alpha_report


def all_roots() -> list[str]:
    counter = PdmCounter()
    return [
        str(cfg_tool(1)),
        CfgFormatter().render(2),
        hatch_tool("x"),
        poetry_tool("y"),
        str(counter.bump()),
        flit_tool("z"),
        str(pc_tool(1)),
        str(hc_tool(2)),
        flat_tool(3),
        exact_tool(4),
        pth_tool(5),
        alpha_report([4, 5]),
    ]
