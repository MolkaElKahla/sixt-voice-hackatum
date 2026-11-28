"""Live test: stream a sentence word by word (like STT partials) and show what the background listener
extracts BEFORE the customer finishes, then how fast the final turn answers.  python scripts/listen_test.py"""
import asyncio, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import load_config
from app.context import ContextService
from app.llm import make_llm
from app.orchestrator import VoiceSession
from app.sixt import make_backend

TEXT = sys.argv[1] if len(sys.argv) > 1 else ("I'm going to Florence this weekend from Munich Airport with my boyfriend and our dog, "
                                               "I only drive BMW and my budget is around three hundred euros")

async def main():
    cfg = load_config(); llm = make_llm(cfg)
    ev = []; t0 = time.perf_counter()
    async def send(e):
        ev.append((time.perf_counter() - t0, e))
        if e["type"] == "listening_update": print(f"  [{time.perf_counter()-t0:5.1f}s] LISTENER {e['fields']} model={e['model']} {e['ms']}ms working_on={e['working_on']}")
        if e["type"] in ("tool_call","tool_result"): print(f"  [{time.perf_counter()-t0:5.1f}s] {e['type']} {e['name']}")
        if e["type"] == "speech": print(f"  [{time.perf_counter()-t0:5.1f}s] SAY: {e.get('text')}")
    s = VoiceSession(llm, make_backend(cfg), send, cfg, context=ContextService(cfg), model=__import__("os").environ.get("M") or None)
    words = TEXT.split(); partial = ""
    for w in words:
        partial += (" " if partial else "") + w
        s.on_partial(partial)
        await asyncio.sleep(0.32)   # ~3 words/s
    spoken_end = time.perf_counter() - t0
    print(f"customer finished at {spoken_end:.1f}s; trip so far: {s.trip.draft_view()}")
    await s.start_turn(TEXT); tf = time.perf_counter()
    await s.wait_idle()
    print(f"final turn took {time.perf_counter()-tf:.1f}s; tools used: {[e['name'] for _,e in ev if e['type']=='tool_call']}")
    await s.close(); await llm.close()
asyncio.run(main())
