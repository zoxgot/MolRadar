"""Надёжная запись файлов на одном ПК.

Файл сначала пишется во временный файл рядом с целевым, сбрасывается на диск и только потом
подменяет оригинал (os.replace — атомарно и в Windows, и в Linux/macOS). Поэтому при отключении
питания или аварийном закрытии на диске остаётся либо старая, либо новая версия, но не пустой
или обрезанный файл.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

SCHEMA_VERSION = 1          # версия формата report.json / meta.json / meta.json среза


def _replace(src: str, dst: str):
    # В Windows замена может на миг упереться в антивирус или открытый просмотр файла
    for i in range(5):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == 4:
                raise
            time.sleep(0.1 * (i + 1))


def atomic_write_bytes(path, data: bytes):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path, text: str, encoding: str = "utf-8"):
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path, obj, **kw):
    kw.setdefault("ensure_ascii", False)
    atomic_write_text(path, json.dumps(obj, **kw))


def atomic_copy(src, dst):
    """Копия, которая не оставляет наполовину скопированный dst."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + dst.name + ".", suffix=".tmp", dir=str(dst.parent))
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        with open(tmp, "rb+") as f:
            os.fsync(f.fileno())
        _replace(tmp, str(dst))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_save_workbook(wb, path):
    """openpyxl: сохранить книгу через временный файл."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.stem + ".", suffix=".xlsx", dir=str(path.parent))
    os.close(fd)
    try:
        wb.save(tmp)
        _replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path, default=None):
    """Читает JSON; повреждённый файл не роняет программу, а откладывается как *.broken для разбора."""
    p = Path(path)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        try:
            bad = p.with_name(p.name + ".broken")
            if not bad.exists():
                shutil.copyfile(p, bad)
        except OSError:
            pass
        return default


def sha256_file(path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def _latest_mtime(d: Path) -> float:
    latest = d.stat().st_mtime
    for root, _dirs, files in os.walk(d):
        for name in files:
            try:
                latest = max(latest, os.stat(os.path.join(root, name)).st_mtime)
            except OSError:
                pass
    return latest


def quarantine_incomplete(parent, marker: str = "meta.json", into: str = "_незавершённые",
                          min_age_hours: float = 4.0) -> list:
    """Папки запусков без файла-признака завершения (marker) остались от сбоя.

    Не удаляются: переносятся в parent/<into>/, чтобы их можно было посмотреть, и не мешают списку отчётов.
    Пропускаются служебные папки (начинаются с «_» или «.») и папки, менявшиеся последние min_age_hours
    часов: в них, возможно, прямо сейчас пишет поиск из другого процесса (он идёт не дольше 3 ч)."""
    parent = Path(parent)
    moved = []
    if not parent.is_dir():
        return moved
    now = time.time()
    for d in parent.iterdir():
        if not d.is_dir() or d.name.startswith(("_", ".")) or (d / marker).exists():
            continue
        try:
            if now - _latest_mtime(d) < min_age_hours * 3600:
                continue
        except OSError:
            continue
        target_dir = parent / into
        target_dir.mkdir(exist_ok=True)
        target = target_dir / d.name
        n = 1
        while target.exists():
            n += 1
            target = target_dir / f"{d.name}_{n}"
        try:
            shutil.move(str(d), str(target))
            moved.append(target)
        except OSError:
            continue
    return moved
