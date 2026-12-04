"""Замок поиска между процессами (приложение, второе окно, задача планировщика Windows)."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

SCAN_LOCK_STALE = dt.timedelta(minutes=20)    # замок без «пульса» дольше этого — от упавшего процесса
SCAN_MAX_DURATION = dt.timedelta(hours=3)     # дольше поиск не идёт: останавливается сам
STOP_FILE = "scan.stop"                       # просьба остановить поиск, идущий в другом процессе
LOCK_FILE = "scan.lock"


def _read_lock(lock: Path):
    try:
        parts = lock.read_text(encoding="utf-8").split()
    except OSError:
        return None
    pid = int(parts[0]) if parts and parts[0].isdigit() else None
    return {"pid": pid, "since": parts[1] if len(parts) > 1 else None}


def _pid_alive(pid) -> bool:
    if not pid:
        return True                      # неизвестно — решает «пульс»
    if pid == os.getpid():
        return True
    if os.name == "nt":                  # pragma: no cover - только Windows
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k.GetExitCodeProcess(h, ctypes.byref(code))
            k.CloseHandle(h)
            return bool(ok) and code.value == 259           # STILL_ACTIVE
        except Exception:
            return True
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _lock_is_stale(lock: Path, info: dict) -> bool:
    """Замок устарел, если процесса уже нет или он давно не обновлял «пульс»."""
    try:
        age = dt.datetime.now() - dt.datetime.fromtimestamp(lock.stat().st_mtime)
    except OSError:
        return True
    return age > SCAN_LOCK_STALE or not _pid_alive(info.get("pid"))


def acquire(work: Path) -> Path:
    """Создаёт work/scan.lock или бросает ValueError, если поиск уже идёт в живом процессе."""
    lock = Path(work) / LOCK_FILE
    Path(work).mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f"{os.getpid()} {dt.datetime.now().isoformat(timespec='seconds')}")
            return lock
        except FileExistsError:
            info = _read_lock(lock)
            if info is not None and not _lock_is_stale(lock, info):
                raise ValueError("Поиск уже идёт в другом окне или по расписанию. Дождитесь окончания "
                                 "или нажмите «Остановить поиск».")
            lock.unlink(missing_ok=True)       # замок остался от упавшего или закрытого процесса
    raise ValueError("Не удалось начать поиск: занят файл scan.lock в папке данных.")
