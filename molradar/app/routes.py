"""HTTP-слой: проверка источника запроса, разбор тела, маршруты → методы Store."""
from __future__ import annotations

import json
import logging
import re
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from .. import log

STATIC = Path(__file__).with_name("static")
MAX_UPLOAD = 60 * 1024 * 1024
MAX_JSON = 1024 * 1024
LOCAL_HOSTS = ("127.0.0.1", "localhost")
STATIC_TYPES = {"png": "image/png", "jpg": "image/jpeg", "ico": "image/x-icon", "svg": "image/svg+xml"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _host_only(value: str) -> str:
    v = (value or "").strip().lower()
    if v.startswith("["):                       # [::1]:8765
        return v[1:v.find("]")] if "]" in v else v
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def make_handler(store):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MolRadar/1.0"

        def log_message(self, fmt, *args):  # тише в консоли
            pass

        # ---------------------------------------------------------------- общее
        def _trusted(self, write: bool) -> bool:
            """Запросы только от самого приложения.

            Host — защита от DNS rebinding (чужой сайт под своим именем ходит на 127.0.0.1);
            Origin у изменяющих запросов — от отправки форм с чужих страниц, открытых в браузере."""
            if _host_only(self.headers.get("Host", "")) not in LOCAL_HOSTS:
                return False
            origin = self.headers.get("Origin")
            if write and origin:                       # «null» — песочница или локальный файл: чужие
                return _host_only(urlparse(origin).netloc) in LOCAL_HOSTS
            return True

        def _body_json(self, limit: int):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ValueError("Неверная длина запроса.")
            if n > limit:
                raise OverflowError
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("Неверный формат запроса.")
            return body

        def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            extra = extra or {}
            if "Cache-Control" not in extra:
                self.send_header("Cache-Control", "no-store")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        # ---------------------------------------------------------------- GET
        def do_GET(self):
            if not self._trusted(write=False):
                return self._json({"error": "Доступ только с этого компьютера"}, 403)
            path = unquote(urlparse(self.path).path)
            if path in ("/", "/index.html"):
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if path == "/favicon.ico":
                path = "/static/icon.ico"
            m = re.fullmatch(r"/static/([\w\-]+)\.(png|jpg|ico|svg)", path)
            if m:
                return self._static(m.group(1), m.group(2))
            if path == "/api/scan/status":
                return self._json(store.scan_status())
            if path == "/api/reports":
                return self._json({"reports": store.list(),
                                   "assumptions_saved": store.current_assumptions.exists()})
            m = re.fullmatch(r"/api/reports/([\w\-]+)", path)
            if m:
                data = store.get(m.group(1))
                return self._json(data) if data else self._json({"error": "Отчёт не найден"}, 404)
            m = re.fullmatch(r"/api/reports/([\w\-]+)/(radar|assumptions|model)\.xlsx", path)
            if m:
                return self._export(m.group(1), m.group(2))
            self._json({"error": "Не найдено"}, 404)

        def _static(self, stem, ext):
            f = STATIC / f"{stem}.{ext}"
            if not f.exists():
                return self._json({"error": "Не найдено"}, 404)
            return self._send(200, f.read_bytes(), STATIC_TYPES[ext], {"Cache-Control": "max-age=86400"})

        def _export(self, rid, kind):
            from .report_service import EXPORT_FILES
            candidate = parse_qs(urlparse(self.path).query).get("candidate", [None])[0]
            try:
                body = store.export_excel(rid, kind, candidate)
            except FileNotFoundError as e:
                return self._json({"error": str(e)}, 404)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:
                log.event("export.failed", f"Не удалось сформировать Excel: {e}", level=logging.ERROR,
                          exc_info=True, report=rid)
                return self._json({"error": f"Не удалось сформировать Excel: {e}"}, 500)
            # ASCII fallback для старых WebView + корректное имя UTF-8 для браузеров.
            disp = f"attachment; filename=\"{kind}.xlsx\"; filename*=UTF-8''{quote(rid + '_' + EXPORT_FILES[kind])}"
            return self._send(200, body, XLSX, {"Content-Disposition": disp})

        # ---------------------------------------------------------------- POST
        def do_POST(self):
            if not self._trusted(write=True):
                return self._json({"error": "Доступ только из окна программы"}, 403)
            path = urlparse(self.path).path
            if path in ("/api/scan", "/api/scan/stop", "/api/schedule", "/api/merge"):
                return self._post_scan(path)
            if path != "/api/analyze":
                return self._json({"error": "Не найдено"}, 404)
            try:
                payload = self._body_json(MAX_UPLOAD)
                meta = store.analyze(payload)
                self._json({"report": meta})
            except OverflowError:
                self._json({"error": "Файлы слишком большие (больше 60 МБ)."}, 413)
            except (ValueError, TypeError, AttributeError) as e:
                self._json({"error": str(e) or "Неверный запрос."}, 400)
            except Exception as e:  # ответ вместо оборванного соединения
                traceback.print_exc()
                log.event("http.error", f"Внутренняя ошибка: {e}", level=logging.ERROR, exc_info=True, path=path)
                self._json({"error": f"Внутренняя ошибка: {type(e).__name__}: {e}"}, 500)

        def _post_scan(self, path):
            from ..scan import schedule
            try:
                body = self._body_json(MAX_JSON)
                if path == "/api/scan/stop":
                    status = store.cancel_scan()
                    if body.get("disable_schedule"):
                        cfg = schedule.load(store.work)
                        cfg["enabled"] = False
                        schedule.save(store.work, cfg)
                        status = store.scan_status()
                    return self._json(status)
                if path == "/api/scan":
                    store.start_scan(body.get("from"), body.get("to"))
                elif path == "/api/schedule":
                    cfg = schedule.load(store.work)
                    for k in ("enabled", "weekday", "time", "period_days"):
                        if k in body:
                            cfg[k] = body[k]
                    cfg.update(schedule.validate(cfg))
                    schedule.save(store.work, cfg)
                    log.event("schedule.changed", f"Расписание: {schedule.describe(cfg)}")
                else:
                    a, b = body.get("a"), body.get("b")
                    if not isinstance(a, str) or not isinstance(b, str) or not a.strip() or not b.strip():
                        raise ValueError("Укажите два названия.")
                    store.merge(a, b, body.get("action", "confirm"))
                return self._json(store.scan_status())
            except OverflowError:
                return self._json({"error": "Слишком большой запрос."}, 413)
            except (ValueError, KeyError, TypeError) as e:
                return self._json({"error": str(e)}, 400)

        # ---------------------------------------------------------------- DELETE
        def do_DELETE(self):
            if not self._trusted(write=True):
                return self._json({"error": "Доступ только из окна программы"}, 403)
            m = re.fullmatch(r"/api/reports/([\w\-]+)", urlparse(self.path).path)
            if m and store.delete(m.group(1)):
                return self._json({"ok": True})
            self._json({"error": "Отчёт не найден"}, 404)

    return Handler
