"""Единая карточка кандидата для главной вкладки и Excel.

Только результаты существующего расчёта и исходные клинические сведения.
Показатели выручки относятся к выбранному пути, а не к цене оригинала,
прибыль не подменяется rNPV, неизвестная потребность в АФС не равна нулю.
"""
from __future__ import annotations

from math import isfinite, prod


def field(label, value=None, unit="", note=""):
    if value == "":
        value = None
    if isinstance(value, float):
        value = round(value, 6) if isfinite(value) else None
    return {"label": label, "value": value, "unit": unit, "note": note}


def primary_result(res):
    """Сохраняем действующий критерий выбора; при отсутствии финалистов показываем
    первого посчитанного кандидата исключительно как предварительный ориентир."""
    if res.finalists:
        return res.finalists[0]
    return next((r for r in res.results if r.econ is not None), None)


def primary_snapshot(data):
    ms = data.get("molecules", [])
    # Для выпуска поиска используем его существующий, не экономический, приоритет.
    top = (data.get("scan") or {}).get("release", {}).get("top", [])
    if top:
        found = next((m for m in ms if m.get("key") == top[0]), None)
        if found is not None:
            return found
    key = data.get("primary_candidate_key")
    if key is not None:
        found = next((m for m in ms if m.get("key") == key), None)
        if found is not None:
            return found
    fin = [m for m in ms if m.get("finalist") and m.get("econ")]
    if fin:
        return max(fin, key=lambda m: next((p.get("mean") or 0 for p in m["econ"].get("paths", []) if p.get("chosen")), 0))
    return next((m for m in ms if m.get("econ")), None)


def _trial_text(m, clinical):
    lines = []
    if m.text("key_trials"):
        lines.append(m.text("key_trials"))
    row = (clinical.details or {}).get("best_row") or {}
    if row:
        parts = [str(row.get("trial_id") or "")]
        if row.get("n") is not None:
            parts.append(f"участников: {row['n']}")
        for k, label, unit in (("orr", "Объективный ответ (ORR)", "%"),
                               ("dor_months", "Длительность ответа", "мес."),
                               ("pfs_months", "Выживаемость без прогрессирования", "мес."),
                               ("os_months", "Общая выживаемость", "мес.")):
            if row.get(k) is not None:
                parts.append(f"{label}: {row[k]} {unit}")
        if row.get("primary_endpoint"):
            parts.append(str(row["primary_endpoint"]))
        if row.get("primary_effect"):
            parts.append(str(row["primary_effect"]))
        lines.append("; ".join(p for p in parts if p))
    for t in m.trials:
        parts = [t.get("trial"), t.get("registry"), t.get("phase"), t.get("result")]
        text = " · ".join(str(p) for p in parts if p)
        if text and text not in lines:
            lines.append(text)
    return "\n".join(lines) or None


def candidate_summary(r):
    m, e, c = r.mol, r.econ, r.clinical
    f = field
    raw = m.raw
    details = c.details or {}
    evidence = details.get("best_row") or {}
    signal = {"сильный": "Сильный клинический сигнал", "умеренный": "Умеренный клинический сигнал",
              "слабый": "Слабый клинический сигнал", "не оценивается": "Недостаточно данных для оценки"}.get(c.signal, c.signal)
    safety = raw.get("safety")
    if not safety and evidence.get("g3_ae_rate") is not None:
        safety = f"Нежелательные явления ≥3 степени: {evidence['g3_ae_rate']}%"
    risk = [x for x in [raw.get("risks"), raw.get("special_groups"), *r.screen.warnings,
                         *[str(x) for x in details.get("warnings", [])],
                         *[str(x) for x in details.get("data_gaps", [])],
                         *[w for _, w, _ in r.missing]] if x]
    if r.placeholders:
        risk.append(f"Условные значения в расчёте ({len(r.placeholders)}): требуется подтверждение исходных допущений.")
    # Источники и выводы клинического фильтра не заменяют фактические показатели.
    risk = list(dict.fromkeys(risk))
    identity = [f("Название препарата / исходное наименование", raw.get("trade_name") or m.name),
                f("МНН (по исходным данным)", raw.get("inn")), f("Компания-разработчик / правообладатель", raw.get("originator")),
                f("Страна разработки", raw.get("developer_country")), f("Терапевтическое направление", m.area),
                f("Показания к применению", raw.get("indication") or details.get("indication")),
                f("Стадия разработки", m.stage), f("Форма выпуска", raw.get("form")),
                f("Тип препарата", m.modality), f("Статус в мире", raw.get("world_status")),
                f("Патентная защита за рубежом до", m.foreign_patent_until, "г.")]
    clinical = [f("Клиническая оценка", signal), f("Механизм действия", raw.get("mechanism")),
                f("Эффективность", raw.get("efficacy") or evidence.get("primary_effect")),
                f("Объективный ответ (ORR), структурированные данные", evidence.get("orr"), "%"),
                f("Безопасность", safety), f("Ключевые исследования", _trial_text(m, c)),
                f("Существующая терапия / конкуренты", m.text("rf_therapy", "markets", "generics")),
                f("Сравнение с существующей терапией", raw.get("rf_compare")),
                f("Основные риски и недостающие данные", "\n".join(risk)),
                f("Источник клинической оценки", c.source)]
    production = [f("Лекарственная форма", raw.get("form")), f("Дозировки", raw.get("dosages")),
                  f("Режим приёма", raw.get("regimen")), f("Фасовка", raw.get("pack")),
                  f("Патенты и ограничения", m.text("patents", "rf_patent_cover", "patent_term")),
                  f("Соответствие производству компании", "\n".join(f"{w}: {st} — {why}" for w, st, why, _ in r.fit))]
    horizon = None
    rev_total = rev_peak = api_peak = api_total = patients = None
    pool = eligible = duration = monthly = course = concurrent = packs = market_share = access_share = None
    cost = investment = residual = prob = rnpv = delay = None
    projection = []
    path = None
    if e is not None:
        inp = r.econ_inputs
        params = inp.params
        base = e.base
        chosen = base["paths"][e.path]
        path = e.path
        horizon = inp.horizon_years
        ratio = chosen.get("price_ratio", 1.0)
        revenues = [v * ratio for v in base["rev_year"]]
        # В старом ядре при неизвестной дозе API = 0: на карточке это «Нет данных».
        apis = base["api_kg_year"] if inp.dose_mg_per_day is not None and inp.dose_mg_per_day > 0 else [None] * horizon
        projection = [{"year": i + 1, "revenue_mln": round(v, 6),
                       "api_kg": None if apis[i] is None else round(apis[i], 6)} for i, v in enumerate(revenues)]
        rev_total = sum(revenues)
        rev_peak = max(revenues) if revenues else None
        api_peak = max(apis) if apis and apis[0] is not None else None
        api_total = sum(apis) if apis and apis[0] is not None else None
        patients = base["treated_per_year"]
        concurrent = base["steady_patients"]
        # Пациенты нозологии и клинически подходящие — промежуточные шаги той же воронки.
        from .economics import MOLECULE_FUNNEL
        pk = [k for k in inp.funnel_keys if k not in MOLECULE_FUNNEL]
        if pk:
            pool = prod(params[k].base for k in pk)
        ek = [k for k in inp.funnel_keys if k not in ("access_share", "prescription_share")]
        if ek:
            eligible = prod(params[k].base for k in ek)
        duration = params["duration_months"].base
        monthly = params["price_per_month_rub"].base * ratio
        course = duration * monthly
        packs = r.capacity.get("packs_per_year") if r.capacity else None
        market_share = params["prescription_share"].base * 100
        access_share = params["access_share"].base * 100
        cost = rev_total * chosen["var"]
        investment = chosen["invest"]
        residual = rev_total - cost - investment
        delay = chosen["delay"]
        rnpv = e.chosen_stats["mean"]
        prob = e.chosen_stats["prob_positive"] * 100
    production += [f("Суточная доза", m.dose_mg_per_day, "мг/сут."),
                   f("Потребность в субстанции за прогнозный период", api_total, "кг"),
                   f("Пиковая годовая потребность в субстанции", api_peak, "кг/год"),
                   f("Объём выпуска на устойчивом уровне", packs, "уп./год", "Расчёт мощности при полном спросе; не объём фактических продаж.")]
    funnel = [f("Пул пациентов нозологии (после базовых фильтров популяции)", pool, "чел./год"),
              f("Клинически подходящие пациенты до доступа и назначений", eligible, "чел./год"),
              f("Доля пациентов с доступом к терапии", access_share, "%"),
              f("Доля назначений среди пациентов с доступом", market_share, "%"),
              f("Целевые новые пациенты при полном спросе", patients, "чел./год"),
              f("Пациенты одновременно на терапии (устойчивый уровень)", concurrent, "чел."),
              f("Длительность курса терапии", duration, "мес.")]
    econ = [f("Выбранный путь вывода на рынок", path), f("До запуска", delay, "лет"),
            f("Горизонт после запуска", horizon, "лет"), f("Цена месяца терапии по выбранному пути", monthly, "руб."),
            f("Стоимость полного курса", course, "руб."), f("Пиковая выручка (базовый сценарий)", rev_peak, "млн руб./год"),
            f("Итоговая выручка (базовый сценарий)", rev_total, "млн руб."),
            f("Учтённые переменные расходы за период", cost, "млн руб."),
            f("Разовые инвестиции", investment, "млн руб."),
            f("Остаток выручки после учтённых расходов и инвестиций", residual, "млн руб.",
              "Без дисконтирования, риска и налогов; не чистая прибыль."),
            f("Ожидаемая приведённая стоимость проекта с учётом риска (rNPV)", rnpv, "млн руб."),
            f("Расчётная вероятность окупаемости", prob, "%"),
            f("Чистая прибыль / рентабельность", None, "", "Нет полного бухгалтерского расчёта.")]
    source_text = "\n".join(dict.fromkeys(str(x) for x in [*m.sources, raw.get("source", ""), *[x[3] for x in r.fit if x[3]]] if x))
    source_text = source_text.strip()
    recommendation = r.recommendation
    if r.missing and not e and r.screen.decision == "В расчёт":
        recommendation = "Посчитать после уточнения: " + "; ".join(w for _, w, _ in r.missing)
    return {"name": m.name, "key": m.key, "finalist": bool(r.finalist),
            "recommendation": recommendation, "selection_reason": r.screen.reason,
            "horizon": horizon, "placeholder_count": len(r.placeholders),
            "has_economics": e is not None,
            "kpis": [f("Прогнозная выручка за весь период", rev_total, "млн руб.",
                       f"{horizon} лет после запуска, базовый сценарий" if horizon is not None else "Экономика не рассчитана"),
                     f("Целевые пациенты", patients, "чел./год", "Новые пациенты при полном спросе"),
                     f("Пиковая потребность в субстанции", api_peak, "кг/год", "Базовый сценарий")],
            "sections": [{"title": "Сведения о препарате", "fields": identity},
                         {"title": "Клиническая перспективность", "fields": clinical},
                         {"title": "Особенности производства", "fields": production},
                         {"title": "Воронка пациентов", "fields": funnel},
                         {"title": "Экономический потенциал", "fields": econ},
                         {"title": "Источники", "fields": [f("Исходные таблицы и источники", source_text)]}],
            "projection": projection}


def legacy_summary(m):
    """Старые JSON не содержат исходных полей. Не восстанавливаем их догадками.
    Для полноценной карточки требуется пересчёт старого отчёта."""
    e = m.get("econ") or {}
    p = next((x for x in e.get("paths", []) if x.get("chosen")), {})
    rev = e.get("revenue")
    ratio = p.get("price_ratio")
    total = sum(rev) * ratio if rev and ratio is not None and all(v is not None for v in rev) else None
    # Нули API в старых результатах могут означать отсутствие дозы.
    api = e.get("api_kg") or []
    peak = max(api) if api and all(isinstance(v, (int, float)) for v in api) and any(v > 0 for v in api) else None
    return {"name": m.get("name"), "key": m.get("key"), "finalist": bool(m.get("finalist")),
            "recommendation": m.get("recommendation"), "selection_reason": m.get("reason"),
            "placeholder_count": len(m.get("placeholders") or []), "horizon": len(rev) if rev else None,
            "has_economics": bool(e), "legacy": True,
            "kpis": [field("Прогнозная выручка за весь период", total, "млн руб."),
                     field("Целевые пациенты", e.get("treated_per_year"), "чел./год"),
                     field("Пиковая потребность в субстанции", peak, "кг/год")],
            "sections": [{"title": "Сведения о препарате", "fields": [field("Исходное название", m.get("name")),
                          field("МНН"), field("Компания-разработчик"), field("Страна разработки"),
                          field("Форма выпуска"), field("Стадия разработки", m.get("stage")),
                          field("Терапевтическое направление", (m.get("row") or {}).get("Область"))]},
                         {"title": "Клиническая перспективность", "fields": [field("Клинический сигнал", (m.get("clinical") or {}).get("signal")),
                          field("Предупреждения", "\n".join(m.get("warnings") or []))]},
                         {"title": "Экономический потенциал", "fields": [field("Путь вывода на рынок", e.get("path")),
                          field("Ожидаемая приведённая стоимость проекта с учётом риска (rNPV)", p.get("mean"), "млн руб.")]},
                         {"title": "Источники", "fields": [field("Исходные таблицы", "\n".join(m.get("sources") or []))]}],
            "projection": []}


def write_card_sheet(wb, card, title="Карточка препарата", index=0, primary=True):
    """Оформление по структуре предоставленного образца, без копирования его чисел."""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    if title in wb.sheetnames:
        del wb[title]
    ws = wb.create_sheet(title, index)
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = "C5"
    ws.column_dimensions["A"].width = 45
    ws.column_dimensions["B"].width = 15
    ws.column_dimensions["C"].width = 23
    ws.column_dimensions["D"].width = 17
    ws.column_dimensions["E"].width = 23
    ws.column_dimensions["F"].width = 20
    navy, blue, pale = "174A78", "DCEAF5", "F1F6FA"
    def band(text, dark=False):
        row = ws.max_row + 1 if ws["A1"].value is not None else 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        cell = ws.cell(row, 1, text)
        cell.data_type = "s"
        cell.fill = PatternFill("solid", fgColor=navy if dark else blue)
        cell.font = Font(name="Calibri", size=15 if dark else 12, bold=True, color="FFFFFF" if dark else navy)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[row].height = 30
    def line(d):
        row = ws.max_row + 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)
        ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=6)
        a = ws.cell(row, 1, d["label"])
        a.font = Font(name="Calibri", bold=True, color=navy, size=11)
        a.fill = PatternFill("solid", fgColor=pale)
        v = d.get("value")
        unit = d.get("unit", "")
        note = d.get("note", "")
        if v is None:
            v = "Нет данных"
        # Числа остаются числами. Единицы вынесены в заголовок строки.
        if unit:
            a.value = f"{a.value}, {unit}"
        if note:
            a.value += f"\n{note}"
        b = ws.cell(row, 3, v)
        if isinstance(v, str):
            b.data_type = "s"
        else:
            b.number_format = '#,##0.######'
        for cell in (a, b):
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        n = max(sum(max(1, (len(t) + 52) // 53) for t in str(a.value).splitlines()),
                sum(max(1, (len(t) + 78) // 79) for t in str(v).splitlines()))
        ws.row_dimensions[row].height = min(390, max(32, 16 * n + 8))
    band("КАРТОЧКА ПРЕПАРАТА", True)
    if not card:
        band("Лучший кандидат не определён")
        line(field("Итог", "Ни одна молекула не дошла до экономической оценки. Подробности — листы «Рейтинг» и «Отбор»."))
        return ws
    band(card.get("name") or "Нет данных")
    status = ("Лучший кандидат — прошёл клинический и экономический отбор" if card.get("finalist")
              else "Первый посчитанный кандидат, не прошёл все критерии" if card.get("has_economics")
              else "Кандидат для просмотра, экономика не рассчитана") if primary else "Выбранный для просмотра кандидат"
    if primary and card.get("selection_kind") == "scan":
        status = ("Приоритетный кандидат выпуска — прошёл клинический и экономический отбор" if card.get("finalist")
                  else "Приоритетный кандидат выпуска для изучения — не подтверждённая рекомендация к разработке")
    line(field("Статус", status))
    if card.get("legacy"):
        line(field("Важно", "Сохранённый отчёт старой версии. Для новой полной карточки выполните анализ заново."))
    band("Главные показатели", True)
    for item in card.get("kpis", []):
        line(item)
    for sec in card.get("sections", []):
        band(sec["title"], True)
        for item in sec["fields"]:
            line(item)
    if card.get("projection"):
        band("Прогноз по годам после запуска (базовый сценарий)", True)
        ws.append(["Год", "Выручка, млн руб.", "Субстанция, кг"])
        for c in ws[ws.max_row][:3]:
            c.font = Font(bold=True, color=navy)
            c.alignment = Alignment(wrap_text=True)
        ws.row_dimensions[ws.max_row].height = 32
        for y in card["projection"]:
            ws.append([y["year"], y["revenue_mln"], y["api_kg"] if y["api_kg"] is not None else "Нет данных"])
            for cell in ws[ws.max_row][1:3]:
                if isinstance(cell.value, (int, float)):
                    cell.number_format = '#,##0.######'
    band("Итоговое заключение", True)
    line(field("Рекомендация", card.get("recommendation")))
    line(field("Основание отбора", card.get("selection_reason")))
    line(field("Ограничение", "Прогноз основан на исходных допущениях и не является гарантией продаж или чистой прибыли."))
    ws.print_options.horizontalCentered = True
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    return ws
