class Validator:
    def validate(self, prescription: str) -> bool:
        return "Rp" in prescription
