from ..roots import all_roots
from . import depth


def deep_report() -> str:
    return depth.label(len(all_roots()))
