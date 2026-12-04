"""Отчёты: анализ загруженных таблиц, хранение, список, выгрузка Excel, удаление."""
from __future__ import annotations

import datetime as dt
import logging
import shutil
import traceback
from pathlib import Path

from .. import log
from ..fsutil import SCHEMA_VERSION, atomic_copy, atomic_write_json, quarantine_incomplete, read_json
from ..pipeline import run_radar
from ..serialize import result_to_dict
from ..summary import legacy_summary, primary_snapshot, write_card_sheet
from .util import MONTHS, _b64, _human_date, _safe_name, _unique, valid_rid

EXPORT_FILES = {"radar": "радар.xlsx", "assumptions": "допущения.xlsx", "model": "модель_расчёта.xlsx"}


def migrate_report(data: dict) -> dict:
    """Приводит report.json любой прежней версии к текущей схеме (только в памяти, файл не меняется)."""
    v = int((data.get("meta") or {}).get("schema_version") or data.get("schema_version") or 0)
    if v < 1:
        # Схема 0 (до версионирования): у молекул могло не быть готовой карточки
        for m in data.get("molecules", []):
            if not m.get("summary"):
                m["summary"] = legacy_summary(m)
    data["schema_version"] = SCHEMA_VERSION
    return data


class ReportService:
    """Часть Store, отвечающая за отчёты. Ожидает от Store: root, lock."""

    @property
    def current_assumptions(self) -> Path:
        return self.root / "_current_assumptions.xlsx"

    def recover(self) -> list:
        """После сбоя: папки отчётов без meta.json откладываются в reports/_незавершённые/."""
        moved = quarantine_incomplete(self.root)
        for p in moved:
            log.event("recover.report", f"Незавершённый отчёт отложен: {p.name}", level=logging.WARNING,
                      path=str(p))
        return moved

    def _new_folder(self, now: dt.datetime) -> Path:
        with self.lock:
            rid = now.strftime("%Y-%m-%d_%H%M%S")
            folder = self.root / rid
            n = 1
            while folder.exists():
                n += 1
                folder = self.root / f"{rid}_{n}"
            (folder / "входные").mkdir(parents=True)
        return folder

    def _save(self, folder: Path, now: dt.datetime, data: dict, paths: list, used_assumptions: str,
              kind: str = "manual", extra: dict = None, run: dict = None) -> dict:
        iso = now.isocalendar()
        week_start = now - dt.timedelta(days=now.weekday())
        week_end = week_start + dt.timedelta(days=6)
        computed = sum(1 for m in data["molecules"] if m["econ"])
        best = next((m for m in data["molecules"] if m["econ"]), None)
        if kind == "scan" and data.get("scan", {}).get("release", {}).get("top"):
            top = data["scan"]["release"]["top"][0]
            best = next((m for m in data["molecules"] if m["key"] == top), best)
        meta = {
            "id": folder.name, "created": now.isoformat(timespec="seconds"), "created_human": _human_date(now),
            "week": iso[1], "year": iso[0], "kind": kind,
            "week_label": f"Неделя {iso[1]}: {week_start.day} {MONTHS[week_start.month - 1]} – "
                          f"{week_end.day} {MONTHS[week_end.month - 1]} {week_end.year}",
            "files": [Path(p).name for p in paths], "molecules": len(data["molecules"]), "computed": computed,
            "leader": best["name"] if best else None, "assumptions": used_assumptions,
            "schema_version": SCHEMA_VERSION, **(extra or {}),
        }
        if run:
            meta["run"] = run
        data["meta"] = meta
        data["schema_version"] = SCHEMA_VERSION
        # Порядок важен: meta.json — признак готового отчёта, поэтому пишется последним
        atomic_write_json(folder / "report.json", data, default=str)
        atomic_write_json(folder / "meta.json", meta, indent=1, default=str)
        return meta

    def list(self):
        out = []
        for d in sorted(self.root.iterdir(), reverse=True):
            meta = d / "meta.json"
            if d.is_dir() and meta.exists():
                m = read_json(meta, None)
                if isinstance(m, dict):
                    out.append(m)
        return out

    def get(self, rid: str):
        if not valid_rid(rid):
            return None
        p = self.root / rid / "report.json"
        if not p.exists():
            return None
        data = read_json(p, None)
        if not isinstance(data, dict):
            log.event("report.broken", f"Файл отчёта {rid} повреждён", level=logging.ERROR, report=rid)
            return None
        # Старые сохранённые отчёты остаются доступными без повторного анализа.
        data = migrate_report(data)
        primary = primary_snapshot(data)
        data["primary_candidate_key"] = primary.get("key") if primary else None
        if primary and (data.get("scan") or {}).get("release", {}).get("top", [])[:1] == [primary["key"]]:
            primary["summary"]["selection_kind"] = "scan"
        return data

    def export_excel(self, rid: str, kind: str = "radar", candidate: str = None) -> bytes:
        """Один экспорт для браузера и штатного Windows-окна.

        Первый лист — карточка лидера; выбранный другой кандидат добавляется вторым.
        Сохранённый исходный отчёт не меняется. Никаких повторных расчётов.
        """
        import io
        import openpyxl
        if not valid_rid(rid):
            raise FileNotFoundError("Отчёт не найден")
        if kind not in EXPORT_FILES:
            raise ValueError("Неизвестный тип выгрузки")
        path = self.root / rid / EXPORT_FILES[kind]
        if not path.is_file():
            raise FileNotFoundError("Файл отчёта не найден. Повторите анализ.")
        if kind in ("assumptions", "model"):
            return path.read_bytes()
        data = self.get(rid)
        if data is None:
            raise FileNotFoundError("Данные отчёта не найдены")
        primary = primary_snapshot(data)
        selected = None
        if candidate:
            selected = next((m for m in data.get("molecules", []) if m.get("key") == candidate), None)
            if selected is None:
                raise ValueError("Выбранный кандидат отсутствует в отчёте")
        # Читаем книгу из памяти: оригинал, включая листы сканирования, не перезаписываем.
        raw = path.read_bytes()
        wb = openpyxl.load_workbook(io.BytesIO(raw))
        if (not wb.sheetnames or wb.sheetnames[0] != "Карточка препарата"
                or (primary and wb["Карточка препарата"]["A2"].value != primary["name"])):
            write_card_sheet(wb, primary["summary"] if primary else None)
        if selected and (not primary or selected["key"] != primary["key"]):
            write_card_sheet(wb, selected["summary"], "Выбранный кандидат", index=1, primary=False)
        wb.active = 0
        out = io.BytesIO()
        wb.save(out)
        wb.close()
        return out.getvalue()

    def analyze(self, payload: dict) -> dict:
        from .. import passport
        files = payload.get("files") or []
        if not files:
            raise ValueError("Добавьте хотя бы один файл с молекулами (.xlsx или .csv).")
        now = dt.datetime.now()
        folder = self._new_folder(now)
        rid = folder.name
        inputs = folder / "входные"
        paths = []
        assumptions = None
        used_assumptions = "встроенные (профиль «Изварино Фарма»)"
        a = payload.get("assumptions")
        with log.run_context(log.new_run_id("analyze-")):
            try:
                for f in files:
                    name = _safe_name(f.get("name"))
                    if not name.lower().endswith((".xlsx", ".xlsm", ".csv")):
                        raise ValueError(f"«{name}» — не Excel- и не CSV-файл. Нужны файлы .xlsx или .csv.")
                    p = _unique(inputs / name)            # два файла с одним именем не затирают друг друга
                    p.write_bytes(_b64(f.get("data"), name))
                    paths.append(str(p))
                if a:
                    name = _safe_name(a.get("name"))
                    if not name.lower().endswith((".xlsx", ".xlsm")):
                        raise ValueError(f"«{name}» — файл допущений должен быть в формате .xlsx.")
                    p = inputs / ("допущения_" + name)
                    p.write_bytes(_b64(a.get("data"), name))
                    assumptions = str(p)
                    used_assumptions = f"загружены: {a.get('name')}"
                elif self.current_assumptions.exists():
                    assumptions = str(self.current_assumptions)
                    used_assumptions = "сохранённые ранее"
            except Exception as e:
                shutil.rmtree(folder, ignore_errors=True)
                log.event("analyze.rejected", f"Файлы не приняты: {e}", level=logging.WARNING)
                raise
            log.event("analyze.started", f"Анализ {len(paths)} файл(ов)", report=rid,
                      files=[Path(p).name for p in paths])
            try:
                run = passport.build(log.current_run(), inputs=paths, assumptions=assumptions)
                res = run_radar(paths, assumptions)
                run["settings"] = getattr(res, "settings", None)
                res.to_excel(str(folder / "радар.xlsx"))
                res.assumptions_template(str(folder / "допущения.xlsx"))
                res.formula_model(str(folder / "модель_расчёта.xlsx"))
                data = result_to_dict(res)
            except Exception as e:  # отчёт не создаём, папку убираем
                shutil.rmtree(folder, ignore_errors=True)
                traceback.print_exc()
                log.event("analyze.failed", f"Не удалось прочитать таблицы: {e}", level=logging.ERROR,
                          exc_info=True, report=rid)
                raise ValueError(f"Не удалось прочитать таблицы: {e}") from e
            if a:
                # Запоминаем допущения только после успешного расчёта: иначе испорченный файл
                # ломал бы все следующие анализы и поиски.
                atomic_copy(assumptions, self.current_assumptions)
            meta = self._save(folder, now, data, paths, used_assumptions, run=run)
            log.event("analyze.done", f"Отчёт готов: {rid}", report=rid, molecules=meta["molecules"],
                      computed=meta["computed"])
            return meta

    def delete(self, rid: str) -> bool:
        p = self.root / rid if valid_rid(rid) else None
        if p is not None and p.is_dir() and (p / "meta.json").exists():
            shutil.rmtree(p)
            log.event("report.deleted", f"Отчёт удалён: {rid}", report=rid)
            return True
        return False
