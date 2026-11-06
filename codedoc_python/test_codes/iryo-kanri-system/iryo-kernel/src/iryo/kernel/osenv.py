import os
import sys

if hasattr(os, "fork"):
    from iryo.kernel._plat import posix_label as process_label
    BOOT_LABEL = process_label()
else:
    from iryo.kernel._plat import win_label as process_label
    BOOT_LABEL = "unknown"

if sys.platform == "win32":
    from iryo.kernel._plat import win_home as home_dir
else:
    from iryo.kernel._plat import posix_home as home_dir

if sys.version_info >= (3, 12):
    from iryo.kernel._plat import batched_native as batched
else:
    from iryo.kernel._plat import batched_compat as batched


def describe_process() -> str:
    return process_label() + "@" + BOOT_LABEL
