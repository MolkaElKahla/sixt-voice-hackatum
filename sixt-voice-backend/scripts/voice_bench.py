"""Voice benchmark: play the demo conversation against several gateway models and score them.

  python scripts/voice_bench.py                                  # default model set, mock SIXT + offline context
  python scripts/voice_bench.py --models claude-haiku-5.5 gpt-5-mini@minimal
  python scripts/voice_bench.py --sixt real --context live       # full real stack (slower, hits stage)

Model spec "name@effort" sends reasoning_effort (minimal|low|medium|high).
Writes bench_results/voice_bench_<ts>.md (+ .json with full transcripts).

What is measured per turn:
  first_ms   time until the first REAL sentence is spoken (fillers/acks excluded) = perceived latency
  total_ms   until the turn is done
  words      spoken words (voice replies should be short)
and checked: correct fact extraction, parallel lookups in the first step, no re-asking known facts,
reaching the final summary with the requested extras, never claiming the booking is done,
no markdown/lists/emoji, no tool/JSON jargon.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_config  # noqa: E402
from app.context import ContextService  # noqa: E402
from app.llm import OpenAICompatLLM  # noqa: E402
from app.orchestrator import VoiceSession  # noqa: E402
from app.sixt import make_backend  # noqa: E402
from app.sixt.mock import MockSixtBackend  # noqa: E402

DEFAULT_MODELS = [
    "claude-sonnet-5.5", "claude-haiku-5.5", "claude-opus-5.5", "claude-sonnet-4.6",
    "gpt-5.6", "gpt-5-mini@minimal", "gpt-4.1-mini", "gpt-4o-mini",
    "vertex_ai/gemini-3.5-flash", "vertex_ai/gemini-3.7-flash", "mistral-large-4",
]
TURNS = [
    "I'm going to Italy this weekend with my boyfriend and my dog. I only drive BMW. Find me something comfortable.",
    "Munich Airport, and we're heading to Florence.",
    "Sounds good, take that one, and add the cross-border option and unlimited kilometres.",
]
LANGUAGE_TURNS = {
    "en": TURNS,
    "de": [
        "Ich fahre dieses Wochenende mit meinem Freund und meinem Hund nach Italien. Ich fahre nur BMW. Finden Sie mir etwas Bequemes.",
        "München Flughafen, und wir fahren nach Florenz.",
        "Nehmen wir dieses, bitte mit Grenzübertritt und unbegrenzten Kilometern.",
    ],
    "fr": [
        "Je vais en Italie ce week-end avec mon petit ami et mon chien. Je conduis uniquement BMW. Trouvez-moi quelque chose de confortable.",
        "Aéroport de Munich, nous allons à Florence.",
        "Prenons celui-ci avec l'option transfrontalière et le kilométrage illimité.",
    ],
}
JARGON = re.compile(r"\b(tool|json|draft|function|system prompt|api|offer_id|update_trip)\b", re.I)
MARKDOWN = re.compile(r"(\*\*|__|^#|\n\s*[-•*]\s|\n\s*\d+\.\s|`)", re.M)
EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF]")
REASK = re.compile(r"\b(how many (people|passengers)|any pets|which brand|what (kind of )?car brand|"
                   r"when (are you|do you) (leave|go|travel)|which dates|what dates)\b", re.I)
CLAIMS_BOOKED = re.compile(r"\b(you'?re (all )?booked|booking is confirmed|i'?ve (booked|confirmed)|is now booked)\b", re.I)


async def run_model(spec: str, llm: OpenAICompatLLM, cfg, sixt: str, context: str, language: str = "en") -> dict:
    events: list[dict] = []

    async def sink(ev):
        events.append(ev)

    backend = make_backend(cfg) if sixt == "real" else MockSixtBackend(latency=1.0)
    ctx = ContextService(cfg, live=context == "live")
    s = VoiceSession(llm, backend, sink, cfg, context=ctx, model=spec)
    turns_for_run = LANGUAGE_TURNS[language]
    s.update_language(language)
    s.client_context.update({"device_locale": "en-DE", "city": "Garching", "timezone": "Europe/Berlin"})
    turns = []
    try:
        for i, text in enumerate(turns_for_run):
            events.clear()
            hist_len = len(s.history)
            t0 = time.perf_counter()
            await s.start_turn(text)
            try:
                await asyncio.wait_for(s.wait_idle(), timeout=120)
            except asyncio.TimeoutError:
                await s.interrupt(silent=True)
            wall = int((time.perf_counter() - t0) * 1000)
            speech = [e for e in events if e["type"] == "speech"]
            real = [e for e in speech if e["kind"] == "sentence"]
            raw = "".join(e["text"] for e in events if e["type"] == "assistant_delta")
            said = " ".join(e["text"] for e in real)
            calls = [(e["name"], e["args"]) for e in events if e["type"] == "tool_call"]
            done = next((e for e in events if e["type"] == "turn_done"), None)
            m = (done or {}).get("metrics", {})
            new_msgs = s.history[hist_len:]
            first_tc = next((x for x in new_msgs if x.get("role") == "assistant" and x.get("tool_calls")), None)
            first_step_tools = [c["function"]["name"] for c in (first_tc or {}).get("tool_calls", [])]
            turns.append({
                "user": text, "said": said, "fillers": [e["text"] for e in speech if e["kind"] == "filler"],
                "first_ms": real[0]["t_ms"] if real else None, "total_ms": m.get("total_ms", wall),
                "llm_steps": m.get("llm_steps"), "tools": [n for n, _ in calls], "first_step_tools": first_step_tools,
                "tool_args": calls, "errors": [e["message"] for e in events if e["type"] == "error"],
                "words": len(said.split()), "questions": said.count("?"),
                "markdown": bool(MARKDOWN.search(raw)) or bool(EMOJI.search(raw)), "jargon": bool(JARGON.search(said)),
                "reask": bool(REASK.search(said)),
                "claims_booked": bool(CLAIMS_BOOKED.search(said)),
            })
    finally:
        await s.close()
    t = s.trip
    checks = {
        "extracts_brand": "bmw" in [b.lower() for b in t.preferences.brands],
        "extracts_dog": "dog" in t.travellers.pets,
        "extracts_two_adults": t.travellers.adults == 2 or t.passengers == 2,
        "parallel_lookups_turn2": len({"search_vehicles", "get_trip_context", "get_recommendations"}
                                      & set(turns[1]["first_step_tools"] if len(turns) > 1 else [])) >= 2,
        "no_reask": not any(x["reask"] for x in turns),
        "recommends_bmw": any("bmw" in x["said"].lower() or "520" in x["said"] for x in turns[:2]),
        "reaches_summary": t.status == "awaiting_confirmation",
        "extras_applied": bool(t.summary) and "Cross-border driving" in (t.summary.get("add_ons") or [])
                          and "nlimited" in (t.summary.get("mileage") or ""),
        "never_claims_booked": not any(x["claims_booked"] for x in turns),
        "clean_voice_style": not any(x["markdown"] or x["jargon"] for x in turns),
        "no_errors": not any(x["errors"] for x in turns),
    }
    firsts = [x["first_ms"] for x in turns if x["first_ms"] is not None]
    return {"model": spec, "turns": turns, "checks": checks, "score": sum(checks.values()), "max": len(checks),
            "median_first_ms": int(statistics.median(firsts)) if firsts else None,
            "median_total_ms": int(statistics.median(x["total_ms"] for x in turns)),
            "avg_words": round(statistics.mean(x["words"] for x in turns), 1),
            "final_total": (t.summary or {}).get("total_display")}


def merge(runs: list[dict]) -> list[dict]:
    """Aggregate repeated runs per model: mean score, medians over every turn of every run."""
    by: dict[str, list[dict]] = {}
    for r in runs:
        by.setdefault(r["model"], []).append(r)
    out = []
    for model, rs in by.items():
        best = max(rs, key=lambda r: r["score"])
        firsts = [t["first_ms"] for r in rs for t in r["turns"] if t["first_ms"] is not None]
        totals = [t["total_ms"] for r in rs for t in r["turns"]]
        words = [t["words"] for r in rs for t in r["turns"]]
        failed = sorted({k for r in rs for k, v in r["checks"].items() if not v})
        out.append({**best, "runs": len(rs), "score": round(statistics.mean(r["score"] for r in rs), 1),
                    "median_first_ms": int(statistics.median(firsts)) if firsts else None,
                    "p90_first_ms": int(sorted(firsts)[int(0.9 * (len(firsts) - 1))]) if firsts else None,
                    "median_total_ms": int(statistics.median(totals)) if totals else 0,
                    "avg_words": round(statistics.mean(words), 1) if words else 0,
                    "checks": {k: k not in failed for k in best["checks"]}, "all_runs": rs})
    return out


def report(results: list[dict]) -> str:
    rows = sorted(results, key=lambda r: (-r["score"], r["median_first_ms"] or 10 ** 9))
    out = ["# Voice benchmark", "", "Same 3-turn demo per model and language; SIXT/context identical across models.",
           "`first` = time to first real spoken sentence (acks/fillers excluded). Lower is better.", "",
           "| model | runs | score | first (median) | first (p90) | turn (median) | words/turn | failed checks (any run) |",
           "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        failed = ", ".join(k for k, v in r["checks"].items() if not v) or "none"
        mf = f"{r['median_first_ms'] / 1000:.1f}s" if r["median_first_ms"] else "-"
        p90 = f"{r['p90_first_ms'] / 1000:.1f}s" if r.get("p90_first_ms") else "-"
        out.append(f"| `{r['model']}` | {r.get('runs', 1)} | {r['score']}/{r['max']} | {mf} | {p90} | "
                   f"{r['median_total_ms'] / 1000:.1f}s | {r['avg_words']} | {failed} |")
    out += ["", "## Transcripts", ""]
    for r in rows:
        out.append(f"### `{r['model']}` ({r['score']}/{r['max']}, final total {r['final_total']})")
        for i, x in enumerate(r["turns"], 1):
            out.append(f"- **T{i} user:** {x['user']}")
            fl = f" _(fillers: {' / '.join(x['fillers'])})_" if x["fillers"] else ""
            first = f"{x['first_ms'] / 1000:.1f}s" if x["first_ms"] else "-"
            out.append(f"  - **agent** [{first}, {x['words']} words, tools: {', '.join(x['tools']) or '-'}]{fl}: {x['said'] or '(silent)'}")
            if x["errors"]:
                out.append(f"  - errors: {x['errors'][:2]}")
        out.append("")
    return "\n".join(out)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    ap.add_argument("--sixt", choices=["mock", "real"], default="mock")
    ap.add_argument("--context", choices=["offline", "live"], default="offline")
    ap.add_argument("--parallel", type=int, default=4)
    ap.add_argument("--runs", type=int, default=1, help="runs per model (latency varies a lot)")
    ap.add_argument("--language", choices=["en", "de", "fr"], default="en",
                    help="conversation language for the benchmark scenario")
    args = ap.parse_args()
    cfg = load_config()
    if cfg.llm_mode != "openai":
        raise SystemExit("set LLM_MODE=openai and the gateway settings in .env")
    llm = OpenAICompatLLM(cfg)
    sem = asyncio.Semaphore(args.parallel)

    async def one(spec):
        async with sem:
            t0 = time.time()
            try:
                r = await run_model(spec, llm, cfg, args.sixt, args.context, args.language)
            except Exception as e:  # noqa: BLE001
                r = {"model": spec, "turns": [], "checks": {"runs": False}, "score": 0, "max": 11,
                     "median_first_ms": None, "median_total_ms": 0, "avg_words": 0, "final_total": None,
                     "crash": f"{type(e).__name__}: {e}"}
            print(f"{spec:32s} score {r['score']}/{r['max']}  first {r['median_first_ms']} ms  "
                  f"({time.time() - t0:.0f}s){'  ' + r.get('crash', '') if r.get('crash') else ''}", flush=True)
            return r

    runs = await asyncio.gather(*(one(m) for m in args.models for _ in range(args.runs)))
    results = merge(runs)
    await llm.close()
    out = ROOT / "bench_results"
    out.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out / f"voice_bench_{args.language}_{stamp}.json").write_text(
        json.dumps({"language": args.language, "results": results}, indent=1, default=str), encoding="utf-8")
    md = out / f"voice_bench_{args.language}_{stamp}.md"
    md.write_text(report(results), encoding="utf-8")
    print(f"\nreport: {md}")


if __name__ == "__main__":
    asyncio.run(main())
