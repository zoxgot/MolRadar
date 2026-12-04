"""Выпуск: события периода по разделам, 3–5 главных кандидатов и что изменило их приоритет.

Приоритет — без придуманных весов, лексикографически (в этом порядке):
  1. нет стоп-сигнала (отказ регулятора, остановка по безопасности/неэффективности, решение «исключить»);
  1а. прошла клинический этап и экономику: сначала выгодные (вкладка «Результат»), затем остальные
      посчитанные — по ожидаемому rNPV; молекулы без расчёта экономики идут после них;
  2. историческая вероятность дойти до регистрации со стадии в терапевтической области молекулы
     (BIO 2021 по 14 областям; в онкологии — с поправкой на биомаркер, Wong 2019);
  3. число критериев профиля «Изварино Фарма» с оценкой «да»;
  4. клинический балл (если есть результаты в реестре или данные клинической команды);
  5. дата последнего события (свежее — выше).
"""
from __future__ import annotations

import json
from pathlib import Path

from ..screening import DECISION_EXCLUDE
from .model import SECTIONS


def _loa(r, res):
    """Историческая вероятность регистрации со стадии в терапевтической области молекулы."""
    from ..areas import stage_for
    st = stage_for(res.assumptions, r.mol, r.biomarker,
                   str(res.settings.get("pos_biomarker", "да")).lower().startswith("да"))
    if not st:
        return None, ""
    return st.pos_multiplier, st.source


def _negative(cluster, r) -> list:
    out = []
    for e in cluster.events:
        if e.type in ("rejection", "withdrawal"):
            out.append(f"{e.label} ({e.event_date})")
        if e.type == "trial_halted":
            from .sources.ctgov import SAFETY_STOP
            if SAFETY_STOP.search(e.detail or ""):
                out.append(f"остановка исследования {e.trial_id}: {e.detail}")
    if r.clinical.details and r.clinical.details.get("decision_code") == "stop":
        out.append("стоп-флаг клинического фильтра")
    if r.screen.decision == DECISION_EXCLUDE:
        out.append("исключено отбором: " + r.screen.reason)
    return out


def prioritize(res, by_key: dict) -> list:
    rows = []
    for r in res.results:
        if r.mol.key not in by_key:
            continue
        c, info = by_key[r.mol.key]
        loa, src = _loa(r, res)
        neg = _negative(c, r)
        last = max((e.event_date or "" for e in c.events), default="")
        rows.append({
            "key": r.mol.key, "name": r.mol.name, "mid": info["mid"], "stage": r.mol.stage, "loa": loa,
            "loa_source": src, "biomarker": info.get("biomarker"), "fit_yes": sum(1 for f in r.fit if f[1] == "да"),
            "fit": [{"what": w, "status": s, "why": y} for w, s, y, _u in r.fit],
            "clinical": r.clinical.total, "clinical_source": r.clinical.source, "negative": neg,
            "decision": r.screen.decision, "reason": r.screen.reason, "recommendation": r.recommendation,
            "rnpv": r.econ.chosen_stats["mean"] if r.econ else None, "finalist": r.finalist,
            "kind": info["kind"], "area": info["area"],
            "events": len(c.events), "last_event": last, "why_selected": info["why"],
        })
    rows.sort(key=lambda x: (bool(x["negative"]), not x["finalist"], x["rnpv"] is None, -(x["rnpv"] or 0),
                             -(x["loa"] or 0), -x["fit_yes"], -(x["clinical"] or 0),
                             "".join(chr(255 - ord(ch)) for ch in x["last_event"]), x["name"]))
    for i, x in enumerate(rows, 1):
        x["rank"] = i
    return rows


def _previous(reports_dir: Path, current: str):
    best = None
    for d in sorted(Path(reports_dir).iterdir()) if Path(reports_dir).exists() else []:
        if not d.is_dir() or d.name >= current:
            continue
        try:
            if json.loads((d / "meta.json").read_text(encoding="utf-8")).get("kind") == "scan" \
                    and (d / "report.json").exists():
                best = d
        except (OSError, ValueError):
            continue                        # повреждённый отчёт не мешает новому поиску
    if best is None:
        return None, None
    try:
        data = json.loads((best / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    return best.name, data.get("scan", {}).get("priority", [])


def build(res, by_key: dict, prio: list, reports_dir: Path, current_id: str) -> dict:
    sections = {s: [] for s in SECTIONS}
    rank = {p["key"]: p["rank"] for p in prio}
    for key, (c, info) in sorted(by_key.items(), key=lambda kv: rank.get(kv[0], 10 ** 6)):
        for e in sorted(c.events, key=lambda e: e.event_date or "", reverse=True):
            sections.setdefault(e.section, []).append({
                "molecule": info["name"], "key": key, "type": e.type, "label": e.label, "event_date": e.event_date,
                "publication_date": e.publication_date, "retrieved_at": e.retrieved_at, "source": e.source,
                "url": e.source_url, "field": e.source_field, "trial_id": e.trial_id, "country": e.country,
                "detail": e.detail, "confirmation": e.confirmation})
    for s in sections:
        sections[s].sort(key=lambda x: (x["event_date"] or ""), reverse=True)
    prev_id, prev = _previous(reports_dir, current_id)
    changes = []
    if prev is not None:
        pr = {p["key"]: p for p in prev}
        for p in prio[:50]:
            old = pr.get(p["key"])
            evs = [f"{e['label']} {e['event_date'] or ''}".strip() for s in sections.values() for e in s
                   if e["key"] == p["key"]][:3]
            if old is None:
                changes.append({"name": p["name"], "change": "новый кандидат", "from": None, "to": p["rank"], "why": evs})
            elif old["rank"] != p["rank"] or old.get("stage") != p["stage"] or bool(old.get("negative")) != bool(p["negative"]):
                what = "выше" if p["rank"] < old["rank"] else "ниже" if p["rank"] > old["rank"] else "без смены места"
                why = list(evs)
                if old.get("stage") != p["stage"]:
                    why.insert(0, f"стадия: {old.get('stage')} → {p['stage']}")
                if p["negative"] and not old.get("negative"):
                    why.insert(0, "появился стоп-сигнал: " + "; ".join(p["negative"]))
                changes.append({"name": p["name"], "change": what, "from": old["rank"], "to": p["rank"], "why": why})
        keys = {p["key"] for p in prio}
        for k, old in pr.items():
            if k not in keys and old["rank"] <= 20:
                changes.append({"name": old["name"], "change": "выбыл из списка", "from": old["rank"], "to": None,
                                "why": ["нет событий за новый период или исключён отбором"]})
    top = [p for p in prio if not p["negative"]][:5]
    return {"sections": sections, "top": [p["key"] for p in top], "changes": changes, "previous": prev_id,
            "counts": {s: len(v) for s, v in sections.items()}}
