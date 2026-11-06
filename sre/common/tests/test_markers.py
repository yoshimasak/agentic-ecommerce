import re
from datetime import UTC, datetime

from sre_common.markers import (
    BRANCH_PREFIX,
    AGENT_MARKER,
    branch_for,
    incident_from_branch,
    marker,
    new_incident_id,
)


def test_marker_and_branch_roundtrip():
    incident_id = "inc-20261102-093000-a1b2c3"

    # Marker format
    m = marker(incident_id, "package")
    assert m == "<!-- sre-agent incident=inc-20261102-093000-a1b2c3 kind=package -->"
    assert m.startswith(AGENT_MARKER)

    # Branch round-trip
    branch = branch_for(incident_id)
    assert branch == f"{BRANCH_PREFIX}{incident_id}"
    assert incident_from_branch(branch) == incident_id

    # Non-SRE Agent branches return None
    assert incident_from_branch("feature/x") is None
    assert incident_from_branch("sre-agent/../main") is None


def test_new_incident_id_format():
    now = datetime(2026, 11, 2, 9, 30, 12, tzinfo=UTC)
    incident_id = new_incident_id(now)
    assert re.match(r"^inc-20261102-093012-[0-9a-f]{6}$", incident_id)
