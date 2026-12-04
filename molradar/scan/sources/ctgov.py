"""ClinicalTrials.gov API v2 (США; также многие исследования Китая и Японии с номером NCT).

Запрос: интервенционные исследования лекарств I–III фаз, обновлённые за период
(filter.advanced, AREA[LastUpdatePostDate]RANGE[from,to]); постранично через nextPageToken.
События выводятся из дат и статусов записи, результаты — из resultsSection (только числа,
которые есть в записи реестра; каждое значение со ссылкой на поле).
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from ..model import CONFIRMED, Event, Trial

API = "https://clinicaltrials.gov/api/v2/studies"
STUDY_URL = "https://clinicaltrials.gov/study/{}"
SOURCE = "ctgov"
PHASE_RU = {"EARLY_PHASE1": "I", "PHASE1": "I", "PHASE2": "II", "PHASE3": "III", "PHASE4": "IV"}
DRUG_TYPES = {"DRUG", "BIOLOGICAL", "GENETIC", "COMBINATION_PRODUCT"}
EXPERIMENTAL_ARMS = {"EXPERIMENTAL"}
COMPARATOR_ARMS = {"ACTIVE_COMPARATOR", "PLACEBO_COMPARATOR", "SHAM_COMPARATOR", "NO_INTERVENTION"}
NOT_A_DRUG = re.compile(r"^(placebo|saline|standard of care|best supportive care|soc|investigator'?s choice|"
                        r"physician'?s choice|chemotherapy|radiotherapy|radiation)\b", re.I)
SAFETY_STOP = re.compile(r"safety|toxicit|adverse|futility|efficacy|lack of (benefit|efficacy)|"
                         r"unfavorable|did not meet|benefit[- ]risk", re.I)


def query_params(date_from: str, date_to: str, page_token: Optional[str] = None) -> dict:
    adv = (f"AREA[LastUpdatePostDate]RANGE[{date_from},{date_to}] AND AREA[StudyType]INTERVENTIONAL AND "
           f"(AREA[Phase]EARLY_PHASE1 OR AREA[Phase]PHASE1 OR AREA[Phase]PHASE2 OR AREA[Phase]PHASE3)")
    p = {"format": "json", "pageSize": 1000, "filter.advanced": adv, "countTotal": "true"}
    if page_token:
        p["pageToken"] = page_token
    return p


def fetch(http, snapshot, date_from: str, date_to: str, max_pages: int = 50) -> int:
    """Загружает все страницы в срез. Возвращает число исследований."""
    token, n = None, 0
    for _ in range(max_pages):
        resp = http.get(API, query_params(date_from, date_to, token))
        snapshot.save_raw(SOURCE, resp)
        data = resp.json()
        n += len(data.get("studies", []))
        token = data.get("nextPageToken")
        if not token:
            break
    return n


def _date(struct: Optional[dict]) -> Optional[str]:
    return (struct or {}).get("date")


def _in(d: Optional[str], a: str, b: str) -> bool:
    """Дата из реестра (YYYY-MM-DD или YYYY-MM) попадает в период [a, b]."""
    if not d:
        return False
    if len(d) >= 10:
        return a <= d[:10] <= b
    return a[:7] <= d[:7] <= b[:7]


def experimental_drugs(p: dict) -> list:
    """Вмешательства экспериментальных групп, кроме тех, что есть и в группах сравнения."""
    arms = p.get("armsInterventionsModule", {})
    ints = [i for i in arms.get("interventions", []) if i.get("type") in DRUG_TYPES]
    groups = arms.get("armGroups", [])
    exp, comp = set(), set()
    for g in groups:
        names = {re.sub(r"^\w[\w ]*?:\s*", "", x).strip().lower() for x in g.get("interventionNames", [])}
        if g.get("type") in EXPERIMENTAL_ARMS:
            exp |= names
        elif g.get("type") in COMPARATOR_ARMS:
            comp |= names
    out = []
    for i in ints:
        nm = (i.get("name") or "").strip()
        if not nm or NOT_A_DRUG.search(nm):
            continue
        key = nm.lower()
        if groups and (key not in exp or key in comp):
            continue
        out.append({"name": nm, "type": i.get("type"), "other_names": i.get("otherNames", []) or [],
                    "description": i.get("description", "") or ""})
    return out


def parse_study(st: dict, retrieved_at: str) -> Trial:
    p = st.get("protocolSection", {})
    ident, status = p.get("identificationModule", {}), p.get("statusModule", {})
    design = p.get("designModule", {})
    nct = ident.get("nctId", "")
    ids = [nct] + [x.get("id") for x in ident.get("secondaryIdInfos", []) or [] if x.get("id")]
    info = design.get("designInfo", {})
    phases = [PHASE_RU.get(x, x) for x in design.get("phases", []) or []]
    locs = p.get("contactsLocationsModule", {}).get("locations", []) or []
    t = Trial(
        source=SOURCE, trial_id=nct, ids=ids,
        title=ident.get("briefTitle", ""),
        phase="/".join(dict.fromkeys(phases)),
        status=status.get("overallStatus", ""), why_stopped=status.get("whyStopped", "") or "",
        conditions=p.get("conditionsModule", {}).get("conditions", []) or [],
        interventions=experimental_drugs(p),
        sponsor=p.get("sponsorCollaboratorsModule", {}).get("leadSponsor", {}).get("name", ""),
        countries=sorted({l.get("country") for l in locs if l.get("country")}),
        allocation=info.get("allocation", "") or "", masking=(info.get("maskingInfo") or {}).get("masking", "") or "",
        enrollment=(design.get("enrollmentInfo") or {}).get("count"),
        eligibility=p.get("eligibilityModule", {}).get("eligibilityCriteria", "") or "",
        primary_outcomes=[o.get("measure", "") for o in p.get("outcomesModule", {}).get("primaryOutcomes", []) or []],
        start_date=_date(status.get("startDateStruct")), first_posted=_date(status.get("studyFirstPostDateStruct")),
        last_update=_date(status.get("lastUpdatePostDateStruct")),
        results_first_posted=_date(status.get("resultsFirstPostDateStruct")),
        url=STUDY_URL.format(nct), retrieved_at=retrieved_at,
    )
    t.evidence = results_to_evidence(st, t)
    return t


def events_of(t: Trial, date_from: str, date_to: str) -> list:
    names = [i["name"] for i in t.interventions]
    if not names:
        return []
    ev = []

    def add(kind, field, date, pub, detail=""):
        ev.append(Event(type=kind, molecule_names=names, title=t.title, source=SOURCE, source_url=t.url,
                        source_field=field, event_date=date, publication_date=pub, retrieved_at=t.retrieved_at,
                        trial_id=t.trial_id, country=", ".join(t.countries[:6]), detail=detail,
                        confirmation=CONFIRMED))
    phase = t.phase
    if _in(t.first_posted, date_from, date_to):
        kind = "phase3_start" if "III" in phase else "phase2_start" if "II" in phase else "new_protocol"
        add(kind, "statusModule.studyFirstPostDateStruct", t.start_date or t.first_posted, t.first_posted,
            f"фаза {phase}, {', '.join(t.conditions[:3])}")
    if t.status == "RECRUITING" and _in(t.start_date, date_from, date_to):
        add("recruitment_start", "statusModule.startDateStruct + overallStatus=RECRUITING", t.start_date, t.last_update,
            f"фаза {phase}")
    if _in(t.results_first_posted, date_from, date_to):
        add("results_posted", "statusModule.resultsFirstPostDateStruct", t.results_first_posted, t.results_first_posted,
            f"фаза {phase}; результаты в реестре")
    if t.status in ("TERMINATED", "SUSPENDED") and _in(t.last_update, date_from, date_to):
        add("trial_halted", "statusModule.overallStatus + whyStopped", t.last_update, t.last_update,
            f"{t.status}: {t.why_stopped or 'причина не указана'}")
    if t.status == "WITHDRAWN" and _in(t.last_update, date_from, date_to):
        add("trial_withdrawn", "statusModule.overallStatus", t.last_update, t.last_update, t.why_stopped)
    return ev


def stop_is_negative(t: Trial) -> bool:
    """Остановка по безопасности или неэффективности (а не по бизнес-причинам)."""
    return t.status in ("TERMINATED", "SUSPENDED") and bool(SAFETY_STOP.search(t.why_stopped or ""))


def parse_snapshot(snapshot, date_from: str, date_to: str) -> tuple:
    trials, events = [], []
    seen = set()
    for path, meta in snapshot.raw_files(SOURCE):
        import json
        data = json.loads(path.read_text(encoding="utf-8"))
        for st in data.get("studies", []):
            t = parse_study(st, meta["retrieved_at"])
            if t.trial_id in seen:
                continue
            seen.add(t.trial_id)
            trials.append(t)
            events += events_of(t, date_from, date_to)
    return trials, events


# ---------------------------------------------------------------- результаты из реестра
ORR_RX = re.compile(r"objective response rate|overall response rate|\borr\b|objective response", re.I)
PFS_RX = re.compile(r"progression[- ]free survival|\bpfs\b", re.I)
OS_RX = re.compile(r"\boverall survival\b|\bos\b", re.I)
DOR_RX = re.compile(r"duration of (objective |overall )?response|\bdor\b", re.I)
CONTROL_RX = re.compile(r"placebo|control|standard|docetaxel|chemotherapy|investigator|physician|comparator|"
                        r"sotorasib|adagrasib|best supportive|vehicle|sham|usual care|no treatment", re.I)
PLACEBO_RX = re.compile(r"placebo|vehicle|sham|no treatment|no intervention", re.I)
RATIO_RX = re.compile(r"ratio", re.I)


def _num(v) -> Optional[float]:
    try:
        x = float(str(v).strip())
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def _single_value(om: dict) -> Optional[tuple]:
    """(group_id, value) если в мере одна группа и одно значение."""
    vals = []
    for cl in om.get("classes", []) or []:
        for cat in cl.get("categories", []) or []:
            for m in cat.get("measurements", []) or []:
                vals.append((m.get("groupId"), _num(m.get("value"))))
    groups = {g for g, _v in vals}
    if len(groups) == 1 and len(vals) == 1 and vals[0][1] is not None:
        return vals[0]
    return None


def _by_group(om: dict) -> dict:
    out = {}
    for cl in om.get("classes", []) or []:
        for cat in cl.get("categories", []) or []:
            for m in cat.get("measurements", []) or []:
                v = _num(m.get("value"))
                if v is not None and m.get("groupId") not in out:
                    out[m.get("groupId")] = v
    return out


def _months(om: dict) -> bool:
    return "month" in (om.get("unitOfMeasure") or "").lower()


def _hr(om: dict) -> Optional[dict]:
    for a in om.get("analyses", []) or []:
        if re.search(r"hazard ratio", (a.get("paramType") or "") + " " + (a.get("statisticalMethod") or ""), re.I):
            hr = _num(a.get("paramValue"))
            if hr is None:
                continue
            ci_ok = str(a.get("ciPctValue") or "").strip() in ("95", "95.0")
            return {"hr": hr, "lo": _num(a.get("ciLowerLimit")) if ci_ok else None,
                    "hi": _num(a.get("ciUpperLimit")) if ci_ok else None}
    return None


def _p(v) -> Optional[float]:
    """p-value из реестра: «<0.001», «0.03», «=0.2». Для «<x» возвращается x (верхняя граница)."""
    m = re.search(r"(\d*\.?\d+(?:[eE]-?\d+)?)", str(v or ""))
    return float(m.group(1)) if m else None


def primary_endpoint(rs: dict, t: Trial) -> Optional[dict]:
    """Первичная точка РКИ против контроля — для оценки вне онкологии (форма P критериев v1.3).

    Достигнута, если p < 0,05 (для превосходства) или 95% ДИ не включает нулевой эффект (0 для разности,
    1 для отношения). Для исследований «не хуже» (non-inferiority) решение только по p из реестра.
    Если в исследовании несколько доз против одного контроля, берётся лучшая (достигнута хотя бы для одной).
    Направление эффекта не проверяется: в реестре нет признака «меньше — лучше». Без анализа с контролем — None.
    """
    oms = rs.get("outcomeMeasuresModule", {}).get("outcomeMeasures", []) or []
    best = None
    for i, om in enumerate(oms):
        if om.get("type") != "PRIMARY":
            continue
        groups = {g.get("id"): g.get("title", "") for g in om.get("groups", []) or []}
        for a in om.get("analyses", []) or []:
            ids = a.get("groupIds") or []
            ctrl = [g for g in ids if CONTROL_RX.search(groups.get(g, ""))]
            if len(ids) != 2 or len(ctrl) != 1:
                continue
            kind = "non_inferiority" if re.match(r"non_?inferiority|equivalence",
                                                 str(a.get("nonInferiorityType") or ""), re.I) else "superiority"
            p = _p(a.get("pValue"))
            ci_ok = str(a.get("ciPctValue") or "").strip() in ("95", "95.0")
            lo, hi = (_num(a.get("ciLowerLimit")), _num(a.get("ciUpperLimit"))) if ci_ok else (None, None)
            null = 1.0 if RATIO_RX.search(str(a.get("paramType") or "")) else 0.0
            if p is not None:
                met = p < 0.05
            elif kind == "superiority" and lo is not None and hi is not None:
                met = lo > null or hi < null
            else:
                continue
            est = _num(a.get("paramValue"))
            eff = f"{a.get('paramType') or 'эффект'} {est if est is not None else '—'}"
            if lo is not None and hi is not None:
                eff += f" (95% ДИ {lo}; {hi})"
            if a.get("pValue"):
                eff += f", p {a.get('pValue') if str(a.get('pValue')).startswith(('<', '>', '=')) else '= ' + str(a.get('pValue'))}"
            cand = {"primary_endpoint": om.get("title", "")[:200], "primary_met": met,
                    "primary_comparator": "placebo" if PLACEBO_RX.search(groups.get(ctrl[0], "")) else "active",
                    "primary_type": kind, "primary_effect": eff[:200],
                    "cite": f"resultsSection.outcomeMeasures[{i}] «{om.get('title', '')[:80]}», analyses"}
            if best is None or (met and not best["primary_met"]):
                best = cand
    return best


def results_to_evidence(st: dict, t: Trial) -> list:
    """Строка clinical_evidence из результатов в реестре. Только то, что однозначно читается из записи;
    остальное остаётся пустым («нет данных»), а не угадывается."""
    rs = st.get("resultsSection")
    if not rs or not t.interventions:
        return []
    oms = rs.get("outcomeMeasuresModule", {}).get("outcomeMeasures", []) or []
    rct = t.allocation == "RANDOMIZED"
    design = ("rct_blind" if t.masking not in ("", "NONE") else "rct_open") if rct else "single_arm"
    row = {"trial_id": t.trial_id, "design": design, "n": t.enrollment, "orr": None, "dor_months": None,
           "pfs_months": None, "pfs_hr": None, "pfs_hr_ci_lower": None, "pfs_hr_ci_upper": None,
           "pfs_control_months": None, "pfs_gain_months": None, "os_hr": None, "os_hr_ci_lower": None,
           "os_hr_ci_upper": None, "os_control_months": None, "os_gain_months": None}
    cites = []
    for i, om in enumerate(oms):
        title = om.get("title", "")
        where = f"resultsSection.outcomeMeasures[{i}] «{title[:80]}»"
        if not rct:
            sv = _single_value(om)
            if sv is None:
                continue
            if ORR_RX.search(title) and row["orr"] is None and "percent" in (om.get("unitOfMeasure") or "").lower():
                row["orr"] = sv[1]; cites.append(f"orr: {where}")
            elif DOR_RX.search(title) and row["dor_months"] is None and _months(om) and om.get("paramType") == "MEDIAN":
                row["dor_months"] = sv[1]; cites.append(f"dor_months: {where}")
            elif PFS_RX.search(title) and row["pfs_months"] is None and _months(om) and om.get("paramType") == "MEDIAN":
                row["pfs_months"] = sv[1]; cites.append(f"pfs_months: {where}")
            continue
        for prefix, rx in (("pfs", PFS_RX), ("os", OS_RX)):
            if not rx.search(title) or row[f"{prefix}_hr"] is not None:
                continue
            groups = {g.get("id"): g.get("title", "") for g in om.get("groups", []) or []}
            if len(groups) != 2:
                continue
            ctrl = [g for g, ttl in groups.items() if CONTROL_RX.search(ttl)]
            if len(ctrl) != 1:
                continue
            exp = next(g for g in groups if g != ctrl[0])
            hr = _hr(om)
            if hr is None:
                continue
            row[f"{prefix}_hr"], row[f"{prefix}_hr_ci_lower"], row[f"{prefix}_hr_ci_upper"] = hr["hr"], hr["lo"], hr["hi"]
            vals = _by_group(om)
            if _months(om) and om.get("paramType") == "MEDIAN" and exp in vals and ctrl[0] in vals:
                row[f"{prefix}_control_months"] = vals[ctrl[0]]
                row[f"{prefix}_gain_months"] = round(vals[exp] - vals[ctrl[0]], 2)
                if prefix == "pfs":
                    row["pfs_months"] = vals[exp]
            cites.append(f"{prefix}: {where}")
    if rct and row["pfs_hr"] is None and row["os_hr"] is None:
        pe = primary_endpoint(rs, t)        # вне онкологии: первичная точка против контроля
        if pe:
            cites.append(f"primary: {pe.pop('cite')}")
            row.update(pe)
    if not cites:
        return []
    row["indication"] = (t.conditions or ["не указано"])[0]
    row["analysis_population"] = "по разделу результатов в реестре"
    row["source_url"] = f'["{t.url}"]'
    row["source_field"] = "; ".join(cites)
    row["publication_date"] = t.results_first_posted
    row["retrieved_at"] = (t.retrieved_at or "")[:10]
    return [row]
