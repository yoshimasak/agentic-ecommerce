import calendar

import six
import yaml

from textkit.format import banner
from web_app.support import LocalReporter


def check_lines() -> list[str]:
    return [
        str(calendar.isleap(2028)),
        str(yaml.safe_load("a: 1")),
        six.ensure_text(b"web"),
        banner("注文"),
        LocalReporter().report("OK"),
    ]
