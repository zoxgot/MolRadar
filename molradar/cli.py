"""Командная строка.

  python -m molradar run клиника.xlsx онкорадар.xlsx -o радар.xlsx [-a допущения.xlsx]
  python -m molradar template клиника.xlsx онкорадар.xlsx -o допущения.xlsx [-a старые_допущения.xlsx]
  python -m molradar scan [--from 2026-11-16 --to 2026-11-22] [--dir папка_данных]   поиск по реестрам
  python -m molradar scan --reuse папка_среза      пересчёт по сохранённому срезу без сети
  python -m molradar check-sources                живая проверка доступности источников
  python -m molradar stop-scan [--disable-schedule]  остановить идущий поиск (и выключить расписание)
"""
from __future__ import annotations

import argparse
import os
import sys

from .pipeline import run_radar


def main(argv=None):
    ap = argparse.ArgumentParser(prog="molradar", description="Экономический радар молекул")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_ in (("run", "посчитать рейтинг"), ("template", "создать/обновить файл допущений")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("clinical", nargs="+", help="Excel-файлы клинической команды")
        p.add_argument("-a", "--assumptions", help="файл допущений Excel")
        p.add_argument("-o", "--out", required=True, help="куда сохранить результат (.xlsx)")
        p.add_argument("--simulations", type=int, help="число симуляций Monte Carlo")
        p.add_argument("--seed", type=int)
    sc = sub.add_parser("scan", help="поиск по реестрам и регуляторам, выпуск и досье")
    sc.add_argument("--from", dest="date_from")
    sc.add_argument("--to", dest="date_to")
    sc.add_argument("--dir", help="папка данных (по умолчанию «Документы/Радар молекул»)")
    sc.add_argument("--reuse", help="папка сохранённого среза: пересчёт без сети")
    sc.add_argument("--scheduled", action="store_true", help="запуск по расписанию: период из настроек, только если пора")
    ck = sub.add_parser("check-sources", help="проверить живыми запросами, отвечают ли источники")
    ck.add_argument("--dir")
    st = sub.add_parser("stop-scan", help="остановить идущий поиск (в любом окне или по расписанию)")
    st.add_argument("--dir")
    st.add_argument("--disable-schedule", action="store_true", help="заодно выключить еженедельный поиск")
    a = ap.parse_args(argv)
    if a.cmd in ("scan", "check-sources", "stop-scan"):
        return _scan_cmd(a)
    res = run_radar(a.clinical, a.assumptions, a.simulations, a.seed)
    if a.cmd == "template":
        res.assumptions_template(a.out)
        print(f"Файл допущений: {a.out}")
        return 0
    res.to_excel(a.out)
    model = os.path.splitext(a.out)[0] + "_модель_расчёта.xlsx"
    if res.formula_model(model):
        print(f"Модель с формулами rNPV: {model}")
    print(f"{'Место':>5}  {'Молекула':30} {'rNPV, млн':>10} {'P>0':>6}  Рекомендация")
    for row in res.ranking:
        rnpv = row["Ожидаемый rNPV, млн руб."]
        p = row["P(rNPV>0)"]
        print(f"{row['Место']:>5}  {row['Молекула'][:30]:30} {'' if rnpv is None else f'{rnpv:10.2f}':>10} "
              f"{'' if p is None else f'{p:6.0%}':>6}  {row['Рекомендация'][:90]}")
    print(f"\nОтчёт: {a.out}")
    return 0


def _data_dir(a) -> "Path":
    from pathlib import Path
    if a.dir:
        return Path(a.dir)
    from .app.desktop import data_dir
    return data_dir()


def _scan_cmd(a) -> int:
    root = _data_dir(a)
    if a.cmd == "stop-scan":
        return _stop(a, root)
    if a.cmd == "check-sources":
        from .scan.check import check_sources
        return check_sources(root)
    from .scan.http import ScanCancelled
    if not a.scheduled:
        try:
            return _scan(a, root)
        except ScanCancelled as e:
            print(e)
            return 0
    # Запуск по расписанию идёт без окна: весь вывод и ошибки — в журнал в папке данных
    import contextlib
    import datetime as dt
    import traceback
    with open(root / "журнал_поиска.log", "a", encoding="utf-8", buffering=1) as log, \
            contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        print(f"\n--- {dt.datetime.now():%d.%m.%Y %H:%M:%S}")
        try:
            return _scan(a, root)
        except ScanCancelled as e:
            print(e)
            return 0
        except Exception:
            traceback.print_exc()
            return 1


def _stop(a, root) -> int:
    import time
    from .app.server import Store
    from .scan import schedule
    store = Store(root / "reports", root)
    ext = store.external_scan()
    store.cancel_scan()
    if ext:
        print(f"Поиск (процесс {ext['pid']}) получил команду остановиться; жду до 60 с…")
        for _ in range(60):
            if not store.external_scan():
                break
            time.sleep(1)
        print("Поиск остановлен." if not store.external_scan() else
              "Процесс пока не ответил: он остановится после текущего запроса к сайту (до 40 с).")
    else:
        print("Идущего поиска нет. Оставшиеся служебные файлы (scan.lock) убраны.")
    if a.disable_schedule:
        cfg = schedule.load(root)
        cfg["enabled"] = False
        schedule.save(root, cfg)
        print("Еженедельный поиск выключен в настройках программы.")
    return 0


def _scan(a, root) -> int:
    import datetime as dt
    from .app.server import Store
    from .scan import schedule
    store = Store(root / "reports", root)
    now = dt.datetime.now()
    cfg = schedule.load(root)
    if a.scheduled and not schedule.due(cfg, now):
        print("По расписанию поиск не нужен: расписание выключено или неделя ещё не прошла.")
        return 0
    frm, to = schedule.period(cfg, now)
    frm, to = a.date_from or frm, a.date_to or to
    store.scan_state["step"] = ""
    meta = store.scan(frm, to, "по расписанию" if a.scheduled else "командная строка", reuse=a.reuse)
    data = store.get(meta["id"])
    sc = data["scan"]
    print(f"Период {sc['from']} — {sc['to']}, срез {sc['snapshot']}")
    for code, st in sc["sources"].items():
        if st["status"] != "нет выгрузки":
            print(f"  {st['title']}: {st['status']} ({st['records']}) {st.get('message') or ''}")
    print(f"Кандидатов: {sc['candidates_total']}. Главные:")
    for p in sc["priority"][:5]:
        print(f"  {p['rank']}. {p['name']} — {p['stage']}, вероятность регистрации {p['loa'] if p['loa'] is not None else '—'}"
              + (f"; стоп: {'; '.join(p['negative'])}" if p["negative"] else ""))
    print(f"Отчёт: {store.root / meta['id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
