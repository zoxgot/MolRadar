"""Главная функция: клинические таблицы + допущения -> рейтинг.

Использование из Python (так же её будет вызывать будущее приложение):

    from molradar import run_radar
    result = run_radar(["клиника.xlsx", "онкорадар.xlsx"], assumptions="допущения.xlsx")
    result.ranking            # список словарей: строки итоговой таблицы
    result.to_excel("радар.xlsx")
"""
from __future__ import annotations

import copy
import datetime as _dt
import zlib
from dataclasses import dataclass, field
from typing import Iterable, Optional

from .assumptions import (LABELS, REQUIRED_MOLECULE_KEYS, Assumptions, apply_workbook, builtin, profile_of,
                          fill_from_clinical, write_workbook)
from .economics import MOLECULE_FUNNEL, EconInputs, EconResult, evaluate
from .model import KIND_ASSUMPTION, KIND_MISSING, KIND_PLACEHOLDER, Molecule, Param
from .parsing import STAGE_BY_NAME, describe, parse_duration_months
from . import areas, clinlink, company, early
from .readers import ClinicalBook, read_clinical
from .screening import (DECISION_CALC, DECISION_EARLY, DECISION_EXCLUDE, DECISION_PARTNER, DECISION_WATCH, ClinicalScore, Screen,
                        clinical_score, screen)

FINALIST_PROB = 0.6      # вероятность окупиться, с которой молекула попадает во вкладку «Результат»
GROUP_ORDER = {"rnpv": 0, "missing": 1, DECISION_PARTNER: 2, DECISION_EARLY: 3, DECISION_WATCH: 4,
               DECISION_EXCLUDE: 5}


@dataclass
class MoleculeResult:
    mol: Molecule
    screen: Screen
    clinical: ClinicalScore
    econ: Optional[EconResult] = None
    econ_inputs: Optional[EconInputs] = None
    missing: list = field(default_factory=list)      # (параметр, что нужно, кто даёт)
    placeholders: list = field(default_factory=list)  # параметры-заглушки, использованные в расчёте
    group: str = ""
    recommendation: str = ""
    place: int = 0
    biomarker: Optional[bool] = None                  # отбор пациентов по биомаркеру
    closed_paths: dict = field(default_factory=dict)  # путь -> почему закрыт для этой молекулы
    fit: list = field(default_factory=list)           # соответствие профилю компании
    capacity: Optional[dict] = None                   # упаковок в год и доля мощности
    pre_gate: str = ""                                # решение отбора до клинического этапа
    finalist: bool = False                            # прошла клинику и экономику: rNPV > 0 и P(rNPV>0) ≥ порога
    loa: Optional[float] = None                       # вероятность регистрации со стадии в области молекулы
    max_upfront: Optional[float] = None               # ранний вход: предельный аванс за права, млн руб.


@dataclass
class RadarResult:
    results: list
    assumptions: Assumptions
    book: ClinicalBook
    created: str
    settings: dict
    clin: object = None                               # ClinLink: клинический фильтр

    @property
    def finalists(self) -> list:
        """Вкладка «Результат»: прошли клинический этап и экономику, по убыванию ожидаемого rNPV."""
        return sorted((r for r in self.results if r.finalist), key=lambda r: -r.econ.chosen_stats["mean"])

    @property
    def funnel(self) -> list:
        """Воронка отбора: (этап, сколько осталось, пояснение)."""
        rs = self.results
        ok = (DECISION_CALC, DECISION_PARTNER)
        return [
            ("Всего молекул", len(rs), "все молекулы из таблиц или найденные поиском"),
            ("Прошли первичный отбор", sum(r.pre_gate in ok for r in rs),
             "не в ГРЛС, нет отказа регулятора, стадия не ниже порога, тип препарата распознан"),
            ("Прошли клинический этап", sum(r.screen.decision in ok for r in rs),
             "нет стоп-флага, клинический балл ≥ 0,55, данных достаточно для оценки"),
            ("Экономика посчитана", sum(1 for r in rs if r.econ),
             "малые молекулы с заполненными допущениями; лицензионные — без расчёта производства"),
            ("Выгодные — во вкладке «Результат»", sum(1 for r in rs if r.finalist),
             f"ожидаемый rNPV > 0 и вероятность окупиться ≥ {FINALIST_PROB:.0%}"),
        ]

    @property
    def early_entry(self) -> list:
        """Ранний вход (I–III фаза): отдельная ветка рядом с воронкой, по убыванию предельного аванса и LOA."""
        return [r for r in self.results if r.screen.decision == DECISION_EARLY]

    @property
    def ranking(self) -> list:
        from .report import ranking_rows
        return ranking_rows(self)

    def to_excel(self, path: str):
        from .report import write_report
        write_report(self, path)

    def formula_model(self, path: str) -> int:
        """Excel с живыми формулами rNPV по каждой посчитанной молекуле (excel_model.py)."""
        from .excel_model import write_formula_model
        return write_formula_model(self, path)

    def assumptions_template(self, path: str):
        keys = [r.mol.key for r in self.results if r.screen.decision == DECISION_CALC]
        keys += [k for k in self.assumptions.molecules if k not in keys]
        write_workbook(self.assumptions, path, molecule_order=keys)


def stage_for(r: MoleculeResult, a: Assumptions):
    """Поправка на стадию с учётом терапевтической области (areas.stage_for)."""
    return areas.stage_for(a, r.mol, r.biomarker, str(a.setting("pos_biomarker")).lower().startswith("да")) \
        or STAGE_BY_NAME["Неизвестно"]


def _econ_inputs(r: MoleculeResult, a: Assumptions) -> Optional[EconInputs]:
    mol = r.mol
    meta = a.mol_meta.get(mol.key, {})
    pop_name = meta.get("population") or mol.population
    mparams = a.molecules.get(mol.key, {})
    params, funnel = {}, []
    if not pop_name or pop_name not in a.populations:
        r.missing.append(("population", "популяция и её воронка (лист «Популяции») не заданы", "эпидемиология"))
    else:
        for k, p in a.populations[pop_name].items():
            params[k] = p
            funnel.append(k)
    for k, p in a.common.items():
        params[k] = mparams.get(k, p)        # молекула может переопределить общее значение
    for k in REQUIRED_MOLECULE_KEYS:
        params[k] = mparams.get(k)
    # Вне онкологии пациентов обычно не отбирают по биомаркеру: шаги воронки «частота биомаркера» и
    # «доля тестируемых» = 1, если их не задали (раньше их приходилось вписывать вручную для каждой молекулы).
    if mol.area != areas.ONCOLOGY and mol.area and r.biomarker is not True:
        for k in ("biomarker_prevalence", "testing_coverage"):
            p = params.get(k)
            if p is None or not p.complete:
                params[k] = Param(1.0, 1.0, 1.0, KIND_ASSUMPTION,
                                  f"область «{mol.area}»: отбор пациентов по биомаркеру не найден — шаг воронки не "
                                  f"сужает популяцию; если отбор есть, задайте значение на листе «Молекулы»",
                                  "по умолчанию вне онкологии", *LABELS[k][:2])
    funnel += MOLECULE_FUNNEL
    for k, p in params.items():
        if p is None or not p.complete:
            label, _unit, who = LABELS.get(k, (k, "", "эпидемиология"))
            r.missing.append((k, label, who))
        elif p.kind == KIND_PLACEHOLDER:
            r.placeholders.append(k)
    if r.missing:
        return None
    stage = stage_for(r, a)
    paths = {}
    for n, p in a.paths.items():
        why = company.path_block_reason(p, mol, a.setting)
        if why:
            r.closed_paths[n] = why
        else:
            paths[n] = p
    if not paths:
        r.missing.append(("paths", "ни один путь вывода не подходит: " +
                          "; ".join(f"{n} — {w}" for n, w in r.closed_paths.items()), "регуляторика / технологи"))
        return None
    if r.screen.decision == DECISION_EARLY:
        for n, p in list(paths.items()):
            if p.generic:
                r.closed_paths[n] = "ранний вход: молекула ещё не зарегистрирована и под патентом — дженерик невозможен"
                del paths[n]
        if not paths:
            r.missing.append(("paths", "для раннего входа нет лицензионного пути", "регуляторика / юристы"))
            return None
    if any(p.generic for p in paths.values()):
        params["generic_price_ratio"] = company.generic_price_param(a.setting)
    return EconInputs(params=params, funnel_keys=funnel, paths=paths, stage=stage,
                      horizon_years=int(a.setting("horizon_years")), ramp=a.ramp,
                      dose_mg_per_day=mol.dose_mg_per_day)


def _recommend(r: MoleculeResult):
    if r.screen.decision == DECISION_EARLY:
        r.group = DECISION_EARLY
        revisit = early.REVISIT.get(r.mol.stage, "новое событие в реестрах")
        if r.econ:
            st = r.econ.chosen_stats
            if r.max_upfront is not None and r.max_upfront > 0:
                rec = (f"Ранний вход: обсудить опцион или лицензию на РФ/ЕАЭС; аванс окупается до "
                       f"{r.max_upfront:.1f} млн руб. (ожидаемый rNPV {st['mean']:+.1f} млн при текущем авансе)")
            else:
                rec = "Ранний вход не окупается при текущих допущениях: наблюдать до данных следующей фазы"
        else:
            rec = "Ранний вход: запросить у разработчика условия опциона на права в РФ/ЕАЭС"
            if r.missing:
                rec += (". Для оценки аванса заполнить допущения: " +
                        ", ".join(m[1] for m in r.missing[:3]) + (" и др." if len(r.missing) > 3 else ""))
        r.recommendation = rec + f". Пересмотр: {revisit}"
        return
    if r.econ:
        st = r.econ.chosen_stats
        levers = ", ".join(s["label"] for s in r.econ.sens[:2])
        if st["mean"] > 0 and st["prob_positive"] >= FINALIST_PROB:
            rec = f"Изучать дальше: путь «{r.econ.path}»"
            r.finalist = True
        elif st["mean"] > 0 or st["prob_positive"] >= 0.35:
            rec = f"Пограничный: уточнить главные рычаги ({levers})"
        else:
            rec = "Низкий приоритет при текущих допущениях"
        if r.placeholders:
            rec += f"; заглушек в расчёте: {len(r.placeholders)} (заменить реальными данными)"
        r.group, r.recommendation = "rnpv", rec
    elif r.screen.decision == DECISION_CALC:
        r.group = "missing"
        r.recommendation = "Посчитать после заполнения допущений: " + ", ".join(m[0] for m in r.missing)
    else:
        r.group = r.screen.decision
        r.recommendation = {
            DECISION_PARTNER: "Рассматривать лицензию / партнёрство (производство не считается)",
            DECISION_WATCH: "Наблюдать: " + r.screen.reason,
            DECISION_EXCLUDE: "Исключить: " + r.screen.reason,
        }[r.screen.decision]


def _sort_key(r: MoleculeResult):
    g = GROUP_ORDER[r.group]
    if r.group == DECISION_EARLY:
        return (g, -(r.max_upfront if r.max_upfront is not None else -1e9), -(r.loa or 0),
                -sum(1 for f in r.fit if f[1] == "да"), -(r.clinical.total or 0))
    if r.econ:
        return (g, -r.econ.chosen_stats["mean"])
    return (g, -(r.clinical.total if r.clinical.total is not None else -1))


def run_radar(clinical_files: Iterable[str], assumptions: Optional[str] = None,
              simulations: Optional[int] = None, seed: Optional[int] = None) -> RadarResult:
    files = list(clinical_files)
    book = read_clinical(files)
    a = builtin(profile_of(assumptions))
    if assumptions:
        a = apply_workbook(a, assumptions)
    if simulations is not None:
        if int(simulations) < 1:
            raise ValueError("Число симуляций Monte Carlo должно быть не меньше 1")
        a.settings["simulations"] = simulations
    if seed is not None:
        a.settings["seed"] = seed
    min_stage = a.stages.get(a.setting("min_stage")) or STAGE_BY_NAME["III фаза (успешно)"]
    link = clinlink.build(book, a.setting)
    use_gate = str(a.setting("clinical_gate")).lower().startswith("да")
    onc_only = str(a.setting("therapeutic_scope")).strip().lower().startswith("онко")

    results = []
    for mol in book.molecules.values():
        describe(mol)
        scr = screen(mol, min_stage.order, min_stage.name, oncology_only=onc_only)
        cs = clinical_score(mol, book.weights)
        pre_gate = scr.decision
        frows = link.rows_for(mol) if link.active else []
        if frows:
            cs = clinlink.filter_score(frows, link.cfg, [cs])
        # Этап 1 — клиника: правило отбора применяется к любому клиническому баллу (фильтр, клинотдел,
        # автооценка). Экономика (этап 2) считается только для молекул, прошедших этот этап.
        if use_gate:
            scr = clinlink.gate(scr, cs)
        r = MoleculeResult(mol=mol, screen=scr, clinical=cs, pre_gate=pre_gate)
        r.biomarker = clinlink.biomarker_selected(mol, cs)
        st = stage_for(r, a)
        r.loa = st.pos_multiplier if st and mol.stage != "Неизвестно" else None
        if scr.decision == DECISION_EARLY:
            scr = r.screen = early.gate(scr, cs, r.loa, a.setting)
        if scr.decision in (DECISION_CALC, DECISION_EARLY):
            fill_from_clinical(a, mol.key, mol.name, mol.population, parse_duration_months(mol.raw.get("duration", "")))
            inp = _econ_inputs(r, a)
            if inp is not None:
                r.econ_inputs = inp
                s = int(a.setting("seed")) + zlib.crc32(mol.key.encode()) % 100000
                r.econ = evaluate(inp, int(a.setting("simulations")), s, str(a.setting("path_choice")))
                r.capacity = company.capacity(mol, r.econ, a.setting)
                if scr.decision == DECISION_EARLY:
                    r.max_upfront = early.max_upfront(r.econ, inp)
        if a.setting("company_profile") == company.PROFILE_IZVARINO and scr.decision != DECISION_EXCLUDE:
            r.fit = company.portfolio_fit(mol, a.setting)
        _recommend(r)
        results.append(r)
    results.sort(key=_sort_key)
    for i, r in enumerate(results, 1):
        r.place = i
    return RadarResult(results=results, assumptions=a, book=book,
                       created=_dt.datetime.now().strftime("%d.%m.%Y %H:%M"),
                       settings={k: a.setting(k) for k in a.settings}, clin=link)
