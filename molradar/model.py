"""Структуры данных радара. Всё, что видит пользователь, хранится здесь в одном виде,
независимо от того, из какой таблицы пришла молекула."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# Тип числа: насколько ему можно доверять (как в радаре v2/v3).
KIND_FACT = "факт"
KIND_ASSUMPTION = "допущение"
KIND_PLACEHOLDER = "условное"
KIND_FROM_TABLE = "из клинической таблицы"
KIND_MISSING = "заполнить"


@dataclass
class Param:
    """Параметр с тремя сценариями: low всегда хуже для выручки, high лучше."""
    low: Optional[float] = None
    base: Optional[float] = None
    high: Optional[float] = None
    kind: str = KIND_MISSING
    note: str = ""
    source: str = ""          # откуда взято значение: встроенные, клиническая таблица, файл допущений
    label: str = ""
    unit: str = ""

    @property
    def complete(self) -> bool:
        return None not in (self.low, self.base, self.high)

    def value(self, scenario: str) -> float:
        return {"low": self.low, "base": self.base, "high": self.high}[scenario]


@dataclass
class PathSpec:
    """Путь вывода на рынок: лицензирование, производство, воспроизведение."""
    name: str
    one_time_mln: float
    upfront_mln: float
    royalty: float
    cogs: float
    commercial: float
    pos: float
    years_to_launch: float
    requires_no_rf_patent: bool = False
    kind: str = KIND_PLACEHOLDER
    requires_oral_solid: bool = False   # нужна своя площадка таблеток/капсул
    requires_hpapi: bool = False        # нужен свой синтез АФС
    generic: bool = False               # цена = цена оригинала × соотношение цен дженерика
    note: str = ""


@dataclass
class StageSpec:
    """Поправка на стадию разработки для ещё не зарегистрированных молекул."""
    name: str
    order: float
    pos_multiplier: float
    extra_years: float
    pos_multiplier_biomarker: Optional[float] = None   # если пациентов отбирают по биомаркеру
    source: str = ""


@dataclass
class Molecule:
    """Одна молекула после объединения всех листов и файлов."""
    key: str                                   # нормализованный ключ (zongertinib, bgb-16673)
    name: str                                  # как написано в таблице
    sources: list = field(default_factory=list)  # "файл / лист"
    raw: dict = field(default_factory=dict)    # каноническое поле -> текст из таблицы
    trials: list = field(default_factory=list)  # строки листа «Исследования»
    given_scores: Optional[dict] = None        # оценка клинотдела, если есть в файле
    synonyms: set = field(default_factory=set)

    # Заполняется разбором (parsing.describe)
    modality: str = ""
    small_molecule: Optional[bool] = None
    oncology: bool = True                      # для режима «только онкология» (therapeutic_scope)
    area: str = ""                             # терапевтическая область (areas.py); "" = не распознана
    area_basis: str = ""                       # по каким словам определена область
    stage: str = ""
    stage_order: float = 0.0
    registered_anywhere: Optional[bool] = None
    regulator_refusal: bool = False
    rf_registered: Optional[bool] = None
    rf_patent_found: Optional[bool] = None
    foreign_patent_until: Optional[int] = None
    population: str = ""
    dose_mg_per_day: Optional[float] = None
    unit_mg: Optional[float] = None
    pack_units: Optional[int] = None
    parse_notes: list = field(default_factory=list)

    def text(self, *fields_) -> str:
        return " ; ".join(str(self.raw[f]) for f in fields_ if self.raw.get(f))
