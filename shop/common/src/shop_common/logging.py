"""Cloud Logging 互換の 1 行 JSON 構造化ログ。

各サービスは起動時に :func:`configure_logging` を呼び、リクエスト処理中は
:func:`log_context` で ``request_id`` / ``order_id`` / ``trace`` などを束縛する。
出力される JSON は Cloud Run の stdout 取り込みでそのまま ``jsonPayload`` になり、
``severity`` と ``logging.googleapis.com/trace`` は Cloud Logging の特殊フィールドとして解釈される。
"""

import json
import logging
import os
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TextIO

_TRACE_KEY = "logging.googleapis.com/trace"
# W3C traceparent: version-traceid-spanid-flags
_TRACEPARENT = re.compile(
    r"[0-9a-f]{2}-(?!0{32})([0-9a-f]{32})-(?!0{16})[0-9a-f]{16}-[0-9a-f]{2}"
)
# Google レガシーヘッダー: TRACE_ID/SPAN_ID;o=OPTIONS
_CLOUD_TRACE_CONTEXT = re.compile(r"(?!0{32})([0-9a-f]{32})(?:/.*)?")
# LogRecord が標準で持つ属性。これ以外は ``extra=`` 由来とみなす。
_RECORD_ATTRS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
    "message",
    "asctime",
    "color_message",
}
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")

_fields: ContextVar[dict[str, Any]] = ContextVar("shop_log_fields")


class _StdoutHandler(logging.StreamHandler):
    """出力時点の ``sys.stdout`` に書き込むハンドラ（pytest のキャプチャにも追従する）。"""

    def __init__(self) -> None:
        logging.Handler.__init__(self)

    @property
    def stream(self) -> TextIO:
        return sys.stdout


class _JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self._static = {
            "service": service,
            "revision": os.environ.get("K_REVISION"),
            "sha": os.environ.get("SHOP_SHA"),
        }

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "severity": record.levelname,
            # 基底 Formatter がメッセージにトレースバックを連結する
            "message": super().format(record),
            **self._static,
        }
        extra = {k: v for k, v in vars(record).items() if k not in _RECORD_ATTRS}
        for key, value in {**_fields.get({}), **extra}.items():
            entry.setdefault(key, value)
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure_logging(service: str) -> None:
    """ルートロガーの INFO 以上を 1 行 JSON で stdout に出力する。

    uvicorn のロガーは自前ハンドラを外してルートへ伝播させるため、アクセスログも JSON になる。
    再呼び出し時は以前インストールしたハンドラのみ置き換える。
    """
    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, _StdoutHandler)]:
        root.removeHandler(handler)
    handler = _StdoutHandler()
    handler.setFormatter(_JsonFormatter(service))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for name in _UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        for uvicorn_handler in list(uvicorn_logger.handlers):
            uvicorn_logger.removeHandler(uvicorn_handler)
        uvicorn_logger.propagate = True


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    """ブロック内で出力される全ログ行に ``fields`` を付与する。

    ``trace`` は Cloud Logging の特殊キーに変換される。ネストしたブロックはマージされ、
    内側の値が優先される。``None`` は「未知」を意味するため付与しない。
    """
    known = {
        _TRACE_KEY if key == "trace" else key: value
        for key, value in fields.items()
        if value is not None
    }
    token = _fields.set({**_fields.get({}), **known})
    try:
        yield
    finally:
        _fields.reset(token)


def trace_id_from_headers(headers: Mapping[str, str]) -> str | None:
    """リクエストヘッダーから 32 桁 16 進のトレース ID を返す（無ければ ``None``）。"""
    by_name = {name.lower(): value for name, value in headers.items()}
    match = _TRACEPARENT.fullmatch(by_name.get("traceparent", ""))
    if match is None:
        match = _CLOUD_TRACE_CONTEXT.fullmatch(by_name.get("x-cloud-trace-context", ""))
    return match.group(1) if match else None


def trace_from_headers(headers: Mapping[str, str], project: str) -> str | None:
    """``projects/<project>/traces/<trace-id>`` 形式のトレース名を返す（無ければ ``None``）。"""
    trace_id = trace_id_from_headers(headers)
    return f"projects/{project}/traces/{trace_id}" if trace_id else None
