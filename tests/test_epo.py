"""Патенты РФ/ЕАПВ через EPO OPS и список «Проверить вручную». Без сети: ответы EPO — по документации OPS v3.2
(BadgerFish JSON: атрибуты с «@», текст в «$»)."""
import json
import shutil
import urllib.error

import pytest

from molradar.scan import checklist, keys
from molradar.scan.http import Http
from molradar.scan.runner import run_scan, work_dirs
from molradar.scan.sources import epo, manual
from test_scan import A, B, FX, _R, make_opener

SEARCH = {"ops:world-patent-data": {"ops:biblio-search": {
    "@total-result-count": "2",
    "ops:search-result": {"exchange-documents": [
        {"exchange-document": {"@system": "ops.epo.org", "@country": "RU", "@doc-number": "2799999", "@kind": "C2",
                               "bibliographic-data": {
                                   "publication-reference": {"document-id": [
                                       {"@document-id-type": "docdb", "country": {"$": "RU"},
                                        "doc-number": {"$": "2799999"}, "kind": {"$": "C2"}, "date": {"$": "20230510"}},
                                       {"@document-id-type": "epodoc", "doc-number": {"$": "RU2799999"}}]},
                                   "application-reference": {"document-id": [
                                       {"@document-id-type": "docdb", "date": {"$": "20190502"}}]},
                                   "invention-title": [{"@lang": "ru", "$": "Зорбатиниб"},
                                                       {"@lang": "en", "$": "Zorbatinib crystalline form"}]}}},
        {"exchange-document": {"@country": "EP", "@doc-number": "3999999", "@kind": "A1"}}]}}}}


def epo_opener(calls):
    base = make_opener(calls=calls)

    def opener(req, timeout=0):
        u = req.full_url
        if "ops.epo.org" in u:
            calls.append((u, dict(req.header_items()), req.data))
            if "accesstoken" in u:
                return _R(b'{"access_token": "TKN", "expires_in": "1199"}')
            if "zorbatinib" in u:
                return _R(json.dumps(SEARCH).encode())
            raise urllib.error.HTTPError(u, 404, "No results", {}, None)
        return base(req, timeout)
    return opener


def test_parse_search_keeps_ru_ea_with_dates_and_title():
    docs = epo.parse_search(SEARCH)
    assert docs == [{"country": "RU", "number": "2799999", "kind": "C2", "published": "2023-05-10",
                     "filed": "2019-05-02", "title": "Zorbatinib crystalline form"}]
    rows = epo.rows_for("zorbatinib", docs, "2026-11-23T09:00:00")
    assert rows[0]["number"] == "RU2799999C2" and rows[0]["until"] == "~2039" and "espacenet" in rows[0]["url"]


def test_client_token_and_query():
    calls = []
    c = epo.Client(Http(opener=epo_opener(calls), min_interval=0), "KEY", "SECRET")
    resp, docs = c.search("zorbatinib")
    tok_url, tok_h, tok_body = calls[0]
    assert tok_url == epo.TOKEN_URL and tok_body == b"grant_type=client_credentials"
    assert tok_h["Authorization"].startswith("Basic ")
    url, h, _ = calls[1]
    assert 'ta%3D%22zorbatinib%22+and+%28pn%3DRU+or+pn%3DEA%29' in url
    assert h["Authorization"] == "Bearer TKN" and h["Accept"] == "application/json"
    assert docs and "TKN" not in resp.url
    assert c.search("nothingib") == (None, [])               # 404 = ничего не найдено
    assert sum("accesstoken" in x[0] for x in calls) == 1     # токен переиспользуется


def _root(tmp_path, creds=True):
    root = tmp_path / "data"
    d = work_dirs(root)
    shutil.copy(FX / "jrct.csv", d["import"] / "jrct" / "jrct.csv")
    shutil.copy(FX / "grls.csv", d["import"] / "grls" / "grls.csv")     # ФИПС не кладём: патенты даёт EPO
    if creds:
        (root / "api_keys.json").write_text(json.dumps({"epo_key": "K", "epo_secret": "S"}), encoding="utf-8")
    return root


def test_scan_uses_epo_patents_and_reuse_is_offline(tmp_path):
    root = _root(tmp_path)
    calls = []
    res, scan = run_scan(root, A, B, root / "reports" / "r1", http=Http(opener=epo_opener(calls), min_interval=0),
                         simulations=100)
    by = {r.mol.key: r for r in res.results}
    assert by["zorbatinib"].mol.rf_patent_found is True               # RU2799999C2 от EPO → только лицензия
    assert scan["sources"]["epo"]["status"] == "ok" and scan["sources"]["epo"]["records"] == 1
    queried = [u for u, *_ in [c for c in calls if isinstance(c, tuple)] if "search" in u]
    assert queried and all("xyzumab" not in u for u in queried)        # I фаза — патенты не запрашиваются
    snap = root / "snapshots" / scan["snapshot"]
    assert json.loads((snap / "epo_patents.json").read_text(encoding="utf-8"))["rows"][0]["number"] == "RU2799999C2"
    calls2 = []
    res2, scan2 = run_scan(root, A, B, root / "reports" / "r2", reuse=snap,
                           http=Http(opener=epo_opener(calls2), min_interval=0), simulations=100)
    assert calls2 == [] and {r.mol.key: r for r in res2.results}["zorbatinib"].mol.rf_patent_found is True


def test_without_key_status_and_checklist(tmp_path):
    root = _root(tmp_path, creds=False)
    res, scan = run_scan(root, A, B, root / "reports" / "r1", http=Http(opener=make_opener(), min_interval=0),
                         simulations=100)
    assert scan["sources"]["epo"]["status"] == "нет ключа"
    ck = scan["checklist"]
    names = {m["name"]: m for m in ck["molecules"]}
    assert "zorbatinib" in names and any(c["what"].startswith("Патенты") for c in names["zorbatinib"]["checks"])
    assert all(not any(c["what"].startswith("ГРЛС") for c in m["checks"]) for m in ck["molecules"])  # ГРЛС выгружен
    codes = {s["code"] for s in ck["sources"]}
    assert "pmda" in codes and "jrct" not in codes and "grls" not in codes   # jRCT выгружен
    assert ck["total"] == sum(len(m["checks"]) for m in ck["molecules"]) + len(ck["sources"])
    assert all(m["name"] not in ("neotinib", "xyzumab") for m in ck["molecules"])   # со стоп-сигналами — нет


def test_bad_key_reported(tmp_path):
    root = _root(tmp_path)

    def opener(req, timeout=0):
        if "ops.epo.org" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
        return make_opener()(req, timeout)
    _res, scan = run_scan(root, A, B, root / "reports" / "r1", http=Http(opener=opener, min_interval=0),
                          simulations=50)
    st = scan["sources"]["epo"]
    assert st["status"] == "недоступен" and "ключ" in st["message"]


def test_keys_file_gets_epo_fields(tmp_path):
    (tmp_path / "api_keys.json").write_text('{"openfda": "X"}', encoding="utf-8")
    keys.ensure_template(tmp_path)
    d = json.loads((tmp_path / "api_keys.json").read_text(encoding="utf-8"))
    assert d["openfda"] == "X" and d["epo_key"] == "" and keys.epo_credentials(tmp_path) is None


def test_pmda_month_dates():
    assert manual._date("March 2024") == "2024-03" and manual._in_period("2024-03", "2024-03-25", "2024-03-31")
    assert not manual._in_period("2024-02", "2024-03-01", "2024-03-07")
