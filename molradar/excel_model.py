"""Редактируемая модель расчёта: Excel с живыми формулами rNPV.

Для каждой посчитанной молекулы — отдельный лист, где все допущения стоят в синих ячейках, а воронка,
выручка и rNPV по каждому пути — формулы. Эксперт меняет цену, долю назначений или аванс и сразу
видит новый rNPV без запуска программы. Формулы повторяют economics.compute() (базовый сценарий);
совпадение проверяется тестом tests/test_early_and_model.py. Monte Carlo в Excel не повторяется: его
результат (ожидаемый rNPV, P(rNPV>0)) записан в сводке как значение из программы.
"""
from __future__ import annotations

import re

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L
from openpyxl.worksheet.datavalidation import DataValidation

FONT = "Arial"
BLUE = Font(name=FONT, color="0000FF")
BLACK = Font(name=FONT)
BOLD = Font(name=FONT, bold=True)
GREEN = Font(name=FONT, color="008000")
TITLE = Font(name=FONT, bold=True, size=13)
NOTE = Font(name=FONT, italic=True, color="5A6679", size=9)
YELLOW = PatternFill("solid", fgColor="FFFF00")
HEAD = PatternFill("solid", fgColor="DCE6F1")
KEY = PatternFill("solid", fgColor="E2F3E8")
THIN = Border(bottom=Side(style="thin", color="B7C3D0"))
WRAP = Alignment(wrap_text=True, vertical="top")
MLN = '#,##0.0;(#,##0.0);"-"'
NUM = '#,##0;(#,##0);"-"'
PCT = '0.0%;(0.0%);"-"'
SCEN = {"low": "B", "base": "C", "high": "D"}


def _sheet_name(i: int, name: str) -> str:
    clean = re.sub(r"[\[\]\*\?/\\:]", "", name)
    return f"{i} {clean}"[:31]


def _row(ws, r, label, cells, fmt=None, font=BLACK, unit="", note=""):
    ws.cell(r, 1, label).font = BLACK
    for col, v in cells.items():
        c = ws.cell(r, col, v)
        c.font = font
        if fmt:
            c.number_format = fmt
    if unit:
        ws.cell(r, 5, unit).font = BLACK
    if note:
        n = ws.cell(r, 6, note)
        n.font, n.alignment = NOTE, Alignment(wrap_text=False, vertical="top")


def _write_molecule(wb, idx: int, r) -> dict:
    inp, econ = r.econ_inputs, r.econ
    ws = wb.create_sheet(_sheet_name(idx, r.mol.name))
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 46
    for col in "BCD":
        ws.column_dimensions[col].width = 13
    ws.column_dimensions["E"].width = 12
    ws.column_dimensions["F"].width = 70

    ws["A1"] = f"{r.mol.name}: модель rNPV"
    ws["A1"].font = TITLE
    ws["A2"] = (f"Стадия: {r.mol.stage}; область: {r.mol.area or 'не распознана'}. Синие ячейки — допущения, их можно "
                f"менять; чёрные — формулы. Расчёт идёт по сценарию в ячейке C4.")
    ws["A2"].font = NOTE
    ws["A4"] = "Сценарий расчёта (low / base / high)"
    ws["A4"].font = BOLD
    ws["C4"] = "base"
    ws["C4"].font, ws["C4"].fill = BLUE, YELLOW
    dv = DataValidation(type="list", formula1='"low,base,high"', allow_blank=False)
    ws.add_data_validation(dv)
    dv.add("C4")
    ws["F4"] = "low — хуже для выручки, high — лучше; меняет все параметры с тремя значениями сразу"
    ws["F4"].font = NOTE

    row = 6
    for j, h in enumerate(["Параметр", "low", "base", "high", "Ед.", "Источник / примечание"], 1):
        c = ws.cell(row, j, h)
        c.font, c.fill, c.alignment = BOLD, HEAD, WRAP
    row += 1
    ref = {}
    for k, p in inp.params.items():
        label = p.label or k
        cells = {2: p.low, 3: p.base, 4: p.high}
        fmt = PCT if (p.unit or "").startswith("доля") or (p.base is not None and 0 < p.high <= 1 and k != "duration_months"
                                                          and "price" not in k) else '#,##0.##'
        src = " | ".join(x for x in (p.kind, p.source, p.note) if x)
        _row(ws, row, label, cells, fmt, BLUE, p.unit, src[:300])
        ws.cell(row, 7, f'=INDEX(B{row}:D{row},MATCH($C$4,{{"low","base","high"}},0))').font = BLACK
        ws.cell(row, 7).number_format = fmt
        ref[k] = f"$G${row}"
        row += 1
    ws.cell(6, 7, "В расчёте").font = BOLD
    ws.cell(6, 7).fill = HEAD
    ws.column_dimensions["G"].width = 13

    row += 1
    ws.cell(row, 1, "Поправка на стадию").font = BOLD
    row += 1
    _row(ws, row, "Множитель вероятности успеха (LOA со стадии)", {3: inp.stage.pos_multiplier}, PCT, BLUE,
         "доля", inp.stage.source[:300])
    ref["stage_pos"] = f"$C${row}"
    row += 1
    _row(ws, row, "Лишние годы до запуска из-за стадии", {3: inp.stage.extra_years}, '0.0', BLUE, "лет")
    ref["stage_years"] = f"$C${row}"
    row += 2

    # --- помесячный расчёт пациентов (горизонт × 12 месяцев)
    years = inp.horizon_years
    months = years * 12
    ws.cell(row, 1, "Пациенты").font = BOLD
    row += 1
    funnel = "*".join(ref[k] for k in inp.funnel_keys)
    _row(ws, row, "Пролеченных пациентов в год (произведение воронки)", {3: f"={funnel}"}, NUM, BLACK, "чел./год",
         "все шаги воронки выше, перемноженные")
    treated = f"$C${row}"
    row += 1
    _row(ws, row, "Новых пациентов в месяц", {3: f"={treated}/12"}, '#,##0.0', BLACK, "чел./мес.")
    starts = f"$C${row}"
    row += 1
    _row(ws, row, "Пациентов на терапии на устойчивом уровне", {3: f"={starts}*{ref['duration_months']}"}, NUM,
         BLACK, "чел.")
    row += 2
    mrow = row
    ws.cell(mrow, 1, "Месяц после запуска").font = BOLD
    ws.cell(mrow + 1, 1, "Пациентов на терапии в месяце").font = BLACK
    for m in range(1, months + 1):
        c = 7 + m
        ws.cell(mrow, c, m).font = BLACK
        ws.cell(mrow + 1, c, f"={starts}*MIN({L(c)}{mrow},{ref['duration_months']})").number_format = NUM
        ws.column_dimensions[L(c)].width = 7
    ws.cell(mrow, 2, "→ помесячно, столбцы H и далее").font = NOTE
    row = mrow + 3

    # --- годы
    ws.cell(row, 1, "По годам после запуска").font = BOLD
    yr = row
    for y in range(years):
        c = ws.cell(yr, 2 + y, f"Год {y + 1}")
        c.font, c.fill = BOLD, HEAD
    ycols = [L(2 + y) for y in range(years)]
    # годы занимают столбцы B…, примечания уходят правее
    row += 1
    rows = {}

    def yline(key, label, f, fmt, font=BLACK):
        nonlocal row
        ws.cell(row, 1, label).font = BLACK
        for y in range(years):
            c = ws.cell(row, 2 + y, f(y))
            c.number_format, c.font = fmt, font
        rows[key] = row
        row += 1

    yline("pm", "Пациенто-месяцев терапии",
          lambda y: f"=SUM({L(8 + 12 * y)}{mrow + 1}:{L(7 + 12 * (y + 1))}{mrow + 1})", NUM)
    yline("ramp", "Доля выхода на целевой спрос (ramp)", lambda y: inp.ramp[y] if y < len(inp.ramp) else 1.0, PCT, BLUE)
    yline("rev", "Выручка по цене оригинала, млн руб.",
          lambda y: f"={ycols[y]}{rows['pm']}*{ref['price_per_month_rub']}/1000000*{ycols[y]}{rows['ramp']}", MLN)
    row += 1

    # --- пути
    out = {"sheet": ws.title, "paths": {}}
    path_rows = []
    for name, p in inp.paths.items():
        ws.cell(row, 1, f"Путь: {name}").font = BOLD
        ws.cell(row, 1).fill = HEAD
        row += 1
        pr = {}
        for key, label, val, fmt, unit in [
            ("one", "Разовые затраты", p.one_time_mln, MLN, "млн руб."),
            ("up", "Аванс за права (upfront)", p.upfront_mln, MLN, "млн руб."),
            ("roy", "Роялти", p.royalty, PCT, "доля выручки"),
            ("cogs", "Себестоимость", p.cogs, PCT, "доля выручки"),
            ("com", "Коммерческие расходы", p.commercial, PCT, "доля выручки"),
            ("pos", "Вероятность успеха пути", p.pos, PCT, "доля"),
            ("ytl", "Лет до запуска по пути", p.years_to_launch, '0.0', "лет"),
        ]:
            _row(ws, row, label, {3: val}, fmt, BLUE, unit, (p.kind + ": " + p.note)[:200] if key == "one" else "")
            pr[key] = f"$C${row}"
            row += 1
        ratio = ref.get("generic_price_ratio") if p.generic else None
        _row(ws, row, "Цена к цене оригинала", {3: f"={ratio}" if ratio else 1}, PCT, BLACK if ratio else BLUE, "доля",
             "дженерик: соотношение цен из исследования FDA (2019)" if ratio else "")
        pr["ratio"] = f"$C${row}"
        row += 1
        _row(ws, row, "Задержка запуска, лет", {3: f"=MAX(0,{pr['ytl']}+{ref['launch_shift_years']}+{ref['stage_years']})"},
             '0.0', BLACK, "лет")
        pr["delay"] = f"$C${row}"
        row += 1
        _row(ws, row, "Вероятность успеха с поправкой на стадию", {3: f"={pr['pos']}*{ref['stage_pos']}"}, PCT, BLACK,
             "доля")
        pr["pos_eff"] = f"$C${row}"
        row += 1
        ws.cell(row, 1, "Коэффициент дисконтирования").font = BLACK
        for y in range(years):
            ws.cell(row, 2 + y, f"=(1+{ref['discount_rate']})^-({pr['delay']}+{y + 1})").number_format = '0.000'
        dfr = row
        row += 1
        ws.cell(row, 1, "Дисконтированная маржа, млн руб.").font = BLACK
        for y in range(years):
            col = ycols[y]
            ws.cell(row, 2 + y, f"={col}{rows['rev']}*{pr['ratio']}*(1-({pr['roy']}+{pr['cogs']}+{pr['com']}))"
                                f"*{col}{dfr}").number_format = MLN
        mr = row
        row += 1
        _row(ws, row, "Приведённая маржа за горизонт, млн руб.", {3: f"=SUM(B{mr}:{ycols[-1]}{mr})"}, MLN, BLACK)
        pr["pv"] = f"$C${row}"
        row += 1
        _row(ws, row, "rNPV, млн руб.", {3: f"=-({pr['one']}+{pr['up']})+{pr['pos_eff']}*{pr['pv']}"}, MLN, BOLD)
        ws.cell(row, 3).fill = KEY
        pr["rnpv"] = f"$C${row}"
        out["paths"][name] = row
        row += 1
        denom = (f"{pr['pos_eff']}*{pr['ratio']}*(1-({pr['roy']}+{pr['cogs']}+{pr['com']}))*"
                 f"SUMPRODUCT(B{rows['pm']}:{ycols[-1]}{rows['pm']},B{rows['ramp']}:{ycols[-1]}{rows['ramp']},"
                 f"B{dfr}:{ycols[-1]}{dfr})")
        _row(ws, row, "Цена месяца терапии, при которой rNPV = 0, руб.",
             {3: f'=IFERROR(({pr["one"]}+{pr["up"]})*1000000/({denom}),"—")'}, NUM, BLACK, "руб.")
        row += 1
        _row(ws, row, "Предельный аванс, при котором rNPV = 0, млн руб.", {3: f"={pr['rnpv']}+{pr['up']}"}, MLN, BLACK,
             "млн руб.", "сколько можно заплатить разработчику за права сейчас при остальных допущениях")
        row += 2
        path_rows.append((name, pr["rnpv"]))

    ws.cell(row, 1, "Лучший путь по rNPV (сценарий C4)").font = BOLD
    cells = ",".join(x[1] for x in path_rows)
    names = ",".join(f'"{n}"' for n, _ in path_rows)
    if len(path_rows) == 1:
        ws.cell(row, 3, path_rows[0][0])
        ws.cell(row + 1, 3, f"={path_rows[0][1]}")
    else:
        ws.cell(row, 3, f"=INDEX({{{names}}},MATCH(MAX({cells}),CHOOSE({{{','.join(str(i + 1) for i in range(len(path_rows)))}}},{cells}),0))")
        ws.cell(row + 1, 3, f"=MAX({cells})")
    ws.cell(row, 3).font = BOLD
    ws.cell(row + 1, 1, "rNPV лучшего пути, млн руб.").font = BOLD
    ws.cell(row + 1, 3).number_format = MLN
    ws.cell(row + 1, 3).font = BOLD
    ws.cell(row + 1, 3).fill = KEY
    out["best_cell"] = f"C{row + 1}"
    out["best_name_cell"] = f"C{row}"
    ws.freeze_panes = "B7"
    return out


def write_formula_model(res, path: str) -> int:
    """Пишет модель по всем молекулам с посчитанной экономикой. Возвращает число листов-моделей."""
    wb = openpyxl.Workbook()
    s = wb.active
    s.title = "Сводка"
    s.sheet_view.showGridLines = False
    s["A1"] = "Редактируемая модель расчёта rNPV"
    s["A1"].font = TITLE
    legend = [
        "Как пользоваться:",
        "• у каждой молекулы свой лист; синие ячейки — допущения (цена, воронка пациентов, затраты и вероятность пути), "
        "их можно менять;",
        "• чёрные ячейки — формулы: rNPV, цена безубыточности и предельный аванс пересчитываются сразу;",
        "• ячейка C4 на листе молекулы выбирает сценарий: low, base или high;",
        "• столбец «Ожидаемый rNPV (Monte Carlo)» — значение из программы на момент выгрузки, в Excel не пересчитывается;",
        "• формулы повторяют расчёт программы (базовый сценарий совпадает до копейки, проверено тестом).",
    ]
    for i, t in enumerate(legend, 3):
        s.cell(i, 1, t).font = BOLD if i == 3 else BLACK
    hr = 3 + len(legend) + 1
    head = ["Молекула", "Стадия", "Лучший путь (из Excel)", "rNPV лучшего пути, млн руб. (из Excel)",
            "Ожидаемый rNPV (Monte Carlo), млн руб.", "P(rNPV>0)", "Рекомендация программы"]
    for j, h in enumerate(head, 1):
        c = s.cell(hr, j, h)
        c.font, c.fill, c.alignment = BOLD, HEAD, WRAP
    n = 0
    for r in res.results:
        if not (r.econ and r.econ_inputs):
            continue
        n += 1
        info = _write_molecule(wb, n, r)
        sh = "'" + info["sheet"].replace("'", "''") + "'"
        row = hr + n
        s.cell(row, 1, r.mol.name).font = BLACK
        s.cell(row, 2, r.mol.stage).font = BLACK
        s.cell(row, 3, f"={sh}!{info['best_name_cell']}").font = GREEN
        c = s.cell(row, 4, f"={sh}!{info['best_cell']}")
        c.font, c.number_format = GREEN, MLN
        st = r.econ.chosen_stats
        s.cell(row, 5, round(st["mean"], 2)).number_format = MLN
        s.cell(row, 6, round(st["prob_positive"], 3)).number_format = PCT
        s.cell(row, 7, r.recommendation).alignment = WRAP
    if not n:
        s.cell(hr + 1, 1, "Ни у одной молекулы экономика не посчитана: заполните допущения и повторите анализ.")
    for col, w in zip("ABCDEFG", [30, 18, 28, 18, 18, 11, 70]):
        s.column_dimensions[col].width = w
    for row in s.iter_rows():
        for c in row:
            if c.font is None or c.font.name != FONT:
                c.font = Font(name=FONT, bold=c.font.bold if c.font else False,
                              color=c.font.color if c.font else None, size=c.font.size if c.font else 11)
    wb.save(path)
    return n
