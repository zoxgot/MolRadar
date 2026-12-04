"""Датированные срезы: всё, что загрузил поиск, лежит на диске и позволяет пересчитать отчёт без сети.

  snapshots/<YYYY-MM-DD_HHMMSS>/
    meta.json              период, время, состояние каждого источника
    raw/<источник>/NNNN.json|.bin   сырые ответы + .meta.json (url, время, код, sha256)
    trials.json, events.json, approvals.json   разобранные записи
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from ..fsutil import atomic_write_bytes, atomic_write_json
from .model import to_dict


class Snapshot:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        (self.folder / "raw").mkdir(parents=True, exist_ok=True)
        self._n: dict = {}

    @property
    def id(self) -> str:
        return self.folder.name

    def save_raw(self, source: str, resp, ext: str = "json") -> str:
        d = self.folder / "raw" / source
        d.mkdir(parents=True, exist_ok=True)
        self._n[source] = self._n.get(source, 0) + 1
        name = f"{self._n[source]:04d}.{ext}"
        atomic_write_bytes(d / name, resp.body)
        atomic_write_json(d / (name + ".meta.json"),
                          {"url": resp.url, "status": resp.status, "retrieved_at": resp.retrieved_at,
                           "sha256": resp.sha256}, indent=1)
        return f"raw/{source}/{name}"

    def raw_files(self, source: str) -> list:
        d = self.folder / "raw" / source
        if not d.exists():
            return []
        out = []
        for p in sorted(d.iterdir()):
            if p.name.endswith(".meta.json") or p.name.startswith(".") or p.name.endswith(".broken"):
                continue                      # служебные: описания, временные файлы от прерванной записи
            mp = d / (p.name + ".meta.json")
            if not mp.exists():
                continue                      # ответ без описания: запись прервалась, в разбор не берём
            meta = json.loads(mp.read_text(encoding="utf-8"))
            out.append((p, meta))
        return out

    def write(self, name: str, obj):
        if isinstance(obj, list):
            obj = [to_dict(x) if hasattr(x, "__dataclass_fields__") else x for x in obj]
        atomic_write_json(self.folder / name, obj, indent=1, default=str)

    def read(self, name: str, default=None):
        p = self.folder / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def snapshots_dir(root: Path) -> Path:
    d = Path(root) / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def previous_snapshot(root: Path, before: str) -> Optional[Snapshot]:
    """Последний завершённый срез раньше данного (по имени папки = времени запуска)."""
    d = snapshots_dir(root)
    names = sorted(n for n in os.listdir(d) if n < before and (d / n / "meta.json").exists())
    return Snapshot(d / names[-1]) if names else None
