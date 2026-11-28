import asyncio

from app.config import Config
from app.context import ContextService
from app.llm import ScriptedLLM
from app.orchestrator import VoiceSession
from app.sixt import MockSixtBackend

DEMO_1 = "I'm going to Italy this weekend with my boyfriend and my dog. I only drive BMW. Find me something comfortable."
DEMO_2 = "Munich Airport, and we head to Florence"


def make_session(latency=0.0, llm=None, override="", confirm_mode="real_with_fallback", **cfg_kw):
    events: list[dict] = []

    async def send(ev):
        events.append(ev)

    cfg = Config(mock_latency=latency, context_mode="offline", confirm_mode=confirm_mode, **cfg_kw)
    backend = MockSixtBackend(latency=latency)
    s = VoiceSession(llm or ScriptedLLM(latency), backend, send, cfg,
                     context=ContextService(live=False, weather_override=override))
    return s, events


def run(coro):
    return asyncio.run(coro)


def spoken(events):
    return [e["text"] for e in events if e["type"] == "speech"]


async def say(s, events, text):
    events.clear()
    await s.start_turn(text)
    await s.wait_idle()
    return spoken(events)
