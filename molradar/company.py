"""Профиль компании «Изварино Фарма»: пути вывода, возможности площадок, цена дженерика, мощность.

Всё, что взято из открытых источников, лежит в data/company_izvarino.json со ссылками.
Числа затрат и PoS путей остаются заглушками радара v3 (тип «условное»): это внутренние данные компании.
"""
from __future__ import annotations

import json
import os
import re
from typing import Optional

from .model import KIND_FACT, Param, PathSpec

DATA = os.path.join(os.path.dirname(__file__), "data", "company_izvarino.json")
PROFILE_IZVARINO = "Изварино Фарма"
PROFILE_V3 = "радар v3"

with open(DATA, encoding="utf-8") as _f:
    COMPANY = json.load(_f)

# FDA. Generic Competition and Drug Prices: New Evidence from Linking Prices to Generic Entry (2019),
# таблица «Generic-to-Brand Price Ratios in the Main Figure», цены по счетам (IQVIA), дженерики,
# вышедшие в 2015–2017 гг. Соотношение цены дженерика к цене оригинала до выхода дженериков:
# число производителей -> (25-й перцентиль, медиана, 75-й перцентиль).
FDA_GENERIC_RATIO = {
    1: (0.506, 0.696, 0.780), 2: (0.461, 0.562, 0.667), 3: (0.370, 0.447, 0.538),
    4: (0.177, 0.268, 0.371), 5: (0.103, 0.152, 0.222), 6: (0.063, 0.099, 0.137),
    7: (0.032, 0.059, 0.184), 8: (0.038, 0.076, 0.120), 9: (0.016, 0.027, 0.044),
    10: (0.015, 0.022, 0.032),
}
FDA_SOURCE = ("FDA (2019). Generic Competition and Drug Prices: New Evidence from Linking Prices to Generic "
              "Entry, табл. «Generic-to-Brand Price Ratios», цены по счетам; США, выход дженериков 2015–2017")
FDA_URL = "https://www.fda.gov/media/133509/download"

ORAL_RX = r"таблетк|капсул|перорал|внутрь"
INJ_RX = r"инъекц|инфузи|в/в|лиофилизат|раствор для"


def company_paths() -> dict:
    out = {}
    for name, p in COMPANY["paths"].items():
        out[name] = PathSpec(name=name, one_time_mln=p["one_time_mln"], upfront_mln=p["upfront_mln"],
                             royalty=p["royalty"], cogs=p["cogs"], commercial=p["commercial"], pos=p["pos"],
                             years_to_launch=p["years_to_launch"],
                             requires_no_rf_patent=bool(p.get("requires_no_rf_patent")),
                             requires_oral_solid=bool(p.get("requires_oral_solid")),
                             requires_hpapi=bool(p.get("requires_hpapi")), generic=bool(p.get("generic")),
                             kind=p.get("type", "условное"), note=p.get("note", ""))
    return out


def _yes(v) -> bool:
    return str(v or "").strip().lower().startswith("да")


def dosage_form(mol) -> str:
    """«oral» — таблетки/капсулы, «injectable», «biologic» или «unknown»."""
    if mol.small_molecule is False:
        return "biologic"
    text = mol.text("form", "klass", "regimen").lower()
    if re.search(INJ_RX, text) and not re.search(r"таблетк|капсул", text):
        return "injectable"
    if mol.small_molecule and re.search(ORAL_RX, text):
        return "oral"
    return "unknown"


def path_block_reason(p: PathSpec, mol, setting) -> Optional[str]:
    """Почему путь закрыт для молекулы на площадках компании; None — открыт."""
    if p.requires_no_rf_patent and mol.rf_patent_found is not False:
        return ("патент РФ/ЕАПВ найден" if mol.rf_patent_found else
                "нет проверки патентов РФ/ЕАПВ") + ": дженерик до истечения патента невозможен"
    form = dosage_form(mol)
    if p.requires_oral_solid:
        if form == "injectable":
            if not _yes(setting("cap_injectables")):
                return "инъекционная форма: своё производство не подтверждено (настройка cap_injectables)"
        elif form != "oral":
            return "лекарственная форма не распознана как таблетки или капсулы"
        elif not _yes(setting("cap_oral_solid")):
            return "производство таблеток и капсул отключено (настройка cap_oral_solid)"
    if p.requires_hpapi and not _yes(setting("cap_hpapi")):
        return "синтез АФС не подтверждён (настройка cap_hpapi)"
    return None


def generic_price_param(setting) -> Param:
    try:
        n = int(float(setting("generic_producers")))
    except (TypeError, ValueError):
        n = 2
    n = min(max(n, 1), 10)
    lo, base, hi = FDA_GENERIC_RATIO[n]
    note = (f"{n} {'производитель' if n == 1 else 'производителя' if n < 5 else 'производителей'} дженерика: "
            f"медиана {base:g}, межквартильный размах {lo:g}–{hi:g}. {FDA_SOURCE}. Данные США: "
            f"российский рынок и госзакупки могут отличаться")
    cap = setting("generic_price_cap")
    try:
        cap = float(str(cap).replace(",", ".")) if str(cap).strip() else None
    except ValueError:
        cap = None
    if cap is not None:
        lo, base, hi = min(lo, cap), min(base, cap), min(hi, cap)
        note += f"; ограничено потолком {cap:g} по ПП РФ №805"
    return Param(low=lo, base=base, high=hi, kind=KIND_FACT, note=note + " | " + FDA_URL,
                 source="исследование FDA (2019)", label="Цена дженерика к цене оригинала", unit="доля")


def portfolio_fit(mol, setting) -> list:
    """Соответствие профилю компании: [(критерий, оценка «да/нет/уточнить», пояснение, источник)]."""
    facts = {f["what"]: f for f in COMPANY["facts"]}
    out = []
    form = dosage_form(mol)
    form_txt = (mol.raw.get("form") or "").strip() or "не указана"
    if form == "oral":
        out.append(("Лекарственная форма", "да" if _yes(setting("cap_oral_solid")) else "нет",
                    f"{form_txt}: таблетки и капсулы — профиль площадки в Москве", facts["Онкология в портфеле"]["url"]))
    elif form == "injectable":
        out.append(("Лекарственная форма", "уточнить",
                    f"{form_txt}: производство инъекционных форм на своей площадке по открытым данным не подтверждено", ""))
    elif form == "biologic":
        out.append(("Лекарственная форма", "нет", f"{mol.modality}: биотехнологического производства нет", ""))
    else:
        out.append(("Лекарственная форма", "уточнить", f"{form_txt}: форма не распознана", ""))
    if mol.small_molecule:
        out.append(("Синтез АФС", "да" if _yes(setting("cap_hpapi")) else "уточнить",
                    "малая молекула: синтез высокоактивных АФС в Казани (лицензия с 07.2025)",
                    facts["Синтез высокоактивных АФС"]["url"]))
    names = {mol.name.lower(), mol.key.lower(), *(s.lower() for s in mol.synonyms)}
    inn = [x for x in COMPANY["portfolio_inn"] if x in names]
    if inn:
        out.append(("Уже в портфеле", "да", ", ".join(inn), facts["Онкология в портфеле"]["url"]))
    text = " ".join([mol.text("klass", "mechanism"), mol.name, *mol.synonyms]).lower()
    for c in COMPANY["portfolio_classes"]:
        if re.search(c["rx"], text, re.I):
            out.append(("Опыт в классе", "да", f"{c['class']}: {c['examples']}", facts["Онкология в портфеле"]["url"]))
            break
    if mol.rf_patent_found is False:
        out.append(("Патенты РФ/ЕАПВ", "да", "не найдены в открытых источниках: дженерик возможен после проверки юристами", ""))
    elif mol.rf_patent_found:
        out.append(("Патенты РФ/ЕАПВ", "нет", "найдены: только лицензия у правообладателя", ""))
    else:
        out.append(("Патенты РФ/ЕАПВ", "уточнить", "проверки нет", ""))
    if mol.rf_registered is not True and mol.small_molecule:
        out.append(("Регистрация дженерика", "уточнить",
                    "оригинал в РФ не зарегистрирован: для воспроизведённого препарата нужен референтный — "
                    "проверить с регуляторикой возможность регистрации без полного досье", ""))
    return out


def capacity(mol, econ, setting) -> Optional[dict]:
    """Упаковок в год на устойчивом уровне и доля мощности компании."""
    if not econ or not mol.dose_mg_per_day or not mol.unit_mg or not mol.pack_units:
        return None
    units_day = mol.dose_mg_per_day / mol.unit_mg
    packs = econ.base["steady_patients"] * 365 * units_day / mol.pack_units
    try:
        cap = float(setting("capacity_packs_per_year"))
    except (TypeError, ValueError):
        cap = None
    return {"packs_per_year": packs, "capacity": cap, "share": packs / cap if cap else None,
            "units_per_day": units_day, "pack_units": mol.pack_units}
