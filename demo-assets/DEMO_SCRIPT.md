# Hey SIXT demo script (about 2.5 minutes)

## Start
From `sixt-voice-backend`:

```
.venv\Scripts\python.exe -m uvicorn app.server:app --port 8000
```

`.env` decides the voice and the model (see `.env.example`):

| What you want | Settings |
|---|---|
| Works today, no OpenAI credits (neural server voice) | `VOICE_ENGINE=browser`, `TTS_PROVIDER=edge` |
| OpenAI Live voice (needs API credits) | `VOICE_ENGINE=live`, `OPENAI_API_KEY=...`, `OPENAI_LIVE_VOICE=marin` or `cedar` |
| Real SIXT inventory, prices and booking | `MCP_MODE=real` |
| Real weather and routes | `CONTEXT_MODE=live` |

Use Chrome or Edge, allow the microphone, and open:

- Live booking: http://localhost:8000/
- Short journey (no booking needed): http://localhost:8000/trip?demo=1
- Reset: http://localhost:8000/trip?demo=1&reset=1
- Add `&speed=2` to shorten demo animation pauses.

## Live presentation

1. **Live voice conversation and booking (0:00–1:00).** Just talk, like to a person, for example: "I'm planning a trip to Sicily with my boyfriend." Let Hey SIXT react and ask its one curious question, answer it ("we want to explore the coast, we both love BMWs and prefer automatic"), then give pickup and dates when it bridges to them. Show the recommendation and the booking summary. Click **Confirm** once; nothing is booked until you do.
2. **Journey dashboard (1:00–1:10).** Open My Journey: reservation, trip timeline, premium dashboard.
3. **Proactive companion (1:10–1:20).** The traffic/weather reminder appears by itself (labelled simulated in demo mode).
4. **Share location and route (1:20–1:35).** Share location (or use the labelled demo route). The route to the SIXT branch and the simulated parking assignment appear.
5. **AR guidance (1:35–1:55).** A few seconds later the orange AR arrow starts by itself and walks you to the assigned spot. No button needed.
6. **Digital key (1:55–2:15).** Arrival opens the digital key on its own. Tap **Unlock** and watch the simulated phone-to-car connection and unlock.
7. **During the trip (2:15–2:20).** The travel companion posts its route-weather note.
8. **Return and thank-you (2:20–2:30).** Open Return, show the return time and departure estimate, click **Complete demo return**. Hey SIXT thanks you personally for the trip.

## Accuracy notes

- The voice booking uses the configured LLM and SIXT mode. Check `.env` before presenting; `LLM_MODE=mock` is a scripted test double, not the live conversational model.
- The demo reservation, parking assignment, AR route, digital key and traffic/weather reminder are simulations.
- This shortened demo intentionally has **no check-in, no document or ID upload, no verification animation, no rental-agreement signature, no pickup inspection, no return inspection and no damage report**. Those screens still exist in the codebase but are hidden from the demo.
- The digital key does not connect to SIXT vehicle-access hardware and the demo return does not modify a real reservation.
- `hey-sixt-demo.mp4` and the screenshots `checkin.png`, `inspection*.png`, `return-inspection.png` show the retired steps; see `VIDEO_RETAKE_REQUIRED.md`.
