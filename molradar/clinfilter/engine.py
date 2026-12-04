"""Клиническое отсеивание (PharmaRadar clinical_filter v1.2) без pandas.

Повторяет src/ranking/clinical_filter.py из поставки клинической команды строка в строку:
тест tests/test_clinfilter.py сверяет результат с их эталонными clinical_scores.csv
(критерии v1.1 и v1.2).

Вход — три таблицы в виде списков словарей (см. io.py):
  molecules — molecule_id, preferred_name, synonyms, development_codes
  evidence  — результаты исследований (одна строка = одно исследование одной молекулы в показании)
  events    — негативные события и стоп-события
"""
from __future__ import annotations

import calendar
import json
import os
from typing import Optional

from .score import band, score_evidence

DATA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
BOOL_COLS = ["biomarker_defined", "benchmark_beaten", "central_review",
             "multiregional", "add_on_single_arm", "fatal_ae", "primary_met"]
# Вне онкологии (критерии v1.3, форма P): первичная точка РКИ. primary_comparator: placebo | active;
# primary_type: superiority | non_inferiority; primary_effect — текст оценки с ДИ и p (для проверки глазами).
PRIMARY_COLS = ["primary_endpoint", "primary_met", "primary_comparator", "primary_type", "primary_effect"]
RCT = ("rct_blind", "rct_open")


def load_criteria(version: str = "v1.2") -> dict:
    with open(os.path.join(DATA, f"clinical_criteria_{version}.json"), encoding="utf-8") as f:
        return json.load(f)


def period_end(d) -> Optional[str]:
    """Неполная дата -> последний день периода: 2026 -> 2026-12-31, 2026-11 -> 2026-11-30."""
    if d is None:
        return None
    d = str(d).strip()
    if not d or d == "null":
        return None
    parts = d.split("-")
    if len(parts) == 1:
        return f"{parts[0]}-12-31"
    if len(parts) == 2:
        y, m = int(parts[0]), int(parts[1])
        return f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"
    return d


def _known_date(row: dict, cfg: dict) -> Optional[str]:
    pub = row.get("publication_date")
    if cfg.get("partial_dates", "as_is") != "end_of_period":
        return pub
    pub = period_end(pub)
    ret = period_end(row.get("retrieved_at"))
    return min(pub, ret) if pub and ret else pub


def known_on(rows: list, assessment_date: str, cfg: dict) -> list:
    """Строки, опубликованные не позже даты оценки. Пустая дата — учитывается всегда."""
    return [r for r in rows if (_known_date(r, cfg) or "0000") <= assessment_date]


def run(molecules: list, evidence: list, events: list, cfg: dict, assessment_date: str) -> list:
    """Возвращает строки clinical_scores (список словарей), в том же порядке, что и оригинал."""
    names = {m["molecule_id"]: m.get("preferred_name") for m in molecules}
    evidence = known_on(evidence, assessment_date, cfg)
    ev_map: dict = {}
    for e in known_on(events, assessment_date, cfg):
        if e.get("molecule_id") is None or e.get("indication") is None:
            continue  # как groupby в pandas: строки с пустым ключом не группируются
        ev_map.setdefault((e["molecule_id"], e["indication"]), []).append(e)
    selection = cfg.get("selection", "best_score")

    groups: dict = {}
    for r in evidence:
        if r.get("molecule_id") is None or r.get("indication") is None:
            continue
        groups.setdefault((r["molecule_id"], r["indication"]), []).append(r)

    rows = []
    for (mol, ind) in sorted(groups):
        grp = groups[(mol, ind)]
        evs = ev_map.get((mol, ind), [])
        types = [e["event_type"] for e in evs]
        stops = [{"event_type": e["event_type"], "country": e.get("country"),
                  "source_url": e.get("source_url")}
                 for e in evs if e["event_type"] in cfg["stop_flags"]]
        best, best_row, skipped, scored, skipped_design = None, None, [], [], {}
        for r in sorted(grp, key=lambda x: str(x["trial_id"])):
            s = score_evidence(r, types, cfg)
            if s.clinical_score != s.clinical_score:  # NaN: оценить нельзя
                skipped.append({"trial_id": r["trial_id"], "reason": s.gaps})
                skipped_design[r["trial_id"]] = r["design"]
                continue
            scored.append((s, r))
        if scored:
            if selection == "most_reliable":
                key = lambda sr: (sr[0].k1, sr[1].get("n") or 0, sr[0].clinical_score)
            else:
                key = lambda sr: sr[0].clinical_score
            best, best_row = max(scored, key=key)
        warnings = []
        if cfg.get("warn_unscored_rct", False):
            for sk in skipped:
                if skipped_design[sk["trial_id"]] in RCT:
                    warnings.append(f"РКИ {sk['trial_id']} не оценено: результат пары может быть завышен")
        all_trials = [{"trial_id": r["trial_id"], "clinical_score": s.clinical_score} for s, r in scored]
        base = {"molecule_id": mol, "preferred_name": names.get(mol), "indication": ind}
        if best is None:
            row = {**base, "best_trial_id": None, "design": None, "k1": None, "k2": None, "k3": None,
                   "k4": None, "k5": None, "esmo_form": None, "esmo_grade": None,
                   "clinical_score": None, "band": None, "stop_flags": stops,
                   "decision": cfg["decisions"]["no_score"], "decision_code": "no_score",
                   "data_gaps": None, "skipped_trials": skipped}
        else:
            b = band(best.clinical_score, cfg, best.k3)
            code = "stop" if stops else b
            row = {**base, "best_trial_id": best_row["trial_id"], "design": best_row["design"],
                   "k1": best.k1, "k2": best.k2, "k3": best.k3, "k4": best.k4, "k5": best.k5,
                   "esmo_form": best.esmo_form, "esmo_grade": best.esmo_grade,
                   "clinical_score": best.clinical_score, "band": b, "stop_flags": stops,
                   "decision": cfg["decisions"][code], "decision_code": code,
                   "data_gaps": best.gaps, "skipped_trials": skipped,
                   "best_row": best_row}
        if cfg.get("extended_output", False):
            row["all_trials"] = all_trials
            row["warnings"] = warnings
        row["k5_events"] = [t for t in types if t in cfg["k5"]["signals"] or t in cfg["k5"]["zero_on"]]
        row["criteria_version"] = cfg["version"]
        row["assessment_date"] = assessment_date
        rows.append(row)

    def score_key(r):
        return -r["clinical_score"] if r["clinical_score"] is not None else float("inf")

    if cfg.get("sort_by_decision", False):
        order = {"strong": 0, "moderate": 1, "stop": 2, "weak": 3, "no_score": 4}
        rows.sort(key=lambda r: (order[r["decision_code"]], score_key(r)))
    else:
        rows.sort(key=score_key)
    return rows
