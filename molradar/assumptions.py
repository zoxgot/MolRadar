"""Допущения для экономики: встроенные значения, файл Excel для правки и их объединение.

Приоритет (от слабого к сильному):
  1. разбор клинической таблицы (длительность терапии, доза);
  2. встроенные значения радара v3 (assumptions_nsclc.json: НМРЛ и три молекулы);
  3. файл допущений Excel, который заполняет пользователь.
Пустая ячейка в файле не затирает значение, а оставляет предыдущее.
"""
from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from typing import Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .model import (KIND_ASSUMPTION, KIND_FROM_TABLE, KIND_MISSING, KIND_PLACEHOLDER, Param, PathSpec,
                    StageSpec)
from .company import COMPANY, PROFILE_IZVARINO, PROFILE_V3, company_paths
from .parsing import DEFAULT_STAGES
from .areas import DEFAULT_AREAS, AreaRates

STAGE_DEFAULTS = {s.name: s for s in DEFAULT_STAGES}
# Значения по умолчанию радара v3 (допущения без источника), чтобы узнать их в старых файлах
OLD_STAGE_DEFAULTS = {"Зарегистрирован": (1.0, 0.0), "Подана заявка": (0.9, 1.0), "III фаза (успешно)": (0.8, 2.0),
                      "III фаза": (0.55, 3.0), "II фаза": (0.3, 5.0), "I/II фаза": (0.15, 6.0),
                      "I фаза": (0.1, 7.0), "Доклиника": (0.05, 9.0), "Неизвестно": (0.0, 0.0)}

BUILTIN = os.path.join(os.path.dirname(__file__), "data", "builtin_nsclc_v3.json")

POPULATION_KEYS_NSCLC = ["lung_cancer_cases_per_year", "nsclc_share", "nonsquamous_share", "advanced_share"]
COMMON_KEYS = ["access_share", "prescription_share", "price_per_month_rub", "discount_rate", "launch_shift_years"]
REQUIRED_MOLECULE_KEYS = ["biomarker_prevalence", "testing_coverage", "line_share", "duration_months"]
OPTIONAL_MOLECULE_KEYS = ["prescription_share", "access_share", "price_per_month_rub"]

LABELS = {
    "biomarker_prevalence": ("Частота биомаркера в популяции", "доля", "клинотдел / эпидемиология"),
    "testing_coverage": ("Доля пациентов, у которых биомаркер реально проверяют", "доля", "клинотдел / лаборатории"),
    "line_share": ("Доля пациентов, подходящих под линию терапии", "доля", "клинотдел"),
    "duration_months": ("Длительность лечения одного пациента", "мес.", "клинотдел"),
    "prescription_share": ("Доля назначений среди пациентов с доступом", "доля", "клинотдел / маркетинг"),
    "access_share": ("Доля пациентов с доступом к терапии", "доля", "маркетинг / доступ"),
    "price_per_month_rub": ("Цена месяца терапии", "руб.", "экономисты"),
    "discount_rate": ("Ставка дисконтирования", "доля в год", "финансы"),
    "launch_shift_years": ("Сдвиг запуска (+ задержка, − раньше)", "лет", "регуляторика"),
}

DEFAULT_SETTINGS = {
    "company_profile": (PROFILE_IZVARINO, f"Профиль компании: «{PROFILE_IZVARINO}» (пути вывода и площадки компании) "
                                          f"или «{PROFILE_V3}» (исходные пути радара v3)"),
    **{k: tuple(v) for k, v in COMPANY["settings"].items()},
    "horizon_years": (5, "Горизонт расчёта, лет (в v3: 5, без терминальной стоимости)"),
    "ramp": ("25;50;75;90;100", "Доля целевого спроса по годам после запуска, %; после последнего года — 100%"),
    "simulations": (5000, "Число симуляций Monte Carlo"),
    "seed": (20261128, "Seed генератора: одинаковый seed = одинаковый результат"),
    "min_stage": ("III фаза (успешно)", "С какой стадии считать экономику (названия стадий — лист «Стадии»)"),
    "early_min_loa": ("0%", "Ранний вход (I–III фаза): минимальная историческая вероятность регистрации со стадии "
                            "в области молекулы. 0% — без порога: на исторической проверке порог 10% отсёк поровну будущих "
                            "регистраций и провалов (6 и 6) (docs/проверка_качества.md); вероятность используется для сортировки"),
    "early_min_effect": (0.33, "Ранний вход: минимальный балл «Величина эффекта» (0,33 = ORR ≥ 35% в однорукавном, "
                               "HR ≤ 0,8 или достигнутая первичная точка в РКИ)"),
    "early_min_safety": (0.3, "Ранний вход: минимальный балл «Безопасность» (0,3 = НЯ ≥ 3 ст. не более чем у 55%; "
                              "нет данных = 0,5)"),
    "path_choice": ("заранее", "«заранее» — путь с лучшим средним rNPV; «в каждой симуляции» — как в v3"),
    "therapeutic_scope": ("все направления", "«все направления» — радар оценивает все терапевтические области, "
                                             "вероятность регистрации берётся по области (лист «Области»); "
                                             "«онкология» — прежнее правило: молекулы вне онкологии исключаются"),
    "scan_period_days": (7, "Поиск: длина периода по умолчанию, дней (неделя)"),
    "scan_max_candidates": (300, "Поиск: сколько кандидатов передавать в радар (сначала регистрационные события и поздние фазы)"),
    "clinical_criteria": ("v1.3", "Версия критериев клинического фильтра: v1.3 = v1.2 + оценка вне онкологии "
                                  "(первичная точка РКИ); v1.2 и v1.1 — критерии клинической команды как есть"),
    "clinical_gate": ("да", "«да» — клинический этап до экономики: стоп-флаг, слабый сигнал (балл < 0,55) или нехватка "
                            "данных (клинический фильтр, оценка клинотдела или автооценка) переводят молекулу в «Наблюдать»"),
    "assessment_date": ("", "Дата оценки клинфильтра YYYY-MM-DD; пусто — сегодня. Данные позже даты не учитываются"),
    "pos_biomarker": ("да", "«да» — для молекул с отбором пациентов по биомаркеру брать множитель PoS из "
                            "колонки «при отборе по биомаркеру» (Wong et al. 2019)"),
}


@dataclass
class Assumptions:
    settings: dict = field(default_factory=dict)
    common: dict = field(default_factory=dict)          # key -> Param
    populations: dict = field(default_factory=dict)     # name -> {key: Param}
    paths: dict = field(default_factory=dict)           # name -> PathSpec
    stages: dict = field(default_factory=dict)          # name -> StageSpec (онкология)
    areas: dict = field(default_factory=dict)           # область -> AreaRates (остальные направления)
    molecules: dict = field(default_factory=dict)       # key -> {param: Param}
    mol_meta: dict = field(default_factory=dict)        # key -> {"name":..., "population":..., "dose":...}

    def setting(self, k):
        return self.settings.get(k, DEFAULT_SETTINGS[k][0])

    @property
    def ramp(self):
        r = str(self.setting("ramp"))
        vals = [float(x.replace(",", ".")) for x in re.split(r"[;\s]+", r) if x.strip()]
        return [v / 100 if v > 1 else v for v in vals]


def _param_from_json(d: dict, source: str) -> Param:
    note = d.get("note", "")
    urls = d.get("url") or []
    if isinstance(urls, str):
        urls = [urls]
    return Param(low=d.get("low"), base=d.get("base"), high=d.get("high"), kind=d.get("type", KIND_ASSUMPTION),
                 note=note + (" | " + " ".join(urls) if urls else ""), source=source,
                 label=d.get("label", ""), unit=d.get("unit", ""))


def builtin(profile: str = PROFILE_IZVARINO) -> Assumptions:
    with open(BUILTIN, encoding="utf-8") as f:
        cfg = json.load(f)
    src = "встроенные (радар v3)"
    a = Assumptions(settings={k: v[0] for k, v in DEFAULT_SETTINGS.items()})
    a.settings["company_profile"] = profile
    a.populations["НМРЛ"] = {k: _param_from_json(cfg["common"][k], src) for k in POPULATION_KEYS_NSCLC}
    a.common = {k: _param_from_json(cfg["common"][k], src) for k in COMMON_KEYS}
    for name, p in cfg["paths"].items():
        a.paths[name] = PathSpec(name=name, one_time_mln=p["one_time_mln"], upfront_mln=p["upfront_mln"],
                                 royalty=p["royalty"], cogs=p["cogs"], commercial=p["commercial"], pos=p["pos"],
                                 years_to_launch=p["years_to_launch"],
                                 requires_no_rf_patent=bool(p.get("requires_no_rf_patent")),
                                 kind=p.get("type", KIND_PLACEHOLDER), note=p.get("note", ""))
    a.stages = {s.name: copy.copy(s) for s in DEFAULT_STAGES}
    a.areas = {r.name: copy.copy(r) for r in DEFAULT_AREAS}
    if profile == PROFILE_IZVARINO:
        a.paths = company_paths()
        a.common["discount_rate"] = _param_from_json(COMPANY["discount_rate"], f"профиль «{PROFILE_IZVARINO}»")
    for m in cfg["molecules"]:
        a.molecules[m["id"]] = {k: _param_from_json(v, src) for k, v in m["params"].items()}
        a.mol_meta[m["id"]] = {"name": m["name"], "population": "НМРЛ"}
    return a


# ------------------------------------------------------------------ Excel
YELLOW = PatternFill("solid", fgColor="FFF6D5")
ORANGE = PatternFill("solid", fgColor="FFD9B3")
HEAD = PatternFill("solid", fgColor="DCE6F1")
BOLD = Font(bold=True)
WRAP = Alignment(wrap_text=True, vertical="top")

PARAM_HEAD = ["Низкий", "Базовый", "Высокий", "Тип", "Комментарий / источник"]


def _write_table(ws, header, rows, widths, input_cols=()):
    ws.append(header)
    for c in ws[1]:
        c.font, c.fill, c.alignment = BOLD, HEAD, WRAP
    for r in rows:
        ws.append(r)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = WRAP
        kind_cell = next((c for c in row if header[c.column - 1] == "Тип"), None)
        missing = kind_cell is not None and kind_cell.value == KIND_MISSING
        for c in row:
            if c.column in input_cols:
                c.fill = ORANGE if missing and c.value in (None, "") else YELLOW
    ws.freeze_panes = "A2"


def _prow(p: Param):
    return [p.low, p.base, p.high, p.kind, p.note]


def write_workbook(a: Assumptions, path: str, molecule_order: Optional[list] = None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Как заполнять"
    lines = [
        "Файл допущений для экономического радара.",
        "Жёлтые ячейки — входные данные, их можно менять. Оранжевые — значения нет, его нужно заполнить.",
        "Для каждого числа три сценария: Низкий (хуже для выручки), Базовый, Высокий (лучше для выручки).",
        "Тип: факт — есть источник; допущение — оценка, нужен источник; условное — заглушка; заполнить — нет данных.",
        "Пустая ячейка не затирает встроенное значение. Чтобы молекулу посчитать, нужны все параметры на листе «Молекулы».",
        "Доли вводятся числом от 0 до 1 (0,2 = 20%). Деньги — млн руб., цена — руб. за месяц терапии.",
        "После правки запустите расчёт заново: python -m molradar run <клинические файлы> -a <этот файл>",
    ]
    for l in lines:
        ws.append([l])
    ws.column_dimensions["A"].width = 120

    ws = wb.create_sheet("Настройки")
    _write_table(ws, ["Параметр", "Значение", "Пояснение"],
                 [[k, a.setting(k), DEFAULT_SETTINGS[k][1]] for k in DEFAULT_SETTINGS], [18, 22, 90], input_cols=(2,))

    ws = wb.create_sheet("Общие")
    rows = [[k, LABELS[k][0], LABELS[k][1], *_prow(p)] for k, p in a.common.items()]
    _write_table(ws, ["Параметр", "Название", "Ед.", *PARAM_HEAD], rows, [22, 40, 10, 11, 11, 11, 14, 90],
                 input_cols=(4, 5, 6, 7, 8))

    ws = wb.create_sheet("Популяции")
    rows = [[pop, k, p.label, p.unit, *_prow(p)] for pop, ps in a.populations.items() for k, p in ps.items()]
    _write_table(ws, ["Популяция", "Параметр", "Название", "Ед.", *PARAM_HEAD], rows,
                 [12, 26, 40, 8, 11, 11, 11, 14, 90], input_cols=(1, 2, 3, 4, 5, 6, 7, 8, 9))

    ws = wb.create_sheet("Пути")
    yn = lambda b: "да" if b else "нет"
    rows = [[p.name, p.one_time_mln, p.upfront_mln, p.royalty, p.cogs, p.commercial, p.pos, p.years_to_launch,
             yn(p.requires_no_rf_patent), p.kind, p.note, yn(p.requires_oral_solid), yn(p.requires_hpapi),
             yn(p.generic)] for p in a.paths.values()]
    _write_table(ws, ["Путь", "Разовые затраты, млн", "Аванс лицензиару, млн", "Роялти, доля", "Себестоимость, доля",
                      "Коммерческие, доля", "PoS", "Лет до запуска", "Только без патента РФ", "Тип", "Комментарий",
                      "Только таблетки/капсулы на своей площадке", "Нужен свой синтез АФС",
                      "Дженерик: цена по модели FDA"],
                 rows, [26, 12, 12, 10, 12, 12, 8, 10, 12, 12, 70, 16, 14, 16], input_cols=tuple(range(1, 15)))

    ws = wb.create_sheet("Стадии")
    rows = [[s.name, s.order, s.pos_multiplier, s.extra_years, s.pos_multiplier_biomarker, s.source]
            for s in a.stages.values()]
    _write_table(ws, ["Стадия", "Порядок", "Множитель PoS", "Доп. лет до запуска",
                      "Множитель PoS при отборе по биомаркеру", "Источник"], rows, [22, 10, 14, 16, 18, 90],
                 input_cols=(3, 4, 5))
    ws.append([])
    ws.append(["Для незарегистрированных молекул PoS пути умножается на множитель (историческая вероятность "
               "дойти до регистрации со стадии), а запуск сдвигается на средний срок оставшихся фаз. "
               "Если пациентов отбирают по биомаркеру, берётся множитель из 5-й колонки."])
    ws.append(["Этот лист — для онкологии. Для остальных областей множители считаются из листа «Области»."])

    ws = wb.create_sheet("Области")
    rows = [[r.name, r.p12, r.p23, r.p3n, r.pna, round(r.loa1, 4), r.y1, r.y2, r.y3, r.yn, r.english, r.source]
            for r in a.areas.values()]
    _write_table(ws, ["Область", "I→II", "II→III", "III→заявка", "Заявка→одобрение", "LOA с I фазы (расчёт)",
                      "Лет: I фаза", "Лет: II фаза", "Лет: III фаза", "Лет: рассмотрение", "В отчёте BIO",
                      "Источник"], rows, [36, 9, 9, 11, 12, 12, 9, 9, 9, 12, 20, 90],
                 input_cols=(2, 3, 4, 5, 7, 8, 9, 10))
    ws.append([])
    ws.append(["Вероятность дойти до регистрации со стадии = произведение переходов от этой стадии; срок до "
               "регистрации = сумма сроков оставшихся фаз. Доклиника: ×0,69 и +1 год (Paul et al. 2010)."])
    ws.append(["Область молекулы определяется по показанию (лист «Отбор» отчёта, колонка «Область»). "
               "Нераспознанные показания — строка «Все показания». Онкология — лист «Стадии»."])

    ws = wb.create_sheet("Молекулы")
    rows = []
    keys = molecule_order or list(a.molecules)
    for key in keys:
        meta = a.mol_meta.get(key, {})
        ps = a.molecules.get(key, {})
        for k in REQUIRED_MOLECULE_KEYS + [x for x in OPTIONAL_MOLECULE_KEYS if x in ps]:
            p = ps.get(k) or Param(kind=KIND_MISSING)
            rows.append([key, meta.get("name", key), meta.get("population", ""), k, LABELS[k][0], LABELS[k][1],
                         *_prow(p)])
    _write_table(ws, ["Ключ", "Молекула", "Популяция", "Параметр", "Название", "Ед.", *PARAM_HEAD], rows,
                 [18, 30, 12, 22, 40, 8, 10, 10, 10, 14, 90], input_cols=(3, 7, 8, 9, 10, 11))
    ws.append([])
    ws.append(["Можно добавить строки prescription_share, access_share или price_per_month_rub: тогда для этой "
               "молекулы они заменят значения с листа «Общие»."])
    wb.save(path)


def _f(v):
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", ".").replace(" ", ""))
    except ValueError:
        return None


def _merge_param(old: Optional[Param], low, base, high, kind, note, source) -> Param:
    p = copy.copy(old) if old else Param()
    changed = False
    for attr, v in (("low", low), ("base", base), ("high", high)):
        if v is not None:
            setattr(p, attr, v)
            changed = True
    if kind and kind != KIND_MISSING:
        p.kind = kind
    if note:
        p.note = note
    if changed:
        p.source = source
    return p


# Значения по умолчанию радара v3 — чтобы узнать их в файлах допущений прежней версии
OLD_PATH_DEFAULTS = {"Лицензирование": (6.0, 8.0, 0.1, 0.35, 0.15, 0.8, 2.0),
                     "Производство": (15.0, 0.0, 0.0, 0.4, 0.15, 0.75, 2.0),
                     "Воспроизведение": (25.0, 0.0, 0.0, 0.3, 0.15, 0.55, 3.0)}
OLD_COMMON_DEFAULTS = {"discount_rate": (0.18, 0.15, 0.12)}
COMPANY_PATH_DEFAULTS = {n: tuple(float(p[k]) for k in ("one_time_mln", "upfront_mln", "royalty", "cogs", "commercial",
                                                        "pos", "years_to_launch"))
                         for n, p in COMPANY["paths"].items()}


def _yn(v, default: bool) -> bool:
    if v is None or str(v).strip() == "":
        return default
    return str(v).strip().lower() in ("да", "yes", "true", "1")


def profile_of(path: Optional[str]) -> str:
    """Профиль компании из листа «Настройки» файла допущений (по умолчанию — Изварино Фарма)."""
    if not path:
        return PROFILE_IZVARINO
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception:  # файл прочитает apply_workbook и сообщит об ошибке
        return PROFILE_IZVARINO
    try:
        if "Настройки" in wb.sheetnames:
            for r in wb["Настройки"].iter_rows(min_row=2, values_only=True):
                if r and r[0] == "company_profile" and r[1]:
                    return PROFILE_V3 if str(r[1]).strip().lower() == PROFILE_V3 else PROFILE_IZVARINO
    except Exception:
        pass
    finally:
        wb.close()                    # иначе файл остаётся открытым (в Windows — занят)
    return PROFILE_IZVARINO


def apply_workbook(a: Assumptions, path: str) -> Assumptions:
    """Накладывает файл Excel пользователя на текущие допущения."""
    a = copy.deepcopy(a)
    src = f"файл допущений ({os.path.basename(path)})"
    wb = openpyxl.load_workbook(path, data_only=True)

    def rows(name):
        if name not in wb.sheetnames:
            return []
        out = []
        for r in wb[name].iter_rows(min_row=2, values_only=True):
            if r and r[0] not in (None, ""):
                out.append(list(r) + [None] * 12)
        return out

    for r in rows("Настройки"):
        if r[0] in DEFAULT_SETTINGS and r[1] not in (None, ""):
            v = r[1]
            if r[0] in ("horizon_years", "simulations", "seed"):
                try:
                    v = int(float(str(v).replace(",", ".").replace(" ", "")))
                except ValueError:
                    raise ValueError(f"Файл допущений, лист «Настройки»: {r[0]} = «{r[1]}» — нужно целое число")
                if r[0] in ("horizon_years", "simulations") and v < 1:
                    raise ValueError(f"Файл допущений, лист «Настройки»: {r[0]} должно быть не меньше 1")
            a.settings[r[0]] = v
    izv = a.settings.get("company_profile") == PROFILE_IZVARINO
    for r in rows("Общие"):
        k = str(r[0]).strip()
        if izv and OLD_COMMON_DEFAULTS.get(k) == (_f(r[3]), _f(r[4]), _f(r[5])):
            continue  # старое значение по умолчанию v3 не перекрывает значение профиля компании
        a.common[k] = _merge_param(a.common.get(k), _f(r[3]), _f(r[4]), _f(r[5]), r[6], r[7], src)
    for r in rows("Популяции"):
        pop, k = str(r[0]).strip(), str(r[1] or "").strip()
        if not k:
            continue
        ps = a.populations.setdefault(pop, {})
        p = _merge_param(ps.get(k), _f(r[4]), _f(r[5]), _f(r[6]), r[7], r[8], src)
        p.label = r[2] or p.label
        p.unit = r[3] or p.unit
        ps[k] = p
    for r in rows("Пути"):
        name = str(r[0]).strip()
        vals_t = tuple(_f(x) for x in r[1:8])
        if izv and OLD_PATH_DEFAULTS.get(name) == vals_t:
            continue  # путь из файла прежней версии с заглушками v3: в профиле компании его нет
        if not izv and COMPANY_PATH_DEFAULTS.get(name) == vals_t:
            continue  # путь профиля компании со значениями по умолчанию: в профиле v3 его нет
        old = a.paths.get(name)
        vals = [_f(x) for x in r[1:8]]
        if old is None and None in vals:
            continue
        base = old or PathSpec(name, *[0.0] * 7)
        a.paths[name] = PathSpec(
            name=name,
            **{f: (vals[i] if vals[i] is not None else getattr(base, f)) for i, f in enumerate(
                ["one_time_mln", "upfront_mln", "royalty", "cogs", "commercial", "pos", "years_to_launch"])},
            requires_no_rf_patent=_yn(r[8], base.requires_no_rf_patent),   # пустая ячейка не снимает запрет
            kind=r[9] or base.kind, note=r[10] or base.note,
            requires_oral_solid=_yn(r[11], base.requires_oral_solid),
            requires_hpapi=_yn(r[12], base.requires_hpapi), generic=_yn(r[13], base.generic))
    for r in rows("Стадии"):
        name = str(r[0]).strip()
        # Файл из прежней версии: значения по умолчанию радара v3 не перекрывают исторические
        if OLD_STAGE_DEFAULTS.get(name) == (_f(r[2]), _f(r[3])) and (len(r) <= 4 or _f(r[4]) is None):
            continue
        if name in a.stages:
            s = a.stages[name]
            if _f(r[2]) is not None:
                s.pos_multiplier = _f(r[2])
            if _f(r[3]) is not None:
                s.extra_years = _f(r[3])
            if len(r) > 4 and _f(r[4]) is not None:
                s.pos_multiplier_biomarker = _f(r[4])
            d = STAGE_DEFAULTS.get(name)
            if d and (d.pos_multiplier, d.extra_years, d.pos_multiplier_biomarker) != \
                    (s.pos_multiplier, s.extra_years, s.pos_multiplier_biomarker):
                s.source = "изменено в файле допущений (исторические значения заменены)"
    for r in rows("Области"):
        name = str(r[0]).strip()
        old = a.areas.get(name)
        vals = [_f(x) for x in r[1:5]] + [_f(x) for x in r[6:10]]
        vals[:4] = [v / 100 if v is not None and v > 1 else v for v in vals[:4]]   # введено в процентах
        if old is None:
            if None in vals:
                continue  # новая строка без всех чисел — пропускается
            old = AreaRates(name, *vals, english="", source=src)
            a.areas[name] = old
            continue
        fields_ = ["p12", "p23", "p3n", "pna", "y1", "y2", "y3", "yn"]
        changed = False
        for f, v in zip(fields_, vals):
            if v is None:
                continue
            if abs(getattr(old, f) - v) > 1e-9:
                setattr(old, f, v)
                changed = True
        if changed:
            old.source = f"изменено в файле допущений ({os.path.basename(path)}); было: {old.source}"
    for r in rows("Молекулы"):
        key, k = str(r[0]).strip(), str(r[3] or "").strip()
        if not k:
            continue
        meta = a.mol_meta.setdefault(key, {"name": r[1] or key})
        if r[2]:
            meta["population"] = str(r[2]).strip()
        ps = a.molecules.setdefault(key, {})
        p = _merge_param(ps.get(k), _f(r[6]), _f(r[7]), _f(r[8]), r[9], r[10], src)
        p.label, p.unit = LABELS.get(k, (k, ""))[:2]
        ps[k] = p
    return a


def fill_from_clinical(a: Assumptions, key: str, name: str, population: str, duration) -> None:
    """Добавляет молекулу в допущения; длительность из клинической таблицы — только если её нет."""
    meta = a.mol_meta.setdefault(key, {"name": name})
    meta.setdefault("name", name)
    if population and not meta.get("population"):
        meta["population"] = population
    ps = a.molecules.setdefault(key, {})
    if duration and ("duration_months" not in ps or not ps["duration_months"].complete):
        lo, base, hi, how = duration
        ps["duration_months"] = Param(lo, base, hi, KIND_FROM_TABLE, how, "клиническая таблица",
                                      *LABELS["duration_months"][:2])
    for k in REQUIRED_MOLECULE_KEYS:
        if k not in ps:
            ps[k] = Param(kind=KIND_MISSING, label=LABELS[k][0], unit=LABELS[k][1])
