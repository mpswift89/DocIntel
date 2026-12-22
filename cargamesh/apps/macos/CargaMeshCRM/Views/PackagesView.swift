import CRMKit
import SwiftUI

struct PackagesView: View {
    @Environment(AppState.self) private var state
    @State private var items: [Package] = []
    @State private var total = 0
    @State private var status: String?
    @State private var query = ""
    @State private var selection: Package.ID?

    var body: some View {
        HSplitView {
            VStack(spacing: 0) {
                HStack {
                    Picker("Estado", selection: $status) {
                        Text("Todos").tag(String?.none)
                        ForEach(PackageStatus.flow, id: \.self) { Text(PackageStatus.label($0)).tag(Optional($0)) }
                    }
                    .frame(width: 260)
                    TextField("Buscar guía, tracking, casillero…", text: $query).onSubmit { Task { await load() } }
                    Text("\(total)").foregroundStyle(.secondary).monospacedDigit()
                }
                .padding(8)
                Table(items, selection: $selection) {
                    TableColumn("Guía") { Text($0.hawb ?? "—").monospaced() }.width(min: 110, ideal: 120)
                    TableColumn("Tracking") { Text($0.tracking).monospaced().lineLimit(1) }
                    TableColumn("Cliente") { Text("\($0.casillero ?? "") \($0.customerName ?? "")") }
                    TableColumn("Peso") { Text(Fmt.lb($0.billableLb ?? $0.weightLb)).monospacedDigit() }.width(70)
                    TableColumn("Valor") { Text(Fmt.usd($0.customsValueUsd ?? $0.declaredValueUsd)).monospacedDigit() }.width(90)
                    TableColumn("Estado") { StatusBadge.package($0.status) }.width(min: 150)
                    TableColumn("Recibido") { Text(Fmt.date($0.receivedAt)) }.width(120)
                }
            }
            .frame(minWidth: 620)
            Group {
                if let id = selection { PackageDetail(id: id, onChange: { Task { await load() } }) } else { EmptyDetail(text: "Seleccione un paquete") }
            }
            .frame(minWidth: 400, idealWidth: 460)
        }
        .task(id: "\(status ?? "")|\(state.reloadToken)") { await load() }
        .onAppear {
            if let id = state.focusPackageId { selection = id; state.focusPackageId = nil }
        }
    }

    private func load() async {
        if let page = await state.run({ [status, query] in try await $0.packages(status: status, q: query) }) {
            items = page.items
            total = page.total ?? page.items.count
        }
    }
}

struct PackageDetail: View {
    let id: String
    var onChange: () -> Void = {}
    @Environment(AppState.self) private var state
    @State private var p: Package?
    @State private var newStatus = "customs_released"
    @State private var location = ""
    @State private var holdReason = "no_invoice"
    @State private var noteText = ""
    @State private var deliveredTo = ""
    @State private var allowUnpaid = false
    @State private var customsValue = ""
    @State private var pdf: Data?

    var body: some View {
        ScrollView {
            if let p {
                VStack(alignment: .leading, spacing: 14) {
                    HStack {
                        VStack(alignment: .leading) {
                            Text(p.hawb ?? p.tracking).font(.title2.weight(.semibold)).monospaced()
                            Text("\(p.carrier?.uppercased() ?? "") \(p.tracking)").foregroundStyle(.secondary).monospaced()
                        }
                        Spacer()
                        StatusBadge.package(p.status)
                    }
                    if let hold = p.holdReason {
                        Label("Retenido: \(PackageStatus.holdReasons[hold] ?? hold)", systemImage: "hand.raised.fill").foregroundStyle(.red)
                    }
                    GroupBox("Cliente") {
                        VStack(alignment: .leading, spacing: 4) {
                            Field(label: "Casillero", value: p.customer?.casillero ?? p.casillero ?? "")
                            Field(label: "Nombre", value: p.customer?.name ?? "")
                            Field(label: "Teléfono", value: p.customer?.phone ?? "")
                            Field(label: "Entrega", value: p.customer?.deliveryMode == "home" ? "A domicilio" : "Retiro en sucursal")
                        }
                    }
                    GroupBox("Paquete") {
                        VStack(alignment: .leading, spacing: 4) {
                            Field(label: "Tienda / suplidor", value: p.supplierName ?? p.merchant ?? "")
                            Field(label: "Contenido", value: p.description ?? "")
                            Field(label: "Fecha de compra", value: Fmt.date(p.purchaseDate, time: false))
                            Field(label: "Piezas", value: "\(p.pieces ?? 1)")
                            Field(label: "Peso real / volumétrico / facturable",
                                  value: "\(Fmt.lb(p.weightLb)) / \(Fmt.lb(p.volumetricLb)) / \(Fmt.lb(p.billableLb))")
                            Field(label: "Dimensiones", value: [p.lengthIn, p.widthIn, p.heightIn].compactMap { $0 }.map { String(format: "%.0f", $0) }.joined(separator: " × ") + " in")
                            Field(label: "Valor declarado / factura / aduanal",
                                  value: "\(Fmt.usd(p.declaredValueUsd)) / \(Fmt.usd(p.invoiceValueUsd)) / \(Fmt.usd(p.customsValueUsd))")
                            Field(label: "Aranceles estimados", value: Fmt.usd(p.dutiesUsd))
                            Field(label: "Categorías", value: p.categories.joined(separator: ", "))
                            Field(label: "Ubicación", value: p.warehouseLocation ?? "")
                            Field(label: "Manifiesto", value: p.manifestNumber ?? "")
                            Field(label: "Ref. aduanas (DGA)", value: p.customsRef ?? "")
                            Field(label: "Origen del registro", value: p.source == "agent" ? "CargaMesh (agentes)" : "Manual")
                        }
                    }
                    if let c = p.charges {
                        GroupBox("Cargos (\(c.number))") {
                            VStack(alignment: .leading, spacing: 4) {
                                if case .object(let lines) = c.lines {
                                    ForEach(lines.keys.sorted().filter { $0.hasSuffix("_usd") && $0 != "total_usd" }, id: \.self) { k in
                                        Field(label: k.replacingOccurrences(of: "_usd", with: "").replacingOccurrences(of: "_", with: " ").capitalized,
                                              value: lines[k]?.text ?? "")
                                    }
                                }
                                Field(label: "Total", value: "\(Fmt.usd(c.totalUsd)) · RD$ \(String(format: "%.2f", c.totalDop))")
                            }
                        }
                    } else if state.can("packages.write"), p.status != "on_hold" {
                        GroupBox("Valoración") {
                            HStack {
                                TextField("Valor aduanal (US$)", text: $customsValue)
                                Button("Calcular cargos") { act { try await $0.charge(id, customsValueUsd: Double(customsValue) ?? 0) } }
                                    .disabled(Double(customsValue) == nil)
                            }
                        }
                    }
                    if let inv = p.invoice {
                        GroupBox("Factura") {
                            HStack {
                                Text("\(inv.encf.isEmpty ? inv.number : inv.encf) · \(Fmt.dop(inv.totalDop))")
                                Spacer()
                                StatusBadge.invoice(inv.status)
                            }
                            Field(label: "Pendiente", value: Fmt.dop(inv.balanceDop))
                        }
                    }
                    actions(p)
                    GroupBox("Rastreo") {
                        VStack(alignment: .leading, spacing: 8) {
                            ForEach(p.events ?? []) { e in
                                HStack(alignment: .top) {
                                    Image(systemName: e.public ? "circle.fill" : "lock.circle").font(.caption2).padding(.top, 4)
                                    VStack(alignment: .leading) {
                                        Text(e.description).font(.callout)
                                        Text("\(Fmt.date(e.ts)) · \(e.location) · \(e.actor)").font(.caption).foregroundStyle(.secondary)
                                    }
                                }
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    GroupBox("Notas") {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(Array((p.notes ?? []).enumerated()), id: \.offset) { _, n in
                                Text("\(n.author): \(n.body)").font(.callout)
                            }
                            HStack {
                                TextField("Agregar nota", text: $noteText)
                                Button("Agregar") { let t = noteText; noteText = ""; act { try await $0.addNote(id, t) } }.disabled(noteText.isEmpty)
                            }
                        }
                    }
                }
                .padding(16)
            } else {
                ProgressView().padding(40)
            }
        }
        .task(id: id) { p = await state.run { [id] in try await $0.package(id) } }
        .sheet(item: Binding(get: { pdf.map { PDFItem(data: $0) } }, set: { if $0 == nil { pdf = nil } })) {
            PDFSheet(title: "Etiqueta", fileName: "\(p?.hawb ?? "etiqueta").pdf", data: $0.data)
        }
    }

    @ViewBuilder private func actions(_ p: Package) -> some View {
        GroupBox("Acciones") {
            VStack(alignment: .leading, spacing: 8) {
                Button("Imprimir etiqueta 4×6") { Task { pdf = await state.run { [id] in try await $0.labelPDF(id) } } }
                if state.can("packages.status") {
                    HStack {
                        Picker("Mover a", selection: $newStatus) {
                            ForEach(PackageStatus.manual, id: \.self) { Text(PackageStatus.label($0)).tag($0) }
                        }
                        TextField("Ubicación", text: $location).frame(width: 140)
                        Button("Aplicar") { act { [newStatus, location] in try await $0.setStatus(id, status: newStatus, location: location) } }
                    }
                    HStack {
                        Picker("Retener por", selection: $holdReason) {
                            ForEach(PackageStatus.holdReasons.keys.sorted(), id: \.self) { Text(PackageStatus.holdReasons[$0]!).tag($0) }
                        }
                        Button("Retener") { act { [holdReason] in try await $0.hold(id, reason: holdReason, note: "") } }
                    }
                }
                if ["at_branch", "out_for_delivery"].contains(p.status), state.can("packages.status") {
                    HStack {
                        TextField("Entregado a (nombre y cédula)", text: $deliveredTo)
                        if state.can("invoices.issue") { Toggle("Sin pago", isOn: $allowUnpaid) }
                        Button("Entregar") { act { [deliveredTo, allowUnpaid] in try await $0.deliver(id, to: deliveredTo, allowUnpaid: allowUnpaid) } }
                            .disabled(deliveredTo.count < 2)
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func act(_ op: @escaping (CRMClient) async throws -> Package) {
        Task {
            if let updated = await state.run(op) {
                p = updated
                onChange()
            }
        }
    }
}
