"""Reproducible voice audition: the SAME sentences rendered by every available voice, as real audio files.

    python scripts/voice_audition.py                      # all candidates that work with your keys/network
    python scripts/voice_audition.py --lang de            # German / French samples (en default)
    python scripts/voice_audition.py --only edge:en-US-AvaMultilingualNeural live:cedar

Output: bench_results/voice_audition/<lang>/<voice>/<sample>.(mp3|wav), metrics.json and index.html (open it in a
browser: one row per sample, one player per voice, so you can A/B by ear). Pick the voice you like and set it with
TTS_EDGE_VOICE (server TTS) or OPENAI_LIVE_VOICE (OpenAI Live); the choice is read when a session starts.

Candidates
  edge:<voice>         Microsoft neural voices through edge-tts (free, no key).
  live:marin / live:cedar
                       OpenAI Live native voices (gpt-live-1.1 over its WebSocket transport). Needs OPENAI_API_KEY with
                       credits. Not available => reported as SKIPPED with the API's reason, never faked.
  eleven:<voice_id>    ElevenLabs, only with ELEVENLABS_API_KEY + quota. Same rule: skipped when it cannot run.

Metrics are objective proxies (speaking rate, pause share) from word timings / audio energy. They do NOT replace
listening: expressiveness and warmth are for your ears.
"""
from __future__ import annotations

import argparse
import array
import asyncio
import base64
import html
import json
import os
import sys
import time
import uuid
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:  # optional
    pass

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "bench_results" / "voice_audition"

SAMPLES = {
    "en": {
        "1_greeting": "Hi there, this is Hey SIXT. Tell me a little about your trip, and I'll take care of the rest.",
        "2_excited_holiday": "Sicily! That's a trip I'd happily make myself. Are you planning to drive along the coast, or stay around one area?",
        "3_reassuring": "That's completely normal, and honestly this is one of the gentler ways into the Alps. Mostly motorway, and I'll tell you if the weather turns.",
        "4_recommendation": "Given what you've told me, I'd lean towards the Touring. You've got luggage and a fairly long drive ahead. It costs a little more, but I think you'd appreciate the extra space.",
        "5_price": "That comes to about 124 euros for the weekend, with 900 kilometres included. You pay at pickup, nothing is charged now.",
        "6_travel_warning": "Heads-up: there's snow forecast over the Brenner pass on Friday morning, so ask the counter to make sure the car is on winter tyres.",
    },
    "de": {
        "1_greeting": "Hallo, hier ist Hey SIXT. Erzählen Sie mir kurz von Ihrer Reise, den Rest übernehme ich.",
        "2_excited_holiday": "Sizilien! Da wäre ich selbst gern dabei. Möchten Sie die Küste entlangfahren oder eher an einem Ort bleiben?",
        "3_reassuring": "Das ist ganz normal, und diese Strecke ist eine der entspannteren Arten, in die Alpen zu fahren. Fast nur Autobahn, und ich sage Ihnen Bescheid, wenn das Wetter umschlägt.",
        "4_recommendation": "Nach allem, was Sie mir erzählt haben, würde ich den Touring nehmen. Sie haben Gepäck und eine lange Fahrt vor sich. Er kostet etwas mehr, aber den zusätzlichen Platz werden Sie schätzen.",
        "5_price": "Das macht etwa 124 Euro für das Wochenende, mit 900 Kilometern inklusive. Sie zahlen bei der Abholung, jetzt wird nichts belastet.",
        "6_travel_warning": "Kleiner Hinweis: Am Freitagmorgen ist Schnee am Brennerpass angesagt. Fragen Sie am Schalter nach Winterreifen.",
    },
    "fr": {
        "1_greeting": "Bonjour, ici Hey SIXT. Parlez-moi un peu de votre voyage, je m'occupe du reste.",
        "2_excited_holiday": "La Sicile ! J'irais volontiers avec vous. Vous comptez longer la côte, ou plutôt rester dans une région ?",
        "3_reassuring": "C'est tout à fait normal, et c'est l'une des façons les plus douces d'entrer dans les Alpes. Surtout de l'autoroute, et je vous préviens si la météo change.",
        "4_recommendation": "Vu ce que vous m'avez dit, je prendrais le Touring. Vous avez des bagages et un long trajet. Il coûte un peu plus, mais vous apprécierez la place en plus.",
        "5_price": "Cela fait environ 124 euros pour le week-end, avec 900 kilomètres inclus. Vous payez à la prise en charge, rien n'est débité maintenant.",
        "6_travel_warning": "Petit avertissement : de la neige est prévue sur le col du Brenner vendredi matin, demandez des pneus hiver au comptoir.",
    },
}

DEFAULT_CANDIDATES = [
    "edge:en-US-AvaMultilingualNeural", "edge:en-US-EmmaMultilingualNeural", "edge:en-US-AvaNeural",
    "edge:en-US-JennyNeural", "edge:en-GB-SoniaNeural", "edge:en-US-AndrewMultilingualNeural",
    "live:marin", "live:cedar", "eleven:env",
]
VOICE_DIRECTION = (
    "Speak like a warm, confident, naturally expressive personal concierge. Relaxed conversational pacing, subtle "
    "emotional variation, natural pauses, clear pronunciation, gentle enthusiasm when appropriate and reassurance when "
    "needed. Avoid exaggerated acting, robotic cadence and repetitive customer-service delivery."
)


class Skipped(Exception):
    pass


# ----------------------------------------------------------------------------------------------- providers
async def render_edge(voice: str, text: str, out: Path) -> dict:
    import edge_tts

    rate = os.getenv("TTS_EDGE_RATE", "-4%")
    pitch = os.getenv("TTS_EDGE_PITCH", "+0Hz")
    comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    audio, words = bytearray(), []
    t0, first = time.perf_counter(), None
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            first = first or time.perf_counter() - t0
            audio += chunk["data"]
        elif chunk["type"] == "WordBoundary":
            words.append((chunk["offset"] / 1e7, (chunk["offset"] + chunk["duration"]) / 1e7))
    out = out.with_suffix(".mp3")
    out.write_bytes(bytes(audio))
    return {"file": out.name, "ttfb_s": round(first or 0, 2), **word_metrics(words)}


def word_metrics(words: list[tuple[float, float]]) -> dict:
    if not words:
        return {}
    span = words[-1][1] - words[0][0]
    gaps = [b[0] - a[1] for a, b in zip(words, words[1:])]
    pauses = [g for g in gaps if g > 0.25]
    return {"duration_s": round(words[-1][1], 2), "words_per_s": round(len(words) / max(span, 0.01), 2),
            "pauses_gt_250ms": len(pauses), "pause_share": round(sum(pauses) / max(span, 0.01), 3)}


def pcm_metrics(pcm: bytes, rate: int = 24000) -> dict:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if not samples:
        return {}
    win = rate // 50  # 20 ms windows
    quiet = total = 0
    for i in range(0, len(samples) - win, win):
        seg = samples[i:i + win]
        rms = (sum(x * x for x in seg) / win) ** 0.5
        total += 1
        quiet += rms < 350
    return {"duration_s": round(len(samples) / rate, 2), "silence_share": round(quiet / max(total, 1), 3)}


async def render_live(voice: str, text: str, out: Path) -> dict:
    """gpt-live-1.1 over its WebSocket transport: the model reads the sentence in the given native voice."""
    import websockets

    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        raise Skipped("OPENAI_API_KEY is not set")
    model = os.getenv("OPENAI_LIVE_MODEL", "gpt-live-1.1")
    pcm, idle_deadline = bytearray(), None
    async with websockets.connect("wss://api.openai.com/v1/live/sessions",
                                  additional_headers={"Authorization": f"Bearer {key}"}, max_size=None) as ws:
        await ws.send(json.dumps({"type": "session.start", "session": {
            "model": model,
            "instructions": "You are a voice. Read aloud exactly the text you are given, nothing before or after. "
                            + VOICE_DIRECTION,
            "audio": {"format": {"type": "audio/pcm", "rate": 24000}, "output": {"voice": voice}},
        }}))
        sent, t0, first = False, time.perf_counter(), None
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=3.0 if pcm else 15.0)
            except asyncio.TimeoutError:
                if pcm or sent:
                    break
                continue
            m = json.loads(raw)
            t = m.get("type")
            if t == "error":
                err = m.get("error") or {}
                raise Skipped(f"{err.get('code') or err.get('type')}: {str(err.get('message'))[:140]}")
            if t == "session.started" and not sent:
                sent = True
                await ws.send(json.dumps({"type": "session.instructions.append", "event_id": uuid.uuid4().hex,
                                          "delegation_id": None,
                                          "content": f"Read the following exactly, without an introduction or explanation: <say>{text}</say>"}))
            if t == "session.output_audio.delta":
                first = first or time.perf_counter() - t0
                pcm += base64.b64decode(m["delta"])
        try:
            await ws.send(json.dumps({"type": "session.close"}))
        except Exception:  # noqa: BLE001
            pass
    if not pcm:
        raise Skipped("no audio returned")
    out = out.with_suffix(".wav")
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(bytes(pcm))
    return {"file": out.name, "ttfb_s": round(first or 0, 2), **pcm_metrics(bytes(pcm))}


async def render_eleven(voice_id: str, text: str, out: Path, lang: str) -> dict:
    import httpx

    key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    vid = os.getenv("ELEVENLABS_VOICE_ID", "").strip() if voice_id == "env" else voice_id
    if not key or not vid:
        raise Skipped("ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID not set")
    model = os.getenv("ELEVENLABS_TTS_MODEL", "eleven_flash_v2_5")
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"https://api.elevenlabs.io/v1/text-to-speech/{vid}?output_format=mp3_44100_64",
                              headers={"xi-api-key": key},
                              json={"text": text, "model_id": model, "language_code": lang})
    if r.status_code >= 400:
        try:
            d = r.json().get("detail") or {}
            why = f"{d.get('code') or r.status_code}: {str(d.get('message'))[:140]}"
        except ValueError:
            why = f"HTTP {r.status_code}"
        raise Skipped(why)
    out = out.with_suffix(".mp3")
    out.write_bytes(r.content)
    return {"file": out.name}


async def render(candidate: str, text: str, out: Path, lang: str) -> dict:
    kind, _, name = candidate.partition(":")
    if kind == "edge":
        return await render_edge(name, text, out)
    if kind == "live":
        return await render_live(name, text, out)
    if kind == "eleven":
        return await render_eleven(name, text, out, lang)
    raise Skipped(f"unknown candidate {candidate}")


# ----------------------------------------------------------------------------------------------- report
def write_index(base: Path, lang: str, results: dict) -> Path:
    cands = list(results)
    rows = []
    for sid, text in SAMPLES[lang].items():
        cells = []
        for c in cands:
            r = results[c].get(sid, {})
            if r.get("file"):
                m = " &middot; ".join(f"{k.replace('_', ' ')} {v}" for k, v in r.items() if k not in ("file",) and v not in (None, ""))
                cells.append(f"<td><audio controls preload='none' src='{html.escape(c.replace(':', '_'))}/{html.escape(r['file'])}'></audio><small>{m}</small></td>")
            else:
                cells.append(f"<td><em>skipped</em><small>{html.escape(str(r.get('skipped', '')))}</small></td>")
        rows.append(f"<tr><th>{html.escape(sid.split('_', 1)[1].replace('_', ' '))}<small>{html.escape(text)}</small></th>{''.join(cells)}</tr>")
    page = f"""<!doctype html><meta charset="utf-8"><title>Hey SIXT voice audition ({lang})</title>
<style>body{{font:14px system-ui;margin:24px;background:#111;color:#eee}}table{{border-collapse:collapse}}
th,td{{border:1px solid #333;padding:10px;vertical-align:top}}th{{text-align:left;max-width:340px}}small{{display:block;color:#999;margin-top:6px;max-width:300px}}
audio{{width:260px}}</style><h1>Hey SIXT voice audition ({lang})</h1>
<p>Same sentences, every voice. Listen, then set <code>TTS_EDGE_VOICE</code> (server voice) or <code>OPENAI_LIVE_VOICE</code> (OpenAI Live).</p>
<table><tr><th>sample</th>{''.join(f'<th>{html.escape(c)}</th>' for c in cands)}</tr>{''.join(rows)}</table>"""
    p = base / "index.html"
    p.write_text(page, encoding="utf-8")
    return p


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", choices=sorted(SAMPLES), default="en")
    ap.add_argument("--only", nargs="*", help="candidate ids, e.g. edge:en-US-AvaMultilingualNeural live:cedar")
    a = ap.parse_args()
    base = OUT / a.lang
    base.mkdir(parents=True, exist_ok=True)
    cands = a.only or DEFAULT_CANDIDATES
    results: dict[str, dict] = {}
    for c in cands:
        d = base / c.replace(":", "_")
        d.mkdir(exist_ok=True)
        results[c] = {}
        for sid, text in SAMPLES[a.lang].items():
            try:
                results[c][sid] = await render(c, text, d / sid, a.lang)
            except Skipped as e:
                results[c][sid] = {"skipped": str(e)}
                print(f"  SKIPPED {c}: {e}")
                for rest in SAMPLES[a.lang]:  # the same reason applies to every sample: do not hammer the API
                    results[c].setdefault(rest, {"skipped": str(e)})
                break
            except Exception as e:  # noqa: BLE001
                results[c][sid] = {"skipped": f"{type(e).__name__}: {str(e)[:120]}"}
                print(f"  FAILED {c}/{sid}: {type(e).__name__}: {str(e)[:120]}")
        ok = [r for r in results[c].values() if r.get("file")]
        if ok:
            wps = [r["words_per_s"] for r in ok if "words_per_s" in r]
            print(f"  {c:42s} {len(ok)}/{len(SAMPLES[a.lang])} rendered" + (f", {sum(wps) / len(wps):.2f} words/s" if wps else ""))
    (base / "metrics.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    page = write_index(base, a.lang, results)
    print(f"\nopen: {page}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
