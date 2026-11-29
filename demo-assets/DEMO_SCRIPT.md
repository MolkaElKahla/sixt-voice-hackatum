# Hey SIXT demo script (about 3 minutes)

Start (from `sixt-voice-backend`):
`WEATHER_OVERRIDE=sunny CONTEXT_MODE=live VOICE_ENGINE=browser .venv\Scripts\python.exe -m uvicorn app.server:app --port 8000`
- Live booking: http://localhost:8000/   - Full journey (deterministic, no LLM): http://localhost:8000/trip?demo=1
- Reset: "Reset demo" button, or http://localhost:8000/trip?demo=1&reset=1. Add `&speed=2` to shorten pauses.

1. Live (/) say: "I'm going to Italy next weekend with my boyfriend and my dog. I only drive BMW, something comfortable."
   Then: "Munich Airport, Friday the 4th of December at 10, back Sunday the 6th at 4 in the afternoon. We're driving to Florence."
   Expect: a short reaction/question, vehicle cards, winter-equipment heads-up, the convertible offered with its price difference.
   Say "Let's take the convertible with cross-border and unlimited kilometres." Review the summary, ONE click on Confirm, then "Open My journey".
2. Journey: Start check-in -> demo licence -> ID -> sign (each step opens the next by itself).
3. Start pickup inspection: tap the shutter 10 times (Space also works). Report appears.
4. Share location (or Use demo route) -> "Next: find your car with AR": distance falls 140 -> 0 m by itself, then the key opens.
5. Unlock vehicle -> concierge rain note -> Return -> return inspection (12 shutters) -> pre-existing vs new -> Finish journey.

Fallbacks: live LLM slow/down -> use /trip?demo=1 (no network except the car photo, which falls back to illustrations).
Location denied -> a labelled demo route is shown. Confirm falls back to a reservation flagged simulated.
