import html

from iryo.scheduling.slots import Slot, SlotTable


def slot_list(table: SlotTable) -> str:
    items = "".join("<li>" + html.escape(slot.label()) + "</li>" for slot in table.free)
    return "<ul>" + items + "</ul>"


def reservation_page(patient_id: str, slot: Slot | None) -> str:
    if slot is None:
        return "<p>空きがありません</p>"
    return "<p>" + html.escape(patient_id) + " 様: " + html.escape(slot.label()) + "</p>"
