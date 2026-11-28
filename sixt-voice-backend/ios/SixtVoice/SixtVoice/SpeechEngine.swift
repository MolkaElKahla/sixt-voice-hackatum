import AVFoundation
import Foundation
import Speech

/// On-device speech. Partials stream out while the person is still talking.
/// Spoken replies are queued by `seq` and thrown away on barge-in.
final class SpeechEngine: NSObject, AVSpeechSynthesizerDelegate {
    var onPartial: ((String) -> Void)?
    var onFinal: ((String) -> Void)?
    var onSpeakIdle: (() -> Void)?

    private let audioEngine = AVAudioEngine()
    private let synthesizer = AVSpeechSynthesizer()
    private let recognizer = SFSpeechRecognizer()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var recognitionTask: SFSpeechRecognitionTask?
    private var tapInstalled = false
    private var listening = false
    private var restarting = false

    private var speechBuffer: [Int: String] = [:]
    private var expectedSeq = 0
    private var playTurn = -1
    private var speaking = false

    override init() {
        super.init()
        synthesizer.delegate = self
    }

    func requestAccess(completion: @escaping (Bool) -> Void) {
        AVAudioApplication.requestRecordPermission { micOK in
            SFSpeechRecognizer.requestAuthorization { status in
                DispatchQueue.main.async {
                    completion(micOK && status == .authorized)
                }
            }
        }
    }

    func startListening() {
        listening = true
        beginRecognition()
    }

    func stopListening() {
        listening = false
        tearDownRecognition()
    }

    /// Fresh recognition task so the mic does not replay what the bot just said.
    func prepareForPlayback() {
        guard listening else { return }
        beginRecognition()
    }

    func stopSpeaking() {
        speechBuffer.removeAll()
        expectedSeq = 0
        speaking = false
        synthesizer.stopSpeaking(at: .immediate)
    }

    func enqueue(text: String, seq: Int, turn: Int) {
        if turn != playTurn {
            playTurn = turn
            expectedSeq = 0
            speechBuffer.removeAll()
            prepareForPlayback()
        }
        speechBuffer[seq] = text
        pump()
    }

    private func pump() {
        guard !speaking, let text = speechBuffer[expectedSeq] else {
            if !speaking && speechBuffer[expectedSeq] == nil {
                onSpeakIdle?()
            }
            return
        }
        speechBuffer[expectedSeq] = nil
        expectedSeq += 1
        speaking = true
        let utterance = AVSpeechUtterance(string: text)
        utterance.rate = AVSpeechUtteranceDefaultSpeechRate
        if let voice = AVSpeechSynthesisVoice(language: Locale.current.identifier)
            ?? AVSpeechSynthesisVoice(language: "en-US") {
            utterance.voice = voice
        }
        synthesizer.speak(utterance)
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        speaking = false
        pump()
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        speaking = false
    }

    private func beginRecognition() {
        guard listening, !restarting else { return }
        restarting = true
        tearDownRecognition()
        restarting = false
        guard listening else { return }

        let session = AVAudioSession.sharedInstance()
        do {
            try session.setCategory(.playAndRecord, mode: .spokenAudio, options: [.defaultToSpeaker, .allowBluetooth])
            try session.setActive(true, options: .notifyOthersOnDeactivation)
        } catch {
            return
        }

        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        request = req

        let input = audioEngine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0 else { return }
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            req.append(buffer)
        }
        tapInstalled = true
        audioEngine.prepare()
        do {
            try audioEngine.start()
        } catch {
            tearDownRecognition()
            return
        }

        recognitionTask = recognizer?.recognitionTask(with: req) { [weak self] result, error in
            guard let self else { return }
            if let result {
                let text = result.bestTranscription.formattedString
                DispatchQueue.main.async {
                    if result.isFinal {
                        self.onFinal?(text)
                        self.scheduleRestart()
                    } else {
                        self.onPartial?(text)
                    }
                }
            } else if error != nil {
                DispatchQueue.main.async { self.scheduleRestart() }
            }
        }
    }

    private func scheduleRestart() {
        guard listening else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            self?.beginRecognition()
        }
    }

    private func tearDownRecognition() {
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
}
