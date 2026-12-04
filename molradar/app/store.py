"""Хранилище приложения: папка отчётов и рабочая папка поиска.

  reports/<id>/входные файлы, радар.xlsx, допущения.xlsx, report.json, meta.json
  reports/_current_assumptions.xlsx — последние загруженные допущения (используются по умолчанию)
  reports/_незавершённые/ — папки запусков, прерванных сбоем
  import/, snapshots/, schedule.json, merges.json, logs/ — поиск и журнал
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from .. import log
from .report_service import ReportService
from .scan_service import ScanService


class Store(ReportService, ScanService):
    def __init__(self, root: Path, work: Path = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.work = Path(work) if work else self.root.parent   # срезы, import/, cache/, schedule.json
        self.lock = threading.Lock()
        self._init_scan()
        log.setup(self.work)
        try:
            self.recover()
            self.recover_snapshots()
        except Exception:                        # восстановление не должно мешать запуску программы
            log.event("recover.failed", "Не удалось проверить незавершённые запуски", level=logging.ERROR,
                      exc_info=True)

    def recover_snapshots(self) -> list:
        """Срезы без meta.json (поиск прерван отключением питания) откладываются в snapshots/_незавершённые/."""
        from ..fsutil import quarantine_incomplete
        snaps = Path(self.work) / "snapshots"
        moved = quarantine_incomplete(snaps)
        for p in moved:
            log.event("recover.snapshot", f"Незавершённый срез отложен: {p.name}", level=logging.WARNING,
                      path=str(p))
        return moved
