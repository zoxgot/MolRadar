"""Вежливые HTTP-запросы и запись сырых ответов в срез.

Только стандартная библиотека (urllib), чтобы .exe не рос. Ограничение частоты, повтор с паузой,
понятный User-Agent. Защиту от ботов и CAPTCHA не обходим: такой ответ — «источник недоступен».
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Optional

USER_AGENT = "MolRadar/1.0 (Izvarino Pharma internal research tool; weekly, low volume)"


class SourceUnavailable(Exception):
    """Источник не ответил или ответил не данными. Сообщение идёт в отчёт как причина."""


class ScanCancelled(Exception):
    """Поиск остановлен пользователем (кнопка «Остановить поиск», файл scan.stop) или по лимиту времени.
    Не наследует SourceUnavailable: остановку нельзя принять за «источник недоступен» и продолжить."""


# После стольких неудач подряд у одного сайта запросы к нему в этом поиске больше не отправляются.
# Иначе при блокировке (HTTP 429 — превышен дневной лимит без ключа) сотни запросов по ~2 минуты
# растягивали поиск на часы — выглядело как «завис».
HOST_FAIL_LIMIT = 5


@dataclass
class Response:
    url: str
    status: int
    body: bytes
    retrieved_at: str
    sha256: str

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class Http:
    def __init__(self, min_interval: float = 0.6, retries: int = 3, timeout: int = 40, opener=None, clock=None,
                 cancel=None, api_keys: Optional[dict] = None):
        self.min_interval = min_interval
        self.retries = retries
        self.timeout = timeout
        self._last = 0.0
        self._open = opener or urllib.request.urlopen
        self._clock = clock or (lambda: time.strftime("%Y-%m-%dT%H:%M:%S"))
        self.log: list = []          # (url, status, ok, сообщение)
        self.cancel = cancel         # функция без аргументов; бросает ScanCancelled, если поиск остановлен
        self.api_keys = api_keys or {}   # сайт -> {параметр: ключ}, например {"api.fda.gov": {"api_key": "…"}}
        self._fails: dict = {}       # сайт -> неудач подряд

    def _check(self):
        if self.cancel:
            self.cancel()

    def _sleep(self, seconds: float):
        """Пауза, которую можно прервать кнопкой «Остановить поиск» (проверка каждые 0,5 с)."""
        end = time.monotonic() + seconds
        while True:
            self._check()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 0.5))

    def get(self, url: str, params: Optional[dict] = None, headers: Optional[dict] = None) -> Response:
        return self.request(url, params, headers=headers)

    def post(self, url: str, data: Optional[dict] = None, headers: Optional[dict] = None) -> Response:
        body = urllib.parse.urlencode(data or {}).encode("ascii")
        return self.request(url, None, headers={"Content-Type": "application/x-www-form-urlencoded", **(headers or {})},
                            data=body)

    def request(self, url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
                data: Optional[bytes] = None) -> Response:
        if params:
            url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params, safe="[],:+")
        host = urllib.parse.urlparse(url).netloc.lower()
        self._check()
        if self._fails.get(host, 0) >= HOST_FAIL_LIMIT:
            raise SourceUnavailable(f"{host} не ответил {HOST_FAIL_LIMIT} раз подряд — в этом поиске больше не опрашивается")
        # Ключ API добавляется только к самому запросу: в журнал, срез и отчёт адрес попадает без ключа
        real_url = url
        if self.api_keys.get(host):
            real_url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(self.api_keys[host])
        last_err = None
        for attempt in range(self.retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                self._sleep(wait)
            self._last = time.monotonic()
            try:
                req = urllib.request.Request(real_url, data=data, headers={
                    "User-Agent": USER_AGENT, "Accept": "application/json, */*", **(headers or {})})
                with self._open(req, timeout=self.timeout) as r:
                    body = r.read()
                    status = getattr(r, "status", 200)
                head = body[:400].lower()
                if b"captcha" in head or b"access denied" in head:
                    raise SourceUnavailable("источник требует ручного входа (CAPTCHA или блокировка автоматических запросов)")
                resp = Response(url, status, body, self._clock(), hashlib.sha256(body).hexdigest())
                self.log.append((url, status, True, ""))
                self._fails[host] = 0
                return resp
            except urllib.error.HTTPError as e:
                last_err = f"HTTP {e.code}"
                if e.code == 429:
                    last_err += " — превышен лимит запросов сайта (для openFDA укажите ключ API, см. README)"
                if e.code in (400, 401, 403, 404, 429):
                    break                      # повтор не поможет
            except (SourceUnavailable, ScanCancelled) as e:
                if isinstance(e, ScanCancelled):
                    raise
                last_err = str(e)
                break
            except Exception as e:  # сеть, таймаут, DNS
                last_err = f"{type(e).__name__}: {e}"
            if attempt + 1 < self.retries:
                self._sleep(min(2 ** attempt, 8))
        self.log.append((url, 0, False, last_err))
        if not (last_err or "").startswith("HTTP 404"):   # 404 у openFDA = «записей нет», это не сбой
            self._fails[host] = self._fails.get(host, 0) + 1
        raise SourceUnavailable(last_err or "нет ответа")
