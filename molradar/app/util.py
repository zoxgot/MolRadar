"""Мелкие помощники приложения: имена файлов, даты, разбор загрузок."""
from __future__ import annotations

import base64
import datetime as dt
import os
import re
from pathlib import Path

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]
RID_RE = r"[\w\-]+"


def _safe_name(name: str) -> str:
    name = os.path.basename(name or "file.xlsx")
    name = re.sub(r"[^\w.\- ()]+", "_", name, flags=re.UNICODE).strip() or "file.xlsx"
    stem, ext = os.path.splitext(name)
    return stem[:100] + ext[:10]  # расширение сохраняется; 110 символов кириллицы < 255 байт


def _human_date(d: dt.datetime) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}, {d:%H:%M}"


def _unique(p: Path) -> Path:
    n, out = 1, p
    while out.exists():
        n += 1
        out = p.with_name(f"{p.stem}_{n}{p.suffix}")
    return out


def _b64(data, name: str) -> bytes:
    if not isinstance(data, str) or not data:
        raise ValueError(f"«{name}»: файл пустой или не передан.")
    try:
        return base64.b64decode(data, validate=True)
    except ValueError as e:
        raise ValueError(f"«{name}»: файл передан повреждённым.") from e


def valid_rid(rid) -> bool:
    return isinstance(rid, str) and re.fullmatch(RID_RE, rid) is not None
