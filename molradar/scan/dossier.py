"""Досье кандидата (разделы из требований заказчика): когорта, препарат и схема, клинические доказательства,
годовая потребность в РФ, продуктовая гипотеза. Каждая строка — факт со ссылкой, датой и уровнем
подтверждения, либо явный пробел. Рекомендация — по правилам ниже (детерминированно).

Правила рекомендации (первое сработавшее):
  1. стоп-сигнал → «Снизить приоритет»;
  1а. I–III фаза, прошедшая ветку раннего входа (early.py) → «Ранний вход: опцион или лицензия»;
  2. биопрепарат или клеточный продукт → «Наблюдать; при сильных данных — лицензия у разработчика»
     (биотехнологического производства у компании нет);
  3. посчитан rNPV → действие из экономики радара (путь с лучшим средним rNPV);
  4. зарегистрирован, подана заявка или успешная III фаза → «Изучать: заполнить допущения и посчитать»;
  5. иначе (I–II фаза) → «Наблюдать», в приоритете, если подходит площадкам компании.
"""
from __future__ import annotations

import re

from .bridge import design_ru
from .model import CONFIRMED

LINE_RX = re.compile(r"(previously treated|prior (systemic )?therap\w+|after progression|refractory|relapsed|"
                     r"first[- ]line|treatment[- ]na[iï]ve|untreated|second[- ]line|≥\s*\d+ prior)", re.I)


def _f(what, value, url="", field="", conf=CONFIRMED, date=None, retrieved=None):
    return {"what": what, "value": value, "url": url, "field": field, "confirmation": conf,
            "date": date, "retrieved_at": (retrieved or "")[:10] or None}


def _gap(what, who):
    return {"what": what, "value": None, "gap": True, "who": who}


def build(res, by_key: dict, p: dict, scan: dict) -> dict:
    r = next(x for x in res.results if x.mol.key == p["key"])
    c, info = by_key[p["key"]]
    trials = c.trials

    # 1. Когорта
    cohort = []
    for t in trials[:4]:
        cohort.append(_f(f"Показание ({t.trial_id})", "; ".join(t.conditions[:4]) or "не указано", t.url,
                         "conditionsModule.conditions", retrieved=t.retrieved_at))
        m = LINE_RX.search(t.eligibility or "")
        if m:
            i = max(m.start() - 60, 0)
            cohort.append(_f(f"Линия терапии / анамнез ({t.trial_id})", "…" + t.eligibility[i:m.end() + 80].replace("\n", " ") + "…",
                             t.url, "eligibilityModule.eligibilityCriteria", retrieved=t.retrieved_at))
    if info.get("biomarker"):
        bt = next((t for t in trials if t.trial_id == info.get("biomarker_trial")), trials[0] if trials else None)
        cohort.append(_f("Биомаркер (критерии включения)", info["biomarker"], bt.url if bt else "",
                         "eligibilityModule.eligibilityCriteria", retrieved=bt.retrieved_at if bt else None))
    else:
        cohort.append(_gap("Биомаркер в критериях включения не найден", "клиническая команда"))
    cohort.append(_gap("Численность когорты в РФ (регистры по заболеванию, клинрекомендации, Росстат)", "клиническая команда / эпидемиология"))

    # 2. Препарат и схема
    drug = [_f("Тип препарата", r.mol.modality or "не распознан", "", "по типу вмешательства в реестре и МНН"),
            _f("Названия и коды", ", ".join(c.names[:12]), trials[0].url if trials else "", "interventions.name / otherNames")]
    if r.mol.raw.get("form"):
        drug.append(_f("Форма / путь введения", r.mol.raw["form"], trials[0].url if trials else ""))
    else:
        drug.append(_gap("Лекарственная форма не указана", "клиническая команда"))
    sponsors = sorted({t.sponsor for t in trials if t.sponsor} | {a.sponsor for a in c.approvals if a.sponsor})
    if sponsors:
        drug.append(_f("Разработчик (спонсор)", ", ".join(sponsors[:4]), trials[0].url if trials else ""))
    for t in trials[:3]:
        comp = re.split(r"\b(?:versus|vs\.?|compared (?:with|to))\b", t.title, flags=re.I)
        if len(comp) > 1:
            drug.append(_f(f"С чем сравнивают ({t.trial_id})", comp[1].strip()[:150], t.url, "briefTitle"))
    for a in c.approvals:
        ap = [s for s in a.submissions if s.get("status") == "AP" and s.get("date")]
        if ap:
            drug.append(_f(f"Регистрация ({a.source.upper()})", f"{a.application}: одобрен {min(s['date'] for s in ap)}",
                           a.url, "submissions.submission_status=AP", retrieved=a.retrieved_at))

    # 3. Клинические доказательства
    ev = []
    for t in trials[:6]:
        design = design_ru(t) or "дизайн не указан"
        ev.append(_f(f"{t.trial_id}: фаза {t.phase or '?'}, {design}, N={t.enrollment or '?'}, статус {t.status or '?'}",
                     "; ".join(t.primary_outcomes[:2])[:250] or "первичная точка не указана", t.url,
                     "designModule + outcomesModule.primaryOutcomes", retrieved=t.retrieved_at))
        for row in t.evidence:
            vals = ", ".join(f"{k}={row[k]}" for k in ("orr", "dor_months", "pfs_months", "pfs_hr", "pfs_hr_ci_lower",
                                                         "pfs_hr_ci_upper", "pfs_gain_months", "os_hr", "os_gain_months")
                             if row.get(k) is not None)
            ev.append(_f(f"Результаты в реестре ({t.trial_id})", vals, t.url, row.get("source_field", ""),
                         date=row.get("publication_date"), retrieved=t.retrieved_at))
    if not any(t.evidence for t in trials):
        ev.append(_gap("Результатов в реестре нет: эффект и безопасность не оценены", "клиническая команда (публикации)"))
    cl = r.clinical
    if cl.total is not None:
        ev.append(_f("Клинический балл", f"{cl.total:.2f} ({cl.signal}); {cl.source}", "", "см. вкладку «Клиника»",
                     conf=CONFIRMED if cl.details else "автооценка"))
    ends = {o for t in trials for o in t.primary_outcomes[:1]}
    if len(trials) > 1:
        ev.append(_f("Сопоставимость", f"{len(trials)} исследований; первичные точки: " + " | ".join(list(ends)[:3])[:300]
                     + ". Популяции и точки разные — результаты не складываются", "", ""))

    # 4. Потребность в РФ
    need = []
    if r.econ:
        e = r.econ
        need += [_f("Пациентов в год (базовый)", f"{e.base['treated_per_year']:.1f}", "", "воронка радара, лист «Допущения»"),
                 _f("Пациентов на терапии (устойчиво)", f"{e.base['steady_patients']:.1f}", "", ""),
                 _f("Выручка по годам, млн руб.", ", ".join(f"{x:.1f}" for x in e.base["rev_year"]), "", ""),
                 _f("Ожидаемый rNPV, млн руб.", f"{e.chosen_stats['mean']:.1f} (P(rNPV>0) {e.chosen_stats['prob_positive']:.0%})",
                    "", f"путь «{e.path}», Monte Carlo")]
        if r.capacity:
            need.append(_f("Упаковок в год", f"{r.capacity['packs_per_year']:.0f}", "", "доза × длительность / фасовка"))
    else:
        why = "стадия ниже порога экономики" if r.mol.stage_order < 3.5 else \
            "не хватает: " + ", ".join(m[1] for m in r.missing[:6])
        need.append(_gap(f"Годовая потребность не считается: {why}", "эпидемиология / экономисты"))

    # 5. Продуктовая гипотеза
    hyp = []
    g = r.mol.raw.get("grls")
    hyp.append(_f("ГРЛС", g, "", "выгрузка ГРЛС") if g else _gap("ГРЛС не проверен: нет выгрузки", "регуляторика"))
    pt = r.mol.raw.get("patents")
    hyp.append(_f("Патенты РФ/ЕАПВ", pt, "", "выгрузка ФИПС/ЕАПВ") if pt else _gap("Патенты РФ/ЕАПВ не проверены", "юристы"))
    pr = info["rf"]["prices"]["hits"]
    if pr:
        hyp.append(_f("Цены в госзакупках", "; ".join(f"{x.get('price')} за {x.get('unit') or 'ед.'} ({x.get('date')})" for x in pr[:3]),
                      pr[0].get("url", ""), "выгрузка ЕИС"))
    for w, st, why, _u in r.fit:
        hyp.append(_f(f"Профиль компании: {w}", f"{st} — {why}", _u or "", ""))
    for n, why in r.closed_paths.items():
        hyp.append(_f(f"Путь «{n}» закрыт", why, "", ""))

    action, reason, risk, revisit = recommend(r, p, info)
    return {"key": p["key"], "name": p["name"], "rank": p["rank"], "stage": r.mol.stage,
            "sections": [{"title": "Когорта пациентов", "facts": cohort},
                         {"title": "Препарат и схема лечения", "facts": drug},
                         {"title": "Клинические доказательства", "facts": ev},
                         {"title": "Годовая потребность в РФ", "facts": need},
                         {"title": "Продуктовая гипотеза", "facts": hyp}],
            "action": action, "reason": reason, "risk": risk, "revisit": revisit,
            "period": f"{scan['from']} — {scan['to']}", "snapshot": scan["snapshot"]}


def recommend(r, p: dict, info: dict) -> tuple:
    loa = p.get("loa")
    loa_txt = (f"историческая вероятность регистрации со стадии «{r.mol.stage}» в области «{r.mol.area or 'все показания'}» — "
               f"{loa:.0%}") if loa is not None else ""
    if p["negative"]:
        return ("Снизить приоритет", "; ".join(p["negative"]), "решение может быть пересмотрено новыми данными",
                "новые данные, снимающие причину остановки или отказа")
    if r.screen.decision == "Ранний вход":
        from ..early import REVISIT
        return ("Ранний вход: обсудить с разработчиком опцион или лицензию на РФ/ЕАЭС" +
                ("; патент РФ/ЕАПВ найден — только лицензия у правообладателя" if r.mol.rf_patent_found else ""),
                f"{r.screen.reason}; " + (loa_txt or ""),
                (f"предельный аванс {r.max_upfront:.1f} млн руб. при текущих допущениях" if r.max_upfront is not None
                 else "аванс не оценён: не заполнены допущения по рынку РФ") +
                "; на исторической выборке 29% рекомендованных ранних молекул не дошли до регистрации",
                REVISIT.get(r.mol.stage, "новое событие в реестрах"))
    if info["kind"] in ("biologic", "cell"):
        return ("Наблюдать; при сильных данных — лицензия у разработчика",
                f"{r.mol.modality}: биотехнологического производства у компании нет",
                loa_txt or "нет клинических данных",
                "результаты II фазы с эффектом в реестре или регистрация FDA / NMPA / PMDA")
    if r.econ:
        return (r.recommendation, f"rNPV {r.econ.chosen_stats['mean']:.1f} млн руб., путь «{r.econ.path}»",
                "заглушки в расчёте: " + ", ".join(r.placeholders[:4]) if r.placeholders else "чувствительность: " +
                ", ".join(s["label"] for s in r.econ.sens[:2]),
                "изменение цены, доли назначений или года запуска (вкладка «Экономика»)")
    if r.mol.stage_order >= 3.5:
        return ("Изучать: заполнить допущения и посчитать экономику",
                f"стадия «{r.mol.stage}»; " + (loa_txt or ""),
                "не хватает: " + ", ".join(m[1] for m in r.missing[:4]) if r.missing else "нет данных по РФ",
                "после заполнения файла допущений")
    strong = p["fit_yes"] >= 3
    revisit = {"III фаза": "итоговые результаты III фазы, подача заявки или одобрение FDA / NMPA / PMDA",
               "II фаза": "результаты II фазы в реестре (ORR, медиана ВБП) или начало III фазы",
               "I/II фаза": "данные II части исследования или начало II фазы",
               "I фаза": "первые данные у людей и начало II фазы"}.get(r.mol.stage, "новое событие в реестрах")
    if r.mol.rf_patent_found:
        return ("Наблюдать; патент РФ/ЕАПВ найден — только лицензия у правообладателя",
                f"стадия «{r.mol.stage}»; профиль компании: «да» по {p['fit_yes']} критериям",
                loa_txt or "стадия не распознана",
                revisit + "; истечение патента РФ/ЕАПВ или переговоры с правообладателем")
    return ("Наблюдать" + (" в приоритете: подходит площадкам компании" if strong else ""),
            f"стадия «{r.mol.stage}»; профиль компании: «да» по {p['fit_yes']} критериям",
            loa_txt or "стадия не распознана", revisit)
