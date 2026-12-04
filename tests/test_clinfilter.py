"""Клинический фильтр внутри радара: совпадение с эталоном клинической команды и связка с конвейером."""
import csv
import json
import math
import os
import shutil

import openpyxl
import pytest

from molradar import run_radar
from molradar.clinfilter import ClinData, load_criteria, period_end, read_csv, run, validate
from molradar.clinfilter.score import (band, form2a_grade, form2b_grade, form3_grade, k3_safety,
                                       k4_applicability, score_evidence)
from molradar.parsing import STAGE_BY_NAME
from molradar.screening import DECISION_WATCH

HERE = os.path.dirname(__file__)
FX = os.path.join(HERE, "fixtures", "clinfilter")
EX = os.path.join(os.path.dirname(HERE), "examples")
CLIN_XLSX = os.path.join(EX, "клинфильтр_НМРЛ_результаты_исследований.xlsx")
NSCLC = os.path.join(EX, "2", "клиника_НМРЛ_10_молекул.xlsx")
ONCO = os.path.join(EX, "онкорадар_10_кодов.xlsx")
CFG, CFG11 = load_criteria("v1.2"), load_criteria("v1.1")


def team_data():
    d = ClinData()
    for f in ("molecules.csv", "clinical_evidence.csv", "negative_events.csv"):
        read_csv(os.path.join(FX, f), d)
    return d


def _same(got, ref_path):
    ref = {r["molecule_id"]: r for r in csv.DictReader(open(ref_path, encoding="utf-8"))}
    got = {r["molecule_id"]: r for r in got}
    assert set(got) == set(ref)
    for mid, rr in ref.items():
        for k, v in rr.items():
            g = got[mid].get(k)
            if k in ("stop_flags", "data_gaps", "skipped_trials", "all_trials", "warnings"):
                assert g == (json.loads(v) if v else None), (mid, k)
            elif v == "":
                assert g is None, (mid, k)
            else:
                try:
                    assert math.isclose(float(v), float(g), abs_tol=1e-9), (mid, k)
                except ValueError:
                    assert str(g) == v, (mid, k)


@pytest.mark.parametrize("ver,cfg", [("v1.1", CFG11), ("v1.2", CFG)])
def test_matches_team_reference_output(ver, cfg):
    """Порт без pandas даёт тот же clinical_scores.csv, что код клинической команды."""
    d = team_data()
    _same(run(d.molecules, d.evidence, d.events, cfg, "2026-11-29"), os.path.join(FX, f"clinical_scores_{ver}.csv"))


def test_excel_and_csv_inputs_give_same_result():
    d = team_data()
    from molradar.readers import read_clinical
    book = read_clinical([CLIN_XLSX])
    a = run(d.molecules, d.evidence, d.events, CFG, "2026-11-29")
    b = run(book.clin.molecules, book.clin.evidence, book.clin.events, CFG, "2026-11-29")
    strip = lambda rows: [{k: v for k, v in r.items() if k != "best_row"} for r in rows]
    assert strip(a) == strip(b)


# ---------------- формулы ESMO-MCBS (пороги — руководство ESMO-MCBS v1.1)
@pytest.mark.parametrize("orr,dor,pfs,grade", [
    (71, 14.1, 12.4, 3), (46, 11.1, None, 3), (35, 7.2, 5.5, 2), (25, 4, None, 1), (5, None, None, 0)])
def test_form3(orr, dor, pfs, grade):
    assert form3_grade(orr, dor, pfs) == grade


def test_form2b_both_control_ranges():
    assert form2b_grade(0.49, 4.0, 4.3) == 3
    assert form2b_grade(0.60, 1.0, 4.3) == 2
    assert form2b_grade(0.60, 2.8, 7.5) == 2
    assert form2b_grade(0.60, 3.0, 7.5) == 3
    assert form2b_grade(0.70, 5.0, 7.5) == 1


@pytest.mark.parametrize("hr,gain,ctrl,grade", [
    (0.60, 3.0, 10, 4), (0.60, 2.5, 10, 3), (0.68, 2.0, 10, 2), (0.80, 5.0, 10, 1),
    (0.69, 5.0, 18, 4), (0.69, 3.5, 18, 3), (0.69, 9.0, 30, 4), (0.72, 5.0, 30, 2)])
def test_form2a(hr, gain, ctrl, grade):
    assert form2a_grade(hr, gain, ctrl) == grade


def test_lower_ci_used_and_missing_data_not_rewarded():
    row = dict(design="rct_open", n=300, pfs_hr=0.68, pfs_hr_ci_lower=0.55, pfs_hr_ci_upper=0.79,
               pfs_control_months=4, pfs_gain_months=2)
    assert score_evidence(row, [], CFG).esmo_grade == 3
    assert k3_safety(20, True, CFG)[0] < k3_safety(20, None, CFG)[0] < k3_safety(20, False, CFG)[0]
    base = dict(biomarker_defined=True, benchmark_beaten=True, central_review=True)
    assert k4_applicability({**base, "multiregional": None}, CFG)[0] == 0.875
    assert band(0.80, CFG, k3=0.1) == "moderate"


@pytest.mark.parametrize("raw,end", [("2026", "2026-12-31"), ("2024-02", "2024-02-29"), ("2026-11-16", "2026-11-16")])
def test_period_end(raw, end):
    assert period_end(raw) == end


# ---------------- проверка заполнения
def test_validation_catches_silent_errors():
    d = team_data()
    d.evidence[0] = {**d.evidence[0], "orr": 0.71, "design": "single-arm", "publication_date": "29.11.2026x"}
    d.events.append({"event_id": "EVX", "molecule_id": "M01", "indication": "NSCLC HER2  TKD mut",
                     "event_type": "phase3_failed"})
    p = "\n".join(validate(d, CFG))
    assert "похоже на долю" in p and "неизвестный design" in p and "не дата" in p
    assert "EVX" in p and "не совпадает" in p


def test_decimal_comma_and_russian_date_are_read(tmp_path):
    src = open(os.path.join(FX, "clinical_evidence.csv"), encoding="utf-8").read()
    src = src.replace("T16,M10,NSCLC KRAS G12C,ITT,rct_open,338,null,null,9.8,0.58",
                      'T16,M10,NSCLC KRAS G12C,ITT,rct_open,338,null,null,"9,8","0,58"')
    p = tmp_path / "ev.csv"
    p.write_text(src, encoding="utf-8")
    d = ClinData()
    read_csv(str(p), d)
    row = next(r for r in d.evidence if r["trial_id"] == "T16")
    assert row["pfs_months"] == 9.8 and row["pfs_hr"] == 0.58


# ---------------- связка с радаром
@pytest.fixture(scope="module")
def radar():
    return run_radar([NSCLC, ONCO, CLIN_XLSX], simulations=200)


def by_key(res):
    return {r.mol.key: r for r in res.results}


def test_filter_score_has_priority_and_others_kept(radar):
    r = by_key(radar)["sunvozertinib"]
    assert r.clinical.source.startswith("клинический фильтр")
    assert r.clinical.total == pytest.approx(0.783)
    assert r.clinical.details["best_trial_id"] == "T03"
    assert r.clinical.alternatives and r.clinical.alternatives[0].source.startswith("автооценка")
    # молекулы без данных фильтра — как раньше (клинотдел)
    assert by_key(radar)["bgb-16673"].clinical.source.startswith("клинотдел")
    assert radar.clin.unmatched == []


def test_gate_weak_signal_moves_to_watch(radar):
    r = by_key(radar)["telisotuzumab vedotin"]
    assert r.clinical.details["decision_code"] == "weak"
    assert r.screen.decision == DECISION_WATCH and "слабый клинический сигнал" in r.screen.reason


def test_exclusion_rules_keep_priority_over_filter(radar):
    # уже в ГРЛС — исключение важнее «проходит» по фильтру
    assert by_key(radar)["datopotamab deruxtecan"].screen.decision == "Исключить"


def test_without_filter_data_radar_is_unchanged():
    base = run_radar([NSCLC, ONCO], simulations=200)
    assert base.clin is not None and not base.clin.active
    assert all(not r.clinical.details for r in base.results)


def test_gate_can_be_switched_off(tmp_path, radar):
    path = tmp_path / "a.xlsx"
    radar.assumptions_template(str(path))
    wb = openpyxl.load_workbook(path)
    ws = wb["Настройки"]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == "clinical_gate":
            row[1].value = "нет"
    wb.save(path)
    res = run_radar([NSCLC, ONCO, CLIN_XLSX], assumptions=str(path), simulations=100)
    assert res.settings["clinical_gate"] == "нет"
    assert by_key(res)["telisotuzumab vedotin"].screen.decision == "Лицензия / партнёрство"


def test_csv_upload_equivalent_to_excel():
    files = [NSCLC, ONCO] + [os.path.join(FX, f) for f in ("molecules.csv", "clinical_evidence.csv",
                                                           "negative_events.csv")]
    res = run_radar(files, simulations=100)
    assert by_key(res)["sunvozertinib"].clinical.total == pytest.approx(0.783)


# ---------------- исторические вероятности стадий
def test_stage_pos_from_historical_data():
    # BIO/Informa/QLS 2021, онкология: III→NDA 47,7% × NDA→одобрение 92,0%
    assert STAGE_BY_NAME["III фаза"].pos_multiplier == pytest.approx(0.477 * 0.92, abs=1e-4)
    assert STAGE_BY_NAME["II фаза"].pos_multiplier == pytest.approx(0.246 * 0.477 * 0.92, abs=1e-4)
    assert STAGE_BY_NAME["I фаза"].pos_multiplier == pytest.approx(0.488 * 0.246 * 0.477 * 0.92, abs=1e-4)
    # LOA с I фазы в отчёте BIO — 5,3%; наш расчёт по переходам должен с ним совпадать
    assert STAGE_BY_NAME["I фаза"].pos_multiplier == pytest.approx(0.053, abs=0.001)
    assert STAGE_BY_NAME["III фаза"].pos_multiplier == pytest.approx(0.439, abs=0.001)
    # Wong et al. 2019, онкология с биомаркером: III→одобрение 63,6%
    assert STAGE_BY_NAME["III фаза"].pos_multiplier_biomarker == pytest.approx(0.636)
    assert STAGE_BY_NAME["II фаза"].extra_years == pytest.approx(3.7 + 3.1 + 0.8)


def test_old_assumption_file_does_not_override_history(tmp_path, radar):
    path = tmp_path / "old.xlsx"
    radar.assumptions_template(str(path))
    wb = openpyxl.load_workbook(path)
    ws = wb["Стадии"]
    old = {"III фаза": (0.55, 3), "II фаза": (0.3, 5)}
    for row in ws.iter_rows(min_row=2):
        if row[0].value in old:
            row[2].value, row[3].value = old[row[0].value]
            row[4].value = None
    wb.save(path)
    res = run_radar([NSCLC], assumptions=str(path), simulations=50)
    assert res.assumptions.stages["III фаза"].pos_multiplier == pytest.approx(0.4388, abs=1e-4)
    # а осознанно изменённое значение применяется и помечается
    ws = wb["Стадии"]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == "III фаза":
            row[2].value = 0.5
    wb.save(path)
    res = run_radar([NSCLC], assumptions=str(path), simulations=50)
    st = res.assumptions.stages["III фаза"]
    assert st.pos_multiplier == 0.5 and "изменено" in st.source


def test_report_has_filter_sheets(tmp_path, radar):
    out = tmp_path / "r.xlsx"
    radar.to_excel(str(out))
    wb = openpyxl.load_workbook(out)
    assert "Клинический фильтр" in wb.sheetnames and "Проверка клинданных" in wb.sheetnames
    about = "\n".join(str(c.value) for row in wb["О расчёте"].iter_rows() for c in row if c.value)
    assert "BIO/Informa/QLS" in about and "Wong" in about
