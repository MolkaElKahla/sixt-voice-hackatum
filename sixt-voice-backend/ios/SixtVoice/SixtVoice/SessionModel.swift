import CoreLocation
import Foundation

enum VoicePhase: String {
    case asleep, listening, thinking, speaking
}

struct TripDraft: Equatable {
    var pickupLocation: String?
    var dropoffLocation: String?
    var pickupAt: String?
    var dropoffAt: String?
    var vehicleClass: String?
    var transmission: String?
    var extras: [String] = []
    var tripSummary: String?
    var quoteOffer: String?
    var quotePrice: String?
    var status = "collecting"
    var confirmationNumber: String?

    static let empty = TripDraft()

    var hasFacts: Bool {
        pickupLocation != nil || pickupAt != nil || vehicleClass != nil || quotePrice != nil || confirmationNumber != nil
    }

    static func parse(_ any: Any?) -> TripDraft {
        guard let d = any as? [String: Any] else { return .empty }
        var trip = TripDraft()
        trip.pickupLocation = d["pickup_location"] as? String
        trip.dropoffLocation = d["dropoff_location"] as? String
        trip.pickupAt = d["pickup_at"] as? String
        trip.dropoffAt = d["dropoff_at"] as? String
        trip.vehicleClass = d["vehicle_class"] as? String
        trip.transmission = d["transmission"] as? String
        trip.extras = d["extras"] as? [String] ?? []
        if let vibe = d["trip"] as? [String: Any] {
            var bits = ["purpose", "vibe", "party", "luggage"].compactMap { vibe[$0] as? String }
            if let notes = vibe["notes"] as? [String] { bits.append(contentsOf: notes) }
            trip.tripSummary = bits.isEmpty ? nil : bits.joined(separator: " · ")
        }
        if let quote = d["quote"] as? [String: Any] {
            trip.quoteOffer = quote["offer"] as? String
            if let total = (quote["total"] as? NSNumber)?.doubleValue {
                let currency = (quote["currency"] as? String) ?? "EUR"
                trip.quotePrice = "about \(Int(total.rounded())) \(currency)"
            }
        }
        trip.status = (d["status"] as? String) ?? "collecting"
        trip.confirmationNumber = d["confirmation_number"] as? String
        return trip
    }
}

/// One booking conversation. Same JSON protocol as the web demo.
@MainActor
final class SessionModel: ObservableObject {
    static let shared = SessionModel()

    @Published var phase: VoicePhase = .asleep
    @Published var connected = false
    @Published var you = ""
    @Published var caption = ""
    @Published var hint = ""
    @Published var draft = TripDraft.empty
    @Published var serverURL: String

    private let socket = VoiceSocket()
    private let speech = SpeechEngine()
    private let places = PlaceFinder()
    private var city: String?
    private var sessionActive = false
    private var armedByTap = false
    private var activeTurn = 0
    private var droppedThrough = 0
    private var captionParts: [String] = []
    private var spokenRecently: [String] = []
    private var awaitingListen = false
    private var lastPartial = ""
    private var partialTask: Task<Void, Never>?
    private var pendingSiri = false
    private var micReady = false
    private var didAskMic = false

    private let wake = try! NSRegularExpression(pattern: "\\b(?:hey|hi|okay|ok)\\s+sixt\\b", options: [.caseInsensitive])

    private init() {
        serverURL = UserDefaults.standard.string(forKey: "serverURL") ?? "ws://127.0.0.1:8000/ws"
        socket.onConnection = { [weak self] up in
            self?.connected = up
            if up { self?.sendHello() }
        }
        socket.onEvent = { [weak self] event in
            self?.onEvent(event)
        }
        speech.onPartial = { [weak self] text in self?.onInterim(text) }
        speech.onFinal = { [weak self] text in self?.onFinal(text) }
        speech.onSpeakIdle = { [weak self] in
            guard let self, self.awaitingListen, self.sessionActive else { return }
            self.awaitingListen = false
            self.phase = .listening
        }
        places.onCity = { [weak self] city in
            self?.city = city
            self?.sendHello()
        }
        if let url = URL(string: serverURL) { socket.connect(url) }
        places.start()
    }

    func armFromSiri() {
        pendingSiri = true
        beginListening()
    }

    func consumePendingSiri() {
        if pendingSiri { beginListening() }
    }

    func setServer(_ raw: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        serverURL = trimmed
        UserDefaults.standard.set(trimmed, forKey: "serverURL")
        guard let url = URL(string: trimmed) else {
            hint = "That server address is not a URL."
            return
        }
        socket.connect(url)
    }

    func tapOrb() {
        ensureMic()
        if phase == .speaking || phase == .thinking {
            beginBarge()
            return
        }
        beginListening()
    }

    func submitTyped(_ raw: String) {
        submitUtterance(raw)
    }

    func confirm() {
        guard draft.status == "awaiting_confirmation" else { return }
        socket.send(["type": "confirm"])
    }

    func resetBooking() {
        speech.stopSpeaking()
        socket.send(["type": "reset"])
        sessionActive = false
        armedByTap = false
        pendingSiri = false
        captionParts = []
        caption = ""
        you = ""
        hint = ""
        awaitingListen = false
        draft = .empty
        phase = .asleep
    }

    private func beginListening() {
        pendingSiri = false
        sessionActive = true
        armedByTap = true
        ensureMic()
        phase = .listening
        hint = "I'm listening."
    }

    private func ensureMic() {
        guard !didAskMic else {
            if micReady { speech.startListening() }
            return
        }
        didAskMic = true
        speech.requestAccess { [weak self] ok in
            guard let self else { return }
            self.micReady = ok
            if ok {
                self.speech.startListening()
            } else {
                self.hint = "Mic is blocked. Type the trip instead."
            }
        }
    }

    private func sendHello() {
        var context: [String: Any] = [
            "locale": Locale.current.identifier,
            "timezone": TimeZone.current.identifier,
        ]
        if let city { context["city"] = city }
        socket.send(["type": "hello", "client_context": context])
    }

    private func submitUtterance(_ raw: String) {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        sessionActive = true
        speech.stopSpeaking()
        droppedThrough = activeTurn
        captionParts = []
        caption = ""
        awaitingListen = false
        you = text
        hint = ""
        phase = .thinking
        socket.send(["type": "user_text", "text": text])
    }

    private func beginBarge() {
        speech.stopSpeaking()
        droppedThrough = activeTurn
        awaitingListen = false
        socket.send(["type": "interrupt"])
        phase = .listening
        hint = "Go ahead."
    }

    private func notePartial(_ text: String) {
        let cleaned = stripWake(text)
        guard !cleaned.isEmpty, cleaned != lastPartial else { return }
        lastPartial = cleaned
        partialTask?.cancel()
        partialTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 280_000_000)
            guard !Task.isCancelled else { return }
            self?.socket.send(["type": "partial", "text": cleaned])
        }
    }

    private func onInterim(_ raw: String) {
        guard !isEcho(raw) else { return }
        let woke = containsWake(raw)
        let command = stripWake(raw)
        let inSession = sessionActive || armedByTap || woke
        guard inSession else { return }
        if (phase == .speaking || phase == .thinking) && command.split(separator: " ").count >= 2 {
            beginBarge()
        }
        guard !command.isEmpty else { return }
        notePartial(command)
        if phase == .listening || phase == .asleep { you = command }
    }

    private func onFinal(_ raw: String) {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !isEcho(text) else { return }
        let woke = containsWake(text)
        let command = stripWake(text)
        guard sessionActive || armedByTap || woke else { return }
        if woke && command.isEmpty {
            beginListening()
            return
        }
        if phase == .speaking || phase == .thinking { beginBarge() }
        submitUtterance(command.isEmpty ? text : command)
    }

    private func onEvent(_ ev: [String: Any]) {
        if let turn = ev["turn_id"] as? Int {
            if turn <= droppedThrough { return }
            activeTurn = max(activeTurn, turn)
        }
        switch ev["type"] as? String {
        case "ready", "draft":
            draft = TripDraft.parse(ev["draft"])
        case "speech":
            guard let text = ev["text"] as? String, let seq = ev["seq"] as? Int else { return }
            let turn = ev["turn_id"] as? Int ?? activeTurn
            if captionParts.isEmpty || speechTurnChanged(turn) {
                captionParts = []
            }
            rememberSpeechTurn(turn)
            phase = .speaking
            speech.enqueue(text: text, seq: seq, turn: turn)
            captionParts.append(text)
            caption = captionParts.joined(separator: " ")
            spokenRecently.append(text)
            if spokenRecently.count > 4 { spokenRecently.removeFirst() }
        case "tool_call":
            hint = Self.toolHint(ev["name"] as? String)
        case "state":
            if ev["state"] as? String == "thinking" { phase = .thinking }
            if ev["state"] as? String == "listening", !awaitingListen {
                phase = sessionActive ? .listening : .asleep
            }
        case "turn_done":
            awaitingListen = true
            speech.onSpeakIdle?()
        case "interrupted":
            phase = .listening
        case "confirmed":
            draft.confirmationNumber = ev["confirmation_number"] as? String
            draft.status = "confirmed"
            hint = "You're booked."
        case "error":
            hint = (ev["message"] as? String) ?? "Something went wrong."
        default:
            break
        }
    }

    private var lastSpokenTurn = -1
    private func speechTurnChanged(_ turn: Int) -> Bool {
        let changed = turn != lastSpokenTurn
        return changed
    }
    private func rememberSpeechTurn(_ turn: Int) { lastSpokenTurn = turn }

    private static func toolHint(_ name: String?) -> String {
        switch name {
        case "update_booking_draft": return "Noting that."
        case "get_trip_context": return "Checking weather and the roads."
        case "search_vehicles": return "Looking at what's free."
        case "get_quote": return "Pricing that car."
        case "create_draft_booking": return "Getting it ready for you."
        default: return ""
        }
    }

    private func containsWake(_ text: String) -> Bool {
        let range = NSRange(text.startIndex..., in: text)
        return wake.firstMatch(in: text, options: [], range: range) != nil
    }

    private func stripWake(_ text: String) -> String {
        let range = NSRange(text.startIndex..., in: text)
        let stripped = wake.stringByReplacingMatches(in: text, options: [], range: range, withTemplate: " ")
        return stripped.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func isEcho(_ text: String) -> Bool {
        let n = normalize(text)
        guard n.count >= 8 else { return false }
        let recent = normalize(spokenRecently.joined(separator: " "))
        guard !recent.isEmpty else { return false }
        if recent.contains(n) { return true }
        let words = n.split(separator: " ").map(String.init).filter { $0.count > 2 }
        guard words.count >= 4 else { return false }
        let recentWords = Set(recent.split(separator: " ").map(String.init))
        let hit = words.filter { recentWords.contains($0) }.count
        return Double(hit) / Double(words.count) > 0.75
    }

    private func normalize(_ text: String) -> String {
        let folded = text.lowercased()
        let cleaned = folded.unicodeScalars.map { scalar -> Character in
            CharacterSet.alphanumerics.contains(scalar) || scalar == " " ? Character(scalar) : " "
        }
        return String(cleaned).replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

final class VoiceSocket {
    var onEvent: (([String: Any]) -> Void)?
    var onConnection: ((Bool) -> Void)?

    private var task: URLSessionWebSocketTask?
    private var session: URLSession?
    private var url: URL?
    private var shouldRun = false
    private var reconnecting = false

    func connect(_ url: URL) {
        self.url = url
        shouldRun = true
        open()
    }

    func send(_ obj: [String: Any]) {
        guard JSONSerialization.isValidJSONObject(obj),
              let data = try? JSONSerialization.data(withJSONObject: obj),
              let text = String(data: data, encoding: .utf8) else { return }
        task?.send(.string(text)) { [weak self] error in
            if error != nil { self?.reconnectSoon() }
        }
    }

    private func open() {
        guard let url, shouldRun else { return }
        task?.cancel(with: .goingAway, reason: nil)
        let configuration = URLSessionConfiguration.default
        configuration.waitsForConnectivity = true
        let session = URLSession(configuration: configuration)
        self.session = session
        let task = session.webSocketTask(with: url)
        self.task = task
        task.resume()
        DispatchQueue.main.async { self.onConnection?(true) }
        receive()
    }

    private func receive() {
        task?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let message):
                if case .string(let text) = message,
                   let data = text.data(using: .utf8),
                   let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    DispatchQueue.main.async { self.onEvent?(obj) }
                }
                self.receive()
            case .failure:
                DispatchQueue.main.async { self.onConnection?(false) }
                self.reconnectSoon()
            }
        }
    }

    private func reconnectSoon() {
        guard shouldRun, !reconnecting else { return }
        reconnecting = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
            self?.reconnecting = false
            self?.open()
        }
    }
}

final class PlaceFinder: NSObject, CLLocationManagerDelegate {
    var onCity: ((String) -> Void)?
    private let manager = CLLocationManager()

    func start() {
        manager.delegate = self
        manager.requestWhenInUseAuthorization()
        manager.requestLocation()
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let location = locations.last else { return }
        CLGeocoder().reverseGeocodeLocation(location) { [weak self] marks, _ in
            guard let city = marks?.first?.locality else { return }
            DispatchQueue.main.async { self?.onCity?(city) }
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {}
}
