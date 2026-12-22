import CRMKit
import SwiftUI

/// Miami warehouse intake: scan, weigh, measure, identify the casillero, then valuation → label.
struct ReceiveView: View {
    @Environment(AppState.self) private var state
    @State private var input = ReceiveInput()
    @State private var customerQuery = ""
    @State private var matches: [Customer] = []
    @State private var customer: Customer?
    @State private var suppliers: [Supplier] = []
    @State private var length = ""
    @State private var width = ""
    @State private var height = ""
    @State private var declared = ""
    @State private var received: Package?
    @State private var customsValue = ""
    @State private var label: Data?
    @State private var recent: [Package] = []
    @FocusState private var trackingFocused: Bool

    var body: some View {
        HSplitView {
            Form {
                Section("Paquete") {
                    TextField("Tracking del carrier", text: $input.tracking).focused($trackingFocused)
                    TextField("Peso (lb)", value: $input.weightLb, format: .number)
                    HStack {
                        TextField("Largo (in)", text: $length)
                        TextField("Ancho (in)", text: $width)
                        TextField("Alto (in)", text: $height)
                    }
                    Stepper("Piezas: \(input.pieces)", value: $input.pieces, in: 1...99)
                    TextField("Ubicación en almacén", text: $input.warehouseLocation, prompt: Text("A-01"))
                }
                Section("Destinatario") {
                    TextField("Buscar casillero, nombre o cédula", text: $customerQuery)
                        .onSubmit { Task { await search() } }
                    if let c = customer {
                        HStack {
                            Label("\(c.casillero) · \(c.name)", systemImage: "person.crop.circle.badge.checkmark")
                            Spacer()
                            Button("Cambiar") { customer = nil }
                        }
                    } else {
                        ForEach(matches.prefix(6)) { c in
                            Button("\(c.casillero) · \(c.name) · \(c.city ?? "")") { customer = c; matches = [] }
                                .buttonStyle(.link)
                        }
                        TextField("Texto de la etiqueta (si no aparece el cliente)", text: $input.consigneeLabel)
                    }
                }
                Section("Compra") {
                    Picker("Tienda / suplidor", selection: $input.supplierId) {
                        Text("—").tag(String?.none)
                        ForEach(suppliers) { Text($0.name).tag(Optional($0.id)) }
                    }
                    TextField("Descripción del contenido", text: $input.description)
                    TextField("Valor declarado (US$)", text: $declared)
                }
                Section {
                    Toggle("Procesar con CargaMesh (IA: prealerta, factura, aranceles y cobro)", isOn: $input.useCargamesh)
                        .disabled(!state.can("ai.use"))
                    Button("Recibir paquete", action: { Task { await receive() } })
                        .keyboardShortcut(.defaultAction)
                        .disabled(input.tracking.isEmpty || input.weightLb <= 0)
                }
            }
            .formStyle(.grouped)
            .frame(minWidth: 440)

            resultPane.frame(minWidth: 380)
        }
        .task(id: state.reloadToken) {
            suppliers = await state.run { try await $0.suppliers(kind: "merchant").items } ?? []
            await loadRecent()
            trackingFocused = true
        }
        .sheet(item: Binding(get: { label.map { PDFItem(data: $0) } }, set: { if $0 == nil { label = nil } })) { item in
            PDFSheet(title: "Etiqueta \(received?.hawb ?? "")", fileName: "\(received?.hawb ?? "etiqueta").pdf", data: item.data)
        }
    }

    @ViewBuilder private var resultPane: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let p = received {
                GroupBox("Recibido") {
                    VStack(alignment: .leading, spacing: 6) {
                        Field(label: "Guía (HAWB)", value: p.hawb ?? "")
                        Field(label: "Tracking", value: p.tracking)
                        Field(label: "Cliente", value: p.customer.map { "\($0.casillero) · \($0.name)" } ?? "Sin identificar")
                        Field(label: "Peso facturable", value: Fmt.lb(p.billableLb ?? p.weightLb))
                        HStack { Text("Estado"); Spacer(); StatusBadge.package(p.status) }
                    }
                }
                if ["received_mia", "prealert_matched", "invoice_verified", "classified"].contains(p.status) {
                    GroupBox("Valoración y cargos") {
                        HStack {
                            TextField("Valor aduanal (US$)", text: $customsValue)
                            Button("Calcular cargos") { Task { await charge(p) } }.disabled(Double(customsValue) == nil)
                        }
                    }
                }
                if let charges = p.charges {
                    GroupBox("Cargos (\(charges.number))") {
                        Field(label: "Total", value: "\(Fmt.usd(charges.totalUsd)) · RD$ \(String(format: "%.2f", charges.totalDop))")
                    }
                }
                Button("Imprimir etiqueta") { Task { label = await state.run { try await $0.labelPDF(p.id) } } }
            } else {
                Text("Escanee el tracking, pese y mida el paquete. La guía y la etiqueta se generan al recibir.")
                    .foregroundStyle(.secondary)
            }
            Divider()
            Text("Recibidos hoy").font(.headline)
            List(recent) { p in
                HStack {
                    Text(p.hawb ?? p.tracking).monospaced()
                    Text(p.customerName ?? p.casillero ?? "—").foregroundStyle(.secondary)
                    Spacer()
                    StatusBadge.package(p.status)
                }
            }
        }
        .padding(16)
    }

    private func search() async {
        matches = await state.run { try await $0.customers(q: customerQuery, limit: 10).items } ?? []
        if matches.count == 1 { customer = matches[0]; matches = [] }
    }

    private func receive() async {
        var body = input
        body.customerId = customer?.id
        body.lengthIn = Double(length); body.widthIn = Double(width); body.heightIn = Double(height)
        body.declaredValueUsd = Double(declared)
        guard let r = await state.run({ try await $0.receive(body) }) else { return }
        if r.mode == "cargamesh" {
            state.flash("Enviado a CargaMesh (corrida \(r.runId ?? "")). El paquete aparecerá cuando los agentes lo registren.")
            received = nil
        } else if let id = r.id {
            received = await state.run { try await $0.package(id) }
            customsValue = declared
            state.flash("Paquete recibido: guía \(r.hawb ?? "")")
        }
        input = ReceiveInput()
        customer = nil; customerQuery = ""; length = ""; width = ""; height = ""; declared = ""
        trackingFocused = true
        await loadRecent()
    }

    private func charge(_ p: Package) async {
        guard let v = Double(customsValue) else { return }
        if let updated = await state.run({ try await $0.charge(p.id, customsValueUsd: v) }) {
            received = updated
            await loadRecent()
        }
    }

    private func loadRecent() async {
        let all = await state.run { try await $0.packages(limit: 50).items } ?? []
        let today = Fmt.apiDate(.now)
        recent = all.filter { ($0.receivedAt ?? "").hasPrefix(today) }
    }
}

struct PDFItem: Identifiable {
    let id = UUID()
    let data: Data
}
