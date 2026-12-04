"""Патенты РФ и ЕАПВ через EPO Open Patent Services (OPS v3.2).

Официальный бесплатный API Европейского патентного ведомства (лимит 4 ГБ в неделю). Нужны Consumer Key и
Consumer Secret (https://developers.epo.org → My Apps); они хранятся в api_keys.json (epo_key, epo_secret).

  токен:  POST https://ops.epo.org/3.2/auth/accesstoken  (Basic key:secret, grant_type=client_credentials),
          живёт ~20 минут;
  поиск:  GET  https://ops.epo.org/3.2/rest-services/published-data/search/biblio?q=<CQL>,
          Accept: application/json, Range до 100 записей;
  CQL:    ta="<МНН>" and (pn=RU or pn=EA) — МНН в названии или реферате (на английском), публикация РФ или ЕАПВ.

Ограничение метода: патент на само вещество часто называет его химической формулой, а не МНН, поэтому
«ничего не найдено» НЕ значит «патента нет»: молекула остаётся со статусом «нет данных», путь «дженерик»
для неё не открывается, а проверка попадает в список «Проверить вручную». Найденные патенты ставят
«патент РФ найден» (только лицензия). Срок действия оценивается как дата подачи + 20 лет (без продления
до 5 лет для лекарств) — это ориентир, не правовой статус.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import re
import time
from typing import Optional

from ..http import SourceUnavailable

TOKEN_URL = "https://ops.epo.org/3.2/auth/accesstoken"
SEARCH_URL = "https://ops.epo.org/3.2/rest-services/published-data/search/biblio"
ESPACENET = "https://worldwide.espacenet.com/patent/search?q=pn%3D{}"
SOURCE = "epo"
COUNTRIES = ("RU", "EA")
TITLE = "EPO OPS: патенты РФ и ЕАПВ"


class Client:
    def __init__(self, http, key: str, secret: str):
        self.http, self.key, self.secret = http, key, secret
        self._token, self._until = None, 0.0

    def token(self) -> str:
        if self._token and time.monotonic() < self._until:
            return self._token
        basic = base64.b64encode(f"{self.key}:{self.secret}".encode()).decode()
        try:
            data = self.http.post(TOKEN_URL, {"grant_type": "client_credentials"},
                                  headers={"Authorization": "Basic " + basic}).json()
        except SourceUnavailable as e:
            if re.search(r"HTTP 40[013]", str(e)):
                raise SourceUnavailable("EPO не принял ключ: проверьте epo_key и epo_secret в api_keys.json") from e
            raise
        self._token = data.get("access_token")
        if not self._token:
            raise SourceUnavailable("EPO не выдал токен доступа")
        self._until = time.monotonic() + max(60, int(data.get("expires_in") or 1200) - 60)
        return self._token

    def search(self, name: str):
        """Публикации РФ/ЕАПВ, где МНН есть в названии или реферате. Возвращает (ответ, [документы])."""
        q = f'ta="{_clean(name)}" and ({" or ".join("pn=" + c for c in COUNTRIES)})'
        try:
            resp = self.http.get(SEARCH_URL, {"q": q, "Range": "1-100"},
                                 headers={"Authorization": "Bearer " + self.token(), "Accept": "application/json"})
        except SourceUnavailable as e:
            if str(e).startswith("HTTP 404"):            # OPS отвечает 404, когда ничего не найдено
                return None, []
            raise
        return resp, parse_search(resp.json())


def _clean(name: str) -> str:
    return re.sub(r'["\\()=]', " ", str(name)).strip()


def _text(v) -> str:
    """Значение в нотации BadgerFish: {"$": "…"} или строка."""
    if isinstance(v, dict):
        return str(v.get("$", ""))
    if isinstance(v, list):
        return _text(v[0]) if v else ""
    return "" if v is None else str(v)


def _list(v) -> list:
    return v if isinstance(v, list) else [] if v is None else [v]


def _docdb(ids) -> dict:
    for d in _list(ids):
        if isinstance(d, dict) and d.get("@document-id-type") == "docdb":
            return d
    return {}


def _date(s: str) -> Optional[str]:
    s = re.sub(r"\D", "", s or "")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) >= 8 else None


def parse_search(data: dict) -> list:
    """Документы из ответа search/biblio: страна, номер, вид, дата публикации, дата подачи, название."""
    out, seen = [], set()

    def walk(node):
        if isinstance(node, dict):
            if "@doc-number" in node and "@country" in node:
                out.append(_exchange_doc(node))
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    if not out:                                          # ответ без biblio: только ссылки на публикации
        def refs(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == "ops:publication-reference":
                        for r in _list(v):
                            d = _docdb(r.get("document-id"))
                            if d:
                                out.append({"country": _text(d.get("country")), "number": _text(d.get("doc-number")),
                                            "kind": _text(d.get("kind")), "published": _date(_text(d.get("date"))),
                                            "filed": None, "title": ""})
                    else:
                        refs(v)
            elif isinstance(node, list):
                for v in node:
                    refs(v)
        refs(data)
    res = []
    for d in out:
        k = (d["country"], d["number"])
        if d["country"] in COUNTRIES and d["number"] and k not in seen:
            seen.add(k)
            res.append(d)
    return res


def _exchange_doc(node: dict) -> dict:
    bib = node.get("bibliographic-data") or {}
    titles = _list(bib.get("invention-title"))
    title = next((_text(t) for t in titles if isinstance(t, dict) and t.get("@lang") == "en"), "") or \
        (_text(titles[0]) if titles else "")
    pub = _docdb((bib.get("publication-reference") or {}).get("document-id"))
    app = _docdb((bib.get("application-reference") or {}).get("document-id"))
    return {"country": node.get("@country", ""), "number": node.get("@doc-number", ""), "kind": node.get("@kind", ""),
            "published": _date(_text(pub.get("date"))), "filed": _date(_text(app.get("date"))), "title": title}


def rows_for(name: str, docs: list, retrieved_at: str) -> list:
    """Строки в формате ручной выгрузки патентов (import/fips), чтобы дальше всё шло той же дорогой."""
    rows = []
    for d in docs:
        num = f"{d['country']}{d['number']}{d['kind']}"
        until = f"~{int(d['filed'][:4]) + 20}" if d.get("filed") else None
        rows.append({"names": name, "number": num, "until": until, "source": SOURCE, "file": "EPO OPS",
                     "status": "опубликован; срок ≈ подача + 20 лет, правовой статус не проверен"
                               + (f"; {d['title']}" if d.get("title") else ""),
                     "url": ESPACENET.format(num), "retrieved_at": retrieved_at})
    return rows


def fetch_patents(http, snapshot, names: dict, creds: tuple, progress=lambda m: None) -> tuple:
    """names: {кластер: [МНН и коды]}. Возвращает (строки патентов, состояние источника).
    Сырые ответы сохраняются в срез, итог — в epo_patents.json (пересчёт по срезу сети не требует)."""
    client = Client(http, *creds)
    rows, queried, found, errors = [], 0, 0, []
    all_names = list(dict.fromkeys(n for ns in names.values() for n in ns))
    for i, n in enumerate(all_names, 1):
        if i % 10 == 1:
            progress(f"Ищу патенты РФ и ЕАПВ (EPO): {i} из {len(all_names)}…")
        try:
            resp, docs = client.search(n)
        except SourceUnavailable as e:
            errors.append(str(e))
            if "ключ" in str(e) or "больше не опрашивается" in str(e):
                break
            continue
        queried += 1
        if resp is not None:
            snapshot.save_raw(SOURCE, resp)
        r = rows_for(n, docs, (resp.retrieved_at if resp else dt.datetime.now().isoformat(timespec="seconds")))
        found += bool(r)
        rows += r
    status = {"title": TITLE, "records": len(rows),
              "status": "ok" if queried and not (errors and queried < len(all_names)) else
                        ("недоступен" if errors else "ok"),
              "message": (f"проверено названий: {queried} из {len(all_names)}, с патентами: {found}"
                          + (f"; ошибки: {errors[0]}" if errors else "")
                          + "; «не найдено» по МНН не значит «патента нет» — см. «Проверить вручную»")}
    snapshot.write("epo_patents.json", {"rows": rows, "status": status, "queried": all_names})
    return rows, status
