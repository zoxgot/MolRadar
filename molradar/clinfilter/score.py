"""Клинический балл C (0–1) для одной записи клинических данных.

Детерминированно: одни и те же входы и конфиг дают один и тот же результат.
Пустое значение (None) = данных нет; такие поля попадают в список пробелов.

Новые ключи конфига v1.2 необязательны: если ключа нет, поведение совпадает с v1.1
(так config/clinical_criteria_v1.1.yaml воспроизводит прежний результат).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

RCT = ("rct_blind", "rct_open")


@dataclass
class Score:
    k1: float
    k2: float
    k3: float
    k4: float
    k5: float
    esmo_form: str
    esmo_grade: int
    clinical_score: float
    gaps: list[str] = field(default_factory=list)


def _val(row: dict, key: str) -> Any:
    v = row.get(key)
    if v is None:
        return None
    if isinstance(v, float) and v != v:  # NaN из pandas
        return None
    return v


# ---------- K1: надёжность дизайна ----------
def k1_design(design: str, n: Optional[int], cfg: dict) -> float:
    c = cfg["k1"]
    if design not in c["base"]:
        raise ValueError(f"Неизвестный дизайн: {design}")
    if n is None:
        return c["base"][design]
    small = c["small_rct"]
    if small["enabled"] and design in RCT and n < small["max_n"]:
        return small["value"]
    score = c["base"][design]
    if n >= c["large_n"]:
        score += c["large_n_bonus"]
    return round(min(score, 1.0), 4)


# ---------- K2: величина эффекта, ESMO-MCBS v1.1 ----------
def form3_grade(orr: Optional[float], dor: Optional[float], pfs: Optional[float]) -> int:
    """Форма 3 (однорукавные исследования). orr в %, dor и pfs в месяцах."""
    g = 0
    if pfs is not None:
        if pfs >= 6:
            g = max(g, 3)
        elif pfs >= 3:
            g = max(g, 2)
        elif pfs >= 2:
            g = max(g, 1)
    if orr is not None:
        if orr >= 60:
            g = max(g, 3)
        elif orr >= 20 and dor is not None and dor >= 9:
            g = max(g, 3)
        elif orr >= 40:
            g = max(g, 2)
        elif orr >= 20 and dor is not None and dor >= 6:
            g = max(g, 2)
        elif orr >= 20:
            g = max(g, 1)
        elif orr >= 10 and dor is not None and dor >= 6:
            g = max(g, 1)
    return g


def form2b_grade(hr: float, gain: float, control: float = 0.0) -> int:
    """Форма 2b (ВБП). Контроль <= 6 мес.: порог прироста 1,5 мес.; > 6 мес.: 3 мес."""
    need = 1.5 if control <= 6 else 3.0
    if hr <= 0.65 and gain >= need:
        return 3
    if hr <= 0.65:
        return 2
    return 1


def form2a_grade(hr: float, gain: float, control: float) -> int:
    """Форма 2a (ОВ), предварительная степень 1–4. Критерий «прирост доли живых
    на 2/3/5 лет >= 10%» не реализован: таких полей в данных нет."""
    if control <= 12:
        if hr <= 0.65:
            return 4 if gain >= 3 else 3 if gain >= 2 else 2 if gain >= 1.5 else 1
        return 2 if hr <= 0.70 and gain >= 1.5 else 1
    if control <= 24:
        if hr <= 0.70:
            return 4 if gain >= 5 else 3 if gain >= 3 else 2 if gain > 1.5 else 1
        return 1
    if hr <= 0.70:
        return 4 if gain >= 9 else 3 if gain > 6 else 2 if gain > 4 else 1
    return 2 if hr <= 0.75 and gain > 4 else 1


def _hr_for_grading(row: dict, prefix: str, c: dict, gaps: list[str]) -> float:
    """ESMO-MCBS сравнивает порог HR с нижней границей 95% ДИ. Если её нет —
    берётся точечная оценка (строже) и поле попадает в пробелы."""
    hr = _val(row, f"{prefix}_hr")
    if c.get("hr_basis", "point") != "ci_lower":
        return hr
    lo = _val(row, f"{prefix}_hr_ci_lower")
    if lo is None:
        gaps.append(f"{prefix}_hr_ci_lower")
        return hr
    return lo


def _ci_downgrade(row: dict, prefix: str, g: int, c: dict, gaps: list[str]) -> int:
    """Собственная поправка проекта (не ESMO): −1 степень при широком ДИ."""
    ci = _val(row, f"{prefix}_hr_ci_upper")
    if ci is None:
        gaps.append(f"{prefix}_hr_ci_upper")
    elif c["ci_downgrade"]["enabled"] and ci > c["ci_downgrade"]["hr_ci_upper_gt"]:
        g = max(g - 1, 0)
    return g


# ---------- K2 вне онкологии: форма P (первичная точка РКИ), с критериев v1.3 ----------
def formP_grade(met: bool, comparator: Optional[str], kind: Optional[str], grades: dict) -> int:
    """Степень 0–3. Достигнута первичная точка: превосходство над активным контролем — 3, над плацебо или
    неуточнённым контролем — 2, не хуже (non-inferiority) — 1. Не достигнута — 0."""
    if not met:
        return grades["not_met"]
    if (kind or "").startswith("non_inferiority"):
        return grades["non_inferiority"]
    if comparator == "active":
        return grades["superiority_active"]
    return grades["superiority_placebo"]


def formP_effect(row: dict, c: dict) -> tuple:
    gaps = [k for k in ("primary_comparator", "primary_type") if _val(row, k) is None]
    g = formP_grade(bool(row["primary_met"]), _val(row, "primary_comparator"), _val(row, "primary_type"), c["grades"])
    return round(g / 3, 4), "P", g, gaps


def k2_effect(row: dict, cfg: dict) -> tuple[Optional[float], str, int, list[str]]:
    """Возвращает (балл, форма, грейд, пробелы). Балл None = оценить нельзя."""
    c = cfg["k2"]
    gaps: list[str] = []
    design = row["design"]
    if design in RCT:
        # ОВ, если есть, имеет приоритет над ВБП (правило ESMO-MCBS)
        os_ok = c.get("form2a", False) and all(
            _val(row, k) is not None for k in ("os_hr", "os_control_months", "os_gain_months"))
        if os_ok:
            hr = _hr_for_grading(row, "os", c, gaps)
            g = form2a_grade(hr, _val(row, "os_gain_months"), _val(row, "os_control_months"))
            g = _ci_downgrade(row, "os", g, c, gaps)
            return round(g / 4, 4), "2a", g, gaps
        hr, ctrl = _val(row, "pfs_hr"), _val(row, "pfs_control_months")
        gain = _val(row, "pfs_gain_months")
        if hr is None and (c.get("formP") or {}).get("enabled") and _val(row, "primary_met") is not None:
            return formP_effect(row, c["formP"])
        if hr is None or ctrl is None or gain is None:
            return None, "2b", 0, ["нет HR, медианы ВБП в контроле или прироста ВБП"]
        if ctrl > c["form2b_max_control_pfs"] and not c.get("form2b_long_control", False):
            return None, "2b", 0, ["контроль ВБП > 6 мес.: форма 2b для этого случая не внесена"]
        hr = _hr_for_grading(row, "pfs", c, gaps)
        g = form2b_grade(hr, gain, ctrl)
        g = _ci_downgrade(row, "pfs", g, c, gaps)
        return round(g / 3, 4), "2b", g, gaps
    orr, dor, pfs = _val(row, "orr"), _val(row, "dor_months"), _val(row, "pfs_months")
    if orr is None and pfs is None:
        return None, "3", 0, ["нет ORR и ВБП"]
    for name, v in (("dor_months", dor), ("pfs_months", pfs)):
        if v is None:
            gaps.append(name)
    g = form3_grade(orr, dor, pfs)
    if row.get("add_on_single_arm") is True:
        g = min(g, c["add_on_single_arm_max_grade"])
    # Несравнительный эффект весит меньше сравнительного той же степени
    factor = c.get("single_arm_factor", 1.0)
    return round(g / 3 * factor, 4), "3", g, gaps


# ---------- K3: безопасность ----------
def k3_safety(g3_rate: Optional[float], fatal: Optional[bool], cfg: dict) -> tuple[float, list[str]]:
    c = cfg["k3"]
    gaps = []
    if g3_rate is None:
        s = c["missing"]
        gaps.append("g3_ae_rate")
    else:
        s = c["above_last"]
        for upper, value in c["thresholds"]:
            if g3_rate <= upper:
                s = value
                break
    if fatal is None:
        gaps.append("fatal_ae")
        # Неизвестно — частичный штраф, чтобы пропуск не был выгоднее «true»
        s = max(s - c.get("fatal_missing_penalty", 0.0), 0.0)
    elif fatal:
        s = max(s - c["fatal_penalty"], 0.0)
    return round(s, 4), gaps


# ---------- K4: применимость ----------
K4_ITEMS = ("biomarker_defined", "benchmark_beaten", "central_review", "multiregional")


def k4_applicability(row: dict, cfg: Optional[dict] = None) -> tuple[float, list[str]]:
    missing = ((cfg or {}).get("k4") or {}).get("missing_item", 0.0)
    gaps = [k for k in K4_ITEMS if _val(row, k) is None]
    s = sum(0.25 for k in K4_ITEMS if _val(row, k) is True) + missing * len(gaps)
    return round(s, 4), gaps


# ---------- K5: негативные сигналы ----------
def k5_signals(event_types: list[str], cfg: dict) -> float:
    c = cfg["k5"]
    if any(e in c["zero_on"] for e in event_types):
        return 0.0
    s = c["start"] - c["penalty"] * sum(1 for e in event_types if e in c["signals"])
    return max(s, 0.0)


def score_evidence(row: dict, event_types: list[str], cfg: dict) -> Optional[Score]:
    """Балл для одной записи clinical_evidence. NaN в clinical_score — эффект оценить нельзя."""
    k2, form, grade, gaps = k2_effect(row, cfg)
    if k2 is None:
        return Score(0, 0, 0, 0, 0, form, 0, float("nan"), gaps)
    k1 = k1_design(row["design"], _val(row, "n"), cfg)
    k3, g3 = k3_safety(_val(row, "g3_ae_rate"), _val(row, "fatal_ae"), cfg)
    k4, g4 = k4_applicability(row, cfg)
    k5 = k5_signals(event_types, cfg)
    w = cfg["weights"]
    c = w["K1"] * k1 + w["K2"] * k2 + w["K3"] * k3 + w["K4"] * k4 + w["K5"] * k5
    return Score(k1, k2, k3, k4, k5, form, grade, round(c, 3), gaps + g3 + g4)


def band(c: float, cfg: dict, k3: Optional[float] = None) -> str:
    """Полоса сигнала. Если задан gates.strong_min_k3, высокая токсичность
    не даёт «сильного» сигнала: полоса понижается до moderate."""
    b = cfg["bands"]
    if c >= b["strong"]:
        gate = (cfg.get("gates") or {}).get("strong_min_k3")
        if gate is not None and k3 is not None and k3 < gate:
            return "moderate"
        return "strong"
    if c >= b["moderate"]:
        return "moderate"
    return "weak"
