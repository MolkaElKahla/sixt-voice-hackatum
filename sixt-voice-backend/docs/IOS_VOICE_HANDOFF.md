# iOS voice implementation and device-validation handoff

Status: the native implementation is now in this repository. The remaining
validation item is a physical iPhone, because `SFSpeechRecognizer` availability
and installed enhanced voices are device/region dependent.

## Implemented native voice contract

`ios/SixtVoice/SixtVoice/SpeechEngine.swift` and
`ios/SixtVoice/SixtVoice/SessionModel.swift` implement the following.

- Conversation language is an explicit EN/DE/FR choice. It defaults to English,
  is persisted independently of `Locale.current`, and is visible in the app
  header.
- Each socket `hello` sends `device_locale` only for diagnostics plus the
  explicit top-level `conversation_language`, `stt_locale`, and `tts_locale`.
  It also resumes the stored server session and event sequence when available.
- `set_language` changes the server session immediately. A server `language`
  event (or `ready`/`speech` event) updates both recognizer and synthesizer.
- STT creates `SFSpeechRecognizer(locale:)` with `en-US`, `de-DE`, or `fr-FR`.
  Unsupported/mismatched locale values fall back safely to the canonical locale
  for the selected language; no device locale can override it.
- TTS uses the event's `conversation_language` and `tts_locale`, prefers an
  installed enhanced voice for that locale, then regional fallbacks: EN
  `en-US/en-GB/en-AU`, DE `de-DE/de-AT/de-CH`, FR `fr-FR/fr-CA`.
- The engine serializes playback by `turn_id` and `seq`, drops replayed chunks,
  stops queued audio on barge-in, and calls the model back only after the final
  queued chunk finishes.
- Recognition uses one generation-guarded task at a time. It removes the input
  tap, cancels the prior task before restart, rotates before the usual iOS
  session timeout, ignores stale callbacks, suppresses duplicate partial/final
  transcripts, and surfaces permission/unavailable errors in the UI.
- Backgrounding stops capture and foregrounding resumes it only if the customer
  was actively listening. Voice-chat mode plus input voice processing and a
  transcript echo guard reduce TTS-to-mic feedback while retaining barge-in.
- WebSocket callbacks are connection-generation guarded so an old reconnect
  cannot inject audio or events into a newer connection.

## Server wire contract

The canonical values are:

| conversation language | STT locale | TTS locale |
|---|---|---|
| `en` | `en-US` | `en-US` |
| `de` | `de-DE` | `de-DE` |
| `fr` | `fr-FR` | `fr-FR` |

The initial message is:

```json
{
  "type": "hello",
  "session_id": "optional-resume-id",
  "replay_from_eid": 17,
  "conversation_language": "de",
  "stt_locale": "de-DE",
  "tts_locale": "de-DE",
  "client_context": {
    "device_locale": "en-DE",
    "timezone": "Europe/Berlin"
  }
}
```

To change language from the app, send:

```json
{"type":"set_language","conversation_language":"fr","stt_locale":"fr-FR","tts_locale":"fr-FR"}
```

The server emits `language` before a naturally detected turn switch and includes
`conversation_language` and `tts_locale` on every `speech` event. `ready` also
includes all three locale fields. Older clients may ignore these additive fields.

## Barge-in and STT rules

Only final transcripts send `user_text`. Partial transcripts are debounced for
speculative prefetch. A genuine partial with two or more words while speaking
stops device TTS, sends `interrupt`, and then waits for the final transcript to
send the new turn. Matching recent spoken text is discarded as echo.

Clients must drop every event with `turn_id <= droppedThrough`, call
`stopSpeaking(at: .immediate)` on interruption, and never reuse old sequence
buffers. The included client does all three.

## Physical iPhone validation procedure

This has not been run in this Windows workspace. Run it on at least one device
with each language's enhanced voice both installed and absent.

1. Build `ios/SixtVoice` in Xcode on an iPhone, grant Microphone and Speech
   Recognition permissions, and point it at a reachable `ws://` or `wss://`
   backend.
2. With device language set to English, choose **Deutsch** in the app. Confirm
   the server `ready` contains `de/de-DE/de-DE`; speak a German booking request
   and verify recognition and speech remain German.
3. Repeat with **Français** while the device language is German. Verify no
   French request falls back to a device-language voice and that the unavailable
   voice case uses a same-language regional fallback.
4. Start an English turn, say “Bitte auf Deutsch weitermachen”, and verify the
   `language` event arrives before the reply. The next recognition session and
   spoken reply must be `de-DE`.
5. During a long reply, say a two-word interruption. Verify audio stops
   immediately, no old `seq` audio returns, only one final request reaches the
   server, and the interruption metric is present.
6. Leave the app and return while listening. Verify capture resumes once, with
   no duplicate audio tap or repeated final transcript. Deny permissions and
   verify the typed path remains usable.

Record iPhone model, iOS version, installed voice name/quality, network type,
first-audio latency, interruption latency, and any recognition availability
message for the release checklist.
