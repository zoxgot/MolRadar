"""Локальный журнал работы радара.

Файл: <папка данных>/logs/radar.log, по одной JSON-записи на строку:
  {"time": "...", "level": "ERROR", "run": "2026-12-04_101500", "event": "scan.failed", "msg": "...", ...}
Хранится 5 файлов по 2 МБ. Для аналитика в «msg» — понятная фраза, для разбора — поля и трассировка.
"""
from __future__ import annotations

import contextvars
import datetime as dt
import json
import logging
import logging.handlers
import uuid
from contextlib import contextmanager
from pathlib import Path

LOGGER_NAME = "molradar"
_run_id: contextvars.ContextVar = contextvars.ContextVar("molradar_run_id", default=None)
_configured: set = set()


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "time": dt.datetime.fromtimestamp(record.created).isoformat(timespec="seconds"),
            "level": record.levelname,
            "run": getattr(record, "run", None) or _run_id.get(),
            "event": getattr(record, "event", None),
            "msg": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if fields:
            out.update({k: v for k, v in fields.items() if k not in out})
        if record.exc_info:
            out["error"] = f"{record.exc_info[0].__name__}: {record.exc_info[1]}"
            out["trace"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False, default=str)


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def setup(work_dir) -> Path:
    """Включает запись журнала в work_dir/logs/radar.log. Повторный вызов с той же папкой ничего не делает."""
    d = Path(work_dir) / "logs"
    key = str(d.resolve())
    path = d / "radar.log"
    log = get_logger()
    if key in _configured:
        return path
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return path                      # журнал не должен мешать работе программы
    for old in [h for h in log.handlers if getattr(h, "_molradar", False)]:
        log.removeHandler(old)           # одна папка данных на процесс: старый журнал закрываем
        old.close()
    _configured.clear()
    h = logging.handlers.RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=4, encoding="utf-8",
                                             delay=True)
    h._molradar = True
    h.setFormatter(JsonFormatter())
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False
    _configured.add(key)
    return path


def new_run_id(prefix: str = "") -> str:
    return f"{prefix}{dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


@contextmanager
def run_context(run_id: str):
    token = _run_id.set(run_id)
    try:
        yield run_id
    finally:
        _run_id.reset(token)


def current_run() -> str:
    return _run_id.get()


def event(name: str, msg: str, level: int = logging.INFO, exc_info=None, **fields):
    get_logger().log(level, msg, exc_info=exc_info, extra={"event": name, "fields": fields})
