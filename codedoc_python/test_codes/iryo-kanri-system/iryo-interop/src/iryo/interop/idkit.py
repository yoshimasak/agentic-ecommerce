import six


def normalize_patient_id(raw: bytes | str) -> str:
    text = six.ensure_text(raw)
    return text.strip().upper()
