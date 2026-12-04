"""Терапевтические области: к какой области относится молекула и какова историческая вероятность
дойти до регистрации со стадии (LOA) в этой области.

Радар оценивает все направления: компании важна прибыль, а не область. Но вероятность регистрации
сильно зависит от области — с I фазы от 3,6% (урология) до 23,9% (гематология) — поэтому одна общая
(раньше онкологическая) ставка занижала одни молекулы и завышала другие.

Источник ставок — тот же отчёт, что и для онкологии:
  BIO / Informa Pharma Intelligence / QLS Advisors, «Clinical Development Success Rates 2011–2020» (2021):
  рис. 2 (переходы между фазами по областям), рис. 5b (LOA с I фазы), рис. 17b (средние сроки фаз),
  рис. 10b (вакцины как вид препарата; сроков для вакцин в отчёте нет — берутся «все показания»).
  Доклиника: Paul et al., Nat Rev Drug Discov 2010;9:203–214 — доклиника→I фаза 69%, 1,0 г. (как для онкологии).

Классификация — по словам в показании, на русском и английском. Правила приблизительные: границы
областей в отчёте BIO описаны не полностью (например, куда отнесены ВЗК или дислипидемия). Нераспознанное
показание получает ставки «все показания», а не угадывается. Ставки можно заменить на листе «Области»
файла допущений.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Optional

from .model import StageSpec

ONCOLOGY = "Онкология"
ALL = "Все показания"
VACCINES = "Вакцины"

BIO_SRC = "BIO/Informa/QLS, Clinical Development Success Rates 2011–2020 (2021)"
BIO_URL = "https://www.bio.org/clinical-development-success-rates-and-contributing-factors-2011-2020"


@dataclass
class AreaRates:
    """Переходы между фазами (доли) и средние сроки фаз (лет) для одной области."""
    name: str
    p12: float          # I → II
    p23: float          # II → III
    p3n: float          # III → подача заявки (NDA/BLA)
    pna: float          # заявка → одобрение
    y1: float           # сроки фаз, лет: I, II, III, рассмотрение заявки
    y2: float
    y3: float
    yn: float
    english: str = ""
    source: str = ""

    @property
    def loa1(self) -> float:
        return self.p12 * self.p23 * self.p3n * self.pna


def _r(name, english, p, y, source=""):
    return AreaRates(name, *[x / 100 for x in p], *y, english=english,
                     source=source or f"{BIO_SRC}, рис. 2 и 17b: {english}")


# Порядок строк = порядок в отчёте (по убыванию LOA с I фазы), «Все показания» — среднее по отчёту.
DEFAULT_AREAS = [
    _r("Гематология (незлокачественная)", "Hematology", (69.6, 48.1, 76.8, 93.1), (2.2, 3.4, 3.6, 1.5)),
    _r("Метаболические", "Metabolic", (61.8, 45.0, 63.6, 87.5), (2.0, 3.2, 3.1, 1.2)),
    _r("Инфекции", "Infectious disease", (57.8, 38.4, 64.0, 92.9), (2.0, 3.5, 3.1, 1.2)),
    _r("Прочие (кожа, почки, акушерство и др.)", "Others", (63.6, 38.6, 60.0, 88.4), (1.9, 3.5, 3.2, 1.8)),
    _r("Офтальмология", "Ophthalmology", (71.6, 35.5, 51.2, 91.1), (2.1, 2.9, 3.4, 1.3)),
    _r("Аутоиммунные", "Autoimmune", (55.2, 31.4, 65.3, 94.1), (2.1, 3.6, 3.2, 1.1)),
    _r("Аллергия", "Allergy", (56.4, 28.3, 64.7, 100.0), (1.5, 3.8, 2.9, 1.1)),
    _r("Гастроэнтерология", "Gastroenterology", (46.7, 34.2, 57.1, 90.9), (1.6, 3.9, 3.9, 1.4)),
    _r(ALL, "All indications", (52.0, 28.9, 57.8, 90.6), (2.3, 3.6, 3.3, 1.3)),
    _r("Респираторные", "Respiratory", (55.9, 21.9, 64.5, 95.6), (2.1, 3.5, 3.3, 1.5)),
    _r("Психиатрия", "Psychiatry", (52.7, 26.8, 56.3, 91.2), (2.3, 3.4, 2.8, 1.8)),
    _r("Эндокринология", "Endocrine", (43.3, 26.6, 66.2, 86.3), (1.8, 3.4, 3.7, 1.8)),
    _r("Неврология", "Neurology", (47.7, 26.8, 53.1, 86.7), (2.1, 3.7, 3.7, 1.6)),
    _r(ONCOLOGY, "Oncology", (48.8, 24.6, 47.7, 92.0), (2.7, 3.7, 3.1, 0.8),
       source=f"{BIO_SRC}, рис. 2 и 17b: Oncology (для онкологии радар берёт лист «Стадии»: там же поправка "
              f"на биомаркер)"),
    _r("Сердечно-сосудистые", "Cardiovascular", (50.0, 21.0, 55.2, 82.5), (2.4, 3.8, 4.2, 1.2)),
    _r("Урология", "Urology", (40.9, 15.0, 69.2, 84.6), (2.7, 5.0, 2.9, 1.6)),
    _r(VACCINES, "Vaccines (modality)", (52.7, 31.6, 58.1, 100.0), (2.3, 3.6, 3.3, 1.3),
       source=f"{BIO_SRC}, рис. 10b (вакцины как вид препарата); сроки фаз — «все показания», рис. 17b"),
]
AREA_NAMES = [a.name for a in DEFAULT_AREAS]

PRECLIN_TO_P1, PRECLIN_YEARS = 0.69, 1.0
PRECLIN_SRC = "Paul et al. 2010: доклиника→I фаза 69%, 1,0 г."

# ---------------------------------------------------------------- классификация
# Порядок важен: срабатывает первая область. Специфичное раньше общего: «диабетическая ретинопатия» —
# офтальмология, «диабетическая болезнь почек» — прочие (почки), «рак простаты» — онкология.
_RULES = [
    (VACCINES, r"vaccin|вакцин|immuni[sz]ation|иммунизац"),
    (ONCOLOGY, r"cancer|carcinom|tumou?r|lymphom|leuka?emi|myelom|sarcom|melanom|gliom|glioblastom|neoplas|"
               r"malignan|nsclc|\bgist\b|gastrointestinal stromal|\bгисо\b|гастроинтестинальн\w* стромальн|\bsclc\b|mesotheliom|blastoma|metasta|myelodysplas|myeloproliferat|waldenstr|"
               r"\b(cll|sll|aml|cml|dlbcl|mcl|apl)\b|\b(хлл|лмл|омл|хмл|двккл|мкл|мдс)\b|макроглобулинеми|вальденстр|"
               r"рак\b|рака\b|раком|опухол|карцином|лимфом|лейкоз|лейкеми|миелом|саркам|меланом|глиом|"
               r"глиобласт|новообразован|метастаз|нмрл|мезотелиом|миелодиспласт|миелопролифератив"),
    ("Офтальмология", r"macular|retin|glaucom|uveit|dry eye|ocular|ophthalm|myopi|keratit|conjunctiv|"
                      r"макул|ретин|сетчатк|глауком|увеит|сухого глаза|глазн|офтальм|миопи|кератит|конъюнктив"),
    ("Гематология (незлокачественная)",
     r"h(a)?emophili|an(a)?emi|sickle|thalass|thrombocytopeni|\bitp\b|paroxysmal nocturnal|\bpnh\b|"
     r"willebrand|neutropeni|h(a)?emoglobinuri|гемофил|анеми|серповидн|талассем|тромбоцитопен|"
     r"гемоглобинури|виллебранд|нейтропени"),
    ("Инфекции", r"infect|\bhiv\b|hepatitis [bcd]|\bhbv\b|\bhcv\b|influenza|covid|sars-cov|tubercul|malaria|"
                 r"pneumoni|sepsis|fungal|candidiasis|candida\b|candidemia|aspergill|bacteri|viral|virus|\brsv\b|cytomegalovir|\bcmv\b|"
                 r"herpes|zoster|инфекц|\bвич\b|гепатит [bcвсd]|грипп|ковид|коронавирус|туберкул|маляри|"
                 r"пневмони|сепсис|грибк|кандидоз|кандидем|аспергил|бактери|вирус|цитомегаловирус|герпес"),
    ("Респираторные", r"asthma|copd|chronic obstructive pulmonary|bronchiect|pulmonary fibrosis|\bipf\b|"
                      r"cystic fibrosis|interstitial lung|bronchit|chronic cough|астм|хобл|хроническ\w* "
                      r"обструктивн|бронхоэктаз|фиброз лёгк|фиброз легк|муковисцид|интерстициальн|бронхит"),
    ("Аллергия", r"allerg|rhinitis|anaphyla|urticari|hay fever|аллерг|ринит|анафилак|крапивниц|поллиноз"),
    ("Аутоиммунные", r"autoimmun|rheumatoid|lupus|\bsle\b|psoria|crohn|ulcerative colitis|inflammatory bowel|"
                     r"atopic dermatitis|ankylosing|spondyl|sj[oö]gren|vasculitis|hidradenitis|vitiligo|"
                     r"аутоиммун|ревматоидн|волчанк|псориа|крона|язвенн\w* колит|воспалительн\w* заболеван\w* "
                     r"кишечник|атопическ\w* дерматит|анкилозир|спондил|шегрен|васкулит|гидраденит|витилиго"),
    ("Гастроэнтерология", r"irritable bowel|\bibs\b|gastroesophageal|reflux|\bgerd\b|gastroparesis|constipation|"
                          r"cirrhosis|pancreatit|celiac|eosinophilic esophag|biliary|cholangit|hepatic encephal|"
                          r"синдром раздражённ|синдром раздраженн|рефлюкс|гэрб|гастропарез|запор|цирроз|"
                          r"панкреатит|целиаки|эозинофильн\w* эзофагит|билиарн|холангит|печёночн\w* энцефал|"
                          r"печеночн\w* энцефал"),
    ("Урология", r"overactive bladder|urinary incontinence|benign prostatic|\bbph\b|erectile|interstitial cystitis|"
                 r"nocturia|гиперактивн\w* мочев|недержани\w* мочи|доброкачественн\w* гиперплази|эректил|"
                 r"интерстициальн\w* цистит|ноктури"),
    ("Прочие (кожа, почки, акушерство и др.)",
     r"kidney|renal|nephr|dermat|acne|alopecia|wound|osteoarthrit|fractur|pregnan|preterm|preeclampsi|"
     r"contracept|endometriosis|uterine fibroid|periodont|dental|hearing|tinnitus|"
     r"почк|почеч|нефр|дерматоз|дерматит|акне|алопеци|ран\w* заживл|остеоартр|перелом|беремен|"
     r"преэклампс|контрацеп|эндометриоз|миом|пародонт|стоматолог|слух"),
    ("Психиатрия", r"schizophren|depress|bipolar|anxiety|\badhd\b|attention deficit|autis|\bptsd\b|"
                   r"post-?traumatic|insomnia|substance use|alcohol use|opioid use|addiction|"
                   r"шизофрен|депресс|биполярн|тревожн|сдвг|дефицит\w* внимания|аутизм|птср|бессонниц|зависимост"),
    ("Неврология", r"alzheimer|parkinson|epilep|seizure|migraine|multiple sclerosis|amyotrophic|\bals\b|"
                   r"huntington|neuropath|pain|spinal muscular|\bsma\b|duchenne|stroke|dementia|myasthenia|"
                   r"альцгеймер|паркинсон|эпилеп|мигрен|рассеянн\w* склероз|боковой амиотроф|хантингтон|"
                   r"нейропат|\bболь\b|\bболи\b|болев|спинальн\w* мышечн|дюшенн|инсульт|деменц|миастен"),
    ("Сердечно-сосудистые", r"heart|cardi|hypertensi|atrial fibrillation|coronary|myocard|angina|thrombo|"
                            r"embolism|atheroscler|hypercholesterol|dyslipid|hyperlipid|lipoprotein|"
                            r"сердечн|кардио|гипертензи|гипертони|фибрилляц|коронар|инфаркт|миокард|стенокард|"
                            r"тромбо|эмболи|атеросклер|гиперхолестерин|дислипид|гиперлипид|липопротеин"),
    ("Эндокринология", r"thyroid|growth hormone|acromegal|cushing|hypogonad|osteoporo|menopaus|adrenal|"
                       r"hypoparathyroid|polycystic ovary|\bpcos\b|щитовидн|гормон\w* роста|акромегал|кушинг|"
                       r"гипогонад|остеопороз|менопауз|надпочечник|гипопаратиреоз|поликистоз\w* яичник"),
    ("Метаболические", r"diabet|obes|overweight|steatohepat|\bnash\b|\bmash\b|nafld|masld|fatty liver|gout|"
                       r"hyperuric|lysosomal|fabry|gaucher|pompe|phenylketon|metabolic|диабет|ожирен|избыточн\w* "
                       r"масс|стеатогепат|стеатоз|жиров\w* болезн\w* печени|подагр|гиперурикем|лизосомн|фабри|"
                       r"гоше|помпе|фенилкетон|метаболич"),
]
_COMPILED = [(name, re.compile(rx, re.I)) for name, rx in _RULES]


def classify(*texts: str) -> tuple:
    """(область, по каким словам). Нет совпадений — (None, "")."""
    t = " ; ".join(x for x in texts if x)
    if not t.strip():
        return None, ""
    for name, rx in _COMPILED:
        m = rx.search(t)
        if m:
            return name, m.group(0)
    return None, ""


# ---------------------------------------------------------------- поправка на стадию
def stages_for(r: AreaRates, oncology_stages: dict) -> dict:
    """StageSpec по стадиям для области. «Зарегистрирован» и «Неизвестно» — как в листе «Стадии»."""
    loa3 = r.p3n * r.pna
    loa2 = r.p23 * loa3
    loa1 = r.p12 * loa2
    src = f"{r.source}; область «{r.name}»"
    y = {"n": r.yn, "3": r.y3 + r.yn, "2": r.y2 + r.y3 + r.yn, "1": r.y1 + r.y2 + r.y3 + r.yn}
    rows = {
        "Подана заявка": (4.0, r.pna, y["n"], "заявка→одобрение"),
        "III фаза (успешно)": (3.5, r.pna, y["n"], "как «Подана заявка»: после успешной III фазы заявку подают"),
        "III фаза": (3.0, loa3, y["3"], "III фаза + заявка"),
        "II фаза": (2.0, loa2, y["2"], "II + III фазы + заявка"),
        "I/II фаза": (1.5, loa1, y["1"], "считается как I фаза (осторожная оценка)"),
        "I фаза": (1.0, loa1, y["1"], "I + II + III фазы + заявка"),
        "Доклиника": (0.0, PRECLIN_TO_P1 * loa1, y["1"] + PRECLIN_YEARS, PRECLIN_SRC + "; далее как I фаза"),
    }
    out = {}
    for name, (order, loa, years, how) in rows.items():
        out[name] = StageSpec(name, order, round(loa, 4), round(years, 1), None, f"{src}; {how}")
    for name in ("Зарегистрирован", "Неизвестно"):
        if name in oncology_stages:
            out[name] = copy.copy(oncology_stages[name])
    return out


def stage_for(assumptions, mol, biomarker: Optional[bool], pos_biomarker: bool) -> Optional[StageSpec]:
    """Поправка на стадию для молекулы с учётом её области.

    Онкология — лист «Стадии» (как раньше, с поправкой на отбор по биомаркеру, Wong et al. 2019).
    Другие области — лист «Области»; данных о поправке на биомаркер по ним в источнике нет.
    """
    from .parsing import STAGE_BY_NAME
    onc = assumptions.stages
    area = getattr(mol, "area", None) or ALL
    if area == ONCOLOGY:
        st = onc.get(mol.stage) or STAGE_BY_NAME.get(mol.stage)
        if st is None:
            return None
        if pos_biomarker and biomarker and st.pos_multiplier_biomarker is not None \
                and st.pos_multiplier_biomarker != st.pos_multiplier:
            st = copy.copy(st)
            st.pos_multiplier = st.pos_multiplier_biomarker
            st.source = (st.source + "; " if st.source else "") + "отбор пациентов по биомаркеру"
        return st
    rates = assumptions.areas.get(area) or assumptions.areas.get(ALL)
    st = stages_for(rates, onc).get(mol.stage) or onc.get(mol.stage) or STAGE_BY_NAME.get(mol.stage)
    return st
