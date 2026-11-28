# iOS integration guide (Siri, App Intents, new events)

This guide is for the iOS app (`ios/SixtVoice`). None of the Swift files in the repo were changed; the snippets below are additive and untested (they could not be compiled here). Full contract: [API.md](API.md).

## 0. Nothing breaks
The WebSocket protocol is backward compatible. The current `SessionModel` keeps working as is: `hello`, `user_text`, `partial`, `interrupt`, `confirm`, the `draft`/`speech`/`state` events, and `TripDraft.parse` with the same keys. Everything below is additive.

## 1. What Siri can and cannot do (be realistic in the pitch)
- **Can:** "Hey Siri, talk to my SIXT assistant" runs an **App Intent**. The intent can ask one follow-up question ("What do you need?") and capture the spoken answer as a `String`. It can call our backend over the network, show or speak a short result, and **open the app**.
- **Cannot:** host an open-ended, multi-turn conversation with a third-party agent in the background or on the lock screen. So Siri is the **entry point**, and the in-app voice agent takes over for the conversation.
- **The resulting flow:** Siri captures the request, the intent calls `POST /v1/sessions {initial_text}`, the app opens, and the WebSocket sends `hello{session_id, replay_from_eid: 0}`. The agent is already thinking or speaking when the app appears, and nothing is lost thanks to replay.

## 2. App Intent (replaces/extends `BookWithSixtIntent.swift`)

```swift
import AppIntents

struct TalkToSixtAgent: AppIntent {
    static var title: LocalizedStringResource = "Talk to my SIXT assistant"
    static var description = IntentDescription("Plan, book and manage a SIXT rental by voice.")
    static var openAppWhenRun = true

    @Parameter(title: "Request", requestValueDialog: "Sure. What do you need?")
    var request: String?

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        if let text = request, !text.isEmpty {
            let sid = try await JourneyAPI.shared.startSession(initialText: text)   // POST /v1/sessions
            SessionModel.shared.attach(sessionId: sid)                             // WS hello + replay
            return .result(dialog: "I'm on it.")
        }
        SessionModel.shared.armFromSiri()   // existing behaviour: open and listen
        return .result(dialog: "I'm listening.")
    }
}

struct SixtShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: TalkToSixtAgent(),
                    phrases: ["Talk to my \(.applicationName) assistant",
                              "Book a car with \(.applicationName)",
                              "Ask \(.applicationName)"],
                    shortTitle: "SIXT assistant", systemImageName: "car.fill")
    }
}
```

Free-text parameters cannot be part of the spoken Siri phrase itself. That's why the intent asks with `requestValueDialog`, which is standard App Intents behaviour.

## 3. Deep link (widgets, notifications, Spotlight)
Register the URL scheme `sixtjourney` in Info.plist (`CFBundleURLTypes`).

```swift
// SixtVoiceApp.swift
WindowGroup { ContentView() }
    .onOpenURL { url in   // sixtjourney://agent?session=<id>&q=<text>
        let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
        let sid = items.first { $0.name == "session" }?.value
        let q = items.first { $0.name == "q" }?.value
        SessionModel.shared.attach(sessionId: sid, initialText: q)
    }
```

## 4. REST helper

```swift
final class JourneyAPI {
    static let shared = JourneyAPI()
    var base = URL(string: "http://127.0.0.1:8000")!   // derive from the ws:// server URL

    func startSession(initialText: String, context: [String: Any] = [:]) async throws -> String {
        var req = URLRequest(url: base.appendingPathComponent("v1/sessions"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: ["initial_text": initialText, "client_context": context])
        let (data, _) = try await URLSession.shared.data(for: req)
        let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        guard let sid = obj?["session_id"] as? String else { throw URLError(.badServerResponse) }
        UserDefaults.standard.set(sid, forKey: "sessionId")
        return sid
    }
}
```

## 5. `SessionModel` additions

```swift
// resume + replay: send in sendHello()
var hello: [String: Any] = ["type": "hello", "client_context": context]
if let sid = UserDefaults.standard.string(forKey: "sessionId") {
    hello["session_id"] = sid
    hello["replay_from_eid"] = lastEid          // 0 right after a Siri start
}
socket.send(hello)

// in onEvent: remember ids
if let eid = ev["eid"] as? Int { lastEid = max(lastEid, eid) }
case "ready":
    if let sid = ev["session_id"] as? String { UserDefaults.standard.set(sid, forKey: "sessionId") }
    draft = TripDraft.parse(ev["draft"])

// new events
case "offers":          offers = ev["offers"] as? [[String: Any]] ?? []          // carousel (image_url, reasons)
case "recommendations": recs = ev["recommendations"] as? [[String: Any]] ?? []  // cards with cost_delta + evidence
case "context":         insights = (ev["context"] as? [String: Any])?["hints"] as? [String] ?? []
case "booking_summary": summary = ev["summary"] as? [String: Any]; showConfirmSheet = true
case "confirmed":       draft.status = "confirmed"; isDemoReservation = ev["simulated"] as? Bool ?? false
case "notification":    banner = (ev["title"] as? String, ev["body"] as? String)  // speech follows separately
case "journey":         journey = ev["journey"] as? [String: Any]

// confirm with the exact total the user saw
func confirm(smsOptIn: Bool? = nil) {
    guard let total = summary?["total_display"] as? String else { return }
    var msg: [String: Any] = ["type": "confirm", "agreed_total": total]
    if let smsOptIn { msg["sms_opt_in"] = smsOptIn }
    socket.send(msg)
}

// recommendation card buttons
func decide(_ id: String, accept: Bool) {
    socket.send(["type": accept ? "accept_recommendation" : "decline_recommendation", "id": id])
}
```

`speech` events with `kind == "notification"` are proactive messages. Speak them even when no turn is active.

## 6. Device context worth sending (all optional)
- **Calendar (EventKit, with permission):** send events in the trip window as `calendar_events: [{title, start, end, location}]`. The agent detects pickup clashes and arrival deadlines. Call `POST /v1/sessions/{id}/context` whenever they change.
- **Flight:** `flight_number` and `flight_scheduled_arrival`, if known from Wallet or the user.
- **Location:** `city`, which the app already sends.

## 7. Proactive moments
- **Live:** the server fires `day_before` (check-in) and `return_eve` on its own clock, while the app is connected.
- **Demo:** trigger them on stage with `advance`, or with `POST /v1/demo/{id}/advance?to=arrived`.
- **Real push** would need APNs: the server would forward `notification` events to a device token. That is not implemented. Note it as next-step work.

## 8. UI cues the backend provides
- **"Demo data" badge:** show it whenever an object carries `simulated: true` (parking assignment, flight status, a simulated reservation, check-in).
- **Evidence:** every recommendation has `evidence[].source`. Showing it in small text builds trust.
