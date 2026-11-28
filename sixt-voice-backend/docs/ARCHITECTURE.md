# Architecture

One orchestrator, one LLM, deterministic capability modules. The LLM **understands, plans and explains**. Code decides **prices, eligibility, ranking, state transitions and consent**.

```
 iOS app / Siri intent / web demo / CLI
        │  WS /ws  ·  REST+SSE /v1  (same events, eid replay)
        ▼
 server.py ── api_v1.py ── SessionManager (sessions.py) ── Store (SQLite: sessions + audit)
                                   │
                         VoiceSession (orchestrator.py)
     streaming LLM tokens → SpeechChunker → speech events · instant ack · fillers · barge-in
     phased tool execution: update_trip → parallel reads → select → configure
                                   │
                         ToolRuntime (tools.py): 7 voice-level tools, background prefetch
   ┌──────────────┬──────────────┬───────────────┬────────────────┬──────────────┬──────────────┐
 TripState      vehicles.py    pricing.py     context/           recommender.py  journey.py
 (models.py)    filter+rank    Decimal math   weather·route·     evidence-based  checklist·pickup·
 single source  with reasons   SIXT labels    rules·traffic·     upsells, never  return·proactive
 of truth                      deltas         flight·calendar    re-pushed       notifications
                     │
             SixtBackend protocol (sixt/base.py)
          ┌──────────┴───────────┐
   MockSixtBackend          RealSixtBackend ── RealSixtMCP (Streamable HTTP, runner task)
   (sixt/mock.py)           (sixt/real.py)      HackaTUM stage MCP: 14 tools
```

## The turn, and why it feels fast
1. **While the user speaks:** `partial` transcripts start geocoding and forecasts for detected places (`ContextService.on_partial`).
2. **Final transcript:** the LLM streams. Sentences go to TTS as soon as they're complete; the first chunk may break at a comma.
3. **About 1.2 s of silence:** a neutral "One moment." (`ACK_AFTER_MS`).
4. **`update_trip`** merges facts and **immediately starts** the vehicle search and context retrieval as shielded tasks.
5. **Reads in parallel:** `search_vehicles`, `get_trip_context` and `get_recommendations` await those same tasks. A barge-in cancels the turn, not the shared work.
6. **Only validated results are spoken.** Rich payloads (`offers`, `context`, `recommendations`, `booking_summary`) stream to the UI as typed events.

Measured on the real stack (SIXT gateway with `claude-sonnet-5.5`, the stage MCP, Open-Meteo and OSRM):
- The search across 5 car-group buckets takes about 2.9 s, in parallel with context (about 1.2 s).
- A full turn takes 6–10 s, dominated by the LLM.

## Real SIXT chain behind 3 tools

| Tool | Underlying calls |
|---|---|
| `search_vehicles` | SuggestLocations → SelectLocation → GetOffers × (buckets × cheapest/most-expensive), with paging until enough brand matches |
| `select_vehicle` | CreateBooking + GetAddOns (their add-on lists differ on stage, so we merge them) |
| `configure_booking` | ConfigureMileagePlan / ConfigureAddOns → ConfigureDriver (profile data) → GetBookingSummary |
| client `confirm` | ConfirmBooking(agreed_total_price = exact summary string, consent_ids) → simulated fallback (`CONFIRM_MODE`) |

The raw path that gave the LLM all 14 tools needed about 12 sequential LLM steps (too slow for voice). It is still available as `AGENT_TOOLSET=raw_mcp` for debugging.

## Guarantees
- **No hallucinated commerce:** cars, prices, options and totals come only from the SIXT backend. The summary total is authoritative, and `price_check` recomputes it from line items.
- **Consent:**
  - There is no confirm or cancel tool for the LLM.
  - Confirm requires the exact total.
  - Declined items can't be re-added without `user_requested`.
  - Every select, configure and confirm is written to `audit`.
- **No repeated questions:** TripState is injected every turn, and `update_trip` reports `missing`. The prompt groups the remaining essentials into one question.
- **Honest provenance:** every context fact and recommendation has a `source`. Simulated data is flagged, and `/health` lists real vs simulated.
