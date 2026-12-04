"""Результат расчёта -> JSON для интерфейса (всё, что нужно для графиков и таблиц)."""
from __future__ import annotations

from .assumptions import LABELS
from .model import KIND_PLACEHOLDER
from .report import GROUP_RU, ranking_rows
from .screening import CRITERIA_RU
from .summary import candidate_summary, primary_result


def _r(x, n=3):
    if x is None:
        return None
    try:
        return round(float(x), n)
    except (TypeError, ValueError):
        return None


def _company(res):
    from .company import COMPANY, PROFILE_IZVARINO
    prof = res.settings.get("company_profile")
    if prof != PROFILE_IZVARINO:
        return {"profile": prof}
    return {"profile": prof, "name": COMPANY["name"], "facts": COMPANY["facts"],
            "settings": {k: str(res.settings.get(k, "")) for k in COMPANY["settings"]}}


def _details(d):
    if not d:
        return None
    return {k: v for k, v in d.items() if k != "best_row"}


def result_to_dict(res) -> dict:
    molecules = []
    for r, row in zip(res.results, ranking_rows(res)):
        m = r.mol
        d = {
            "key": m.key, "name": m.name, "place": r.place, "group": GROUP_RU.get(r.group, r.group),
            "group_code": r.group, "recommendation": r.recommendation, "decision": r.screen.decision,
            "finalist": r.finalist, "pre_gate": r.pre_gate,
            "reason": r.screen.reason, "modality": m.modality, "stage": m.stage,
            "rf_registered": m.rf_registered, "rf_patent_found": m.rf_patent_found,
            "foreign_patent_until": m.foreign_patent_until, "population": m.population,
            "warnings": r.screen.warnings, "sources": m.sources,
            "clinical": {"total": r.clinical.total, "signal": r.clinical.signal, "source": r.clinical.source,
                         "scores": {CRITERIA_RU[k]: r.clinical.scores.get(k) for k in CRITERIA_RU},
                         "basis": r.clinical.basis, "details": _details(r.clinical.details),
                         "alternatives": [{"source": a.source, "total": a.total, "signal": a.signal}
                                          for a in r.clinical.alternatives]},
            "biomarker": r.biomarker,
            "loa": _r(r.loa, 4), "max_upfront": _r(r.max_upfront), "area": m.area or "",
            "early_evaluated": 1.0 <= m.stage_order < 3.5 and r.pre_gate == "Ранний вход",
            "fit": [{"what": w, "status": st, "why": why, "url": url} for w, st, why, url in r.fit],
            "capacity": ({k: _r(v, 6) for k, v in r.capacity.items()} if r.capacity else None),
            "closed_paths": r.closed_paths,
            "missing": [{"code": k, "what": w, "who": who} for k, w, who in r.missing],
            "placeholders": [{"code": k, "what": LABELS.get(k, (k, "", ""))[0], "who": LABELS.get(k, (k, "", ""))[2]}
                             for k in r.placeholders],
            "row": row,
            "summary": candidate_summary(r),
            "econ": None,
        }
        if r.econ:
            e = r.econ
            paths = []
            for name, b in e.base["paths"].items():
                st = e.mc["path_stats"][name]
                paths.append({
                    "name": name, "chosen": name == e.path, "mean": _r(st["mean"]), "median": _r(st["median"]),
                    "p10": _r(st["p10"]), "p90": _r(st["p90"]), "prob_positive": _r(st["prob_positive"]),
                    "base": _r(b["rnpv"]), "low": _r(e.low["paths"][name]["rnpv"]),
                    "high": _r(e.high["paths"][name]["rnpv"]), "invest": _r(b["invest"]), "pos": _r(b["pos"]),
                    "delay": _r(b["delay"]), "be_price": _r(b["be_price"], 0),
                    "placeholder": r.econ_inputs.paths[name].kind == KIND_PLACEHOLDER,
                    "generic": r.econ_inputs.paths[name].generic, "price_ratio": _r(b.get("price_ratio"), 3),
                })
            d["econ"] = {
                "path": e.path, "stage": e.stage.name, "stage_pos_multiplier": e.stage.pos_multiplier,
                "stage_source": e.stage.source,
                "stage_extra_years": e.stage.extra_years, "paths": paths,
                "treated_per_year": _r(e.base["treated_per_year"], 1),
                "steady_patients": _r(e.base["steady_patients"], 1),
                "revenue": [_r(x * e.base["paths"][e.path].get("price_ratio", 1.0), 2) for x in e.base["rev_year"]],
                "revenue_reference": [_r(x, 2) for x in e.base["rev_year"]],
                "api_kg": [_r(x, 3) for x in e.base["api_kg_year"]],
                "sensitivity": [{"label": s["label"], "code": s["param"], "low": _r(s["rnpv_low"]),
                                 "high": _r(s["rnpv_high"]), "base": _r(s["base"])} for s in e.sens],
                "params": [{"code": k, "label": LABELS.get(k, (p.label or k,))[0], "low": p.low, "base": p.base,
                            "high": p.high, "kind": p.kind, "source": p.source}
                           for k, p in r.econ_inputs.params.items()],
            }
        molecules.append(d)
    counts = {}
    for d in molecules:
        counts[d["group"]] = counts.get(d["group"], 0) + 1
    return {
        "created": res.created, "files": res.book.files, "settings": {k: str(v) for k, v in res.settings.items()},
        "weights": res.book.weights, "sheet_log": [list(x) for x in res.book.sheet_log],
        "counts": counts, "molecules": molecules,
        "primary_candidate_key": primary_result(res).mol.key if primary_result(res) else None,
        "funnel": [{"stage": a, "count": n, "note": note} for a, n, note in res.funnel],
        "clinfilter": ({"version": res.clin.cfg["version"], "date": res.clin.assessment_date,
                        "pairs": len(res.clin.rows), "problems": res.clin.problems, "unmatched": res.clin.unmatched}
                       if res.clin is not None and res.clin.active else None),
        "company": _company(res),
        "stages": [{"name": st.name, "pos": st.pos_multiplier, "pos_bio": st.pos_multiplier_biomarker,
                    "years": st.extra_years, "source": st.source} for st in res.assumptions.stages.values()],
    }
