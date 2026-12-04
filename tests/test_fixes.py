"""Регрессионные тесты на исправленные недочёты."""
import base64
import datetime as dt
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import openpyxl
import pytest

from molradar.app.server import Store, make_handler
from molradar.assumptions import apply_workbook, builtin
from molradar.economics import EconInputs, compute
from molradar.model import Param, PathSpec, StageSpec
from molradar.parsing import _phase_order, parse_dose_mg_per_day
from molradar.scan import schedule
from molradar.scan.http import Http
from molradar.scan.sources import manual, openfda

HERE = Path(__file__).parent
EX = HERE.parent / "examples" / "2" / "клиника_НМРЛ_10_молекул.xlsx"


def _f(name, data: bytes):
    return {"name": name, "data": base64.b64encode(data).decode()}


# ---------------------------------------------------------------- сервер
def test_broken_assumptions_are_not_remembered(tmp_path):
    st = Store(tmp_path)
    with pytest.raises(ValueError):
        st.analyze({"files": [_f(EX.name, EX.read_bytes())], "assumptions": _f("a.xlsx", b"not a workbook")})
    assert not st.current_assumptions.exists()          # иначе ломались бы все следующие анализы
    assert st.list() == []
    meta = st.analyze({"files": [_f(EX.name, EX.read_bytes())]})
    assert meta["computed"] == 3


def test_same_file_name_twice_is_kept(tmp_path):
    st = Store(tmp_path)
    meta = st.analyze({"files": [_f(EX.name, EX.read_bytes()), _f(EX.name, EX.read_bytes())]})
    assert len(list((tmp_path / meta["id"] / "входные").glob("*.xlsx"))) == 2


def test_bad_payload_gets_400_not_dropped_connection(tmp_path):
    st = Store(tmp_path)
    with pytest.raises(ValueError):
        st.analyze({"files": [{"name": "x.xlsx"}]})


@pytest.fixture()
def server(tmp_path):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(tmp_path / "reports", tmp_path)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _code(req):
    try:
        return urllib.request.urlopen(req).status
    except urllib.error.HTTPError as e:
        return e.code


def test_foreign_origin_and_host_are_rejected(server):
    body = json.dumps({"enabled": True, "weekday": 1, "time": "09:00"}).encode()
    ok = urllib.request.Request(server + "/api/schedule", data=body, headers={"Content-Type": "application/json"})
    assert _code(ok) == 200
    evil = urllib.request.Request(server + "/api/schedule", data=body, headers={"Origin": "https://evil.example"})
    assert _code(evil) == 403                            # отправка формы с чужого сайта
    sandbox = urllib.request.Request(server + "/api/schedule", data=body, headers={"Origin": "null"})
    assert _code(sandbox) == 403
    rebind = urllib.request.Request(server + "/api/reports", headers={"Host": "evil.example:8765"})
    assert _code(rebind) == 403                          # DNS rebinding


def test_schedule_validation(server):
    for bad in ({"time": "25:00"}, {"weekday": "x"}, {"weekday": None}, {"period_days": 0}):
        req = urllib.request.Request(server + "/api/schedule", data=json.dumps(bad).encode())
        assert _code(req) == 400, bad
    with pytest.raises(ValueError):
        schedule.validate({**schedule.DEFAULT, "time": "8:61"})
    assert schedule.validate({**schedule.DEFAULT, "time": "8:05", "enabled": "true"})["time"] == "08:05"


def test_failed_online_source_does_not_advance_period(tmp_path, monkeypatch):
    root = tmp_path
    store = Store(root / "reports", root)
    schedule.save(root, {"enabled": True, "last_to": "2026-11-15"})

    def fake_run_scan(*a, **k):
        from molradar import run_radar
        res = run_radar([str(EX)], simulations=50)
        scan = {"from": "2026-11-16", "to": "2026-11-22", "snapshot": "s", "release": {"top": []},
                "sources": {"ctgov": {"status": "недоступен"}, "fda": {"status": "ok"}}}
        return res, scan
    monkeypatch.setattr("molradar.scan.runner.run_scan", fake_run_scan)
    monkeypatch.setattr("molradar.scan.report.add_scan_sheets", lambda *a: None)
    store.scan("2026-11-16", "2026-11-22")
    cfg = schedule.load(root)
    assert cfg["last_run"] and cfg["last_to"] == "2026-11-15"   # следующий поиск снова захватит эту неделю
    assert not (root / "scan.lock").exists()


def test_scan_lock_between_processes(tmp_path):
    store = Store(tmp_path / "reports", tmp_path)
    import os
    (tmp_path / "scan.lock").write_text(str(os.getpid()), encoding="utf-8")   # живой процесс
    with pytest.raises(ValueError, match="уже идёт"):
        store.scan("2026-11-16", "2026-11-22")


def test_scheduler_backs_off_after_failure(tmp_path, monkeypatch):
    store = Store(tmp_path / "reports", tmp_path)
    schedule.save(tmp_path, {"enabled": True, "weekday": 0, "time": "08:00"})
    started = []
    monkeypatch.setattr(store, "start_scan", lambda a, b, trigger="": started.append(a))
    now = dt.datetime(2026, 11, 30, 9, 0)
    schedule.record_failure(tmp_path, now - dt.timedelta(minutes=5))
    store.scheduler_tick(now)
    assert started == []
    store.scheduler_tick(now + dt.timedelta(hours=2))
    assert len(started) == 1


# ---------------------------------------------------------------- источники
def test_fda_unknown_is_rechecked_later():
    cache = {"zorbatinib": None}
    calls = []

    class H:
        def get(self, url, params):
            calls.append(params)

            class R:
                def json(self):
                    return {"results": [{}]}
            return R()
    assert openfda.ever_approved(H(), cache, "zorbatinib") is True and calls


@pytest.mark.parametrize("text,phase", [("Phase 2", "II"), ("Phase 1/2", "I/II"), ("Phase 2/3", "II/III"),
                                        ("Phase II/III", "II/III"), ("第III期", "III"), ("Ⅰ期", "I"),
                                        ("Phase Ib/II", "I/II"), ("Phase 3", "III"), ("", "")])
def test_manual_phase(text, phase):
    assert manual._phase(text) == phase


# ---------------------------------------------------------------- разбор и расчёт
def test_phase_and_dose_text():
    assert _phase_order("Ph 2/3, рандомизированное") == 2.0
    assert _phase_order("фаза 3") == 3.0 and _phase_order("3 фаза") == 3.0
    assert parse_dose_mg_per_day("100 мг дважды в день") == 200
    assert parse_dose_mg_per_day("80 мг 1 раз в день") == 80


def test_generic_breakeven_price_in_original_price_units():
    p = Param(1, 1, 1)
    params = {"x": p, "duration_months": Param(12, 12, 12), "price_per_month_rub": Param(100000, 100000, 100000),
              "discount_rate": Param(0.1, 0.1, 0.1), "launch_shift_years": Param(0, 0, 0),
              "generic_price_ratio": Param(0.5, 0.5, 0.5)}
    path = PathSpec("Дженерик", 10, 0, 0, 0.3, 0.1, 0.8, 1, generic=True)
    inp = EconInputs(params=params, funnel_keys=["x"], paths={"g": path}, stage=StageSpec("З", 5, 1, 0))
    vals = {k: v.base for k, v in params.items()}
    be = compute(vals, inp)["paths"]["g"]["be_price"]
    at_be = compute({**vals, "price_per_month_rub": be}, inp)["paths"]["g"]["rnpv"]
    assert abs(at_be) < 1e-6                         # при этой цене оригинала rNPV = 0


def test_assumptions_empty_patent_cell_keeps_restriction(tmp_path):
    a = builtin()
    gen = next(n for n, p in a.paths.items() if p.requires_no_rf_patent)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Пути"
    ws.append(["Путь"] + [""] * 13)
    ws.append([gen, 30] + [None] * 12)               # поменяли только затраты, колонку патента не заполнили
    path = tmp_path / "a.xlsx"
    wb.save(path)
    b = apply_workbook(a, str(path))
    assert b.paths[gen].requires_no_rf_patent and b.paths[gen].one_time_mln == 30


def test_bad_simulations_setting_is_explained(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Настройки"
    ws.append(["Параметр", "Значение"])
    ws.append(["simulations", 0])
    path = tmp_path / "a.xlsx"
    wb.save(path)
    with pytest.raises(ValueError, match="simulations"):
        apply_workbook(builtin(), str(path))
