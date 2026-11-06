"""Cloud Monitoring のアラート通知ペイロードを合成する（デモ用 Fast-Forward）。

本番では Cloud Monitoring が 5xx 率などの集計（最短でも 1〜5 分）を経て Pub/Sub 経由で
sre-intake にアラートを届ける。デモではバースト送信で「本物のエラーログ」を生成した直後に、
同じスキーマ（notification channel version 1.2）のペイロードを sre-intake へ直接 Push して
集計待ちをスキップする。``sre-intake`` 側はどちらの経路でも同じコードで処理する。
"""

import base64
import json
import time
from typing import Any, Literal
from uuid import uuid4

Signal = Literal["http_5xx", "payment_latency", "duplicate_charge", "loyalty_points_zero"]

_SIGNAL_META: dict[str, dict[str, Any]] = {
    "http_5xx": {
        "policy": "cymbal-shop-http-5xx",
        "summary": "[Cymbal Store] shop-api 5xx エラー増加",
        "condition": "5xx errors > 5",
        "metric_type": "run.googleapis.com/request_count",
        "metric_display": "Request Count",
        "metric_labels": {"response_code_class": "5xx"},
        "threshold": 5,
        "severity": "ERROR",
    },
    "payment_latency": {
        "policy": "cymbal-shop-payment-latency",
        "summary": "[Cymbal Store] 決済ワーカーの処理遅延とリトライ増加",
        "condition": "worker p95 latency > 10s",
        "metric_type": "run.googleapis.com/request_latencies",
        "metric_display": "Request Latency",
        "metric_labels": {},
        "threshold": 10000,
        "severity": "WARNING",
    },
    "duplicate_charge": {
        "policy": "cymbal-shop-duplicate-charge",
        "summary": "[Cymbal Store] 二重決済の検知（duplicate_charge_detected）",
        "condition": "log entries > 0",
        "metric_type": "logging.googleapis.com/user/duplicate_charge_detected",
        "metric_display": "Duplicate charge log entries",
        "metric_labels": {},
        "threshold": 0,
        "severity": "CRITICAL",
    },
    "loyalty_points_zero": {
        "policy": "cymbal-shop-loyalty-points-zero",
        "summary": "[Cymbal Store] VIP 会員の獲得ポイントが 0 になる注文が急増（顧客問い合わせ経由）",
        "condition": "zero-point VIP orders > 3",
        "metric_type": "logging.googleapis.com/user/order_accepted_zero_points",
        "metric_display": "VIP orders with earned_points = 0",
        "metric_labels": {},
        "threshold": 3,
        "severity": "WARNING",
    },
}


def build_monitoring_alert(
    *,
    signal: Signal,
    project_id: str,
    service_name: str,
    revision_name: str,
    observed_value: float,
    region: str = "asia-northeast1",
    state: Literal["open", "closed"] = "open",
    documentation: str = "",
) -> dict[str, Any]:
    """Cloud Monitoring の通知チャネル（Pub/Sub / Webhook）と同じ形のアラート JSON を返す。"""
    meta = _SIGNAL_META[signal]
    now = int(time.time())
    incident_id = f"0.{uuid4().hex[:12]}"
    policy = meta["policy"]
    resource_name = (
        f"{revision_name} projects/{project_id}/regions/{region}/services/{service_name}/revisions/{revision_name}"
    )
    return {
        "incident": {
            "incident_id": incident_id,
            "resource_id": "",
            "resource_name": resource_name,
            "resource_type_display_name": "Cloud Run Revision",
            "started_at": now,
            "ended_at": now if state == "closed" else None,
            "state": state,
            "summary": meta["summary"],
            "apigee_url": "",
            "url": f"https://console.cloud.google.com/monitoring/alerting/incidents/{incident_id}?project={project_id}",
            "policy_name": policy,
            "policy_user_labels": {"system": "cymbal-shop", "signal": signal},
            "documentation": {
                "content": documentation or "service_name / revision_name ラベルと構造化ログ（request_id, order_id）を確認してください。",
                "mime_type": "text/markdown",
                "subject": meta["summary"],
            },
            "condition_name": meta["condition"],
            "condition": {
                "name": f"projects/{project_id}/alertPolicies/{policy}/conditions/1",
                "displayName": meta["condition"],
                "conditionThreshold": {
                    "filter": (
                        f'metric.type="{meta["metric_type"]}" AND resource.type="cloud_run_revision" '
                        f'AND resource.labels.service_name="{service_name}"'
                    ),
                    "aggregations": [
                        {
                            "alignmentPeriod": "60s",
                            "perSeriesAligner": "ALIGN_DELTA",
                            "crossSeriesReducer": "REDUCE_SUM",
                            "groupByFields": ["resource.label.service_name"],
                        }
                    ],
                    "comparison": "COMPARISON_GT",
                    "thresholdValue": meta["threshold"],
                    "duration": "0s",
                },
            },
            "threshold_value": str(meta["threshold"]),
            "observed_value": str(observed_value),
            "severity": meta["severity"],
            "metric": {
                "type": meta["metric_type"],
                "displayName": meta["metric_display"],
                "labels": dict(meta["metric_labels"]),
            },
            "resource": {
                "type": "cloud_run_revision",
                "labels": {
                    "service_name": service_name,
                    "revision_name": revision_name,
                    "location": region,
                    "project_id": project_id,
                    "configuration_name": service_name,
                },
            },
            "metadata": {
                "system_labels": {},
                "user_labels": {"system": "cymbal-shop", "signal": signal},
            },
        },
        "version": "1.2",
    }


def wrap_as_pubsub_push(alert: dict[str, Any], subscription: str = "projects/demo/subscriptions/sre-alerts") -> dict[str, Any]:
    """Pub/Sub push サブスクリプションが sre-intake ``POST /alerts/pubsub`` に届ける封筒形式に包む。"""
    data = base64.b64encode(json.dumps(alert, ensure_ascii=False).encode()).decode()
    return {
        "message": {
            "data": data,
            "messageId": uuid4().hex,
            "publishTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "attributes": {},
        },
        "subscription": subscription,
    }
