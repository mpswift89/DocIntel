import CRMKit
import SwiftUI

struct InvoicesView: View {
    @Environment(AppState.self) private var state
    @State private var items: [Invoice] = []
    @State private var status: String?
    @State private var query = ""
    @State private var unpaid = false
    @State private var selection: Invoice.ID?
    @State private var showNew = false

    var body: some View {
        HSplitView {
            VStack(spacing: 0) {
                HStack {
                    Picker("Estado", selection: $status) {
                        Text("Todas").tag(String?.none)
                        ForEach(InvoiceStatus.labels.keys.sorted(), id: \.self) { Text(InvoiceStatus.label($0)).tag(Optional($0)) }
                    }
                    .frame(width: 240)
                    Toggle("Con balance", isOn: $unpaid)
                    TextField("Buscar número, e-NCF, cliente, RNC…", text: $query).onSubmit { Task { await load() } }
                    Button("Consultar DGII", systemImage: "arrow.triangle.2.circlepath") {
                        Task {
                            if let r = await state.run({ try await $0.refreshPending() }) {
                                state.flash("DGII: \(r["checked"]?.text ?? "0") consultadas, \(r["resubmitted"]?.text ?? "0") reenviadas, \(r["changed"]?.text ?? "0") cambiaron")
                                await load()
                            }
                        }
                    }
                    if state.can("invoices.issue") { Button("Nueva factura", systemImage: "plus") { showNew = true } }
                }
                .padding(8)
                Table(items, selection: $selection) {
                    TableColumn("e-NCF") { Text($0.encf.isEmpty ? $0.number : $0.encf).monospaced() }.width(min: 130)
                    TableColumn("Tipo") { Text($0.typeName) }.width(140)
                    TableColumn("Cliente") { Text($0.buyerName) }
                    TableColumn("Fecha") { Text(Fmt.date($0.issueDate, time: false)) }.width(90)
                    TableColumn("Total") { Text(Fmt.dop($0.totalDop)).monospacedDigit() }.width(120)
                    TableColumn("Balance") { Text(Fmt.dop($0.balanceDop)).monospacedDigit() }.width(120)
                    TableColumn("DGII") { StatusBadge.invoice($0.status) }.width(min: 150)
                }
            }
            .frame(minWidth: 720)
            Group {
                if let id = selection { InvoiceDetail(id: id) { Task { await load() } } } else { EmptyDetail(text: "Seleccione una factura") }
            }
            .frame(minWidth: 440)
        }
        .task(id: "\(status ?? "")|\(unpaid)|\(state.reloadToken)") { await load() }
        .sheet(isPresented: $showNew) { NewInvoiceSheet { inv in selection = inv.id; Task { await load() } } }
    }

    private func load() async {
        items = await state.run { [status, query, unpaid] in try await $0.invoices(status: status, q: query, unpaid: unpaid).items } ?? []
    }
}

struct NewInvoiceSheet: View {
    var created: (Invoice) -> Void
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var customers: [Customer] = []
    @State private var customer: Customer?
    @State private var packages: [Package] = []
    @State private var picked = Set<String>()
    @State private var credit = false
    @State private var working = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Nueva factura electrónica").font(.title3.weight(.semibold))
            if let c = customer {
                HStack {
                    Label("\(c.casillero) · \(c.name) · \(c.docNumber ?? "")", systemImage: "person.crop.circle")
                    Spacer()
                    Button("Cambiar") { customer = nil; packages = [] }
                }
                Text(c.wantsFiscalCredit == true ? "Se emitirá Crédito Fiscal (E31) a \(c.fiscalName ?? c.name)" : "Se emitirá Factura de Consumo (E32)")
                    .foregroundStyle(.secondary)
                List(packages, selection: $picked) { p in
                    HStack {
                        Text(p.hawb ?? "").monospaced()
                        Text(p.description ?? "").lineLimit(1)
                        Spacer()
                        Text(Fmt.usd(p.billingTotalUsd)).monospacedDigit()
                        StatusBadge.package(p.status)
                    }
                }
                .frame(minHeight: 240)
                if packages.isEmpty { Text("Este cliente no tiene paquetes con cargos pendientes de facturar.").foregroundStyle(.secondary) }
                Toggle("A crédito (\(c.paymentTermsDays ?? 0) días)", isOn: $credit).disabled((c.paymentTermsDays ?? 0) == 0)
            } else {
                TextField("Buscar cliente", text: $query).onSubmit { Task { customers = await state.run { [query] in try await $0.customers(q: query, limit: 20).items } ?? [] } }
                List(customers) { c in
                    Button("\(c.casillero) · \(c.name)") {
                        customer = c
                        Task {
                            packages = await state.run { try await $0.packages(customerId: c.id, uninvoiced: true, limit: 500).items } ?? []
                            picked = Set(packages.map(\.id))
                        }
                    }
                    .buttonStyle(.link)
                }
                .frame(minHeight: 240)
            }
            HStack {
                Button("Cancelar") { dismiss() }.keyboardShortcut(.cancelAction)
                Spacer()
                if working { ProgressView().controlSize(.small) }
                Button("Emitir y enviar a DGII") { Task { await issue() } }
                    .keyboardShortcut(.defaultAction)
                    .disabled(customer == nil || picked.isEmpty || working)
            }
        }
        .padding(20)
        .frame(width: 640, height: 520)
    }

    private func issue() async {
        guard let c = customer else { return }
        working = true
        defer { working = false }
        var body = InvoiceInput(customerId: c.id, packageIds: Array(picked))
        body.paymentType = credit ? 2 : 1
        if let inv = await state.run({ try await $0.createInvoice(body) }) {
            state.flash("\(inv.typeName) \(inv.encf): \(InvoiceStatus.label(inv.status))")
            created(inv)
            dismiss()
        }
    }
}

struct InvoiceDetail: View {
    let id: String
    var onChange: () -> Void
    @Environment(AppState.self) private var state
    @State private var inv: Invoice?
    @State private var pdf: Data?
    @State private var sheet: InvoiceAction?

    enum InvoiceAction: String, Identifiable { case pay, credit, void; var id: String { rawValue } }

    var body: some View {
        ScrollView {
            if let inv {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(alignment: .top) {
                        VStack(alignment: .leading) {
                            Text(inv.encf.isEmpty ? inv.number : inv.encf).font(.title2.weight(.semibold)).monospaced()
                            Text("\(inv.typeName) · \(inv.number)").foregroundStyle(.secondary)
                        }
                        Spacer()
                        StatusBadge.invoice(inv.status)
                    }
                    GroupBox("Comprador") {
                        VStack(alignment: .leading, spacing: 4) {
                            Field(label: "Nombre", value: inv.buyerName)
                            Field(label: "Documento", value: "\(inv.buyerDocType ?? "") \(inv.buyerDoc ?? "")")
                            Field(label: "Emisión / vence", value: "\(Fmt.date(inv.issueDate, time: false)) / \(Fmt.date(inv.dueDate, time: false))")
                            Field(label: "Condición", value: inv.paymentType == 2 ? "Crédito" : "Contado")
                        }
                    }
                    GroupBox("Detalle") {
                        VStack(alignment: .leading, spacing: 4) {
                            ForEach(inv.lines ?? [], id: \.lineNo) { l in
                                HStack {
                                    Text(l.description).lineLimit(2)
                                    Spacer()
                                    Text(l.billingIndicator == 1 ? "ITBIS 18%" : l.billingIndicator == 4 ? "Exento" : "Ind. \(l.billingIndicator)")
                                        .font(.caption).foregroundStyle(.secondary)
                                    Text(Fmt.dop(l.amountDop)).monospacedDigit().frame(width: 120, alignment: .trailing)
                                }
                                .font(.callout)
                            }
                            Divider()
                            Field(label: "Gravado", value: Fmt.dop(inv.taxedDop))
                            Field(label: "Exento", value: Fmt.dop(inv.exemptDop))
                            Field(label: "ITBIS", value: Fmt.dop(inv.itbisDop))
                            Field(label: "Total", value: "\(Fmt.dop(inv.totalDop))  (US$ \(inv.totalUsd) a \(inv.fxUsdDop))").bold()
                            Field(label: "Pagado / notas de crédito", value: "\(Fmt.dop(inv.paidDop)) / \(Fmt.dop(inv.creditedDop))")
                            Field(label: "Balance", value: Fmt.dop(inv.balanceDop)).bold()
                        }
                    }
                    GroupBox("DGII") {
                        VStack(alignment: .leading, spacing: 4) {
                            Field(label: "Ambiente", value: inv.dgiiEnvironment ?? "")
                            Field(label: "Vía", value: inv.dgiiRoute == "rfce" ? "Resumen de consumo (RFCE)" : "Recepción e-CF")
                            Field(label: "TrackId", value: inv.trackId ?? "")
                            Field(label: "Código de seguridad", value: inv.securityCode ?? "")
                            Field(label: "Firmada", value: Fmt.date(inv.signedAt))
                            ForEach(Array(inv.dgiiMessages.enumerated()), id: \.offset) { _, m in
                                Text("• \(m.valor ?? "")").font(.callout).foregroundStyle(inv.status == "rejected" ? .red : .secondary)
                            }
                            if let ref = inv.refEncf { Field(label: "Modifica", value: "\(ref) · \(inv.refReason ?? "")") }
                        }
                    }
                    actions(inv)
                    if let pays = inv.payments, !pays.isEmpty {
                        GroupBox("Pagos") {
                            ForEach(pays) { p in
                                HStack {
                                    Text(Fmt.date(p.paidOn, time: false))
                                    Text(DGIICodes.paymentMethods.first { $0.0 == p.method }?.1 ?? p.method)
                                    Text(p.reference).foregroundStyle(.secondary)
                                    Spacer()
                                    Text(Fmt.dop(p.amountDop)).monospacedDigit().strikethrough(p.voided)
                                    if !p.voided, state.can("invoices.void") {
                                        Button("Anular") { Task { if let u = await state.run({ try await $0.voidPayment(p.id) }) { self.inv = u; onChange() } } }
                                            .buttonStyle(.borderless)
                                    }
                                }
                            }
                        }
                    }
                    if let notes = inv.creditNotes, !notes.isEmpty {
                        GroupBox("Notas de crédito") {
                            ForEach(notes) { n in
                                HStack { Text(n.encf).monospaced(); Spacer(); Text(Fmt.dop(n.totalDop)); StatusBadge.invoice(n.status) }
                            }
                        }
                    }
                }
                .padding(16)
            } else {
                ProgressView().padding(40)
            }
        }
        .task(id: id) { inv = await state.run { [id] in try await $0.invoice(id) } }
        .sheet(item: Binding(get: { pdf.map { PDFItem(data: $0) } }, set: { if $0 == nil { pdf = nil } })) {
            PDFSheet(title: "Representación impresa", fileName: "\(inv?.encf ?? "factura").pdf", data: $0.data)
        }
        .sheet(item: $sheet) { action in
            if let inv { InvoiceActionSheet(action: action, invoice: inv) { u in self.inv = u; onChange() } }
        }
    }

    @ViewBuilder private func actions(_ inv: Invoice) -> some View {
        HStack {
            Button("Ver / imprimir", systemImage: "printer") { Task { pdf = await state.run { [id] in try await $0.invoicePDF(id) } } }
            if inv.status != "draft" {
                Button("XML firmado") {
                    Task { if let x = await state.run({ [id] in try await $0.invoiceXML(id) }) { Files.save(x, name: "\(inv.encf).xml", type: .xml) } }
                }
            }
            if inv.status == "draft", state.can("invoices.issue") { button("Emitir", "issue") }
            if inv.status == "signed", state.can("invoices.issue") { button("Reenviar a DGII", "submit") }
            if inv.status == "sent" { button("Consultar estado", "refresh") }
            if inv.isOpen, state.can("payments.write") { Button("Registrar pago", systemImage: "banknote") { sheet = .pay } }
            if inv.ecfType != 34, ["accepted", "accepted_conditional"].contains(inv.status), state.can("invoices.void") {
                Button("Nota de crédito") { sheet = .credit }
            }
            if ["draft", "signed", "rejected"].contains(inv.status), state.can("invoices.void") { Button("Anular", role: .destructive) { sheet = .void } }
        }
    }

    private func button(_ title: String, _ action: String) -> some View {
        Button(title) { Task { if let u = await state.run({ [id] in try await $0.invoiceAction(id, action) }) { inv = u; onChange() } } }
    }
}

struct InvoiceActionSheet: View {
    let action: InvoiceDetail.InvoiceAction
    let invoice: Invoice
    var done: (Invoice) -> Void
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var amount = ""
    @State private var method = "cash"
    @State private var reference = ""
    @State private var reason = ""
    @State private var code = 3
    @State private var voidType = "04"

    var body: some View {
        Form {
            switch action {
            case .pay:
                Text("Balance: \(Fmt.dop(invoice.balanceDop))")
                MoneyField(title: "Monto (RD$)", text: $amount)
                Picker("Forma de pago", selection: $method) { ForEach(DGIICodes.paymentMethods, id: \.0) { Text($0.1).tag($0.0) } }
                TextField("Referencia / autorización", text: $reference)
            case .credit:
                Picker("Motivo", selection: $code) { ForEach(DGIICodes.creditNoteCodes, id: \.0) { Text($0.1).tag($0.0) } }
                TextField("Razón (aparece en el e-CF)", text: $reason)
                MoneyField(title: "Monto (RD$, vacío = total)", text: $amount)
            case .void:
                Text("La secuencia \(invoice.encf.isEmpty ? "(ninguna)" : invoice.encf) se reportará en el 608.")
                Picker("Tipo de anulación", selection: $voidType) { ForEach(DGIICodes.voidTypes, id: \.0) { Text("\($0.0) · \($0.1)").tag($0.0) } }
                TextField("Razón", text: $reason)
            }
            HStack {
                Button("Cancelar") { dismiss() }.keyboardShortcut(.cancelAction)
                Spacer()
                Button("Confirmar") { Task { await submit() } }.keyboardShortcut(.defaultAction)
            }
        }
        .formStyle(.grouped)
        .frame(width: 460)
        .padding()
        .onAppear { if action == .pay { amount = invoice.balanceDop } }
    }

    private func submit() async {
        let id = invoice.id
        let result: Invoice? = switch action {
        case .pay: await state.run { [amount, method, reference] in try await $0.pay(id, amountDop: amount, method: method, reference: reference) }
        case .credit:
            await creditNote(id)
        case .void: await state.run { [voidType, reason] in try await $0.voidInvoice(id, type: voidType, reason: reason) }
        }
        if let result { done(result); dismiss() }
    }

    private func creditNote(_ id: String) async -> Invoice? {
        let amountDop = amount.isEmpty ? nil : amount
        guard let note = await state.run({ [reason, code] in try await $0.creditNote(id, reason: reason, code: code, amountDop: amountDop) })
        else { return nil }
        state.flash("Nota de crédito \(note.encf): \(InvoiceStatus.label(note.status))")
        return await state.run { try await $0.invoice(id) }
    }
}
