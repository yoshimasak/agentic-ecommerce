from iryo.data.repository import Repository, SqlPatientRepository


def make_repo() -> Repository:
    return SqlPatientRepository()


def make_sql_repo() -> SqlPatientRepository:
    return SqlPatientRepository()


def make_repo_untyped():
    return SqlPatientRepository()
