from iryo.billing.copay import capped_share, monthly_cap
from iryo.billing.invoice import Invoice
from iryo.domain.insurance import InsuranceCard
from iryo.domain.medication import Dosage, sample_drugs
from iryo_pharmacy.label import label_lines
from iryo_pharmacy.stock import Stock
from rezept.batch import build_batch, describe_codes, roundtrip


def invoice_lines(card: InsuranceCard) -> list[str]:
    invoice = Invoice("P-001")
    invoice.add("A001", "初診料", 288)
    invoice.add("F100", "処方料", 68)
    total = invoice.total_yen()
    return invoice.lines() + [
        str(invoice.total_points()),
        str(total),
        str(invoice.copay(card)),
        str(invoice.with_tax(total)),
        str(capped_share(total, 45, card)),
        str(monthly_cap(72, "一般")),
    ]


def pharmacy_lines() -> list[str]:
    stock = Stock()
    drugs = sample_drugs()
    for drug in drugs:
        stock.receive(drug, 100)
    dosages = [Dosage(drugs[0], 3, 5), Dosage(drugs[1], 2, 3)]
    for dosage in dosages:
        stock.dispense(dosage.drug.code, dosage.total_quantity())
    return label_lines("山田 太郎", dosages) + [str(stock.valuation()), str(stock.low_stock(90))]


def claims_lines() -> list[str]:
    batch = build_batch("1310001", "2026-10", {"P-001": "06139999", "P-002": "01130012"})
    return batch + describe_codes(["A001", "B001"]) + [roundtrip(batch[0])]


def run() -> list[str]:
    card = InsuranceCard("06139999", "健保", "1234")
    return invoice_lines(card) + pharmacy_lines() + claims_lines()
