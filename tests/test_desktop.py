import json
import urllib.request

from molradar.app.desktop import data_dir, start_server


def test_data_dir_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLRADAR_DATA", str(tmp_path / "d"))
    assert data_dir() == tmp_path / "d" and (tmp_path / "d").is_dir()


def test_start_server_serves_ui_and_icon(tmp_path):
    httpd, url = start_server(tmp_path)
    try:
        assert "Радар молекул" in urllib.request.urlopen(url).read().decode()
        assert urllib.request.urlopen(url + "favicon.ico").headers["Content-Type"] == "image/x-icon"
        assert json.loads(urllib.request.urlopen(url + "api/reports").read())["reports"] == []
        assert (tmp_path / "reports").is_dir()
    finally:
        httpd.shutdown()
