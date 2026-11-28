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

_END = re.compile(r'([.!?…]+["”)\]]?)(\s+)')
_SOFT = re.compile(r'([,;:—–])(\s+)')
_MD = re.compile(r"[*_`#]+")
_URL = re.compile(r"https?://\S+|www\.\S+")
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]+")
_BULLET = re.compile(r"(^|\s)[-•]\s+")

_MONEY = [
    re.compile(r"€\s?(\d+(?:[.,]\d{1,2})?)"),
    re.compile(r"(\d+(?:[.,]\d{1,2})?)\s?(?:EUR\b|€|euros?\b)", re.I),
]
_UNITS = [
    (re.compile(r"(\d)\s?km/h\b"), r"\1 kilometres per hour"),
    (re.compile(r"(\d)\s?km\b"), r"\1 kilometres"),
    (re.compile(r"(\d)\s?m\b(?![a-z])"), r"\1 metres"),
    (re.compile(r"(\d)\s?h\b"), r"\1 hours"),
    (re.compile(r"(\d)\s?min\b"), r"\1 minutes"),
    (re.compile(r"(\d)\s?°\s?C\b"), r"\1 degrees"),
    (re.compile(r"(\d)\s?(?:C|°)(?=[\s.,!?]|$)"), r"\1 degrees"),
]
_WORDS = [
    (re.compile(r"\be\.g\.", re.I), "for example"),
    (re.compile(r"\bi\.e\.", re.I), "that is"),
    (re.compile(r"\bapprox\.", re.I), "about"),
    (re.compile(r"\bvs\.?(?=\s)", re.I), "versus"),
    (re.compile(r"\s&\s"), " and "),
    (re.compile(r"\bkm\b"), "kilometres"),
    (re.compile(r"(?<=[a-z])/(?=[a-z])", re.I), " or "),
]
_LONG_NUMBER = re.compile(r"\b(?:SIM-)?(\d{7,})\b")


def _money(m: re.Match) -> str:
    raw = m.group(1).replace(",", ".")
    if "." in raw:
        euros, cents = raw.split(".")
        cents = (cents + "0")[:2]
        if int(cents) == 0:
            return f"{int(euros)} euros"
        return f"{int(euros)} euros {int(cents)}"
    return f"{int(raw)} euros"


def for_tts(text: str) -> str:
    t = _URL.sub("", text)
    t = _EMOJI.sub("", t)
    t = _BULLET.sub(r"\1", t)
    for rx in _MONEY:
        t = rx.sub(_money, t)
    for rx, rep in _UNITS:
        t = rx.sub(rep, t)
    for rx, rep in _WORDS:
        t = rx.sub(rep, t)
    t = _LONG_NUMBER.sub(lambda m: " ".join(m.group(1)), t)
    return t


OPENER_PROMPT = """You are the voice of a premium, discreet SIXT concierge. The customer just spoke; a colleague
will answer them in detail right after you. Say only the first few words a great human concierge would say
while they start working: ONE short spoken sentence, 3 to 10 words, warm and natural.
Pick up the one or two details that matter most to the customer, don't repeat everything they said.
Never: questions, numbers, prices, car models, dates or times, availability, "booked", "reserved", "confirmed",
"noted", "sounds perfect", "great choice", greetings, or the word "I'll". Match the customer's language.
If they just say yes, no or thanks: one or two words, like "Perfect." or "Of course."
Examples:
- Italy with my boyfriend and my dog, only BMW -> "Lovely, a comfortable BMW with room for the dog."
- Munich Airport, heading to Florence -> "Florence, beautiful choice."
- Take it and add cross-border and unlimited km -> "Perfect, let's get that ready."   (only acknowledge)
- My flight lands late -> "No problem at all."
"""

_OPENER_BLOCK = re.compile(r"\d|€|\?|\b(booked|reserved|confirmed|available|cost|price|euro|noted|i'll|i will)\b", re.I)
_QUESTION = re.compile(r"\?\s*$|^\s*(what|how|where|when|which|who|why|can|could|do|does|is|are|will|should|"
                       r"was|wie|was|wo|wann|welche|kann|muss|brauche ich)\b", re.I)
QUESTION_OPENERS = {"en": "Let me check that for you.", "de": "Einen Moment, ich schaue nach."}


def is_question(user_text: str) -> bool:
    """Questions get a neutral canned opener: a fast model must never answer them (it would guess facts)."""
    return bool(_QUESTION.search(user_text or ""))


def opener_messages(prev_assistant: str, user_text: str) -> list[dict]:
    ctx = f"The concierge last said: {prev_assistant[-300:]}\n" if prev_assistant else ""
    return [{"role": "system", "content": OPENER_PROMPT},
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


def clean(text: str) -> str:
    text = _MD.sub("", text)
    text = for_tts(text)
    return re.sub(r"\s+", " ", text).strip()


class SpeechChunker:
    def __init__(self, first_soft_min: int = 22):
        self.buf = ""
        self.emitted = 0
        self.first_soft_min = first_soft_min

    def feed(self, text: str) -> list[str]:
        self.buf += text
        out: list[str] = []
        while True:
            m = _END.search(self.buf)
            # don't split inside a number like "82.81" or "7.5" that is still streaming
            while m and m.group(1) == "." and re.search(r"\d$", self.buf[: m.start(1)]) and \
                    re.match(r"\d", self.buf[m.end(1):m.end(1) + 1] or ""):
                m = _END.search(self.buf, m.end())
            if m is None and self.emitted + len(out) == 0:
                for s in _SOFT.finditer(self.buf):
                    if s.end(1) >= self.first_soft_min:
                        m = s
                        break
            if m is None:
                break
            chunk = clean(self.buf[: m.end(1)])
            self.buf = self.buf[m.end():]
            if chunk:
                out.append(chunk)
        self.emitted += len(out)
        return out

    def flush(self) -> str | None:
        chunk = clean(self.buf)
        self.buf = ""
        if chunk:
            self.emitted += 1
            return chunk
        return None
