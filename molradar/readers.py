"""Чтение Excel клинической команды.

Формат таблиц может меняться, поэтому колонки ищутся не по номеру, а по словам в заголовке
(словарь COLUMN_ALIASES). Строка заголовка ищется в первых 10 строках листа: это строка,
где есть колонка с названием молекулы. Строки с одной и той же молекулой из разных листов
и файлов объединяются по нормализованному названию и синонимам.
"""
from __future__ import annotations

import os
import re
from typing import Iterable, Optional

import openpyxl

from .clinfilter.io import ClinData, read_csv, read_xlsx_sheets
from .model import Molecule

# каноническое поле -> регулярное выражение по заголовку (нижний регистр)
COLUMN_ALIASES = [
    ("name", r"^мнн|^молекула$|^исходная молекула$|preferred_name|^международное непатентованное наименование$|^inn$"),
    ("molecule_id", r"^molecule_id$"),
    ("klass", r"^класс"),
    ("area", r"терапевтическая область|^область$"),
    ("mechanism", r"механизм"),
    ("form", r"форма выпуска"),
    ("dosages", r"дозировк"),
    ("regimen", r"режим при[её]ма"),
    ("course", r"курс или постоянно"),
    ("patents", r"^патенты|патентный статус"),
    ("patent_docs", r"найденные патентные"),
    ("rf_patent_cover", r"покрытие рф"),
    ("patent_term", r"ориентир срока"),
    ("patent_check", r"статус проверки"),
    ("developer_country", r"^страна разработки$|^страна (?:компании|разработчика|оригинатора)$|^developer country$"),
    ("originator", r"оригинатор|правообладатель|разработчик"),
    ("trade_name", r"^торговое название$|^торговое наименование$|^brand name$"),
    ("generics", r"^дженерики"),
    ("world_status", r"^статус: |статус в мире"),
    ("narrow_ti", r"узкий"),
    ("special_groups", r"особые группы"),
    ("risks", r"особые риски"),
    ("source", r"^источник$"),
    ("indication", r"целевое показание|показание, фаза"),
    ("line", r"линия терапии"),
    ("disease_stage", r"^стадия$"),
    ("biomarker", r"биомаркер"),
    ("key_trials", r"ключевые исследования|идентификаторы источников"),
    ("efficacy", r"^эффективность"),
    ("safety", r"^безопасность$"),
    ("duration", r"длительност"),
    ("pack", r"фасовка"),
    ("grls", r"статус в грлс"),
    ("rf_rights", r"права в рф"),
    ("rf_therapy", r"доступная терапия"),
    ("rf_compare", r"сравнение с доступной"),
    ("markets", r"препараты на рынке"),
    ("is_new", r"новая молекула"),
    ("recommendation", r"^рекомендация"),
    ("stop_flag", r"стоп-флаг"),
    ("comment", r"ключевой комментарий"),
    ("synonyms", r"синоним|коды разработки|торговые названия|другие написания|название на русском"),
    ("score_total", r"итоговый балл"),
    ("signal", r"^сигнал$"),
]

SCORE_COLUMNS = [  # лист «Оценка»: критерии методики клинотдела
    ("design", r"надёжность дизайна|надежность дизайна"),
    ("effect", r"величина эффекта"),
    ("safety", r"^безопасность$"),
    ("applicability", r"применимость"),
    ("negative", r"негативные сигналы"),
]

TRIAL_COLUMNS = [
    ("trial", r"^исследование$"), ("registry", r"номер в реестре"), ("phase", r"^фаза$"),
    ("design", r"^дизайн$"), ("n", r"^n$"), ("cohort", r"^когорта$"), ("control", r"^контроль$"),
    ("endpoint", r"первичная точка"), ("result", r"^результат$"),
]

CLIN_KIND_RU = {"evidence": "результаты исследований", "events": "негативные события",
                "molecules": "справочник молекул"}
EMPTY = {"", "—", "-", "нет", "нет данных", "н/д", "н/п", "none"}


def norm_key(name: str) -> str:
    """'BGB-16673 (такабрутидег)' -> 'bgb-16673'; 'sunvozertinib (DZD9008)' -> 'sunvozertinib'."""
    s = str(name or "").strip().lower()
    s = re.split(r"\s*[(\[]", s)[0]
    s = re.sub(r"\s+", " ", s).strip(" .;,")
    return s


def _cell(v) -> str:
    if v is None:
        return ""
    return str(v).strip()


def _header_row(rows: list) -> Optional[int]:
    for i, r in enumerate(rows[:10]):
        cells = [_cell(c).lower() for c in r]
        if any(re.search(COLUMN_ALIASES[0][1], c) for c in cells):
            return i
    return None


def _map_columns(header: list, aliases) -> dict:
    """Номер колонки -> каноническое поле. Первое совпадение выигрывает, поле не дублируется."""
    mapping, used = {}, set()
    for j, h in enumerate(header):
        h = _cell(h).lower()
        if not h:
            continue
        for field_, rx in aliases:
            if field_ in used and field_ != "synonyms":
                continue
            if re.search(rx, h):
                mapping[j] = field_
                used.add(field_)
                break
    return mapping


class ClinicalBook:
    """Все молекулы из одного или нескольких файлов клинической команды."""

    def __init__(self):
        self.molecules: dict[str, Molecule] = {}
        self.alias: dict[str, str] = {}       # синоним/код -> ключ
        self.id_alias: dict[str, str] = {}    # M01 -> ключ (лист «Синонимы»)
        self.weights: Optional[dict] = None   # веса критериев из листа «Оценка»
        self.files: list[str] = []
        self.sheet_log: list[tuple] = []      # (файл, лист, что распознано, строк)
        self.clin = ClinData()                # таблицы клинического фильтра (результаты, события)

    # ------------------------------------------------------------ public
    def read(self, path: str) -> "ClinicalBook":
        fname = os.path.basename(path)
        self.files.append(fname)
        if path.lower().endswith(".csv"):
            n0 = len(self.clin.sources)
            read_csv(path, self.clin)
            for f, _t, kind, n in self.clin.sources[n0:]:
                self.sheet_log.append((f, "", "клинический фильтр: " + CLIN_KIND_RU[kind], n))
            if len(self.clin.sources) == n0:
                self.sheet_log.append((fname, "", "пропущен: CSV не похож на таблицу клинического фильтра", 0))
            return self
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        sheets = [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
        wb.close()
        n0 = len(self.clin.sources)
        taken = read_xlsx_sheets(fname, sheets, self.clin)
        for f, t, kind, n in self.clin.sources[n0:]:
            self.sheet_log.append((f, t, "клинический фильтр: " + CLIN_KIND_RU[kind], n))
        # Сначала синонимы, чтобы остальные листы правильно склеивались.
        sheets.sort(key=lambda s: 0 if "синоним" in s[0].lower() else 1)
        for title, rows in sheets:
            if title not in taken:
                self._read_sheet(fname, title, rows)
        return self

    # ------------------------------------------------------------ internals
    def _resolve(self, name: str, mol_id: str = "") -> str:
        if mol_id and mol_id in self.id_alias:
            return self.id_alias[mol_id]
        k = norm_key(name)
        return self.alias.get(k, k)

    def _get(self, key: str, name: str) -> Molecule:
        if key not in self.molecules:
            self.molecules[key] = Molecule(key=key, name=name)
            self.alias[key] = key
        return self.molecules[key]

    def _register_synonyms(self, mol: Molecule, text: str):
        for part in re.split(r"[;,]", text):
            part = re.sub(r"\(.*?\)", "", part).strip()
            k = norm_key(part)
            if k and k.lower() not in EMPTY and len(k) > 2:
                mol.synonyms.add(part)
                self.alias.setdefault(k, mol.key)
                self.alias.setdefault(k.replace("-", "").replace(" ", ""), mol.key)

    def _read_sheet(self, fname, title, rows):
        h = _header_row(rows)
        if h is None:
            self.sheet_log.append((fname, title, "пропущен: нет колонки с названием молекулы", 0))
            return
        header = rows[h]
        hl = [_cell(c).lower() for c in header]

        # Лист «Оценка»: числовые критерии методики + веса над заголовком.
        if any("итоговый балл" in c for c in hl) and any(re.search(SCORE_COLUMNS[0][1], c) for c in hl):
            self._read_scores(fname, title, rows, h)
            return
        # Лист «Исследования»: несколько строк на молекулу.
        if any(c == "дизайн" for c in hl) and any(c == "фаза" for c in hl):
            self._read_trials(fname, title, rows, h)
            return
        # Лист аналогов и событий в расчёт не идёт (только справочно).
        if any(c == "аналог" for c in hl) or any(c == "событие" for c in hl):
            self.sheet_log.append((fname, title, "справочный лист (аналоги/события), в расчёт не идёт", 0))
            return

        mapping = _map_columns(header, COLUMN_ALIASES)
        name_col = next(j for j, f in mapping.items() if f == "name")
        n = 0
        population_hint = title if re.search(r"нмрл|рак|лимфом|лейкоз", title.lower()) else ""
        for r in rows[h + 1:]:
            name = _cell(r[name_col]) if name_col < len(r) else ""
            if not name or len(name) > 80 or len(norm_key(name).split()) > 3 or re.match(r"^(вывод|для |«н/д»|пороги|допущения|\d+\.)", name.lower()):
                continue
            mol_id = ""
            for j, f in mapping.items():
                if f == "molecule_id" and j < len(r):
                    mol_id = _cell(r[j])
            key = self._resolve(name, mol_id)
            mol = self._get(key, name)
            # Не угадываем МНН по коду разработки или заголовку «МНН / код».
            if re.fullmatch(r"мнн(?:\s*\(preferred_name\))?|международное непатентованное наименование|inn", hl[name_col], re.I):
                mol.raw.setdefault("inn", name)
            if mol_id and re.match(r"^M\d+$", mol_id):
                self.id_alias[mol_id] = key
            src = f"{fname} / {title}"
            if src not in mol.sources:
                mol.sources.append(src)
            if population_hint and "population_hint" not in mol.raw:
                mol.raw["population_hint"] = population_hint
            for j, f in mapping.items():
                if j >= len(r) or f in ("name", "molecule_id"):
                    continue
                v = _cell(r[j])
                if not v:
                    continue
                if f == "synonyms":
                    if re.search(r"^торговые названия|^торговые наименования", hl[j]):
                        mol.raw.setdefault("trade_name", v)
                    self._register_synonyms(mol, v)
                    continue
                if f not in mol.raw:  # первое непустое значение выигрывает
                    mol.raw[f] = v
            n += 1
        self.sheet_log.append((fname, title, "молекулы: " + ", ".join(sorted(set(mapping.values()))), n))

    def _read_scores(self, fname, title, rows, h):
        header = rows[h]
        mapping = _map_columns(header, SCORE_COLUMNS)
        name_col = next(j for j, c in enumerate(header) if re.search(r"^молекула$|^мнн", _cell(c).lower()))
        # веса: строка выше заголовка, начинается с «Вес»
        for r in rows[:h]:
            if r and _cell(r[0]).lower().startswith("вес"):
                w = {}
                for j, f in mapping.items():
                    try:
                        w[f] = float(r[j])
                    except (TypeError, ValueError):
                        pass
                if len(w) == len(SCORE_COLUMNS):
                    self.weights = w
        basis_cols = {j: _cell(c) for j, c in enumerate(header) if _cell(c).lower().startswith("основание")}
        n = 0
        for r in rows[h + 1:]:
            name = _cell(r[name_col]) if name_col < len(r) else ""
            if not name or len(name) > 80 or name.lower().startswith(("пороги", "допущения")):
                continue
            mol = self._get(self._resolve(name), name)
            scores, basis = {}, {}
            for j, f in mapping.items():
                try:
                    scores[f] = float(r[j])
                except (TypeError, ValueError):
                    scores[f] = None
            for j, b in basis_cols.items():
                if j < len(r) and r[j]:
                    basis[b.replace("Основание: ", "")] = _cell(r[j])
            mol.given_scores = {"scores": scores, "basis": basis, "source": f"{fname} / {title}"}
            src = f"{fname} / {title}"
            if src not in mol.sources:
                mol.sources.append(src)
            n += 1
        self.sheet_log.append((fname, title, "оценка клинотдела (5 критериев)", n))

    def _read_trials(self, fname, title, rows, h):
        header = rows[h]
        mapping = _map_columns(header, TRIAL_COLUMNS)
        hl = [_cell(c).lower() for c in header]
        name_col = next(j for j, c in enumerate(hl) if re.search(r"^мнн|^молекула$", c))
        id_col = next((j for j, c in enumerate(hl) if c == "molecule_id"), None)
        n = 0
        for r in rows[h + 1:]:
            name = _cell(r[name_col]) if name_col < len(r) else ""
            if not name:
                continue
            mol_id = _cell(r[id_col]) if id_col is not None else ""
            mol = self._get(self._resolve(name, mol_id), name)
            if hl[name_col] == "мнн" and not re.fullmatch(r"[a-z]{1,8}[- ]?\d{2,7}[a-z]?(?:-\d+)?", norm_key(name), re.I):
                mol.raw.setdefault("inn", name)
            mol.trials.append({f: _cell(r[j]) for j, f in mapping.items() if j < len(r)})
            n += 1
        self.sheet_log.append((fname, title, "исследования", n))


def read_clinical(paths: Iterable[str]) -> ClinicalBook:
    book = ClinicalBook()
    for p in paths:
        book.read(p)
    return book
