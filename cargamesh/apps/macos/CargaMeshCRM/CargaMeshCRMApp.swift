import AppKit
import CRMKit
import SwiftUI

/// Owns the app state so the local server the app started can be stopped when the app quits.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    let state = AppState()

    func applicationWillTerminate(_ notification: Notification) {
        state.stack.stop()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

@main
struct CargaMeshCRMApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        let state = delegate.state
        WindowGroup("CargaMesh CRM") {
            Group {
                if state.me != nil {
                    RootView()
                } else {
                    switch state.entry {
                    case .checking: ProgressView("Abriendo CargaMesh CRM…").frame(maxWidth: .infinity, maxHeight: .infinity)
                    case .welcome: WelcomeView()
                    case .login: LoginView()
                    }
                }
            }
            .environment(state)
            .frame(minWidth: 1100, minHeight: 700)
            .task { await state.restore() }
        }
        .commands {
            CommandGroup(after: .sidebar) {
                Button("Actualizar") { state.reloadToken += 1 }.keyboardShortcut("r")
            }
            CommandMenu("Operaciones") {
                Button("Recibir paquete en Miami") { state.nav = .receive }.keyboardShortcut("n", modifiers: [.command, .shift])
                Button("Buscar cliente") { state.nav = .customers }.keyboardShortcut("k")
                Divider()
                if state.stack.ownsProcess {
                    Button("Detener servidor local") { Task { await state.stopLocalServer() } }
                }
                if let log = state.stack.logURL {
                    Button("Ver registro del servidor local") { NSWorkspace.shared.open(log) }
                }
                Button("Cerrar sesión") { Task { await state.logout() } }
            }
        }
    }
}
