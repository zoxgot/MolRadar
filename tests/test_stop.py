"""Остановка поиска, «зависшие» замки, лимит повторов, ключи API."""
import datetime as dt
import json
import os
import threading
import time
import urllib.error

import pytest

from molradar.app.server import STOP_FILE, Store
from molradar.scan import keys, schedule
from molradar.scan.http import Http, ScanCancelled, SourceUnavailable


class SlowHttp(Http):
    """Каждый запрос «висит», пока не остановят."""
    def __init__(self):
        super().__init__(min_interval=0, retries=1)
        self.started = threading.Event()

    def get(self, url, params=None):
        self.started.set()
        while True:
            self._sleep(0.1)


def test_cancel_stops_running_scan(tmp_path):
    store = Store(tmp_path / "reports", tmp_path)
    http = SlowHttp()
    orig = store.scan
    store.scan = lambda a, b, trigger="вручную": orig(a, b, trigger, http=http)
    store.start_scan("2026-11-16", "2026-11-22")
    assert http.started.wait(5)
    store.cancel_scan()
    for _ in range(100):
        if not store.scan_state["running"]:
            break
        time.sleep(0.05)
    st = store.scan_status()
    assert not st["running"] and st["cancelled"] and not st["error"]
    assert not (tmp_path / "scan.lock").exists()
    assert not list((tmp_path / "snapshots").glob("*/raw")), "неполный срез удалён"
    assert store.list() == []
    # остановленный поиск не перезапускается расписанием на этой неделе
    cfg = schedule.load(tmp_path)
    cfg["enabled"] = True
    assert not schedule.due(cfg, dt.datetime.now())


def test_stop_file_stops_other_process(tmp_path):
    store = Store(tmp_path / "reports", tmp_path)
    (tmp_path / "scan.lock").write_text(f"{os.getpid()} 2026-11-30T10:00:00", encoding="utf-8")
    other = Store(tmp_path / "reports", tmp_path)      # второе окно видит чужой поиск
    st = other.scan_status()
    assert st["external"] and st["external"]["pid"] == os.getpid()
    other.cancel_scan()
    assert (tmp_path / STOP_FILE).exists()
    with pytest.raises(ScanCancelled):
        store._check_cancel()


def test_dead_process_lock_is_ignored(tmp_path):
    store = Store(tmp_path / "reports", tmp_path)
    (tmp_path / "scan.lock").write_text("999999 2026-11-30T10:00:00", encoding="utf-8")
    assert store.scan_status()["external"] is None
    lock = store._acquire_file_lock()
    assert lock.read_text().startswith(str(os.getpid()))


def test_cancel_when_nothing_runs_clears_leftovers(tmp_path):
    store = Store(tmp_path / "reports", tmp_path)
    (tmp_path / "scan.lock").write_text("999999", encoding="utf-8")
    store.cancel_scan()
    assert not (tmp_path / "scan.lock").exists()


def test_failures_capped_per_week(tmp_path):
    schedule.save(tmp_path, {"enabled": True, "weekday": 0, "time": "08:00"})
    now = dt.datetime(2026, 11, 30, 9, 0)
    for i in range(schedule.MAX_FAILS):
        schedule.record_failure(tmp_path, now + dt.timedelta(hours=2 * i))
    later = now + dt.timedelta(days=2)
    assert not schedule.due(schedule.load(tmp_path), later)
    assert "через неделю" in schedule.describe(schedule.load(tmp_path))
    assert schedule.due(schedule.load(tmp_path), now + dt.timedelta(days=7, hours=1))   # новая неделя


def test_scheduled_failure_is_recorded(tmp_path, monkeypatch):
    store = Store(tmp_path / "reports", tmp_path)
    monkeypatch.setattr(store, "_scan", lambda *a: (_ for _ in ()).throw(RuntimeError("сбой")))
    with pytest.raises(RuntimeError):
        store.scan("2026-11-16", "2026-11-22", "по расписанию")
    assert schedule.load(tmp_path)["fail_count"] == 1
    assert not (tmp_path / "scan.lock").exists()


def test_http_breaker_and_429_not_retried():
    calls = []

    def opener(req, timeout):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many", {}, None)
    h = Http(min_interval=0, retries=3, opener=opener)
    for _ in range(5):
        with pytest.raises(SourceUnavailable, match="429"):
            h.get("https://api.fda.gov/drug/drugsfda.json", {"search": "x"})
    assert len(calls) == 5                      # 429 не повторяется
    with pytest.raises(SourceUnavailable, match="больше не опрашивается"):
        h.get("https://api.fda.gov/drug/drugsfda.json", {"search": "y"})
    assert len(calls) == 5


def test_api_key_sent_but_not_logged(tmp_path):
    (tmp_path / "api_keys.json").write_text(json.dumps({"openfda": "SECRET123"}), encoding="utf-8")
    seen = []

    class R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"results": []}'

    def opener(req, timeout):
        seen.append(req.full_url)
        return R()
    h = Http(min_interval=0, opener=opener, api_keys=keys.load(tmp_path))
    resp = h.get("https://api.fda.gov/drug/drugsfda.json", {"search": "x"})
    assert "api_key=SECRET123" in seen[0]
    assert "SECRET123" not in resp.url and "SECRET123" not in json.dumps(h.log)
    h.get("https://clinicaltrials.gov/api/v2/studies", {"format": "json"})
    assert "api_key" not in seen[1]


def test_api_key_template_created(tmp_path):
    keys.ensure_template(tmp_path)
    assert json.loads((tmp_path / "api_keys.json").read_text(encoding="utf-8"))["openfda"] == ""
    assert keys.load(tmp_path) == {}
