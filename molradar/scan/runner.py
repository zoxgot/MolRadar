"""Поиск целиком: источники → датированный срез → разбор → сведение дублей → кандидаты →
таблица для радара → существующая цепочка радара → выпуск и досье.

Повторный расчёт по готовому срезу (reuse=папка среза) не ходит в сеть и даёт тот же результат.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Callable, Optional

from ..pipeline import run_radar
from . import bridge, dossier, release, resolve
import shutil

from . import keys
from .http import Http, ScanCancelled, SourceUnavailable
from . import checklist
from .sources import ctgov, epo, manual, openfda
from ..fsutil import SCHEMA_VERSION, atomic_write_json
from .store import Snapshot, snapshots_dir

ONLINE = {"ctgov": ("ClinicalTrials.gov", ctgov), "fda": ("FDA Drugs@FDA (openFDA)", openfda)}


def work_dirs(root: Path) -> dict:
    root = Path(root)
    d = {"root": root, "snapshots": snapshots_dir(root), "import": root / "import", "cache": root / "cache"}
    for k in ("import", "cache"):
        d[k].mkdir(parents=True, exist_ok=True)
    for code in manual.SOURCES:
        (d["import"] / code).mkdir(exist_ok=True)
    return d


def _json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def run_scan(root: Path, date_from: str, date_to: str, out_dir: Path, assumptions: Optional[str] = None,
             http: Optional[Http] = None, reuse: Optional[Path] = None, online: tuple = ("ctgov", "fda"),
             max_candidates: int = 300, progress: Callable = lambda msg: None, simulations: Optional[int] = None):
    d = work_dirs(root)
    keys.ensure_template(d["root"])
    http = http or Http(api_keys=keys.load(d["root"]))
    if http.cancel is None:
        # progress у приложения бросает ScanCancelled после «Остановить поиск»: тем же сигналом прерываем и сеть
        http.cancel = lambda: progress(None)
    return _run(d, http, date_from, date_to, out_dir, assumptions, reuse, online, max_candidates, progress,
                simulations)


def _run(d, http, date_from, date_to, out_dir, assumptions, reuse, online, max_candidates, progress, simulations):
    status = {}
    if reuse:
        snap = Snapshot(Path(reuse))
        meta = snap.read("meta.json", {})
        date_from, date_to = meta.get("from", date_from), meta.get("to", date_to)
        status = meta.get("sources", {})
    else:
        sid = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        snap = Snapshot(d["snapshots"] / sid)
        try:
            status = _download(d, http, snap, date_from, date_to, online, progress)
        except ScanCancelled:
            shutil.rmtree(snap.folder, ignore_errors=True)    # неполный срез не нужен
            raise
    return _compute(d, http, snap, status, date_from, date_to, out_dir, assumptions, online, max_candidates,
                    progress, simulations, fresh=not reuse)


def _download(d, http, snap, date_from, date_to, online, progress) -> dict:
    status = {}
    for code in online:
        title, mod = ONLINE[code]
        progress(f"Загружаю {title}…")
        try:
            n = mod.fetch(http, snap, date_from, date_to)
            status[code] = {"title": title, "status": "ok", "records": n}
        except SourceUnavailable as e:
            status[code] = {"title": title, "status": "недоступен", "records": 0, "message": str(e)}
    progress("Забираю ручные выгрузки…")
    files = manual.collect(d["import"], snap)
    for code, spec in manual.SOURCES.items():
        status[code] = ({"title": spec["title"], "status": "ручная выгрузка", "records": len(files[code]),
                         "message": ", ".join(f for f, _ in files[code])} if code in files else
                        {"title": spec["title"], "status": "нет выгрузки", "records": 0,
                         "message": f"положите файл выгрузки в import/{code}/"})
    # meta.json пишется последним: это признак завершённого среза (см. store.previous_snapshot)
    from .. import __version__, log
    snap.write("meta.json", {"from": date_from, "to": date_to, "created": dt.datetime.now().isoformat(timespec="seconds"),
                             "sources": status, "schema_version": SCHEMA_VERSION, "app_version": __version__,
                             "run_id": log.current_run(), "files": _snapshot_files(snap.folder)})
    return status


def _snapshot_files(folder: Path) -> dict:
    """Контрольные суммы сырых ответов среза одним списком: проверить целостность среза можно без разбора папок."""
    out = {}
    raw = Path(folder) / "raw"
    for m in sorted(raw.rglob("*.meta.json")) if raw.exists() else []:
        try:
            info = json.loads(m.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out[str(m.relative_to(folder)).replace("\\", "/")[: -len(".meta.json")]] = info.get("sha256")
    return out


def _epo_candidates(cands) -> dict:
    """Патенты нужны только тем, у кого может считаться экономика: регистрационное событие или III фаза.
    Так запросов — десятки в неделю, а не сотни."""
    out = {}
    for c, _why in cands:
        late = any(e.type in ("approval", "new_indication", "submission") for e in c.events) or \
            bridge.best_phase(c) in ("III", "II/III", "IV")
        if not late:
            continue
        names = [n for n in dict.fromkeys(resolve.norm(x) for x in c.names) if resolve.looks_inn(n)][:2]
        names += [n for n in c.codes][:1]
        if names:
            out[c.cid] = names
    return out


def _epo_patents(d, http, snap, cands, status, fresh, progress) -> list:
    saved = snap.read("epo_patents.json")
    if saved is not None:                       # пересчёт по срезу: ответы EPO уже сохранены
        status["epo"] = saved.get("status", {"title": epo.TITLE, "status": "ok", "records": len(saved["rows"])})
        return saved.get("rows", [])
    creds = keys.epo_credentials(d["root"])
    if not creds:
        status["epo"] = {"title": epo.TITLE, "status": "нет ключа", "records": 0,
                         "message": "впишите epo_key и epo_secret в api_keys.json (https://developers.epo.org) — "
                                    "тогда патенты РФ/ЕАПВ будут проверяться автоматически"}
        return []
    if not fresh:
        status["epo"] = {"title": epo.TITLE, "status": "нет данных в срезе", "records": 0}
        return []
    rows, st = epo.fetch_patents(http, snap, _epo_candidates(cands), creds, progress)
    status["epo"] = st
    return rows


def _compute(d, http, snap, status, date_from, date_to, out_dir, assumptions, online, max_candidates, progress,
             simulations, fresh=True):
    progress("Разбираю записи…")
    trials, events = ctgov.parse_snapshot(snap, date_from, date_to)
    approvals, fda_events = openfda.parse_snapshot(snap, date_from, date_to)
    man = manual.parse_snapshot(snap, d["import"], date_from, date_to)
    trials += man["trials"]
    approvals += man["approvals"]
    events += fda_events + man["events"]

    merges = _json(d["root"] / "merges.json", {"confirmed": [], "rejected": []})
    clusters, suggestions = resolve.build_clusters(trials, events, approvals, merges=merges.get("confirmed", []))
    rejected = {tuple(x) for x in merges.get("rejected", [])}
    suggestions = [s for s in suggestions if (s["a"], s["b"]) not in rejected and (s["b"], s["a"]) not in rejected]

    # Одобрено ли вещество FDA когда-либо: ответы сохраняются в срез, повторный расчёт их переиспользует
    progress("Проверяю, какие вещества уже одобрены FDA…")
    known = snap.read("fda_names.json", None)
    cache = _json(d["cache"] / "fda_names.json", {})
    if known is None:
        known = {}
        names = sorted({resolve.norm(n) for c in clusters if c.events and not c.approvals
                        for n in c.names if resolve.looks_inn(n)})
        ask = "fda" in online and status.get("fda", {}).get("status") == "ok"
        misses = 0
        for i, n in enumerate(names, 1):
            if i % 20 == 1:
                progress(f"Проверяю, одобрены ли вещества FDA: {i} из {len(names)}…")
            if ask:
                known[n] = openfda.ever_approved(http, cache, n)
                misses = misses + 1 if known[n] is None else 0
                if misses >= 5:                 # FDA перестал отвечать: остальное — из кэша, без ожидания
                    ask = False
                    status.setdefault("fda", {})["message"] = ("проверка «одобрено ли FDA» прервана: сайт перестал "
                                                               "отвечать; для части веществ ответ не получен")
            else:
                known[n] = cache.get(n)
        snap.write("fda_names.json", known)
        atomic_write_json(d["cache"] / "fda_names.json", cache)

    cands = []
    for c in clusters:
        ok, why = bridge.is_candidate(c, known)
        if ok:
            cands.append((c, why))
    order = {"I": 1, "I/II": 1.5, "II": 2, "II/III": 2.5, "III": 3, "IV": 4}
    cands.sort(key=lambda cw: (-any(e.section == "Регистрация" for e in cw[0].events),
                               -order.get(bridge.best_phase(cw[0]), 0), -len(cw[0].events), cw[0].display))
    total = len(cands)
    cands = cands[:max_candidates]

    progress(f"Готовлю таблицу для радара: {len(cands)} кандидатов…")
    out_dir = Path(out_dir)
    (out_dir / "входные").mkdir(parents=True, exist_ok=True)
    found = out_dir / "входные" / "найдено_радаром.xlsx"
    rf = {k: man[k] for k in ("grls", "patents", "prices")}
    rf["patents"] = rf["patents"] + _epo_patents(d, http, snap, cands, status, fresh, progress)
    info = bridge.write_workbook(str(found), cands, rf)

    progress("Считаю радар…")
    res = run_radar([str(found)], assumptions, simulations=simulations)
    from ..readers import norm_key
    by_key = {norm_key(info[c.cid]["name"]): (c, info[c.cid]) for c, _w in cands}
    prio = release.prioritize(res, by_key)
    scan = {
        "from": date_from, "to": date_to, "snapshot": snap.id, "sources": status,
        "candidates_total": total, "candidates_shown": len(cands), "trials": len(trials), "events": len(events),
        "approvals": len(approvals), "suggestions": suggestions, "manual_files": man["files"],
        "manual_problems": man["problems"], "http_log": [list(x) for x in http.log[-200:]],
        "priority": prio,
    }
    scan["release"] = release.build(res, by_key, prio, out_dir.parent, out_dir.name)
    scan["checklist"] = checklist.build(prio, by_key, status, d["import"])
    top = [p for p in prio if not p["negative"]][:3]
    scan["dossiers"] = [dossier.build(res, by_key, p, scan) for p in top]
    return res, scan
