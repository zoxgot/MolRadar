"""Ветка раннего входа: молекулы I–III фазы, по которым ещё рано считать полную экономику.

Задача кейса — рекомендовать, что брать в работу, по данным I и II фаз. Раньше всё ниже
«III фаза (успешно)» автоматически уходило в «Наблюдать». Теперь такие молекулы проходят
отдельный отбор под ранний вход (опцион или лицензия на права в РФ/ЕАЭС до регистрации в мире):

  1. стоп-сигналов нет (отказ регулятора, стоп-флаг клинического фильтра);
  2. историческая вероятность дойти до регистрации со стадии в области молекулы (LOA, BIO 2021;
     в онкологии с поправкой на биомаркер, Wong 2019) не ниже порога early_min_loa. По умолчанию
     порог выключен (0%): на исторической проверке порог 10% отсекал поровну будущих регистраций и провалов.
     LOA остаётся главным ключом сортировки и входит в экономику;
  3. есть сигнал эффективности у людей: балл «Величина эффекта» ≥ early_min_effect
     (однорукавное: ORR ≥ 35%; РКИ: HR ≤ 0,8 или достигнута первичная точка);
  4. переносимость приемлема: балл «Безопасность» ≥ early_min_safety
     (0,3 = нежелательные явления ≥ 3 степени не более чем у 55% пациентов; нет данных = 0,5).

Прошедшие получают решение «Ранний вход». Если для них заполнены допущения, экономика считается
с поправкой на стадию (вероятность и лишние годы до запуска) только по лицензионным путям: дженерик
на молекулу под патентом до регистрации невозможен. Тогда радар показывает и максимальный аванс,
который окупается при текущих допущениях: rNPV до аванса.

Пороги — настройки (лист «Настройки» файла допущений). Пороги эффекта и безопасности взяты из
методики клинотдела (те же шкалы, что в автооценке), а не подобраны под исторический набор;
результаты проверки на нём — docs/проверка_качества.md.
"""
from __future__ import annotations

from typing import Optional

from .screening import DECISION_EARLY, DECISION_WATCH, ClinicalScore, Screen

DEFAULTS = {
    "early_min_loa": 0.0,
    "early_min_effect": 0.33,
    "early_min_safety": 0.30,
}


def _num(setting, key) -> float:
    try:
        v = float(str(setting(key)).replace(",", ".").replace("%", ""))
    except (TypeError, ValueError):
        return DEFAULTS[key]
    return v / 100 if v > 1 else v


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%".replace(".", ",")


def _fmt(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def gate(scr: Screen, cs: ClinicalScore, loa: Optional[float], setting) -> Screen:
    """Решение для молекулы, которую первичный отбор направил в ветку раннего входа."""
    if scr.decision != DECISION_EARLY:
        return scr
    w = scr.warnings
    min_loa, min_eff, min_saf = (_num(setting, k) for k in ("early_min_loa", "early_min_effect", "early_min_safety"))
    d = cs.details or {}
    if d.get("decision_code") == "stop":
        what = ", ".join(f"{s['label']} ({s['country']})" for s in d.get("stop_flags", []))
        return Screen(DECISION_WATCH, f"ранний вход: стоп-флаг клинического фильтра ({what})", w)
    if loa is None:
        return Screen(DECISION_WATCH, "ранний вход: стадия не распознана, вероятность регистрации неизвестна", w)
    if min_loa > 0 and loa < min_loa:
        return Screen(DECISION_WATCH, f"ранний вход: вероятность регистрации со стадии {_pct(loa)} < порога "
                                      f"{_pct(min_loa)}", w)
    eff = (cs.scores or {}).get("effect")
    if eff is None:
        return Screen(DECISION_WATCH, "ранний вход: нет данных об эффекте у людей", w)
    if eff < min_eff:
        return Screen(DECISION_WATCH, f"ранний вход: сигнал эффективности слабый или не получен "
                                      f"(балл эффекта {_fmt(eff)} < {_fmt(min_eff)})", w)
    saf = (cs.scores or {}).get("safety")
    if saf is not None and saf < min_saf:
        return Screen(DECISION_WATCH, f"ранний вход: высокая токсичность (балл безопасности {_fmt(saf)} < "
                                      f"{_fmt(min_saf)})", w)
    return Screen(DECISION_EARLY, f"вероятность регистрации {_pct(loa)}, балл эффекта {_fmt(eff)}"
                                  + (f", безопасности {_fmt(saf)}" if saf is not None else ""), w)


def licence_only(paths: dict) -> dict:
    """Пути, доступные до регистрации молекулы в мире: без дженерика."""
    return {n: p for n, p in paths.items() if not getattr(p, "generic", False)}


def max_upfront(econ, inp) -> Optional[float]:
    """Сколько можно заплатить авансом за права сейчас, чтобы ожидаемый rNPV остался ≥ 0 (млн руб.).

    rNPV = −(разовые затраты + аванс) + PoS × дисконтированная маржа, то есть линеен по авансу:
    предельный аванс = ожидаемый rNPV (Monte Carlo) + аванс, заложенный в путь."""
    if not econ or not inp or econ.path not in inp.paths:
        return None
    return econ.chosen_stats["mean"] + inp.paths[econ.path].upfront_mln


REVISIT = {
    "III фаза": "итоговые результаты III фазы, подача заявки или одобрение FDA / NMPA / PMDA",
    "II фаза": "результаты II фазы (первичная точка, ORR, ВБП) или начало III фазы",
    "I/II фаза": "данные II части исследования или начало II фазы",
    "I фаза": "первые данные эффективности у людей и начало II фазы",
}
