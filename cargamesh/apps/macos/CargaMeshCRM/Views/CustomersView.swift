import CRMKit
import SwiftUI

struct CustomersView: View {
    @Environment(AppState.self) private var state
    @State private var items: [Customer] = []
    @State private var total = 0
    @State private var query = ""
    @State private var selection: Customer.ID?
    @State private var editing: CustomerEditorTarget?

    var body: some View {
        HSplitView {
            VStack(spacing: 0) {
                HStack {
                    TextField("Buscar por casillero, nombre, cédula/RNC, teléfono o correo", text: $query)
                        .onSubmit { Task { await load() } }
                    Text("\(total)").foregroundStyle(.secondary).monospacedDigit()
                    if state.can("customers.write") {
                        Button("Nuevo cliente", systemImage: "person.badge.plus") { editing = .new }
                    }
                }
                .padding(8)
                Table(items, selection: $selection) {
                    TableColumn("Casillero") { Text($0.casillero).monospaced() }.width(90)
                    TableColumn("Nombre") { Text($0.name) }
                    TableColumn("Documento") { Text("\($0.docType ?? "") \($0.docNumber ?? "")").monospaced() }
                    TableColumn("Teléfono") { Text($0.mobile ?? $0.phone ?? "") }
                    TableColumn("Ciudad") { Text($0.city ?? "") }
                    TableColumn("Tipo") { c in
                        Text(c.wantsFiscalCredit == true ? "Crédito fiscal" : "Consumo").foregroundStyle(.secondary)
                    }.width(100)
                    TableColumn("Estado") { StatusBadge($0.status == "active" ? "Activo" : $0.status, tone: $0.status == "active" ? .good : .warning) }.width(90)
                }
            }
            .frame(minWidth: 640)
            Group {
                if let id = selection {
                    CustomerDetail(id: id) { c in editing = .edit(c) }
                } else { EmptyDetail(text: "Seleccione un cliente") }
            }
            .frame(minWidth: 420)
        }
        .task(id: state.reloadToken) { await load() }
        .onAppear { if let id = state.focusCustomerId { selection = id; state.focusCustomerId = nil } }
        .sheet(item: $editing) { target in
            CustomerEditor(target: target) { saved in
                selection = saved.id
                Task { await load() }
            }
        }
    }

    private func load() async {
        if let page = await state.run({ [query] in try await $0.customers(q: query, limit: 300) }) {
            items = page.items
            total = page.total ?? items.count
        }
    }
}

enum CustomerEditorTarget: Identifiable {
    case new, edit(Customer)
    var id: String { if case .edit(let c) = self { c.id } else { "new" } }
}

struct CustomerDetail: View {
    let id: String
    var edit: (Customer) -> Void
    @Environment(AppState.self) private var state
    @State private var c: Customer?
    @State private var packages: [Package] = []
    @State private var statement: Statement?

    var body: some View {
        ScrollView {
            if let c {
                VStack(alignment: .leading, spacing: 14) {
                    HStack {
                        VStack(alignment: .leading) {
                            Text(c.name).font(.title2.weight(.semibold))
                            Text(c.casillero).font(.title3).monospaced().foregroundStyle(.secondary)
                        }
                        Spacer()
                        if state.can("customers.write") { Button("Editar") { edit(c) } }
                    }
                    if let s = c.stats {
                        HStack {
                            KPI(title: "En Miami", value: "\(s.packagesInMiami)")
                            KPI(title: "En camino / RD", value: "\(s.packagesInTransitOrDr)")
                            KPI(title: "Balance", value: Fmt.dop(s.balanceDop))
                        }
                    }
                    GroupBox("Datos") {
                        VStack(alignment: .leading, spacing: 4) {
                            Field(label: "Tipo", value: c.customerType == "company" ? "Empresa" : "Persona")
                            Field(label: "Documento", value: "\(c.docType ?? "") \(c.docNumber ?? "")")
                            if c.wantsFiscalCredit == true { Field(label: "Razón social (E31)", value: c.fiscalName ?? "") }
                            Field(label: "Correo", value: c.email ?? "")
                            Field(label: "Móvil / WhatsApp", value: "\(c.mobile ?? "") \(c.whatsapp ?? "")")
                            Field(label: "Dirección", value: [c.addressLine, c.sector, c.city, c.province].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: ", "))
                            Field(label: "Referencia", value: c.addressReference ?? "")
                            Field(label: "Entrega", value: c.deliveryMode == "home" ? "A domicilio" : "Retiro en sucursal")
                            Field(label: "Crédito", value: (c.paymentTermsDays ?? 0) > 0 ? "\(c.paymentTermsDays!) días · límite \(Fmt.dop(c.creditLimitDop))" : "Contado")
                            Field(label: "Notas", value: c.notes ?? "")
                        }
                    }
                    GroupBox("Paquetes recientes") {
                        ForEach(packages.prefix(15)) { p in
                            HStack {
                                Text(p.hawb ?? p.tracking).monospaced()
                                Text(p.description ?? "").lineLimit(1).foregroundStyle(.secondary)
                                Spacer()
                                StatusBadge.package(p.status)
                            }
                            .contentShape(Rectangle())
                            .onTapGesture(count: 2) { state.focusPackageId = p.id; state.nav = .packages }
                        }
                    }
                    if let st = statement, state.can("invoices.read") {
                        GroupBox("Estado de cuenta · balance \(Fmt.dop(st.balanceDop))") {
                            ForEach(Array(st.entries.suffix(20).enumerated()), id: \.offset) { _, e in
                                HStack {
                                    Text(Fmt.date(e.date, time: false)).frame(width: 90, alignment: .leading)
                                    Text(e.kind == "payment" ? "Pago \(e.reference)" : "\(e.kind == "credit_note" ? "N. crédito" : "Factura") \(e.encf.isEmpty ? e.reference : e.encf)")
                                    Spacer()
                                    Text(Fmt.dop(e.amountDop)).monospacedDigit()
                                    Text(Fmt.dop(e.balanceDop)).monospacedDigit().foregroundStyle(.secondary).frame(width: 120, alignment: .trailing)
                                }
                                .font(.callout)
                            }
                        }
                    }
                }
                .padding(16)
            } else {
                ProgressView().padding(40)
            }
        }
        .task(id: "\(id)|\(state.reloadToken)") {
            c = await state.run { [id] in try await $0.customer(id) }
            packages = await state.run { [id] in try await $0.packages(customerId: id, limit: 50).items } ?? []
            if state.can("invoices.read") { statement = await state.run { [id] in try await $0.statement(id) } }
        }
    }
}

struct CustomerEditor: View {
    let target: CustomerEditorTarget
    var saved: (Customer) -> Void
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var c = CustomerInput()
    @State private var branches: [Branch] = []

    var body: some View {
        VStack(spacing: 0) {
            Form {
                Section("Identificación") {
                    Picker("Tipo", selection: $c.customerType) {
                        Text("Persona").tag("individual"); Text("Empresa").tag("company")
                    }
                    .pickerStyle(.segmented)
                    if c.customerType == "company" {
                        TextField("Nombre comercial", text: $c.name)
                    } else {
                        TextField("Nombres", text: $c.firstName)
                        TextField("Apellidos", text: $c.lastName)
                    }
                    Picker("Documento", selection: $c.docType) {
                        Text("Cédula").tag("cedula"); Text("RNC").tag("rnc"); Text("Pasaporte").tag("passport")
                    }
                    TextField("Número", text: $c.docNumber)
                    Toggle("Solicita comprobante de crédito fiscal (E31)", isOn: $c.wantsFiscalCredit)
                    if c.wantsFiscalCredit { TextField("Razón social (como en la DGII)", text: $c.fiscalName) }
                }
                Section("Contacto") {
                    TextField("Correo", text: $c.email)
                    TextField("Móvil", text: $c.mobile)
                    TextField("WhatsApp", text: $c.whatsapp)
                    TextField("Teléfono fijo", text: $c.phone)
                    Picker("Idioma", selection: $c.preferredLanguage) { Text("Español").tag("es"); Text("English").tag("en") }
                    Toggle("Acepta promociones", isOn: $c.marketingOptIn)
                }
                Section("Dirección y entrega") {
                    TextField("Calle y número", text: $c.addressLine)
                    TextField("Sector", text: $c.sector)
                    TextField("Ciudad / municipio", text: $c.city)
                    TextField("Provincia", text: $c.province)
                    TextField("Referencia", text: $c.addressReference)
                    Picker("Sucursal", selection: $c.branchId) {
                        Text("—").tag(String?.none)
                        ForEach(branches.filter { $0.kind == "branch" }) { Text($0.name).tag(Optional($0.id)) }
                    }
                    Picker("Entrega", selection: $c.deliveryMode) { Text("Retiro en sucursal").tag("pickup"); Text("A domicilio").tag("home") }
                }
                Section("Cuenta") {
                    Stepper("Días de crédito: \(c.paymentTermsDays)", value: $c.paymentTermsDays, in: 0...120, step: 15)
                    MoneyField(title: "Límite de crédito (RD$)", text: $c.creditLimitDop)
                    Picker("Estado", selection: $c.status) {
                        Text("Activo").tag("active"); Text("Suspendido").tag("suspended"); Text("Cerrado").tag("closed")
                    }
                    TextField("Notas", text: $c.notes, axis: .vertical)
                }
            }
            .formStyle(.grouped)
            HStack {
                Button("Cancelar") { dismiss() }.keyboardShortcut(.cancelAction)
                Spacer()
                Button("Guardar") { Task { await save() } }.keyboardShortcut(.defaultAction)
            }
            .padding()
        }
        .frame(width: 520, height: 720)
        .task {
            if case .edit(let existing) = target { c = CustomerInput(existing) }
            branches = await state.run { try await $0.branches().items } ?? []
        }
    }

    private func save() async {
        let body = c
        let result: Customer? = switch target {
        case .new: await state.run { try await $0.createCustomer(body) }
        case .edit(let existing): await state.run { try await $0.updateCustomer(existing.id, body) }
        }
        if let result {
            state.flash("Cliente \(result.casillero) guardado")
            saved(result)
            dismiss()
        }
    }
}
