import Combine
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

/// One booking conversation. The selected language is persisted separately from
/// the device locale and is sent with every connection handshake.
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
    @Published private(set) var conversationLanguage: String
    @Published private(set) var sttLocale: String
    @Published private(set) var ttsLocale: String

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
    private var lastFinal = ""
    private var lastFinalAt = Date.distantPast
    private var partialTask: Task<Void, Never>?
    private var pendingSiri = false
    private var micReady = false
    private var didAskMic = false
    private var sessionID: String?
    private var lastEid = 0
    private var lastSpokenTurn = -1

    private let wake = try! NSRegularExpression(pattern: "\\b(?:hey|hi|okay|ok)\\s+sixt\\b", options: [.caseInsensitive])
    private static let languageKey = "conversationLanguage"
    private static let sessionKey = "sessionId"

    private init() {
        serverURL = UserDefaults.standard.string(forKey: "serverURL") ?? "ws://127.0.0.1:8000/ws"
        let savedLanguage = VoiceLocale.language(UserDefaults.standard.string(forKey: Self.languageKey))
        conversationLanguage = savedLanguage
        sttLocale = VoiceLocale.defaults[savedLanguage]!
        ttsLocale = VoiceLocale.defaults[savedLanguage]!
        sessionID = UserDefaults.standard.string(forKey: Self.sessionKey)

        speech.setLanguage(conversationLanguage: conversationLanguage, sttLocale: sttLocale, ttsLocale: ttsLocale)
        speech.onPartial = { [weak self] text in self?.onInterim(text) }
        speech.onFinal = { [weak self] text in self?.onFinal(text) }
        speech.onSpeakIdle = { [weak self] in
            guard let self, self.awaitingListen, self.sessionActive else { return }
            self.awaitingListen = false
            self.phase = .listening
        }
        speech.onAvailabilityChanged = { [weak self] available in
            guard let self, !available, self.phase == .listening else { return }
            self.hint = self.localized("speechUnavailable")
        }
        speech.onError = { [weak self] message in
            guard let self, self.phase == .listening else { return }
            self.hint = message
        }

        socket.onConnection = { [weak self] up in
            self?.connected = up
            if up { self?.sendHello() }
        }
        socket.onEvent = { [weak self] event in self?.onEvent(event) }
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

    /// Called by the visible language picker. This update is explicit; neither
    /// iOS region nor keyboard locale can silently change the conversation.
    func selectConversationLanguage(_ language: String) {
        applyLanguage(language: language, stt: nil, tts: nil)
        socket.send([
            "type": "set_language",
            "conversation_language": conversationLanguage,
            "stt_locale": sttLocale,
            "tts_locale": ttsLocale,
        ])
        hint = localized("languageChanged")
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
        partialTask?.cancel()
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
        hint = localized("listening")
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
                self.hint = self.localized("micBlocked")
            }
        }
    }

    private func sendHello() {
        var context: [String: Any] = [
            "device_locale": Locale.current.identifier,
            "timezone": TimeZone.current.identifier,
        ]
        if let city { context["city"] = city }
        var hello: [String: Any] = [
            "type": "hello",
            "client_context": context,
            "conversation_language": conversationLanguage,
            "stt_locale": sttLocale,
            "tts_locale": ttsLocale,
        ]
        if let sessionID {
            hello["session_id"] = sessionID
            hello["replay_from_eid"] = lastEid
        }
        socket.send(hello)
    }

    private func submitUtterance(_ raw: String) {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        partialTask?.cancel()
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
        partialTask?.cancel()
        speech.stopSpeaking()
        droppedThrough = activeTurn
        awaitingListen = false
        socket.send(["type": "interrupt"])
        phase = .listening
        hint = localized("goAhead")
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
        guard sessionActive || armedByTap || woke else { return }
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
        let normalized = normalize(text)
        guard normalized != lastFinal || Date().timeIntervalSince(lastFinalAt) > 1.2 else { return }
        lastFinal = normalized
        lastFinalAt = Date()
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
        if let eid = ev["eid"] as? Int { lastEid = max(lastEid, eid) }
        if let turn = ev["turn_id"] as? Int {
            if turn <= droppedThrough { return }
            activeTurn = max(activeTurn, turn)
        }

        switch ev["type"] as? String {
        case "ready":
            if let sid = ev["session_id"] as? String {
                sessionID = sid
                UserDefaults.standard.set(sid, forKey: Self.sessionKey)
            }
            applyLanguage(language: ev["conversation_language"] as? String, stt: ev["stt_locale"] as? String, tts: ev["tts_locale"] as? String)
            draft = TripDraft.parse(ev["draft"])
        case "language":
            applyLanguage(language: ev["conversation_language"] as? String, stt: ev["stt_locale"] as? String, tts: ev["tts_locale"] as? String)
        case "draft":
            draft = TripDraft.parse(ev["draft"])
        case "speech":
            guard let text = ev["text"] as? String, let seq = ev["seq"] as? Int else { return }
            let turn = ev["turn_id"] as? Int ?? activeTurn
            let language = (ev["conversation_language"] as? String) ?? conversationLanguage
            let locale = (ev["tts_locale"] as? String) ?? ttsLocale
            applyLanguage(language: language, stt: nil, tts: locale)
            if captionParts.isEmpty || turn != lastSpokenTurn { captionParts = [] }
            lastSpokenTurn = turn
            phase = .speaking
            speech.enqueue(text: text, seq: seq, turn: turn, conversationLanguage: language, ttsLocale: locale)
            captionParts.append(text)
            caption = captionParts.joined(separator: " ")
            spokenRecently.append(text)
            if spokenRecently.count > 4 { spokenRecently.removeFirst() }
        case "tool_call":
            hint = Self.toolHint(ev["name"] as? String, language: conversationLanguage)
        case "state":
            if ev["state"] as? String == "thinking" { phase = .thinking }
            if ev["state"] as? String == "listening", !awaitingListen {
                phase = sessionActive ? .listening : .asleep
            }
        case "turn_done":
            awaitingListen = true
            speech.finishTurn((ev["turn_id"] as? Int) ?? activeTurn)
        case "interrupted":
            phase = .listening
        case "confirmed":
            draft.confirmationNumber = ev["confirmation_number"] as? String
            draft.status = "confirmed"
            hint = localized("booked")
        case "error":
            hint = (ev["message"] as? String) ?? "Something went wrong."
        default:
            break
        }
    }

    private func applyLanguage(language rawLanguage: String?, stt rawSTT: String?, tts rawTTS: String?) {
        let language = VoiceLocale.language(rawLanguage ?? conversationLanguage)
        conversationLanguage = language
        sttLocale = VoiceLocale.canonical(rawSTT, for: language)
        ttsLocale = VoiceLocale.canonical(rawTTS, for: language)
        UserDefaults.standard.set(language, forKey: Self.languageKey)
        speech.setLanguage(conversationLanguage: language, sttLocale: sttLocale, ttsLocale: ttsLocale)
    }

    private static func toolHint(_ name: String?, language: String) -> String {
        let en = ["update_trip": "Noting that.", "get_trip_context": "Checking weather and the roads.",
                  "search_vehicles": "Looking at what's free.", "get_quote": "Pricing that car.",
                  "create_draft_booking": "Getting it ready for you."]
        let de = ["update_trip": "Ich notiere das.", "get_trip_context": "Ich prüfe Wetter und Strecke.",
                  "search_vehicles": "Ich prüfe die Verfügbarkeit.", "get_quote": "Ich prüfe den Preis.",
                  "create_draft_booking": "Ich bereite alles vor."]
        let fr = ["update_trip": "Je le note.", "get_trip_context": "Je vérifie la météo et l'itinéraire.",
                  "search_vehicles": "Je vérifie les disponibilités.", "get_quote": "Je vérifie le prix.",
                  "create_draft_booking": "Je prépare votre réservation."]
        return (language == "de" ? de : language == "fr" ? fr : en)[name ?? ""] ?? ""
    }

    private func localized(_ key: String) -> String {
        let copy: [String: [String: String]] = [
            "en": ["listening": "I'm listening.", "goAhead": "Go ahead.", "micBlocked": "Microphone access is blocked. You can type your trip instead.", "speechUnavailable": "Speech recognition is unavailable. You can type your trip instead.", "languageChanged": "Language updated.", "booked": "You're booked."],
            "de": ["listening": "Ich höre zu.", "goAhead": "Bitte sprechen Sie weiter.", "micBlocked": "Der Mikrofonzugriff ist gesperrt. Sie können Ihre Reise auch eintippen.", "speechUnavailable": "Die Spracherkennung ist nicht verfügbar. Sie können Ihre Reise auch eintippen.", "languageChanged": "Sprache geändert.", "booked": "Ihre Buchung ist bestätigt."],
            "fr": ["listening": "Je vous écoute.", "goAhead": "Je vous écoute.", "micBlocked": "L'accès au micro est bloqué. Vous pouvez saisir votre trajet.", "speechUnavailable": "La reconnaissance vocale est indisponible. Vous pouvez saisir votre trajet.", "languageChanged": "Langue mise à jour.", "booked": "Votre réservation est confirmée."],
        ]
        return copy[conversationLanguage]?[key] ?? copy["en"]?[key] ?? ""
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
        let folded = text.folding(options: [.diacriticInsensitive, .caseInsensitive], locale: .current).lowercased()
        let cleaned = folded.unicodeScalars.map { scalar -> Character in
            CharacterSet.alphanumerics.contains(scalar) || scalar == " " ? Character(scalar) : " "
        }
        return String(cleaned).replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

/// WebSocket generation guards prevent callbacks from a replaced connection
/// from reconnecting or delivering a stale event into the current session.
final class VoiceSocket {
    var onEvent: (([String: Any]) -> Void)?
    var onConnection: ((Bool) -> Void)?

    private var task: URLSessionWebSocketTask?
    private var session: URLSession?
    private var url: URL?
    private var shouldRun = false
    private var reconnecting = false
    private var connectionGeneration = 0

    func connect(_ url: URL) {
        self.url = url
        shouldRun = true
        open()
    }

    func send(_ obj: [String: Any]) {
        guard JSONSerialization.isValidJSONObject(obj),
              let data = try? JSONSerialization.data(withJSONObject: obj),
              let text = String(data: data, encoding: .utf8),
              let task else { return }
        let generation = connectionGeneration
        task.send(.string(text)) { [weak self, weak task] error in
            guard error != nil, let self, task === self.task, generation == self.connectionGeneration else { return }
            self.reconnectSoon(for: generation)
        }
    }

    private func open() {
        guard let url, shouldRun else { return }
        connectionGeneration += 1
        let generation = connectionGeneration
        task?.cancel(with: .goingAway, reason: nil)
        let configuration = URLSessionConfiguration.default
        configuration.waitsForConnectivity = true
        let nextSession = URLSession(configuration: configuration)
        let nextTask = nextSession.webSocketTask(with: url)
        session = nextSession
        task = nextTask
        nextTask.resume()
        DispatchQueue.main.async { [weak self] in
            guard self?.connectionGeneration == generation else { return }
            self?.onConnection?(true)
        }
        receive(on: nextTask, generation: generation)
    }

    private func receive(on task: URLSessionWebSocketTask, generation: Int) {
        task.receive { [weak self, weak task] result in
            guard let self, let task, task === self.task, generation == self.connectionGeneration else { return }
            switch result {
            case .success(let message):
                if case .string(let text) = message,
                   let data = text.data(using: .utf8),
                   let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    DispatchQueue.main.async { [weak self] in
                        guard self?.connectionGeneration == generation else { return }
                        self?.onEvent?(obj)
                    }
                }
                self.receive(on: task, generation: generation)
            case .failure:
                DispatchQueue.main.async { [weak self] in
                    guard self?.connectionGeneration == generation else { return }
                    self?.onConnection?(false)
                }
                self.reconnectSoon(for: generation)
            }
        }
    }

    private func reconnectSoon(for generation: Int) {
        guard shouldRun, !reconnecting, generation == connectionGeneration else { return }
        reconnecting = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
            guard let self, self.connectionGeneration == generation else { return }
            self.reconnecting = false
            self.open()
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
