"""Надёжность на одном ПК: сбой во время записи, повреждённые файлы, незавершённые запуски,
паспорт запуска, журнал, отсутствие сети, повреждённый входной файл."""
import base64
import json
import os
import time
import urllib.error
from pathlib import Path

import pytest

from molradar import fsutil, log
from molradar.app.report_service import migrate_report
from molradar.app.server import Store
from molradar.fsutil import SCHEMA_VERSION, atomic_write_json, quarantine_incomplete, read_json, sha256_file
from molradar.scan import schedule
from molradar.scan.http import Http
from molradar.scan.store import Snapshot

HERE = Path(__file__).parent
NSCLC = HERE.parent / "examples" / "2" / "клиника_НМРЛ_10_молекул.xlsx"
FX = HERE / "fixtures" / "scan"


def _payload(paths):
    return {"files": [{"name": Path(p).name, "data": base64.b64encode(Path(p).read_bytes()).decode()} for p in paths]}


def _age(path: Path, hours: float):
    t = time.time() - hours * 3600
    for root, dirs, files in os.walk(path):
        for n in files + dirs:
            os.utime(os.path.join(root, n), (t, t))
    os.utime(path, (t, t))


# ---------------------------------------------------------------- атомарная запись
def test_failed_write_keeps_previous_version(tmp_path, monkeypatch):
    p = tmp_path / "schedule.json"
    atomic_write_json(p, {"enabled": True})

    def boom(src, dst):
        raise OSError("питание пропало")
    monkeypatch.setattr(fsutil.os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write_json(p, {"enabled": False})
    monkeypatch.undo()
    assert json.loads(p.read_text(encoding="utf-8")) == {"enabled": True}
    assert [x.name for x in tmp_path.iterdir()] == ["schedule.json"]          # временный файл убран


def test_broken_schedule_is_kept_for_diagnosis_and_defaults_used(tmp_path):
    (tmp_path / "schedule.json").write_text('{"enabled": tr', encoding="utf-8")   # обрезанная запись
    cfg = schedule.load(tmp_path)
    assert cfg["enabled"] is False
    assert (tmp_path / "schedule.json.broken").read_text(encoding="utf-8") == '{"enabled": tr'


def test_schedule_save_is_atomic(tmp_path):
    schedule.save(tmp_path, {"enabled": True, "weekday": 2})
    assert schedule.load(tmp_path)["weekday"] == 2
    assert not [x for x in tmp_path.iterdir() if x.name.endswith(".tmp")]


def test_merges_survive_broken_file(tmp_path):
    st = Store(tmp_path / "reports", tmp_path)
    (tmp_path / "merges.json").write_text("", encoding="utf-8")                  # пустой после сбоя
    m = st.merge("a", "b", "confirm")
    assert m["confirmed"] == [["a", "b"]]
    assert read_json(tmp_path / "merges.json")["confirmed"] == [["a", "b"]]


# ---------------------------------------------------------------- восстановление после сбоя
def test_store_moves_old_incomplete_reports_aside(tmp_path):
    reports = tmp_path / "reports"
    old = reports / "2026-11-01_090000"
    (old / "входные").mkdir(parents=True)
    (old / "радар.xlsx").write_bytes(b"half")
    _age(old, 10)
    fresh = reports / "2026-12-04_090000"          # возможно, сейчас пишет поиск из планировщика Windows
    (fresh / "входные").mkdir(parents=True)
    st = Store(reports, tmp_path)
    assert not old.exists() and (reports / "_незавершённые" / old.name / "радар.xlsx").exists()
    assert fresh.exists()
    assert st.list() == []


def test_incomplete_snapshot_is_moved_aside(tmp_path):
    snaps = tmp_path / "snapshots"
    good = snaps / "2026-11-20_080000"
    good.mkdir(parents=True)
    (good / "meta.json").write_text("{}", encoding="utf-8")
    bad = snaps / "2026-11-27_080000"
    (bad / "raw" / "ctgov").mkdir(parents=True)
    _age(bad, 10)
    Store(tmp_path / "reports", tmp_path)
    assert good.exists() and not bad.exists()
    assert (snaps / "_незавершённые" / bad.name).exists()


def test_quarantine_skips_service_folders(tmp_path):
    (tmp_path / "_незавершённые").mkdir()
    (tmp_path / ".cache").mkdir()
    _age(tmp_path, 10)
    assert quarantine_incomplete(tmp_path) == []


def test_snapshot_ignores_raw_file_without_description(tmp_path):
    snap = Snapshot(tmp_path / "s")
    d = snap.folder / "raw" / "ctgov"
    d.mkdir(parents=True)
    (d / "0001.json").write_text("{}", encoding="utf-8")
    (d / "0001.json.meta.json").write_text('{"sha256": "x"}', encoding="utf-8")
    (d / "0002.json").write_text("{}", encoding="utf-8")                        # описание не успело записаться
    (d / ".0003.json.abc.tmp").write_text("", encoding="utf-8")                 # остаток прерванной записи
    assert [p.name for p, _m in snap.raw_files("ctgov")] == ["0001.json"]


def test_broken_report_json_gives_not_found_not_crash(tmp_path):
    st = Store(tmp_path)
    meta = st.analyze(_payload([NSCLC]))
    (tmp_path / meta["id"] / "report.json").write_text('{"molecules": [', encoding="utf-8")
    assert st.get(meta["id"]) is None
    assert st.list()[0]["id"] == meta["id"]        # список отчётов по-прежнему открывается


# ---------------------------------------------------------------- паспорт запуска и журнал
def test_report_has_run_passport(tmp_path):
    st = Store(tmp_path)
    meta = st.analyze(_payload([NSCLC]))
    run = meta["run"]
    assert meta["schema_version"] == SCHEMA_VERSION and run["schema_version"] == SCHEMA_VERSION
    assert run["run_id"].startswith("analyze-") and run["app_version"]
    inp = run["inputs"][0]
    assert inp["name"] == NSCLC.name and inp["sha256"] == sha256_file(NSCLC)
    assert run["settings"]                          # настройки расчёта, с которыми получен результат
    saved = json.loads((tmp_path / meta["id"] / "meta.json").read_text(encoding="utf-8"))
    assert saved["run"]["inputs"][0]["sha256"] == inp["sha256"]


def test_log_has_json_lines_with_run_id(tmp_path):
    st = Store(tmp_path / "reports", tmp_path)
    meta = st.analyze(_payload([NSCLC]))
    for h in log.get_logger().handlers:
        h.flush()
    lines = [json.loads(x) for x in (tmp_path / "logs" / "radar.log").read_text(encoding="utf-8").splitlines()]
    done = next(x for x in lines if x["event"] == "analyze.done")
    assert done["report"] == meta["id"] and done["run"] == meta["run"]["run_id"]
    assert {x["run"] for x in lines if x["event"].startswith("analyze.")} == {meta["run"]["run_id"]}


def test_failed_analysis_is_logged_with_trace(tmp_path):
    st = Store(tmp_path / "reports", tmp_path)
    junk = {"files": [{"name": "клиника.xlsx", "data": base64.b64encode(b"not a zip").decode()}]}
    with pytest.raises(ValueError, match="Не удалось прочитать"):
        st.analyze(junk)
    assert st.list() == [] and not [d for d in (tmp_path / "reports").iterdir() if d.is_dir()
                                    and not d.name.startswith("_")]
    for h in log.get_logger().handlers:
        h.flush()
    lines = [json.loads(x) for x in (tmp_path / "logs" / "radar.log").read_text(encoding="utf-8").splitlines()]
    failed = next(x for x in lines if x["event"] == "analyze.failed")
    assert failed["level"] == "ERROR" and "trace" in failed


def test_old_report_without_schema_version_still_opens():
    data = {"molecules": [{"key": "x", "name": "x", "econ": None}]}
    out = migrate_report(data)
    assert out["schema_version"] == SCHEMA_VERSION


# ---------------------------------------------------------------- сквозной сценарий без сети
def test_offline_scan_end_to_end(tmp_path):
    import shutil
    root = tmp_path / "data"
    store = Store(root / "reports", root)
    from molradar.scan.runner import work_dirs
    shutil.copy(FX / "jrct.csv", work_dirs(root)["import"] / "jrct" / "jrct.csv")
    schedule.save(root, {"last_to": "2026-11-15"})

    def dead(req, timeout=0):
        raise urllib.error.URLError("нет сети")
    meta = store.scan("2026-11-16", "2026-11-22", http=Http(opener=dead, min_interval=0, retries=1))
    # Отчёт создан по ручной выгрузке, источники без сети честно помечены, период не сдвинут
    assert meta["sources"]["ctgov"]["status"] == "недоступен"
    assert schedule.load(root)["last_to"] == "2026-11-15"
    snap = root / "snapshots" / meta["snapshot"]
    smeta = json.loads((snap / "meta.json").read_text(encoding="utf-8"))
    assert smeta["schema_version"] == SCHEMA_VERSION and smeta["run_id"].startswith("scan-")
    assert any(k.startswith("raw/jrct/") for k in smeta["files"])
    assert not (root / "scan.lock").exists()
