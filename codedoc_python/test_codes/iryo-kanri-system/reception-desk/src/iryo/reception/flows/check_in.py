from __future__ import annotations

from typing import TYPE_CHECKING

import iryo.kernel.guard
import iryo.kernel.logging as klog
from iryo.data import make_repo, make_repo_untyped, make_sql_repo
from iryo.data.records import PatientRecord
from iryo.data.repository import ReadOnlyRepository, Repository, SqlPatientRepository
from iryo.domain.entity import Inpatient, Patient
from iryo.domain.roles import ChiefResident, Doctor
from iryo.kernel.notify import *
from iryo.scheduling.sms import SmsNotifier

from ..helpers import local_banner, stamp_receipt

if TYPE_CHECKING:
    from iryo.data.repository import MemoryStore


def find_patient(repo: Repository, key: int) -> Patient | None:
    return repo.find(key)


def store_patient(repo: Repository, patient: Patient) -> str:
    return repo.save(patient)


def archive(store: ReadOnlyRepository, patient: Patient) -> str:
    try:
        return store.save(patient)
    except NotImplementedError:
        return "読取専用"


def broadcast(notifier: Notifier, text: str) -> str:
    return notifier.send(text)


def describe_any(entity) -> str:
    return entity.describe()


def peek(store: MemoryStore | None) -> str:
    return "未使用" if store is None else "使用中"


def run() -> list[str]:
    banner = local_banner()
    klog.Logger("受付").log("受付開始")
    patient = Patient("𠮷田", "花子")
    iryo.kernel.guard.require(patient, "patient")
    greeting = "𠮷田様 " + patient.describe()
    results = [
        banner,
        greeting,
        stamp_receipt("受付票"),
        Inpatient().touch(),
        patient.audit("初診"),
        Inpatient().describe(),
        str(ChiefResident().duty()),
        str(Doctor().duty()),
        Patient.create().family,
        Patient.normalize("  山田 "),
        MailNotifier().send("受付完了"),
        broadcast(MailNotifier(), "呼出"),
        broadcast(SmsNotifier(), "呼出"),
        describe_any(patient),
        describe_any(Inpatient()),
        PatientRecord(7).describe(),
        peek(None),
    ]
    repo = SqlPatientRepository()
    found = find_patient(repo, 1)
    results.append(found.family if found else "なし")
    results.append(store_patient(repo, patient))
    results.append(archive(ReadOnlyRepository(), patient))
    results.append(str(make_sql_repo().find(2)))
    results.append(str(make_repo_untyped().find(3)))
    results.append(str(make_repo().count()))
    patient.full_name = "山田 花子"
    results.append(patient.full_name)
    results.append(str(Patient.full_name))
    return results
