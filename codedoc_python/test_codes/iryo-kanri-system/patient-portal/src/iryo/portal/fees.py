from iryo.billing import FeeCalculator, PointMath


def fee_page(points: int) -> str:
    fee = FeeCalculator()
    total = fee.calculate(points, 146)
    return "料金 " + str(PointMath.to_yen(int(total))) + "円"
