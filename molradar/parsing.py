"""Разбор текстовых полей клинической таблицы в признаки, нужные для отбора и экономики.

Каждое правило простое и записывает, что оно решило, в mol.parse_notes, чтобы результат можно
было проверить глазами. Если текст не распознан, признак остаётся None («неизвестно»), а не
угадывается.
"""
from __future__ import annotations

import re
from typing import Optional

from .model import Molecule, StageSpec

NUM = r"(\d+(?:[.,]\d+)?)"


def num(s: str) -> float:
    return float(s.replace(",", "."))


# ---------------------------------------------------------------- стадии
# Вероятность дойти до регистрации со стадии (LOA) и срок до регистрации — исторические данные:
#  * BIO/Informa/QLS «Clinical Development Success Rates 2011–2020» (2021), онкология:
#    I→II 48,8%, II→III 24,6%, III→NDA/BLA 47,7%, NDA/BLA→одобрение 92,0%;
#    средние сроки фаз: I 2,7 г., II 3,7 г., III 3,1 г., NDA/BLA 0,8 г.
#  * Wong, Siah, Lo. Biostatistics 2019;20(2):273–286, табл. 3, онкология с отбором по биомаркеру
#    (2005–2015): I→II 43,5%, II→III 38,8%, III→одобрение 63,6%.
#  * Paul et al. Nat Rev Drug Discov 2010;9:203–214, рис. 2: доклиника→I фаза 69%, 1,0 г.
_P12, _P23, _P3N, _PNA = 0.488, 0.246, 0.477, 0.920
_B12, _B23, _B3A = 0.435, 0.388, 0.636
_PRE = 0.69
_LOA3, _B3 = _P3N * _PNA, _B3A
_LOA2, _B2 = _P23 * _LOA3, _B23 * _B3
_LOA1, _B1 = _P12 * _LOA2, _B12 * _B2
_SRC = "BIO/Informa/QLS 2021 (онкология, 2011–2020); с биомаркером — Wong et al. 2019, табл. 3"
DEFAULT_STAGES = [
    #  название, порядок, LOA, лет до регистрации, LOA при отборе по биомаркеру, источник
    StageSpec("Зарегистрирован",    5.0, 1.00, 0, 1.00, "зарегистрирован: риск разработки снят"),
    StageSpec("Подана заявка",      4.0, round(_PNA, 4), 0.8, round(_PNA, 4),
              "BIO 2021: NDA/BLA→одобрение 92,0%, срок рассмотрения 0,8 г. (онкология)"),
    StageSpec("III фаза (успешно)", 3.5, round(_PNA, 4), 0.8, round(_PNA, 4),
              "как «Подана заявка»: допущение, что после успешной III фазы заявку подают"),
    StageSpec("III фаза",           3.0, round(_LOA3, 4), 3.9, round(_B3, 4),
              _SRC + "; срок III + NDA = 3,1 + 0,8 г. от начала фазы"),
    StageSpec("II фаза",            2.0, round(_LOA2, 4), 7.6, round(_B2, 4),
              _SRC + "; срок II + III + NDA = 3,7 + 3,1 + 0,8 г."),
    StageSpec("I/II фаза",          1.5, round(_LOA1, 4), 10.3, round(_B1, 4),
              _SRC + "; считается как I фаза (осторожная оценка)"),
    StageSpec("I фаза",             1.0, round(_LOA1, 4), 10.3, round(_B1, 4),
              _SRC + "; срок I + II + III + NDA = 10,3 г."),
    StageSpec("Доклиника",          0.0, round(_PRE * _LOA1, 4), 11.3, round(_PRE * _B1, 4),
              "Paul et al. 2010: доклиника→I фаза 69%, 1,0 г.; далее как I фаза"),
    StageSpec("Неизвестно",        -1.0, 0.00, 0, 0.00, "стадия не распознана: экономика не считается"),
]
STAGE_BY_NAME = {s.name: s for s in DEFAULT_STAGES}

BIOLOGIC_RX = (r"антител|конъюгат|\bакл\b|\badc\b|\bpdc\b|мрнк|вакцин|белок|пептид|"
               r"клеточн|car-t|рекомбинант|биоаналог|лиофилизат")
SMALL_RX = r"малая молекула|ингибитор|деградатор|таблетк|капсул|перорал|блокатор"


def _modality(mol: Molecule):
    cls = mol.text("klass").lower()
    form = mol.text("form").lower()
    mech = mol.text("mechanism").lower()
    bio = re.search(BIOLOGIC_RX, cls)
    if bio:
        small = False
    elif re.search(SMALL_RX, cls):
        small = True
    elif re.search(r"инфузи|в/в|инъекц", form):
        small = False
    elif re.search(SMALL_RX, form):
        small = True
    elif re.search(r"антител|конъюгат|мрнк|вакцин", mech):
        small = False
    else:
        small = None
    mol.small_molecule = small
    if small is True:
        oral = bool(re.search(r"перорал|таблетк|капсул", cls + " " + form))
        mol.modality = "малая молекула" + (", перорально" if oral else "")
    elif small is False:
        mol.modality = "биопрепарат" + (f" ({bio.group(0)})" if bio else "")
    else:
        mol.modality = "не распознано"
        mol.parse_notes.append("тип препарата не распознан по колонкам «Класс»/«Форма выпуска»")


def _oncology(mol: Molecule):
    """Терапевтическая область (areas.py) и признак онкологии.

    Область ищется сначала в показании, потом в остальных текстах. Нераспознанная область остаётся
    пустой: экономика берёт ставки «все показания». Признак онкологии нужен только режиму
    «therapeutic_scope = онкология»: нераспознанная молекула без пометки «вне онкологии» считается
    онкологической, как в прежних таблицах клинотдела.
    """
    from .areas import AREA_NAMES, ONCOLOGY, classify
    t = mol.text("klass", "recommendation", "comment", "indication").lower()
    marked_other = bool(re.search(r"не онкология|вне темы|вне онкологии", t))
    given = mol.text("area").strip()
    exact = next((n for n in AREA_NAMES if given and n.lower().startswith(given.lower()[:6])), None)
    if exact:   # область указана в таблице (колонка «Терапевтическая область»)
        area, basis = exact, f"колонка «Терапевтическая область»: {given}"
    else:
        area, basis = classify(mol.text("indication"), mol.raw.get("population_hint", ""))
    if area is None:
        area, basis = classify(mol.text("klass", "comment", "efficacy"))
    if area == ONCOLOGY and marked_other:
        area, basis = classify(re.sub(r"(?i).*вне онкологии:?", "", mol.text("klass")))
    mol.area, mol.area_basis = area or "", basis
    mol.oncology = area == ONCOLOGY or (area is None and not marked_other)
    if area is None:
        mol.parse_notes.append("терапевтическая область не распознана по показанию: вероятность регистрации "
                               "по стадии — «все показания» (BIO 2021)")


# Явное одобрение и исторический формат таблиц «NMPA, март 2025».
# Номер/год рассмотрения NDA или BLA сам по себе не доказывает регистрацию.
_REG_SEG = re.compile(r"\bодобрен\w*|ускоренная регистрация|\bрегистраци[яию]\s*(?:\d|$)|прошёл оценку|"
                      r"\bapproved\b|\bapproval granted\b|"
                      r"\b(?:fda|nmpa|ema|pmda|мз рф)\s*,\s*(?:регистраци[яию]\b|(?:[а-яё]+\s+)?\d{4}\b|\d{1,2}\.\d{1,2}\.\d{4}\b)", re.I)
_NOT_REG = re.compile(r"не\s+(?:зарегистр|одобрен)|нет данных|нет одобренных|отказ|\bind\b|"
                      r"\b(?:not|never)\s+(?:yet\s+)?(?:approved|registered)\b|"
                      r"\b(?:pending|planned|expected|anticipated)\s+(?:fda\s+)?approval\b|"
                      r"\bapproval\s+(?:is\s+)?(?:pending|planned|expected|anticipated)\b|"
                      r"(?:ожида|планир|предсто)\w*[^;.!?]{0,40}(?:одобрен|регистраци)|"
                      r"(?:одобрен|регистраци)\w*[^;.!?]{0,30}(?:ожида|планир)\w*", re.I)
_APPLICATION = r"(?:\b(?:nda|bla)\b|\bnew\s+drug\s+application\b|\bbiologics?\s+license\s+application\b)"
_AUX = r"(?:\s+(?:has|had|have|was|were|been|is|already|successfully|formally|officially|now|the|a|an|its)){0,6}"
_FILED = re.compile(
    _APPLICATION + _AUX + r"\s+(?:submitted|filed|accepted\s+for\s+review)\b|" +
    _APPLICATION + r"\s+filing" + _AUX + r"\s+completed\b|" +
    r"\b(?:submitted|filed|accepted\s+for\s+review)" + _AUX + r"\s+" + _APPLICATION + r"|"
    r"\bзаявк[аиу]\b(?:\s+на\s+[^;.!?\n]{1,60}?)?\s+(?:была\s+)?(?:принята|подана)\b|"
    r"\b(?:подана|принята)\s+заявка\b", re.I)
_FILED_NEG_BEFORE = re.compile(r"\b(?:not|never|no|if|whether|planned|expected|anticipated|scheduled|proposed|potential)\b|"
                               r"\b(?:не|нет|если|будет|планируется|ожидается|предполагается|планируемая)\b", re.I)


def application_filed(text: str) -> bool:
    """Факт подачи, а не простое упоминание аббревиатуры или запланированная подача."""
    for clause in re.split(r"[;\n!?]|(?<!\d)\.\s+", text or ""):
        for match in _FILED.finditer(clause):
            prefix = clause[max(0, match.start() - 70):match.start()]
            # Не переносим отрицание из другой части сложного предложения.
            prefix = re.split(r",|\b(?:but|however|а|но)\b", prefix, flags=re.I)[-1]
            if _FILED_NEG_BEFORE.search(prefix):
                continue
            after = clause[match.end():]
            if re.match(r"\s*(?:is\s+)?(?:planned|expected|anticipated|scheduled|not\b|не\b|ожидается|планируется)", after, re.I):
                continue
            if re.search(r"\b(?:withdrawn|rescinded)\b|заявк[ауи]\s+отозван", clause, re.I):
                continue
            return True
    return False


def _registered_segment(text: str) -> bool:
    if _NOT_REG.search(text):
        return False
    if not _REG_SEG.search(text):
        return False
    # Подача заявки/дата рассмотрения не равна одобрению; явное одобрение имеет приоритет.
    if re.search(_APPLICATION + r"|\bзаявк\w*|\bрешени\w*\s+fda|\bpdufa\b", text, re.I):
        return bool(re.search(r"\bapproved\b|\bapproval granted\b|\bодобрен\w*|ускоренная регистрация", text, re.I))
    return True


def _phase_order(text: str) -> Optional[float]:
    t = text.lower()
    best = None

    def up(v):
        nonlocal best
        best = v if best is None else max(best, v)

    if re.search(r"ph\s*(iii|3)\b|(?<!/)\b(iii|3)\s*фаз|фаз[аыу]\s*(iii|3)\b|\bph\s*2\s*и\s*ph\s*3", t):
        up(3.0)
    if re.search(r"ph\s*(1/2|i/ii)|\b(i/ii|1/2)\s*фаз|фаз[аыу]\s*(i/ii|1/2)", t):
        up(1.5)
    # «Ph 2/3», «II/III фаза» — совмещённая II/III фаза считается как II (осторожно, как «фаза II/III»)
    # (?<!/) — «I/II фаза» не должна засчитываться как II фаза
    if re.search(r"ph\s*(ii|2)\b(?!\s*/)|ph\s*(ii|2)\s*/\s*(iii|3)\b|(?<!/)\b(ii|2)(/(iii|3))?\s*фаз|"
                 r"фаз[аыу]\s*(ii|2)\b", t):
        up(2.0)
    if re.search(r"ph\s*(i|1)\b(?![/a-z])|ph\s*i[ab]\b|\b(i|1)\s*фаз|фаз[аыу]\s*(i|1)\b(?!\s*/)|first-in-human|fih", t):
        up(1.0)
    if re.search(r"доклиник", t):
        up(0.0)
    return best


def _registration_and_stage(mol: Molecule):
    status = mol.text("world_status")
    t = status.lower()
    mol.regulator_refusal = bool(re.search(r"отказ", t))
    segments = [s.strip() for s in re.split(r";", t) if s.strip()]
    registered = any(_registered_segment(s) for s in segments)
    if registered:
        mol.registered_anywhere = True
        stage = "Зарегистрирован"
    else:
        all_text = " ; ".join([status, mol.text("indication", "efficacy", "markets", "comment")])
        for tr in mol.trials:
            all_text += f" ; фаза {tr.get('phase', '')}"
        tl = all_text.lower()
        if application_filed(all_text):
            stage = "Подана заявка"
        else:
            ph = _phase_order(all_text)
            if ph is None:
                stage = "Неизвестно"
            elif ph >= 3 and re.search(r"достигла|превосходств|положительн|улучшен", tl):
                stage = "III фаза (успешно)"
            else:
                stage = {3.0: "III фаза", 2.0: "II фаза", 1.5: "I/II фаза", 1.0: "I фаза",
                         0.0: "Доклиника"}[ph]
        if status or mol.raw.get("markets"):
            mol.registered_anywhere = False
        if mol.raw.get("is_new", "").lower().startswith("да") and stage == "Неизвестно":
            stage = "I фаза"
    mol.stage = stage
    mol.stage_order = STAGE_BY_NAME[stage].order


def _rf_registration(mol: Molecule):
    g = mol.text("grls").lower()
    if not g:
        mol.rf_registered = None
        mol.parse_notes.append("статус в ГРЛС в таблице отсутствует: проверить вручную")
    elif re.search(r"не найден|не зарегистр", g):
        mol.rf_registered = False
    elif re.search(r"зарегистрирован|\bру\b|лп-", g):
        mol.rf_registered = True
    else:
        mol.rf_registered = None


def _patents(mol: Molecule):
    pt = mol.text("patents", "patent_docs", "rf_patent_cover", "patent_term", "patent_check")
    tl = pt.lower()
    rf_part = ""
    m = re.search(r"рф/еапв:?(.*)", tl)
    if m:
        rf_part = m.group(1)
    elif mol.raw.get("rf_patent_cover"):
        rf_part = mol.raw["rf_patent_cover"].lower()
    if re.search(r"(ru|ea)\s?\d{6,}|действует в рф|патент рф найден", rf_part):
        mol.rf_patent_found = True
    elif re.search(r"не найден|не подтвержден", rf_part) and not re.search(
            r"частично|найдены зарубежные", mol.raw.get("patent_check", "").lower()):
        mol.rf_patent_found = False
    else:
        mol.rf_patent_found = None
    years = [int(y) for y in re.findall(r"(?:до|→|~)\s*(?:\d{2}\.\d{2}\.)?(20\d{2})", pt)]
    mol.foreign_patent_until = max(years) if years else None
    if mol.rf_patent_found is False:
        mol.parse_notes.append("патенты РФ/ЕАПВ не найдены в открытых источниках: нужна проверка в ФИПС/ЕАПВ")


def parse_dose_mg_per_day(regimen: str, dosages: str = "") -> Optional[float]:
    """Суточная доза, мг: '120 мг 1 раз в день' -> 120; '100 мг 2 раза в день' -> 200.

    Берётся из режима приёма; из колонки «Дозировки» только явная «рабочая доза»
    (диапазоны эскалации и силы капсул дозой не считаются). мг/кг -> None (зависит от массы).
    """
    reg = (regimen or "").lower()
    dos = (dosages or "").lower()
    m = None
    if reg and "мг/кг" not in reg:
        m = re.search(NUM + r"\s*мг(?!/)", reg)
    if not m:
        m = re.search(r"рабочая доза\s*" + NUM + r"\s*мг", dos)
    if not m:
        return None
    dose = num(m.group(1))
    f = re.search(r"(\d|один|два|три)\s*раз[а]?\s*в\s*(день|сутки)|(\d)\s*р/сут|(однократно|дважды|трижды)\s*в\s*(день|сутки)"
                  r"|\b(bid|tid|qd)\b", reg)
    freq = 1
    if f:
        w = f.group(1) or f.group(3) or f.group(4) or f.group(6)
        freq = {"один": 1, "два": 2, "три": 3, "однократно": 1, "дважды": 2, "трижды": 3,
                "qd": 1, "bid": 2, "tid": 3}.get(w) or int(w)
    return dose * freq


def parse_duration_months(text: str):
    """Длительность терапии (мес.) по тексту клинической таблицы.

    Возвращает (low, base, high, пояснение) или None.
    Порядок: явная медиана -> интерполяция по долям «≥6 мес.» и «>1 года» -> ориентир по ВБП.
    """
    if not text:
        return None
    t = text.lower().replace("ё", "е")
    pfs = None
    m = re.search(r"медиана вбп\s*" + NUM, t)
    if m:
        pfs = num(m.group(1))
    if not re.match(r"\s*(медиана не опубликована|нет данных)", t):
        m = re.search(r"≈\s*" + NUM + r"\s*мес", t) or re.match(r"\s*" + NUM + r"\s*мес", t)
        if m:
            base = num(m.group(1))
            high = max(base * 1.5, pfs or 0)
            return round(base * 0.75, 1), base, round(high, 1), "медиана длительности лечения из таблицы"
    m6 = re.search(r"(\d+)\s*%[^.;]*?≥\s*6\s*мес", t)
    m12 = re.search(r"(\d+)\s*%[^.;]*?>\s*1\s*год", t)
    if m6:
        s6 = int(m6.group(1)) / 100
        s12 = int(m12.group(1)) / 100 if m12 else None
        if s6 < 0.5:
            base = 6 * (1 - 0.5) / (1 - s6) if s6 < 1 else 6
        elif s12 is not None and s12 < 0.5:
            base = 6 + (s6 - 0.5) / (s6 - s12) * 6
        else:
            base = 12.0
        base = round(base, 1)
        high = round(max(base * 1.5, pfs or 0), 1)
        return (round(base * 0.75, 1), base, high,
                f"интерполяция по долям лечившихся ≥6 мес. ({s6:.0%})" + (f" и >1 года ({s12:.0%})" if s12 is not None else ""))
    if pfs:
        return round(pfs * 0.6, 1), round(pfs * 0.8, 1), pfs, f"ориентир: 0,8 × медиана ВБП {pfs} мес. (допущение)"
    return None


def _dose_and_pack(mol: Molecule):
    mol.dose_mg_per_day = parse_dose_mg_per_day(mol.raw.get("regimen", ""), mol.raw.get("dosages", ""))
    d = mol.raw.get("dosages", "").lower()
    strengths = [num(x) for x in re.findall(NUM + r"\s*мг(?!/)", d)] if not re.search(r"эскалац|не опубликован", d) else []
    dose = mol.dose_mg_per_day
    unit = None
    if strengths and dose:
        fits = [x for x in strengths if x <= dose and abs(dose / x - round(dose / x)) < 1e-9]
        unit = max(fits) if fits else None
    mol.unit_mg = unit
    packs = [int(x) for x in re.findall(r"(\d+)\s*(?:таблет|капсул)", mol.raw.get("pack", "").lower())]
    mol.pack_units = max(packs) if packs else None


def _population(mol: Molecule):
    hint = mol.raw.get("population_hint", "").lower()
    ind = mol.text("indication").lower().split(".")[0]
    other = re.search(r"солидн|эндометри|желуд|меланом|яичник|молочн|простат|пищевод", ind)
    if "нмрл" in hint or (re.search(r"нмрл|немелкоклеточн", ind) and not other):
        mol.population = "НМРЛ"
    else:
        mol.population = ""


def describe(mol: Molecule) -> Molecule:
    mol.parse_notes = []
    _modality(mol)
    _oncology(mol)
    _registration_and_stage(mol)
    _rf_registration(mol)
    _patents(mol)
    _dose_and_pack(mol)
    _population(mol)
    return mol
