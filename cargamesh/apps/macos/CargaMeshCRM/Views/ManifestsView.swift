import CRMKit
import SwiftUI

struct ManifestsView: View {
    @Environment(AppState.self) private var state
    @State private var items: [Manifest] = []
    @State private var selection: Manifest.ID?
    @State private var showNew = false

    var body: some View {
        HSplitView {
            VStack(spacing: 0) {
                HStack {
                    Spacer()
                    if state.can("manifests.write") { Button("Nuevo manifiesto", systemImage: "plus") { showNew = true } }
                }
                .padding(8)
                Table(items, selection: $selection) {
                    TableColumn("Número") { Text($0.number).monospaced() }
                    TableColumn("Vuelo") { Text("\($0.carrier) \($0.flightNumber)") }
                    TableColumn("MAWB") { Text($0.mawb).monospaced() }
                    TableColumn("Ruta") { Text("\($0.origin) → \($0.destination)") }.width(90)
                    TableColumn("Paquetes") { Text("\($0.packages ?? 0)").monospacedDigit() }.width(70)
                    TableColumn("Peso") { Text(Fmt.lb($0.weightLb)).monospacedDigit() }.width(80)
                    TableColumn("Estado") { StatusBadge(ManifestStatus.label($0.status), tone: $0.status == "distributed" ? .good : .info) }
                }
            }
            .frame(minWidth: 560)
            Group {
                if let id = selection { ManifestDetail(id: id) { Task { await load() } } } else { EmptyDetail(text: "Seleccione un manifiesto") }
            }
            .frame(minWidth: 460)
        }
        .task(id: state.reloadToken) { await load() }
        .sheet(isPresented: $showNew) { NewManifestSheet { m in selection = m.id; Task { await load() } } }
    }

    private func load() async { items = await state.run { try await $0.manifests().items } ?? [] }
}

struct NewManifestSheet: View {
    var created: (Manifest) -> Void
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var carrier = ""
    @State private var flight = ""
    @State private var mawb = ""
    @State private var destination = "SDQ"

    var body: some View {
        Form {
            TextField("Aerolínea / transportista", text: $carrier)
            TextField("Vuelo", text: $flight)
            TextField("Guía aérea master (MAWB)", text: $mawb)
            Picker("Destino", selection: $destination) {
                ForEach(["SDQ", "STI", "PUJ", "POP", "LRM", "HAINA", "CAUCEDO"], id: \.self) { Text($0) }
            }
            HStack {
                Button("Cancelar") { dismiss() }
                Spacer()
                Button("Crear") {
                    Task {
                        if let m = await state.run({ [carrier, flight, mawb, destination] in
                            try await $0.createManifest(carrier: carrier, flight: flight, mawb: mawb, destination: destination)
                        }) { created(m); dismiss() }
                    }
                }
                .keyboardShortcut(.defaultAction)
            }
        }
        .formStyle(.grouped)
        .frame(width: 420)
        .padding()
    }
}

struct ManifestDetail: View {
    let id: String
    var onChange: () -> Void
    @Environment(AppState.self) private var state
    @State private var m: Manifest?
    @State private var ready: [Package] = []
    @State private var picked = Set<String>()

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let m {
                HStack {
                    VStack(alignment: .leading) {
                        Text(m.number).font(.title2.weight(.semibold)).monospaced()
                        Text("\(m.carrier) \(m.flightNumber) · MAWB \(m.mawb) · \(m.origin) → \(m.destination)").foregroundStyle(.secondary)
                    }
                    Spacer()
                    StatusBadge(ManifestStatus.label(m.status), tone: .info)
                }
                Text("\(m.packages ?? 0) paquetes · \(m.pieces ?? 0) piezas · \(Fmt.lb(m.weightLb)) real · \(Fmt.lb(m.billableLb)) facturable")
                    .monospacedDigit()
                HStack {
                    if let next = ManifestStatus.next(after: m.status), state.can("manifests.write") {
                        Button("Marcar: \(ManifestStatus.label(next))", systemImage: "arrow.right.circle") {
                            Task { if let u = await state.run({ try await $0.advanceManifest(id, to: next) }) { self.m = u; await load(); onChange() } }
                        }
                    }
                    Button("Exportar CSV (aduanas)") {
                        Task { if let csv = await state.run({ try await $0.manifestCSV(id) }) { Files.save(csv, name: "\(m.number).csv", type: .commaSeparatedText) } }
                    }
                }
                List(m.items ?? []) { p in
                    HStack {
                        Text(p.hawb ?? "").monospaced()
                        Text("\(p.casillero ?? "") \(p.customerName ?? "")").lineLimit(1)
                        Spacer()
                        Text(Fmt.lb(p.weightLb)).monospacedDigit()
                        StatusBadge.package(p.status)
                        if m.status == "open" {
                            Button("Quitar", systemImage: "minus.circle") {
                                Task { await state.run { try await $0.removeFromManifest(id, packageId: p.id) }; await load() }
                            }
                            .labelStyle(.iconOnly).buttonStyle(.borderless)
                        }
                    }
                }
                if m.status == "open", state.can("manifests.write") {
                    GroupBox("Listos para enviar (\(ready.count))") {
                        VStack(alignment: .leading) {
                            List(ready, selection: $picked) { p in
                                HStack {
                                    Text(p.hawb ?? "").monospaced()
                                    Text(p.customerName ?? p.casillero ?? "")
                                    Spacer()
                                    Text(Fmt.lb(p.weightLb)).monospacedDigit()
                                }
                            }
                            .frame(minHeight: 160)
                            HStack {
                                Button("Seleccionar todos") { picked = Set(ready.map(\.id)) }
                                Spacer()
                                Button("Agregar \(picked.count) al manifiesto") {
                                    Task {
                                        let ids = Array(picked)
                                        await state.run { try await $0.addToManifest(id, packageIds: ids) }
                                        picked = []
                                        await load()
                                        onChange()
                                    }
                                }
                                .disabled(picked.isEmpty)
                            }
                        }
                    }
                }
            } else {
                ProgressView()
            }
        }
        .padding(16)
        .task(id: id) { await load() }
    }

    private func load() async {
        m = await state.run { [id] in try await $0.manifest(id) }
        if m?.status == "open" {
            ready = await state.run { try await $0.packages(status: "ready_for_dispatch", limit: 1000).items } ?? []
        }
    }
}
