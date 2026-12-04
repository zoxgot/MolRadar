"""Поиск молекул из приложения: запуск, остановка, замок между процессами, расписание."""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import shutil
import threading
import traceback
from pathlib import Path

from .. import log
from ..fsutil import atomic_save_workbook, atomic_write_json, read_json
from ..scan.http import ScanCancelled
from ..serialize import result_to_dict
from ..summary import primary_snapshot, write_card_sheet
from . import locks
from .locks import SCAN_MAX_DURATION, STOP_FILE, _lock_is_stale, _read_lock


class ScanService:
    """Часть Store, отвечающая за поиск. Ожидает от Store: work, root, current_assumptions,
    _new_folder(), _save()."""

    def _init_scan(self):
        self.scan_state = {"running": False, "step": "", "error": None, "report": None, "started": None,
                           "stopping": False, "cancelled": False}
        self._scan_lock = threading.Lock()
        self._cancel = threading.Event()
        self._lock_path = None                   # scan.lock этого процесса, пока идёт поиск
        self._deadline = None

    # ------------------------------------------------------------ состояние
    def scan_status(self) -> dict:
        from ..scan import schedule
        from ..scan.runner import work_dirs
        d = work_dirs(self.work)
        cfg = schedule.load(self.work)
        return {**self.scan_state, "schedule": {**cfg, "text": schedule.describe(cfg)},
                "import_dir": str(d["import"]), "snapshots_dir": str(d["snapshots"]),
                "external": None if self.scan_state["running"] else self.external_scan()}

    # ------------------------------------------------------------ остановка
    def external_scan(self):
        """Поиск, который идёт в другом процессе (задача планировщика Windows, второе окно)."""
        lock = Path(self.work) / locks.LOCK_FILE
        info = _read_lock(lock)
        if info is None or _lock_is_stale(lock, info):
            return None
        return {"pid": info.get("pid"), "since": info.get("since"),
                "stopping": (Path(self.work) / STOP_FILE).exists()}

    def cancel_scan(self) -> dict:
        """«Остановить поиск»: свой поиск прерывается в течение нескольких секунд (текущий запрос к сайту
        дожидается ответа не дольше таймаута); чужому процессу оставляется файл scan.stop."""
        if self.scan_state["running"]:
            self._cancel.set()
            self.scan_state.update(stopping=True, step="Останавливаю поиск…")
            log.event("scan.stop_requested", "Аналитик остановил поиск")
        elif self.external_scan():
            (Path(self.work) / STOP_FILE).write_text(dt.datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
            log.event("scan.stop_requested", "Отправлена команда остановки поиску в другом процессе")
        else:
            # Ничего не идёт: убираем замок, оставшийся от аварийно закрытого процесса, чтобы новый поиск запускался
            (Path(self.work) / locks.LOCK_FILE).unlink(missing_ok=True)
            (Path(self.work) / STOP_FILE).unlink(missing_ok=True)
        return self.scan_status()

    def _check_cancel(self):
        if self._cancel.is_set():
            raise ScanCancelled("Поиск остановлен.")
        if (Path(self.work) / STOP_FILE).exists():
            raise ScanCancelled("Поиск остановлен из другого окна или файлом «Остановить поиск».")
        if self._deadline and dt.datetime.now() > self._deadline:
            raise ScanCancelled(f"Поиск остановлен: идёт дольше {int(SCAN_MAX_DURATION.total_seconds() // 3600)} ч.")
        if self._lock_path is not None:          # «пульс»: живой поиск обновляет время замка
            try:
                os.utime(self._lock_path, None)
            except OSError:
                pass

    def _progress(self, msg):
        self._check_cancel()
        if msg:
            self.scan_state["step"] = msg
            log.event("scan.step", msg, level=logging.DEBUG)

    # ------------------------------------------------------------ запуск
    def start_scan(self, date_from: str, date_to: str, trigger: str = "вручную", wait: bool = False):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_from or "") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_to or ""):
            raise ValueError("Укажите период в формате ГГГГ-ММ-ДД.")
        if date_from > date_to:
            raise ValueError("Начало периода позже конца.")
        if not self._scan_lock.acquire(blocking=False):
            raise ValueError("Поиск уже идёт: дождитесь окончания.")
        self._cancel.clear()
        self.scan_state.update(running=True, step="Начинаю поиск…", error=None, report=None, stopping=False,
                               cancelled=False, started=dt.datetime.now().isoformat(timespec="seconds"),
                               trigger=trigger, period=[date_from, date_to])

        def job():
            try:
                meta = self.scan(date_from, date_to, trigger)
                self.scan_state.update(report=meta["id"], step="Готово")
            except ScanCancelled as e:
                self.scan_state.update(step=str(e), cancelled=True)
            except Exception as e:  # отчёт об ошибке виден в интерфейсе
                traceback.print_exc()
                self.scan_state.update(error=str(e), step="Ошибка")
            finally:
                self.scan_state.update(running=False, stopping=False)
                self._scan_lock.release()
        if wait:
            job()
        else:
            threading.Thread(target=job, daemon=True).start()
        return self.scan_state

    def _acquire_file_lock(self) -> Path:
        """Замок между процессами: приложение и планировщик Windows не должны искать одновременно."""
        return locks.acquire(Path(self.work))

    def scan(self, date_from: str, date_to: str, trigger: str = "вручную", http=None, reuse=None) -> dict:
        from ..scan import schedule
        run_id = log.new_run_id("scan-")
        with log.run_context(run_id):
            lock = self._acquire_file_lock()
            (Path(self.work) / STOP_FILE).unlink(missing_ok=True)     # старая просьба остановиться не касается нового
            self._lock_path, self._deadline = lock, dt.datetime.now() + SCAN_MAX_DURATION
            log.event("scan.started", f"Поиск начат: {date_from} – {date_to} ({trigger})",
                      period=[date_from, date_to], trigger=trigger, reuse=str(reuse) if reuse else None)
            try:
                meta = self._scan(date_from, date_to, trigger, http, reuse)
            except ScanCancelled as e:
                log.event("scan.cancelled", str(e), level=logging.WARNING)
                if not reuse:
                    schedule.mark_done(self.work)    # остановленный поиск не перезапускается сам на этой неделе
                raise
            except Exception as e:
                log.event("scan.failed", f"Поиск завершился ошибкой: {e}", level=logging.ERROR, exc_info=True)
                if trigger == "по расписанию":
                    schedule.record_failure(self.work)
                raise
            finally:
                self._lock_path = self._deadline = None
                lock.unlink(missing_ok=True)
                (Path(self.work) / STOP_FILE).unlink(missing_ok=True)
            log.event("scan.done", f"Поиск завершён: отчёт {meta['id']}", report=meta["id"],
                      sources={k: v.get("status") for k, v in (meta.get("sources") or {}).items()})
            return meta

    def _scan(self, date_from: str, date_to: str, trigger: str, http, reuse) -> dict:
        from .. import passport
        from ..scan import schedule
        from ..scan.report import add_scan_sheets
        from ..scan.runner import ONLINE, run_scan
        now = dt.datetime.now()
        folder = self._new_folder(now)
        assumptions = str(self.current_assumptions) if self.current_assumptions.exists() else None
        try:
            from ..assumptions import DEFAULT_SETTINGS
            res, scan = run_scan(self.work, date_from, date_to, folder, assumptions=assumptions, http=http, reuse=reuse,
                                 progress=self._progress,
                                 max_candidates=int(DEFAULT_SETTINGS["scan_max_candidates"][0]))
            self._check_cancel()
            res.to_excel(str(folder / "радар.xlsx"))
            add_scan_sheets(str(folder / "радар.xlsx"), scan)
            res.assumptions_template(str(folder / "допущения.xlsx"))
            res.formula_model(str(folder / "модель_расчёта.xlsx"))
            data = result_to_dict(res)
            data["scan"] = scan
            # Карточка выпуска использует существующий приоритет, а не произвольное первое имя.
            primary = primary_snapshot(data)
            data["primary_candidate_key"] = primary.get("key") if primary else None
            if primary and scan.get("release", {}).get("top") and primary["key"] == scan["release"]["top"][0]:
                primary["summary"]["selection_kind"] = "scan"
            import openpyxl
            report_path = folder / "радар.xlsx"
            wb = openpyxl.load_workbook(report_path)
            write_card_sheet(wb, primary["summary"] if primary else None)
            wb.active = 0
            atomic_save_workbook(wb, report_path)
            wb.close()
            found = folder / "входные" / "найдено_радаром.xlsx"
            run = passport.build(log.current_run() or folder.name, inputs=[found], assumptions=assumptions,
                                 settings=getattr(res, "settings", None), snapshot=scan.get("snapshot"),
                                 period=[scan["from"], scan["to"]])
            meta = self._save(folder, now, data, [found],
                              "сохранённые ранее" if assumptions else "встроенные (профиль «Изварино Фарма»)",
                              kind="scan", extra={"period": [scan["from"], scan["to"]], "trigger": trigger,
                                                  "snapshot": scan["snapshot"], "sources": scan.get("sources")},
                              run=run)
        except Exception:
            # meta.json пишется последним: без него папки нет в списке, поэтому убираем её целиком
            shutil.rmtree(folder, ignore_errors=True)
            raise
        if not reuse:
            cfg = schedule.mark_done(self.work, now)
            # Конец периода сдвигается, только если все онлайн-источники ответили: иначе следующий поиск
            # снова захватит эти дни и данные недоступного источника не потеряются.
            online_ok = all(scan["sources"].get(code, {}).get("status") == "ok" for code in ONLINE)
            if online_ok and (not cfg.get("last_to") or scan["to"] > cfg["last_to"]):
                cfg["last_to"] = scan["to"]
            schedule.save(self.work, cfg)
        return meta

    # ------------------------------------------------------------ дубли
    def merge(self, a: str, b: str, action: str):
        p = self.work / "merges.json"
        m = read_json(p, None)
        if not isinstance(m, dict):
            m = {"confirmed": [], "rejected": []}
        m.setdefault("confirmed", [])
        m.setdefault("rejected", [])
        key = "confirmed" if action == "confirm" else "rejected"
        if [a, b] not in m[key] and [b, a] not in m[key]:
            m[key].append([a, b])
        atomic_write_json(p, m, indent=1)
        log.event("merge", f"Дубли {'объединены' if key == 'confirmed' else 'разделены'}: {a} / {b}")
        return m

    # ------------------------------------------------------------ расписание
    def scheduler_tick(self, now: dt.datetime = None):
        from ..scan import schedule
        now = now or dt.datetime.now()
        cfg = schedule.load(self.work)
        # Повторы после неудачи (не чаще раза в час, не больше 3 за неделю) решает schedule.due
        if schedule.due(cfg, now) and not self.scan_state["running"] and not self.external_scan():
            a, b = schedule.period(cfg, now)
            try:
                self.start_scan(a, b, trigger="по расписанию")
            except ValueError:
                pass

    def start_scheduler(self):
        def loop():
            import time
            while True:
                try:
                    self.scheduler_tick()
                except Exception:
                    traceback.print_exc()
                    log.event("scheduler.failed", "Ошибка проверки расписания", level=logging.ERROR,
                              exc_info=True)
                time.sleep(60)
        threading.Thread(target=loop, daemon=True).start()
