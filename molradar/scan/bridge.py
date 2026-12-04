"""Кластеры → входная таблица радара «найдено_радаром.xlsx».

Таблица в том же формате, что у клинической команды: её читает существующая цепочка (отбор, клинический
фильтр, экономика, профиль компании). Каждая ячейка — из записи источника; если данных нет, ячейка пустая
(«неизвестно»), а не угадывается. Файл лежит в отчёте, поэтому любое значение можно проверить глазами.
"""
from __future__ import annotations

import json
import re
from typing import Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from .resolve import is_code, key, looks_inn, norm, phonetic

BIOMARKER_RX = re.compile(
    r"\b(EGFR|ALK|ROS1|HER2|ERBB2|KRAS|NRAS|BRAF|MET|RET|NTRK\d?|BRCA[12]?|PD-?L1|FGFR\d?|IDH[12]?|FLT3|"
    r"BCR-ABL\d?|PIK3CA|ESR1|CLDN18\.?2|TROP-?2|NRG1|HLA-[A-Z]\*?\d+|MSI-H|dMMR|HRD|CD\d{2,3}|B7-H3|GPC3|"
    r"DLL3|FOLR1|NECTIN-?4|MTAP|ATM)\b[^.;\n]{0,80}?\b(mutation|mutant|positive|amplification|amplified|fusion|"
    r"rearrangement|overexpression|expression|alteration|deletion|insertion|deficien\w*|high)\b", re.I)
ONCO_RX = re.compile(r"cancer|carcinoma|tumou?r|lymphoma|leuka?emia|myeloma|sarcoma|melanoma|glioma|glioblastoma|"
                     r"neoplasm|malignan|nsclc|sclc|mesothelioma|blastoma|metasta|опухол|рак", re.I)
CELL_RX = re.compile(r"car-?t|t[- ]cell|nk cell|cell therapy|autologous|allogeneic|tcr-?t|\bcel\b|leucel|-cel$", re.I)
BIO_NAME_RX = re.compile(r"mab$|cept$|vedotin|deruxtecan|govitecan|mertansine|tecan$|bispecific|antibody|vaccine|"
                         r"mrna|protein|peptide|conjugate|fusion protein|oncolytic|virus|sirna|antisense|gene", re.I)
SMALL_NAME_RX = re.compile(r"(tinib|rafenib|ciclib|parib|lisib|degib|asib|stat|vir|xaban|gliflozin|gliptin|"
                           r"sartan|lutamide|strant|mide|azole)$", re.I)
ORAL_RX = re.compile(r"\boral(ly)?\b|tablet|capsule|by mouth|\bpo\b|per os", re.I)
IV_RX = re.compile(r"intravenous|infusion|\biv\b|subcutaneous|injection|intratumoral|intrathecal", re.I)


def biomarker(trials: list) -> Optional[tuple]:
    for t in trials:
        m = BIOMARKER_RX.search(t.eligibility or "") or BIOMARKER_RX.search(" ".join(t.conditions) + " " + t.title)
        if m:
            return m.group(0)[:120], t
    return None


def modality(cluster) -> tuple:
    """(класс для таблицы, вид). Вид: small / biologic / cell / unknown. По типу вмешательства в реестре и МНН."""
    names = " ".join(cluster.names)
    types = {it.get("type") for t in cluster.trials for it in t.interventions if key(it["name"]) in cluster.keys}
    descr = " ".join(it.get("description", "") for t in cluster.trials for it in t.interventions
                     if key(it["name"]) in cluster.keys)
    if CELL_RX.search(names) or CELL_RX.search(descr) or "GENETIC" in types and CELL_RX.search(descr + names):
        return "клеточный продукт (по описанию вмешательства в реестре)", "cell"
    if BIO_NAME_RX.search(names) or "BIOLOGICAL" in types:
        what = "конъюгат" if re.search(r"vedotin|deruxtecan|govitecan|tecan|conjugate|mertansine", names + descr, re.I) \
            else "антитело" if re.search(r"mab\b|antibod", names + descr, re.I) else "биопрепарат"
        return f"{what} (тип вмешательства в реестре: {', '.join(sorted(t for t in types if t)) or 'нет'})", "biologic"
    if any(SMALL_NAME_RX.search(norm(n)) for n in cluster.names) or re.search(r"small molecule|inhibitor|tablet|capsule", descr, re.I):
        return "малая молекула, ингибитор (по МНН или описанию)", "small"
    return "", "unknown"


def route(cluster) -> str:
    forms = sorted({f for a in cluster.approvals for f in a.dosage_forms + a.routes if f})
    if forms:
        return "; ".join(forms) + " (регистрационная запись)"
    descr = " ".join(it.get("description", "") + " " + it["name"] for t in cluster.trials for it in t.interventions
                     if key(it["name"]) in cluster.keys)
    if ORAL_RX.search(descr):
        return "Перорально (по описанию вмешательства в реестре)"
    if IV_RX.search(descr):
        return "Инъекции / в/в (по описанию вмешательства в реестре)"
    return ""


def design_ru(t) -> str:
    """Дизайн по полю allocation реестра. Пусто, если реестр его не даёт (ручные выгрузки)."""
    return {"RANDOMIZED": "РКИ", "NA": "однорукавное", "NON_RANDOMIZED": "нерандомизированное"}.get(t.allocation, "")


def best_phase(cluster) -> str:
    order = {"I": 1, "I/II": 1.5, "II": 2, "II/III": 2.5, "III": 3, "IV": 4}
    ph = [t.phase for t in cluster.trials if t.phase]
    return max(ph, key=lambda p: order.get(p, 0)) if ph else ""


def world_status(cluster) -> str:
    parts = []
    for a in cluster.approvals:
        ap = [s for s in a.submissions if s.get("status") == "AP" and s.get("date")]
        if ap:
            first = min(s["date"] for s in ap)
            reg = {"fda": "FDA", "purplebook": "FDA", "pmda": "PMDA", "nmpa": "NMPA"}.get(a.source, a.source.upper())
            parts.append(f"{reg}: одобрен {first} ({a.application})")
    if not parts:
        parts.append("не зарегистрирован (одобрений в загруженных источниках нет)")
    ph = best_phase(cluster)
    if ph:
        ids = ", ".join(t.trial_id for t in cluster.trials[:4])
        parts.append(f"фаза {ph} ({ids})")
    if any(e.type == "trial_halted" for e in cluster.events):
        parts.append("исследование остановлено: " + "; ".join(e.detail for e in cluster.events if e.type == "trial_halted")[:200])
    return "; ".join(parts)


def area(cluster) -> str:
    """Терапевтическая область по показаниям исследований (areas.classify). Пусто — не распознана."""
    from ..areas import classify
    conds = [c for t in cluster.trials for c in t.conditions]
    names = " ".join(cluster.names)
    found, _w = classify(" ; ".join(conds))
    if found is None:
        found, _w = classify(names + " " + " ".join(t.title for t in cluster.trials))
    return found or ""


def match_rf(cluster, rf: dict) -> dict:
    """Сверка с выгрузками ГРЛС, ФИПС, закупок по фонетическому ключу МНН и точному ключу кода."""
    keys = {phonetic(n) for n in cluster.names if len(phonetic(n)) >= 5} | cluster.keys
    out = {}

    def hits(rows):
        res = []
        for r in rows:
            names = [x for x in re.split(r"[;,\n]+", str(r.get("names") or "")) if x.strip()]
            if any(phonetic(n) in keys or key(n) in keys for n in names):
                res.append(r)
        return res

    for kind in ("grls", "patents", "prices"):
        rows = rf.get(kind, [])
        out[kind] = {"loaded": bool(rows), "hits": hits(rows),
                     "file_dates": sorted({(r.get("retrieved_at") or "")[:10] for r in rows})}
    return out


def grls_text(m: dict) -> str:
    g = m["grls"]
    if not g["loaded"]:
        return ""
    d = ", ".join(g["file_dates"])
    if g["hits"]:
        r = g["hits"][0]
        return f"Зарегистрирован в ГРЛС: {r.get('number') or 'номер не указан'} {r.get('brand') or ''} (выгрузка ГРЛС от {d})".strip()
    return f"В ГРЛС не найден (выгрузка ГРЛС от {d}; сопоставление по МНН)"


def patents_text(m: dict) -> str:
    p = m["patents"]
    if not p["loaded"]:
        return ""
    d = ", ".join(p["file_dates"])
    found = [r for r in p["hits"] if r.get("number")]
    if found:
        docs = "; ".join(f"{r['number']}" + (f" до {r['until']}" if r.get("until") else "") for r in found[:4])
        return f"РФ/ЕАПВ: {docs} (выгрузка ФИПС/ЕАПВ от {d}) — патент рф найден"
    if p["hits"]:
        return f"РФ/ЕАПВ: не найдены (поиск по МНН, выгрузка от {d}; проверить юристам)"
    return ""


def is_candidate(cluster, approved_before: dict) -> tuple:
    """Новая молекула или регистрационное событие. Старые одобренные препараты в новых исследованиях — нет."""
    reg_events = [e for e in cluster.events if e.type in ("approval", "new_indication", "rejection", "submission")]
    if reg_events:
        return True, "регистрационное событие за период"
    if not cluster.events:
        return False, "нет событий за период"
    if cluster.codes and not any(looks_inn(n) for n in cluster.names):
        return True, "только код разработки: новая молекула"
    inn = [norm(n) for n in cluster.names if looks_inn(n)]
    known = [approved_before.get(n) for n in inn]
    if inn and all(k is True for k in known):
        return False, "вещество уже одобрено FDA (Drugs@FDA)"
    if inn and any(k is None for k in known):
        return True, "статус в Drugs@FDA не проверен"
    return True, "не найдено среди одобренных FDA"


HEAD = PatternFill("solid", fgColor="DCE6F1")


def _sheet(wb, title, header, rows, widths=None):
    ws = wb.create_sheet(title)
    ws.append(header)
    for c in ws[1]:
        c.font, c.fill, c.alignment = Font(bold=True), HEAD, Alignment(wrap_text=True, vertical="top")
    for r in rows:
        ws.append(r)
    ws.freeze_panes = "A2"
    for i, w in enumerate(widths or [], 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w


def write_workbook(path, cands: list, rf: dict) -> dict:
    """cands: [(cluster, why)]. Возвращает служебные данные по кандидатам (для выпуска и досье)."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    main, trials_rows, ev_rows, mol_rows, neg_rows, info = [], [], [], [], [], {}
    for i, (c, why) in enumerate(cands, 1):
        mid = f"R{i:04d}"
        cls, kind = modality(c)
        bm = biomarker(c.trials)
        rfm = match_rf(c, rf)
        name = c.display
        syn = [n for n in c.names if norm(n) != name]
        cond = (c.trials[0].conditions[0] if c.trials and c.trials[0].conditions else "")
        ph = best_phase(c)
        ar = area(c)
        # пометка нужна только режиму therapeutic_scope = «онкология»: по умолчанию оцениваются все области
        klass = cls + ("; вне онкологии" if ar != "Онкология" and cond else "")
        main.append([mid, name, "; ".join(syn), klass, ar,
                     route(c), "; ".join(dict.fromkeys(t.sponsor for t in c.trials if t.sponsor)) or
                     "; ".join(dict.fromkeys(a.sponsor for a in c.approvals if a.sponsor)),
                     world_status(c), f"{cond}; фаза {ph}" if ph else cond, bm[0] if bm else "",
                     "; ".join(dict.fromkeys(i for t in c.trials for i in t.ids))[:500],
                     grls_text(rfm), patents_text(rfm), "нет" if why.startswith("вещество уже одобрено") else "да",
                     f"Отобрана: {why}. Событий за период: {len(c.events)}.",
                     "; ".join(dict.fromkeys([t.url for t in c.trials] + [a.url for a in c.approvals]))[:1000]])
        for t in c.trials:
            design = design_ru(t)
            trials_rows.append([mid, name, t.title[:200], ", ".join(t.ids), t.phase, design, t.enrollment,
                                "; ".join(t.conditions[:3]), "", "; ".join(t.primary_outcomes[:2])[:200], ""])
            for ev in t.evidence:
                multi = len(t.countries) > 1 if t.countries else None
                ev_rows.append({**ev, "molecule_id": mid, "biomarker_defined": True if bm and bm[1] is t else None,
                                "benchmark_beaten": None, "central_review": None, "multiregional": multi,
                                "add_on_single_arm": None, "fatal_ae": None, "g3_ae_rate": None, "g3_ae_type": None})
            for ev in t.evidence:
                # III фаза с недостигнутой первичной точкой (по результатам в реестре) — стоп-флаг критериев
                # клинотдела phase3_failed; в онкологии такой флаг ставит клинотдел (HR без порога ESMO не провал)
                if t.phase in ("III", "II/III") and ev.get("primary_met") is False:
                    neg_rows.append([f"P{mid}{t.trial_id}", mid, ev["indication"], "phase3_failed",
                                     ", ".join(t.countries[:3]), t.last_update, t.results_first_posted or t.last_update,
                                     (t.retrieved_at or "")[:10], t.url,
                                     f"первичная точка не достигнута: {ev.get('primary_endpoint') or ''}; "
                                     f"{ev.get('primary_effect') or ''}"[:300]])
            if t.status in ("TERMINATED", "SUSPENDED") and t.evidence:
                from .sources.ctgov import stop_is_negative
                if stop_is_negative(t):
                    neg_rows.append([f"E{mid}{t.trial_id}", mid, t.evidence[0]["indication"], "trial_halted",
                                     ", ".join(t.countries[:3]), t.last_update, t.last_update,
                                     (t.retrieved_at or "")[:10], t.url, t.why_stopped[:200]])
        mol_rows.append([mid, name, json.dumps(syn, ensure_ascii=False), json.dumps(c.codes, ensure_ascii=False)])
        info[c.cid] = {"mid": mid, "name": name, "kind": kind, "why": why, "biomarker": bm[0] if bm else None,
                       "biomarker_trial": bm[1].trial_id if bm else None, "rf": rfm, "area": ar, "phase": ph}
    _sheet(wb, "Найдено радаром",
           ["molecule_id", "МНН", "Синонимы и коды разработки", "Класс", "Терапевтическая область", "Форма выпуска",
            "Разработчик", "Статус в мире", "Целевое показание, фаза", "Биомаркер", "Ключевые исследования",
            "Статус в ГРЛС", "Патенты", "Новая молекула", "Ключевой комментарий", "Источник"],
           main, [9, 24, 30, 30, 22, 24, 24, 50, 40, 30, 30, 30, 30, 10, 40, 60])
    _sheet(wb, "Исследования", ["molecule_id", "МНН", "Исследование", "Номер в реестре", "Фаза", "Дизайн", "N",
                                "Когорта", "Контроль", "Первичная точка", "Результат"], trials_rows,
           [9, 24, 50, 24, 8, 16, 8, 40, 16, 40, 20])
    if ev_rows:
        cols = ["trial_id", "molecule_id", "indication", "analysis_population", "design", "n", "orr", "dor_months",
                "pfs_months", "pfs_hr", "pfs_hr_ci_lower", "pfs_hr_ci_upper", "pfs_control_months", "pfs_gain_months",
                "os_hr", "os_hr_ci_lower", "os_hr_ci_upper", "os_control_months", "os_gain_months", "g3_ae_rate",
                "g3_ae_type", "fatal_ae", "biomarker_defined", "benchmark_beaten", "central_review", "multiregional",
                "add_on_single_arm", "primary_endpoint", "primary_met", "primary_comparator", "primary_type",
                "primary_effect", "source_url", "publication_date", "retrieved_at", "source_field"]
        _sheet(wb, "Результаты исследований", cols, [[r.get(c) for c in cols] for r in ev_rows])
        _sheet(wb, "Молекулы", ["molecule_id", "preferred_name", "synonyms", "development_codes"], mol_rows)
        _sheet(wb, "Негативные события", ["event_id", "molecule_id", "indication", "event_type", "country", "event_date",
                                          "publication_date", "retrieved_at", "source_url", "note"], neg_rows)
    wb.save(path)
    return info
