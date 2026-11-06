from iryo.kernel.guard import ensure_positive


class DoseCalculator:
    def calculate(self, weight_kg: int, mg_per_kg: int) -> int:
        return ensure_positive(weight_kg) * mg_per_kg
