import DeskKit
import SwiftUI

@main struct IntegratorDeskApp: App {
    @State private var state = AppState()

    var body: some Scene {
        Window("Integrator Desk", id: "main") {
            RootView()
                .environment(state)
                .environment(\.openURL, OpenURLAction { state.open(link: $0) })
                .frame(minWidth: 980, minHeight: 620)
        }
        .defaultSize(width: 1320, height: 860)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("New Request…") { state.newRequest = Request(platform: state.content.platforms[0].id) }.keyboardShortcut("n")
                Button("New Customer…") { state.newCustomer = Customer() }.keyboardShortcut("n", modifiers: [.command, .shift])
                Divider()
                Button("Export Data…") { state.exportBook() }
                Button("Import Data…") { state.importBook() }
            }
            CommandMenu("Go") {
                ForEach(Array(Sidebar.items.enumerated()), id: \.offset) { i, item in
                    Button(item.title) { state.query = ""; state.nav = item.nav }
                        .keyboardShortcut(KeyEquivalent(Character("\(i + 1)")))
                }
            }
            CommandGroup(replacing: .help) {
                Button("Integrator Desk Help") { state.open(.guide("start-here", section: "")) }
            }
        }
        Settings { SettingsView().environment(state) }
    }
}
