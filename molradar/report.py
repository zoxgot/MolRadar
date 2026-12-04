"""Итоговый отчёт Excel и табличные строки для приложения."""
from __future__ import annotations

from collections import OrderedDict

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .assumptions import LABELS
from .model import KIND_PLACEHOLDER
from .screening import CRITERIA_RU, DECISION_CALC

HEAD = PatternFill("solid", fgColor="DCE6F1")
GREEN = PatternFill("solid", fgColor="E2F0D9")
AMBER = PatternFill("solid", fgColor="FFF2CC")
GREY = PatternFill("solid", fgColor="F2F2F2")
BOLD = Font(bold=True)
WRAP = Alignment(wrap_text=True, vertical="top")

GROUP_RU = {"rnpv": "Посчитано", "missing": "В расчёт, не хватает данных"}


def _r(x, n=2):
    return None if x is None else round(x, n)


def _source_short(src: str) -> str:
    if src.startswith("клинический фильтр"):
        return "клинический фильтр"
    return "клинотдел" if src.startswith("клинотдел") else "автооценка"


def _js(items, fn):
    return "; ".join(fn(x) for x in items) if items else None


def ranking_rows(res) -> list:
    rows = []
    for r in res.results:
        e = r.econ
        st = e.chosen_stats if e else {}
        bp = e.base["paths"][e.path] if e else {}
        rows.append(OrderedDict([
            ("Место", r.place),
            ("Молекула", r.mol.name),
            ("Группа", GROUP_RU.get(r.group, r.group)),
            ("Рекомендация", r.recommendation),
            ("Путь", e.path if e else None),
            ("Ожидаемый rNPV, млн руб.", _r(st.get("mean"))),
            ("P(rNPV>0)", _r(st.get("prob_positive"), 3)),
            ("P10, млн", _r(st.get("p10"))),
            ("P90, млн", _r(st.get("p90"))),
            ("rNPV базовый, млн", _r(bp.get("rnpv"))),
            ("Пациентов в год (база)", _r(e.base["treated_per_year"], 1) if e else None),
            ("Цена безубыточности, руб./мес.", round(bp["be_price"]) if e and bp.get("be_price") else None),
            ("Главные рычаги", ", ".join(s["label"] for s in e.sens[:3]) if e else None),
            ("Клинический балл", r.clinical.total),
            ("Сигнал", r.clinical.signal),
            ("Источник балла", _source_short(r.clinical.source)),
            ("Решение клинфильтра", r.clinical.details["decision"] if r.clinical.details else None),
            ("Тип препарата", r.mol.modality),
            ("Область", r.mol.area or "не распознана"),
            ("Стадия", r.mol.stage),
            ("Решение отбора", r.screen.decision),
            ("Причина", r.screen.reason),
            ("Не хватает", "; ".join(m[1] for m in r.missing) or None),
        ]))
    return rows


def _sheet(wb, title, rows, widths=None, fills=None):
    ws = wb.create_sheet(title)
    if not rows:
        ws.append(["Нет данных"])
        return ws
    header = list(rows[0].keys())
    ws.append(header)
    for c in ws[1]:
        c.font, c.fill, c.alignment = BOLD, HEAD, WRAP
    for i, row in enumerate(rows):
        ws.append([row.get(h) for h in header])
        if fills and fills[i]:
            for c in ws[ws.max_row]:
                c.fill = fills[i]
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = WRAP
    for j, h in enumerate(header, 1):
        w = (widths or {}).get(h, max(10, min(45, len(h) + 2)))
        ws.column_dimensions[get_column_letter(j)].width = w
    ws.freeze_panes = "C2" if len(header) > 3 else "A2"
    ws.page_setup.orientation = "landscape"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.auto_filter.ref = ws.dimensions
    return ws


def write_report(res, path: str):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    from .summary import candidate_summary, primary_result, write_card_sheet
    primary = primary_result(res)
    write_card_sheet(wb, candidate_summary(primary) if primary else None)

    # 0. Результат: только молекулы, прошедшие клинику и экономику (по убыванию ожидаемого rNPV)
    ws = wb.create_sheet("Результат")
    ws.append(["Воронка отбора: клиника → экономика"])
    ws["A1"].font = BOLD
    for stage, n, note in res.funnel:
        ws.append([stage, n, note])
    ws.append([])
    head = ["№", "Молекула", "Ожидаемый rNPV, млн руб.", "P(rNPV>0)", "P10, млн", "P90, млн", "Путь",
            "Клинический балл", "Сигнал", "Источник балла", "Стадия", "Область", "Заглушек в расчёте"]
    ws.append(head)
    for c in ws[ws.max_row]:
        c.font, c.fill, c.alignment = BOLD, HEAD, WRAP
    fin = res.finalists
    for i, r in enumerate(fin, 1):
        st = r.econ.chosen_stats
        ws.append([i, r.mol.name, _r(st["mean"]), _r(st["prob_positive"], 3), _r(st["p10"]), _r(st["p90"]),
                   r.econ.path, r.clinical.total, r.clinical.signal, _source_short(r.clinical.source), r.mol.stage,
                   r.mol.area or "не распознана", len(r.placeholders)])
        for c in ws[ws.max_row]:
            c.fill = GREEN
    if not fin:
        ws.append(["", "Выгодных молекул нет: ни одна не прошла оба этапа. Причины — листы «Рейтинг» и «Отбор»."])
    ws.append([])
    ws.append(["Ранний вход: I–III фаза (права на РФ/ЕАЭС до регистрации в мире)"])
    ws[ws.max_row][0].font = BOLD
    early = res.early_entry
    if early:
        ws.append(["Молекула", "Стадия", "Область", "Вероятность регистрации со стадии", "Балл эффекта",
                   "Предельный аванс, млн руб.", "Рекомендация"])
        for c in ws[ws.max_row]:
            c.font, c.fill, c.alignment = BOLD, HEAD, WRAP
        for r in early:
            ws.append([r.mol.name, r.mol.stage, r.mol.area or "не распознана", _r(r.loa, 3),
                       r.clinical.scores.get("effect"), _r(r.max_upfront), r.recommendation])
    else:
        ws.append(["", "Ни одна молекула I–III фазы не прошла условия раннего входа: причины — лист «Отбор»."])
    for j, w in enumerate([34, 30, 14, 11, 11, 11, 30, 12, 12, 22, 22, 22, 12], 1):
        ws.column_dimensions[get_column_letter(j)].width = w

    # 1. Рейтинг
    rows = ranking_rows(res)
    fills = []
    for r in res.results:
        if r.econ and r.recommendation.startswith("Изучать"):
            fills.append(GREEN)
        elif r.econ or r.group == "missing":
            fills.append(AMBER)
        else:
            fills.append(GREY if r.group in ("Исключить",) else None)
    _sheet(wb, "Рейтинг", rows, {"Молекула": 28, "Рекомендация": 50, "Причина": 45, "Главные рычаги": 40,
                                 "Не хватает": 45, "Тип препарата": 24, "Группа": 18}, fills)

    # 2. Отбор
    rows = []
    for r in res.results:
        m = r.mol
        rows.append(OrderedDict([
            ("Молекула", m.name), ("Ключ", m.key), ("Решение", r.screen.decision), ("Причина", r.screen.reason),
            ("Тип препарата", m.modality), ("Область", m.area or "не распознана (ставки «все показания»)"),
            ("Область определена по", m.area_basis or None), ("Стадия", m.stage),
            ("Зарегистрирован где-либо", {True: "да", False: "нет", None: "?"}[m.registered_anywhere]),
            ("Отказ регулятора", "да" if m.regulator_refusal else "нет"),
            ("В ГРЛС", {True: "да", False: "нет", None: "не проверен"}[m.rf_registered]),
            ("Патент РФ/ЕАПВ", {True: "найден", False: "не найден (проверить)", None: "нет данных"}[m.rf_patent_found]),
            ("Зарубежная защита до", m.foreign_patent_until),
            ("Популяция", m.population or None), ("Доза, мг/сут", m.dose_mg_per_day),
            ("Предупреждения", "; ".join(r.screen.warnings) or None),
            ("Статус в мире (текст)", m.raw.get("world_status")), ("ГРЛС (текст)", m.raw.get("grls")),
            ("Патенты (текст)", m.text("patents", "rf_patent_cover", "patent_term") or None),
            ("Источники", "; ".join(m.sources)),
        ]))
    _sheet(wb, "Отбор", rows, {"Молекула": 28, "Причина": 45, "Предупреждения": 50, "Статус в мире (текст)": 50,
                               "Патенты (текст)": 50, "Источники": 40, "ГРЛС (текст)": 30})

    # 3. Клинический балл
    rows = []
    for r in res.results:
        c = r.clinical
        row = OrderedDict([("Молекула", r.mol.name), ("Итоговый балл", c.total), ("Сигнал", c.signal)])
        for k, ru in CRITERIA_RU.items():
            row[ru] = c.scores.get(k)
        row["Источник оценки"] = c.source
        for k, v in c.basis.items():
            row["Основание: " + k] = v
        rows.append(row)
    keys = []
    for row in rows:
        keys += [k for k in row if k not in keys]
    rows = [OrderedDict((k, row.get(k)) for k in keys) for row in rows]
    w = {"Молекула": 28, "Источник оценки": 40}
    w.update({k: 45 for k in keys if k.startswith("Основание")})
    _sheet(wb, "Клинический балл", rows, w)

    # 3а. Клинический фильтр: подробно
    rows = []
    for r in res.results:
        d = r.clinical.details
        if not d:
            continue
        alt = {_source_short(a.source): a.total for a in r.clinical.alternatives}
        rows.append(OrderedDict([
            ("Молекула", r.mol.name), ("Показание", d["indication"]), ("Решение фильтра", d["decision"]),
            ("Балл C", r.clinical.total), ("Сигнал", r.clinical.signal),
            ("Исследование", d["best_trial_id"]), ("Дизайн", d["design"]),
            ("Форма оценки эффекта (ESMO-MCBS; P — первичная точка вне онкологии)", d["esmo_form"]), ("Степень", d["esmo_grade"]),
            *[(ru, r.clinical.scores.get(k)) for k, ru in CRITERIA_RU.items()],
            ("Стоп-флаги", _js(d["stop_flags"], lambda x: f"{x['label']} ({x['country']}): {x['source_url']}")),
            ("Предупреждения", _js(d["warnings"], str)),
            ("Пробелы в данных", _js(d["data_gaps"], str)),
            ("Не оценены", _js(d["skipped_trials"], lambda x: f"{x['trial_id']}: {', '.join(x['reason'])}")),
            ("Все исследования", _js(d["all_trials"], lambda x: f"{x['trial_id']}: {x['clinical_score']}")),
            ("Другие показания", _js(d["other_indications"], lambda x: f"{x['indication']}: {x['clinical_score']} ({x['decision']})")),
            ("Оценка клинотдела (сверка)", alt.get("клинотдел")),
            ("Автооценка по тексту (сверка)", alt.get("автооценка")),
            ("Отбор по биомаркеру", {True: "да", False: "нет"}.get(r.biomarker, "неизвестно")),
            ("Критерии", d["criteria_version"]), ("Дата оценки", d["assessment_date"]),
        ]))
    if rows:
        _sheet(wb, "Клинический фильтр", rows, {"Молекула": 28, "Показание": 26, "Решение фильтра": 28,
                                                "Стоп-флаги": 60, "Предупреждения": 45, "Пробелы в данных": 40,
                                                "Не оценены": 50, "Все исследования": 30, "Другие показания": 40})
    if res.clin is not None and (res.clin.problems or res.clin.unmatched):
        rows = [OrderedDict([("Проблема", t), ("Кто исправляет", "клиническая команда")]) for t in res.clin.problems]
        rows += [OrderedDict([("Проблема", f"молекулы «{n}» нет в клинических таблицах радара — балл не использован"),
                              ("Кто исправляет", "клиническая команда")]) for n in res.clin.unmatched]
        _sheet(wb, "Проверка клинданных", rows, {"Проблема": 110, "Кто исправляет": 24})

    # 3б. Соответствие профилю компании
    if res.settings.get("company_profile") == "Изварино Фарма":
        rows = []
        for r in res.results:
            for what, st, why, url in r.fit:
                rows.append(OrderedDict([("Молекула", r.mol.name), ("Критерий", what), ("Оценка", st),
                                         ("Пояснение", why), ("Источник", url or None)]))
            for n, why in r.closed_paths.items():
                rows.append(OrderedDict([("Молекула", r.mol.name), ("Критерий", f"Путь «{n}»"), ("Оценка", "закрыт"),
                                         ("Пояснение", why), ("Источник", None)]))
            if r.capacity:
                c = r.capacity
                rows.append(OrderedDict([("Молекула", r.mol.name), ("Критерий", "Мощность"),
                                         ("Оценка", f"{c['share'] * 100:.4f}%" if c.get("share") is not None else "—"),
                                         ("Пояснение", f"{c['packs_per_year']:.0f} упаковок в год на устойчивом уровне "
                                                       f"из {c['capacity']:.0f}"), ("Источник", None)]))
        _sheet(wb, "Профиль Изварино", rows, {"Молекула": 28, "Критерий": 30, "Оценка": 12, "Пояснение": 90,
                                              "Источник": 50})

    # 4. Экономика по путям
    rows = []
    for r in res.results:
        if not r.econ:
            continue
        e = r.econ
        for name, b in e.base["paths"].items():
            st = e.mc["path_stats"][name]
            row = OrderedDict([
                ("Молекула", r.mol.name), ("Путь", name), ("Выбран", "да" if name == e.path else ""),
                ("Ожидаемый rNPV (MC)", _r(st["mean"])), ("Медиана", _r(st["median"])), ("P10", _r(st["p10"])),
                ("P90", _r(st["p90"])), ("P(rNPV>0)", _r(st["prob_positive"], 3)),
                ("Доля побед в симуляциях", _r(e.mc["path_win_share"][name], 3)),
                ("rNPV низкий", _r(e.low["paths"][name]["rnpv"])), ("rNPV базовый", _r(b["rnpv"])),
                ("rNPV высокий", _r(e.high["paths"][name]["rnpv"])), ("NPV без риска (база)", _r(b["npv_norisk"])),
                ("Разовые затраты, млн", b["invest"]), ("PoS с поправкой на стадию", _r(b["pos"], 3)),
                ("Цена к цене оригинала (база)", _r(b.get("price_ratio", 1.0), 3)),
                ("Лет до запуска", b["delay"]), ("Цена безубыточности, руб./мес.", round(b["be_price"]) if b["be_price"] else None),
                ("Множитель спроса для окупаемости", _r(b["demand_mult"])),
                ("Пациентов в год", _r(e.base["treated_per_year"], 1)),
                ("Пациентов на терапии (устойч.)", _r(e.base["steady_patients"], 1)),
            ])
            for y, v in enumerate(e.base["rev_year"], 1):
                row[f"Выручка, год {y}"] = _r(v * b.get("price_ratio", 1.0))
            for y, v in enumerate(e.base["api_kg_year"], 1):
                row[f"Субстанция, кг, год {y}"] = _r(v, 3) if r.econ_inputs.dose_mg_per_day else None
            rows.append(row)
    _sheet(wb, "Экономика", rows, {"Молекула": 28})

    # 5. Чувствительность
    rows = []
    for r in res.results:
        if not r.econ:
            continue
        for s in r.econ.sens:
            rows.append(OrderedDict([("Молекула", r.mol.name), ("Путь", r.econ.path), ("Параметр", s["label"]),
                                     ("Код", s["param"]), ("rNPV при низком", _r(s["rnpv_low"])),
                                     ("rNPV базовый", _r(s["base"])), ("rNPV при высоком", _r(s["rnpv_high"])),
                                     ("Размах", _r(s["swing"]))]))
    _sheet(wb, "Чувствительность", rows, {"Молекула": 28, "Параметр": 50})

    # 6. Чего не хватает
    rows = []
    for r in res.results:
        for k, label, who in r.missing:
            rows.append(OrderedDict([("Молекула", r.mol.name), ("Что", label), ("Код", k), ("Кто даёт", who),
                                     ("Зачем", "без этого rNPV не считается")]))
        for k in r.placeholders:
            label, _u, who = LABELS.get(k, (k, "", ""))
            rows.append(OrderedDict([("Молекула", r.mol.name), ("Что", label), ("Код", k), ("Кто даёт", who),
                                     ("Зачем", "в расчёте заглушка (тип «условное»): заменить реальными данными")]))
        if r.econ:
            for name, p in r.econ_inputs.paths.items():
                if p.kind == KIND_PLACEHOLDER:
                    rows.append(OrderedDict([("Молекула", r.mol.name), ("Что", f"затраты и PoS пути «{name}»"),
                                             ("Код", "paths"), ("Кто даёт", "технологи / регуляторика / финансы"),
                                             ("Зачем", "в расчёте заглушка: заменить оценкой")]))
        for wmsg in r.screen.warnings:
            if r.screen.decision == DECISION_CALC:
                rows.append(OrderedDict([("Молекула", r.mol.name), ("Что", wmsg), ("Код", "проверка"),
                                         ("Кто даёт", "юристы / регуляторика"), ("Зачем", "влияет на отбор и доступные пути")]))
    _sheet(wb, "Чего не хватает", rows, {"Молекула": 28, "Что": 60, "Кто даёт": 30, "Зачем": 55})

    # 7. Допущения, использованные в расчёте
    rows = []
    for r in res.results:
        if not r.econ_inputs:
            continue
        for k, p in r.econ_inputs.params.items():
            rows.append(OrderedDict([("Молекула", r.mol.name), ("Параметр", LABELS.get(k, (p.label or k,))[0]),
                                     ("Код", k), ("Низкий", p.low), ("Базовый", p.base), ("Высокий", p.high),
                                     ("Тип", p.kind), ("Откуда", p.source), ("Комментарий", p.note)]))
    _sheet(wb, "Допущения", rows, {"Молекула": 28, "Параметр": 45, "Комментарий": 90, "Откуда": 28})

    # 8. О расчёте
    ws = wb.create_sheet("О расчёте")
    info = [
        ("Дата расчёта", res.created),
        ("Клинические файлы", "; ".join(res.book.files)),
        ("Профиль компании", str(res.settings.get("company_profile"))),
        ("Веса клинического балла", str(res.book.weights or "по умолчанию 0,25/0,35/0,15/0,15/0,10")),
        ("Клинический фильтр", (f"критерии {res.clin.cfg['version']}, дата оценки {res.clin.assessment_date}, "
                                f"оценено пар «молекула + показание»: {len(res.clin.rows)}")
         if res.clin is not None and res.clin.active else "клинических данных фильтра нет: балл клинотдела или автооценка"),
        *[(k, str(v)) for k, v in res.settings.items()],
        ("", ""),
        ("Как читать", "Рейтинг: сначала посчитанные молекулы по ожидаемому rNPV, затем те, где не хватает данных, "
                       "затем кандидаты в партнёрство, «наблюдать» и исключённые (внутри групп — по клиническому баллу)."),
        ("Ограничения", "Параметры Monte Carlo независимы (корреляции не заданы), распределения треугольные по "
                        "low/base/high. Горизонт ограничен, терминальной стоимости нет. Заглушки (тип «условное») "
                        "делают абсолютные значения rNPV ориентировочными: надёжнее сравнение молекул между собой."),
        ("", "Автооценка клинического балла — ориентир по тексту таблицы; окончательную оценку даёт клинотдел."),
        ("", "Отсутствие патента РФ в таблице означает «не найден в открытых источниках», а не «нет патента»."),
        ("", ""),
        ("Стадии: историческая вероятность регистрации (LOA) и срок", ""),
        *[(st.name, f"PoS ×{st.pos_multiplier:g}; при отборе по биомаркеру ×{st.pos_multiplier_biomarker:g}; "
                    f"+{st.extra_years:g} г. до регистрации. {st.source}")
          for st in res.assumptions.stages.values() if st.pos_multiplier_biomarker is not None],
        ("Источники стадий", "BIO/Informa/QLS. Clinical Development Success Rates 2011–2020 (2021), онкология, рис. 6–7 и 17b; "
                             "Wong CH, Siah KW, Lo AW. Biostatistics 2019;20(2):273–286, табл. 3; "
                             "Paul SM et al. Nat Rev Drug Discov 2010;9:203–214, рис. 2"),
        ("", ""),
        ("Области: LOA с I фазы и срок до регистрации", "Онкология — строки выше (лист «Стадии»). Остальные области — "
                                                        "лист «Области» файла допущений:"),
        *[(ar.name, f"LOA с I фазы {ar.loa1:.1%}; переходы I→II {ar.p12:.1%}, II→III {ar.p23:.1%}, III→заявка "
                    f"{ar.p3n:.1%}, заявка→одобрение {ar.pna:.1%}; {ar.y1 + ar.y2 + ar.y3 + ar.yn:.1f} г. с I фазы. {ar.source}")
          for ar in res.assumptions.areas.values() if ar.name != "Онкология"],
        ("Источник областей", "BIO/Informa/QLS. Clinical Development Success Rates 2011–2020 (2021), рис. 2, 5b, 10b и 17b. "
                              "Область определяется по показанию (правила на русском и английском, molradar/areas.py); "
                              "нераспознанное показание — «все показания»."),
        ("", ""),
        ("Распознанные листы", ""),
    ]
    for f, s, what, n in res.book.sheet_log:
        info.append((f"{f} / {s}", f"{what} (строк: {n})"))
    for a, b in info:
        ws.append([a, b])
    ws.column_dimensions["A"].width = 45
    ws.column_dimensions["B"].width = 120
    for row in ws.iter_rows():
        for c in row:
            c.alignment = WRAP
        row[0].font = BOLD
    wb.save(path)
