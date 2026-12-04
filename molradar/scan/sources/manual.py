"""Импорт выгрузок из источников без открытого API (Япония, Китай, РФ, Purple Book).

Сотрудник скачивает выгрузку с сайта (CSV или Excel) и кладёт в «import/<код источника>/».
При поиске файлы копируются в срез (raw/<код>/), колонки распознаются по заголовкам.
Нераспознанные заголовки и строки без обязательных полей попадают в отчёт, а не теряются молча.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
from pathlib import Path
from typing import Optional

from ...fsutil import atomic_copy, atomic_write_json
from ..model import CONFIRMED, Approval, Event, Trial

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data", "manual_sources.json")
with open(DATA, encoding="utf-8") as _f:
    SOURCES = {k: v for k, v in json.load(_f).items() if not k.startswith("_")}
REQUIRED = {"trials": ["trial_id"], "approvals": ["names"], "grls": ["names"], "patents": ["names"], "prices": ["names"]}
# Номер фазы: римский (I, Ib, IIa, III), арабский (1, 2/3) или ⅠⅡⅢⅣ; «I/II», «2/3» — совмещённые фазы
_PHASE_TOKEN = re.compile(r"(?<![a-z])(iv|iii|ii|i)[ab]?(?![a-z])|(?<![\d.])([1-4])[ab]?(?![\d.])|([ⅠⅡⅢⅣ])", re.I)
_PHASE_NUM = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "1": 1, "2": 2, "3": 3, "4": 4, "Ⅰ": 1, "Ⅱ": 2, "Ⅲ": 3, "Ⅳ": 4}
_ROMAN = {1: "I", 2: "II", 3: "III", 4: "IV"}


def aliases(import_root: Path) -> dict:
    cfg = {k: dict(v["columns"]) for k, v in SOURCES.items()}
    p = Path(import_root) / "aliases.json"
    if p.exists():
        try:
            for src, cols in json.loads(p.read_text(encoding="utf-8")).items():
                for fld, rx in cols.items():
                    cfg.setdefault(src, {})[fld] = cfg.get(src, {}).get(fld, "") + "|" + rx if fld in cfg.get(src, {}) else rx
        except ValueError:
            pass
    return cfg


def _rows(path: Path) -> list:
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
        return rows
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "gb18030", "cp932", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("не удалось определить кодировку")
    delim = max([",", ";", "\t"], key=lambda d: text[:4000].count(d))
    return [r for r in csv.reader(io.StringIO(text), delimiter=delim)]


def _header(rows: list, cols: dict) -> tuple:
    """Строка заголовка = первая из 10, где распознано больше всего колонок."""
    best = (0, -1, {})
    for i, r in enumerate(rows[:10]):
        mapping = {}
        for j, c in enumerate(r):
            h = str(c or "").strip().lower()
            if not h:
                continue
            for fld, rx in cols.items():
                if fld not in mapping.values() and re.search(rx, h, re.I):
                    mapping[j] = fld
                    break
        if len(mapping) > best[0]:
            best = (len(mapping), i, mapping)
    return best[1], best[2]


def _date(v) -> Optional[str]:
    if v is None or v == "":
        return None
    if isinstance(v, (dt.datetime, dt.date)):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    m = re.search(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.search(r"\b(\d{8})\b", s)
    if m:
        return f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:]}"
    # Только месяц: «March 2024» (PMDA «Approved In»), «2024年3月», «2024-03» → «2024-03»
    m = re.search(r"(?i)\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{4})", s)
    if m:
        mon = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"].index(m.group(1).lower()) + 1
        return f"{m.group(2)}-{mon:02d}"
    m = re.search(r"(\d{4})(?:年|[-/.])(\d{1,2})月?$", s)
    if m and 1 <= int(m.group(2)) <= 12:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return None


def _in_period(d: str, a: str, b: str) -> bool:
    """Дата целиком или только месяц (тогда — если месяц пересекается с периодом)."""
    if len(d) == 7:
        return a[:7] <= d <= b[:7]
    return a <= d <= b


def _phase(v) -> str:
    """Фаза из колонки выгрузки: «Phase 2» → II, «Phase 1/2», «第I/II期» → I/II, «Phase II/III», «2/3» → II/III."""
    t = str(v or "").strip()
    if not t:
        return ""
    t = re.sub(r"(?i)early\s+phase\s*1|phase\s*0", "phase 1", t)
    nums = sorted({_PHASE_NUM[(a or b or c).lower() if (a or b) else c]
                   for a, b, c in _PHASE_TOKEN.findall(t)})
    if not nums:
        return ""
    if len(nums) >= 2 and nums[-1] - nums[-2] == 1 and nums[-1] <= 3:
        return f"{_ROMAN[nums[-2]]}/{_ROMAN[nums[-1]]}"
    return _ROMAN[nums[-1]]


def _split(v) -> list:
    return [x.strip() for x in re.split(r"[;\n,，、/]+", str(v or "")) if x.strip()]


def collect(import_root: Path, snapshot) -> dict:
    """Копирует файлы из import/<код>/ в срез. Возвращает {код: [(имя файла, sha256)]}."""
    out = {}
    for code in SOURCES:
        d = Path(import_root) / code
        if not d.exists():
            continue
        for p in sorted(d.iterdir()):
            if p.suffix.lower() not in (".csv", ".xlsx", ".xlsm", ".tsv", ".txt"):
                continue
            dst_dir = snapshot.folder / "raw" / code
            dst_dir.mkdir(parents=True, exist_ok=True)
            atomic_copy(p, dst_dir / p.name)
            sha = hashlib.sha256((dst_dir / p.name).read_bytes()).hexdigest()    # сумма той копии, что в срезе
            mtime = dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%dT%H:%M:%S")
            atomic_write_json(dst_dir / (p.name + ".meta.json"),
                              {"url": SOURCES[code]["url"], "status": "ручная выгрузка", "file": p.name,
                               "retrieved_at": mtime, "sha256": sha})
            out.setdefault(code, []).append((p.name, sha))
    return out


def parse_snapshot(snapshot, import_root: Path, date_from: str, date_to: str) -> dict:
    """Разбирает ручные выгрузки среза. Возвращает trials, events, approvals, rf (ГРЛС/патенты/цены), problems."""
    cols_all = aliases(import_root)
    res = {"trials": [], "events": [], "approvals": [], "grls": [], "patents": [], "prices": [], "problems": [],
           "files": []}
    for code, spec in SOURCES.items():
        for path, meta in snapshot.raw_files(code):
            kind, cols = spec["kind"], cols_all.get(code, {})
            try:
                rows = _rows(path)
            except Exception as e:
                res["problems"].append(f"{spec['title']} / {path.name}: не прочитан ({e})")
                continue
            h, mapping = _header(rows, cols)
            missing = [f for f in REQUIRED[kind] if f not in mapping.values()]
            unknown = [str(c) for j, c in enumerate(rows[h] if h >= 0 else []) if j not in mapping and c]
            res["files"].append({"source": code, "file": path.name, "rows": max(len(rows) - h - 1, 0),
                                 "recognized": sorted(set(mapping.values())), "unrecognized": unknown[:20]})
            if missing:
                res["problems"].append(f"{spec['title']} / {path.name}: не найдены колонки {', '.join(missing)} — "
                                       f"добавьте заголовок в import/aliases.json")
                continue
            ret = meta.get("retrieved_at")
            for r in rows[h + 1:]:
                rec = {f: (r[j] if j < len(r) else None) for j, f in mapping.items()}
                if not any(v not in (None, "") for v in rec.values()):
                    continue
                cite = f"{path.name}, строка с {REQUIRED[kind][0]}={rec.get(REQUIRED[kind][0])}"
                if kind == "trials":
                    _trial(code, spec, rec, ret, cite, date_from, date_to, res)
                elif kind == "approvals":
                    _approval(code, spec, rec, ret, cite, date_from, date_to, res)
                else:
                    rec = {k: (v if isinstance(v, (int, float)) else str(v).strip() if v is not None else None)
                           for k, v in rec.items()}
                    rec.update({"source": code, "file": path.name, "retrieved_at": ret, "url": rec.get("url") or spec["url"]})
                    if kind == "grls":
                        rec["date"] = _date(rec.get("date"))
                    if kind == "patents":
                        rec["until"] = _date(rec.get("until")) or (str(rec.get("until") or "") or None)
                    if kind == "prices":
                        rec["date"] = _date(rec.get("date"))
                    res[{"grls": "grls", "patents": "patents", "prices": "prices"}[kind]].append(rec)
    return res


def _trial(code, spec, rec, ret, cite, a, b, res):
    tid = str(rec.get("trial_id") or "").strip()
    if not tid:
        return
    ids = [tid] + re.findall(r"NCT\d{8}|jRCT\w+|ChiCTR\w+|CTR\d+|UMIN\d+", str(rec.get("secondary_ids") or ""))
    names = _split(rec.get("interventions"))
    t = Trial(source=code, trial_id=tid, ids=list(dict.fromkeys(ids)), title=str(rec.get("title") or ""),
              phase=_phase(rec.get("phase")), status=str(rec.get("status") or ""),
              conditions=_split(rec.get("conditions"))[:5],
              interventions=[{"name": n, "type": "DRUG", "other_names": [], "description": ""} for n in names],
              sponsor=str(rec.get("sponsor") or ""), countries=[spec["country"]],
              start_date=_date(rec.get("start_date")), first_posted=_date(rec.get("first_posted")),
              last_update=_date(rec.get("last_update")), url=spec["url"], retrieved_at=ret)
    res["trials"].append(t)
    if names and t.first_posted and a <= t.first_posted <= b:
        kind = "phase3_start" if "III" in t.phase else "phase2_start" if "II" in t.phase else "new_protocol"
        res["events"].append(Event(type=kind, molecule_names=names, title=t.title, source=code, source_url=spec["url"],
                                   source_field=cite, event_date=t.start_date or t.first_posted,
                                   publication_date=t.first_posted, retrieved_at=ret, trial_id=tid,
                                   country=spec["country"], detail=f"фаза {t.phase or '?'}", confirmation=CONFIRMED))


def _approval(code, spec, rec, ret, cite, a, b, res):
    names = _split(rec.get("names")) + _split(rec.get("brand"))
    d = _date(rec.get("date"))
    typ = str(rec.get("type") or "")
    ap = Approval(source=code, application=str(rec.get("brand") or rec.get("names") or ""), names=names,
                  sponsor=str(rec.get("sponsor") or ""), dosage_forms=_split(rec.get("dosage_form")), routes=[],
                  submissions=[{"type": typ, "status": "AP", "date": d}], url=str(rec.get("url") or spec["url"]),
                  retrieved_at=ret)
    res["approvals"].append(ap)
    if names and d and _in_period(d, a, b):
        kind = "new_indication" if re.search(r"indication|効能|适应症|新効能|supplement", typ, re.I) else "approval"
        res["events"].append(Event(type=kind, molecule_names=names, title=", ".join(names[:2]), source=code,
                                   source_url=ap.url, source_field=cite, event_date=d, publication_date=d,
                                   retrieved_at=ret, country=spec["country"], detail=typ, confirmation=CONFIRMED))
