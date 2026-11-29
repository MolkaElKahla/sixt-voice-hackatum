"""Backend side of the next-gen frontend contract (weather push, checkout feedback)."""
import asyncio

from app.orchestrator import NARRATION
from helpers import DEMO_1, DEMO_2, make_session, run, say


def test_hello_pushes_real_munich_weather_when_available():
    async def go():
        s, ev = make_session()

        async def fake(name="Munich"):
            return {"weather_code": 61, "temperature_c": 8, "is_day": True, "location": name, "source": "open-meteo"}

        s.context.current_weather = fake
        await s.handle_message({"type": "hello"})
        await asyncio.sleep(0.05)
        w = next(e for e in ev if e["type"] == "munich_weather")["weather"]
        assert w["weather_code"] == 61 and w["location"] == "Munich"
    run(go())


def test_offline_mode_never_invents_current_weather():
    async def go():
        s, ev = make_session()  # offline context
        assert await s.context.current_weather("Munich") is None
        await s.handle_message({"type": "hello"})
        await asyncio.sleep(0.05)
        assert not any(e["type"] == "munich_weather" for e in ev)
    run(go())


def test_partially_applied_checkout_choice_is_reported_not_silently_dropped():
    async def go():
        s, ev = make_session()
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        ev.clear()
        await s.handle_message({"type": "configure_booking", "addons": ["Additional driver", "Unicorn rack"],
                                "user_requested": True})
        notice = [e for e in ev if e["type"] == "notice"]
        assert notice and "Unicorn rack" in notice[0]["message"]
        assert any(e["type"] == "booking_summary" for e in ev)  # the valid part still produced a SIXT summary
    run(go())


def test_narration_filter_handles_curly_apostrophes():
    assert NARRATION.search("Okay — I’ll check availability again so I can reserve it.")
    assert NARRATION.search("I'll save that now.")
    assert not NARRATION.search("I'll only show automatics.")
    assert not NARRATION.search("The BMW 520 Touring is 100 euros 87 in total.")
