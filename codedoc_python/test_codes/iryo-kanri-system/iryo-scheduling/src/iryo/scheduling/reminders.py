from iryo.kernel.notify import Notifier
from iryo.scheduling.slots import Slot


def reminder_text(patient_id: str, slot: Slot) -> str:
    return patient_id + " 様 ご予約 " + slot.label()


def send_reminders(notifier: Notifier, bookings: dict[Slot, str]) -> list[str]:
    sent = []
    for slot, patient_id in sorted(bookings.items(), key=lambda item: item[0].label()):
        sent.append(notifier.send(reminder_text(patient_id, slot)))
    return sent
