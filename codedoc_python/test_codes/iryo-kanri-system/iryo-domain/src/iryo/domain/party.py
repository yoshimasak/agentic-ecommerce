from dataclasses import dataclass


class Party:
    def __init__(self, name: str = "") -> None:
        self.name = name
        self.verified = True


@dataclass
class InsuredParty(Party):
    insurer: str = "協会けんぽ"

    def card_label(self) -> str:
        return "保険者 " + self.insurer
