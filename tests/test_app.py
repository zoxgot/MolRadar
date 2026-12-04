import base64
import json
import os
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from molradar.app.server import Store, make_handler

HERE = Path(__file__).parent
EX = [HERE.parent / "examples" / f for f in ("2/клиника_НМРЛ_10_молекул.xlsx", "онкорадар_10_кодов.xlsx")]


def _payload(paths):
    return {"files": [{"name": p.name, "data": base64.b64encode(p.read_bytes()).decode()} for p in paths]}


def test_store_analyze_list_get_delete(tmp_path):
    st = Store(tmp_path)
    meta = st.analyze(_payload(EX))
    assert meta["molecules"] == 20 and meta["computed"] == 3 and meta["leader"] == "taletrectinib"
    assert (tmp_path / meta["id"] / "радар.xlsx").exists()
    assert (tmp_path / meta["id"] / "входные" / "клиника_НМРЛ_10_молекул.xlsx").exists()
    assert [r["id"] for r in st.list()] == [meta["id"]]
    data = st.get(meta["id"])
    tal = next(m for m in data["molecules"] if m["key"] == "taletrectinib")
    assert tal["econ"]["path"] and len(tal["econ"]["revenue"]) == 5
    assert st.get("../etc") is None
    assert st.delete(meta["id"]) and st.list() == []


def test_rejects_non_excel(tmp_path):
    st = Store(tmp_path)
    try:
        st.analyze({"files": [{"name": "x.txt", "data": base64.b64encode(b"hi").decode()}]})
    except ValueError as e:
        assert "не Excel" in str(e)
    else:
        raise AssertionError("ожидалась ошибка")
    assert st.list() == []


def test_http_roundtrip(tmp_path):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(tmp_path)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        html = urllib.request.urlopen(base + "/").read().decode()
        assert "Провести анализ" in html
        req = urllib.request.Request(base + "/api/analyze", data=json.dumps(_payload(EX[:1])).encode(),
                                     headers={"Content-Type": "application/json"})
        rid = json.loads(urllib.request.urlopen(req).read())["report"]["id"]
        lst = json.loads(urllib.request.urlopen(base + "/api/reports").read())
        assert lst["reports"][0]["id"] == rid
        x = urllib.request.urlopen(f"{base}/api/reports/{rid}/radar.xlsx")
        assert x.headers["Content-Type"].startswith("application/vnd.openxml") and len(x.read()) > 1000
    finally:
        httpd.shutdown()
