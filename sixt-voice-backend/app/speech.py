"""Turns a token stream into TTS-sized chunks.

The first chunk of a turn may break at a comma/dash once it is long enough, so
the voice starts talking as early as possible. After that we only break at
sentence ends, which keeps prosody natural.
"""
from __future__ import annotations

import re

_END = re.compile(r'([.!?…]+["”)\]]?)(\s+)')
_SOFT = re.compile(r'([,;:—–])(\s+)')
_MD = re.compile(r"[*_`#]+")


def clean(text: str) -> str:
    text = _MD.sub("", text)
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
