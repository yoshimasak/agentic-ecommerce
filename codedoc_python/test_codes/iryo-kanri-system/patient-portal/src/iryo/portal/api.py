import json

from iryo.kernel.notify import MailNotifier
from iryo.scheduling.reminders import send_reminders
from iryo.scheduling.slots import SlotTable


def reserve_json(table: SlotTable, patient_id: str) -> str:
    slot = table.book(patient_id)
    payload = {"patient": patient_id, "slot": slot.label() if slot else None}
    return json.dumps(payload, ensure_ascii=False)


def remind_all(table: SlotTable) -> list[str]:
    return send_reminders(MailNotifier("portal@iryo.example"), table.taken)


def occupancy_json(table: SlotTable) -> str:
    return json.dumps({"occupancy": round(table.occupancy(), 2)})
