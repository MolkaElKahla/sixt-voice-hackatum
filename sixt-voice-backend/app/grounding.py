"""Deterministic grounding for booking facts.

The LLM proposes trip fields through ``update_trip``; this module decides whether each value is
actually supported by what the CUSTOMER said (never by what the assistant said, the device context or
the model's imagination). Every accepted value gets provenance:

    status      user_provided | confirmed | inferred
    source      customer | customer_confirmed | inference | app
    confidence  0..1
    ambiguous   True when the customer's words allow more than one reading (blocks the search)
    note        short reason shown to the LLM ("customer said 'next Friday': 4 Dec or 11 Dec?")

Rules enforced here (the prompt repeats them, but code is what guarantees them):
  * a value with no support in the customer's words is rejected, with a reason the LLM can act on;
  * a value the customer already gave is only overwritten by an explicit correction in THIS turn;
  * an assistant suggestion counts only after the customer agreed to it in THIS turn;
  * a weekday the customer named must match the ISO date the model wrote (no calendar-maths slips);
  * dates in the past are rejected; "next Friday" style dates are kept but flagged ambiguous.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Optional

# ----------------------------------------------------------------------------- text helpers


def fold(text: str) -> str:
    """lowercase, strip accents (münchen -> munchen), keep letters/digits/spaces/colon."""
    t = unicodedata.normalize("NFKD", (text or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.replace("ß", "ss")
    return re.sub(r"[^a-z0-9:\s'-]", " ", t)


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", fold(text))


AFFIRM = re.compile(
    r"\b(yes|yeah|yep|yup|sure|ok|okay|correct|right|exactly|that's right|sounds good|perfect|go ahead|do it|"
    r"please do|fine|great|ja|genau|gerne|richtig|passt|stimmt|einverstanden|oui|d'accord|exactement|parfait|"
    r"c'est ca|volontiers)\b",
    re.I,
)
NEGATE = re.compile(r"\b(no|nope|not|don't|nein|nicht|kein|non|pas)\b", re.I)

FILLER_ONLY = re.compile(
    r"^(?:\s|[.,!?…-])*(?:(?:uh+|um+|uhm+|hmm+|hm+|mm+|ah+|eh+|er+|erm+|oh+|ähm?|äh|euh+|bah|"
    r"thank you\.?|thanks for watching|you)(?:\s|[.,!?…-])*)*$",
    re.I,
)


def is_noise(text: str) -> bool:
    """Empty, punctuation-only or filler-only transcripts are not instructions."""
    t = (text or "").strip()
    if not re.search(r"[A-Za-zÀ-ÿ0-9]", t):
        return True
    return bool(FILLER_ONLY.match(t))


# ----------------------------------------------------------------------------- vocab

NUMBER_WORDS = {
    1: ["one", "a single", "just me", "only me", "alone", "myself", "eins", "ein", "eine", "allein", "un", "une", "seul", "seule"],
    2: ["two", "couple", "both of us", "zwei", "zu zweit", "deux", "a deux"],
    3: ["three", "drei", "zu dritt", "trois"],
    4: ["four", "vier", "zu viert", "quatre"],
    5: ["five", "funf", "zu funft", "cinq"],
    6: ["six", "sechs", "six"],
    7: ["seven", "sieben", "sept"],
    8: ["eight", "acht", "huit"],
    9: ["nine", "neun", "neuf"],
    10: ["ten", "zehn", "dix"],
}
RELATION = re.compile(
    r"\b(wife|husband|boyfriend|girlfriend|partner|friend|friends|family|kids|children|son|daughter|parents|"
    r"colleague|colleagues|we|us|our|frau|mann|freund|freundin|familie|kinder|sohn|tochter|kollege|kollegen|wir|"
    r"femme|mari|copain|copine|ami|amie|amis|famille|enfants|fils|fille|collegue|nous)\b"
)
PET_WORDS = {
    "dog": r"dogs?|pupp(?:y|ies)|hund\w*|chien\w*",
    "cat": r"cats?|kitten|katze\w*|kater|chat|chats|chaton",
    "pet": r"pets?|haustier\w*|animal|animaux|tier",
}
TRANSMISSION = {
    "automatic": r"auto|automatic|automatics|automatik\w*|automatique|self.?shift|no clutch|ohne kupplung",
    "manual": r"manual|stick ?shift|stick|gear ?stick|schalt\w*|manuell\w*|manuelle|boite manuelle",
}
VEHICLE_CLASS = {
    "suv": r"suvs?|4x4|crossover|gelandewagen",
    "wagon": r"wagon|estate|touring|kombi|break|avant",
    "sedan": r"sedan|saloon|limousine|limo|berline",
    "convertible": r"convertible|cabrio\w*|cabriolet|roadster|decapotable",
    "van": r"van|minivan|minibus|bus|transporter|camper|monospace|9.?seater|7.?seater",
    "electric": r"electric|ev|evs|elektro\w*|electrique|tesla",
    "premium": r"premium|luxury|luxus|luxe|high.?end",
}
BRAND_ALIASES = {
    "bmw": ["bmw", "beemer", "bimmer"],
    "mercedes": ["mercedes", "benz", "merc", "mercedes-benz"],
    "volkswagen": ["vw", "volkswagen"],
    "vw": ["vw", "volkswagen"],
}
EXTRA_WORDS = {
    "additional_driver": r"(additional|second|extra|another|other|zweit\w*|zusatzlich\w*|weitere\w*|deuxieme|autre|supplementaire)"
                         r"\s+(driver|fahrer\w*|conducteur\w*)|(both|we('ll| will)?|also|too|share|take turns|abwechseln|"
                         r"auch|aussi|tour a tour)\b.{0,25}\b(driv|fahr|condui)",
    "child_seat": r"child ?seat|baby ?seat|booster|kindersitz\w*|babyschale|siege (enfant|bebe)|rehausseur|baby|toddler|infant|kleinkind",
    "cross_border": r"cross.?border|border|grenz\w*|frontiere\w*",
    "ski_rack": r"ski|skis|snowboard\w*|skitrager",
    "winter_tyres": r"winter|snow ?chains?|chains|schneeketten|winterreifen|pneus? neige|chaines",
    "gps": r"gps|navi\w*|navigation|sat ?nav",
}
EXTRA_KEYS = {
    "additional_driver": "additional_driver", "extra_driver": "additional_driver", "second_driver": "additional_driver",
    "child_seat": "child_seat", "baby_seat": "child_seat", "booster": "child_seat", "booster_seat": "child_seat",
    "cross_border": "cross_border", "ski_rack": "ski_rack", "winter_tyres": "winter_tyres",
    "winter_tires": "winter_tyres", "snow_chains": "winter_tyres", "gps": "gps", "navigation": "gps",
}

PLACE_ALIASES = {
    "muc": "munich", "munchen": "munich", "muenchen": "munich", "flughafen": "airport", "aeroport": "airport",
    "airport": "airport", "koln": "cologne", "koeln": "cologne", "nurnberg": "nuremberg", "nuernberg": "nuremberg",
    "wien": "vienna", "mailand": "milan", "milano": "milan", "florenz": "florence", "firenze": "florence",
    "rom": "rome", "roma": "rome", "venedig": "venice", "venezia": "venice", "italien": "italy", "italie": "italy",
    "italia": "italy", "osterreich": "austria", "autriche": "austria", "schweiz": "switzerland",
    "suisse": "switzerland", "frankreich": "france", "fra": "frankfurt", "ber": "berlin", "ham": "hamburg",
    "zurich": "zurich", "genf": "geneva", "geneve": "geneva", "toskana": "tuscany", "toscane": "tuscany",
    "toscana": "tuscany", "hbf": "station", "hauptbahnhof": "station", "bahnhof": "station", "gare": "station",
    "prag": "prague", "praha": "prague", "brussel": "brussels", "bruxelles": "brussels", "lissabon": "lisbon",
    "spanien": "spain", "espagne": "spain", "deutschland": "germany", "allemagne": "germany",
}
GENERIC_PLACE = {"airport", "station", "central", "main", "the", "sixt", "city", "centre", "center", "branch",
                 "downtown", "international", "terminal", "de", "am", "im", "la", "le", "di", "of", "and", "near",
                 "old", "town", "train", "railway"}
HERE = re.compile(r"\b(here|near me|nearby|close to me|my location|where i am|hier|in der nahe|bei mir|ici|pres de moi)\b")

WEEKDAYS = {
    0: ["monday", "montag", "lundi"], 1: ["tuesday", "dienstag", "mardi"], 2: ["wednesday", "mittwoch", "mercredi"],
    3: ["thursday", "donnerstag", "jeudi"], 4: ["friday", "freitag", "vendredi"],
    5: ["saturday", "samstag", "sonnabend", "samedi"], 6: ["sunday", "sonntag", "dimanche"],
}
MONTHS = {
    1: ["january", "jan", "januar", "janvier"], 2: ["february", "feb", "februar", "fevrier"],
    3: ["march", "mar", "marz", "mars"], 4: ["april", "apr", "avril"], 5: ["may", "mai"],
    6: ["june", "jun", "juni", "juin"], 7: ["july", "jul", "juli", "juillet"], 8: ["august", "aug", "aout"],
    9: ["september", "sep", "sept", "septembre"], 10: ["october", "oct", "oktober", "okt", "octobre"],
    11: ["november", "nov", "novembre"], 12: ["december", "dec", "dezember", "dez", "decembre"],
}
_WD_RX = "|".join(w for ws in WEEKDAYS.values() for w in ws)
_MON_RX = "|".join(sorted((w for ws in MONTHS.values() for w in ws), key=len, reverse=True))
_NUM_RX = r"\d+|one|two|three|four|five|six|seven|eight|nine|ten|a|an|ein|eine|einen|zwei|drei|vier|funf|sechs|sieben|un|une|deux|trois|quatre|cinq|six|sept"
_NUM_VAL = {"one": 1, "a": 1, "an": 1, "ein": 1, "eine": 1, "einen": 1, "un": 1, "une": 1, "two": 2, "zwei": 2,
            "deux": 2, "three": 3, "drei": 3, "trois": 3, "four": 4, "vier": 4, "quatre": 4, "five": 5, "funf": 5,
            "cinq": 5, "six": 6, "sechs": 6, "seven": 7, "sieben": 7, "sept": 7, "eight": 8, "nine": 9, "ten": 10}
TIME_CUE = re.compile(
    r"\b\d{1,2}(:\d{2})?\s*(am|pm|a m|p m|uhr|h\b|o'?clock)|\b\d{1,2}:\d{2}\b|\b\d{1,2}h\d{2}\b|"
    r"\b(morning|afternoon|evening|noon|midday|midnight|tonight|night|early|late|lunch|"
    r"morgens|vormittag\w*|mittag\w*|nachmittag\w*|abend\w*|nachts|fruh|"
    r"matin|apres-midi|apres midi|soir|soiree|midi|minuit)\b"
)


def _num(word: str) -> Optional[int]:
    return int(word) if word.isdigit() else _NUM_VAL.get(word)


@dataclass
class DateCues:
    resolved: set = field(default_factory=set)       # dates the customer's words pin down
    candidates: set = field(default_factory=set)     # dates an ambiguous phrase could mean
    ambiguous: list = field(default_factory=list)    # the ambiguous phrases themselves
    weekdays: set = field(default_factory=set)       # bare weekday names (any matching date is fine)
    days_of_month: set = field(default_factory=set)  # "the 11th" without a month
    durations: list = field(default_factory=list)    # rental length in days
    vague: bool = False                              # "next week", "in December": no day at all
    has_time: bool = False
    any: bool = False


def date_cues(text: str, today: date) -> DateCues:
    t = fold(text)
    c = DateCues()
    c.has_time = bool(TIME_CUE.search(t))

    def nxt(wd: int, include_today: bool = True) -> date:
        delta = (wd - today.weekday()) % 7
        if delta == 0 and not include_today:
            delta = 7
        return today + timedelta(days=delta)

    for m in re.finditer(rf"\b(next|nachste\w*|naechste\w*|kommende\w*|this|diese\w*|ce|cette|coming)?\s*({_WD_RX})\b(\s+prochain\w*)?", t):
        word = m.group(2)
        wd = next(k for k, ws in WEEKDAYS.items() if word in ws)
        mod = (m.group(1) or "") + (m.group(3) or "")
        first = nxt(wd)
        if re.search(r"next|nachste|naechste|prochain", mod):
            c.ambiguous.append(m.group(0).strip())
            c.candidates.update({nxt(wd, include_today=False), nxt(wd, include_today=False) + timedelta(days=7)})
        elif re.search(r"this|diese|\bce\b|cette|coming|kommende", mod):
            c.resolved.add(first)
        else:
            c.weekdays.add(wd)
            c.candidates.update({first, first + timedelta(days=7)})
        c.any = True

    if re.search(r"\b(day after tomorrow|ubermorgen|uebermorgen|apres-demain|apres demain)\b", t):
        c.resolved.add(today + timedelta(days=2))
        c.any = True
    elif re.search(r"\b(tomorrow|tmrw|demain)\b", t) or re.search(r"(?<!guten )\bmorgen\b(?! ?fruh\w*)?", t):
        c.resolved.add(today + timedelta(days=1))
        c.any = True
    if re.search(r"\b(today|tonight|heute|aujourd'hui|aujourd hui|ce soir)\b", t):
        c.resolved.add(today)
        c.any = True

    wk = re.search(r"\b(next|nachste\w*|naechste\w*|prochain\w*)?\s*(weekend|wochenende|week-end|week end)\b(\s+prochain)?", t)
    if wk:
        fri = nxt(4)
        days = {fri + timedelta(days=i) for i in range(4)}  # Fri..Mon
        if today.weekday() >= 5:  # Sat/Sun: "this weekend" may be right now or the coming one
            days |= {today + timedelta(days=i) for i in range(7 - today.weekday() + 1)}
        if wk.group(1) or wk.group(3):
            c.ambiguous.append(wk.group(0).strip())
            c.candidates.update(days | {d + timedelta(days=7) for d in days})
        else:
            c.resolved.update(days)
        c.any = True

    # explicit dates: "4 December", "December 4th", "4. Dezember", "le 4 décembre", "04.12.", "12/04", ISO
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th|er|\.)?\s+(?:of\s+)?({_MON_RX})\b", t):
        mon = next(k for k, ws in MONTHS.items() if m.group(2) in ws)
        c.resolved.update(_month_day(today, mon, int(m.group(1))))
        c.any = True
    for m in re.finditer(rf"\b({_MON_RX})\s+(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\b", t):
        mon = next(k for k, ws in MONTHS.items() if m.group(1) in ws)
        c.resolved.update(_month_day(today, mon, int(m.group(2))))
        c.any = True
    for m in re.finditer(r"\b(20\d\d)-(\d{1,2})-(\d{1,2})\b", t):
        try:
            c.resolved.add(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
            c.any = True
        except ValueError:
            pass
    for m in re.finditer(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b(?!\s*(?:am|pm|uhr|h\b))", t):
        a, b = int(m.group(1)), int(m.group(2))
        for d_, mo in ((a, b), (b, a)):  # 04.12 (EU) and 12/04 (US): accept both readings
            if 1 <= mo <= 12:
                c.resolved.update(_month_day(today, mo, d_))
        c.any = True
    for m in re.finditer(r"\b(?:the\s+|den\s+|le\s+|am\s+)(\d{1,2})(?:st|nd|rd|th|ten|er|\.)?\b(?!\s*(?:am|pm|uhr|h\b|:|days?|nights?|people|persons|tage?|jours?))", t):
        n = int(m.group(1))
        if 1 <= n <= 31:
            c.days_of_month.add(n)
            c.any = True
    for m in re.finditer(r"\b(\d{1,2})(st|nd|rd|th)\b", t):
        n = int(m.group(1))
        if 1 <= n <= 31:
            c.days_of_month.add(n)
            c.any = True

    for m in re.finditer(rf"\b({_NUM_RX})\s+(days?|nights?|weeks?|tage?n?|nachte?|wochen?|jours?|nuits?|semaines?)\b", t):
        n = _num(m.group(1))
        if n:
            unit = m.group(2)
            c.durations.append(n * 7 if unit.startswith(("week", "woch", "semaine")) else n)
            c.any = True
    if re.search(r"\b(a|one|eine|une)\s+(week|woche|semaine)\b", t) and 7 not in c.durations:
        c.durations.append(7)
        c.any = True
    if re.search(r"\bovernight|\bfor the day\b|\buber nacht\b", t):
        c.durations.append(1)
        c.any = True

    vague = re.search(r"\b(next week|next month|soon|later|in (a|two|three|\d+) weeks?|nachste woche|naechste woche|"
                      r"nachsten monat|bald|semaine prochaine|mois prochain|bientot)\b", t)
    month_only = re.search(rf"\b(in|im|en|end of|ende|fin)\s+({_MON_RX})\b", t)
    if vague or month_only:
        c.ambiguous.append((vague or month_only).group(0))
        c.vague = True
        c.any = True
    return c


def _month_day(today: date, month: int, day: int) -> set:
    out = set()
    for year in (today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if d >= today - timedelta(days=1):
            out.add(d)
            break
    return out


# ----------------------------------------------------------------------------- verdicts

@dataclass
class Evidence:
    current: str                       # this turn's customer utterance
    earlier: list[str]                 # earlier customer utterances (oldest first)
    prev_assistant: str = ""           # the assistant's last reply (for "yes" to a suggestion)
    now: datetime = field(default_factory=datetime.now)
    client_city: Optional[str] = None

    @property
    def all_user(self) -> str:
        return " \n ".join(self.earlier[-12:] + [self.current])

    @property
    def affirmed(self) -> bool:
        cur = fold(self.current)
        return bool(AFFIRM.search(cur)) and len(cur.split()) <= 12


@dataclass
class Verdict:
    ok: bool
    status: str = "user_provided"       # user_provided | confirmed | inferred
    confidence: float = 1.0
    note: Optional[str] = None
    ambiguous: bool = False
    reason: Optional[str] = None        # why it was rejected (spoken to the LLM, not the customer)
    in_current: bool = True             # supported by THIS turn's words (needed to overwrite)
    corrected: Optional[str] = None     # replacement value when the model slipped (e.g. Thursday for "Friday")


def _rx_in(rx: str, text: str) -> bool:
    return bool(re.search(rf"\b(?:{rx})\b", fold(text)))


def _place_tokens(value: str) -> list[str]:
    out = []
    for tok in tokens(value):
        tok = PLACE_ALIASES.get(tok, tok)
        if tok not in GENERIC_PLACE and len(tok) >= 3:
            out.append(tok)
    return out


def _place_in(value: str, text: str) -> bool:
    want = _place_tokens(value)
    have = {PLACE_ALIASES.get(t, t) for t in tokens(text)}
    if not want:  # "Airport" alone: the customer must at least have said airport/station
        generic = {PLACE_ALIASES.get(t, t) for t in tokens(value)} & {"airport", "station"}
        return bool(generic & have)
    for w in want:
        if w in have:
            return True
        if any(len(h) >= 4 and difflib.SequenceMatcher(None, w, h).ratio() >= 0.8 for h in have):
            return True
    return False


def _number_in(n: int, text: str) -> bool:
    t = fold(text)
    if re.search(rf"(?<![\d.,]){n}(?![\d.,]*\d)", t):
        return True
    return any(re.search(rf"\b{re.escape(w)}\b", t) for w in NUMBER_WORDS.get(n, []))


def check_place(value: str, ev: Evidence) -> Verdict:
    if _place_in(value, ev.current):
        return Verdict(True)
    if _place_in(value, " ".join(ev.earlier[-12:])):
        return Verdict(True, in_current=False)
    if ev.client_city and HERE.search(fold(ev.current + " " + " ".join(ev.earlier[-4:]))) and _place_in(value, ev.client_city):
        return Verdict(True, status="inferred", confidence=0.7, note="from the device location ('near me')")
    if ev.affirmed and _place_in(value, ev.prev_assistant):
        return Verdict(True, status="confirmed", note="customer agreed to the suggested place")
    return Verdict(False, reason=f"the customer never said '{value}'. Ask them instead of assuming.")


def check_datetime(key: str, value: str, ev: Evidence, pickup_at: Optional[str]) -> Verdict:
    try:
        v = datetime.fromisoformat(str(value).strip())
    except ValueError:
        return Verdict(False, reason=f"{key} must be ISO 8601 local time like 2026-12-04T10:00")
    today = ev.now.date()
    if v < ev.now.replace(tzinfo=None) - timedelta(hours=1):
        return Verdict(False, reason=f"{value} is in the past (now is {ev.now:%Y-%m-%d %H:%M}). Ask for the date again.")

    cur = date_cues(ev.current, today)
    old = date_cues(" ".join(ev.earlier[-12:]), today)
    cues = [cur, old]
    if not cur.any and not old.any:
        return Verdict(False, reason=f"the customer has not said when ({key}). Ask them; never pick a date yourself.")

    d = v.date()
    pick_d = None
    if key == "dropoff_at" and pickup_at:
        try:
            pick_d = datetime.fromisoformat(pickup_at).date()
        except ValueError:
            pick_d = None

    def matches(c: DateCues) -> Optional[str]:
        if d in c.resolved:
            return "resolved"
        if c.weekdays and d.weekday() in c.weekdays and (d - today).days <= 14:
            return "resolved"
        if c.days_of_month and d.day in c.days_of_month and (d - today).days <= 62:
            return "resolved"
        if pick_d and any(abs((d - pick_d).days - n) <= 1 for n in c.durations):
            return "resolved"
        if d in c.candidates:
            return "ambiguous" if c.ambiguous else "resolved"
        if c.vague and not (c.resolved or c.weekdays or c.days_of_month or c.candidates)                 and 0 <= (d - today).days <= 62:
            return "ambiguous"  # "next week": any plausible day is only a guess, so it must be clarified
        return None

    hit_cur, hit_old = matches(cur), matches(old)
    hit = hit_cur or hit_old
    if hit is None:
        # The customer's words name the day; the model only got the calendar maths wrong (a small model wrote
        # Thursday 3 Dec for "this Friday"). If exactly one nearby date fits, use it instead of bouncing back.
        options: set = set()
        for c in cues:
            options |= {x for x in c.resolved if x >= today}
            options |= {x for x in c.candidates if x >= today}  # bare weekdays: this and next occurrence
            for dom in c.days_of_month:
                options |= _month_day(today, today.month, dom) or _month_day(today, today.month % 12 + 1, dom)
            if pick_d:
                options |= {pick_d + timedelta(days=n) for n in c.durations}
        if key == "dropoff_at" and pick_d:
            later = {x for x in options if x > pick_d}
            options = later or {x for x in options if x >= pick_d}
        ranked = sorted(options, key=lambda x: (abs((x - d).days), x))
        if ranked and abs((ranked[0] - d).days) <= 3 and (
                len(ranked) == 1 or abs((ranked[0] - d).days) < abs((ranked[1] - d).days)):
            fixed = datetime.combine(ranked[0], v.time()).strftime("%Y-%m-%dT%H:%M")
            timed = cur.has_time or old.has_time
            return Verdict(True, status="user_provided" if timed else "inferred", confidence=0.9 if timed else 0.7,
                           in_current=bool(cur.any), corrected=fixed,
                           note=None if timed else f"date from the customer, time {v:%H:%M} assumed (no time given)")
        said = [x for c in cues for x in sorted(c.resolved)][:4]
        wds = sorted({w for c in cues for w in c.weekdays})
        hint = ""
        if wds:
            hint = "; " + ", ".join(
                f"the coming {WEEKDAYS[w][0].title()} is {today + timedelta(days=(w - today.weekday()) % 7):%a %Y-%m-%d}"
                for w in wds)
        elif said:
            hint = "; the customer's words point to " + ", ".join(f"{x:%a %Y-%m-%d}" for x in said)
        return Verdict(False, reason=f"{value} ({v:%A}) does not match what the customer said{hint}. Fix the date or ask.")

    has_time = (cur.has_time if hit_cur else False) or (old.has_time and not hit_cur) or cur.has_time
    ambiguous = (hit == "ambiguous") and not (hit_cur == "resolved" or hit_old == "resolved")
    if ambiguous:
        phrase = (cur.ambiguous or old.ambiguous or ["that date"])[0]
        opts = date_options(cur.candidates | old.candidates, phrase, today)
        return Verdict(True, status="inferred", confidence=0.4, ambiguous=True, in_current=bool(hit_cur),
                       note=f"customer said '{phrase}': could be {opts}. Ask which exact date.")
    if ev.affirmed and not has_time and re.search(r"\d{1,2}(:\d{2})?\s*(am|pm|uhr|h)?|\d{1,2}:\d{2}", fold(ev.prev_assistant)):
        return Verdict(True, status="confirmed", confidence=0.9, in_current=True,
                       note="customer agreed to the proposed time")
    if not has_time:
        return Verdict(True, status="inferred", confidence=0.7, in_current=bool(hit_cur),
                       note=f"date from the customer, time {v:%H:%M} assumed (no time given)")
    return Verdict(True, in_current=bool(hit_cur))


def check_number(key: str, value: Any, ev: Evidence) -> Verdict:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return Verdict(False, reason=f"{key} must be an integer")
    if key == "children" and n == 0:
        return Verdict(True, status="inferred", confidence=0.6)
    if _number_in(n, ev.current):
        return Verdict(True)
    if _number_in(n, " ".join(ev.earlier[-12:])):
        return Verdict(True, in_current=False)
    if key in ("passengers", "adults") and RELATION.search(fold(ev.all_user)):
        return Verdict(True, status="inferred", confidence=0.7, in_current=bool(RELATION.search(fold(ev.current))),
                       note="party size inferred from how the customer described who is coming")
    if key == "adults" and n == 1 and not RELATION.search(fold(ev.all_user)):
        return Verdict(True, status="inferred", confidence=0.5, note="assumed the customer travels alone")
    return Verdict(False, reason=f"the customer never said {key}={n}. Ask if it matters; do not assume.")


def check_keyword(label: str, rx: str, ev: Evidence) -> Verdict:
    if _rx_in(rx, ev.current):
        return Verdict(True)
    if _rx_in(rx, " ".join(ev.earlier[-12:])):
        return Verdict(True, in_current=False)
    if ev.affirmed and _rx_in(rx, ev.prev_assistant):
        return Verdict(True, status="confirmed", note="customer agreed to the suggestion")
    return Verdict(False, reason=f"the customer never asked for {label}. Do not record it; suggest it at most.")


def check_flight(value: str, ev: Evidence) -> Verdict:
    digits = re.sub(r"\D", "", value or "")
    if digits and digits in re.sub(r"\D", " ", ev.all_user).split():
        return Verdict(True)
    if re.sub(r"\s", "", value or "").lower() in re.sub(r"\s", "", ev.all_user.lower()):
        return Verdict(True)
    return Verdict(False, reason=f"the customer never gave flight number '{value}'")


# ----------------------------------------------------------------------------- update filter

PROTECTED = {"user_provided", "confirmed"}


def filter_update(fields: dict, trip, ev: Evidence) -> tuple[dict, list[dict], dict[str, Verdict]]:
    """Split an update_trip payload into (accepted fields, rejections, per-slot verdicts)."""
    meta = trip.slot_meta or {}
    accepted: dict[str, Any] = {}
    rejected: list[dict] = []
    verdicts: dict[str, Verdict] = {}

    def protect(slot: str, new_value: Any, current_value: Any, v: Verdict) -> bool:
        """An established value is only replaced by an explicit correction in THIS turn."""
        if current_value in (None, "", [], {}) or _same(current_value, new_value):
            return True
        if (meta.get(slot) or {}).get("status") in PROTECTED and not v.in_current:
            rejected.append({"field": slot, "reason": f"{slot} is already '{current_value}' from the customer. "
                                                       "Only change it when the customer corrects it now."})
            return False
        return True

    def take(slot: str, v: Verdict) -> bool:
        if not v.ok:
            rejected.append({"field": slot, "reason": v.reason})
            return False
        verdicts[slot] = v
        return True

    for key in ("destination", "pickup_location", "dropoff_location"):
        val = fields.get(key)
        if val in (None, ""):
            continue
        v = check_place(str(val), ev)
        if take(key, v) and protect(key, val, getattr(trip, key), v):
            accepted[key] = val
        else:
            verdicts.pop(key, None)

    for key in ("pickup_at", "dropoff_at"):
        val = fields.get(key)
        if val in (None, ""):
            continue
        v = check_datetime(key, str(val), ev, accepted.get("pickup_at") or trip.pickup_at)
        val = v.corrected or val
        if take(key, v) and protect(key, _norm_dt(val), getattr(trip, key), v):
            accepted[key] = val
            if v.corrected:
                rejected.append({"field": key, "corrected_to": v.corrected,
                                 "reason": f"date corrected to {v.corrected} to match the customer's words; use this one"})
        else:
            verdicts.pop(key, None)

    for key in ("passengers", "driver_age"):
        val = fields.get(key)
        if val in (None, ""):
            continue
        v = check_number(key, val, ev)
        if take(key, v) and protect(key, _int(val), getattr(trip, key), v):
            accepted[key] = val
        else:
            verdicts.pop(key, None)

    if fields.get("transmission"):
        val = str(fields["transmission"]).strip().lower()
        v = check_keyword(f"{val} transmission", TRANSMISSION.get(val, re.escape(val)), ev)
        if take("transmission", v) and protect("transmission", val, trip.transmission, v):
            accepted["transmission"] = val
        else:
            verdicts.pop("transmission", None)

    if fields.get("vehicle_class"):
        val = str(fields["vehicle_class"]).strip()
        rx = VEHICLE_CLASS.get(val.lower(), re.escape(val.lower()))
        v = check_keyword(f"a {val}", rx, ev)
        if declines_class(ev.current, val):
            v = Verdict(False, reason=f"the customer just said they do NOT want a {val}. Do not record it.")
        if take("vehicle_class", v) and protect("vehicle_class", val, trip.vehicle_class, v):
            accepted["vehicle_class"] = val
        else:
            verdicts.pop("vehicle_class", None)

    if fields.get("flight_number"):
        v = check_flight(str(fields["flight_number"]), ev)
        if take("flight_number", v):
            accepted["flight_number"] = fields["flight_number"]

    tv = fields.get("travellers")
    if isinstance(tv, dict):
        tv_ok: dict[str, Any] = {}
        for k in ("adults", "children"):
            if tv.get(k) is None:
                continue
            v = check_number(k, tv[k], ev)
            cur = getattr(trip.travellers, k)
            if take(k, v) and protect(k, _int(tv[k]), cur if (k != "children" or cur) else None, v):
                tv_ok[k] = tv[k]
            else:
                verdicts.pop(k, None)
        if tv.get("child_ages"):
            tv_ok["child_ages"] = tv["child_ages"]  # only meaningful with children, which are grounded above
        pets_ok = []
        for p in tv.get("pets") or []:
            rx = PET_WORDS.get(str(p).strip().lower(), re.escape(str(p).strip().lower()) + r"s?")
            v = check_keyword(f"a {p}", rx, ev)
            if take("pets", v):
                pets_ok.append(p)
        if pets_ok:
            tv_ok["pets"] = pets_ok
        if tv_ok:
            accepted["travellers"] = tv_ok

    pref = fields.get("preferences")
    if isinstance(pref, dict):
        pref_ok: dict[str, Any] = {}
        if pref.get("brands"):
            brands = [str(b).strip() for b in pref["brands"] if str(b).strip()]
            ok_brands = []
            for b in brands:
                aliases = BRAND_ALIASES.get(b.lower(), [b.lower()])
                v = check_keyword(f"brand {b}", "|".join(re.escape(fold(a)) + "(?:s|es|en)?" for a in aliases), ev)  # "BMWs", "Audis"
                if take("brands", v):
                    ok_brands.append(b)
            if ok_brands and protect("brands", [b.lower() for b in ok_brands],
                                     [b.lower() for b in trip.preferences.brands], verdicts.get("brands", Verdict(True))):
                pref_ok["brands"] = ok_brands
            else:
                verdicts.pop("brands", None)
        elif pref.get("brands") == [] and trip.preferences.brands:
            pref_ok["brands"] = []  # explicit "any make is fine"
        if pref.get("budget_total") is not None:
            try:
                v = check_number("budget_total", int(float(pref["budget_total"])), ev)
            except (TypeError, ValueError):
                v = Verdict(False, reason="preferences.budget_total must be a number")
            if take("budget_total", v):
                pref_ok["budget_total"] = pref["budget_total"]
        if pref.get("comfort") is not None:
            pref_ok["comfort"] = pref["comfort"]
            verdicts["comfort"] = Verdict(True, status="inferred", confidence=0.6, note="soft preference")
        if pref.get("ev") is not None:
            v = check_keyword("an electric car", VEHICLE_CLASS["electric"], ev)
            if take("ev", v):
                pref_ok["ev"] = pref["ev"]
        if pref_ok:
            accepted["preferences"] = pref_ok

    extras_ok = []
    for e in fields.get("add_extras") or []:
        key = EXTRA_KEYS.get(str(e).strip().lower().replace(" ", "_").replace("-", "_"))
        rx = EXTRA_WORDS.get(key) if key else "|".join(re.escape(w) for w in tokens(str(e)) if len(w) >= 4) or re.escape(str(e))
        v = check_keyword(str(e).replace("_", " "), rx, ev)
        if take("extras", v):
            extras_ok.append(e)
    if extras_ok:
        accepted["add_extras"] = extras_ok

    # removals, soft context and recommendation bookkeeping never invent anything
    for k in ("remove_extras", "remove_pets", "trip", "accept_recommendations", "reject_recommendations"):
        if fields.get(k):
            accepted[k] = fields[k]
    return accepted, rejected, verdicts


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().lower() == b.strip().lower()
    return a == b


def _int(v: Any) -> Any:
    try:
        return int(v)
    except (TypeError, ValueError):
        return v


def _norm_dt(v: Any) -> Any:
    try:
        return datetime.fromisoformat(str(v).strip()).strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        return v


# ----------------------------------------------------------------------------- re-asking guard

ASK_PATTERNS = {
    "passengers": r"how many (people|passengers|persons|of you|travell?ers|adults|are (you|travell?ing|coming|going))|"
                  r"who('s| is| will be) (travell?ing|coming|joining)|wie viele (personen|leute|reisende|mitfahrer|erwachsene)|"
                  r"wer (reist|fahrt|kommt) mit|combien de (personnes|passagers|voyageurs|adultes)|combien (etes|serez)-vous",
    "pickup_location": r"where (would|do|should|will|shall|can) .{0,40}pick|which (branch|station|location|airport|city) .{0,30}(pick|start|collect)|"
                       r"where .{0,30}(collect|start your rental)|wo (mochten|wollen|sollen|soll|mochte) .{0,40}(abholen|abholung|ubernehmen)|"
                       r"welche (filiale|station) |ou (souhaitez|voulez|aimeriez)-vous .{0,40}(prendre|recuperer|retirer)|quelle agence",
    "brands": r"(which|what|any) (brand|make|manufacturer)|welche marke|quelle marque",
    "transmission": r"automatic or (a )?manual|manual or (an )?automatic|automatik oder (schaltung|schaltwagen|manuell)|"
                    r"(schaltung|schaltwagen) oder automatik|automatique ou manuelle|manuelle ou automatique",
    "pets": r"(bringing|travell?ing with|have) (a |any )?pets?|any (pets|animals)|haustier|animaux|animal de compagnie",
    "pickup_at": r"when (would|do|will|shall|should) you (like to )?(pick|collect|start)|what (date|day) .{0,30}(pick|start)|"
                 r"wann (mochten|wollen|soll|mochte) .{0,40}(abholen|abholung|losfahren)|quand (souhaitez|voulez|aimeriez)-vous .{0,30}(prendre|recuperer|partir)",
    "dropoff_at": r"when .{0,40}(return|bring it back|drop (it )?off|be back)|how long .{0,30}(need|keep|rent|have)|"
                  r"wann .{0,40}(zuruck|ruckgabe|abgeben)|wie lange|quand .{0,40}(rendre|retour|ramener)|combien de (temps|jours)",
    "driver_age": r"how old|your age|wie alt|quel age",
}


def date_options(candidates, phrase: str, today: date) -> str:
    """Readable options for an ambiguous date phrase: date RANGES (a weekend is Fri-Mon), never single odd days
    such as "Sun 29 Nov or Mon 30 Nov", and never today for a "next ..." phrase."""
    nxt = phrase.lower().startswith(("next", "nachst", "naechst", "prochain"))
    cands = sorted(x for x in candidates if x > today or (x == today and not nxt))
    runs: list[list[date]] = []
    for x in cands:
        if runs and (x - runs[-1][-1]).days == 1:
            runs[-1].append(x)
        else:
            runs.append([x])
    runs = [r for r in runs if len(r) > 1 or r[0].weekday() != 0][:2] or runs[:2]
    if not runs:
        return "a specific day"
    return " or ".join(f"{r[0]:%a %d %b}" + (f" to {r[-1]:%a %d %b}" if len(r) > 1 else "") for r in runs)


def unclear_date_hint(user_texts: list[str], today: date) -> Optional[str]:
    """The customer's own words about WHEN are ambiguous ("next Friday", "next week") and nothing pins them."""
    c = date_cues(" ".join(user_texts[-6:]), today)
    if not c.ambiguous or c.resolved or c.days_of_month:
        return None
    return f"customer said '{c.ambiguous[0]}': {date_options(c.candidates, c.ambiguous[0], today)}? Ask which exact date before anything else."


def known_slot_question(sentence: str, trip) -> Optional[str]:
    """If this spoken QUESTION asks for a slot the trip already knows reliably, return that slot."""
    s = fold(sentence)
    if "?" not in (sentence or ""):
        return None
    meta = trip.slot_meta or {}
    for slot, rx in ASK_PATTERNS.items():
        if not re.search(rx, s):
            continue
        if slot == "passengers":
            known = trip.party_size() is not None
        elif slot == "brands":
            known = bool(trip.preferences.brands)
        elif slot == "pets":
            known = bool(trip.travellers.pets)
        else:
            known = getattr(trip, slot, None) not in (None, "")
            m = meta.get(slot) or {}
            if slot in ("pickup_at", "dropoff_at") and (m.get("ambiguous") or m.get("status") == "inferred"):
                known = False  # asking for the exact time/date is legitimate
        if known:
            return slot
    return None


# ----------------------------------------------------------------------------- explicit facts backstop

_DEST_RX = re.compile(
    r"\b(?:travell?ing|travel|going|go|heading|head|driving|drive|road ?trip|trip|fahren|fahre|reisen|reise|"
    r"partons|partir|allons|vais|aller)\s+(?:to|nach|vers|en|au|aux|in die|in den)\s+"
    r"((?:[A-ZÄÖÜÉ][\w'-]+)(?:\s+[A-ZÄÖÜÉ][\w'-]+)?)"
)
_TRANS_RX = re.compile(r"\b(automatic|automatik\w*|automatique|manual|manuell\w*|manuelle|schaltwagen|stick ?shift)\b", re.I)
_NEG_RX = re.compile(r"\b(not|no|don't|dont|never|kein\w*|nicht|pas|non|ohne|sans|without)\b", re.I)
_QWORD_RX = re.compile(r"^\s*(is|are|does|do|can|could|will|would|ist|sind|hat|haben|kann|est-ce|avez|est)\b", re.I)


def declines_class(text: str, cls: str) -> bool:
    """Does this message say the customer does NOT want that vehicle type ("I don't need a convertible")?"""
    cls = (cls or "").strip().lower()
    if not cls:
        return False
    rx = VEHICLE_CLASS.get(cls, re.escape(cls))
    t = fold((text or "").split("\n[speech recognition")[0])
    return bool(re.search(
        rf"\b(?:no|not|don'?t need|do not need|dont need|without|forget|skip|never ?mind|drop|nein|kein\w*|nicht|pas de|sans)\b"
        rf"[^.!?]{{0,30}}\b(?:{rx})\b", t))


def declined_vehicle_class(text: str, trip) -> bool:
    """The customer withdraws the vehicle type already on the trip ("actually, I don't need a convertible").

    update_trip can replace a vehicle class but cannot clear one, so without this the search stayed limited to
    convertibles after the customer said no to them."""
    return declines_class(text, getattr(trip, "vehicle_class", None) or "")


def explicit_facts(text: str, trip) -> dict:
    """Facts the customer stated so plainly that code can record them even if the model forgets to
    (seen live: the model said "automatic only, noted" without calling update_trip). The result still goes
    through filter_update, so it is grounded like everything else."""
    raw = (text or "").split("\n[speech recognition")[0]
    out: dict[str, Any] = {}
    if "?" in raw or _QWORD_RX.search(raw):
        return out  # a question about a feature is not a request for it
    m = _TRANS_RX.search(raw)
    if m and not _NEG_RX.search(raw[max(0, m.start() - 25):m.start()]):
        word = fold(m.group(1))
        value = "automatic" if word.startswith("auto") else "manual"
        if trip.transmission != value:
            out["transmission"] = value
    d = _DEST_RX.search(raw)
    if d and not trip.destination:
        place = d.group(1).strip()
        if not re.search(r"\b(?:Airport|Flughafen|Aéroport|Station|Bahnhof)\b", place):  # that's a branch, not a destination
            out["destination"] = place
    return out
