import CRMKit
import SwiftUI

struct LoginView: View {
    @Environment(AppState.self) private var state
    @State private var email = ""
    @State private var password = ""

    var body: some View {
        @Bindable var state = state
        VStack(spacing: 18) {
            Image(systemName: "shippingbox.circle.fill").font(.system(size: 56)).foregroundStyle(.tint)
            Text("CargaMesh CRM").font(.largeTitle.weight(.semibold))
            Text("Courier Miami → República Dominicana").foregroundStyle(.secondary)
            Form {
                TextField("Servidor", text: $state.serverURL, prompt: Text("https://crm.tu-courier.com.do"))
                TextField("Correo", text: $email).textContentType(.username)
                SecureField("Contraseña", text: $password).textContentType(.password)
                    .onSubmit(submit)
            }
            .formStyle(.grouped)
            .frame(width: 420)
            if let error = state.error {
                Text(error).foregroundStyle(.red).multilineTextAlignment(.center).frame(width: 400)
            }
            Button(action: submit) {
                if state.busy { ProgressView().controlSize(.small) } else { Text("Entrar").frame(width: 120) }
            }
            .keyboardShortcut(.defaultAction)
            .controlSize(.large)
            .disabled(email.isEmpty || password.isEmpty || state.busy)
            if state.isLocalServer {
                Button("Volver al modo local") { state.showWelcome() }.buttonStyle(.link)
            }
        }
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onAppear { email = state.lastEmail }
    }

    private func submit() {
        Task {
            await state.login(email: email, password: password)
            password = ""
        }
    }
}
