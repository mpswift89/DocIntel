import CRMKit
import SwiftUI

struct SettingsView: View {
    @State private var tab = "company"
    var body: some View {
        TabView(selection: $tab) {
            CompanySettings().tabItem { Text("Empresa y DGII") }.tag("company")
            RangesSettings().tabItem { Text("Secuencias e-NCF") }.tag("ranges")
            FxSettings().tabItem { Text("Tasa del dólar") }.tag("fx")
            UsersSettings().tabItem { Text("Usuarios") }.tag("users")
        }
        .padding()
    }
}

struct CompanySettings: View {
    @Environment(AppState.self) private var state
    @State private var c: Company?
    @State private var certPassword = ""

    var body: some View {
        if let binding = Binding($c) {
            Form {
                Section("Emisor (como aparece en la DGII)") {
                    TextField("RNC", text: binding.rnc)
                    TextField("Razón social", text: binding.legalName)
                    TextField("Nombre comercial", text: binding.tradeName)
                    TextField("Dirección", text: binding.address)
                    TextField("Código municipio", text: binding.municipioCode)
                    TextField("Código provincia", text: binding.provinciaCode)
                    TextField("Teléfono", text: binding.phone)
                    TextField("Correo", text: binding.email)
                    TextField("Actividad económica", text: binding.economicActivity)
                    TextField("Pie de factura", text: binding.invoiceFooter, axis: .vertical)
                }
                Section("Facturación electrónica") {
                    Picker("Ambiente DGII", selection: binding.dgiiEnvironment) {
                        Text("Simulador local (sin validez)").tag("simulator")
                        Text("TesteCF (pruebas DGII)").tag("testecf")
                        Text("CerteCF (certificación)").tag("certecf")
                        Text("eCF (producción)").tag("ecf")
                    }
                    Picker("Aranceles en la factura", selection: binding.dutiesBillingIndicator) {
                        Text("Exento (indicador 4)").tag(4); Text("No facturable (indicador 0)").tag(0)
                    }
                    Toggle("Incluir e-CF en el 607", isOn: binding.includeEcfIn607)
                    Toggle("Emitir e-CF automáticamente cuando CargaMesh cobra", isOn: binding.autoIssueOnBilling)
                }
                Section("Certificado digital para firmar") {
                    if let cert = c?.certificate, cert.installed {
                        Label(cert.subject, systemImage: cert.isTest ? "exclamationmark.triangle" : "checkmark.seal")
                        Text("Vence: \(Fmt.date(cert.expiresAt, time: false))").foregroundStyle(.secondary)
                    } else {
                        Text("Sin certificado. En el simulador se usa uno de prueba; para TesteCF/eCF instale el .p12 de la empresa.")
                            .foregroundStyle(.secondary)
                    }
                    SecureField("Contraseña del .p12", text: $certPassword)
                    Button("Instalar certificado .p12…") {
                        guard let data = Files.open(types: [.p12, .data]) else { return }
                        let pw = certPassword
                        Task {
                            if let updated = await state.run({ try await $0.installCertificate(p12: data, password: pw) }) {
                                c = updated; certPassword = ""; state.flash("Certificado instalado")
                            }
                        }
                    }
                    .disabled(certPassword.isEmpty)
                }
                Button("Guardar") {
                    guard let body = c else { return }
                    Task { if let saved = await state.run({ try await $0.saveCompany(body) }) { c = saved; state.flash("Configuración guardada") } }
                }
                .keyboardShortcut("s")
            }
            .formStyle(.grouped)
        } else {
            ProgressView().task { c = await state.run { try await $0.company() } }
        }
    }
}

struct RangesSettings: View {
    @Environment(AppState.self) private var state
    @State private var ranges: [NcfRange] = []
    @State private var type = 32
    @State private var from = 1
    @State private var to = 1000
    @State private var expires = Calendar.current.date(byAdding: .year, value: 1, to: .now)!
    @State private var ref = ""

    var body: some View {
        VStack(alignment: .leading) {
            Table(ranges) {
                TableColumn("Tipo") { Text(EcfType.name($0.ecfType)) }
                TableColumn("Desde – hasta") { Text("\($0.seqFrom) – \($0.seqTo)").monospacedDigit() }
                TableColumn("Próximo") { Text("\($0.nextSeq)").monospacedDigit() }
                TableColumn("Disponibles") { r in Text("\(r.remaining)").monospacedDigit().foregroundStyle(r.remaining < 100 ? .red : .primary) }
                TableColumn("Vence") { Text(Fmt.date($0.expiresOn, time: false)) }
                TableColumn("Autorización") { Text($0.authorizationRef) }
                TableColumn("") { r in
                    if r.active {
                        Button("Desactivar") { Task { await state.run { try await $0.deactivateRange(r.id) }; await load() } }.buttonStyle(.borderless)
                    } else { Text("Inactiva").foregroundStyle(.secondary) }
                }
            }
            GroupBox("Agregar rango autorizado por la DGII") {
                HStack {
                    Picker("Tipo", selection: $type) { ForEach([31, 32, 33, 34], id: \.self) { Text(EcfType.name($0)).tag($0) } }.frame(width: 240)
                    TextField("Desde", value: $from, format: .number).frame(width: 90)
                    TextField("Hasta", value: $to, format: .number).frame(width: 90)
                    DatePicker("Vence", selection: $expires, displayedComponents: .date)
                    TextField("No. autorización", text: $ref)
                    Button("Agregar") {
                        Task {
                            await state.run { [type, from, to, expires, ref] in try await $0.addNcfRange(type: type, from: from, to: to, expires: Fmt.apiDate(expires), ref: ref) }
                            await load()
                        }
                    }
                }
            }
        }
        .task { await load() }
    }

    private func load() async { ranges = await state.run { try await $0.ncfRanges().items } ?? [] }
}

struct FxSettings: View {
    @Environment(AppState.self) private var state
    @State private var rates: [FxRate] = []
    @State private var day = Date.now
    @State private var rate = ""

    var body: some View {
        VStack(alignment: .leading) {
            HStack {
                DatePicker("Día", selection: $day, displayedComponents: .date)
                MoneyField(title: "RD$ por US$ (tasa del BCRD)", text: $rate).frame(width: 220)
                Button("Guardar tasa") {
                    Task { await state.run { [day, rate] in try await $0.setFxRate(day: Fmt.apiDate(day), usdDop: rate) }; await load() }
                }
                .disabled(rate.decimal <= 0)
            }
            Table(rates) {
                TableColumn("Día") { Text(Fmt.date($0.day, time: false)) }
                TableColumn("RD$ / US$") { Text($0.usdDop).monospacedDigit() }
                TableColumn("Fuente") { Text($0.source) }
            }
        }
        .task { await load() }
    }

    private func load() async { rates = await state.run { try await $0.fxRates().items } ?? [] }
}

extension FxRate: @retroactive Identifiable { public var id: String { day } }

struct UsersSettings: View {
    @Environment(AppState.self) private var state
    @State private var users: [User] = []
    @State private var email = ""
    @State private var name = ""
    @State private var role = "customer_service"
    @State private var password = ""
    private let roles = ["admin", "manager", "accounting", "warehouse_mia", "operations_dr", "cashier", "customer_service", "driver"]

    var body: some View {
        VStack(alignment: .leading) {
            if state.can("users.manage") {
                Table(users) {
                    TableColumn("Nombre") { Text($0.fullName) }
                    TableColumn("Correo") { Text($0.email) }
                    TableColumn("Rol") { Text($0.role) }
                    TableColumn("Último acceso") { Text(Fmt.date($0.lastLoginAt)) }
                    TableColumn("Activo") { u in
                        Toggle("", isOn: Binding(get: { u.active }, set: { v in
                            var copy = u; copy.active = v
                            Task { await state.run { try await $0.updateUser(copy) }; await load() }
                        }))
                        .disabled(u.id == state.me?.user?.id)
                    }
                }
                GroupBox("Nuevo usuario") {
                    HStack {
                        TextField("Nombre", text: $name)
                        TextField("Correo", text: $email)
                        Picker("Rol", selection: $role) { ForEach(roles, id: \.self) { Text($0) } }.frame(width: 200)
                        SecureField("Contraseña inicial (10+)", text: $password)
                        Button("Crear") {
                            Task {
                                if await state.run({ [email, name, role, password] in try await $0.createUser(email: email, name: name, role: role, password: password) }) != nil {
                                    email = ""; name = ""; password = ""
                                    await load()
                                }
                            }
                        }
                        .disabled(email.isEmpty || name.isEmpty || password.count < 10)
                    }
                }
            } else {
                Text("Su rol no administra usuarios.").foregroundStyle(.secondary)
            }
            ChangePasswordBox()
        }
        .task { if state.can("users.manage") { await load() } }
    }

    private func load() async { users = await state.run { try await $0.users().items } ?? [] }
}

struct ChangePasswordBox: View {
    @Environment(AppState.self) private var state
    @State private var current = ""
    @State private var new = ""

    var body: some View {
        GroupBox("Cambiar mi contraseña") {
            HStack {
                SecureField("Actual", text: $current)
                SecureField("Nueva (10+, letras y números)", text: $new)
                Button("Cambiar") {
                    Task {
                        if await state.run({ [current, new] in try await $0.changePassword(current: current, new: new) }) != nil {
                            await state.logout()
                            state.error = "Contraseña cambiada. Entre de nuevo con la nueva contraseña."
                        }
                    }
                }
                .disabled(current.isEmpty || new.count < 10)
            }
        }
    }
}
