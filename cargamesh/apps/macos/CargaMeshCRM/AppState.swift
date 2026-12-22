import CRMKit
import Foundation
import Observation

enum NavItem: String, CaseIterable, Identifiable, Hashable {
    case dashboard, receive, packages, manifests, customers, invoices, received, expenses, accounting, cargamesh, settings
    var id: String { rawValue }

    var title: String {
        switch self {
        case .dashboard: "Inicio"
        case .receive: "Recepción Miami"
        case .packages: "Paquetes"
        case .manifests: "Manifiestos y vuelos"
        case .customers: "Clientes"
        case .invoices: "Facturación e-CF"
        case .received: "e-CF recibidos"
        case .expenses: "Gastos y suplidores"
        case .accounting: "Contabilidad DGII"
        case .cargamesh: "CargaMesh IA"
        case .settings: "Configuración"
        }
    }

    var icon: String {
        switch self {
        case .dashboard: "gauge.with.dots.needle.50percent"
        case .receive: "shippingbox.and.arrow.backward"
        case .packages: "shippingbox"
        case .manifests: "airplane.departure"
        case .customers: "person.2"
        case .invoices: "doc.text"
        case .received: "tray.and.arrow.down"
        case .expenses: "cart"
        case .accounting: "building.columns"
        case .cargamesh: "sparkles"
        case .settings: "gearshape"
        }
    }

    /// The permission that unlocks the screen (server enforces the same rules; this only hides what would fail).
    var permission: String {
        switch self {
        case .dashboard, .packages, .manifests: "packages.read"
        case .receive: "packages.write"
        case .customers: "customers.read"
        case .invoices, .received: "invoices.read"
        case .expenses: "expenses.write"
        case .accounting: "reports.read"
        case .cargamesh: "ai.use"
        case .settings: "settings.write"
        }
    }

    var group: String {
        switch self {
        case .dashboard: ""
        case .receive, .packages, .manifests: "Operaciones"
        case .customers, .invoices, .received, .expenses, .accounting: "Clientes y finanzas"
        case .cargamesh, .settings: "Sistema"
        }
    }
}

@Observable @MainActor
final class AppState {
    /// What the window shows before the user is in.
    enum Entry { case checking, welcome, login }

    var serverURL: String = UserDefaults.standard.string(forKey: "serverURL") ?? "http://127.0.0.1:8100"
    var lastEmail: String = UserDefaults.standard.string(forKey: "lastEmail") ?? ""
    /// Start the local stack automatically when the app opens (set after the first successful local start).
    var autoStartLocal: Bool = UserDefaults.standard.bool(forKey: "autoStartLocal") {
        didSet { UserDefaults.standard.set(autoStartLocal, forKey: "autoStartLocal") }
    }
    private(set) var client: CRMClient?
    private(set) var me: Me?
    private(set) var entry: Entry = .checking
    private(set) var localTenants: [LocalTenant] = []
    private(set) var signedInLocally = false
    var nav: NavItem = .dashboard
    var error: String?
    var notice: String?
    var busy = false
    /// Bumped by ⌘R; screens reload when it changes.
    var reloadToken = 0
    /// Opened from other screens (e.g. dashboard → package).
    var focusPackageId: String?
    var focusCustomerId: String?

    let stack = LocalStack()
    private let tokens = TokenStore()

    func can(_ permission: String) -> Bool { me?.permissions.contains(permission) ?? false }
    var visibleItems: [NavItem] { NavItem.allCases.filter { can($0.permission) } }
    var userName: String { me?.user?.fullName ?? me?.tenant.name ?? "" }

    private var account: String { "\(serverURL)|\(lastEmail.lowercased())" }
    private var url: URL? { URL(string: serverURL.trimmingCharacters(in: .whitespaces)) }

    var isLocalServer: Bool { ["127.0.0.1", "localhost", "::1"].contains(url?.host() ?? "") }

    /// App launch: saved session → local passwordless sign-in → (optionally) start the local stack → welcome screen.
    func restore() async {
        guard me == nil else { return }
        entry = .checking
        if let url, !lastEmail.isEmpty, let token = tokens.load(account: account) {
            let c = CRMClient(baseURL: url, token: token)
            if let me = try? await c.me() {
                enter(c, me, local: isLocalServer)
                return
            }
            tokens.delete(account: account)
        }
        guard isLocalServer else {
            entry = .login
            return
        }
        if await signInLocally() { return }
        entry = .welcome
        appLog.notice("welcome: autoStart=\(self.autoStartLocal) stackAvailable=\(self.stack.isAvailable)")
        if autoStartLocal, stack.isAvailable { await startLocalAndEnter() }
    }

    /// Starts the local server if it isn't running, then signs in without a password.
    func startLocalAndEnter(tenantId: String? = nil) async {
        guard let url else { return }
        busy = true
        defer { busy = false }
        if await stack.ensureRunning(crmURL: url) {
            if stack.isAvailable { autoStartLocal = true }
            if await !signInLocally(tenantId: tenantId) {
                error = "El servidor local está en línea pero no ofrece entrada automática (¿APP_ENV distinto de local?). Use \"Conectarse con usuario\"."
                entry = .login
            }
        }
    }

    /// Passwordless sign-in offered by a local development server (APP_ENV=local, this Mac only).
    @discardableResult
    func signInLocally(tenantId: String? = nil) async -> Bool {
        guard let url, isLocalServer else { return false }
        let anon = CRMClient(baseURL: url)
        guard await anon.isReachable(), let info = try? await anon.localSessionInfo(), info.available else { return false }
        localTenants = info.tenants
        let preferred = tenantId ?? UserDefaults.standard.string(forKey: "localTenant")
        let tenant = info.tenants.contains { $0.id == preferred } ? preferred : nil
        do {
            let r = try await anon.localSession(tenantId: tenant)
            let c = anon.with(token: r.token)
            let me = try await c.me()
            UserDefaults.standard.set(r.tenant.id, forKey: "localTenant")
            remember(email: r.user.email, token: r.token)
            enter(c, me, local: true)
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    func switchLocalTenant(_ id: String) async {
        try? await client?.logout()
        tokens.delete(account: account)
        me = nil
        _ = await signInLocally(tenantId: id)
    }

    func showLogin() { entry = .login; error = nil }
    func showWelcome() { entry = .welcome; error = nil }

    func login(email: String, password: String) async {
        guard let url, url.scheme != nil else {
            error = "La dirección del servidor no es válida."
            return
        }
        if url.scheme == "http", !isLocalServer {
            error = "Por seguridad, un servidor remoto debe usar https://."
            return
        }
        busy = true
        defer { busy = false }
        do {
            let anon = CRMClient(baseURL: url)
            let r = try await anon.login(email: email, password: password)
            let c = anon.with(token: r.token)
            let me = try await c.me()
            remember(email: email, token: r.token)
            enter(c, me, local: false)
        } catch {
            self.error = error.localizedDescription
        }
    }

    func logout() async {
        try? await client?.logout()
        tokens.delete(account: account)
        client = nil
        me = nil
        signedInLocally = false
        entry = isLocalServer ? .welcome : .login
    }

    func stopLocalServer() async {
        await logout()
        stack.stop()
        autoStartLocal = false
    }

    private func remember(email: String, token: String) {
        lastEmail = email
        UserDefaults.standard.set(serverURL, forKey: "serverURL")
        UserDefaults.standard.set(email, forKey: "lastEmail")
        tokens.save(token, account: account)
    }

    private func enter(_ c: CRMClient, _ me: Me, local: Bool) {
        client = c
        self.me = me
        signedInLocally = local
        error = nil
        if !visibleItems.contains(nav) { nav = visibleItems.first ?? .dashboard }
    }

    /// Runs an API call, surfacing errors in the banner. A 401 (expired/revoked session) signs the user out.
    @discardableResult
    func run<T: Sendable>(_ op: (CRMClient) async throws -> T) async -> T? {
        guard let client else { return nil }
        do {
            return try await op(client)
        } catch let e as APIError where e.isUnauthorized {
            await logout()
            error = e.message
        } catch {
            self.error = error.localizedDescription
        }
        return nil
    }

    func flash(_ text: String) {
        notice = text
        Task {
            try? await Task.sleep(for: .seconds(4))
            if notice == text { notice = nil }
        }
    }
}
