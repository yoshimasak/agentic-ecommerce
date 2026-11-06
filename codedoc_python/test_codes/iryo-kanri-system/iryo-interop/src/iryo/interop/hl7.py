class Segment:
    def __init__(self, name: str, fields: list[str]) -> None:
        self.name = name
        self.fields = fields

    def render(self) -> str:
        return "|".join([self.name] + self.fields)


def build_message(patient_id: str, family: str, given: str) -> str:
    segments = [Segment("MSH", ["^~\\&", "IRYO", "CLINIC"]), Segment("PID", [patient_id, family + "^" + given])]
    return "\r".join(segment.render() for segment in segments)


def parse_message(text: str) -> dict[str, list[str]]:
    parsed: dict[str, list[str]] = {}
    for line in text.split("\r"):
        name, *fields = line.split("|")
        parsed[name] = fields
    return parsed
