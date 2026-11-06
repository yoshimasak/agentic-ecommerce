import argparse
import sys
from http.server import BaseHTTPRequestHandler

from iryo.portal.api import occupancy_json, remind_all, reserve_json
from iryo.portal.badge import badge
from iryo.portal.fees import fee_page
from iryo.portal.handlers import AuditedHandler, PortalError, PortalHandler
from iryo.portal.pages import reservation_page, slot_list
from iryo.scheduling.book import AppointmentBook
from iryo.scheduling.slots import SlotTable


class PortalRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = fee_page(288).encode("utf-8")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)


def demo() -> list[str]:
    book = AppointmentBook()
    audited = AuditedHandler(b"GET /", ("127.0.0.1", 0), None)
    portal = PortalHandler(b"GET /fees", ("127.0.0.1", 0), None)
    error = PortalError("E01")
    table = SlotTable("2026-10-07")
    first = table.book("P-001")
    return [
        book.reserve("P-001", "2026-10-06T09:00:00"),
        fee_page(288),
        audited.summary(),
        portal.summary(),
        error.code,
        badge("患者"),
        reservation_page("P-001", first),
        reserve_json(table, "P-002"),
        occupancy_json(table),
        slot_list(table),
    ] + remind_all(table)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="patient-portal")
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args(argv)
    if args.demo:
        for line in demo():
            print(line)
        print("=== 患者ポータルデモ完了 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
