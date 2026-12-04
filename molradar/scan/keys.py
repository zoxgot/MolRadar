"""Ключи API источников.

Ключи хранятся в файле «Документы/Радар молекул/api_keys.json» (или в переменных окружения) и никогда не
попадают в срезы, журналы и отчёты: Http добавляет их только к самому запросу.

  {
    "openfda": "ваш_ключ",
    "epo_key": "Consumer Key", "epo_secret": "Consumer Secret"
  }

openFDA без ключа: 240 запросов в минуту и 1000 в сутки с одного IP; с бесплатным ключом — 120 000 в сутки
(https://open.fda.gov/apis/authentication/). ClinicalTrials.gov API v2 ключа не требует.
EPO Open Patent Services (патенты РФ и ЕАПВ): бесплатная регистрация на https://developers.epo.org,
приложение в разделе «My Apps» даёт Consumer Key и Consumer Secret; лимит — 4 ГБ в неделю.
Остальные источники (jRCT, ChiCTR, NMPA, PMDA, ГРЛС, ФИПС, ЕАПВ, закупки) открытого API с ключом не имеют —
для них работает папка ручных выгрузок import/<источник>/.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from ..fsutil import atomic_write_json

FILE = "api_keys.json"
# код ключа -> (сайт, имя параметра запроса, переменная окружения)
KNOWN = {"openfda": ("api.fda.gov", "api_key", "MOLRADAR_OPENFDA_KEY")}


def load(root) -> dict:
    """Возвращает {сайт: {параметр: ключ}} для Http(api_keys=...)."""
    try:
        data = json.loads((Path(root) / FILE).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    out = {}
    for code, (host, param, env) in KNOWN.items():
        key = str(os.environ.get(env) or data.get(code) or "").strip()
        if key and not key.startswith("<"):
            out[host] = {param: key}
    return out


def _data(root) -> dict:
    try:
        d = json.loads((Path(root) / FILE).read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def epo_credentials(root):
    """(key, secret) для EPO OPS или None."""
    d = _data(root)
    k = str(os.environ.get("MOLRADAR_EPO_KEY") or d.get("epo_key") or "").strip()
    s = str(os.environ.get("MOLRADAR_EPO_SECRET") or d.get("epo_secret") or "").strip()
    return (k, s) if k and s else None


def ensure_template(root):
    """Создаёт пустой api_keys.json с подсказкой, чтобы было куда вписать ключ."""
    p = Path(root) / FILE
    if p.exists():
        d = _data(root)
        if d and "epo_key" not in d:              # файл из прошлой версии: добавляем поля EPO, ключи не трогаем
            d.update({"epo_key": "", "epo_secret": "",
                      "_epo": "https://developers.epo.org — регистрация, затем My Apps → Add App: Consumer Key и Consumer Secret"})
            try:
                atomic_write_json(p, d, indent=1)
            except OSError:
                pass
    else:
        try:
            atomic_write_json(p, {
                "openfda": "", "epo_key": "", "epo_secret": "",
                "_openfda": "https://open.fda.gov/apis/authentication/ — введите e-mail, ключ придёт на почту",
                "_epo": "https://developers.epo.org — регистрация, затем My Apps → Add App: Consumer Key и Consumer Secret"},
                indent=1)
        except OSError:
            pass
