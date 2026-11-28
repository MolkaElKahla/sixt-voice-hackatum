# Sixt Voice Orchestrator (prototype backend)

Voice-first booking brain. iOS does STT/TTS and sends text; this service holds the
conversation, the booking draft, the tool loop and streams events back.

## Run (2 minutes)
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # defaults = mock LLM + mock MCP, no network needed

python cli.py                   # talk to it in the terminal (in-process)
MOCK_WEATHER=snow python cli.py # force snow -> AWD recommendation

uvicorn app.server:app --reload --port 8000   # WebSocket server for the iOS app
python cli.py --ws ws://localhost:8000/ws     # CLI against the running server
pytest -q                                      # 19 tests
```

Windows PowerShell (run from `sixt-voice-backend`):
```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$env:MOCK_WEATHER = "snow"
.\.venv\Scripts\python.exe cli.py
```
To start the WebSocket server on Windows, run:
```powershell
& (Join-Path (Get-Location) ".venv\Scripts\python.exe") -m uvicorn app.server:app --reload --port 8000
```

Try: `I need an SUV from Munich Airport to Salzburg this Friday for a ski weekend`
then `back on sunday`, then `/confirm`.  Use `/partial <text>` to simulate a partial transcript.

## Plug in the real Sixt LLM gateway
Set in `.env`: `LLM_MODE=openai`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`
(+ `LLM_AUTH_HEADER` / `LLM_AUTH_SCHEME` / `LLM_EXTRA_HEADERS` if auth isn't `Authorization: Bearer`).
Needs an OpenAI-compatible `/chat/completions` with `stream=true` and tool calling.
The ScriptedLLM is only for testing plumbing; the real conversation quality comes from
the model + `app/prompt.py`.

## Plug in the real MCP
Set `MCP_MODE=real`, `MCP_URL`, and `MCP_AUTH_TOKEN` in `.env`. The adapter uses the MCP 2.x
Streamable HTTP client, discovers the server's tools dynamically, and forwards their schemas and
calls to the LLM. It also exposes paginated resource, resource-template, and prompt listing and
explicit resource reads. The supplied stage server currently advertises 14 tools and no resources,
templates, or prompts. Its final booking and cancellation tools require explicit user consent.

The workspace-level `.vscode/mcp.json` also registers the supplied stage endpoint with VS Code;
reload the window to make its MCP tools available in Copilot Chat.

## WebSocket protocol  (`ws://host:8000/ws`, JSON messages)
Client -> server
| type | fields | meaning |
|---|---|---|
| hello | client_context | device context: locale, city, local weather from WeatherKit... |
| partial | text | partial STT transcript -> speculative prefetch (weather etc.) |
| user_text | text | final transcript; starts a turn, interrupts a running one |
| interrupt | | barge-in (user started talking over the bot) |
| confirm | | user tapped Confirm (never an LLM action) |
| reset | | new booking |

Server -> client (all turn events carry `turn_id`, `t_ms`)
`state`, `assistant_delta`, `speech {text, kind: sentence|filler, seq}`, `tool_call`,
`tool_result`, `draft` (re-render the live booking card), `turn_done {metrics}`,
`interrupted`, `confirmed`, `error`.

Client rules: queue `speech` into TTS in `seq` order; on barge-in stop TTS, send `interrupt`
(or just `user_text`), and drop any `speech` with an old `turn_id`.

## Key design decisions
* Booking draft = single source of truth, injected into every LLM turn (`app/models.py`).
  Tools read their params from it, so the model can't mis-copy slots into a search.
* Mock MCP mode keeps confirmation as a client action; real MCP mode follows the remote server's
  confirmation and cancellation requirements.
* Changing a booking-affecting slot after a quote auto-invalidates the quote and draft booking.
* Streaming LLM tokens -> `SpeechChunker` -> `speech` events (first chunk can break at a comma).
* Fillers ("Let me check what's available.") only when the model emitted no text before a slow tool.
* Parallel tool calls for independent lookups; sequential when order matters.
* Partial transcripts trigger forecast prefetch, shared with the later tool call (shielded from barge-in cancels).
* Barge-in cancels the turn; history only keeps what was actually spoken + `[interrupted by user]`,
  and never a dangling tool_call.
