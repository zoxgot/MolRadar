"""Профиль «Изварино Фарма»: пути вывода, цена дженерика по FDA, возможности площадок, совместимость."""
import os

import openpyxl
import pytest

from molradar import run_radar
from molradar.assumptions import builtin
from molradar.company import FDA_GENERIC_RATIO, PROFILE_V3, generic_price_param, path_block_reason, company_paths
from molradar.model import Molecule

EX = os.path.join(os.path.dirname(os.path.dirname(__file__)), "examples")
NSCLC = os.path.join(EX, "2", "клиника_НМРЛ_10_молекул.xlsx")
ONCO = os.path.join(EX, "онкорадар_10_кодов.xlsx")


@pytest.fixture(scope="module")
def res():
    return run_radar([NSCLC, ONCO], simulations=400)


def by(res, key):
    return next(r for r in res.results if r.mol.key == key)


def test_fda_table_values():
    # FDA 2019, цены по счетам: 1 производитель — медиана 0,696; 2 — 0,562; 10+ — 0,022
    assert FDA_GENERIC_RATIO[1][1] == 0.696 and FDA_GENERIC_RATIO[2] == (0.461, 0.562, 0.667)
    assert FDA_GENERIC_RATIO[10][1] == 0.022


def test_generic_param_and_cap():
    st = {"generic_producers": 3, "generic_price_cap": ""}
    p = generic_price_param(st.get)
    assert (p.low, p.base, p.high) == (0.370, 0.447, 0.538)
    st["generic_price_cap"] = "0,4"
    p = generic_price_param(st.get)
    assert p.high == 0.4 and p.base == 0.4 and p.low == 0.37


def test_izvarino_paths_and_discount_rate():
    a = builtin()
    assert list(a.paths) == ["Лицензия и локализация", "Трансфер технологии, полный цикл", "Дженерик полного цикла"]
    assert a.common["discount_rate"].high == 0.14  # ключевая ставка ЦБ 14% (23.10.2026)
    assert list(builtin(PROFILE_V3).paths) == ["Лицензирование", "Производство", "Воспроизведение"]


def test_generic_path_uses_lower_price(res):
    e = by(res, "taletrectinib").econ
    g, lic = e.base["paths"]["Дженерик полного цикла"], e.base["paths"]["Лицензия и локализация"]
    assert g["price_ratio"] == pytest.approx(0.562)
    assert lic["price_ratio"] == 1.0
    # маржа дженерика = маржа при цене оригинала × 0,562 (тот же поток пациентов)
    full = g["pv_margin"] / 0.562
    assert full > g["pv_margin"]


def test_path_blocking_rules():
    paths = company_paths()
    setting = {"cap_oral_solid": "да", "cap_injectables": "уточнить", "cap_hpapi": "да"}.get
    inj = Molecule(key="x", name="x", small_molecule=True, raw={"form": "Лиофилизат для в/в инфузий"},
                   rf_patent_found=False)
    tab = Molecule(key="y", name="y", small_molecule=True, raw={"form": "Таблетки"}, rf_patent_found=True)
    assert "инъекционная" in path_block_reason(paths["Трансфер технологии, полный цикл"], inj, setting)
    assert path_block_reason(paths["Лицензия и локализация"], inj, setting) is None
    assert "патент" in path_block_reason(paths["Дженерик полного цикла"], tab, setting)
    assert path_block_reason(paths["Трансфер технологии, полный цикл"], tab, setting) is None


def test_fit_and_capacity(res):
    r = by(res, "taletrectinib")
    fit = {w: st for w, st, _why, _u in r.fit}
    assert fit["Лекарственная форма"] == "да" and fit["Опыт в классе"] == "да"
    assert r.capacity and 0 < r.capacity["share"] < 0.01
    assert dict((w, st) for w, st, *_ in by(res, "sacituzumab tirumotecan").fit)["Лекарственная форма"] == "нет"


def test_old_assumption_file_migrates(tmp_path, res):
    """Файл допущений прежней версии (пути и ставка v3 по умолчанию) не возвращает старые пути."""
    old = run_radar([NSCLC], simulations=50)
    path = tmp_path / "old.xlsx"
    from molradar.assumptions import write_workbook
    write_workbook(builtin(PROFILE_V3), str(path))
    wb = openpyxl.load_workbook(path)
    for row in wb["Настройки"].iter_rows(min_row=2):
        if row[0].value == "company_profile":
            row[1].value = None  # в старых файлах такой настройки не было
    wb.save(path)
    new = run_radar([NSCLC], assumptions=str(path), simulations=50)
    assert set(new.assumptions.paths) == set(old.assumptions.paths)
    assert new.assumptions.common["discount_rate"].base == 0.17


def test_profile_v3_switch(tmp_path, res):
    path = tmp_path / "v3.xlsx"
    res.assumptions_template(str(path))
    wb = openpyxl.load_workbook(path)
    for row in wb["Настройки"].iter_rows(min_row=2):
        if row[0].value == "company_profile":
            row[1].value = PROFILE_V3
    wb.save(path)
    r = run_radar([NSCLC], assumptions=str(path), simulations=50)
    assert list(r.assumptions.paths) == ["Лицензирование", "Производство", "Воспроизведение"]
    assert not by(r, "taletrectinib").fit
