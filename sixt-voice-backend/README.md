# Hey SIXT: voice-first mobility concierge

The agent takes responsibility for the whole rental journey. It understands the trip, checks real SIXT inventory and prices, real weather and routes, recommends only what helps, prepares the booking, waits for explicit approval, then stays with the customer through pickup and return.

Hey SIXT is a voice-first personal mobility concierge. The browser demo and optional iOS client talk to this service.
- **For the iOS developer:** [docs/API.md](docs/API.md) · [docs/IOS_INTEGRATION.md](docs/IOS_INTEGRATION.md) · [docs/schemas/](docs/schemas/)
- **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

Voice: by default the browser demo uses the browser's own speech recognition and synthesis (Chrome or Edge; no key). Set `VOICE_ENGINE=live` and `OPENAI_API_KEY` to use OpenAI GPT-Live instead (full-duplex, native interruption); the SIXT orchestrator then runs as GPT-Live's delegated `ask_sixt` backend. The Sixt LLM gateway has no audio models, so GPT-Live needs its own OpenAI project key. The product is the web demo.

## Run

Windows PowerShell (from `sixt-voice-backend`):
```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }   # defaults = fully offline
.\.venv\Scripts\python.exe cli.py                             # talk in the terminal
& (Join-Path (Get-Location) ".venv\Scripts\python.exe") -m uvicorn app.server:app --reload --host 0.0.0.0 --port 8000
.\.venv\Scripts\python.exe -m pytest -q                       # 51 offline tests
```
macOS/Linux: `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`, then the same commands.

- **Server:** `ws://<host>:8000/ws`, `http://<host>:8000/v1/...`, the browser demo at `http://<host>:8000/`, the session-backed trip dashboard at `http://<host>:8000/trip`, and `GET /health`. The browser resumes the same journey and replays missed events after reconnect. The shortened HackaTUM demo focuses on booking, branch directions, AR parking, the simulated digital key and return; check-in and vehicle inspections are not part of the presentation flow.
- **CLI against the server:** `python cli.py --ws ws://localhost:8000/ws`.

### Go live (real SIXT, real LLM, real weather/routes)
In `.env`:
```
LLM_MODE=openai          LLM_BASE_URL=…  LLM_MODEL=…  LLM_API_KEY=…   (HackaTUM SIXT gateway)
MCP_MODE=real            MCP_URL=https://hackatum26-mcp-stage.goorange.sixt.com/customer/mcp
CONTEXT_MODE=live
CONFIRM_MODE=real_with_fallback      # + DEMO_DRIVER_* if you want stage to accept the confirm
WEATHER_OVERRIDE=                    # set "sunny" on demo day to show the convertible upsell
```
- **Live contract test** (it never confirms): `RUN_LIVE=1 pytest -m live`. In PowerShell: `$env:RUN_LIVE="1"; .\.venv\Scripts\python.exe -m pytest -m live`.

## Voice: choosing and testing models
The gateway has no speech, transcription or realtime models. iOS uses device TTS/STT (`AVSpeechSynthesizer` and `SFSpeechRecognizer`); the browser demo uses the Web Speech API (or GPT-Live when enabled). Note that Chrome's SpeechRecognition sends microphone audio to the browser vendor's speech service.

- **Single coherent voice by default:** the optional fast opener is disabled in `.env.example`; generic timed acknowledgments and tool-progress filler speech are disabled so the main assistant owns the conversation. Keep `OPENER_ENABLED=false`, `OPENER_MODEL=` and `ACK_AFTER_MS=0` for the demo. See [docs/VOICE_QUALITY.md](docs/VOICE_QUALITY.md).
- **Speech normalization:** spoken text is normalized for TTS ("82.81 EUR" → "82 euros 81", "689 km" → "689 kilometres", reservation numbers read digit by digit). Captions keep the raw text.
- **Listen side by side** in the browser demo:
  - `http://localhost:8000/?model=claude-haiku-5.5`
  - `http://localhost:8000/?model=gpt-5.6`
  - `http://localhost:8000/?model=claude-sonnet-5.5`
  - Over the WebSocket API, the same switch is `hello{model, opener_model}`; over REST it's `POST /v1/sessions{model}`.
- **Benchmark (scored):** `python scripts/voice_bench.py --runs 2 --models claude-haiku-5.5 gpt-5.6 claude-sonnet-5.5` writes `bench_results/voice_bench_*.md`. It reports time to the first real sentence, turn time, words per turn, correctness checks, and full transcripts.
- **Rate limit:** the gateway key allows **60 requests/min, shared by the team**. A turn uses 2–4 requests. `LLM_RPM` paces the client, 429s are retried briefly, and `LLM_FALLBACK_MODELS` covers outages. Don't run the benchmark during the live demo.

## The demo (about 2 minutes)
Start the server live, or use `cli.py`. In the CLI, `/advance <moment>` jumps the journey clock.

1. *"I'm going to Italy this weekend with my boyfriend and my dog. I only drive BMW. Find me something comfortable."*
   - It extracts the destination, Fri–Sun, 2 adults, the dog, brand BMW (a hard filter) and comfort.
   - If BMW is unavailable, it shows no other make as a recommendation; it asks permission before broadening the search.
   - It assumes your home branch and says so, or asks **one** grouped question.
   - Weather and route checks are already running.
2. *"Munich Airport, we're heading to Florence."*
   - **Real route:** about 689 km and 7.5 h, DE → AT → IT, up to about 1,370 m (Brenner), with real weather.
   - **Real SIXT offers:** it ranks the **BMW 520 Touring** using listed vehicle facts and explains that pet acceptance and physical fit must be verified.
   - **Evidence-based suggestions:**
     - Winter equipment: the Italian and Austrian winter rules apply.
     - Unlimited km: €2.55 against roughly €270 of per-km overage on a 1,500 km trip.
     - Cross-border driving: €28.27.
     - An additional driver for a 7.5-hour drive.
     - With sunshine (`WEATHER_OVERRIDE=sunny`), the **BMW 2er Cabrio** for about €13 more, with a caveat that pet acceptance and physical fit are unverified.
3. *"Take the BMW, add cross-border and unlimited kilometres."*
   - A real SIXT booking draft and the real final summary: exact total, price lines, terms, pay at pickup.
4. **Tap Confirm (or `/confirm`):** the real `ConfirmBooking` runs, falling back to a reservation flagged as simulated.
5. **Proactive travel companion:** show one relevant weather/traffic reminder, then demonstrate branch directions, AR parking arrival, the simulated digital key and the return summary. See [`../demo-assets/DEMO_SCRIPT.md`](../demo-assets/DEMO_SCRIPT.md) for the shortened presenter flow..

## What's real and what's simulated
`GET /health` reports this at runtime.

| Integration | Status |
|---|---|
| SIXT locations, opening hours, offers, prices, booking draft, mileage, protection, add-ons, summary and terms | **Real**, stage MCP (`MCP_MODE=real`) |
| SIXT ConfirmBooking | **Real** with a fallback to a reservation marked `simulated: true` (`CONFIRM_MODE`) |
| LLM | **Real**, the HackaTUM SIXT gateway (OpenAI-compatible) |
| Weather, elevation, geocoding | **Real**, Open-Meteo (no key). `WEATHER_OVERRIDE` is a labelled demo knob |
| Route distance and duration, countries crossed | **Real**, OSRM plus Open-Meteo timezones |
| Road rules (vignette, winter equipment, tolls, ZTL) | Curated table with cited sources. SIXT contract notes are flagged `verify_in_terms` |
| Live traffic congestion | **Simulated** (known patterns); a provider slot is ready for a TomTom/HERE key |
| Flight status | **Simulated** (`flight_delayed` trigger); a provider slot is ready |
| Online check-in action, parking spot, key location, plate | **Simulated** and flagged. With `PICKUP_ASSIGNMENT=none` a spot is never shown |
| Calendar | Provided by the iOS client (EventKit) |
| Push notifications | Events over WS/REST only; APNs is not implemented |
| Mock mode (`MCP_MODE=mock`, `CONTEXT_MODE=offline`) | Deterministic stand-ins with the same shapes, for tests and offline demos |

## Layout

| Path | What it holds |
|---|---|
| `app/orchestrator.py` | VoiceSession: streaming, speech chunks, instant acknowledgment, barge-in, phased parallel tools, notifications |
| `app/tools.py` | The 7 LLM tools, background prefetch, the consent gates, confirm |
| `app/models.py` | TripState (the single source of truth, legacy-compatible `draft_view`) |
| `app/sixt/` | Domain models, plus real (stage MCP) and mock backends |
| `app/real_mcp.py` | MCP 2.x Streamable HTTP client (runner-task lifecycle, reconnect) |
| `app/vehicles.py` · `app/pricing.py` · `app/recommender.py` | Deterministic ranking, money and suggestions |
| `app/context/` | Weather, routing, rules, traffic, flight, calendar |
| `app/journey.py` | Checklist, pickup guidance, return plan, proactive messages |
| `app/sessions.py` · `app/store.py` | Session registry and resume, SQLite and audit |
| `app/server.py` · `app/api_v1.py` | WebSocket, REST/SSE, health |
| `app/prompt.py` | Concierge persona and conversation rules |
| `cli.py` | Terminal client |
| `scripts/export_schemas.py` | Exports the JSON Schemas for iOS |
