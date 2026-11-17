"""Small structured-logging helper (NFR)."""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import datetime, timezone


request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(
    level: str = "INFO",
    *,
    json_logs: bool = False,
    log_file: str | Path | None = None,
) -> None:
    """Configure stderr and an optional JSONL log file.

    ``log_file`` is deliberately explicit: a personal/local installation should
    not silently write user data to a shared location.  The web command creates
    the parent directory and passes ``.kontur/logs/kontur.jsonl`` by default.
    """

    formatter: logging.Formatter
    if json_logs:
        formatter = JsonFormatter()
    else:
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s"
        )
    handlers: list[logging.Handler] = []
    stream = logging.StreamHandler(sys.stderr)
    stream.addFilter(RequestIdFilter())
    stream.setFormatter(formatter)
    handlers.append(stream)
    if log_file:
        from pathlib import Path as _Path

        target = _Path(log_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(target, encoding="utf-8")
        file_handler.addFilter(RequestIdFilter())
        file_handler.setFormatter(JsonFormatter())
        handlers.append(file_handler)
    root = logging.getLogger()
    root.handlers[:] = handlers
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
