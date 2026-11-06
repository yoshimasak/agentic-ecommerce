import pytest

from shop_knowledge.ids import edge_id, make_id, snapshot_name

SHA = "0123456789abcdef0123456789abcdef01234567"


def test_make_id_matches_codedoc_vectors():
    """codedoc の pipeline._make_id / _edge_id と同じ入力で計算し直した固定ベクトル（repo は agentic-ecommerce）。"""
    assert make_id("commit", "agentic-ecommerce", SHA, "") == "a_cb35084d5110f2d4"
    assert make_id("incident", "agentic-ecommerce", "issue-12", "") == "a_a641cf8a48ef9b68"
    assert make_id("pull_request", "agentic-ecommerce", "12", "") == "a_749cefa5e43c523f"
    assert make_id("method", "agentic-ecommerce@0123456789ab", "svc/api/tasks.py",
                   "CloudTasksEnqueuer.enqueue") == "a_84fb5346c42dd400"
    assert edge_id("IncidentFixedBy", "a_a641cf8a48ef9b68",
                   "a_749cefa5e43c523f") == "a_be5807f97f28818e"


def test_snapshot_name_first_12_chars_and_validation():
    assert snapshot_name("agentic-ecommerce", SHA) == "agentic-ecommerce@0123456789ab"
    assert snapshot_name("web", SHA) == "web@0123456789ab"
    for bad in (SHA[:12], SHA.upper(), SHA[:-1] + "g", SHA + "\n", SHA + "0", "", None):
        with pytest.raises(ValueError):
            snapshot_name("web", bad)
