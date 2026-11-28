# Cloud TTS evaluation: OpenAI, ElevenLabs, Azure Speech

Decision: keep native `AVSpeechSynthesizer` as the production playback path for
this release. It has no server audio round trip, preserves local barge-in, and
the app now explicitly selects a language-correct enhanced voice when present.
Cloud TTS has not been migrated into the live path without measured audio.

## Reproducible proof of concept

`app/tts_providers.py` provides streaming HTTP adapters for all three vendors.
`scripts/tts_provider_bench.py` sends the same short rental response in EN, DE,
and FR and records:

- time to first audio byte (TTFB);
- total synthesis time;
- returned audio bytes; and
- an explicit `not_configured` or provider error, never a fabricated result.

Run from `sixt-voice-backend` after supplying only the providers you are
authorized to test:

```powershell
$env:OPENAI_TTS_API_KEY = "..."
$env:ELEVENLABS_API_KEY = "..."
$env:ELEVENLABS_VOICE_ID = "..."
$env:AZURE_SPEECH_KEY = "..."
$env:AZURE_SPEECH_REGION = "westeurope"
.\.venv\Scripts\python.exe scripts\tts_provider_bench.py
```

Optional non-secret model/voice settings are documented beside the adapters:
`OPENAI_TTS_MODEL`, `OPENAI_TTS_VOICE`, `ELEVENLABS_TTS_MODEL`, and
`AZURE_TTS_VOICE_EN|DE|FR`. The probe writes timestamped Markdown and JSON to
`bench_results/`. It does not write text, audio, or credentials to the repo.

This workspace has no provider credentials, so the probe was run only through
its safe unconfigured path: all 9 provider/language cells reported
`not_configured`. That validates adapter selection and report generation, not
audio quality or live latency.

## Comparison and evaluation rubric

| Provider | EN/DE/FR and pronunciation | Streaming / latency | Cost position | Integration fit |
|---|---|---|---|---|
| OpenAI Speech API | Supports multilingual input, but its built-in voices are optimized for English; listen especially for German places and French liaison. | HTTP audio streaming supported. The current Speech API models are announced as deprecated on 2027-01-06, so any adoption needs a migration plan. | `tts-1` is published at $15 / 1M characters; capture the chosen model's current SKU in the run record. | Lowest implementation effort here; adapter uses `/audio/speech`. |
| ElevenLabs | Strong candidate for expressive multilingual concierge speech; test vehicle names, BMW, Munich, Florence, euro amounts, and reservation digits. | HTTP streaming works; vendor positions Flash v2.5 around 75–100 ms and v3 Conversational around 165–280 ms. Measure from the target region rather than treating those as an SLA. | Published v3 Conversational list price is $0.05 / 1K characters ($50 / 1M); model/plan changes must be rechecked. | Needs a licensed `voice_id`; supports pronunciation dictionaries and a later WebSocket option for deeper streaming. |
| Azure AI Speech | Broad locale-specific neural and HD/multilingual voice catalogue, including EN, DE, and FR. Match SSML `xml:lang` and voice locale. | REST returns synthesized audio; SDK provides richer synthesis events. Probe uses the documented REST endpoint. | Azure prices vary by voice tier, region, currency, and commitment. Record the exact Azure meter/quote with the run instead of comparing a stale website number. | Strong enterprise/data-residency option; needs a regional Speech resource and language-specific voice availability check. |

Sources: [OpenAI Speech guide](https://developers.openai.com/api/docs/guides/text-to-speech),
[OpenAI Speech API reference](https://developers.openai.com/api/reference/cli/resources/audio/subresources/speech/methods/create),
[OpenAI tts-1 pricing](https://developers.openai.com/api/docs/models/tts-1),
[ElevenLabs models](https://elevenlabs.io/docs/overview/models),
[ElevenLabs streaming API](https://elevenlabs.io/docs/api-reference/text-to-speech/stream),
[ElevenLabs pricing](https://elevenlabs.io/pricing/api),
[Azure REST TTS](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-text-to-speech), and
[Azure language/voice support](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support).

## Acceptance gate before migration

Run 20 cold and 20 warm turns per provider/language from an EU network with the
same text, then report p50/p95 TTFB and total synthesis time. A blinded native
speaker panel rates naturalness and pronunciation from 1–5 for each recording;
include BMW, Munich, Florence, euro/cents, dates, a reservation number, and a
long two-sentence response. Reject a provider if any language averages below
4/5, an amount/name is mispronounced, p95 first-audio is slower than the native
baseline plus the agreed network budget, or interruption cannot stop queued
audio. Keep the existing native engine until one option wins that gate.
