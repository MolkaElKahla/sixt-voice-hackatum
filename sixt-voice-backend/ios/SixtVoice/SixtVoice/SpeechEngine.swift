import AVFoundation
import Foundation
import Speech
import UIKit

/// The wire contract deliberately has a small, fixed language set. The app
/// never derives a conversation language from `Locale.current`: the device
/// locale is diagnostic data only and may differ from the language a customer
/// wants to use for their rental.
enum VoiceLocale {
    static let defaults = ["en": "en-US", "de": "de-DE", "fr": "fr-FR"]

    static func language(_ raw: String?) -> String {
        let code = raw?
            .replacingOccurrences(of: "_", with: "-")
            .split(separator: "-", maxSplits: 1).first?
            .lowercased()
        return defaults[code ?? ""] == nil ? "en" : code!
    }

    static func canonical(_ raw: String?, for language: String) -> String {
        let language = self.language(language)
        guard let raw, self.language(raw) == language else { return defaults[language]! }
        // Server events currently use these canonical locales. Keeping this
        // value canonical also prevents an unsupported device locale from
        // becoming the recognizer locale.
        return defaults[language]!
    }

    static func speechCandidates(language: String, requested: String) -> [String] {
        let language = self.language(language)
        let fallback: [String]
        switch language {
        case "de": fallback = ["de-DE", "de-AT", "de-CH"]
        case "fr": fallback = ["fr-FR", "fr-CA"]
        default: fallback = ["en-US", "en-GB", "en-AU"]
        }
        return Array(Set([requested] + fallback)).sorted { lhs, rhs in
            let lhsIndex = ([requested] + fallback).firstIndex(of: lhs) ?? Int.max
            let rhsIndex = ([requested] + fallback).firstIndex(of: rhs) ?? Int.max
            return lhsIndex < rhsIndex
        }
    }
}

/// On-device STT/TTS with one recognition task at a time. Recognition callbacks
/// are generation-guarded because SFSpeech can deliver a final/error callback
/// after cancellation or after a language change.
final class SpeechEngine: NSObject, AVSpeechSynthesizerDelegate, SFSpeechRecognizerDelegate {
    var onPartial: ((String) -> Void)?
    var onFinal: ((String) -> Void)?
    var onSpeakIdle: (() -> Void)?
    var onAvailabilityChanged: ((Bool) -> Void)?
    var onError: ((String) -> Void)?

    private let audioEngine = AVAudioEngine()
    private let synthesizer = AVSpeechSynthesizer()
    private var recognizer: SFSpeechRecognizer?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var recognitionTask: SFSpeechRecognitionTask?
    private var tapInstalled = false
    private var wantsListening = false
    private var isStarting = false
    private var restartWorkItem: DispatchWorkItem?
    private var timeoutWorkItem: DispatchWorkItem?
    private var recognitionGeneration = 0
    private var completedGeneration = -1
    private var resumeAfterForeground = false
    private var lastPartial = ""
    private var lastFinal = ""
    private var lastFinalAt = Date.distantPast

    private var conversationLanguage = "en"
    private var sttLocale = "en-US"
    private var ttsLocale = "en-US"

    private var speechBuffer: [Int: String] = [:]
    private var expectedSeq = 0
    private var playTurn = -1
    private var finishedTurn: Int?
    private var idleNotifiedForTurn = -1
    private var speaking = false

    override init() {
        super.init()
        synthesizer.delegate = self
        setLanguage(conversationLanguage: "en", sttLocale: "en-US", ttsLocale: "en-US")
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(appWillResignActive),
            name: UIApplication.willResignActiveNotification,
            object: nil
        )
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(appDidBecomeActive),
            name: UIApplication.didBecomeActiveNotification,
            object: nil
        )
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
        restartWorkItem?.cancel()
        timeoutWorkItem?.cancel()
        tearDownRecognition()
    }

    /// Applies the server's selected language to both STT and TTS. A recognizer
    /// is recreated only when its locale really changes.
    func setLanguage(conversationLanguage rawLanguage: String, sttLocale rawSTT: String?, ttsLocale rawTTS: String?) {
        let language = VoiceLocale.language(rawLanguage)
        let nextSTT = VoiceLocale.canonical(rawSTT, for: language)
        let nextTTS = VoiceLocale.canonical(rawTTS, for: language)
        let recognizerChanged = nextSTT != sttLocale || recognizer == nil

        conversationLanguage = language
        sttLocale = nextSTT
        ttsLocale = nextTTS
        guard recognizerChanged else { return }

        let shouldResume = wantsListening
        tearDownRecognition()
        let nextRecognizer = SFSpeechRecognizer(locale: Locale(identifier: nextSTT))
        nextRecognizer?.delegate = self
        recognizer = nextRecognizer
        onAvailabilityChanged?(nextRecognizer?.isAvailable == true)
        if shouldResume { scheduleRestart(after: 0.05) }
    }

    func requestAccess(completion: @escaping (Bool) -> Void) {
        AVAudioApplication.requestRecordPermission { [weak self] micOK in
            SFSpeechRecognizer.requestAuthorization { status in
                DispatchQueue.main.async {
                    let speechOK = status == .authorized && self?.recognizer?.isAvailable == true
                    if !micOK {
                        self?.onError?("Microphone permission was not granted.")
                    } else if status != .authorized {
                        self?.onError?("Speech recognition permission was not granted.")
                    } else if !speechOK {
                        self?.onError?("Speech recognition is unavailable for the selected language.")
                    }
                    completion(micOK && speechOK)
                }
            }
        }
    }

    func startListening() {
        wantsListening = true
        scheduleRestart(after: 0)
    }

    func stopListening() {
        wantsListening = false
        restartWorkItem?.cancel()
        restartWorkItem = nil
        tearDownRecognition()
    }

    /// Keep the microphone path fresh at the beginning of playback. With
    /// `.voiceChat`/voice processing this permits genuine barge-in while the
    /// transcript-level echo guard rejects the app's own TTS.
    func prepareForPlayback() {
        guard wantsListening else { return }
        tearDownRecognition()
        scheduleRestart(after: 0.03)
    }

    func stopSpeaking() {
        speechBuffer.removeAll()
        expectedSeq = 0
        finishedTurn = nil
        speaking = false
        synthesizer.stopSpeaking(at: .immediate)
    }

    func enqueue(text: String, seq: Int, turn: Int, conversationLanguage: String, ttsLocale: String) {
        setLanguage(conversationLanguage: conversationLanguage, sttLocale: nil, ttsLocale: ttsLocale)
        guard turn >= playTurn else { return }
        if turn != playTurn {
            playTurn = turn
            expectedSeq = 0
            finishedTurn = nil
            idleNotifiedForTurn = -1
            speechBuffer.removeAll()
            prepareForPlayback()
        }
        // A replayed WebSocket event must not cause a duplicate utterance.
        guard seq >= expectedSeq, speechBuffer[seq] == nil else { return }
        speechBuffer[seq] = text
        pump()
    }

    func finishTurn(_ turn: Int) {
        guard turn == playTurn else { return }
        finishedTurn = turn
        pump()
    }

    private func pump() {
        guard !speaking else { return }
        guard let text = speechBuffer.removeValue(forKey: expectedSeq) else {
            notifyIdleIfFinished()
            return
        }
        expectedSeq += 1
        speaking = true
        let utterance = AVSpeechUtterance(string: text)
        utterance.rate = speechRate(for: conversationLanguage)
        utterance.pitchMultiplier = 1.0
        utterance.preUtteranceDelay = expectedSeq == 1 ? 0 : 0.03
        utterance.postUtteranceDelay = 0.08
        utterance.voice = preferredVoice(language: conversationLanguage, requestedLocale: ttsLocale)
        synthesizer.speak(utterance)
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        DispatchQueue.main.async { [weak self] in
            self?.speaking = false
            self?.pump()
        }
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        DispatchQueue.main.async { [weak self] in
            self?.speaking = false
            self?.pump()
        }
    }

    private func notifyIdleIfFinished() {
        guard finishedTurn == playTurn, speechBuffer.isEmpty, idleNotifiedForTurn != playTurn else { return }
        idleNotifiedForTurn = playTurn
        onSpeakIdle?()
    }

    private func speechRate(for language: String) -> Float {
        switch language {
        case "de": return 0.46
        case "fr": return 0.47
        default: return 0.49
        }
    }

    private func preferredVoice(language: String, requestedLocale: String) -> AVSpeechSynthesisVoice? {
        let voices = AVSpeechSynthesisVoice.speechVoices()
        for locale in VoiceLocale.speechCandidates(language: language, requested: requestedLocale) {
            let matching = voices.filter {
                $0.language.replacingOccurrences(of: "_", with: "-").caseInsensitiveCompare(locale) == .orderedSame
            }
            if let voice = matching.sorted(by: { $0.quality.rawValue > $1.quality.rawValue }).first {
                return voice
            }
        }
        return AVSpeechSynthesisVoice(language: requestedLocale)
            ?? AVSpeechSynthesisVoice(language: VoiceLocale.defaults[language] ?? "en-US")
    }

    private func scheduleRestart(after delay: TimeInterval) {
        guard wantsListening else { return }
        restartWorkItem?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.beginRecognition() }
        restartWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func beginRecognition() {
        guard wantsListening, !isStarting else { return }
        guard let recognizer, recognizer.isAvailable else {
            onAvailabilityChanged?(false)
            onError?("Speech recognition is unavailable for \(sttLocale).")
            return
        }
        isStarting = true
        defer { isStarting = false }
        tearDownRecognition()
        guard wantsListening else { return }

        let session = AVAudioSession.sharedInstance()
        do {
            try session.setCategory(.playAndRecord, mode: .voiceChat, options: [.defaultToSpeaker, .allowBluetooth])
            try session.setActive(true, options: .notifyOthersOnDeactivation)
        } catch {
            onError?("Could not start the microphone: \(error.localizedDescription)")
            scheduleRestart(after: 1.0)
            return
        }

        let nextRequest = SFSpeechAudioBufferRecognitionRequest()
        nextRequest.shouldReportPartialResults = true
        request = nextRequest

        let input = audioEngine.inputNode
        if #available(iOS 13.0, *) { try? input.setVoiceProcessingEnabled(true) }
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0 else {
            onError?("The microphone has no usable audio format.")
            tearDownRecognition()
            return
        }
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            nextRequest.append(buffer)
        }
        tapInstalled = true
        audioEngine.prepare()
        do {
            try audioEngine.start()
        } catch {
            onError?("Could not start audio capture: \(error.localizedDescription)")
            tearDownRecognition()
            scheduleRestart(after: 1.0)
            return
        }

        recognitionGeneration += 1
        let generation = recognitionGeneration
        recognitionTask = recognizer.recognitionTask(with: nextRequest) { [weak self] result, error in
            DispatchQueue.main.async {
                self?.handleRecognition(result: result, error: error, generation: generation)
            }
        }
        scheduleRecognitionTimeout(for: generation)
    }

    private func handleRecognition(result: SFSpeechRecognitionResult?, error: Error?, generation: Int) {
        guard wantsListening, generation == recognitionGeneration else { return }
        if let result {
            let text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
            if result.isFinal {
                completeRecognition(generation, error: nil)
                let normalized = normalize(text)
                let duplicate = !normalized.isEmpty && normalized == lastFinal && Date().timeIntervalSince(lastFinalAt) < 1.2
                if !normalized.isEmpty && !duplicate {
                    lastFinal = normalized
                    lastFinalAt = Date()
                    onFinal?(text)
                }
            } else if !text.isEmpty {
                let normalized = normalize(text)
                if normalized != lastPartial {
                    lastPartial = normalized
                    onPartial?(text)
                }
            }
        }
        if let error { completeRecognition(generation, error: error) }
    }

    private func completeRecognition(_ generation: Int, error: Error?) {
        guard completedGeneration != generation else { return }
        completedGeneration = generation
        timeoutWorkItem?.cancel()
        if let error, !isExpectedCancellation(error) {
            onError?("Speech recognition stopped: \(error.localizedDescription)")
        }
        scheduleRestart(after: error == nil ? 0.15 : 0.5)
    }

    private func scheduleRecognitionTimeout(for generation: Int) {
        timeoutWorkItem?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.wantsListening, generation == self.recognitionGeneration else { return }
            self.completeRecognition(generation, error: nil)
        }
        timeoutWorkItem = work
        // iOS recognition sessions may be terminated around one minute. Rotate
        // proactively so the next utterance does not fall into a dead session.
        DispatchQueue.main.asyncAfter(deadline: .now() + 52, execute: work)
    }

    private func tearDownRecognition() {
        recognitionGeneration += 1
        timeoutWorkItem?.cancel()
        timeoutWorkItem = nil
        recognitionTask?.cancel()
        recognitionTask = nil
        request?.endAudio()
        request = nil
        if audioEngine.isRunning { audioEngine.stop() }
        if tapInstalled {
            audioEngine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
    }

    private func isExpectedCancellation(_ error: Error) -> Bool {
        let nsError = error as NSError
        return nsError.domain == NSCocoaErrorDomain && nsError.code == NSUserCancelledError
    }

    private func normalize(_ text: String) -> String {
        text.lowercased()
            .folding(options: [.diacriticInsensitive, .caseInsensitive], locale: .current)
            .components(separatedBy: CharacterSet.alphanumerics.inverted)
            .filter { !$0.isEmpty }
            .joined(separator: " ")
    }

    func speechRecognizer(_ speechRecognizer: SFSpeechRecognizer, availabilityDidChange available: Bool) {
        DispatchQueue.main.async { [weak self] in
            self?.onAvailabilityChanged?(available)
            if !available { self?.onError?("Speech recognition is temporarily unavailable.") }
        }
    }

    @objc private func appWillResignActive() {
        resumeAfterForeground = wantsListening
        if wantsListening { stopListening() }
    }

    @objc private func appDidBecomeActive() {
        guard resumeAfterForeground else { return }
        resumeAfterForeground = false
        startListening()
    }
}
