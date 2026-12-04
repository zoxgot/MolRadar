"""Живая проверка источников: python -m molradar check-sources.

Для каждого онлайн-источника — один маленький запрос и проверка, что ответ в ожидаемом формате
(есть нужные поля). Для ручных источников — есть ли выгрузки и распознаются ли их колонки.
Результат печатается и сохраняется в «проверка_источников.txt» в папке данных.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from .http import Http, SourceUnavailable
from .runner import work_dirs
from . import keys
from .sources import ctgov, epo, manual, openfda


def _check_ctgov(http):
    today = dt.date.today()
    a = (today - dt.timedelta(days=7)).isoformat()
    p = ctgov.query_params(a, today.isoformat())
    p["pageSize"] = 5
    data = http.get(ctgov.API, p).json()
    st = data.get("studies", [])
    if not st:
        return "ответ без исследований (проверьте фильтр)", False
    t = ctgov.parse_study(st[0], "проверка")
    ok = bool(t.trial_id and t.phase is not None)
    return f"всего за неделю: {data.get('totalCount', '?')}; пример: {t.trial_id}, фаза {t.phase}, {len(t.interventions)} вмешательств", ok


def _check_fda(http):
    today = dt.date.today()
    a = (today - dt.timedelta(days=60)).strftime("%Y%m%d")
    try:
        data = http.get(openfda.API, {"search": f"submissions.submission_status_date:[{a}+TO+{today:%Y%m%d}]",
                                      "limit": 1}).json()
    except SourceUnavailable as e:
        return f"нет ответа: {e}", False
    res = data.get("results", [])
    if not res:
        return "за 60 дней записей нет (проверьте синтаксис поиска)", False
    ap = openfda.parse_record(res[0], "проверка")
    return f"записей за 60 дней: {data.get('meta', {}).get('results', {}).get('total')}; пример: {ap.application}, " \
           f"{', '.join(ap.names[:2])}", bool(ap.application and ap.submissions)


def _check_epo(http, creds):
    _resp, docs = epo.Client(http, *creds).search("osimertinib")
    return f"ключ принят; проба «osimertinib»: публикаций РФ/ЕАПВ {len(docs)}" + \
        (f", например {docs[0]['country']}{docs[0]['number']}" if docs else ""), True


def check_sources(root: Path, http: Http = None) -> int:
    d = work_dirs(root)
    keys.ensure_template(d["root"])
    http = http or Http(retries=2, api_keys=keys.load(d["root"]))
    creds = keys.epo_credentials(d["root"])
    lines, bad = [f"Проверка источников {dt.datetime.now():%Y-%m-%d %H:%M}", ""], 0
    for title, fn in (("ClinicalTrials.gov API v2", _check_ctgov), ("FDA Drugs@FDA (openFDA)", _check_fda)):
        try:
            msg, ok = fn(http)
        except SourceUnavailable as e:
            msg, ok = f"недоступен: {e}", False
        except Exception as e:  # неожиданный формат ответа
            msg, ok = f"ответ не в ожидаемом формате: {type(e).__name__}: {e}", False
        bad += not ok
        lines.append(f"[{'OK' if ok else 'ОШИБКА'}] {title}: {msg}")
    if creds:
        try:
            msg, ok = _check_epo(http, creds)
        except SourceUnavailable as e:
            msg, ok = f"недоступен: {e}", False
        except Exception as e:
            msg, ok = f"ответ не в ожидаемом формате: {type(e).__name__}: {e}", False
        bad += not ok
        lines.append(f"[{'OK' if ok else 'ОШИБКА'}] {epo.TITLE}: {msg}")
    else:
        lines.append(f"[нет ключа] {epo.TITLE}: впишите epo_key и epo_secret в {Path(root) / keys.FILE} "
                     f"(регистрация: https://developers.epo.org)")
    lines.append("")
    for code, spec in manual.SOURCES.items():
        files = [p for p in (d["import"] / code).iterdir() if p.suffix.lower() in (".csv", ".xlsx", ".xlsm", ".tsv", ".txt")]
        if not files:
            lines.append(f"[нет выгрузки] {spec['title']}: положите файл в {d['import'] / code} (сайт: {spec['url']})")
            continue
        cols = manual.aliases(d["import"]).get(code, {})
        for f in files:
            try:
                rows = manual._rows(f)
                h, mapping = manual._header(rows, cols)
                miss = [x for x in manual.REQUIRED[spec["kind"]] if x not in mapping.values()]
                lines.append(f"[{'OK' if not miss else 'ОШИБКА'}] {spec['title']} / {f.name}: строк {max(len(rows) - h - 1, 0)}, "
                             f"распознано: {', '.join(sorted(set(mapping.values()))) or 'ничего'}"
                             + (f"; не хватает: {', '.join(miss)}" if miss else ""))
                bad += bool(miss)
            except Exception as e:
                lines.append(f"[ОШИБКА] {spec['title']} / {f.name}: {e}")
                bad += 1
    text = "\n".join(lines)
    print(text)
    (Path(root) / "проверка_источников.txt").write_text(text, encoding="utf-8")
    return 1 if bad else 0
