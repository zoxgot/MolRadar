"""Локальное приложение «Радар молекул».

Запуск:  python -m molradar.app            (откроется браузер)
         python -m molradar.app --dir D:/радар --port 8765 --no-browser

Работает только на этом компьютере (адрес 127.0.0.1). Нужен лишь openpyxl.
Данные хранятся там же, где у .exe и у поиска по расписанию: «Документы/Радар молекул»
(или папка из переменной MOLRADAR_DATA). Устройство папки — в store.py.

Модули приложения:
  routes.py          HTTP: проверка источника запроса и маршруты
  store.py           Store = отчёты + поиск, восстановление после сбоя при запуске
  report_service.py  анализ таблиц, список, выгрузка, удаление отчётов
  scan_service.py    поиск: запуск, остановка, замок между процессами, расписание
  locks.py           файл-замок scan.lock
  util.py            имена файлов, даты
"""
from __future__ import annotations

import argparse
import shutil
import socket
import threading
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path

from .. import log
from ..fsutil import atomic_write_text
# Прежние имена остаются доступными отсюда: на них ссылаются desktop.py, cli.py и тесты
from .locks import SCAN_LOCK_STALE, SCAN_MAX_DURATION, STOP_FILE, _lock_is_stale, _pid_alive, _read_lock  # noqa: F401
from .routes import LOCAL_HOSTS, MAX_JSON, MAX_UPLOAD, STATIC, _host_only, make_handler  # noqa: F401
from .store import Store  # noqa: F401
from .util import MONTHS, _b64, _human_date, _safe_name, _unique  # noqa: F401


def _free_port(preferred: int) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def migrate_legacy_reports(target: Path):
    """Прежние версии при запуске через браузер хранили отчёты в reports/ рядом с программой.
    Копирует их в общую папку данных один раз (оригиналы не трогает)."""
    legacy = Path(__file__).resolve().parents[2] / "reports"
    target = Path(target)
    if not legacy.is_dir() or legacy.resolve() == target.resolve() or (target / ".migrated").exists():
        return 0
    target.mkdir(parents=True, exist_ok=True)
    n = 0
    for d in legacy.iterdir():
        if d.is_dir() and (d / "meta.json").exists() and not (target / d.name).exists():
            shutil.copytree(d, target / d.name)
            n += 1
    cur = legacy / "_current_assumptions.xlsx"
    if cur.exists() and not (target / cur.name).exists():
        shutil.copyfile(cur, target / cur.name)
    atomic_write_text(target / ".migrated", str(legacy))
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description="Радар молекул: локальное приложение")
    ap.add_argument("--dir", help="папка для отчётов (по умолчанию «Документы/Радар молекул/reports»)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    if a.dir:
        store = Store(Path(a.dir))
    else:
        from .desktop import data_dir
        root = data_dir()
        n = migrate_legacy_reports(root / "reports")
        if n:
            print(f"Отчёты прежней версии ({n}) скопированы в {root / 'reports'}")
        store = Store(root / "reports", root)
    store.start_scheduler()
    port = _free_port(a.port)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(store))
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    log.event("app.started", f"Приложение запущено: {url}", reports=str(store.root))
    print(f"Радар молекул работает: {url}\nОтчёты: {store.root}\nЧтобы остановить, закройте это окно (Ctrl+C).")
    if not a.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
