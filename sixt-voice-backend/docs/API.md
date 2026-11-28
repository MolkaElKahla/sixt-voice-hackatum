# SIXT Journey OS: API contract (for the iOS app)

Base URL during development: `http://<laptop-ip>:8000`. JSON everywhere. Audio stays on the device: the app does speech-to-text and text-to-speech and sends **text**. JSON Schemas for every payload are in [`docs/schemas/`](schemas/) (regenerate them with `python scripts/export_schemas.py`).

The server holds a **session** (one customer journey). The session outlives connections: start it from Siri over REST, attach over WebSocket, and come back tomorrow with the same `session_id`.

There are two transports, and both carry the **same events**:

| | When to use |
|---|---|
| **WebSocket `/ws`** | The live voice conversation. This is what the existing `SessionModel.swift` already speaks. |
| **REST + SSE `/v1/...`** | Siri/App Intents, background refresh, simple screens, and anything that isn't a socket. |

---

## 1. WebSocket `/ws`

All messages are JSON text frames.

### Client → server

| type | fields | meaning |
|---|---|---|
| `hello` | `session_id?`, `replay_from_eid?`, `client_context?`, `initial_text?`, `profile?`, `model?`, `opener_model?`, `conversation_language?`, `stt_locale?`, `tts_locale?` | Must be the first message. `model` / `opener_model` override the LLM per session (A/B tests; `""` turns the opener off). Without `session_id` a new journey starts. With `session_id` the journey resumes. `replay_from_eid` re-sends missed events (use `0` after a Siri start). `initial_text` starts a turn right away. Language is explicit: `en/en-US/en-US`, `de/de-DE/de-DE`, or `fr/fr-FR/fr-FR`; default is English, not the device locale. |
| `set_language` | `conversation_language`, `stt_locale?`, `tts_locale?` | Explicit EN/DE/FR selection. The server canonicalizes locales and emits a `language` event. |
| `partial` | `text` | Partial STT transcript. Starts speculative prefetch (geocoding and weather). Send it debounced, about every 300 ms. |
| `user_text` | `text` | Final transcript. Starts a turn and interrupts a running one. |
| `interrupt` | | Barge-in: the user started talking over the agent. |
| `confirm` | `agreed_total?`, `consent_ids?`, `sms_opt_in?` | The user tapped **Confirm**. This is the only way a booking is confirmed; the LLM cannot. Send the exact `summary.total_display` you showed. If you omit it, the server uses the summary it holds, which keeps the current app working. |
| `accept_recommendation` / `decline_recommendation` | `id` | Tap on a recommendation card. A declined recommendation is never raised again. |
| `advance` | `to` | **Demo only**: jump the journey clock. Values: `day_before`, `flight_delayed`, `arrived`, `on_trip`, `return_eve`, `returned`. |
| `reset` | | Start a new booking in the same session. |

`client_context` (all optional):

```json
{"device_locale": "en-DE", "conversation_language": "en", "stt_locale": "en-US", "tts_locale": "en-US", "timezone": "Europe/Berlin", "city": "Garching",
 "flight_number": "LH 1839", "flight_scheduled_arrival": "2026-12-04T16:15",
 "calendar_events": [{"title": "Dinner", "start": "2026-12-04T21:00", "end": "2026-12-04T23:00", "location": "Florence"}]}
```

### Server → client

Every event has `type`, `eid` (a monotonic event id per session, useful for replay) and `session_id`. Events belonging to a turn also carry `turn_id` and `t_ms`.

| type | payload | what the app does |
|---|---|---|
| `ready` | `session_id`, `draft`, `trip`, `notifications[]`, `conversation_language`, `stt_locale`, `tts_locale` | Store `session_id` (in UserDefaults) for resume and configure native STT/TTS from explicit language fields. |
| `language` | `conversation_language`, `stt_locale`, `tts_locale` | Language selected by the app or detected from a clear user request. Recreate STT and update TTS before the next turn. |
| `state` | `state`: `thinking` \| `listening` | Orb animation. |
| `speech` | `text`, `kind`: `sentence` \| `filler` \| `notification`, `seq`, `opener?`, `conversation_language`, `tts_locale` | **Queue into TTS in `seq` order.** Drop speech whose `turn_id` is older than the current one. Configure the voice from this event, never the device locale. Text is already TTS-normalized. `opener: true` marks the instant acknowledgment from the fast model. |
| `assistant_delta` | `text` | Raw tokens for live captions (optional). |
| `tool_call` / `tool_result` | `name`, `args` / `result` | Debug, or "Checking weather and roads…" hints. |
| `draft` | `draft` | Legacy booking card. The existing `TripDraft.parse` keeps working: same keys. |
| `trip` | `trip` (TripState) | Full structured trip: travellers, pets, brands, stage, selected offer, summary, reservation. |
| `offers` | `station`, `rental_days`, `offers[]` (Offer + `reasons[]`, `image_url`), `notes[]`, `source` | Vehicle carousel. `source` is `sixt_stage_mcp` or `mock`. |
| `context` | `context` | Trip insights: weather days, route (km, h, countries, max elevation, snow), road rules, traffic, return plan, flight, calendar, `hints[]`, `sources{}`. |
| `recommendations` | `recommendations[]` | Cards: `id`, `category` (`safety` \| `legal` \| `savings` \| `comfort` \| `info`), `title`, `context`, `evidence[{fact, source}]`, `action`, `cost_delta`, `impact`, `confidence`, `requires_consent`. |
| `booking_options` | `options` (BookingOptions) | Mileage plans, protection packages and extras, with `cost_for_rental`. |
| `booking_summary` | `summary` (Summary), `requires_approval: true`, `default_consent_ids[]`, `price_check`, `simulated` | **Show the confirm sheet**: `total_display`, `lines`, `terms`, "pay at pickup". |
| `confirmed` | `confirmation_number`, `total`, `simulated`, `note` | Success screen. If `simulated` is true, show a "demo reservation" badge. |
| `journey` | `journey` (checklist, pickup, return, contacts) | Trip tab. |
| `notification` | `kind`, `title`, `body`, `speak`, `actions[]`, `data?`, `simulated?` | Proactive banner. The matching `speech` with `kind: notification` follows. |
| `turn_done` | `metrics` (`first_speech_ms`, `total_ms`, tool timings) | The turn ended; go back to listening once TTS is idle. |
| `interrupted` | | Barge-in acknowledged. |
| `error` | `message` | Show softly; the agent also speaks a fallback. |

**Barge-in rule:** on user speech while speaking, stop TTS and send `interrupt` (or just the new `user_text`), then drop `speech` events with the old `turn_id`.

---

## 2. REST + SSE `/v1`

| Method & path | Body | Returns |
|---|---|---|
| `POST /v1/sessions` | `{initial_text?, client_context?, profile?, session_id?, conversation_language?, stt_locale?, tts_locale?}` | `{session_id, turn_id, stage, status, trip, draft, summary, notifications, last_eid, conversation_language, stt_locale, tts_locale}`. With `initial_text` the first turn **starts immediately**. Attach with WS `hello{session_id, replay_from_eid: 0}`, or poll `/events`. |
| `GET /v1/sessions/{id}` | | Same view: current trip, stage, summary. Use it to resume a trip. |
| `POST /v1/sessions/{id}/messages` | `{text}` | **SSE stream** (`text/event-stream`) of this turn's events, ending with `turn_done`. Each frame is `id: <eid>`, `event: <type>`, `data: <json>`. |
| `GET /v1/sessions/{id}/events?after=<eid>` | | `{events[], last_eid}`. Replay buffer of the last 400 events. |
| `POST /v1/sessions/{id}/partial` | `{text}` | `{prefetching: ["Florence"]}` |
| `POST /v1/sessions/{id}/interrupt` | | `{ok}` |
| `POST /v1/sessions/{id}/context` | `{client_context, conversation_language?, stt_locale?, tts_locale?}` | Merge device context (calendar, location, flight) and optionally update explicit voice language. |
| `POST /v1/sessions/{id}/actions/confirm` | `{agreed_total, consent_ids?, sms_opt_in?}` | `200 {confirmation_number, simulated, total, trip}`, or `409` if nothing is ready or the total changed. |
| `POST /v1/sessions/{id}/recommendations/{rid}/accept\|decline` | | `{accepted[], declined[]}` |
| `GET /v1/sessions/{id}/journey` | | Checklist, pickup guidance, return plan, contacts. |
| `GET /v1/sessions/{id}/notifications` | | All proactive notifications so far. |
| `GET /v1/sessions/{id}/audit` | | Audit trail: `select_vehicle`, `configure_booking`, `confirm` with arguments and results. |
| `POST /v1/sessions/{id}/reset` | | New booking. |
| `POST /v1/demo/{id}/advance?to=<moment>` | | **Demo only**: fire a journey moment. |
| `GET /health` | | Modes plus which integrations are real or simulated. |

### Example: Siri start, then SSE

```http
POST /v1/sessions
{"initial_text": "I need a car for my trip to Italy this weekend", "client_context": {"locale": "en-DE"}}
→ {"session_id": "4b2291d3dee9", "turn_id": 1, "stage": "discovery", ...}

POST /v1/sessions/4b2291d3dee9/messages
{"text": "Munich Airport, we're heading to Florence"}
→ id: 41
  event: speech
  data: {"type":"speech","text":"Florence is about seven and a half hours each way.","kind":"sentence","seq":0,"turn_id":2,...}
  ...
  event: turn_done
```

### Example payloads (trimmed, from a real run)

```json
{"type": "recommendations", "recommendations": [{
  "id": "unlimited_mileage", "category": "savings", "title": "Unlimited kilometres",
  "context": "Your round trip is about 1516 km; this rate includes 900 km.",
  "evidence": [{"fact": "616 km over at 0.45 EUR/km = 277.2 EUR", "source": "SIXT mileage plans + OSRM distance"},
               {"fact": "unlimited costs 2.55 EUR", "source": "SIXT mileage plans"}],
  "action": {"kind": "select_mileage", "code": "4", "name": "Unlimited kilometers"},
  "cost_delta": 2.55, "impact": "saves about 274.65 EUR versus paying per kilometre",
  "confidence": "high", "source": "SIXT + OSRM", "requires_consent": true}]}
```

```json
{"type": "booking_summary", "requires_approval": true, "default_consent_ids": [],
 "summary": {"booking_id": "ca7d077c-…", "vehicle_title": "BMW 520 Touring", "mileage": "Unlimited kilometers",
   "add_ons": ["Cross-border driving"], "total": 82.81, "total_display": "82.81 EUR", "currency": "EUR",
   "lines": [{"label": "2 Rental days x €…", "amount": 34.0, "group": "Rental charges"}, "…"],
   "terms": [{"consent_id": "TEXT_MESSAGE_V2", "text": "Yes, I want to receive automated WhatsApp messages…",
              "type": "text_message_v2", "required": false, "confirmation": "optional"}, "…"],
   "payment_plan": "pay on pickup", "source": "sixt_stage_mcp"},
 "price_check": {"estimated_total": 82.81, "sixt_total": 82.81, "matches": true}}
```

```json
{"type": "notification", "trigger": "arrived", "kind": "pickup_guidance", "title": "Your car is ready",
 "speak": "Welcome to Munich Airport. Your car is in the rental car park, level 3, spot 60 (plate M-SX 4230). …",
 "simulated": true, "data": {"station": {"title": "Munich Airport", "address": "Terminalstr. Mitte/MWZ temp, München, 85356, DE",
   "opening_hours": ["Mon-Sun 05:00-00:00"]}, "assignment": {"parking": "…", "spot": "60", "simulated": true}}}
```

### Confirm sheet rules
1. Show `summary.total_display` exactly, plus `lines`, `add_ons`, `mileage`, `protection` and "Pay at pickup".
2. Show every term. A term with `confirmation: "none"` is a statement only. For the WhatsApp pair (`text_message_v2` / `no_text_message`), offer a single toggle and send `sms_opt_in`, or leave both out.
3. On tap, send `confirm{agreed_total: summary.total_display, consent_ids, sms_opt_in}`. If the price changed you get an `error` (WS) or `409` (REST); re-show the new summary.
4. If the user says "confirm" by voice while the sheet is visible, the app may send `confirm` itself. The LLM can never confirm.

### Stages (`trip.stage`)
`discovery → planning → research → recommendation → configuration → booking → preparation → pickup → on_trip → return → completed`

### Statuses (`trip.status`, legacy `draft.status`)
`collecting` (searching) → `quoted` (car held as a SIXT draft) → `awaiting_confirmation` (final summary shown) → `confirmed`.
