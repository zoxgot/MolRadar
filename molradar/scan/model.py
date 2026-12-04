"""Модель данных автоматического поиска.

У каждого факта три даты (требование заказчика): event_date — когда произошло,
publication_date — когда это стало публично известно, retrieved_at — когда программа это загрузила.
Уровень подтверждения:
  CONFIRMED   — запись реестра, регулятора или инструкция (ссылка + поле записи);
  PUBLICATION — статья или тезис конгресса;
  UNCONFIRMED — пресс-релиз, новость: показывается отдельно и в расчёт не идёт.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

CONFIRMED = "подтверждено"
PUBLICATION = "из публикации"
UNCONFIRMED = "не подтверждено"

# Закрытый список типов событий (слайд «Какие изменения должен замечать радар»)
EVENT_TYPES = {
    "new_protocol": ("Новый протокол", "I фаза"),
    "recruitment_start": ("Начало набора", "I фаза"),
    "phase2_start": ("Начало исследования II фазы в целевой группе", "II фаза"),
    "results_posted": ("Опубликованы результаты", "II фаза"),
    "phase3_start": ("Начало III фазы", "III фаза"),
    "trial_halted": ("Исследование остановлено", "Остановки и отрицательные результаты"),
    "trial_withdrawn": ("Исследование отозвано до начала", "Остановки и отрицательные результаты"),
    "submission": ("Подача или принятие заявки", "Регистрация"),
    "approval": ("Одобрение", "Регистрация"),
    "new_indication": ("Новое показание", "Регистрация"),
    "rejection": ("Отказ регулятора", "Регистрация"),
    "withdrawal": ("Отзыв с рынка", "Регистрация"),
}
SECTIONS = ["I фаза", "II фаза", "III фаза", "Регистрация", "Остановки и отрицательные результаты"]


@dataclass
class Fact:
    """Одно утверждение со ссылкой: из него собираются досье."""
    what: str
    value: str
    source_url: str
    source_field: str = ""          # поле записи или цитата
    confirmation: str = CONFIRMED
    event_date: Optional[str] = None
    publication_date: Optional[str] = None
    retrieved_at: Optional[str] = None


@dataclass
class Trial:
    source: str                      # ctgov, jrct, chictr, cde …
    trial_id: str                    # основной номер в реестре
    ids: list = field(default_factory=list)          # все номера, включая вторичные
    title: str = ""
    phase: str = ""                  # как в реестре: «I», «I/II», «II», «III», «IV»
    status: str = ""
    why_stopped: str = ""
    conditions: list = field(default_factory=list)
    interventions: list = field(default_factory=list)  # [{"name", "type", "other_names", "description"}]
    sponsor: str = ""
    countries: list = field(default_factory=list)
    allocation: str = ""             # RANDOMIZED / NON_RANDOMIZED / NA
    masking: str = ""
    enrollment: Optional[int] = None
    eligibility: str = ""
    primary_outcomes: list = field(default_factory=list)
    start_date: Optional[str] = None
    first_posted: Optional[str] = None
    last_update: Optional[str] = None
    results_first_posted: Optional[str] = None
    url: str = ""
    retrieved_at: Optional[str] = None
    evidence: list = field(default_factory=list)       # строки clinical_evidence (из результатов в реестре)


@dataclass
class Event:
    type: str
    molecule_names: list             # названия вмешательства, как в источнике
    title: str
    source: str
    source_url: str
    source_field: str
    event_date: Optional[str]
    publication_date: Optional[str]
    retrieved_at: Optional[str]
    trial_id: str = ""
    country: str = ""
    detail: str = ""
    confirmation: str = CONFIRMED

    @property
    def key(self) -> str:
        return f"{self.type}|{self.source}|{self.trial_id or self.source_url}|{self.event_date or ''}"

    @property
    def section(self) -> str:
        return EVENT_TYPES.get(self.type, ("", "Прочее"))[1]

    @property
    def label(self) -> str:
        return EVENT_TYPES.get(self.type, (self.type, ""))[0]


@dataclass
class Approval:
    """Регистрационная запись (FDA, NMPA, PMDA …)."""
    source: str
    application: str
    names: list
    sponsor: str
    dosage_forms: list
    routes: list
    submissions: list                # [{"type", "status", "date", "class", "class_description"}]
    url: str
    retrieved_at: Optional[str] = None


def to_dict(obj) -> dict:
    return asdict(obj)
