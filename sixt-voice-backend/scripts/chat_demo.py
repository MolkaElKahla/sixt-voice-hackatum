"""Live multi-turn demo to judge tone: python scripts/chat_demo.py "turn 1" "turn 2" ..."""
import asyncio, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import load_config
from app.context import ContextService
from app.llm import make_llm
from app.orchestrator import VoiceSession
from app.sixt import make_backend

async def main():
    cfg = load_config(); llm = make_llm(cfg); ev = []
    async def send(e): ev.append(e)
    import os
    s = VoiceSession(llm, make_backend(cfg), send, cfg, context=ContextService(cfg), model=os.environ.get('M') or None)
    for turn in sys.argv[1:]:
        ev.clear(); print(f"\nYOU: {turn}")
        await s.start_turn(turn); await s.wait_idle()
        for e in ev:
            if e["type"] == "speech": print("  SIXT:", e["text"])
            if e["type"] == "tool_call": print("   [tool]", e["name"], str(e.get("args"))[:110])
            if e["type"] == "guard": print("   [GUARD]", e["guard"], e["detail"])
            if e["type"] == "turn_done":
                m = e["metrics"]; print(f"   [{m.get('first_sentence_ms')}ms to first real sentence, {m.get('total_ms')}ms total, {m.get('steps')} steps]")
    print("\nTRIP extras:", s.trip.extras, "| config:", s.trip.booking_config)
    await s.close(); await llm.close()
asyncio.run(main())
