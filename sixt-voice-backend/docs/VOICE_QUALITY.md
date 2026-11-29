# Hey SIXT: voice, personality and model evidence

Everything below was measured on the real SIXT gateway on 2026-11-29. Raw transcripts and logs are in `bench_results/` (git-ignored; regenerate with the commands at the end).

## Which model does what

| Setting | Role | Writes the answer? |
|---|---|---|
| `LLM_MODEL` (SIXT gateway) | The brain: all conversation, memory, tool calls | **Yes, every word the customer hears** |
| `OPENAI_LIVE_MODEL` (`gpt-live-1.1`) | The voice in `VOICE_ENGINE=live`: listens, speaks | No: it speaks what the brain returns |
| `OPENAI_LIVE_DELEGATE_MODEL` (`gpt-5.6-luna`) | Only decides to call `ask_sixt` with the customer's words | No |
| `TTS_PROVIDER` (`edge`) | Server voice in `VOICE_ENGINE=browser` | No |

`.env` before this work said `LLM_MODEL=claude-opus-5.5` (not `gpt-5-mini@minimal`) with `LLM_FALLBACK_MODELS=gpt-4.1-mini,claude-haiku-5.5`. A fallback is a silent quality downgrade, so it now logs a warning each time it fires.

## Model selection (evidence)

Same prompt, same scenarios (G holiday discovery, H cost/decline/correction/switch, I nervous driver, J English chat), mock SIXT, fallback models off, two judges from different families (`claude-opus-5.5`, `azure/gpt-6.2-sol`) scoring a harsh defects-first rubric (most assistants score 2 to 3).

| Answer model | Judge mean (1 to 5) | First word, median | Turn, median | Notes |
|---|---|---|---|---|
| **`azure/gpt-6.2-sol`** | **3.45** | 4.3 s (2.5 s in the unloaded run) | 5.4 s | Best conversation, reliable tool calls |
| `azure/gpt-6.2-sol@low` | 3.36 | 4.2 s | 5.3 s | No latency gain, slightly worse |
| `claude-opus-5.5` | 2.96 | 4.1 s | 6.1 s | Longer, denser answers |
| `claude-sonnet-5.5` | 2.92 | 3.2 s | 5.9 s | Faster first word, weaker conversation |

First-token latency with the real system prompt and tool schemas (`scripts/ttft.py`, unique nonce per request, median of 3): `claude-sonnet-5` 0.7 s (chat), `gpt-6.1-terra` 1.4 s, `azure/gpt-6.2-sol` 1.5 s (chat) / 2.4 s (booking), `claude-sonnet-5.5` 1.5 s / 3.1 s, `gpt-6.1-sol` 2.1 s / 1.8 s, `gpt-5.6` 2.3 s, `claude-opus-5.5` 4.1 s / 4.8 s, `claude-haiku-5.5` 3.8 s / 3.3 s. A bare `gpt-6.2-sol` is not a valid gateway name; use `azure/gpt-6.2-sol`. The gateway caches identical requests (repeat answers in 0.2 s), which is why earlier single-sample timings were misleading.

Chosen: `LLM_MODEL=azure/gpt-6.2-sol` (default reasoning, no `@effort`), fallbacks `claude-sonnet-5.5,gpt-6.1-sol` (strong models, not minis).

Caveat: judge scores move by about +/-0.3 between identical runs, and the judges cannot hear. Treat differences below 0.3 as noise.

## Before and after (same rubric, same judges)

| Scenario | Before (opus-5.5, old prompt) | After (gpt-6.2-sol, new prompt) |
|---|---|---|
| G holiday discovery | 3.0 | 3.0 to 3.55 (run to run) |
| H cost / decline / correction / switch | 2.4 | 2.75 |
| I nervous driver, SUV vs sedan, luggage | 2.95 | 3.65 |
| J English chat | 2.8 | 3.65 |
| K1 slow tools | 3.3 | 3.7 |
| K2 tool failure | 3.55 | 3.15 |
| L booking integrity | 2.95 | 3.15 |
| **mean of these seven** | **2.99** | **3.29** |

Deterministic checks: 123/127 before (BMW plural bug, pickup question after every personal remark, "Which BMW did you mean?", a false positive in my own regex) vs 106/106 after on the mock backend, and 34/34 for L and G with the real SIXT stage MCP.

Example, customer says "I'm going to Sicily with my boyfriend":
- Before: "Sicily's a lovely call for late autumn... **Where would you like to pick up the car?**"
- After: "Sicily's one of those places where a long lunch can happily derail the whole day. Are you two thinking of settling into one spot or seeing a few different parts of the island?"

## Root causes found

1. **The voice you heard was not the voice you configured.** `VOICE_ENGINE=live` needs OpenAI credits; the key returns `credit_balance_exhausted`. The page then silently fell back to `speechSynthesis`, and `pickVoice` took the first installed voice, usually a legacy desktop voice.
2. **ElevenLabs was not connected.** `ELEVENLABS_*` variables are read by no code in HEAD (an earlier `/tts` route was deleted in commit 36a1180), and the account returns `quota_exceeded` (0 of 10,000 credits).
3. **Form-filling.** Every reply ended in "where will you pick up the car?" because the model cannot see its own pattern across turns. Fixed with a computed `PACING` note (real history) plus a prompt that puts character first.
4. **"We love BMWs" was rejected** by grounding: `\bbmw\b` does not match "BMWs".
5. **A question dropped the facts after it** ("Which BMW do you mean?" and the options discarded). A question is now spoken last in its step.
6. **A declined vehicle type could never be cleared** ("I don't need a convertible" left the search limited to convertibles).
7. **Two competing instruction sets for Live** (voice may answer greetings itself vs forced delegation, a second personality in the voice prompt). Live now delegates every turn and speaks the result once; a concurrent second `ask_sixt` call is ignored.
8. **Silent fallbacks** (a misnamed model quietly answered with `gpt-4.1-mini`; my first "judge" did exactly that and scored everything 5/5).
9. The timed acknowledgments / `FILLERS` / `LOCALIZED_ACKS` / `LOCALIZED_PROGRESS` you listed no longer exist in the code (only a deprecated `ACK_AFTER_MS=0`). The opener and listener stay off.

## Voices: what was actually compared

`python scripts/voice_audition.py` renders the same six sentences (greeting, excited holiday chat, reassurance, recommendation, price, travel warning) with every available voice into `bench_results/voice_audition/en/index.html` (audio players side by side).

| Candidate | Result |
|---|---|
| OpenAI Live `marin`, `cedar` | **Could not be rendered: `credit_balance_exhausted`.** Not compared. Run the script again after topping up. |
| ElevenLabs | **Skipped: `quota_exceeded`.** |
| Edge neural `en-US-AvaNeural` | Rendered. About 1.0 s to first audio, 2.9 words/s. Microsoft tags it Expressive, Caring, Pleasant, Friendly. **Default.** |
| `en-US-JennyNeural` | Rendered. About 0.7 s, Friendly, Considerate, Comfort. |
| `en-GB-SoniaNeural` | Rendered. 1.7 to 4.7 s. |
| `en-US-AvaMultilingualNeural` / `EmmaMultilingualNeural` | Rendered, but 2 to 7 s to first audio: too slow for English; kept as the German/French fallback voice. |
| `en-US-AndrewMultilingualNeural` | 2 of 6 samples failed with `NoAudioReceived`. |

**I cannot listen.** The numbers are speaking rate and latency only; warmth and expressiveness are your call. Open the index page, pick, and set `TTS_EDGE_VOICE`. `gpt-4o-mini-tts` and `tts-1` are documented as shutting down on 2027-01-06, so no OpenAI-TTS fallback was built.

Edge neural TTS is a free, unofficial public endpoint: right for the demo, review before production.

## Live voice (not testable today)

Session creation is covered by unit tests against the documented request shape (voice chosen at creation via `OPENAI_LIVE_VOICE`, delivery direction, delegation `tool_choice: required`, `parallel_tool_calls: false` with an automatic retry if the API rejects that field). Not verified against OpenAI because no call can succeed without credits: the WebRTC session, `acknowledgement_delay_ms` behaviour for Responses delegation (documented only for client delegation), audio quality, barge-in over WebRTC.

## Reproduce

```
python scripts/ttft.py azure/gpt-6.2-sol claude-sonnet-5.5 --runs 3
python scripts/voice_regression.py G H I J K L --judge claude-opus-5.5,azure/gpt-6.2-sol
python scripts/voice_regression.py L --real-sixt            # real inventory; never taps Confirm
python scripts/judge_transcripts.py bench_results/conversations/<run> --judge ...
python scripts/voice_audition.py
python scripts/demo_journey_e2e.py ; python scripts/voice_page_e2e.py
```

The gateway key allows 60 requests per minute for everyone: run these one at a time.
