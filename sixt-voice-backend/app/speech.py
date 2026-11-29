"""Turns a token stream into TTS-sized, TTS-friendly chunks.

The first chunk of a turn may break at a comma/dash once it is long enough, so
the voice starts talking as early as possible. After that we only break at
sentence ends, which keeps prosody natural.

`for_tts()` rewrites what device TTS engines (AVSpeechSynthesizer, browser
speechSynthesis) read badly: "82.81 EUR" -> "82 euros 81", "689 km" ->
"689 kilometres", "7.5 h" -> "7.5 hours", long reference numbers digit by digit,
markdown/bullets/URLs/emoji removed. Captions keep the raw text (assistant_delta).
"""
from __future__ import annotations

import re

SUPPORTED_LANGUAGES = ("en", "de", "fr")
STT_LOCALES = {"en": "en-US", "de": "de-DE", "fr": "fr-FR"}
TTS_LOCALES = {"en": "en-US", "de": "de-DE", "fr": "fr-FR"}


def normalize_language(value: str | None) -> str:
    text = (value or "").strip().lower().replace("_", "-")
    code = text.split("-", 1)[0]
    return code if code in SUPPORTED_LANGUAGES else "en"


def detect_language(text: str, current: str = "en") -> str:
    """Detect an explicit switch or a high-confidence EN/DE/FR utterance.

    A weak clue never changes the current conversation language.  This is
    intentionally conservative: one borrowed word such as ``merci`` must not
    flip an English booking into French, while a real German/French sentence
    should switch without asking the customer to repeat themselves.
    """
    low = (text or "").strip().lower()
    switch_patterns = (
        ("de", (r"\b(speak|talk|continue|answer)\s+(in\s+)?german\b",
                 r"\b(auf|sprich|rede|antworten?)\s+deutsch\b", r"\bin deutsch\b")),
        ("fr", (r"\b(speak|talk|continue|answer)\s+(in\s+)?french\b",
                 r"\b(en français|parlez(?: français)?|répondez(?: en français)?)\b")),
        ("en", (r"\b(speak|talk|continue|answer)\s+(in\s+)?english\b",
                 r"\bin english\b")),
    )
    for code, patterns in switch_patterns:
        if any(re.search(pattern, low) for pattern in patterns):
            return code

    score = {
        "de": len(re.findall(r"\b(ich|und|bitte|fahr(?:e|en|t)?|möchte|brauche|einen|für|mit|wir|nach|"
                              r"habe|kann|nicht|eine|mieten|fahrzeug|deutsch|ist|das|der|abholen|zurück|"
                              r"wochenende|morgen|danke|ja|nein|genau)\b", low)),
        "fr": len(re.findall(r"\b(je|avec|merci|où|voiture|rendez|vais|voudrais|pour|une|nous|les|"
                              r"français|location|peux|besoin|est|pas|chien|semaine|demain|prendre|oui|non)\b", low)),
        "en": len(re.findall(r"\b(the|please|with|going|airport|car|from|good|i|want|need|would|we|my|and|"
                              r"for|to|can|english|is|it|pick|up|yes|no|thanks)\b", low)),
    }
    # A greeting is a weak clue (+1), never an override: "Hallo" is also how STT spells an English "hello".
    for code, rx in (("de", r"\b(guten tag|guten morgen|guten abend)\b"),
                     ("fr", r"\b(bonjour|bonsoir|salut)\b"),
                     ("en", r"\b(hello|good morning|good evening)\b")):
        if re.search(rx, low):
            score[code] += 1
    detected = max(score, key=score.get)
    runner_up = max(v for code, v in score.items() if code != detected)
    # Switch only on a clear majority: at least two hits and at least twice the runner-up.
    if detected != normalize_language(current) and score[detected] >= 2 and score[detected] >= 2 * runner_up \
            and score[detected] > runner_up:
        return detected
    return normalize_language(current)

_END = re.compile(r'([.!?…]+["”)\]]?)(\s+)')
_SOFT = re.compile(r'([,;:—–])(\s+)')
_MD = re.compile(r"[*_`#]+")
_URL = re.compile(r"https?://\S+|www\.\S+")
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]+")
_BULLET = re.compile(r"(^|\s)[-•]\s+")

_MONEY = [
    re.compile(r"€\s?(\d+(?:[.,]\d{1,2})?)"),
    re.compile(r"(\d+(?:[.,]\d{1,2})?)\s?(?:EUR\b|€|euros?\b|euro\b)", re.I),
]
_LONG_NUMBER = re.compile(r"\b(?:SIM-)?(\d{7,})\b")


def _money(m: re.Match, language: str) -> str:
    raw = m.group(1).replace(",", ".")
    labels = {
        "en": ("euros", "euro"),
        "de": ("Euro", "Euro"),
        "fr": ("euros", "euro"),
    }
    plural, singular = labels[language]
    if "." in raw:
        euros, cents = raw.split(".")
        cents = (cents + "0")[:2]
        label = singular if int(cents) == 1 else plural
        if int(cents) == 0:
            return f"{int(euros)} {singular if int(euros) == 1 else plural}"
        return f"{int(euros)} {label} {int(cents)}"
    amount = int(raw)
    return f"{amount} {singular if amount == 1 else plural}"


def for_tts(text: str, language: str = "en") -> str:
    language = normalize_language(language)
    t = _URL.sub("", text)
    t = _EMOJI.sub("", t)
    t = _BULLET.sub(r"\1", t)
    for rx in _MONEY:
        t = rx.sub(lambda m: _money(m, language), t)

    units = {
        "en": {
            "km/h": "kilometres per hour", "km": "kilometres", "m": "metres",
            "h": "hours", "min": "minutes", "degrees": "degrees",
        },
        "de": {
            "km/h": "Kilometer pro Stunde", "km": "Kilometer", "m": "Meter",
            "h": "Stunden", "min": "Minuten", "degrees": "Grad",
        },
        "fr": {
            "km/h": "kilomètres par heure", "km": "kilomètres", "m": "mètres",
            "h": "heures", "min": "minutes", "degrees": "degrés",
        },
    }[language]
    unit_patterns = [
        (re.compile(r"(\d+(?:[.,]\d+)?)\s?km/h\b"), rf"\1 {units['km/h']}"),
        (re.compile(r"(\d+(?:[.,]\d+)?)\s?km\b"), rf"\1 {units['km']}"),
        (re.compile(r"(\d+(?:[.,]\d+)?)\s?m\b(?![a-z])"), rf"\1 {units['m']}"),
        (re.compile(r"(\d+(?:[.,]\d+)?)\s?h\b"), rf"\1 {units['h']}"),
        (re.compile(r"(\d+(?:[.,]\d+)?)\s?min\b"), rf"\1 {units['min']}"),
        (re.compile(r"(\d+(?:[.,]\d+)?)\s?°\s?C\b"), rf"\1 {units['degrees']} Celsius"),
    ]
    for rx, rep in unit_patterns:
        t = rx.sub(rep, t)

    words = {
        "en": [(r"\be\.g\.", "for example"), (r"\bi\.e\.", "that is"), (r"\bapprox\.", "about"),
               (r"\bvs\.?(?=\s)", "versus"), (r"\s&\s", " and "),
               (r"(?<=[a-z])/(?=[a-z])", " or "), (r"\bkm\b", "kilometres")],
        "de": [(r"\bz\. ?B\.", "zum Beispiel"), (r"\bu\. ?a\.", "unter anderem"),
               (r"\bca\.", "circa"), (r"\s&\s", " und "), (r"\bkm\b", "Kilometer")],
        "fr": [(r"\bp\. ?ex\.", "par exemple"), (r"\benv\.", "environ"),
               (r"\betc\.", "etcetera"), (r"\s&\s", " et "), (r"\bkm\b", "kilomètres")],
    }[language]
    for pattern, rep in words:
        t = re.sub(pattern, rep, t, flags=re.I)
    t = _LONG_NUMBER.sub(lambda m: " ".join(m.group(1)), t)
    return t


OPENER_PROMPT = """You are the voice of a premium, discreet SIXT concierge. The customer just spoke; a colleague
will answer them in detail right after you. Say only the first few words a great human concierge would say
while they start working: ONE short spoken reaction, 2 to 8 words, warm and natural, like a friend.
REACT, don't restate: never repeat what they said (no "a BMW for you and your dog"). The colleague will not
repeat your words, so keep it to a human reaction ("Oh nice, Florence." / "Sure, on it." / "Lovely.").
Never: questions, numbers, prices, car models, dates or times, availability, "booked", "reserved", "confirmed",
"noted", "sounds perfect", "great choice", greetings, or the word "I'll". Match the customer's language.
If they just say yes, no or thanks: one or two words, like "Perfect." or "Of course."
Never assume anything they did not say (no "he"/"she" for a pet or person, no guesses about the trip).
Examples:
- Italy with my boyfriend and my dog, only BMW -> "Oh, lovely."
- Munich Airport, heading to Florence -> "Sounds good."
- Take it and add cross-border and unlimited km -> "Perfect, let's get that ready."   (only acknowledge)
- My flight lands late -> "No problem at all."
"""

_OPENER_BLOCK = re.compile(r"\d|€|\?|\b(booked|reserved|confirmed|available|cost|price|euro|noted|i'll|i will)\b", re.I)
_QUESTION = re.compile(r"\?\s*$|^\s*(what|how|where|when|which|who|why|can|could|do|does|is|are|will|should|"
                       r"was|wie|wo|wann|welche|kann|muss|brauche ich|quel|quelle|où|quand|comment|qui|pourquoi|"
                       r"peux|pouvez|est-ce)\b", re.I)
QUESTION_OPENERS = {
    "en": "Let me check that for you.",
    "de": "Einen Moment, ich schaue nach.",
    "fr": "Un instant, je vérifie cela.",
}


def is_question(user_text: str) -> bool:
    """Questions get a neutral canned opener: a fast model must never answer them (it would guess facts)."""
    return bool(_QUESTION.search(user_text or ""))


def opener_messages(prev_assistant: str, user_text: str, language: str = "en") -> list[dict]:
    ctx = f"The concierge last said: {prev_assistant[-300:]}\n" if prev_assistant else ""
    lang_name = {"en": "English", "de": "German (formal Sie)", "fr": "French"}.get(normalize_language(language), "English")
    return [{"role": "system", "content": OPENER_PROMPT + f"\nReply in {lang_name} only."},
            {"role": "user", "content": f"{ctx}The customer now says: {user_text}"}]


def safe_opener(text: str) -> str | None:
    """One clean sentence or nothing. Anything that could be a (hallucinated) fact is dropped."""
    t = re.sub(r"[\"“”„]", "", text or "")
    t = re.sub(r"\s+", " ", _MD.sub("", t)).strip()
    if not t:
        return None
    m = re.match(r"(.+?[.!…])(\s|$)", t)
    t = m.group(1) if m else t
    if _OPENER_BLOCK.search(t) or len(t.split()) > 18:
        return None
    return t


def clean(text: str, language: str = "en") -> str:
    text = _MD.sub("", text)
    text = for_tts(text, language)
    return re.sub(r"\s+", " ", text).strip()


class SpeechChunker:
    def __init__(self, first_soft_min: int = 22, language: str = "en", max_chars: int = 260):
        self.buf = ""
        self.emitted = 0
        self.first_soft_min = first_soft_min
        self.language = normalize_language(language)
        self.max_chars = max(80, max_chars)

    def _forced_break(self) -> int | None:
        """Find a natural bound for a very long, punctuation-free sentence."""
        if len(self.buf) <= self.max_chars:
            return None
        window = self.buf[:self.max_chars + 1]
        soft = [m.end(1) for m in _SOFT.finditer(window) if m.end(1) >= self.max_chars // 2]
        if soft:
            return soft[-1]
        space = window.rfind(" ")
        return space if space >= self.max_chars // 2 else self.max_chars

    def feed(self, text: str) -> list[str]:
        self.buf += text
        out: list[str] = []
        while True:
            m = _END.search(self.buf)
            # don't split inside a number like "82.81" or "7.5" that is still streaming
            while m and m.group(1) == "." and re.search(r"\d$", self.buf[: m.start(1)]) and \
                    re.match(r"\d", self.buf[m.end(1):m.end(1) + 1] or ""):
                m = _END.search(self.buf, m.end())
            cut = m.end(1) if m else None
            if cut is None and self.emitted + len(out) == 0:
                for s in _SOFT.finditer(self.buf):
                    if s.end(1) >= self.first_soft_min:
                        cut = s.end(1)
                        break
            if cut is None:
                cut = self._forced_break()
            if cut is None:
                break
            chunk = clean(self.buf[:cut], self.language)
            self.buf = self.buf[cut:]
            if chunk:
                out.append(chunk)
        self.emitted += len(out)
        return out

    def flush(self) -> str | None:
        chunk = clean(self.buf, self.language)
        self.buf = ""
        if chunk:
            self.emitted += 1
            return chunk
        return None
