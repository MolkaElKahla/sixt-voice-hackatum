import AppIntents

struct BookWithSixtIntent: AppIntent {
    static var title: LocalizedStringResource = "Book with Sixt"
    static var description = IntentDescription("Open Sixt and start a voice booking.")
    static var openAppWhenRun = true

    @MainActor
    func perform() async throws -> some IntentResult {
        SessionModel.shared.armFromSiri()
        return .result()
    }
}

struct SixtShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: BookWithSixtIntent(),
            phrases: [
                "Book with \(.applicationName)",
                "Book a car with \(.applicationName)",
            ],
            shortTitle: "Book a car",
            systemImageName: "car.fill"
        )
    }
}
