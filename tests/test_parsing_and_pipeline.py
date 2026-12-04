import os

import openpyxl
import pytest

from molradar import run_radar
from molradar.parsing import parse_dose_mg_per_day, parse_duration_months

HERE = os.path.dirname(__file__)
EX = [os.path.join(HERE, "..", "examples", f) for f in ("2/клиника_НМРЛ_10_молекул.xlsx", "онкорадар_10_кодов.xlsx")]


@pytest.mark.parametrize("regimen,dosages,expected", [
    ("120 мг 1 раз в день (масса < 90 кг); 180 мг 1 раз в день (≥ 90 кг)", "60 мг", 120),
    ("100 мг 2 раза в день (доза из исследования REZILIENT1)", "Нет данных", 200),
    ("1,9 мг/кг в/в каждые 2 недели", "20 мг; 100 мг", None),
    ("Один раз в сутки, непрерывно", "Рабочая доза 200 мг; диапазон эскалации 50–600 мг", 200),
    ("Один раз в сутки натощак", "6–36 мг на приём (диапазон эскалации в исследовании)", None),
])
def test_dose(regimen, dosages, expected):
    assert parse_dose_mg_per_day(regimen, dosages) == expected


def test_duration_interpolation_matches_v2():
    # v2 вывел из этих долей медианы ≈8 и ≈11 мес.
    z = parse_duration_months("Медиана не опубликована. 59% пациентов лечились ≥ 6 мес., 28% — > 1 года. "
                              "Ориентир: медиана ВБП 12,4 мес.")
    t = parse_duration_months("Медиана не опубликована. 68% лечились ≥ 6 мес., 47% — > 1 года.")
    assert z[1] == pytest.approx(7.7, abs=0.1)
    assert t[1] == pytest.approx(11.1, abs=0.1)


def test_duration_explicit_and_pfs():
    assert parse_duration_months("6,4 мес. (разброс 0,03–51,8; REZILIENT1, n=244)")[1] == 6.4
    assert parse_duration_months("8,8 цикла по 3 недели (≈ 6,1 мес., наш пересчёт)")[1] == 6.1
    assert parse_duration_months("Нет данных. Ориентир: медиана ВБП 10,3 мес. (1 линия)")[1] == pytest.approx(8.2, abs=0.1)
    assert parse_duration_months("Нет данных") is None


@pytest.fixture(scope="module")
def result():
    return run_radar(EX, simulations=500)


def test_all_molecules_read_once(result):
    keys = [r.mol.key for r in result.results]
    assert len(keys) == 20 and len(set(keys)) == 20


def test_screening_decisions(result):
    d = {r.mol.key: r.screen.decision for r in result.results}
    assert d["datopotamab deruxtecan"] == "Исключить"      # уже в ГРЛС
    assert d["hsk51155"] == "Наблюдать"                    # не онкология, но охват — все направления; доклиника
    assert d["ivonescimab"] == "Наблюдать"                 # отказ FDA
    # Клинический этап идёт до экономики для любого балла (не только фильтра): слабый сигнал < 0,55 → «Наблюдать»
    assert d["telisotuzumab vedotin"] == "Наблюдать"       # автооценка 0,413
    assert d["zipalertinib"] == "Наблюдать"                # автооценка 0,528
    assert d["sacituzumab tirumotecan"] == "Лицензия / партнёрство"
    assert d["tqb3122"] == "Наблюдать"                     # I фаза
    for k in ("zongertinib", "sunvozertinib", "taletrectinib", "divarasib"):
        assert d[k] == "В расчёт"


def test_clinical_scores_taken_from_clinical_team(result):
    bgb = next(r for r in result.results if r.mol.key == "bgb-16673")
    assert bgb.clinical.total == pytest.approx(0.487, abs=1e-3)
    assert bgb.clinical.source.startswith("клинотдел")


def test_ranking_order(result):
    groups = [r.group for r in result.results]
    assert groups[:3] == ["rnpv"] * 3
    assert result.results[0].mol.key == "taletrectinib"


def test_report_written(result, tmp_path):
    p = tmp_path / "r.xlsx"
    result.to_excel(str(p))
    wb = openpyxl.load_workbook(p)
    assert wb.sheetnames == ["Карточка препарата", "Результат", "Рейтинг", "Отбор", "Клинический балл", "Профиль Изварино", "Экономика", "Чувствительность",
                             "Чего не хватает", "Допущения", "О расчёте"]
    assert wb["Рейтинг"].max_row == 21


def test_template_roundtrip_and_fill(result, tmp_path):
    t = tmp_path / "a.xlsx"
    result.assumptions_template(str(t))
    same = run_radar(EX, assumptions=str(t), simulations=500)
    assert [x["Ожидаемый rNPV, млн руб."] for x in same.ranking] == [x["Ожидаемый rNPV, млн руб."] for x in result.ranking]
    wb = openpyxl.load_workbook(t)
    ws = wb["Молекулы"]
    vals = {"biomarker_prevalence": (0.10, 0.12, 0.14), "testing_coverage": (0.3, 0.5, 0.7), "line_share": (0.4, 0.5, 0.6)}
    for row in ws.iter_rows(min_row=2):
        if row[0].value == "divarasib" and row[3].value in vals:
            row[6].value, row[7].value, row[8].value = vals[row[3].value]
    wb.save(t)
    filled = run_radar(EX, assumptions=str(t), simulations=500)
    div = next(r for r in filled.results if r.mol.key == "divarasib")
    assert div.econ is not None
    assert div.econ.stage.name == "III фаза (успешно)"
    assert "Дженерик полного цикла" not in div.econ_inputs.paths   # патент РФ неизвестен -> дженерик-путь закрыт
    assert "патент" in div.closed_paths["Дженерик полного цикла"]


def test_oncology_only_scope_excludes_other_areas(tmp_path, result):
    t = tmp_path / "a.xlsx"
    result.assumptions_template(str(t))
    wb = openpyxl.load_workbook(t)
    for row in wb["Настройки"].iter_rows(min_row=2):
        if row[0].value == "therapeutic_scope":
            row[1].value = "онкология"
    wb.save(t)
    r = run_radar(EX, assumptions=str(t), simulations=50)
    d = {x.mol.key: x.screen for x in r.results}
    assert d["hsk51155"].decision == "Исключить" and "онкологии" in d["hsk51155"].reason


def test_funnel_clinic_before_economics(result):
    """Экономика считается только для прошедших клинический этап; «Результат» — только выгодные."""
    for r in result.results:
        if r.econ:
            assert r.screen.decision == "В расчёт"
            assert r.clinical.total is not None and r.clinical.total >= 0.55
        if r.finalist:
            st = r.econ.chosen_stats
            assert st["mean"] > 0 and st["prob_positive"] >= 0.6
    counts = [n for _s, n, _w in result.funnel]
    assert counts == sorted(counts, reverse=True)          # воронка только сужается
    assert counts[0] == 20 and counts[2] < counts[1]        # клиника отсеяла слабые сигналы
    assert [r.mol.key for r in result.finalists] == [r.mol.key for r in result.results if r.finalist]
