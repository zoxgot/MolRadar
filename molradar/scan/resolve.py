"""Сведение дублей: одна молекула под кодом разработки, МНН, торговым названием и на разных языках.

Правила детерминированные:
  * склеиваются записи с общим точным ключом (нормализованное имя или код, номер исследования);
  * словарь синонимов пополняется подтверждёнными человеком склейками (merges.json);
  * нечёткое сходство (difflib ≥ 0,88) только ПРЕДЛАГАЕТ склейку — она не применяется без подтверждения.
Повторы одного исследования в разных реестрах схлопываются по общим номерам (NCT ↔ jRCT ↔ ChiCTR).
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Optional

GENERIC_WORDS = re.compile(r"\b(placebo|tablets?|capsules?|injection|infusion|oral|solution|antibody|inhibitor|"
                           r"chemotherapy|standard|matching|dose|mg|vaccine|cells?|therapy|treatment|drug|"
                           r"combination|regimen|arm|group|cohort|part|level)\b", re.I)
CODE_RX = re.compile(r"^[a-z]{1,8}[- ]?\d{2,7}[a-z]?(-\d+)?$")
INN_STEMS = re.compile(r"(tinib|rafenib|ciclib|parib|lisib|degib|mab|cel|cept|tide|sib|stat|vir|zumab|ximab|"
                       r"tecan|vedotin|deruxtecan|govitecan|mertansine|platin|taxel|rubicin|mide|lukast|gliflozin|"
                       r"gliptin|glutide|sartan|pril|olol|azole|navir|previr|buvir|tegravir|parin|xaban|gatran|"
                       r"lutamide|terone|strant|tecan|odar|orafenib|asib|lisib|nib)$")


def norm(name: str) -> str:
    s = str(name or "").strip().lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.sub(r"[®™]", "", s)
    s = re.sub(r"\b\d+(\.\d+)?\s*(mg|mcg|µg|g|ml|mg/kg|mg/m2)\b.*$", "", s)
    s = re.sub(r"\s+", " ", s).strip(" .,;:-")
    return s


def key(name: str) -> str:
    """Точный ключ: без пробелов и дефисов (BGB-16673 = bgb16673 = BGB 16673)."""
    return re.sub(r"[\s\-_]", "", norm(name))


def usable(name: str) -> bool:
    n = norm(name)
    if len(n) < 3 or len(n.split()) > 3 or GENERIC_WORDS.search(n):
        return False
    if re.search(r"\band\b|\+|\bwith\b|\bvs\.?\b", n):
        return False
    return True


def is_code(name: str) -> bool:
    return bool(CODE_RX.match(norm(name)))


def looks_inn(name: str) -> bool:
    n = norm(name)
    return bool(re.fullmatch(r"[a-z]+( [a-z]+)?", n)) and bool(INN_STEMS.search(n.replace(" ", "")))


# ---------------------------------------------------------------- фонетический ключ для сверки с РФ
_RU = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
       "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
       "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "",
       "э": "e", "ю": "yu", "я": "ya"}


def phonetic(name: str) -> str:
    """Ключ, одинаковый для латинского МНН и его русской записи: zongertinib = зонгертиниб."""
    s = norm(name)
    s = "".join(_RU.get(ch, ch) for ch in s)
    s = re.sub(r"[^a-z]", "", s)
    for a, b in (("ph", "f"), ("th", "t"), ("ch", "k"), ("ck", "k"), ("qu", "kv"), ("x", "ks"), ("w", "v"),
                 ("y", "i"), ("j", "i"), ("q", "k"), ("h", "")):
        s = s.replace(a, b)
    s = re.sub(r"c(?=[eiy])", "c", s).replace("c", "k")      # ц и к сводятся к одному
    s = re.sub(r"(.)\1+", r"\1", s)
    s = s.replace("e", "i").replace("o", "a")                 # безударные гласные пишут по-разному
    return s


# ---------------------------------------------------------------- кластеры
class _UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


@dataclass
class Cluster:
    cid: str
    names: list = field(default_factory=list)       # все написания, как в источниках
    trials: list = field(default_factory=list)      # Trial
    events: list = field(default_factory=list)      # Event
    approvals: list = field(default_factory=list)   # Approval
    merge_log: list = field(default_factory=list)   # почему склеено

    @property
    def keys(self) -> set:
        return {key(n) for n in self.names}

    @property
    def codes(self) -> list:
        return sorted({n for n in self.names if is_code(n)}, key=lambda x: (len(x), x))

    @property
    def display(self) -> str:
        inns = sorted({norm(n) for n in self.names if looks_inn(n)}, key=lambda x: (len(x), x))
        if inns:
            return inns[0]
        codes = self.codes
        return codes[0] if codes else sorted(self.names, key=lambda x: (len(x), x))[0]


def build_clusters(trials: list, events: list, approvals: list, synonyms: list = (), merges: list = ()) -> tuple:
    """Возвращает (кластеры, предложения склейки). synonyms — группы имён из справочников;
    merges — подтверждённые человеком пары [имя1, имя2]."""
    uf = _UF()
    display: dict = {}

    def add_names(names, why):
        ks = []
        for n in names:
            if not usable(n):
                continue
            k = key(n)
            display.setdefault(k, set()).add(norm(n))
            uf.find(k)
            ks.append(k)
        for k in ks[1:]:
            if uf.find(k) != uf.find(ks[0]):
                log.append((ks[0], k, why))
            uf.union(ks[0], k)
        return ks

    log = []
    for group in synonyms:
        add_names(group, "справочник синонимов")
    for a, b in merges:
        add_names([a, b], "подтверждено пользователем")
    trial_keys: dict = {}
    for t in trials:
        for it in t.interventions:
            ks = add_names([it["name"], *it.get("other_names", [])], f"одна запись вмешательства в {t.trial_id}")
            if ks:
                trial_keys.setdefault(t.trial_id, set()).add(ks[0])
    for a in approvals:
        add_names(a.names, f"одна регистрационная запись {a.application}")
    for e in events:
        for n in e.molecule_names:
            add_names([n], "событие")

    clusters: dict = {}

    def cl(k):
        r = uf.find(k)
        if r not in clusters:
            clusters[r] = Cluster(cid=r)
        return clusters[r]

    for k, names in display.items():
        c = cl(k)
        c.names = sorted(set(c.names) | names)
    for a, b, why in log:
        cl(a).merge_log.append(f"{a} = {b}: {why}")
    # исследования: один раз на кластер, повтор в другом реестре по общим номерам схлопывается
    seen_ids: dict = {}
    for t in trials:
        for it in t.interventions:
            if not usable(it["name"]):
                continue
            c = cl(key(it["name"]))
            dup = next((seen_ids[(c.cid, i)] for i in t.ids if (c.cid, i) in seen_ids), None)
            if dup is not None:
                if t.trial_id not in dup.ids:
                    dup.ids.append(t.trial_id)
                c.merge_log.append(f"{t.trial_id} = {dup.trial_id}: одно исследование в двух реестрах")
                continue
            if t not in c.trials:
                c.trials.append(t)
                for i in t.ids:
                    seen_ids[(c.cid, i)] = t
    for a in approvals:
        ks = [key(n) for n in a.names if usable(n)]
        if ks:
            c = cl(ks[0])
            if a not in c.approvals:
                c.approvals.append(a)
    ev_seen = set()
    for e in events:
        ks = [key(n) for n in e.molecule_names if usable(n)]
        for c in {cl(k).cid: cl(k) for k in ks}.values():
            if (c.cid, e.key) in ev_seen:
                continue
            ev_seen.add((c.cid, e.key))
            c.events.append(e)
    # события по исследованию, которое оказалось дублем: тот же тип и та же дата → одно событие
    for c in clusters.values():
        uniq, seen = [], set()
        for e in sorted(c.events, key=lambda x: (x.event_date or "", x.source)):
            tid = next((t.trial_id for t in c.trials if e.trial_id in t.ids), e.trial_id)
            k = (e.type, tid, (e.event_date or "")[:7])
            if k in seen:
                continue
            seen.add(k)
            uniq.append(e)
        c.events = uniq

    suggestions = suggest_merges(list(clusters.values()), set(map(tuple, merges)))
    return sorted(clusters.values(), key=lambda c: c.cid), suggestions


def suggest_merges(clusters: list, rejected_or_done: set, threshold: float = 0.88, limit: int = 50) -> list:
    out = []
    reps = [(c, c.display) for c in clusters]
    for i, (a, an) in enumerate(reps):
        for b, bn in reps[i + 1:]:
            if is_code(an) != is_code(bn):
                continue
            r = difflib.SequenceMatcher(None, key(an), key(bn)).ratio()
            if r >= threshold and (an, bn) not in rejected_or_done and (bn, an) not in rejected_or_done:
                out.append({"a": an, "b": bn, "similarity": round(r, 3)})
    out.sort(key=lambda x: -x["similarity"])
    return out[:limit]
