"""Проверка качества радара на истории.

Запуск из папки проекта:  python -m validation.backtest
Результат: validation/историческая_выборка.xlsx (вход радара в формате таблиц клинотдела),
           validation/результаты_проверки.xlsx (решение радара и исход по каждой молекуле, метрики),
           печать сводки в консоль (её же цифры — в docs/проверка_качества.md).

Что проверяется. Радар получает только то, что было известно на дату среза: стадию, показание,
ранние данные эффективности, биомаркер. Исход (регистрация FDA / PMDA / NMPA к 12.2026) радару
не показывается и сравнивается с его решением после расчёта.

Три варианта правила:
  A. прежний радар: всё ниже «III фаза (успешно)» — «Наблюдать» (ни одной рекомендации);
  B. ранний вход без порога вероятности (сигнал эффективности + нет стоп-сигналов);
  C. ранний вход с порогом вероятности регистрации со стадии 10% (первоначальный вариант).
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from molradar.pipeline import run_radar                     # noqa: E402
from molradar.screening import DECISION_EARLY                # noqa: E402
from validation.dataset import ROWS                          # noqa: E402

HEAD = ["МНН", "Класс", "Целевое показание", "Статус в мире", "Эффективность", "Биомаркер",
        "Статус в ГРЛС", "Дата среза", "Исход к 12.2026", "Что произошло"]


def write_input(path: Path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Молекулы"
    ws.append(HEAD)
    for name, klass, ind, stage, eff, bm, date, out, what in ROWS:
        ws.append([name, klass, ind, f"{stage} (на {date})", eff, bm or "не требуется", "не зарегистрирован",
                   date, "зарегистрирован" if out else "не зарегистрирован", what])
    for c in ws[1]:
        c.font = Font(bold=True)
    for col, w in zip("ABCDEFGHIJ", [24, 36, 34, 22, 40, 14, 18, 11, 16, 44]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "B2"
    wb.save(path)


def assumptions_with(min_loa: str, tmp: Path) -> Path:
    from molradar.assumptions import builtin, write_workbook
    a = builtin()
    a.settings["early_min_loa"] = min_loa
    p = tmp / f"допущения_{min_loa.replace('%', '')}.xlsx"
    write_workbook(a, str(p))
    return p


def metrics(pred: list, truth: list) -> dict:
    tp = sum(p and t for p, t in zip(pred, truth))
    fp = sum(p and not t for p, t in zip(pred, truth))
    fn = sum((not p) and t for p, t in zip(pred, truth))
    tn = sum((not p) and (not t) for p, t in zip(pred, truth))
    n = len(truth)
    prec = tp / (tp + fp) if tp + fp else None
    rec = tp / (tp + fn) if tp + fn else None
    return dict(n=n, tp=tp, fp=fp, fn=fn, tn=tn, base=sum(truth) / n, precision=prec, recall=rec,
                specificity=tn / (tn + fp) if tn + fp else None,
                lift=prec / (sum(truth) / n) if prec is not None else None)


def auc(scores: list, truth: list) -> float:
    pos = [s for s, t in zip(scores, truth) if t]
    neg = [s for s, t in zip(scores, truth) if not t]
    wins = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg)
    return wins / (len(pos) * len(neg))


def run(out_dir: Path = HERE, quiet: bool = False) -> dict:
    inp = out_dir / "историческая_выборка.xlsx"
    write_input(inp)
    truth_by = {r[0].lower(): bool(r[7]) for r in ROWS}
    meta_by = {r[0].lower(): r for r in ROWS}
    res = {}
    with tempfile.TemporaryDirectory() as td:
        for label, loa in (("B", "0%"), ("C", "10%")):
            res[label] = run_radar([str(inp)], assumptions=str(assumptions_with(loa, Path(td))), simulations=200)
    rows = []
    for r in res["B"].results:
        key = r.mol.name.lower()
        c = next(x for x in res["C"].results if x.mol.name.lower() == key)
        rows.append(dict(name=r.mol.name, area=r.mol.area or "не распознана", stage=r.mol.stage, loa=r.loa,
                         effect=r.clinical.scores.get("effect"), early_b=r.screen.decision == DECISION_EARLY,
                         early_c=c.screen.decision == DECISION_EARLY, reason_b=r.screen.reason,
                         reason_c=c.screen.reason, truth=truth_by[key], what=meta_by[key][8], date=meta_by[key][6],
                         eff_text=meta_by[key][4]))
    truth = [x["truth"] for x in rows]
    onco = [x["area"] == "Онкология" for x in rows]
    summary = {
        "A": metrics([False] * len(rows), truth),
        "B": metrics([x["early_b"] for x in rows], truth),
        "C": metrics([x["early_c"] for x in rows], truth),
        "B_onco": metrics([x["early_b"] for x, o in zip(rows, onco) if o], [t for t, o in zip(truth, onco) if o]),
        "B_other": metrics([x["early_b"] for x, o in zip(rows, onco) if not o],
                           [t for t, o in zip(truth, onco) if not o]),
        "auc_loa": auc([x["loa"] or 0 for x in rows], truth),
        "auc_effect": auc([x["effect"] or 0 for x in rows], truth),
        "mean_loa": sum(x["loa"] or 0 for x in rows) / len(rows),
    }
    write_results(out_dir / "результаты_проверки.xlsx", rows, summary)
    if not quiet:
        print_summary(rows, summary)
    return {"rows": rows, "summary": summary}


def _p(x):
    return "—" if x is None else f"{x * 100:.0f}%"


def print_summary(rows, s):
    print(f"Молекул: {s['A']['n']}, зарегистрированы: {sum(x['truth'] for x in rows)} ({_p(s['A']['base'])})")
    for k, title in (("A", "A. прежний радар (I–III фаза → «Наблюдать»)"), ("B", "B. ранний вход, без порога LOA"),
                     ("C", "C. ранний вход, LOA ≥ 10%"), ("B_onco", "B, только онкология"),
                     ("B_other", "B, вне онкологии")):
        m = s[k]
        print(f"{title:45s} рекомендовано {m['tp'] + m['fp']:2d}; точность {_p(m['precision'])}; "
              f"полнота {_p(m['recall'])}; специфичность {_p(m['specificity'])}; база {_p(m['base'])}")
    print(f"AUC: вероятность регистрации со стадии (LOA) {s['auc_loa']:.2f}; балл эффекта {s['auc_effect']:.2f}")
    print(f"Средняя LOA по выборке {_p(s['mean_loa'])} против фактической доли регистраций {_p(s['A']['base'])}")
    print("\nОшибки варианта B:")
    for x in rows:
        if x["early_b"] != x["truth"]:
            kind = "ложный пропуск" if x["truth"] else "ложная рекомендация"
            print(f"  {kind:20s} {x['name']:24s} {x['eff_text']:45s} → {x['what']}")


def write_results(path: Path, rows, s):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "По молекулам"
    head = ["Молекула", "Область (радар)", "Стадия на дату среза", "Дата среза", "Ранние данные",
            "LOA со стадии", "Балл эффекта", "Решение B (без порога LOA)", "Решение C (LOA ≥ 10%)",
            "Причина (B)", "Исход к 12.2026", "Что произошло", "Оценка B"]
    ws.append(head)
    green, red = PatternFill("solid", fgColor="E2F3E8"), PatternFill("solid", fgColor="FBE3E1")
    for x in rows:
        ok = x["early_b"] == x["truth"]
        verdict = ("верно: рекомендован и зарегистрирован" if x["truth"] and ok else
                   "верно: отсеян и не зарегистрирован" if ok else
                   "ошибка: пропущен зарегистрированный" if x["truth"] else "ошибка: рекомендован, но не зарегистрирован")
        ws.append([x["name"], x["area"], x["stage"], x["date"], x["eff_text"], x["loa"], x["effect"],
                   "Ранний вход" if x["early_b"] else "Наблюдать", "Ранний вход" if x["early_c"] else "Наблюдать",
                   x["reason_b"], "зарегистрирован" if x["truth"] else "не зарегистрирован", x["what"], verdict])
        ws.cell(ws.max_row, 13).fill = green if ok else red
        ws.cell(ws.max_row, 6).number_format = "0%"
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(wrap_text=True, vertical="top")
    for col, w in zip("ABCDEFGHIJKLM", [22, 22, 14, 10, 40, 10, 10, 16, 16, 50, 16, 44, 36]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions

    m = wb.create_sheet("Метрики")
    m.append(["Вариант правила", "Молекул", "Рекомендовано", "Верно рекомендовано (TP)", "Ложные рекомендации (FP)",
              "Пропущено (FN)", "Верно отсеяно (TN)", "Точность", "Полнота", "Специфичность", "Доля регистраций в выборке",
              "Прирост к базе (точность / база)"])
    names = {"A": "A. Прежний радар: I–III фаза → «Наблюдать»", "B": "B. Ранний вход без порога LOA",
             "C": "C. Ранний вход, LOA ≥ 10%", "B_onco": "B — только онкология", "B_other": "B — вне онкологии"}
    for k, title in names.items():
        q = s[k]
        m.append([title, q["n"], q["tp"] + q["fp"], q["tp"], q["fp"], q["fn"], q["tn"], q["precision"], q["recall"],
                  q["specificity"], q["base"], q["lift"]])
        for col in range(8, 12):
            m.cell(m.max_row, col).number_format = "0%"
        m.cell(m.max_row, 12).number_format = "0.00"
    m.append([])
    m.append(["AUC вероятности регистрации со стадии (LOA)", round(s["auc_loa"], 3)])
    m.append(["AUC балла эффекта", round(s["auc_effect"], 3)])
    m.append(["Средняя LOA по выборке", round(s["mean_loa"], 3)])
    for c in m[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(wrap_text=True, vertical="top")
    m.column_dimensions["A"].width = 46
    for col in "BCDEFGHIJKL":
        m.column_dimensions[col].width = 14
    wb.save(path)


if __name__ == "__main__":
    run()
