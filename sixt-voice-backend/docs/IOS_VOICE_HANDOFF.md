# iOS Voice Handoff

No iOS Swift files should be changed by the backend implementation team. Apply these changes in the iOS teammate's branch.

## 1. Separate locale concepts

Do not use `Locale.current.identifier` as the conversation language.

Send these values in `hello`, `/v1/sessions`, and `/v1/sessions/{sid}/context`:

- `device_locale`: the system locale, for diagnostics only.
- `conversation_language`: `en`, `de`, or `fr`.
- `stt_locale`: `en-US`, `de-DE`, or `fr-FR`.
- `tts_locale`: `en-US`, `de-DE`, or `fr-FR`.

Default `conversation_language` to `en` unless the user explicitly selected another language or a prior server session restores it.

```swift
var context: [String: Any] = [
    "device_locale": Locale.current.identifier,
    "timezone": TimeZone.current.identifier,
    "conversation_language": conversationLanguage,
    "stt_locale": sttLocale,
    "tts_locale": ttsLocale,
]
```

## 2. STT recognition

Create `SFSpeechRecognizer` with the explicit STT locale:

```swift
private var recognizer: SFSpeechRecognizer?

func setLanguage(_ localeIdentifier: String) {
    recognizer = SFSpeechRecognizer(locale: Locale(identifier: localeIdentifier))
}
```

- Start listening with `SFSpeechRecognizer(locale:)`.
- Send partial transcripts only to `/v1/sessions/{sid}/partial`.
- Send only final transcripts to `/v1/sessions/{sid}/messages` or `user_text`.
- Ignore partial results while the assistant is speaking unless they are a genuine barge-in utterance.
- Debounce partial server prefetch calls.
- Cancel recognition before restarting the audio engine.
- Remove the input tap before ending recognition.
- Restart recognition only after a final result or a supported recognition error, never for every callback.

## 3. TTS

Use the `conversation_language` and `tts_locale` returned by server `ready` and speech events.

```swift
let utterance = AVSpeechUtterance(string: text)
utterance.rate = AVSpeechUtteranceDefaultSpeechRate
utterance.pitchMultiplier = 1.0

let preferredLanguages = [
    "en": ["en-AU", "en-GB", "en-US"],
    "de": ["de-DE", "de-AT", "de-CH"],
    "fr": ["fr-FR", "fr-CA"],
]

if let language = preferredLanguages[conversationLanguage]?.first(where: {
    AVSpeechSynthesisVoice(language: $0) != nil
}) {
    utterance.voice = AVSpeechSynthesisVoice(language: language)
}
```

For demo reliability, prefer an installed premium-enhanced voice by quality/locale where available. AVSpeechSynthesizer on-device availability varies by iPhone. Do not assume the same voice exists across devices.

## 4. Speech sequencing

The backend sends speech events with:

- `turn_id`
- `seq`
- `conversation_language`
- `tts_locale`

Rules:

- Queue only the latest `turn_id`.
- Ignore all events from `turn_id <= droppedThrough`.
- Never play a canceled turn's queued utterances.
- Call `stopSpeaking(at: .immediate)` on barge-in.
- Clear the sequence buffer before the new turn.
- Preserve `seq` ordering.

## 5. Barge-in

On a real final transcript or a partial with at least two words:

1. Call `stopSpeaking(at: .immediate)`.
2. Clear the pending speech buffer.
3. Send `interrupt`.
4. Send the final transcript as `user_text`.
5. Reset the listening state only after the server confirms `interrupted` or the new turn starts.

Echo filtering remains important: do not send text recognized while the app's own TTS is audible.
