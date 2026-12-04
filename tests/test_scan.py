"""Автоматический поиск: разбор источников, сведение дублей, срезы, выпуск, досье, расписание.
Без сети: ответы источников — синтетические образцы в tests/fixtures/scan (схема по документации)."""
import copy
import datetime as dt
import io
import json
import shutil
import urllib.error
from pathlib import Path

import openpyxl
import pytest

from molradar.app.server import Store
from molradar.scan import resolve, schedule
from molradar.scan.check import check_sources
from molradar.scan.http import Http
from molradar.scan.runner import run_scan, work_dirs
from molradar.scan.sources import ctgov, manual, openfda

FX = Path(__file__).parent / "fixtures" / "scan"
A, B = "2026-11-16", "2026-11-22"


class _R(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def make_opener(ctgov_page=None, calls=None):
    page = ctgov_page or json.loads((FX / "ctgov_page1.json").read_text(encoding="utf-8"))

    def opener(req, timeout=0):
        u = req.full_url
        if calls is not None:
            calls.append(u)
        if "clinicaltrials.gov" in u:
            return _R(json.dumps(page).encode())
        if "drugsfda" in u and "submission_status_date" in u:
            return _R((FX / "openfda_page1.json").read_bytes())
        if "drugsfda" in u:
            if "pembrolizumab" in u.lower():
                return _R(b'{"results":[{"application_number":"BLA125514"}]}')
            raise urllib.error.HTTPError(u, 404, "Not Found", {}, None)
        raise urllib.error.URLError("нет сети")
    return opener


def setup_root(tmp_path):
    root = tmp_path / "data"
    d = work_dirs(root)
    shutil.copy(FX / "jrct.csv", d["import"] / "jrct" / "jrct.csv")
    shutil.copy(FX / "grls.csv", d["import"] / "grls" / "grls.csv")
    shutil.copy(FX / "fips.csv", d["import"] / "fips" / "fips.csv")
    return root


@pytest.fixture(scope="module")
def scanned(tmp_path_factory):
    root = setup_root(tmp_path_factory.mktemp("scan"))
    res, scan = run_scan(root, A, B, root / "reports" / "2026-11-23_090000",
                         http=Http(opener=make_opener(), min_interval=0), simulations=200)
    return root, res, scan


# ---------------------------------------------------------------- разбор источников
def test_ctgov_query_uses_date_range_and_phases():
    p = ctgov.query_params(A, B)
    assert "AREA[LastUpdatePostDate]RANGE[2026-11-16,2026-11-22]" in p["filter.advanced"]
    assert "AREA[Phase]PHASE2" in p["filter.advanced"] and p["pageSize"] == 1000


def test_ctgov_experimental_arm_only_and_events():
    page = json.loads((FX / "ctgov_page1.json").read_text(encoding="utf-8"))
    t = ctgov.parse_study(page["studies"][1], "2026-11-23T09:00:00")
    assert [i["name"] for i in t.interventions] == ["Zorbatinib"]       # доцетаксел — препарат сравнения
    kinds = {e.type for e in ctgov.events_of(t, A, B)}
    assert kinds == {"results_posted"}
    stop = ctgov.parse_study(page["studies"][2], "x")
    ev = ctgov.events_of(stop, A, B)
    assert ev[0].type == "trial_halted" and ctgov.stop_is_negative(stop)


def test_ctgov_results_to_evidence_with_citation():
    page = json.loads((FX / "ctgov_page1.json").read_text(encoding="utf-8"))
    t = ctgov.parse_study(page["studies"][1], "2026-11-23T09:00:00")
    row = t.evidence[0]
    assert row["design"] == "rct_open" and row["pfs_hr"] == 0.52
    assert (row["pfs_hr_ci_lower"], row["pfs_hr_ci_upper"]) == (0.41, 0.66)
    assert row["pfs_control_months"] == 4.1 and row["pfs_gain_months"] == 4.2
    assert "resultsSection.outcomeMeasures[0]" in row["source_field"]


def test_openfda_approval_event():
    data = json.loads((FX / "openfda_page1.json").read_text(encoding="utf-8"))
    a = openfda.parse_record(data["results"][0], "x")
    ev = openfda.events_of(a, A, B)
    assert ev[0].type == "approval" and ev[0].event_date == "2026-11-20" and "NEOTINIB" in a.names


def test_manual_import_recognizes_japanese_headers(scanned):
    _root, _res, scan = scanned
    f = next(x for x in scan["manual_files"] if x["source"] == "jrct")
    assert {"trial_id", "interventions", "secondary_ids", "phase"} <= set(f["recognized"])
    assert scan["sources"]["jrct"]["status"] == "ручная выгрузка"
    assert scan["sources"]["chictr"]["status"] == "нет выгрузки"


# ---------------------------------------------------------------- сведение дублей
def test_phonetic_key_matches_russian_inn():
    assert resolve.phonetic("zorbatinib") == resolve.phonetic("зорбатиниб")
    assert resolve.phonetic("Neotinib") == resolve.phonetic("Неотиниб")
    assert resolve.key("BGB-16673") == resolve.key("bgb 16673")


def test_duplicate_trial_across_registries_is_not_double_counted(scanned):
    _root, res, scan = scanned
    abc = next(p for p in scan["priority"] if p["name"] == "abcotinib")
    rel = scan["release"]["sections"]
    starts = [e for s in rel.values() for e in s if e["molecule"] == "abcotinib" and e["type"] == "phase2_start"]
    assert len(starts) == 1                               # NCT07000001 = jRCT2031260001
    assert abc["events"] >= 2


def test_fuzzy_names_are_only_suggested():
    t1 = ctgov.Trial(source="x", trial_id="1", interventions=[{"name": "Abcotinib", "other_names": []}])
    t2 = ctgov.Trial(source="x", trial_id="2", interventions=[{"name": "Abcotinibe", "other_names": []}])
    cl, sug = resolve.build_clusters([t1, t2], [], [])
    assert len(cl) == 2 and sug and sug[0]["similarity"] >= 0.88
    cl, sug = resolve.build_clusters([t1, t2], [], [], merges=[["Abcotinib", "Abcotinibe"]])
    assert len(cl) == 1


# ---------------------------------------------------------------- кандидаты, радар, досье
def test_old_approved_drug_is_not_a_candidate(scanned):
    _root, _res, scan = scanned
    names = [p["name"] for p in scan["priority"]]
    assert "pembrolizumab" not in names and {"abcotinib", "zorbatinib", "neotinib", "xyzumab"} <= set(names)


def test_rf_checks_from_exports(scanned):
    _root, res, _scan = scanned
    by = {r.mol.key: r for r in res.results}
    assert by["neotinib"].screen.decision == "Исключить"           # найден в выгрузке ГРЛС
    assert by["zorbatinib"].mol.rf_patent_found is True              # RU2799999 в выгрузке ФИПС
    assert by["abcotinib"].mol.rf_patent_found is False


def test_priority_is_lexicographic_and_explained(scanned):
    _root, _res, scan = scanned
    pr = scan["priority"]
    assert [p["name"] for p in pr][:2] == ["zorbatinib", "abcotinib"]
    assert pr[0]["loa"] == pytest.approx(0.636)                       # Wong 2019, III фаза с биомаркером
    assert pr[-1]["negative"]                                         # стоп-сигналы — в конце
    assert scan["release"]["top"] == ["zorbatinib", "abcotinib"]


def test_dossier_sections_sources_and_recommendation(scanned):
    _root, _res, scan = scanned
    d = {x["name"]: x for x in scan["dossiers"]}
    z = d["zorbatinib"]
    assert [s["title"] for s in z["sections"]] == ["Когорта пациентов", "Препарат и схема лечения",
                                                   "Клинические доказательства", "Годовая потребность в РФ",
                                                   "Продуктовая гипотеза"]
    facts = [f for s in z["sections"] for f in s["facts"]]
    assert all(f.get("gap") or f["value"] for f in facts)
    assert any("pfs_hr=0.52" in (f["value"] or "") and f["url"].endswith("NCT07000002") for f in facts)
    assert "только лицензия" in z["action"] and z["risk"] and z["revisit"]
    assert "neotinib" not in d and "xyzumab" not in d                  # со стоп-сигналами досье не строится


def test_reuse_snapshot_is_deterministic_and_offline(scanned, tmp_path):
    root, res, scan = scanned
    snap = root / "snapshots" / scan["snapshot"]
    calls = []
    res2, scan2 = run_scan(root, A, B, root / "reports" / "2026-11-23_100000", reuse=snap,
                           http=Http(opener=make_opener(calls=calls), min_interval=0), simulations=200)
    assert calls == []
    strip = lambda s: [{k: v for k, v in p.items()} for p in s["priority"]]
    assert strip(scan2) == strip(scan) and scan2["dossiers"] == scan["dossiers"]


def test_source_down_is_reported_not_skipped(tmp_path):
    root = setup_root(tmp_path)

    def dead(req, timeout=0):
        raise urllib.error.URLError("нет сети")
    res, scan = run_scan(root, A, B, root / "reports" / "r1", http=Http(opener=dead, min_interval=0, retries=1),
                         simulations=50)
    assert scan["sources"]["ctgov"]["status"] == "недоступен" and "нет сети" in scan["sources"]["ctgov"]["message"]
    assert any(p["name"] == "abc-123" for p in scan["priority"])      # ручная выгрузка jRCT всё равно разобрана (только код)


# ---------------------------------------------------------------- два среза, выпуск, сервер
def test_two_snapshots_release_shows_priority_changes(tmp_path):
    root = setup_root(tmp_path)
    store = Store(root / "reports", root)
    m1 = store.scan(A, B, http=Http(opener=make_opener(), min_interval=0))
    page = json.loads((FX / "ctgov_page1.json").read_text(encoding="utf-8"))
    p2 = copy.deepcopy(page)
    s = p2["studies"][0]["protocolSection"]
    s["designModule"]["phases"] = ["PHASE3"]
    s["statusModule"]["studyFirstPostDateStruct"]["date"] = "2026-11-25"
    s["statusModule"]["lastUpdatePostDateStruct"]["date"] = "2026-11-25"
    s["statusModule"]["startDateStruct"]["date"] = "2026-11-26"
    import time
    time.sleep(1.1)
    m2 = store.scan("2026-11-23", "2026-11-29", http=Http(opener=make_opener(p2), min_interval=0))
    data = store.get(m2["id"])
    ch = {c["name"]: c for c in data["scan"]["release"]["changes"]}
    assert data["scan"]["release"]["previous"] == m1["id"]
    assert "abcotinib" in ch and any("стадия" in w for w in ch["abcotinib"]["why"])
    wb = openpyxl.load_workbook(store.root / m2["id"] / "радар.xlsx")
    assert wb.sheetnames[:4] == ["Карточка препарата", "Выпуск", "Приоритет", "Досье"] and "Источники поиска" in wb.sheetnames
    meta = json.loads((store.root / m2["id"] / "meta.json").read_text(encoding="utf-8"))
    assert meta["kind"] == "scan" and meta["period"] == ["2026-11-23", "2026-11-29"]
    assert schedule.load(root)["last_to"] == "2026-11-29"


def test_merge_endpoint_persists(tmp_path):
    root = setup_root(tmp_path)
    store = Store(root / "reports", root)
    store.merge("abcotinib", "abcotinibe", "confirm")
    store.merge("x1", "x2", "reject")
    m = json.loads((root / "merges.json").read_text(encoding="utf-8"))
    assert m == {"confirmed": [["abcotinib", "abcotinibe"]], "rejected": [["x1", "x2"]]}


# ---------------------------------------------------------------- расписание
def test_schedule_due_and_catch_up():
    cfg = {**schedule.DEFAULT, "enabled": True, "weekday": 0, "time": "08:00"}
    mon = dt.datetime(2026, 11, 30, 9, 0)            # понедельник после 08:00
    assert schedule.due(cfg, mon)
    cfg["last_run"] = "2026-11-30T08:01:00"
    assert not schedule.due(cfg, mon)
    assert schedule.due(cfg, dt.datetime(2026, 12, 7, 8, 30))
    assert schedule.period({**cfg, "last_to": None}, mon) == ("2026-11-23", "2026-11-29")
    assert schedule.period({**cfg, "last_to": "2026-11-15"}, mon) == ("2026-11-16", "2026-11-29")   # догнать неделю
    assert not schedule.due({**cfg, "enabled": False, "last_run": None}, mon)


def test_scheduler_tick_starts_scan(tmp_path, monkeypatch):
    root = setup_root(tmp_path)
    store = Store(root / "reports", root)
    schedule.save(root, {"enabled": True, "weekday": 0, "time": "08:00"})
    started = []
    monkeypatch.setattr(store, "start_scan", lambda a, b, trigger="": started.append((a, b, trigger)))
    store.scheduler_tick(dt.datetime(2026, 11, 30, 9, 0))
    assert started == [("2026-11-23", "2026-11-29", "по расписанию")]


def test_check_sources_report(tmp_path):
    root = setup_root(tmp_path)
    page = json.loads((FX / "ctgov_page1.json").read_text(encoding="utf-8"))
    code = check_sources(root, Http(opener=make_opener(page), min_interval=0))
    text = (root / "проверка_источников.txt").read_text(encoding="utf-8")
    assert "[OK] ClinicalTrials.gov" in text and "[OK] FDA" in text and "[OK] jRCT" in text
    assert "[нет выгрузки] ChiCTR" in text and code == 0
