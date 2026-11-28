import SwiftUI

struct ContentView: View {
    @ObservedObject private var model = SessionModel.shared
    @State private var typed = ""
    @State private var serverField = ""

    var body: some View {
        ZStack {
            LinearGradient(
                colors: [Color(red: 0.18, green: 0.07, blue: 0.02), Color(red: 0.05, green: 0.05, blue: 0.05)],
                startPoint: .top,
                endPoint: .center
            )
            .ignoresSafeArea()

            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    header
                    orb
                    transcript
                    composer
                    ticket
                    serverRow
                }
                .padding(24)
            }
        }
        .preferredColorScheme(.dark)
        .onAppear {
            serverField = model.serverURL
            model.consumePendingSiri()
        }
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline) {
            Text("SIXT")
                .font(.caption.weight(.heavy))
                .tracking(3)
            Text(phaseCopy)
                .foregroundStyle(.secondary)
            Spacer()
            Menu {
                Button("English") { model.selectConversationLanguage("en") }
                Button("Deutsch") { model.selectConversationLanguage("de") }
                Button("Français") { model.selectConversationLanguage("fr") }
            } label: {
                Text(model.conversationLanguage.uppercased())
                    .font(.caption2.weight(.bold))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Color.white.opacity(0.08), in: Capsule())
            }
            .accessibilityLabel("Conversation language")
            Text(model.connected ? "Live" : "Offline")
                .font(.caption2.weight(.semibold))
                .textCase(.uppercase)
                .foregroundStyle(model.connected ? Color(red: 0.84, green: 1, blue: 0.69) : .secondary)
        }
    }

    private var phaseCopy: String {
        switch model.phase {
        case .asleep: return "Tap the orb, or say Hey Sixt."
        case .listening: return "Listening"
        case .thinking: return "Thinking"
        case .speaking: return "Speaking"
        }
    }

    private var orb: some View {
        HStack {
            Spacer()
            Button(action: model.tapOrb) {
                Circle()
                    .fill(
                        RadialGradient(
                            colors: [Color(red: 1, green: 0.78, blue: 0.63), Color(red: 1, green: 0.37, blue: 0), Color(red: 0.76, green: 0.25, blue: 0)],
                            center: .init(x: 0.35, y: 0.3),
                            startRadius: 4,
                            endRadius: 90
                        )
                    )
                    .frame(width: 156, height: 156)
                    .shadow(color: Color(red: 1, green: 0.37, blue: 0).opacity(0.45), radius: 28, y: 16)
                    .scaleEffect(model.phase == .speaking ? 1.05 : 1)
                    .animation(model.phase == .listening ? .easeInOut(duration: 1.2).repeatForever(autoreverses: true) : .default, value: model.phase)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Talk to Sixt")
            Spacer()
        }
    }

    private var transcript: some View {
        VStack(spacing: 8) {
            if !model.you.isEmpty {
                Text(model.you)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity)
            }
            Text(model.caption)
                .font(.title3.weight(.semibold))
                .multilineTextAlignment(.center)
                .frame(maxWidth: .infinity, minHeight: 28)
            if !model.hint.isEmpty {
                Text(model.hint)
                    .font(.subheadline)
                    .foregroundStyle(Color(red: 1, green: 0.37, blue: 0))
                    .frame(maxWidth: .infinity)
            }
        }
    }

    private var composer: some View {
        HStack {
            TextField("An SUV to Salzburg this Friday, ski weekend", text: $typed)
                .textFieldStyle(.plain)
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .background(Color.white.opacity(0.06), in: Capsule())
                .onSubmit(sendTyped)
            Button("Send", action: sendTyped)
                .buttonStyle(.borderedProminent)
                .tint(.white)
                .foregroundStyle(.black)
        }
    }

    private var ticket: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("THIS TRIP")
                    .font(.caption.weight(.semibold))
                    .tracking(1.5)
                    .foregroundStyle(.secondary)
                Spacer()
                Text(pill)
                    .font(.caption2.weight(.semibold))
                    .textCase(.uppercase)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(pillBackground, in: Capsule())
                    .foregroundStyle(pillForeground)
            }
            if model.draft.hasFacts {
                fact("Pickup", model.draft.pickupLocation)
                fact("Drop-off", model.draft.pickupLocation == nil ? nil : (model.draft.dropoffLocation ?? "Same branch"))
                fact("From", pretty(model.draft.pickupAt))
                fact("Until", pretty(model.draft.dropoffAt))
                fact("Class", model.draft.vehicleClass)
                fact("Transmission", model.draft.transmission)
                fact("Car", model.draft.quoteOffer)
                fact("Price", model.draft.quotePrice)
                fact("Extras", model.draft.extras.isEmpty ? nil : model.draft.extras.map { $0.replacingOccurrences(of: "_", with: " ") }.joined(separator: ", "))
                fact("Trip", model.draft.tripSummary)
                fact("Confirmation", model.draft.confirmationNumber)
            } else {
                Text("Tell me where you're going. I'll fill this in as we talk.")
                    .foregroundStyle(.secondary)
            }
            Button(action: model.confirm) {
                Text(model.draft.status == "confirmed" ? (model.draft.confirmationNumber ?? "Booked") : "Confirm")
                    .fontWeight(.bold)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
            }
            .buttonStyle(.borderedProminent)
            .tint(Color(red: 1, green: 0.37, blue: 0))
            .foregroundStyle(Color(red: 0.1, green: 0.05, blue: 0.02))
            .disabled(model.draft.status != "awaiting_confirmation")
            Text("Nothing is booked until you tap Confirm.")
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity)
            Button("New booking", action: model.resetBooking)
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity)
        }
        .padding(20)
        .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 22))
        .overlay(RoundedRectangle(cornerRadius: 22).stroke(Color.white.opacity(0.08)))
    }

    private var serverRow: some View {
        HStack {
            TextField("ws://192.168.1.10:8000/ws", text: $serverField)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .font(.footnote)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(Color.white.opacity(0.06), in: Capsule())
            Button("Connect") { model.setServer(serverField) }
                .font(.footnote.weight(.semibold))
        }
    }

    private var pill: String {
        switch model.draft.status {
        case "quoted": return "Priced"
        case "awaiting_confirmation": return "Ready for you"
        case "confirmed": return "Booked"
        case "collecting": return model.draft.hasFacts ? "Building the trip" : "Waiting"
        default: return model.draft.status
        }
    }

    private var pillBackground: Color {
        switch model.draft.status {
        case "awaiting_confirmation": return Color(red: 1, green: 0.37, blue: 0)
        case "confirmed": return Color(red: 0.84, green: 1, blue: 0.69)
        default: return Color.white.opacity(0.08)
        }
    }

    private var pillForeground: Color {
        switch model.draft.status {
        case "awaiting_confirmation", "confirmed": return Color(red: 0.08, green: 0.08, blue: 0.08)
        default: return .secondary
        }
    }

    @ViewBuilder
    private func fact(_ label: String, _ value: String?) -> some View {
        if let value, !value.isEmpty {
            HStack {
                Text(label).foregroundStyle(.secondary)
                Spacer()
                Text(value).multilineTextAlignment(.trailing)
            }
            .font(.subheadline)
        }
    }

    private func pretty(_ iso: String?) -> String? {
        guard let iso else { return nil }
        let parser = DateFormatter()
        parser.locale = Locale(identifier: "en_US_POSIX")
        parser.dateFormat = "yyyy-MM-dd'T'HH:mm"
        guard let date = parser.date(from: iso) else { return iso }
        return date.formatted(date: .abbreviated, time: .shortened)
    }

    private func sendTyped() {
        let text = typed
        typed = ""
        model.submitTyped(text)
    }
}
