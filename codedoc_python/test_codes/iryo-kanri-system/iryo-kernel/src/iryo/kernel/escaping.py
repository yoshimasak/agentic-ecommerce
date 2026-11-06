def escape_label(text: str) -> str:
    return text.replace("<", "＜").replace(">", "＞")


try:
    from iryo.kernel._cescape import *
except ImportError:
    pass
