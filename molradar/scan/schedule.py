"""Еженедельный запуск поиска.

Расписание хранится в schedule.json рядом с отчётами: включено, день недели (0 = понедельник), время.
Пока приложение открыто, его проверяет фоновый поток раз в минуту. Пропущенный запуск (компьютер был
выключен) догоняется при следующем открытии: период = от конца прошлого поиска до вчера.
Когда приложение закрыто, запуск делает планировщик Windows («Включить еженедельный поиск.bat»): задача
запускается каждый час и ищет, только если по расписанию пора.
Если онлайн-источник был недоступен, конец периода (last_to) не сдвигается — следующий поиск захватит эти дни.

Неудачный поиск по расписанию повторяется не чаще раза в час и не больше MAX_FAILS раз за одну неделю
расписания (счётчик хранится в schedule.json, поэтому его видят и приложение, и задача планировщика Windows).
Поиск, остановленный кнопкой «Остановить поиск», считается выполненным для этой недели: сам он не перезапустится.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Optional

DEFAULT = {"enabled": False, "weekday": 0, "time": "08:00", "period_days": 7, "last_run": None, "last_to": None,
           "fail_slot": None, "fail_count": 0, "last_failure": None}
MAX_FAILS = 3
RETRY_AFTER = dt.timedelta(hours=1)
WEEKDAYS = ["каждый понедельник", "каждый вторник", "каждую среду", "каждый четверг", "каждую пятницу", "каждую субботу", "каждое воскресенье"]


def load(root: Path) -> dict:
    from ..fsutil import read_json
    d = read_json(Path(root) / "schedule.json", None)     # повреждённый файл сохраняется как .broken
    return {**DEFAULT, **d} if isinstance(d, dict) else dict(DEFAULT)


def save(root: Path, cfg: dict):
    # Атомарно: при сбое во время записи остаётся прежнее расписание, а не пустой файл
    # (пустой файл молча выключил бы еженедельный поиск)
    from ..fsutil import atomic_write_json
    atomic_write_json(Path(root) / "schedule.json", {**DEFAULT, **cfg}, indent=1)


def validate(cfg: dict) -> dict:
    """Проверяет значения из интерфейса. Возвращает исправленные поля или бросает ValueError."""
    t = str(cfg.get("time", ""))
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("Неверное время: нужно ЧЧ:ММ, например 08:00.")
    try:
        wd = int(cfg.get("weekday"))
        days = int(cfg.get("period_days", 7))
    except (TypeError, ValueError):
        raise ValueError("Неверный день недели или длина периода.")
    if not 0 <= wd <= 6:
        raise ValueError("Неверный день недели.")
    if not 1 <= days <= 366:
        raise ValueError("Длина периода — от 1 до 366 дней.")
    en = cfg.get("enabled")
    enabled = en if isinstance(en, bool) else str(en).strip().lower() in ("true", "1", "да", "yes")
    return {"time": f"{int(m.group(1)):02d}:{m.group(2)}", "weekday": wd, "period_days": days, "enabled": enabled}


def last_slot(cfg: dict, now: dt.datetime) -> dt.datetime:
    """Последний момент по расписанию, не позже now."""
    h, m = (int(x) for x in str(cfg.get("time", "08:00")).split(":"))
    day = now.date() - dt.timedelta(days=(now.weekday() - int(cfg.get("weekday", 0))) % 7)
    slot = dt.datetime.combine(day, dt.time(h, m))
    if slot > now:
        slot -= dt.timedelta(days=7)
    return slot


def _iso(v):
    try:
        return dt.datetime.fromisoformat(v) if v else None
    except (TypeError, ValueError):
        return None


def due(cfg: dict, now: dt.datetime) -> bool:
    if not cfg.get("enabled"):
        return False
    slot = last_slot(cfg, now)
    last = _iso(cfg.get("last_run"))
    if last is not None and last >= slot:
        return False
    if cfg.get("fail_slot") == slot.isoformat():
        if int(cfg.get("fail_count") or 0) >= MAX_FAILS:
            return False                         # три неудачи за эту неделю — ждём следующей
        lf = _iso(cfg.get("last_failure"))
        if lf is not None and now - lf < RETRY_AFTER:
            return False
    return True


def record_failure(root: Path, now: dt.datetime = None) -> dict:
    now = now or dt.datetime.now()
    cfg = load(root)
    slot = last_slot(cfg, now).isoformat()
    cfg["fail_count"] = (int(cfg.get("fail_count") or 0) + 1) if cfg.get("fail_slot") == slot else 1
    cfg["fail_slot"] = slot
    cfg["last_failure"] = now.isoformat(timespec="seconds")
    save(root, cfg)
    return cfg


def mark_done(root: Path, now: dt.datetime = None) -> dict:
    """Неделя расписания закрыта (поиск прошёл или его остановили вручную). last_to не трогаем."""
    now = now or dt.datetime.now()
    cfg = load(root)
    cfg["last_run"] = now.isoformat(timespec="seconds")
    cfg["fail_slot"], cfg["fail_count"], cfg["last_failure"] = None, 0, None
    save(root, cfg)
    return cfg


def period(cfg: dict, now: dt.datetime) -> tuple:
    """Период поиска: с дня после прошлого периода (или N дней назад) по вчера включительно."""
    to = (now.date() - dt.timedelta(days=1))
    days = int(cfg.get("period_days", 7))
    frm = to - dt.timedelta(days=days - 1)
    try:
        last_to = dt.date.fromisoformat(cfg["last_to"]) if cfg.get("last_to") else None
    except (TypeError, ValueError):
        last_to = None
    if last_to:
        if last_to < to:
            frm = min(frm, last_to + dt.timedelta(days=1))   # догнать пропущенные недели
    return frm.isoformat(), to.isoformat()


def describe(cfg: dict) -> str:
    if not cfg.get("enabled"):
        return "выключен"
    text = f"{WEEKDAYS[int(cfg['weekday'])]} в {cfg['time']}, период {cfg['period_days']} дн."
    if int(cfg.get("fail_count") or 0) >= MAX_FAILS:
        text += f"; на этой неделе {MAX_FAILS} попытки не удались — следующая попытка по расписанию через неделю"
    return text
