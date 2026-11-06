import io

from iryo.data.cache import ChartCache, Stack, first_of
from iryo.data.repository import MemoryStore, ReadOnlyRepository, SqlPatientRepository
from iryo.domain.entity import Inpatient, Patient
from iryo.domain.visit import VitalSign
from iryo.interop.exporters import CsvExporter, XmlExporter, export_all
from iryo.interop.idkit import normalize_patient_id
from iryo.kernel.logging import Logger
from iryo.reporting.karte import AuditLog, follow_up_months, heading, write_summary
from iryo.reporting.vitals import VitalSequence
from iryo.scheduling.jobs import run_day
from iryo.scheduling.service import BookingService


def lookup_either(either: SqlPatientRepository | MemoryStore, key: int) -> Patient | None:
    return either.find(key)


def ping_if_sql(source: SqlPatientRepository | MemoryStore) -> bool:
    if isinstance(source, SqlPatientRepository):
        return source.ping()
    return False


def maybe_log(logger: Logger | None, text: str) -> str:
    if logger is not None:
        logger.log(text)
        return text
    return "ログなし"


def count_either(store: SqlPatientRepository | ReadOnlyRepository) -> int:
    return store.count()


def note_optional(journal: Logger | None, text: str) -> str:
    journal.log(text)
    return text


def run() -> list[str]:
    patient = Patient()
    cache = ChartCache(patient)
    cache["latest"] = Inpatient()
    stack: Stack[str] = Stack()
    stack.push("カルテ")
    sequence = VitalSequence([VitalSign("脈拍", 72), VitalSign("体温", 37)])
    log = AuditLog()
    alias = ChartCache[int]
    ranked = sorted([Inpatient(), patient], key=lambda p: p.sort_key())
    return [
        heading("統計"),
        cache.get().describe(),
        cache["latest"].family,
        first_of([Inpatient()]).describe(),
        stack.pop(),
        str(sequence.filter(lambda s: s.value > 50).map(lambda v: v + 1).total()),
        str(lookup_either(SqlPatientRepository(), 1)),
        str(lookup_either(MemoryStore(), 0)),
        str(ping_if_sql(SqlPatientRepository())),
        maybe_log(Logger("統計"), "集計"),
        str(count_either(SqlPatientRepository())),
        note_optional(Logger("注記"), "注記"),
        str(write_summary(log, "日報")),
        str(write_summary(io.StringIO(), "週報")),
        follow_up_months(3),
        str(alias.__name__),
        ranked[0].family,
        str(run_day("2026-10-06")),
        str(BookingService().check()),
        export_all(CsvExporter(), ["P-001"]),
        export_all(XmlExporter(), ["P-002"]),
        normalize_patient_id(b" p-001 "),
    ]
