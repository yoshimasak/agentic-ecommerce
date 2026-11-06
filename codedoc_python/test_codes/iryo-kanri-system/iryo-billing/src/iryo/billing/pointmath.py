class PointMath:
    @staticmethod
    def to_yen(points: int) -> int:
        return points * 10

    @staticmethod
    def round_to_10(yen: int) -> int:
        return (yen + 5) // 10 * 10
