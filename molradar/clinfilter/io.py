"""Чтение и проверка клинических данных для фильтра: CSV клинической команды или листы Excel.

Тип таблицы определяется по колонкам, а не по имени файла или листа:
  * есть trial_id и design           -> результаты исследований (clinical_evidence)
  * есть event_type                  -> негативные события (negative_events)
  * есть molecule_id и preferred_name -> справочник молекул (molecules)
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
from dataclasses import dataclass, field
from typing import Optional

from .engine import BOOL_COLS

NUM_COLS = {"n", "orr", "dor_months", "pfs_months", "pfs_hr", "pfs_hr_ci_lower", "pfs_hr_ci_upper",
            "pfs_control_months", "pfs_gain_months", "os_hr", "os_hr_ci_lower", "os_hr_ci_upper",
            "os_control_months", "os_gain_months", "g3_ae_rate"}
DATE_COLS = {"publication_date", "retrieved_at", "event_date"}
PCT_COLS = {"orr", "g3_ae_rate"}
DESIGNS = {"rct_blind", "rct_open", "single_arm"}
EMPTY = {"", "null", "none", "nan", "n/a", "н/д"}


def table_kind(header) -> Optional[str]:
    h = {str(c).strip().lower() for c in header if c is not None}
    if {"trial_id", "design"} <= h:
        return "evidence"
    if "event_type" in h:
        return "events"
    if {"molecule_id", "preferred_name"} <= h:
        return "molecules"
    return None


def _date(v) -> Optional[str]:
    if isinstance(v, (dt.datetime, dt.date)):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)  # 29.11.2026 -> ISO
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return s


def _num(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "").replace(" ", "")
    s = s.rstrip("%")
    try:
        return float(s.replace(",", "."))  # десятичная запятая допускается
    except ValueError:
        return str(v).strip()


def _bool(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "1", "да", "1.0")


def clean_row(raw: dict) -> dict:
    out = {}
    for k, v in raw.items():
        if k is None:
            continue
        k = str(k).strip()
        if v is None or (isinstance(v, str) and v.strip().lower() in EMPTY):
            out[k] = None
        elif k in BOOL_COLS:
            out[k] = _bool(v)
        elif k in NUM_COLS:
            out[k] = _num(v)
        elif k in DATE_COLS:
            out[k] = _date(v)
        else:
            out[k] = str(v).strip() if not isinstance(v, str) else v.strip()
    for c in BOOL_COLS:
        out.setdefault(c, None)
    return out


@dataclass
class ClinData:
    molecules: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    events: list = field(default_factory=list)
    sources: list = field(default_factory=list)     # (файл, лист, тип, строк)
    problems: list = field(default_factory=list)    # тексты ошибок заполнения

    def add(self, kind: str, rows: list, fname: str, sheet: str = ""):
        getattr(self, kind).extend(clean_row(r) for r in rows if any(v not in (None, "") for v in r.values()))
        self.sources.append((fname, sheet, kind, len(rows)))

    @property
    def empty(self) -> bool:
        return not self.evidence


def read_csv(path: str, data: ClinData):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        data.problems.append(f"{os.path.basename(path)}: не удалось прочитать кодировку (нужен UTF-8)")
        return
    sample = text[:4096]
    delim = ";" if sample.count(";") > sample.count(",") else ","
    rows = list(csv.DictReader(io.StringIO(text), delimiter=delim))
    if not rows:
        return
    kind = table_kind(rows[0].keys())
    if kind:
        data.add(kind, rows, os.path.basename(path))


def read_xlsx_sheets(fname: str, sheets: list, data: ClinData) -> set:
    """sheets: [(title, rows)]. Возвращает названия листов, которые забрал фильтр."""
    taken = set()
    for title, rows in sheets:
        if not rows:
            continue
        kind = table_kind(rows[0])
        if not kind:
            continue
        header = [str(c).strip() if c is not None else None for c in rows[0]]
        dicts = [{h: (r[j] if j < len(r) else None) for j, h in enumerate(header) if h} for r in rows[1:]]
        data.add(kind, dicts, fname, title)
        taken.add(title)
    return taken


# ---------------------------------------------------------------- проверка заполнения
def validate(data: ClinData, cfg: dict) -> list:
    """Ошибки, которые меняют балл молча (см. «Типичные ошибки» в инструкции клинической команды)."""
    p = list(data.problems)
    mol_ids = {m["molecule_id"] for m in data.molecules}
    ev_pairs = {(r.get("molecule_id"), r.get("indication")) for r in data.evidence}
    known_events = set(cfg["stop_flags"]) | set(cfg["k5"]["signals"]) | set(cfg["k5"]["zero_on"])
    date_rx = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
    for r in data.evidence:
        t = r.get("trial_id")
        if mol_ids and r.get("molecule_id") not in mol_ids:
            p.append(f"{t}: molecule_id «{r.get('molecule_id')}» нет в справочнике молекул")
        if r.get("design") not in DESIGNS:
            p.append(f"{t}: неизвестный design «{r.get('design')}» (нужно: {', '.join(sorted(DESIGNS))})")
        for c in NUM_COLS:
            v = r.get(c)
            if isinstance(v, str):
                p.append(f"{t}: {c} = «{v}» — не число")
            elif c in PCT_COLS and isinstance(v, float) and 0 < v <= 1:
                p.append(f"{t}: {c} = {v:g} — похоже на долю, а нужны проценты ({v * 100:g})")
        for c in ("publication_date", "retrieved_at"):
            v = r.get(c)
            if v is not None and not date_rx.match(str(v)):
                p.append(f"{t}: {c} = «{v}» — не дата YYYY-MM-DD / YYYY-MM / YYYY")
        if r.get("primary_met") is not None and r.get("design") not in ("rct_blind", "rct_open"):
            p.append(f"{t}: primary_met заполнено для несравнительного исследования — первичная точка "
                     f"оценивается только в РКИ (форма P)")
        if r.get("primary_comparator") not in (None, "placebo", "active"):
            p.append(f"{t}: primary_comparator = «{r.get('primary_comparator')}» (нужно: placebo или active)")
        if r.get("primary_type") not in (None, "superiority", "non_inferiority"):
            p.append(f"{t}: primary_type = «{r.get('primary_type')}» (нужно: superiority или non_inferiority)")
        if r.get("design") in ("rct_blind", "rct_open") and r.get("pfs_hr") is not None \
                and r.get("pfs_hr_ci_lower") is None and cfg["k2"].get("hr_basis") == "ci_lower":
            p.append(f"{t}: нет нижней границы 95% ДИ HR (pfs_hr_ci_lower) — степень ESMO посчитана по точечной HR")
    for e in data.events:
        eid = e.get("event_id")
        if e.get("event_type") not in known_events:
            p.append(f"{eid}: тип события «{e.get('event_type')}» не задан в критериях — не учитывается")
        if (e.get("molecule_id"), e.get("indication")) not in ev_pairs:
            p.append(f"{eid}: показание «{e.get('indication')}» не совпадает ни с одной строкой результатов "
                     f"{e.get('molecule_id')} — событие не учитывается")
    return p


def aliases(mol_row: dict) -> list:
    """Все названия молекулы из справочника: МНН, синонимы, коды разработки."""
    out = [mol_row.get("preferred_name") or ""]
    for c in ("synonyms", "development_codes"):
        v = mol_row.get(c)
        if not v:
            continue
        try:
            items = json.loads(v)
        except (TypeError, ValueError):
            items = re.split(r"[;,]", str(v))
        out += [str(x).strip() for x in items if str(x).strip()]
    return [x for x in out if x]
