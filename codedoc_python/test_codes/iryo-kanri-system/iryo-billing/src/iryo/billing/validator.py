class Validator:
    def validate(self, insurance_card: str) -> bool:
        return insurance_card.startswith("H")
