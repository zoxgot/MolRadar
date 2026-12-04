"""FDA: Drugs@FDA через openFDA (https://api.fda.gov/drug/drugsfda.json).

Поля (справочник openFDA drugsfda.yaml): application_number, sponsor_name, openfda.generic_name /
brand_name / substance_name / route, products.active_ingredients.name / dosage_form / route,
submissions.submission_type / submission_status / submission_status_date (YYYYMMDD) /
submission_class_code / submission_class_code_description.

Событие «одобрение» = ORIG с статусом AP в период; «новое показание» = SUPPL с классом эффективности
(EFFICACY) и статусом AP. Отказы (CRL) в Drugs@FDA не публикуются — их нужно брать из сообщений компаний
и они идут с уровнем «не подтверждено».

Также здесь проверка «одобрено ли вещество FDA когда-либо» — по ней кандидат отличается от уже
известного препарата.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from ..http import SourceUnavailable
from ..model import CONFIRMED, Approval, Event

API = "https://api.fda.gov/drug/drugsfda.json"
SOURCE = "fda"
APP_URL = "https://www.accessdata.fda.gov/scripts/cder/daf/index.cfm?event=overview.process&ApplNo={}"


def _ymd(d: str) -> str:
    return d.replace("-", "")


PAGE = 1000        # максимум openFDA за один запрос
MAX_SKIP = 25000   # openFDA не отдаёт записи дальше skip=25000


def fetch(http, snapshot, date_from: str, date_to: str, max_pages: int = 26) -> int:
    n, skip = 0, 0
    search = f"submissions.submission_status_date:[{_ymd(date_from)}+TO+{_ymd(date_to)}]"
    for _ in range(max_pages):
        if skip > MAX_SKIP:
            break
        try:
            resp = http.get(API, {"search": search, "limit": PAGE, "skip": skip})
        except SourceUnavailable as e:
            if "404" in str(e) and n == 0:   # openFDA отвечает 404, когда записей нет
                return 0
            raise
        snapshot.save_raw(SOURCE, resp)
        data = resp.json()
        res = data.get("results", [])
        n += len(res)
        total = data.get("meta", {}).get("results", {}).get("total", 0)
        skip += len(res)
        if not res or skip >= total:
            break
    return n


def _iso(d: Optional[str]) -> Optional[str]:
    if not d or len(d) != 8:
        return d
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def parse_record(r: dict, retrieved_at: str) -> Approval:
    of = r.get("openfda", {}) or {}
    names = []
    for k in ("generic_name", "brand_name", "substance_name"):
        names += of.get(k, []) or []
    for pr in r.get("products", []) or []:
        names += [a.get("name", "") for a in pr.get("active_ingredients", []) or []]
        if pr.get("brand_name"):
            names.append(pr["brand_name"])
    names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
    app = r.get("application_number", "")
    return Approval(
        source=SOURCE, application=app, names=names, sponsor=r.get("sponsor_name", ""),
        dosage_forms=sorted({pr.get("dosage_form", "") for pr in r.get("products", []) or [] if pr.get("dosage_form")}),
        routes=sorted({pr.get("route", "") for pr in r.get("products", []) or [] if pr.get("route")}),
        submissions=[{"type": s.get("submission_type"), "number": s.get("submission_number"),
                      "status": s.get("submission_status"), "date": _iso(s.get("submission_status_date")),
                      "class": s.get("submission_class_code"),
                      "class_description": s.get("submission_class_code_description")}
                     for s in r.get("submissions", []) or []],
        url=APP_URL.format(re.sub(r"\D", "", app)), retrieved_at=retrieved_at)


def events_of(a: Approval, date_from: str, date_to: str) -> list:
    ev = []
    for s in a.submissions:
        d = s.get("date")
        if not d or not (date_from <= d <= date_to) or s.get("status") != "AP":
            continue
        if s.get("type") == "ORIG":
            kind = "approval"
        elif s.get("type") == "SUPPL" and re.search(r"efficacy", (s.get("class") or "") + " " +
                                                    (s.get("class_description") or ""), re.I):
            kind = "new_indication"
        else:
            continue
        ev.append(Event(type=kind, molecule_names=a.names, title=f"{a.application} {', '.join(a.names[:2])}",
                        source=SOURCE, source_url=a.url,
                        source_field=f"submissions[{s.get('type')} {s.get('number')}].submission_status=AP",
                        event_date=d, publication_date=d, retrieved_at=a.retrieved_at, country="США",
                        detail=f"{a.sponsor}; {', '.join(a.dosage_forms)}; {', '.join(a.routes)}",
                        confirmation=CONFIRMED))
    return ev


def parse_snapshot(snapshot, date_from: str, date_to: str) -> tuple:
    approvals, events = [], []
    for path, meta in snapshot.raw_files(SOURCE):
        data = json.loads(path.read_text(encoding="utf-8"))
        for r in data.get("results", []):
            a = parse_record(r, meta["retrieved_at"])
            approvals.append(a)
            events += events_of(a, date_from, date_to)
    return approvals, events


def ever_approved(http, cache: dict, name: str) -> Optional[bool]:
    """Есть ли вещество в Drugs@FDA. None — проверить не удалось. Результат кэшируется."""
    k = name.strip().lower()
    if cache.get(k) is not None:       # «не удалось проверить» не кэшируется навсегда: проверим снова
        return cache[k]
    q = re.sub(r'["\\]', "", k)
    try:
        resp = http.get(API, {"search": f'openfda.generic_name:"{q}"+openfda.substance_name:"{q}"', "limit": 1})
        cache[k] = bool(resp.json().get("results"))
    except SourceUnavailable as e:
        cache[k] = False if "404" in str(e) else None
    return cache[k]
