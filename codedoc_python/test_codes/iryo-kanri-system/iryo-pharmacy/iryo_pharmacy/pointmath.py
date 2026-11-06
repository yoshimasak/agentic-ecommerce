import math


class PointMath:
    @staticmethod
    def to_yen(points: int) -> int:
        return math.ceil(points * 10.8)
