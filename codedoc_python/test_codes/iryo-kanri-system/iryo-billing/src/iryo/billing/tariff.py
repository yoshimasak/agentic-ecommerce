import yaml


def load_tariff(text: str) -> dict[str, int]:
    data = yaml.safe_load(text)
    return {str(k): int(v) for k, v in data.items()}
