# Hey SIXT demo script (about 2 minutes)

## Start
From `sixt-voice-backend`:

`WEATHER_OVERRIDE=sunny CONTEXT_MODE=live VOICE_ENGINE=browser .venv\Scripts\python.exe -m uvicorn app.server:app --port 8000`

- Live booking: http://localhost:8000/
- Short journey: http://localhost:8000/trip?demo=1
- Reset: http://localhost:8000/trip?demo=1&reset=1
- Add `&speed=2` to shorten demo animation pauses.

## Live presentation

1. **Live voice booking (0:00–0:45).** Say: “I'm planning a sunny trip to Sicily with my boyfriend. We want to explore the coast, so I'd love something fun but still comfortable.” Let Hey SIXT ask a natural follow-up and gather any required pickup/return details. Show vehicle results and the booking summary. Click **Confirm** once.
2. **My journey (0:45–1:00).** Open My Journey. Show the reservation and the trip timeline.
3. **Proactive companion (1:00–1:15).** Show the traffic/weather pickup reminder. It is labelled simulated in demo mode.
4. **Find the branch (1:15–1:30).** Share location if the browser allows it, or use the labelled demo route.
5. **Find the car (1:30–1:48).** Start AR guidance. The simulated arrow advances from the parking entrance to the assigned spot automatically.
6. **Digital key (1:48–2:00).** Arrival opens the digital-key screen. Click Unlock and show the simulated phone-to-car connection.
7. **Return (optional extra 10–15 seconds).** Open Return, show the return time and departure estimate, then click Complete demo return to reach the final journey summary.

## Accuracy notes

- The voice booking uses the configured LLM and SIXT mode. Check `.env` before presenting; `LLM_MODE=mock` is a scripted test double, not the live conversational model.
- The demo reservation, parking assignment, AR route, digital key and traffic/weather reminder are simulations.
- This shortened demo intentionally excludes digital check-in, document upload, pickup inspection and return inspection.
- The digital key does not connect to SIXT vehicle-access hardware and the demo return does not modify a real reservation.
