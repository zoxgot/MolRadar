"""Ветка раннего входа (I–III фаза), редактируемая модель Excel и историческая проверка."""
import glob
import os
import shutil
import subprocess
from pathlib import Path

import openpyxl
import pytest

from molradar import run_radar
from molradar.early import DEFAULTS, gate, max_upfront
from molradar.screening import DECISION_EARLY, DECISION_WATCH, ClinicalScore, Screen

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted(glob.glob(str(ROOT / "examples" / "*.xlsx"))
                  + [str(ROOT / "examples" / "2" / "клиника_НМРЛ_10_молекул.xlsx")])


def _cs(effect, safety=0.5, details=None):
    sc = {"design": 0.4, "effect": effect, "safety": safety, "applicability": 0, "negative": 1}
    return ClinicalScore(sc, {}, None, "", "автооценка", details)


def _setting(over=None):
    v = {**DEFAULTS, **(over or {})}
    return lambda k: v[k]


def test_early_gate_rules():
    s = Screen(DECISION_EARLY, "ранняя стадия")
    assert gate(s, _cs(0.67), 0.05, _setting()).decision == DECISION_EARLY          # без порога LOA по умолчанию
    assert gate(s, _cs(0.67), 0.05, _setting({"early_min_loa": 0.10})).decision == DECISION_WATCH
    assert "слабый" in gate(s, _cs(0.0), 0.3, _setting()).reason
    assert "нет данных об эффекте" in gate(s, _cs(None), 0.3, _setting()).reason
    assert "токсичность" in gate(s, _cs(0.67, safety=0.1), 0.3, _setting()).reason
    stop = {"decision_code": "stop", "stop_flags": [{"label": "отказ", "country": "США"}]}
    assert "стоп-флаг" in gate(s, _cs(0.67, details=stop), 0.3, _setting()).reason
    # решения других веток не трогаются
    assert gate(Screen(DECISION_WATCH, "x"), _cs(1.0), 0.9, _setting()).decision == DECISION_WATCH


def test_examples_early_molecules_get_specific_reason():
    res = run_radar(EXAMPLES, simulations=50)
    # Уже зарегистрированные в РФ исключаются раньше ветки раннего входа (конкурент, а не кандидат)
    early = [r for r in res.results if 1.0 <= r.mol.stage_order < 3.5 and r.mol.rf_registered is not True]
    assert early, "в примерах есть молекулы I–III фазы"
    for r in early:
        assert r.screen.reason.startswith("ранний вход") or r.screen.decision == DECISION_EARLY
        assert r.loa is not None
    pre = next(r for r in res.results if r.mol.stage == "Доклиника")
    assert pre.screen.decision == DECISION_WATCH and "доклиника" in pre.screen.reason
    assert res.early_entry == [r for r in res.results if r.screen.decision == DECISION_EARLY]
    assert not any(stage.startswith("Ранний вход") for stage, _n, _w in res.funnel)   # ветка, а не шаг воронки


def test_max_upfront_is_linear_in_upfront():
    res = run_radar(EXAMPLES, simulations=200)
    r = next(x for x in res.results if x.econ)
    v = max_upfront(r.econ, r.econ_inputs)
    assert v == pytest.approx(r.econ.chosen_stats["mean"] + r.econ_inputs.paths[r.econ.path].upfront_mln)


def test_gist_is_oncology():
    from molradar.areas import ONCOLOGY, classify
    assert classify("PDGFRA D842V GIST")[0] == ONCOLOGY
    assert classify("гастроинтестинальная стромальная опухоль")[0] == ONCOLOGY


def _recalc(src: Path, out_dir: Path) -> Path:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        pytest.skip("LibreOffice не установлен: формулы проверить нечем")
    subprocess.run([soffice, "--headless", "--calc", "--convert-to", "xlsx", "--outdir", str(out_dir), str(src)],
                   check=True, capture_output=True, timeout=180)
    return out_dir / src.name


def test_excel_model_matches_program(tmp_path):
    from molradar.economics import compute, scenario_values
    from molradar.excel_model import write_formula_model
    res = run_radar(EXAMPLES, simulations=50)
    src = tmp_path / "модель.xlsx"
    n = write_formula_model(res, str(src))
    assert n == sum(1 for r in res.results if r.econ)
    (tmp_path / "out").mkdir()
    wb = openpyxl.load_workbook(_recalc(src, tmp_path / "out"), data_only=True)
    i = 0
    for r in res.results:
        if not r.econ:
            continue
        i += 1
        ws = next(w for w in wb.worksheets if w.title.startswith(f"{i} "))
        base = compute(scenario_values(r.econ_inputs.params, "base"), r.econ_inputs)
        cells = {ws.cell(row, 1).value: ws.cell(row, 3).value for row in range(1, ws.max_row + 1)}
        got = [ws.cell(row, 3).value for row in range(1, ws.max_row + 1) if ws.cell(row, 1).value == "rNPV, млн руб."]
        want = [base["paths"][p]["rnpv"] for p in r.econ_inputs.paths]
        assert got == pytest.approx(want, abs=1e-6)
        assert cells["rNPV лучшего пути, млн руб."] == pytest.approx(base["best_rnpv"], abs=1e-6)
    assert wb["Сводка"].cell(11, 4).value is not None


def test_backtest_runs_and_beats_old_radar(tmp_path):
    from validation.backtest import run
    o = run(out_dir=tmp_path, quiet=True)
    s = o["summary"]
    assert s["A"]["tp"] == 0                                   # прежний радар не рекомендовал ни одной ранней молекулы
    assert s["B"]["recall"] > 0.6
    assert s["B"]["precision"] >= s["B"]["base"]               # не хуже случайного выбора из выборки
    assert (tmp_path / "результаты_проверки.xlsx").is_file()


def test_phase_i_ii_in_russian_is_not_phase_ii():
    from molradar.parsing import _phase_order
    assert _phase_order("I/II фаза (на 2020-10)") == 1.5
    assert _phase_order("II/III фаза") == 2.0
    assert _phase_order("II фаза") == 2.0
    assert _phase_order("Ph 1/2") == 1.5
