"""Связка радара с клиническим фильтром клинической команды.

Приоритет клинического балла для молекулы:
  1. клинический фильтр (структурированные результаты исследований; онкология — ESMO-MCBS v1.1, вне онкологии —
     первичная точка РКИ, критерии v1.3);
  2. оценка клинотдела из листа «Оценка»;
  3. автооценка по тексту таблицы (ориентировочная).
Остальные оценки сохраняются рядом (ClinicalScore.alternatives) для сверки.

Правило отбора (настройка clinical_gate): если по фильтру есть стоп-флаг, сигнал слабый или данных
недостаточно, молекула, прошедшая остальные правила, переводится в «Наблюдать».
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field
from typing import Optional

from .clinfilter import aliases, load_criteria, run, validate
from .clinfilter.score import K4_ITEMS
from .readers import norm_key
from .screening import (CRITERIA_RU, DECISION_CALC, DECISION_PARTNER, DECISION_WATCH, ClinicalScore, Screen)

SIGNAL_RU = {"strong": "сильный", "moderate": "умеренный", "weak": "слабый"}
DESIGN_RU = {"rct_blind": "РКИ слепое", "rct_open": "РКИ открытое", "single_arm": "однорукавное"}
K4_RU = {"biomarker_defined": "биомаркер определён", "benchmark_beaten": "превзойдён стандарт",
         "central_review": "независимая оценка", "multiregional": "многорегиональное"}
EVENT_RU = {"phase3_failed": "провал III фазы", "program_discontinued": "программа закрыта",
            "regulatory_rejection": "отказ регулятора", "clinical_hold": "клиническая приостановка",
            "class_phase3_fail": "провал III фазы в классе", "dose_not_optimized": "доза не оптимизирована",
            "trial_halted": "исследование остановлено"}
DECISION_ORDER = {"strong": 0, "moderate": 1, "stop": 2, "weak": 3, "no_score": 4}


def _variants(name: str) -> set:
    k = norm_key(name)
    return {k, k.replace("-", "").replace(" ", "")} if k else set()


def _fmt(x, nd=2):
    if not isinstance(x, (int, float)):
        return "—"
    s = f"{x:.{nd}f}"
    if "." in s:                      # нули срезаются только после запятой: N=410 не должно стать «41»
        s = s.rstrip("0").rstrip(".")
    return s.replace(".", ",")


def _yn(v):
    return "да" if v is True else "нет" if v is False else "неизвестно"


def _basis(row: dict, cfg: dict) -> dict:
    """Обоснование каждого критерия словами: что взято из данных и какое правило сработало."""
    r = row.get("best_row") or {}
    b = {}
    n = r.get("n")
    c1 = cfg["k1"]
    base1 = c1["base"].get(r.get("design"))
    if c1["small_rct"]["enabled"] and r.get("design") in ("rct_blind", "rct_open") and n is not None \
            and n < c1["small_rct"]["max_n"]:
        how = f"РКИ с N < {c1['small_rct']['max_n']} = {_fmt(c1['small_rct']['value'])}"
    elif n is not None and n >= c1["large_n"]:
        how = f"{_fmt(base1)} + {_fmt(c1['large_n_bonus'])} за N ≥ {c1['large_n']}"
    else:
        how = _fmt(base1)
    b["design"] = (f"{DESIGN_RU.get(r.get('design'), r.get('design'))}, N={_fmt(n, 0)}: {how} → {_fmt(row['k1'])} "
                   f"(шкала уровней доказательности ПП РФ №871, прил. 6)")
    form, g = row["esmo_form"], row["esmo_grade"]
    maxg = 4 if form == "2a" else 3
    eff = f"ESMO-MCBS v1.1, форма {form}, степень {g} из {maxg}"
    if form == "P":
        cmp_ru = {"placebo": "против плацебо", "active": "против активного контроля"}.get(r.get("primary_comparator"),
                                                                                       "контроль не уточнён")
        typ = "«не хуже»" if r.get("primary_type") == "non_inferiority" else "превосходство"
        eff = (f"вне онкологии — первичная точка РКИ (критерии v1.3, форма P), степень {g} из 3: "
               f"«{r.get('primary_endpoint') or '—'}» {'достигнута' if r.get('primary_met') else 'НЕ достигнута'}, "
               f"{cmp_ru}, {typ}; {r.get('primary_effect') or ''} (шкала: превосходство над активным контролем 3, "
               f"над плацебо 2, «не хуже» 1, не достигнута 0 — допущение проекта)")
    elif form in ("2a", "2b"):
        pre = "os" if form == "2a" else "pfs"
        lo = r.get(f"{pre}_hr_ci_lower")
        eff += (f"; HR {_fmt(r.get(f'{pre}_hr'))}, по нижней границе ДИ {_fmt(lo)}" if lo is not None
                else f"; HR {_fmt(r.get(f'{pre}_hr'))} (нижней границы ДИ нет — по точечной оценке)")
        eff += f"; прирост медианы {_fmt(r.get(f'{pre}_gain_months'), 1)} мес."
    else:
        eff += f"; ORR {_fmt(r.get('orr'), 1)}%, ДО {_fmt(r.get('dor_months'), 1)} мес."
        f = cfg["k2"].get("single_arm_factor", 1.0)
        if f != 1.0:
            eff += f"; несравнительное исследование ×{_fmt(f)}"
    b["effect"] = f"{eff} → {_fmt(row['k2'])}"
    g3, c3 = r.get("g3_ae_rate"), cfg["k3"]
    if g3 is None:
        k3b, part = c3["missing"], f"доля НЯ ≥3 ст. неизвестна: {_fmt(c3['missing'])}"
    else:
        k3b = c3["above_last"]
        for upper, value in c3["thresholds"]:
            if g3 <= upper:
                k3b = value
                break
        part = f"НЯ ≥3 ст. {_fmt(g3, 1)}%: {_fmt(k3b)}"
    fatal = r.get("fatal_ae")
    pen = c3["fatal_penalty"] if fatal is True else c3.get("fatal_missing_penalty", 0.0) if fatal is None else 0.0
    part += {True: f"; летальные НЯ были: −{_fmt(pen)}", False: "; летальных НЯ нет",
             None: f"; летальные НЯ неизвестны: −{_fmt(pen)}"}[fatal] if pen or fatal is False else \
        "; летальные НЯ неизвестны"
    b["safety"] = f"{part} → {_fmt(row['k3'])}"
    b["applicability"] = "; ".join(f"{K4_RU[k]}: {_yn(r.get(k))}" for k in K4_ITEMS) + f" → {_fmt(row['k4'])}"
    ev = row.get("k5_events") or []
    b["negative"] = ("; ".join(EVENT_RU.get(e, e) for e in ev) if ev else "негативных сигналов нет") + \
        f" → {_fmt(row['k5'])}"
    return b


@dataclass
class ClinLink:
    cfg: dict
    rows: list = field(default_factory=list)
    by_alias: dict = field(default_factory=dict)       # вариант названия -> molecule_id
    problems: list = field(default_factory=list)
    assessment_date: str = ""
    matched: set = field(default_factory=set)
    names: dict = field(default_factory=dict)          # molecule_id -> МНН

    @property
    def active(self) -> bool:
        return bool(self.rows)

    def rows_for(self, mol) -> list:
        ids = set()
        for nm in [mol.key, mol.name, *mol.synonyms]:
            for v in _variants(nm):
                if v in self.by_alias:
                    ids.add(self.by_alias[v])
        self.matched |= ids
        rows = [r for r in self.rows if r["molecule_id"] in ids]
        return sorted(rows, key=lambda r: (DECISION_ORDER[r["decision_code"]], -(r["clinical_score"] or -1)))

    @property
    def unmatched(self) -> list:
        return sorted({self.names.get(r["molecule_id"]) or r["molecule_id"]
                       for r in self.rows if r["molecule_id"] not in self.matched})


def build(book, settings) -> ClinLink:
    cfg = load_criteria(str(settings("clinical_criteria") or "v1.3"))
    date = str(settings("assessment_date") or "").strip() or _dt.date.today().isoformat()
    link = ClinLink(cfg=cfg, assessment_date=date)
    d = book.clin
    if d.empty:
        return link
    link.problems = validate(d, cfg)
    link.rows = run(d.molecules, d.evidence, d.events, cfg, date)
    for m in d.molecules:
        link.names[m["molecule_id"]] = m.get("preferred_name")
        for nm in aliases(m):
            for v in _variants(nm):
                link.by_alias.setdefault(v, m["molecule_id"])
    # Если справочника молекул нет — сопоставление по molecule_id листа «Синонимы» (M01…)
    if not d.molecules:
        for mid, key in book.id_alias.items():
            for v in _variants(key):
                link.by_alias.setdefault(v, mid)
    return link


def filter_score(rows: list, cfg: dict, others: list) -> ClinicalScore:
    row = rows[0]
    w = cfg["weights"]
    weights = {"design": w["K1"], "effect": w["K2"], "safety": w["K3"], "applicability": w["K4"],
               "negative": w["K5"]}
    if row["clinical_score"] is None:
        scores = {k: None for k in CRITERIA_RU}
        basis = {"Причина": "; ".join(f"{s['trial_id']}: {', '.join(s['reason'])}" for s in row["skipped_trials"])}
        signal = "не оценивается"
    else:
        scores = {"design": row["k1"], "effect": row["k2"], "safety": row["k3"], "applicability": row["k4"],
                  "negative": row["k5"]}
        basis = {CRITERIA_RU[k]: v for k, v in _basis(row, cfg).items()}
        signal = SIGNAL_RU[row["band"]]
    details = {
        "indication": row["indication"], "best_trial_id": row["best_trial_id"], "design": row["design"],
        "esmo_form": row["esmo_form"], "esmo_grade": row["esmo_grade"], "decision": row["decision"],
        "decision_code": row["decision_code"], "band": row["band"],
        "stop_flags": [{**s, "label": EVENT_RU.get(s["event_type"], s["event_type"])} for s in row["stop_flags"]],
        "data_gaps": row["data_gaps"] or [], "skipped_trials": row["skipped_trials"],
        "all_trials": row.get("all_trials", []), "warnings": row.get("warnings", []),
        "criteria_version": row["criteria_version"], "assessment_date": row["assessment_date"],
        "biomarker_defined": (row.get("best_row") or {}).get("biomarker_defined"),
        "best_row": row.get("best_row"),  # исходные показатели для итоговой карточки; сериализация старых деталей их исключает
        "weights": weights,
        "other_indications": [{"indication": r["indication"], "clinical_score": r["clinical_score"],
                               "decision": r["decision"]} for r in rows[1:]],
    }
    return ClinicalScore(scores=scores, basis=basis, total=row["clinical_score"], signal=signal,
                         source=f"клинический фильтр {row['criteria_version']} " +
                         ("(вне онкологии: первичная точка РКИ)" if row.get("esmo_form") == "P" else "(ESMO-MCBS v1.1)"),
                         details=details, alternatives=others)


GATE_THRESHOLD = 0.55     # граница «умеренного» сигнала (signal_of, критерии v1.2/v1.3)


def gate(scr: Screen, cs: ClinicalScore) -> Screen:
    """Клинический этап отбора. Молекула, прошедшая остальные правила, переводится в «Наблюдать», если
    по клиническим данным стоп-флаг, слабый сигнал (балл < 0,55) или данных для оценки нет.
    С данными клинического фильтра решает фильтр; без них — оценка клинотдела или автооценка."""
    if scr.decision not in (DECISION_CALC, DECISION_PARTNER):
        return scr
    d = cs.details
    if not d:
        if cs.total is None:
            return Screen(DECISION_WATCH, f"клинический этап: недостаточно данных для оценки ({cs.source})",
                          scr.warnings)
        if cs.total < GATE_THRESHOLD:
            return Screen(DECISION_WATCH, f"слабый клинический сигнал: балл {_fmt(cs.total, 3)} < "
                                          f"{_fmt(GATE_THRESHOLD)} ({cs.source})", scr.warnings)
        return scr
    code = d["decision_code"]
    if code == "stop":
        what = ", ".join(f"{s['label']} ({s['country']})" for s in d["stop_flags"])
        return Screen(DECISION_WATCH, f"стоп-флаг клинического фильтра: {what}", scr.warnings)
    if code == "weak":
        return Screen(DECISION_WATCH, f"слабый клинический сигнал: балл {_fmt(cs.total, 3)} < "
                                      f"{_fmt(0.55)} (клинический фильтр)", scr.warnings)
    if code == "no_score":
        return Screen(DECISION_WATCH, "клинический фильтр: недостаточно данных для оценки эффекта", scr.warnings)
    return scr


def biomarker_selected(mol, cs: ClinicalScore) -> Optional[bool]:
    if cs.details and cs.details.get("biomarker_defined") is not None:
        return cs.details["biomarker_defined"]
    t = (mol.raw.get("biomarker") or "").strip().lower()
    if not t or re.match(r"^(нет|не требуется|не нужен|—|-|н/д)", t):
        return None
    return True
