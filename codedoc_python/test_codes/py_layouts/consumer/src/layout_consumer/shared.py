import layoutns.two.api as two_api
from layoutns.one.api import one
from sharedfmt import fmt
from straypkg.core import stray_value


def shared_lines() -> list[str]:
    return [str(one(3)), str(two_api.two(3)), fmt(9), stray_value()]
