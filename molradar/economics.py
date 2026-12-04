"""Экономическое ядро: воронка пациентов -> выручка -> rNPV по путям -> Monte Carlo.

Формулы совпадают с радаром v2/v3 (это проверяется тестом на цифрах из v3_report.md):
  * пациенты за год = произведение всех долей воронки;
  * новые пациенты равномерно по месяцам, каждый лечится duration месяцев;
  * выручка = пациенто-месяцы × цена × доля выхода на рынок (ramp) по годам;
  * rNPV = −разовые затраты + PoS × дисконтированная маржа.
Отличия от v3, которые включаются настройками:
  * путь выбирается заранее, по среднему rNPV в Monte Carlo (в v3 — лучший в каждой симуляции,
    что завышает ожидаемое значение); режим v3 доступен: path_choice="в каждой симуляции";
  * поправка на стадию для незарегистрированных молекул (множитель PoS и лишние годы до запуска);
  * горизонт и ramp задаются в файле допущений.
"""
from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass, field
from typing import Optional

from .model import Param, PathSpec, StageSpec

MOLECULE_FUNNEL = ["biomarker_prevalence", "testing_coverage", "line_share", "access_share", "prescription_share"]


@dataclass
class EconInputs:
    params: dict            # упорядоченный словарь Param (порядок важен для воспроизводимости MC)
    funnel_keys: list       # какие параметры перемножаются в воронке
    paths: dict             # имя -> PathSpec (уже отфильтрованы по патентам)
    stage: StageSpec
    horizon_years: int = 5
    ramp: list = field(default_factory=lambda: [0.25, 0.5, 0.75, 0.9, 1.0])
    dose_mg_per_day: Optional[float] = None


def _ramp(ramp, y):
    return ramp[y] if y < len(ramp) else 1.0


def compute(vals: dict, inp: EconInputs) -> dict:
    years = inp.horizon_years
    months = years * 12
    treated = 1.0
    for k in inp.funnel_keys:
        treated *= vals[k]
    starts = treated / 12.0
    dur = vals["duration_months"]
    on_therapy = [starts * min(m, dur) for m in range(1, months + 1)]
    pm_year = [sum(on_therapy[12 * y:12 * (y + 1)]) for y in range(years)]
    price = vals["price_per_month_rub"]
    rev_full = [pm * price / 1e6 for pm in pm_year]
    rev = [x * _ramp(inp.ramp, y) for y, x in enumerate(rev_full)]
    api_kg = [pm * _ramp(inp.ramp, y) * (inp.dose_mg_per_day or 0) * 30 / 1e6 for y, pm in enumerate(pm_year)]
    r = vals["discount_rate"]
    res = {}
    for name, p in inp.paths.items():
        delay = max(0.0, p.years_to_launch + vals["launch_shift_years"] + inp.stage.extra_years)
        pos = p.pos * inp.stage.pos_multiplier
        var = p.cogs + p.commercial + p.royalty
        ratio = vals.get("generic_price_ratio", 1.0) if getattr(p, "generic", False) else 1.0
        df = [(1 + r) ** -(delay + y + 1) for y in range(years)]
        pv_margin = sum(rev[y] * ratio * (1 - var) * df[y] for y in range(years))
        invest = p.one_time_mln + p.upfront_mln
        rnpv = -invest + pos * pv_margin
        # цена безубыточности — в единицах параметра «Цена месяца терапии» (цена оригинала):
        # для дженерика выручка = цена × соотношение цен, поэтому оно входит в знаменатель
        denom = pos * ratio * (1 - var) * sum(pm_year[y] * _ramp(inp.ramp, y) * df[y] for y in range(years))
        res[name] = dict(delay=delay, pos=pos, var=var, pv_margin=pv_margin, invest=invest, rnpv=rnpv,
                         price_ratio=ratio,
                         npv_norisk=pv_margin - invest,
                         be_price=invest * 1e6 / denom if denom > 0 else None,
                         demand_mult=invest / (pos * pv_margin) if pv_margin > 0 and pos > 0 else None)
    best = max(res, key=lambda n: res[n]["rnpv"]) if res else None
    return dict(treated_per_year=treated, steady_patients=starts * dur, pm_year=pm_year, rev_year=rev,
                api_kg_year=api_kg, paths=res, best_path=best,
                best_rnpv=res[best]["rnpv"] if best else None)


def scenario_values(params: dict, scenario: str) -> dict:
    return {k: p.value(scenario) for k, p in params.items()}


def _triangular(p: Param, rng: random.Random) -> float:
    lo, hi = min(p.low, p.high), max(p.low, p.high)
    mode = min(max(p.base, lo), hi)
    if lo == hi:
        return lo
    return rng.triangular(lo, hi, mode)


def _pct(sorted_x, q):
    if not sorted_x:
        return None
    idx = (len(sorted_x) - 1) * q
    lo = int(idx)
    hi = min(lo + 1, len(sorted_x) - 1)
    return sorted_x[lo] * (hi - idx) + sorted_x[hi] * (idx - lo)


def monte_carlo(inp: EconInputs, simulations: int, seed: int) -> dict:
    rng = random.Random(seed)
    per_path = {n: [] for n in inp.paths}
    best_values, wins = [], {n: 0 for n in inp.paths}
    for _ in range(simulations):
        vals = {k: _triangular(p, rng) for k, p in inp.params.items()}
        out = compute(vals, inp)
        for n, rr in out["paths"].items():
            per_path[n].append(rr["rnpv"])
        best_values.append(out["best_rnpv"])
        wins[out["best_path"]] += 1

    def stats(v):
        s = sorted(v)
        return dict(mean=statistics.mean(v), median=statistics.median(v), p10=_pct(s, .10), p90=_pct(s, .90),
                    prob_positive=sum(1 for x in v if x > 0) / len(v))

    return dict(simulations=simulations, seed=seed,
                path_stats={n: stats(v) for n, v in per_path.items()},
                per_simulation_best=stats(best_values),
                path_win_share={n: w / simulations for n, w in wins.items()})


def sensitivity(inp: EconInputs, path: str) -> list:
    """По одному параметру на low/high при остальных базовых; rNPV выбранного пути."""
    base_vals = scenario_values(inp.params, "base")
    base = compute(base_vals, inp)["paths"][path]["rnpv"]
    rows = []
    for k, p in inp.params.items():
        if p.low == p.high:
            continue
        lo = compute({**base_vals, k: p.low}, inp)["paths"][path]["rnpv"]
        hi = compute({**base_vals, k: p.high}, inp)["paths"][path]["rnpv"]
        if abs(hi - lo) < 1e-12:
            continue  # параметр не влияет на этот путь (например, цена дженерика на пути лицензии)
        rows.append(dict(param=k, label=p.label or k, rnpv_low=lo, rnpv_high=hi, base=base,
                         swing=abs(hi - lo)))
    rows.sort(key=lambda r: -r["swing"])
    return rows


@dataclass
class EconResult:
    path: str                    # выбранный путь
    path_choice: str
    base: dict                   # compute() на базовых значениях
    low: dict
    high: dict
    mc: dict
    sens: list
    stage: StageSpec

    @property
    def chosen_stats(self):
        return self.mc["path_stats"][self.path]


def evaluate(inp: EconInputs, simulations: int, seed: int, path_choice: str = "заранее") -> EconResult:
    base = compute(scenario_values(inp.params, "base"), inp)
    low = compute(scenario_values(inp.params, "low"), inp)
    high = compute(scenario_values(inp.params, "high"), inp)
    mc = monte_carlo(inp, simulations, seed)
    if path_choice == "в каждой симуляции":
        path = base["best_path"]
    else:
        path = max(mc["path_stats"], key=lambda n: mc["path_stats"][n]["mean"])
    return EconResult(path=path, path_choice=path_choice, base=base, low=low, high=high, mc=mc,
                      sens=sensitivity(inp, path), stage=inp.stage)
