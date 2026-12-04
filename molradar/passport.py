"""Паспорт запуска: всё, что нужно, чтобы через полгода понять, чем посчитан отчёт, и воспроизвести его.

Записывается в meta.json отчёта (поле "run") и в meta.json среза поиска.
"""
from __future__ import annotations

import datetime as dt
import platform
import sys
from pathlib import Path

from . import __version__
from .fsutil import SCHEMA_VERSION, sha256_file


def file_entry(path) -> dict:
    p = Path(path)
    try:
        return {"name": p.name, "size": p.stat().st_size, "sha256": sha256_file(p)}
    except OSError as e:
        return {"name": p.name, "error": str(e)}


def build(run_id: str, inputs=(), assumptions=None, settings: dict = None, **extra) -> dict:
    out = {
        "run_id": run_id,
        "app_version": __version__,
        "schema_version": SCHEMA_VERSION,
        "python": platform.python_version(),
        "platform": platform.platform(terse=True),
        "frozen": bool(getattr(sys, "frozen", False)),          # запуск из .exe
        "started": dt.datetime.now().isoformat(timespec="seconds"),
        "inputs": [file_entry(p) for p in inputs],
        "assumptions": file_entry(assumptions) if assumptions else None,
    }
    if settings:
        out["settings"] = settings
    out.update(extra)
    return out
