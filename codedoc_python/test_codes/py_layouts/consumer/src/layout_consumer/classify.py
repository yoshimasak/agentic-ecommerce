import tomllib

import six


def classify_lines() -> list[str]:
    data = tomllib.loads('clinic = "いりょう"')
    text = six.ensure_text(b"layout")
    names = sorted(data)
    return [data["clinic"], text, str(len(names))]
