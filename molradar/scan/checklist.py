"""«Проверить вручную»: короткий список того, что программа не может получить сама.

Сайты jRCT, ChiCTR, CDE, NMPA, PMDA, UMIN-CTR, ГРЛС не дают API, а правила PMDA и UMIN-CTR прямо запрещают
автоматическую загрузку. Вместо выгрузки целых реестров программа говорит, что именно проверить:
  * по главным кандидатам (без стоп-сигналов, до 10) — зарегистрирован ли в РФ и есть ли патент РФ/ЕАПВ,
    только если ответа ещё нет (нет выгрузки ГРЛС, EPO ничего не нашёл или ключа нет);
  * по источникам — какие ручные выгрузки за период не положены в папку импорта.
Ссылки ведут на страницы поиска; открывает их человек.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from .sources import manual

GRLS = "https://grls.rosminzdrav.ru/GRLS.aspx"
GOOGLE_PATENTS = "https://patents.google.com/?q=({})&country=RU,EA"
ROSPATENT = "https://searchplatform.rospatent.gov.ru/"
TOP = 10

HOW = {
    "pmda": "откройте список одобренных препаратов, скопируйте строки за период в Excel (МНН, торговое название, дата)",
    "jrct": "поиск по дате регистрации/обновления за период → выгрузка результатов",
    "jprn": "только для внутреннего использования: правила UMIN-CTR ограничивают коммерческое применение данных",
    "chictr": "поиск по дате регистрации за период → выгрузка или копия таблицы в Excel",
    "cde": "поиск по дате первой публикации за период → копия таблицы в Excel",
    "nmpa": "раздел одобрений: строки за период в Excel (通用名, 批准日期)",
    "purplebook": "раздел Downloads → файл за последний месяц",
    "grls": "нужна только если хотите сверять все молекулы, а не главные",
    "fips": "нужна только без ключа EPO",
    "zakupki": "цены нужны для молекул, уже продающихся в РФ",
}


def build(prio: list, by_key: dict, status: dict, import_root) -> dict:
    mols = []
    epo_ok = status.get("epo", {}).get("status") == "ok"
    for p in [x for x in prio if not x["negative"]][:TOP]:
        c, info = by_key[p["key"]]
        rf = info.get("rf") or {}
        inn = p["name"]
        checks = []
        g = rf.get("grls") or {}
        if not g.get("loaded"):
            checks.append({"what": "ГРЛС: зарегистрирован ли в РФ",
                           "why": "выгрузки ГРЛС нет; ищите по русскому МНН и торговым названиям", "url": GRLS})
        pt = rf.get("patents") or {}
        if not any(r.get("number") for r in pt.get("hits", [])):
            why = ("EPO не нашёл МНН в названиях и рефератах патентов РФ/ЕАПВ — патент на вещество может "
                   "называть его химической формулой" if epo_ok else "ключа EPO нет или EPO не ответил")
            checks.append({"what": "Патенты РФ/ЕАПВ", "why": why, "url": GOOGLE_PATENTS.format(quote(inn)),
                           "url2": ROSPATENT})
        if checks:
            mols.append({"key": p["key"], "name": inn, "rank": p["rank"], "checks": checks})
    srcs = []
    for code, spec in manual.SOURCES.items():
        st = status.get(code, {})
        if st.get("status") == "нет выгрузки" and code not in ("grls", "fips", "zakupki"):
            srcs.append({"code": code, "title": spec["title"], "url": spec["url"],
                         "folder": str(Path(import_root) / code), "how": HOW.get(code, "выгрузка за период")})
    return {"molecules": mols, "sources": srcs,
            "total": sum(len(m["checks"]) for m in mols) + len(srcs)}
