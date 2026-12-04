"""Все терапевтические области: классификация показаний, вероятность регистрации по области (BIO 2021),
лист «Области» в допущениях, первичная точка РКИ вне онкологии (форма P, критерии v1.3), сквозной поиск."""
import json
import math
from pathlib import Path

import openpyxl
import pytest

from molradar import areas
from molradar.assumptions import apply_workbook, builtin, write_workbook
from molradar.clinfilter import load_criteria
from molradar.clinfilter.score import formP_grade, k2_effect, score_evidence
from molradar.clinlink import _fmt
from molradar.model import Molecule
from molradar.parsing import describe
from molradar.pipeline import run_radar, stage_for
from molradar.scan.http import Http
from molradar.scan.runner import run_scan
from molradar.scan.sources import ctgov
from molradar.screening import DECISION_EXCLUDE, screen

import test_scan as T

FX = Path(__file__).parent / "fixtures" / "scan"


# ---------------------------------------------------------------- классификация
@pytest.mark.parametrize("text,area", [
    ("Type 2 Diabetes Mellitus", "Метаболические"),
    ("Diabetic Macular Edema", "Офтальмология"),              # раньше метаболических
    ("Diabetic Kidney Disease", "Прочие (кожа, почки, акушерство и др.)"),
    ("Diabetic Peripheral Neuropathic Pain", "Неврология"),
    ("Prostate Cancer", "Онкология"),
    ("Chronic Lymphocytic Leukemia", "Онкология"),            # злокачественная гематология — онкология (как в BIO)
    ("Hemophilia A", "Гематология (незлокачественная)"),
    ("Respiratory Syncytial Virus Infection", "Инфекции"),
    ("Asthma", "Респираторные"),
    ("Atopic Dermatitis", "Аутоиммунные"),
    ("Heart Failure", "Сердечно-сосудистые"),
    ("Pulmonary Arterial Hypertension", "Сердечно-сосудистые"),
    ("Major Depressive Disorder", "Психиатрия"),
    ("Overactive Bladder", "Урология"),
    ("Osteoporosis", "Эндокринология"),
    ("COVID-19 vaccine", "Вакцины"),
    ("сахарный диабет 2 типа у больных с ожирением", "Метаболические"),   # «больных» — не «боль»
    ("хроническая сердечная недостаточность", "Сердечно-сосудистые"),
    ("НМРЛ с мутацией EGFR", "Онкология"),
    # из примеров клинотдела: сокращения гематологических опухолей; «CaDAnCe» — не кандидоз
    ("R/R ХЛЛ/ЛМЛ (+ макроглобулинемия Вальденстрема, МКЛ). Ph 1/2 CaDAnCe-101", "Онкология"),
    ("Relapsed CLL or SLL", "Онкология"),
    ("Боль / мигрень", "Неврология"),
    ("Invasive Candidiasis", "Инфекции"),
])
def test_classify(text, area):
    assert areas.classify(text)[0] == area


def test_unknown_indication_is_not_guessed():
    assert areas.classify("Hereditary Angioedema") == (None, "")
    assert areas.classify("Candidate selection study") == (None, "")      # «candidate» — не кандидоз
    assert areas.classify("") == (None, "")


# ---------------------------------------------------------------- ставки BIO 2021
BIO_LOA1 = {  # рис. 5b отчёта, LOA с I фазы, %
    "Гематология (незлокачественная)": 23.9, "Метаболические": 15.5, "Инфекции": 13.2,
    "Прочие (кожа, почки, акушерство и др.)": 13.0, "Офтальмология": 11.9, "Аутоиммунные": 10.7, "Аллергия": 10.3,
    "Гастроэнтерология": 8.3, "Все показания": 7.9, "Респираторные": 7.5, "Психиатрия": 7.3, "Эндокринология": 6.6,
    "Неврология": 5.9, "Онкология": 5.3, "Сердечно-сосудистые": 4.8, "Урология": 3.6, "Вакцины": 9.7}


@pytest.mark.parametrize("name,loa", list(BIO_LOA1.items()))
def test_loa_from_phase1_matches_bio_report(name, loa):
    r = next(a for a in areas.DEFAULT_AREAS if a.name == name)
    assert round(r.loa1 * 100, 1) == loa


def test_oncology_rates_equal_existing_stage_table():
    """Строка «Онкология» в областях — те же числа, что и в листе «Стадии» (не два разных источника)."""
    a = builtin()
    onc = next(r for r in areas.DEFAULT_AREAS if r.name == areas.ONCOLOGY)
    st = areas.stages_for(onc, a.stages)
    for name in ("Подана заявка", "III фаза", "II фаза", "I фаза", "Доклиника"):
        assert st[name].pos_multiplier == pytest.approx(a.stages[name].pos_multiplier, abs=1e-4)
        assert st[name].extra_years == pytest.approx(a.stages[name].extra_years, abs=0.05)


def _mol(indication, stage, klass="малая молекула, таблетки"):
    m = Molecule(key="x", name="x", raw={"indication": indication, "klass": klass})
    describe(m)
    m.stage = stage
    return m


class _R:
    def __init__(self, mol, biomarker=None):
        self.mol, self.biomarker = mol, biomarker


def test_stage_for_uses_area_and_keeps_oncology_biomarker():
    a = builtin()
    m = _mol("Type 2 Diabetes Mellitus", "II фаза")
    assert m.area == "Метаболические" and not m.oncology
    st = stage_for(_R(m), a)
    assert st.pos_multiplier == pytest.approx(round(0.45 * 0.636 * 0.875, 4))
    assert st.extra_years == pytest.approx(3.2 + 3.1 + 1.2)
    assert "Метаболические" in st.source
    onc = _mol("НМРЛ, II линия", "II фаза")
    assert stage_for(_R(onc, biomarker=True), a).pos_multiplier == a.stages["II фаза"].pos_multiplier_biomarker
    assert stage_for(_R(onc), a).pos_multiplier == a.stages["II фаза"].pos_multiplier
    unknown = _mol("Hereditary Angioedema", "III фаза")
    assert unknown.area == ""
    assert stage_for(_R(unknown), a).pos_multiplier == pytest.approx(round(0.578 * 0.906, 4))


def test_areas_sheet_roundtrip_and_override(tmp_path):
    a = builtin()
    p = tmp_path / "допущения.xlsx"
    write_workbook(a, str(p))
    wb = openpyxl.load_workbook(p)
    ws = wb["Области"]
    row = next(r for r in ws.iter_rows(min_row=2) if r[0].value == "Метаболические")
    row[2].value = 50          # II→III в процентах
    wb.save(p)
    b = apply_workbook(a, str(p))
    assert b.areas["Метаболические"].p23 == pytest.approx(0.5)
    assert "изменено в файле допущений" in b.areas["Метаболические"].source
    assert b.areas["Инфекции"].source == a.areas["Инфекции"].source      # без правок — исходный источник


# ---------------------------------------------------------------- отбор
def test_scope_oncology_only_excludes_other_areas_default_keeps_them():
    m = _mol("Type 2 Diabetes Mellitus", "III фаза (успешно)")
    m.stage_order = 3.5
    assert screen(m, oncology_only=True).decision == DECISION_EXCLUDE
    assert screen(m).decision != DECISION_EXCLUDE


# ---------------------------------------------------------------- первичная точка в реестре
@pytest.fixture(scope="module")
def nononco():
    return json.loads((FX / "ctgov_nononco.json").read_text(encoding="utf-8"))["studies"]


def test_primary_endpoint_met_vs_placebo(nononco):
    pe = ctgov.primary_endpoint(nononco[0]["resultsSection"], None)
    assert pe["primary_met"] is True and pe["primary_comparator"] == "placebo" and pe["primary_type"] == "superiority"
    assert "-0.9" in pe["primary_effect"] and "<0.001" in pe["primary_effect"]
    assert "outcomeMeasures[0]" in pe["cite"]


def test_primary_endpoint_not_met(nononco):
    pe = ctgov.primary_endpoint(nononco[1]["resultsSection"], None)
    assert pe["primary_met"] is False


def test_primary_endpoint_ci_rule_ratio_and_difference():
    def rs(ptype, lo, hi, p=None, ni="SUPERIORITY", ctrl="Placebo"):
        a = {"groupIds": ["A", "B"], "paramType": ptype, "paramValue": "1", "ciPctValue": "95",
             "ciLowerLimit": lo, "ciUpperLimit": hi, "nonInferiorityType": ni}
        if p is not None:
            a["pValue"] = p
        return {"outcomeMeasuresModule": {"outcomeMeasures": [{"type": "PRIMARY", "title": "x",
                "groups": [{"id": "A", "title": "Drug"}, {"id": "B", "title": ctrl}], "analyses": [a]}]}}
    assert ctgov.primary_endpoint(rs("Odds Ratio", "1.2", "2.5"), None)["primary_met"] is True     # ДИ > 1
    assert ctgov.primary_endpoint(rs("Odds Ratio", "0.8", "2.5"), None)["primary_met"] is False    # включает 1
    assert ctgov.primary_endpoint(rs("Mean Difference", "0.2", "1.5"), None)["primary_met"] is True  # не включает 0
    ni = ctgov.primary_endpoint(rs("Mean Difference", "-0.3", "0.1", ni="NON_INFERIORITY"), None)
    assert ni is None                                                       # «не хуже» без p — не решается по ДИ
    ni = ctgov.primary_endpoint(rs("Mean Difference", "-0.3", "0.1", p="0.002", ni="NON_INFERIORITY",
                                   ctrl="Standard of care"), None)
    assert ni["primary_met"] and ni["primary_type"] == "non_inferiority" and ni["primary_comparator"] == "active"


def test_three_arms_best_dose_wins():
    om = {"type": "PRIMARY", "title": "x", "groups": [{"id": "A", "title": "Drug 5 mg"}, {"id": "B", "title": "Drug 10 mg"},
                                                      {"id": "C", "title": "Placebo"}],
          "analyses": [{"groupIds": ["A", "C"], "paramType": "Mean Difference", "pValue": "0.20"},
                       {"groupIds": ["B", "C"], "paramType": "Mean Difference", "pValue": "0.01"}]}
    pe = ctgov.primary_endpoint({"outcomeMeasuresModule": {"outcomeMeasures": [om]}}, None)
    assert pe["primary_met"] is True


# ---------------------------------------------------------------- форма P в клиническом фильтре
def test_formP_grades():
    g = load_criteria("v1.3")["k2"]["formP"]["grades"]
    assert formP_grade(True, "active", "superiority", g) == 3
    assert formP_grade(True, "placebo", "superiority", g) == 2
    assert formP_grade(True, "active", "non_inferiority", g) == 1
    assert formP_grade(False, "active", "superiority", g) == 0


def test_formP_only_in_v13_oncology_rows_unchanged():
    row = {"design": "rct_blind", "n": 400, "primary_met": True, "primary_comparator": "placebo",
           "primary_type": "superiority"}
    k2, form, grade, _g = k2_effect(row, load_criteria("v1.3"))
    assert (round(k2, 3), form, grade) == (0.667, "P", 2)
    assert k2_effect(row, load_criteria("v1.2"))[0] is None          # критерии клинкоманды — без изменений
    onc = {"design": "rct_open", "n": 300, "pfs_hr": 0.5, "pfs_hr_ci_lower": 0.4, "pfs_hr_ci_upper": 0.62,
           "pfs_control_months": 4, "pfs_gain_months": 3, "primary_met": False}
    assert k2_effect(onc, load_criteria("v1.3")) == k2_effect(onc, load_criteria("v1.2"))   # HR важнее формы P
    s = score_evidence(row, [], load_criteria("v1.3"))
    assert not math.isnan(s.clinical_score) and s.esmo_form == "P"


def test_fmt_keeps_integer_zeros():
    assert _fmt(410, 0) == "410" and _fmt(100, 0) == "100" and _fmt(0.50, 2) == "0,5" and _fmt(None) == "—"


# ---------------------------------------------------------------- сквозной поиск
@pytest.fixture(scope="module")
def scanned_nononco(tmp_path_factory, nononco):
    page = json.loads((FX / "ctgov_page1.json").read_text(encoding="utf-8"))
    page["studies"] += nononco
    root = T.setup_root(tmp_path_factory.mktemp("nononco"))
    res, scan = run_scan(root, T.A, T.B, root / "reports" / "r1", http=Http(opener=T.make_opener(page), min_interval=0),
                         simulations=200)
    return root, res, scan


def _by_name(res, start):
    return next(r for r in res.results if r.mol.name.lower().startswith(start))


def test_scan_assigns_areas_and_area_loa(scanned_nononco):
    _root, res, scan = scanned_nononco
    glf = _by_name(res, "glucogliflozin")
    assert glf.mol.area == "Метаболические"
    assert stage_for(glf, res.assumptions).pos_multiplier == pytest.approx(round(0.636 * 0.875, 4))
    hf = _by_name(res, "cardiostat")
    assert hf.mol.area == "Сердечно-сосудистые"
    prio = {p["name"]: p for p in scan["priority"]}
    assert prio["glucogliflozin"]["area"] == "Метаболические"
    assert prio["glucogliflozin"]["loa"] == pytest.approx(round(0.636 * 0.875, 4))
    wb = openpyxl.load_workbook(Path(_root) / "reports" / "r1" / "входные" / "найдено_радаром.xlsx", read_only=True)
    head = next(wb["Найдено радаром"].iter_rows(max_row=1, values_only=True))
    assert "Терапевтическая область" in head


def test_scan_scores_nononcology_results_by_primary_endpoint(scanned_nononco):
    _root, res, _scan = scanned_nononco
    glf = _by_name(res, "glucogliflozin")
    d = glf.clinical.details
    assert d and d["esmo_form"] == "P" and d["esmo_grade"] == 2
    assert "первичная точка РКИ" in glf.clinical.source
    assert "HbA1c" in glf.clinical.basis["Величина эффекта"] and "N=410" in glf.clinical.basis["Надёжность дизайна"]
    hf = _by_name(res, "cardiostat")
    assert hf.clinical.details["esmo_grade"] == 0                         # первичная точка не достигнута
    assert hf.clinical.details["band"] == "weak"                          # и стоп-флаг (см. тест ниже)


def test_nononcology_funnel_does_not_require_biomarker(scanned_nononco, tmp_path):
    root, _res, _scan = scanned_nononco
    found = Path(root) / "reports" / "r1" / "входные" / "найдено_радаром.xlsx"
    a = builtin()
    p = tmp_path / "доп.xlsx"
    write_workbook(a, str(p))
    wb = openpyxl.load_workbook(p)
    ws = wb["Настройки"]
    for r in ws.iter_rows(min_row=2):
        if r[0].value == "min_stage":
            r[1].value = "II фаза"
        if r[0].value == "clinical_gate":
            r[1].value = "нет"
    wb.save(p)
    res = run_radar([str(found)], str(p), simulations=50)
    glf = _by_name(res, "glucogliflozin")
    missing = {m[0] for m in glf.missing}
    assert "biomarker_prevalence" not in missing and "testing_coverage" not in missing
    assert "population" in missing                      # численность пациентов в РФ задаёт эпидемиология


def test_failed_phase3_primary_is_a_stop_flag(scanned_nononco):
    """III фаза с недостигнутой первичной точкой в реестре — стоп-флаг phase3_failed, кандидат уходит вниз."""
    _root, res, scan = scanned_nononco
    hf = _by_name(res, "cardiostat")
    assert hf.clinical.details["decision_code"] == "stop"
    assert any(f["event_type"] == "phase3_failed" for f in hf.clinical.details["stop_flags"])
    prio = {p["name"]: p for p in scan["priority"]}
    assert prio["cardiostat"]["negative"]
    assert prio["cardiostat"]["rank"] > prio["glucogliflozin"]["rank"]
