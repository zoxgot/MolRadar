"""Отбор до экономики и клинический балл.

Отбор: детерминированные правила, срабатывает первое (как в радаре v2, плюс фильтр «вне темы»
и порог по стадии). Клинический балл: если клинотдел уже поставил оценку (лист «Оценка»),
берётся она; иначе считается автооценка по той же методике (5 критериев и веса), с
обоснованием по каждому критерию. Автооценка ориентировочная: её должен подтвердить клинотдел.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .model import Molecule
from .parsing import NUM, num

DEFAULT_WEIGHTS = {"design": 0.25, "effect": 0.35, "safety": 0.15, "applicability": 0.15, "negative": 0.10}
CRITERIA_RU = {"design": "Надёжность дизайна", "effect": "Величина эффекта", "safety": "Безопасность",
               "applicability": "Применимость", "negative": "Негативные сигналы"}

DECISION_CALC = "В расчёт"
DECISION_PARTNER = "Лицензия / партнёрство"
DECISION_EARLY = "Ранний вход"
DECISION_WATCH = "Наблюдать"
DECISION_EXCLUDE = "Исключить"


@dataclass
class Screen:
    decision: str
    reason: str
    warnings: list = field(default_factory=list)


def screen(mol: Molecule, min_stage_order: float = 3.5, min_stage_name: str = "III фаза (успешно)",
           oncology_only: bool = False) -> Screen:
    """oncology_only — режим therapeutic_scope = «онкология» (по умолчанию радар смотрит все направления)."""
    w = list(mol.parse_notes)
    if oncology_only and not mol.oncology:
        return Screen(DECISION_EXCLUDE, "вне темы онкологии (охват — только онкология)", w)
    if mol.rf_registered:
        return Screen(DECISION_EXCLUDE, "уже зарегистрирован в РФ (ГРЛС): конкурент, а не кандидат", w)
    if mol.regulator_refusal:
        return Screen(DECISION_WATCH, "отказ регулятора", w)
    if mol.stage_order < min_stage_order:
        if mol.stage_order >= 1.0:
            # I–III фаза: отдельная ветка раннего входа (early.py) — вероятность регистрации и сигнал у людей
            return Screen(DECISION_EARLY, f"ранняя стадия: {mol.stage}; оценка для раннего входа "
                                          f"(полная экономика — с этапа «{min_stage_name}»)", w)
        return Screen(DECISION_WATCH, f"доклиника: данных у людей нет; ранний вход оценивается с I фазы", w)
    if mol.small_molecule is False:
        return Screen(DECISION_PARTNER, f"{mol.modality}: биотехнологическая модель затрат, производство не считается", w)
    if mol.small_molecule is None:
        return Screen(DECISION_WATCH, "тип препарата не распознан: уточнить в таблице", w)
    reason = f"{mol.modality}; стадия: {mol.stage}"
    reason += "; в РФ не зарегистрирован" if mol.rf_registered is False else "; статус в ГРЛС не проверен"
    return Screen(DECISION_CALC, reason, w)


# --------------------------------------------------------------- клинический балл
@dataclass
class ClinicalScore:
    scores: dict
    basis: dict
    total: Optional[float]
    signal: str
    source: str  # «клинический фильтр …», «клинотдел (файл / лист)» или «автооценка»
    details: Optional[dict] = None                         # подробности клинического фильтра
    alternatives: list = field(default_factory=list)       # другие оценки той же молекулы для сверки


def signal_of(total: Optional[float]) -> str:
    if total is None:
        return "не оценивается"
    if total >= 0.70:
        return "сильный"
    if total >= 0.55:
        return "умеренный"
    return "слабый"


def _total(scores: dict, weights: dict) -> Optional[float]:
    if any(scores.get(k) is None for k in weights):
        return None
    return round(sum(scores[k] * weights[k] for k in weights), 4)


def _first_int(s: str) -> Optional[int]:
    m = re.search(r"\d+", s or "")
    return int(m.group(0)) if m else None


# Только непосредственно указанное значение ORR, а не проценты внутри пояснения/ДИ.
_ORR = re.compile(
    r"\bORR\b\s*(?:\((?:[^()\r\n]|\([^()\r\n]*\))*\)\s*)*"
    r"(?:[:=–—]\s*)?(?:(?:составил[аио]?|составляет|равен|равна|was|is|of)\s*)?"
    r"(?:[:=]\s*)?" + NUM + r"\s*%(?!\s*(?:CI\b|ДИ\b|confidence\s+interval|доверительн))",
    re.I,
)


def parse_orr(text: str) -> list[float]:
    """Явные точечные значения ORR в процентах. [] — нет данных, [0.0] — измеренный ноль."""
    return [v for x in _ORR.findall(text or "") if 0 <= (v := num(x)) <= 100]


def _auto_score(mol: Molecule):
    """Автооценка по тексту таблицы. Шкалы повторяют правила из листа «Оценка» клинотдела там,
    где они известны (однорукавное 0,4, +0,1 при N≥100; нет данных о безопасности 0,5; НЯ≥3 ст.
    не более 25% -> 0,7; мультирегиональное +0,25; доза не оптимизирована 0,5). Остальные
    пороги — допущение, отмечено в обосновании."""
    sc, bs = {}, {}
    trials = mol.trials
    eff_text = mol.text("efficacy")
    saf_text = mol.text("safety")
    all_design = " ".join(t.get("design", "") for t in trials).lower()

    # 1. Дизайн
    rct = [t for t in trials if re.search(r"рки|рандомиз", t.get("design", ""), re.I)
           and not re.search(r"по дозам", t.get("design", ""), re.I)]
    ns = [_first_int(t.get("n", "")) or 0 for t in trials]
    if rct:
        best = max(rct, key=lambda t: _first_int(t.get("n", "")) or 0)
        n = _first_int(best.get("n", "")) or 0
        ph3 = "iii" in best.get("phase", "").lower()
        v = 0.6 + (0.2 if ph3 else 0) + (0.1 if n >= 300 else 0)
        sc["design"] = round(min(v, 1.0), 2)
        bs["design"] = f"РКИ{' III фазы' if ph3 else ''}, N={n}: 0,6{' +0,2' if ph3 else ''}{' +0,1 (N≥300)' if n >= 300 else ''} (шкала для РКИ — допущение)"
    elif trials:
        n = max(ns) if ns else 0
        sc["design"] = 0.5 if n >= 100 else 0.4
        bs["design"] = f"однорукавное, N={n}: 0,4{' +0,1 (N≥100)' if n >= 100 else ''}"
    else:
        sc["design"] = None
        bs["design"] = "нет листа «Исследования» и оценки клинотдела"

    # 2. Эффект (по аналогии с ESMO-MCBS, ориентировочно)
    hrs = [num(x) for x in re.findall(r"HR\s*" + NUM, eff_text)]
    orrs = parse_orr(eff_text)
    if hrs:
        hr = min(hrs)
        v = 1.0 if hr <= 0.5 else 0.67 if hr <= 0.65 else 0.33 if hr <= 0.8 else 0.0
        sc["effect"] = v
        bs["effect"] = f"РКИ, лучший HR {hr:g}: {v:g} (≤0,5→1; ≤0,65→0,67; ≤0,8→0,33; ориентировочно)"
    elif orrs:
        orr = max(orrs)
        v = 0.67 if orr >= 60 else 0.33 if orr >= 35 else 0.0
        sc["effect"] = v
        bs["effect"] = f"однорукавное, лучший ORR {orr:g}%: {v:g} (≥60%→0,67; ≥35%→0,33; ориентировочно)"
    elif re.search(r"первичн\w*\s+(конечн\w*\s+)?точк\w*\s+не\s+достигнут|primary\s+endpoint\s+(was\s+)?not\s+met|"
                   r"не\s+показал\w*\s+(статистически\s+)?значим", eff_text, re.I):
        sc["effect"] = 0.0
        bs["effect"] = "первичная точка не достигнута: 0"
    elif re.search(r"первичн\w*\s+(конечн\w*\s+)?точк\w*\s+достигнут|primary\s+endpoint\s+(was\s+)?met|"
                   r"статистически\s+значим|p\s*[<≤]\s*0[.,]0[0-5]", eff_text, re.I):
        # Вне онкологии HR и ORR обычно нет: эффект — достигнута ли первичная точка (как форма P критериев v1.3)
        sc["effect"] = 0.67
        bs["effect"] = ("первичная точка достигнута (по тексту «Эффективность»): 0,67 — как превосходство над "
                        "плацебо; против активного контроля клинотдел может поставить 1,0 (ориентировочно)")
    else:
        sc["effect"] = None
        bs["effect"] = "нет данных об эффекте: оценка не выставлена"

    # 3. Безопасность
    m = re.search(r"НЯ\s*≥\s*3\s*ст[^%]*?" + NUM + r"\s*%", saf_text)
    m_sae = re.search(r"[Сс]ерь[её]зные НЯ\s*" + NUM + r"\s*%", saf_text)
    if m or m_sae:
        pct = num((m or m_sae).group(1))
        what = "НЯ ≥3 ст." if m else "серьёзные НЯ (вместо НЯ ≥3 ст.)"
        v = 0.85 if pct <= 15 else 0.7 if pct <= 25 else 0.5 if pct <= 40 else 0.3 if pct <= 55 else 0.1
        fatal = re.search(r"летальные\s*" + NUM + r"\s*%", saf_text)
        note = ""
        if fatal and num(fatal.group(1)) >= 5:
            v = max(0.0, v - 0.1)
            note = f"; летальные {fatal.group(1)}% → −0,1"
        sc["safety"] = round(v, 2)
        bs["safety"] = f"{what} {pct:g}%: {v:g}{note}"
    else:
        sc["safety"] = 0.5
        bs["safety"] = "нет данных: 0,5"

    # 4. Применимость
    v, parts = 0.0, []
    if re.search(r"многонац|глобальн|мультирегион|\d+\s*стран", all_design):
        v += 0.25; parts.append("многонациональное +0,25")
    if re.search(r"bicr|независим", " ".join(t.get("endpoint", "") for t in trials).lower()):
        v += 0.25; parts.append("независимая оценка +0,25")
    if re.search(r"прямое сравнение (со стандартом рф|с )", mol.text("rf_compare").lower()) and not re.search(
            r"прямого сравнения нет", mol.text("rf_compare").lower()):
        v += 0.25; parts.append("есть прямое сравнение со стандартом РФ +0,25")
    sc["applicability"] = min(v, 1.0)
    bs["applicability"] = ("; ".join(parts) or "одна страна/нет данных: 0") + " (часть правил — допущение)"

    # 5. Негативные сигналы
    txt = " ".join([mol.text("world_status", "efficacy", "comment")]).lower()
    if mol.regulator_refusal or re.search(r"приостановлен|suspended|прекращен", txt):
        sc["negative"], bs["negative"] = 0.0, "отказ регулятора или приостановка исследования: 0"
    elif re.search(r"нет значимого выигрыша в ов|граница значимости не пройдена|выигрыша в ов нет", txt):
        sc["negative"], bs["negative"] = 0.5, "выигрыш в ОВ не доказан: 0,5"
    elif mol.stage_order < 2:
        sc["negative"], bs["negative"] = 0.5, "ранняя фаза, доза не оптимизирована: 0,5"
    else:
        sc["negative"], bs["negative"] = 1.0, "негативных сигналов в таблице нет: 1,0"
    return sc, bs


def clinical_score(mol: Molecule, weights: Optional[dict] = None) -> ClinicalScore:
    weights = weights or DEFAULT_WEIGHTS
    if mol.given_scores:
        sc = mol.given_scores["scores"]
        total = _total(sc, weights)
        return ClinicalScore(sc, mol.given_scores.get("basis", {}), total, signal_of(total),
                             f"клинотдел ({mol.given_scores['source']})")
    sc, bs = _auto_score(mol)
    total = _total(sc, weights)
    return ClinicalScore(sc, {CRITERIA_RU[k]: v for k, v in bs.items()}, total, signal_of(total),
                         "автооценка по тексту таблицы (проверить клинотделом)")
