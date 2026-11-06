import six


def pipenv_task(raw: bytes) -> str:
    return six.ensure_str(raw).strip()


if __name__ == "__main__":
    print(pipenv_task(b" pipenv "))
