"""Настольное приложение: то же, что в браузере, но в собственном окне (pywebview).

Запуск из исходников:  python -m molradar.app.desktop
В собранном .exe это точка входа (см. run_desktop.py и «Собрать приложение (exe).bat»).

Отчёты хранятся в «Документы/Радар молекул/reports». Если pywebview не установлен,
приложение откроется в браузере, как раньше.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import threading
import traceback
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path

from .server import Store, _free_port, make_handler, migrate_legacy_reports

APP_NAME = "Радар молекул"


def documents_dir() -> Path:
    """Папка «Документы» (в Windows учитывает перенос в OneDrive)."""
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except Exception:  # pragma: no cover - только Windows
            pass
    docs = Path.home() / "Documents"
    return docs if docs.exists() else Path.home()


def data_dir() -> Path:
    d = Path(os.environ.get("MOLRADAR_DATA") or documents_dir() / APP_NAME)
    d.mkdir(parents=True, exist_ok=True)
    return d


def start_server(root: Path, port: int = 8765):
    migrate_legacy_reports(root / "reports")
    store = Store(root / "reports", root)
    store.start_scheduler()
    httpd = ThreadingHTTPServer(("127.0.0.1", _free_port(port)), make_handler(store))
    httpd.molradar_store = store
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/"



class DownloadAPI:
    """Сохранение Excel через нативный диалог, без зависимости от WebView-загрузок."""
    def __init__(self, store, webview):
        self._store = store
        self._webview = webview
        self._window = None

    def save_excel(self, rid, kind="radar", candidate=None):
        try:
            body = self._store.export_excel(rid, kind, candidate)
            name = {"radar": "радар.xlsx", "assumptions": "допущения.xlsx", "model": "модель_расчёта.xlsx"}.get(kind, "допущения.xlsx")
            file_dialog = getattr(self._webview, "FileDialog", None)
            save_dialog = file_dialog.SAVE if file_dialog is not None else self._webview.SAVE_DIALOG
            choice = self._window.create_file_dialog(save_dialog, save_filename=f"{rid}_{name}",
                                                     file_types=("Excel (*.xlsx)",))
            if not choice:
                return {"ok": False, "cancelled": True}
            filename = choice[0] if isinstance(choice, (list, tuple)) else choice
            p = Path(filename)
            if p.suffix.lower() != ".xlsx":
                p = p.with_name(p.name + ".xlsx")
            p.write_bytes(body)
            return {"ok": True, "path": str(p)}
        except Exception as e:
            return {"ok": False, "error": f"Не удалось сохранить Excel: {e}"}

def _show_error(root: Path, text: str):
    log = root / "ошибки.log"
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"\n--- {dt.datetime.now():%d.%m.%Y %H:%M:%S}\n{text}\n")
    msg = f"Приложение не запустилось.\n\nПодробности записаны в файл:\n{log}"
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, APP_NAME, 0x10)
            return
        except Exception:  # pragma: no cover
            pass
    print(msg, file=sys.stderr)


def main():
    if "--check-sources" in sys.argv:
        from ..cli import main as cli_main
        sys.exit(cli_main(["check-sources", "--dir", str(data_dir())]))
    if "--stop-scan" in sys.argv:  # «Остановить поиск.bat»
        from ..cli import main as cli_main
        sys.exit(cli_main(["stop-scan", "--dir", str(data_dir())] +
                          (["--disable-schedule"] if "--disable-schedule" in sys.argv else [])))
    if "--scan" in sys.argv:      # запуск планировщиком Windows: без окна, только поиск по расписанию
        from ..cli import main as cli_main
        root = data_dir()
        if sys.stdout is None or sys.stderr is None:
            log = open(root / "журнал.log", "a", encoding="utf-8", buffering=1)
            sys.stdout = sys.stdout or log
            sys.stderr = sys.stderr or log
        sys.exit(cli_main(["scan", "--scheduled", "--dir", str(root)]))
    root = data_dir()
    if sys.stdout is None or sys.stderr is None:  # .exe без консоли: вывод в журнал, иначе print падает
        log = open(root / "журнал.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log
    try:
        httpd, url = start_server(root)
        try:
            import webview
        except ImportError:
            print(f"{APP_NAME}: окно недоступно (нет pywebview), открываю в браузере: {url}")
            webbrowser.open(url)
            threading.Event().wait()
            return
        settings = getattr(webview, "settings", None)
        if isinstance(settings, dict):
            settings["ALLOW_DOWNLOADS"] = True          # кнопки «Скачать отчёт / допущения»
            settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        download_api = DownloadAPI(httpd.molradar_store, webview)
        download_api._window = webview.create_window(APP_NAME + " · Изварино Фарма", url,
                              width=1360, height=880, min_size=(960, 620),
                              background_color="#ffffff", text_select=True, js_api=download_api)
        webview.start()
        httpd.shutdown()
    except Exception:
        _show_error(root, traceback.format_exc())
        sys.exit(1)


if __name__ == "__main__":
    main()
