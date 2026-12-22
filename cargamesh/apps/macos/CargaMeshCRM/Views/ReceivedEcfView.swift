import CRMKit
import SwiftUI

/// Invoices other companies send to our receiver. Approving one signs the commercial approval and records the expense.
struct ReceivedEcfView: View {
    @Environment(AppState.self) private var state
    @State private var filter = "received"
    @State private var query = ""
    @State private var items: [ReceivedEcf] = []
    @State private var pending = 0
    @State private var selection: ReceivedEcf.ID?
    @State private var address: ReceiverAddress?

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Picker("Estado", selection: $filter) {
                    Text("Por decidir (\(pending))").tag("received")
                    Text("Aprobados").tag("approved")
                    Text("Rechazados").tag("rejected")
                    Text("Todos").tag("")
                }
                .pickerStyle(.segmented).fixedSize().labelsHidden()
                TextField("Buscar suplidor, RNC o e-NCF", text: $query).frame(maxWidth: 260).onSubmit { Task { await load() } }
                Spacer()
            }
            .padding(8)
            if let address { addressBar(address) }
            HSplitView {
                Table(items, selection: $selection) {
                    TableColumn("Recibido") { Text(Fmt.date($0.receivedAt)) }.width(120)
                    TableColumn("Suplidor") { Text($0.issuerName) }
                    TableColumn("e-NCF") { Text($0.encf).monospaced() }.width(125)
                    TableColumn("Total") { Text(Fmt.dop($0.totalDop)).monospacedDigit() }.width(110)
                    TableColumn("Estado") { ReceivedEcfView.badge($0) }.width(130)
                }
                .frame(minWidth: 520)
                .overlay { if items.isEmpty { ContentUnavailableView("No hay e-CF en esta lista", systemImage: "tray") } }
                Group {
                    if let item = items.first(where: { $0.id == selection }) {
                        ReceivedEcfDetail(item: item) { Task { await load() } }.id(item.id + item.status + item.deliveryError)
                    } else {
                        EmptyDetail(text: "Seleccione un e-CF")
                    }
                }
                .frame(minWidth: 340, idealWidth: 400)
            }
        }
        .task(id: "\(state.reloadToken)\(filter)") { await load() }
    }

    private func addressBar(_ a: ReceiverAddress) -> some View {
        HStack {
            Image(systemName: a.ready ? "checkmark.circle.fill" : "exclamationmark.triangle.fill").foregroundStyle(a.ready ? .green : .orange)
            Text("Dirección para el directorio de DGII:")
            Text(a.baseUrl).monospaced().textSelection(.enabled)
            if !a.ready { Text(a.problems.joined(separator: " · ")).foregroundStyle(.secondary) }
            Spacer()
        }
        .font(.callout).padding(.horizontal, 10).padding(.bottom, 8)
    }

    static func badge(_ r: ReceivedEcf) -> StatusBadge {
        switch r.status {
        case "approved" where !r.deliveryError.isEmpty: StatusBadge("Aprobado, sin enviar", tone: .warning)
        case "rejected" where !r.deliveryError.isEmpty: StatusBadge("Rechazado, sin enviar", tone: .warning)
        case "approved": StatusBadge("Aprobado", tone: .good)
        case "rejected": StatusBadge("Rechazado", tone: .critical)
        default: StatusBadge("Por decidir", tone: .info)
        }
    }

    private func load() async {
        let page = await state.run { [filter, query] in
            try await $0.receivedEcf(status: filter.isEmpty ? nil : filter, q: query.isEmpty ? nil : query)
        }
        items = page?.items ?? []
        pending = page?.pending ?? 0
        address = await state.run { try await $0.receiverAddress() }
    }
}

struct ReceivedEcfDetail: View {
    let item: ReceivedEcf
    var changed: () -> Void
    @Environment(AppState.self) private var state
    @State private var decision = ReceivedEcfDecision(decision: "approve")
    @State private var reason = ""
    @State private var busy = false

    private var canDecide: Bool { state.me?.permissions.contains("expenses.write") ?? false }

    var body: some View {
        Form {
            Section {
                Field(label: "Suplidor", value: item.issuerName)
                Field(label: "RNC", value: item.issuerRnc)
                Field(label: "e-NCF", value: item.encf)
                Field(label: "Fecha", value: Fmt.date(item.issueDate, time: false))
                LabeledContent("Estado") { ReceivedEcfView.badge(item) }
            }
            Section("Montos") {
                Field(label: "Bienes", value: Fmt.dop(item.goodsDop))
                Field(label: "Servicios", value: Fmt.dop(item.servicesDop))
                Field(label: "ITBIS", value: Fmt.dop(item.itbisDop))
                Field(label: "Total", value: Fmt.dop(item.totalDop))
            }
            if !item.lines.isEmpty {
                Section("Detalle") {
                    ForEach(item.lines, id: \.self) { l in LabeledContent(l.name) { Text(Fmt.dop(l.amount)).monospacedDigit() } }
                }
            }
            if item.status == "received" { decide } else { decided }
        }
        .formStyle(.grouped)
    }

    @ViewBuilder private var decide: some View {
        if canDecide {
            Section("Aprobar") {
                Toggle("Registrar como gasto (606)", isOn: $decision.createExpense)
                if decision.createExpense {
                    Picker("Tipo", selection: $decision.expenseType) { ForEach(DGIICodes.expenseTypes, id: \.0) { Text("\($0.0) · \($0.1)").tag($0.0) } }
                    Picker("Forma de pago", selection: $decision.paymentForm) { ForEach(DGIICodes.paymentForms, id: \.0) { Text("\($0.0) · \($0.1)").tag($0.0) } }
                }
                Button("Aprobar") { send(decision) }.buttonStyle(.borderedProminent).disabled(busy)
            }
            Section("Rechazar") {
                TextField("Motivo (lo verá el suplidor)", text: $reason)
                Button("Rechazar", role: .destructive) {
                    var d = ReceivedEcfDecision(decision: "reject")
                    d.reason = reason
                    send(d)
                }
                .disabled(busy || reason.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        } else {
            Text("Su rol puede ver los e-CF recibidos, pero no decidir.").foregroundStyle(.secondary)
        }
    }

    @ViewBuilder private var decided: some View {
        Section("Decisión") {
            Field(label: "Por", value: item.decidedBy)
            Field(label: "Fecha", value: Fmt.date(item.decidedAt))
            if !item.rejectReason.isEmpty { Field(label: "Motivo", value: item.rejectReason) }
            Field(label: "Enviada a DGII", value: item.sentToDgii ? "Sí" : "No")
            Field(label: "Enviada al suplidor", value: item.sentToSupplier ? "Sí" : "No")
            if !item.deliveryError.isEmpty {
                Text(item.deliveryError).foregroundStyle(.secondary).textSelection(.enabled)
                if canDecide {
                    Button("Reenviar") {
                        run { [id = item.id] in try await $0.resendReceivedEcf(id) }
                    }
                    .disabled(busy)
                }
            }
        }
    }

    private func send(_ d: ReceivedEcfDecision) { run { [id = item.id] in try await $0.decideReceivedEcf(id, d) } }

    private func run(_ action: @escaping @Sendable (CRMClient) async throws -> ReceivedEcf) {
        busy = true
        Task {
            if await state.run(action) != nil { changed() }
            busy = false
        }
    }
}
