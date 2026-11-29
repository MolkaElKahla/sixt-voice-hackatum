"""Time-to-first-token / total time per gateway model, with the REAL system prompt and tool schemas.

    python scripts/ttft.py claude-sonnet-5.5 claude-opus-5.5 gpt-5.6@low --runs 3

Two cases per model:
  chat  a personal remark (should be answered in words, no tool call)
  tool  a complete booking request (should call update_trip + lookups in the SAME step)
The gateway caches identical requests (a repeat answers in ~0.2 s), so every run carries a unique nonce in the
system prompt: the numbers below are real model latency. Fallback models are disabled: a model that errors is
reported as an error, never silently replaced.
"""
import argparse
import asyncio
import dataclasses
import statistics
import sys
import uuid
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import load_config  # noqa: E402
from app.llm import make_llm  # noqa: E402
from app.models import TripState  # noqa: E402
from app.prompt import build_system_prompt  # noqa: E402
from app.tools import TOOL_SCHEMAS  # noqa: E402

CASES = {
    "chat": "I'm going to Sicily with my boyfriend. We haven't been on holiday in years!",
    "tool": "I need a BMW for two people at Munich Airport, this Friday at 10 am until Sunday at 6 pm, going to Italy.",
}


async def one(llm, model: str, case: str) -> dict:
    sys_p = build_system_prompt(TripState(), {"language": "en"}, {}, "Europe/Berlin") + f"\n(session {uuid.uuid4().hex})"
    msgs = [{"role": "system", "content": sys_p}, {"role": "user", "content": CASES[case]}]
    t0 = time.perf_counter()
    first = None
    text, tools = "", []
    async for ev in llm.stream(msgs, TOOL_SCHEMAS, model=model):
        if first is None:
            first = time.perf_counter() - t0
        if ev.kind == "text":
            text += ev.text
        else:
            tools = [c["name"] for c in ev.tool_calls]
    return {"first": first, "total": time.perf_counter() - t0, "words": len(text.split()), "tools": tools, "text": text}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    cfg = dataclasses.replace(load_config(), llm_fallback_models=[])
    llm = make_llm(cfg)
    print(f"{'model':32s} {'case':5s} {'first (median/max)':20s} {'total (median)':15s} words  tools")
    for m in a.models:
        for case in CASES:
            try:
                rs = [await one(llm, m, case) for _ in range(a.runs)]
            except Exception as e:  # noqa: BLE001
                print(f"{m:32s} {case:5s} ERR {str(e)[:110]}")
                break
            f = [r["first"] for r in rs]
            print(f"{m:32s} {case:5s} {statistics.median(f):5.1f}s / {max(f):5.1f}s       "
                  f"{statistics.median(r['total'] for r in rs):5.1f}s        "
                  f"{int(statistics.median(r['words'] for r in rs)):4d}   {','.join(rs[-1]['tools']) or '-'}")
    await llm.close()


if __name__ == "__main__":
    asyncio.run(main())
