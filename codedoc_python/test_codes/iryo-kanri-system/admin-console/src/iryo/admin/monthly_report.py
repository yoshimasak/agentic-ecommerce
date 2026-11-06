from iryo.billing.invoice import Invoice
from iryo.reporting.charts import bar_chart
from iryo.reporting.monthly import MonthlySummary


def build_summary(month: str, departments: list[str]) -> MonthlySummary:
    summary = MonthlySummary(month)
    for department in departments:
        summary.add_visit(department)
    return summary


def run() -> list[str]:
    summary = build_summary("2026-09", ["内科", "内科", "外科", "小児科", "内科"])
    invoice = Invoice("P-009")
    invoice.add("A002", "再診料", 73)
    return summary.render() + bar_chart(summary.visits) + [summary.busiest(), str(invoice.total_yen())]
