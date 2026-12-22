import AppKit
import CRMKit
import SwiftUI

/// First screen on a development Mac: one button starts the local CRM (if needed) and enters without a password.
struct WelcomeView: View {
    @Environment(AppState.self) private var state
    @State private var tenant = ""
    @State private var reachable = false

    var body: some View {
        @Bindable var state = state
        VStack(spacing: 18) {
            Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 128, height: 128)
            Text("CargaMesh CRM").font(.largeTitle.weight(.semibold))
            Text("Courier Miami → República Dominicana").foregroundStyle(.secondary)

            statusLine.frame(maxWidth: 460)

            if !state.localTenants.isEmpty {
                Picker("Courier", selection: $tenant) {
                    ForEach(state.localTenants) { Text($0.name).tag($0.id) }
                }
                .frame(width: 360)
            }

            Button {
                Task { await state.startLocalAndEnter(tenantId: tenant.isEmpty ? nil : tenant) }
            } label: {
                HStack {
                    if state.busy { ProgressView().controlSize(.small) }
                    Text(reachable ? "Entrar" : "Iniciar CRM local y entrar").frame(minWidth: 220)
                }
            }
            .controlSize(.extraLarge)
            .buttonStyle(.borderedProminent)
            .keyboardShortcut(.defaultAction)
            .disabled(state.busy || (!reachable && !state.stack.isAvailable))

            if state.stack.isAvailable {
                Toggle("Iniciar el servidor local automáticamente al abrir", isOn: $state.autoStartLocal)
                    .toggleStyle(.checkbox)
            }
            if let error = state.error {
                Text(error).foregroundStyle(.red).multilineTextAlignment(.center).frame(maxWidth: 460)
            }
            Divider().frame(width: 360)
            Button("Conectarse a un servidor de la empresa con usuario…") { state.showLogin() }.buttonStyle(.link)
            Text("Modo local: datos de demostración en esta Mac, entrada sin contraseña. Las facturas van al simulador DGII.")
                .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center).frame(maxWidth: 460)
        }
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task(id: state.stack.phase) {
            reachable = await CRMClientProbe(url: URL(string: state.serverURL) ?? URL(string: "http://127.0.0.1:8100")!).up()
            if tenant.isEmpty { tenant = UserDefaults.standard.string(forKey: "localTenant") ?? state.localTenants.first?.id ?? "" }
        }
    }

    @ViewBuilder private var statusLine: some View {
        switch state.stack.phase {
        case .installing:
            Label("Instalando dependencias (solo la primera vez)…", systemImage: "arrow.down.circle")
        case .starting:
            Label("Iniciando el CRM local y CargaMesh… (unos segundos)", systemImage: "hourglass")
        case .failed(let msg):
            VStack(spacing: 6) {
                Label("No se pudo iniciar el servidor local", systemImage: "exclamationmark.triangle.fill").foregroundStyle(.red)
                Text(msg).font(.caption.monospaced()).textSelection(.enabled).lineLimit(10)
                if let log = state.stack.logURL { Button("Abrir registro") { NSWorkspace.shared.open(log) }.buttonStyle(.link) }
            }
        case .idle, .running:
            if reachable {
                Label("Servidor local en línea (\(state.serverURL))", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
            } else if state.stack.isAvailable {
                Label("El servidor local está detenido", systemImage: "pause.circle")
            } else {
                Label("Servidor local detenido: inícielo con `make crm`", systemImage: "pause.circle")
            }
        }
    }
}
