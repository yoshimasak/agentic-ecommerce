from iryo.data.audit import AuditTrail
from iryo.data.queries import count_by_initial, family_names, find_by_family
from iryo.data.repository import SqlPatientRepository
from iryo.domain.entity import Patient
from iryo.domain.insurance import copay_for_age, parse_card
from iryo.kernel.events import default_bus
from iryo.kernel.ids import IdSequence, is_patient_id, with_check_digit
from iryo.kernel.settings import load_settings


def register(repo: SqlPatientRepository, family: str, given: str, card_text: str) -> list[str]:
    sequence = IdSequence("P", len(repo.rows) + 1)
    patient_id = sequence.next_id()
    card = parse_card(card_text)
    patient = Patient(family, given)
    repo.save(patient)
    trail = AuditTrail(default_bus())
    notices = trail.record("checkin", patient_id)
    return [
        with_check_digit(patient_id),
        str(is_patient_id(patient_id)),
        card.label(),
        str(card.is_valid()),
        str(copay_for_age(72)),
    ] + notices + [trail.summary()]


def run() -> list[str]:
    settings = load_settings({"IRYO_CLINIC": "いりょう東診療所"})
    repo = SqlPatientRepository()
    lines = [settings.clinic_name, str(settings.is_open(10)), str(settings.department_count())]
    lines += register(repo, "鈴木", "一郎", "06139999/健保/1234")
    lines += family_names(repo)
    lines.append(str(len(find_by_family(repo, "佐藤"))))
    lines.append(str(count_by_initial(repo)))
    return lines
