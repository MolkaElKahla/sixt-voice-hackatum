import asyncio, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import load_config
from app.llm import make_llm
from app.tools import TOOL_SCHEMAS
from app.prompt import build_system_prompt
from app.models import TripState
async def one(llm, model, tools):
    sys_p = build_system_prompt(TripState(), {"language":"en"}, {}, "Europe/Berlin")
    msgs=[{"role":"system","content":sys_p},{"role":"user","content":"Hi, I need a car for the weekend, I'm going to Florence."}]
    t=time.perf_counter(); first=None
    async for ev in llm.stream(msgs, tools if tools else [], model=model):
        if first is None: first=time.perf_counter()-t
    return first, time.perf_counter()-t
async def main():
    import dataclasses; cfg=dataclasses.replace(load_config(), llm_fallback_models=[]); llm=make_llm(cfg)
    for m in sys.argv[1:]:
        try:
            r=[await one(llm,m,TOOL_SCHEMAS) for _ in range(2)]
            print(f"{m:34s} first-token {r[0][0]:.1f}s/{r[1][0]:.1f}s  total {r[0][1]:.1f}s/{r[1][1]:.1f}s")
        except Exception as e: print(m, "ERR", str(e)[:120])
    await llm.close()
asyncio.run(main())
