import DeskKit
import SwiftUI

struct SettingsView: View {
    @Environment(AppState.self) private var state
    @State private var confirm = false

    var body: some View {
        Form {
            Section("Projects") {
                LabeledContent("integrator-desk folder") {
                    VStack(alignment: .trailing) {
                        Text(state.deskRoot.path).textSelection(.enabled).foregroundStyle(.secondary)
                        Button("Choose…") { state.chooseDeskRoot() }
                    }
                }
                ForEach(state.content.platforms) { p in
                    let found = FileManager.default.fileExists(atPath: state.folder(p.id).path)
                    LabeledContent(p.name) {
                        Label(found ? "Found" : "Not found", systemImage: found ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(found ? .green : .orange)
                    }
                }
            }
            Section("Your data") {
                LabeledContent("Customers and requests") {
                    HStack {
                        Button("Export…") { state.exportBook() }
                        Button("Import…") { state.importBook() }
                    }
                }
                LabeledContent("Fictional customers") {
                    if state.hasDemo { Button("Remove…") { confirm = true } }
                    else { Button("Add") { state.change { $0.addDemo(state.content) } } }
                }
                Text("Everything you write is saved only on this Mac, in Library/Application Support/Integrator Desk.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
        .frame(width: 560, height: 430)
        .confirmationDialog("Remove the fictional customers and their requests?", isPresented: $confirm) {
            Button("Remove", role: .destructive) { state.change { $0.removeDemo() } }
        } message: { Text("Notes you wrote in those requests are deleted. Your own requests stay. The solved cases stay in the library.") }
    }
}
