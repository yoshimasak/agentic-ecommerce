from iryo.domain.medication import sample_drugs
from iryo_pharmacy.stock import Stock


def run() -> list[str]:
    stock = Stock()
    for drug in sample_drugs():
        stock.receive(drug, 20)
    stock.dispense("620001", 15)
    return ["在庫評価 " + str(stock.valuation()), "要発注 " + ",".join(stock.low_stock(10))]
