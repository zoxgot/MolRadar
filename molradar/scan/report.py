"""Листы поиска в «радар.xlsx»: Выпуск, Досье, Источники поиска, Склейки."""
from __future__ import annotations

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

HEAD = PatternFill("solid", fgColor="DCE6F1")
GAP = PatternFill("solid", fgColor="FFD9B3")
BOLD = Font(bold=True)
WRAP = Alignment(wrap_text=True, vertical="top")


def _ws(wb, title, header, widths, index=None):
    ws = wb.create_sheet(title, index)
    ws.append(header)
    for c in ws[1]:
        c.font, c.fill, c.alignment = BOLD, HEAD, WRAP
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    return ws


def add_scan_sheets(path: str, scan: dict):
    wb = openpyxl.load_workbook(path)
    rel = scan["release"]
    ws = _ws(wb, "Выпуск", ["Раздел", "Молекула", "Событие", "Дата события", "Дата публикации", "Дата загрузки",
                            "Страна", "Подробности", "Источник", "Поле записи", "Подтверждение"],
             [22, 22, 30, 12, 12, 12, 16, 50, 50, 40, 14], 0)
    ws.append([f"Период {scan['from']} — {scan['to']}; срез {scan['snapshot']}; кандидатов {scan['candidates_total']}"
               + (f" (в радар переданы {scan['candidates_shown']})" if scan['candidates_shown'] < scan['candidates_total'] else "")])
    ws.append(["Главные кандидаты: " + ", ".join(p["name"] for p in scan["priority"] if p["key"] in rel["top"])])
    for ch in rel["changes"]:
        ws.append(["Изменение приоритета", ch["name"], ch["change"], None, None, None, None,
                   f"место {ch['from'] or '—'} → {ch['to'] or '—'}; " + "; ".join(ch["why"])])
    for sec, evs in rel["sections"].items():
        for e in evs:
            ws.append([sec, e["molecule"], e["label"], e["event_date"], e["publication_date"], (e["retrieved_at"] or "")[:10],
                       e["country"], e["detail"], e["url"], e["field"], e["confirmation"]])
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = WRAP

    ws = _ws(wb, "Приоритет", ["Место", "Молекула", "Стадия", "Историческая вероятность регистрации", "Источник вероятности",
                               "Профиль: «да»", "Клинический балл", "Стоп-сигналы", "Решение отбора", "Почему отобрана",
                               "Последнее событие"], [7, 22, 18, 14, 50, 10, 10, 50, 22, 30, 12], 1)
    for p in scan["priority"]:
        ws.append([p["rank"], p["name"], p["stage"], p["loa"], p["loa_source"], p["fit_yes"], p["clinical"],
                   "; ".join(p["negative"]) or None, p["decision"], p["why_selected"], p["last_event"]])

    ws = _ws(wb, "Досье", ["Молекула", "Раздел", "Что", "Значение", "Источник", "Поле записи", "Подтверждение",
                           "Дата", "Загружено", "Кто даёт (если пробел)"], [20, 22, 34, 60, 45, 35, 14, 12, 12, 24], 2)
    for d in scan["dossiers"]:
        ws.append([d["name"], "Рекомендация", d["action"], f"Основание: {d['reason']}. Главный риск: {d['risk']}. "
                   f"Пересмотреть: {d['revisit']}"])
        for c in ws[ws.max_row]:
            c.font = BOLD
        for sec in d["sections"]:
            for f in sec["facts"]:
                ws.append([d["name"], sec["title"], f["what"], f.get("value") or "нет данных", f.get("url"),
                           f.get("field"), f.get("confirmation"), f.get("date"), f.get("retrieved_at"), f.get("who")])
                if f.get("gap"):
                    ws.cell(ws.max_row, 4).fill = GAP
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = WRAP

    ck = scan.get("checklist") or {}
    if ck.get("total"):
        ws = _ws(wb, "Проверить вручную", ["Молекула / источник", "Что проверить", "Почему", "Ссылка", "Куда положить"],
                 [26, 32, 70, 60, 50], 3)
        for m in ck["molecules"]:
            for c in m["checks"]:
                ws.append([f"{m['rank']}. {m['name']}", c["what"], c["why"], c["url"], None])
                ws.cell(ws.max_row, 4).hyperlink = c["url"]
        for x in ck["sources"]:
            ws.append([x["title"], "Выгрузка за период", x["how"], x["url"], x["folder"]])
            ws.cell(ws.max_row, 4).hyperlink = x["url"]
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.alignment = WRAP

    ws = _ws(wb, "Источники поиска", ["Источник", "Состояние", "Записей / файлов", "Комментарий"], [40, 18, 14, 80])
    for code, st in scan["sources"].items():
        ws.append([st.get("title", code), st.get("status"), st.get("records"), st.get("message")])
    for f in scan["manual_files"]:
        ws.append([f"{f['source']} / {f['file']}", "распознано", f["rows"],
                   "колонки: " + ", ".join(f["recognized"]) + ("; не распознаны: " + ", ".join(f["unrecognized"]) if f["unrecognized"] else "")])
    for pr in scan["manual_problems"]:
        ws.append(["ручная выгрузка", "ошибка", None, pr])
    if scan["suggestions"]:
        ws = _ws(wb, "Склейки на подтверждение", ["Название 1", "Название 2", "Сходство"], [30, 30, 10])
        for s in scan["suggestions"]:
            ws.append([s["a"], s["b"], s["similarity"]])
    wb.save(path)
