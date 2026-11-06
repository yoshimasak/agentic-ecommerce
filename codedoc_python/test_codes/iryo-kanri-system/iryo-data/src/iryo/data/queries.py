from iryo.data.repository import SqlPatientRepository
from iryo.domain.entity import Patient


def family_names(repo: SqlPatientRepository) -> list[str]:
    names = []
    for key in sorted(repo.rows):
        patient = repo.find(key)
        if patient is not None:
            names.append(patient.family)
    return names


def find_by_family(repo: SqlPatientRepository, family: str) -> list[Patient]:
    found = []
    for patient in repo.rows.values():
        if patient.family == family:
            found.append(patient)
    return found


def count_by_initial(repo: SqlPatientRepository) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in family_names(repo):
        counts[name[0]] = counts.get(name[0], 0) + 1
    return counts
