import base64
from datetime import UTC, datetime

import httpx
import pytest
from evidence_fakes import (
    ALERT_URL,
    MERGED_AT,
    REPO,
    SHA,
    TRACE_ID,
    regression_raw,
    render,
    section,
    verify,
)

from sre_agent.evidence import parse_draft
from sre_agent.mcp import langfuse_basic
from sre_agent.tokens import ReaderToken
from sre_agent.verify import LiveVerifier, RefCheck, diff_values_json

LOGGING_PY = "shop/common/src/shop_common/logging.py"


def test_verify_marks_missing_line_unverified():
    raw = regression_raw()
    code = raw["evidence"]["code"][0]
    raw["evidence"]["code"] = [
        dict(code, line=300),
        code,
        dict(code, path="shop/common/src/shop_common/missing.py"),
    ]

    verified = verify(parse_draft(raw), lines={LOGGING_PY: 120})

    assert verified.checks[("code", 0)] == RefCheck(
        "code", 0, False, "", "line_out_of_range"
    )
    assert verified.checks[("code", 1)] == RefCheck(
        "code",
        1,
        True,
        "https://github.com/yoshimasak/agentic-ecommerce/blob/0123456789abcdef0123456789abcdef01234567/shop/common/src/shop_common/logging.py#L64",
        "",
    )
    assert verified.checks[("code", 2)] == RefCheck("code", 2, False, "", "not_found")
    assert verified.unverified_count == 2


def test_verify_each_kind_sets_urls():
    raw = regression_raw()
    raw["evidence"]["slos"].append(
        {"service": "shop-web", "slo_id": "latency", "summary_ja": "未知の SLO"}
    )

    verified = verify(parse_draft(raw))
    urls = {key: check.url for key, check in verified.checks.items()}

    log_url = (
        "https://console.cloud.google.com/logs/query;query=insertId%3D%22abc123%22;"
        "cursorTimestamp=2026-11-02T09:31:05.123456Z;duration=PT1H"
        "?project=demo-project"
    )
    assert urls[("log", 0)] == log_url
    assert urls[("trace", 0)] == (
        "http://localhost:3000/project/cymbal-shop/traces/4bf92f3577b34da6a3ce929d0e0e4736"
    )
    assert urls[("checkpoint", 0)] == (
        "https://console.cloud.google.com/firestore/databases/-default-/data/panel/"
        "lg_threads/conv-1/checkpoints/brain_7c1e__1ef9a?project=demo-project"
    )
    assert urls[("pr", 0)] == f"https://github.com/{REPO}/pull/7"
    assert urls[("hypothesis_pr", 0)] == f"https://github.com/{REPO}/pull/7"
    assert urls[("commit", 0)] == f"https://github.com/{REPO}/commit/{SHA}"
    assert urls[("hypothesis_commit", 0)] == f"https://github.com/{REPO}/commit/{SHA}"
    assert urls[("revision", 0)] == (
        "https://console.cloud.google.com/run/detail/asia-northeast1/shop-worker/"
        "revisions?project=demo-project"
    )
    assert urls[("alert", 0)] == ALERT_URL
    assert urls[("path_log", 1)] == log_url
    assert urls[("repro_checkpoint", 0)] == (
        "https://console.cloud.google.com/firestore/databases/-default-/data/panel/"
        "lg_threads/conv-1/checkpoints/root__1ef9a?project=demo-project"
    )
    # A known SLO is verified without a link; any other SLO is not found.
    assert verified.checks[("slo", 0)] == RefCheck("slo", 0, True, "", "")
    assert verified.checks[("slo", 1)] == RefCheck("slo", 1, False, "", "not_found")
    assert verified.unverified_count == 1
    assert verified.pulls[7].merged_at == MERGED_AT
    assert verified.state_diff is None


def test_check_errors_are_unverified_not_dropped():
    draft = parse_draft(regression_raw())
    all_checks = verify(draft).checks

    verified = verify(draft, raises={"trace_exists"})

    assert verified.checks[("trace", 0)] == RefCheck(
        "trace", 0, False, "", "check_failed"
    )
    assert verified.unverified_count == 1
    assert verified.checks.keys() == all_checks.keys()  # nothing dropped


def test_live_verifier_trace_uses_observations_v2():
    replies = iter(
        [
            httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "obs-1",
                            "traceId": TRACE_ID,
                            "type": "SPAN",
                            "startTime": "2026-11-02T09:31:05.000Z",
                        }
                    ],
                    "meta": {},
                },
            ),
            httpx.Response(200, json={"data": [], "meta": {}}),
            httpx.Response(404, json={"message": "Not found"}),
            httpx.Response(503, text="Service Unavailable"),
        ]
    )
    requests = []

    def handler(request):
        requests.append(request)
        return next(replies)

    live = LiveVerifier(
        ws=object(),
        github=object(),
        reader=ReaderToken("reader-token", datetime(2026, 11, 2, 10, 30, tzinfo=UTC)),
        langfuse_base="http://10.10.1.10:3000",
        langfuse_basic=langfuse_basic("pk-lf-test", "sk-lf-test"),
        firestore_reader=object(),
        deploys={},
        alerts=[],
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert live.trace_exists(TRACE_ID) is True
    assert live.trace_exists(TRACE_ID) is False
    assert live.trace_exists(TRACE_ID) is False
    with pytest.raises(httpx.HTTPStatusError):
        live.trace_exists(TRACE_ID)

    for request in requests:
        assert request.method == "GET"
        assert str(request.url.copy_with(query=None)) == (
            "http://10.10.1.10:3000/api/public/v2/observations"
        )
        assert dict(request.url.params) == {
            "traceId": TRACE_ID,
            "limit": "1",
            "fields": "core",
        }
        assert request.headers["Authorization"] == (
            "Basic " + base64.b64encode(b"pk-lf-test:sk-lf-test").decode()
        )


def test_state_diff_from_checkpoint_docs():
    raw = regression_raw()
    first_bad = raw["evidence"]["checkpoints"][0]
    raw["evidence"]["state_diff"] = {
        "last_good": dict(first_bad, checkpoint_id="1ef99"),
        "first_bad": first_bad,
    }
    docs = {
        ("conv-1", "brain:7c1e", "1ef99"): {
            "values_json": {"locale": '"ja"', "node_path": '["route"]'}
        },
        ("conv-1", "brain:7c1e", "1ef9a"): {
            "values_json": {"locale": "null", "node_path": '["route"]'}
        },
    }

    verified = verify(parse_draft(raw), checkpoint_docs=docs)

    assert verified.state_diff == [{"key": "locale", "before": '"ja"', "after": "null"}]
    assert verified.checks[("state_diff", 0)].verified
    assert verified.checks[("state_diff", 1)].verified
    # The package describes the values and never quotes them: state holds
    # conversation text.
    shown = section(render(verified).body, "### Firestore チェックポイント")
    assert "  - `locale`: 文字列（2 文字） → null" in shown.split("\n")
    assert '"ja"' not in shown
    # Keys missing on one side count as changed, and the result is sorted.
    assert diff_values_json({"b": "1", "a": "1"}, {"c": "3", "a": "2"}) == [
        {"key": "a", "before": "1", "after": "2"},
        {"key": "b", "before": "1", "after": None},
        {"key": "c", "before": None, "after": "3"},
    ]
    # Without both documents there is no diff.
    missing = verify(parse_draft(raw), checkpoint_docs={})
    assert missing.state_diff is None
    assert missing.checks[("state_diff", 0)].reason == "not_found"
