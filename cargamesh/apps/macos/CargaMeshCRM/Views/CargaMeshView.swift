import AppKit
import CRMKit
import SwiftUI

/// CargaMesh (the AI agents) seen from the CRM: what they're doing, and the decisions they need from a person.
struct CargaMeshView: View {
    @Environment(AppState.self) private var state
    @State private var status: AIStatus?
    @State private var tab = Tab.pending
    @State private var pending: [AIApproval] = []
    @State private var decided: [AIApproval] = []
    @State private var runs: [AIRun] = []
    @State private var runFilter: String?
    @State private var selectedApproval: AIApproval.ID?
    @State private var selectedRun: AIRun.ID?
    @State private var sendingBatch = false

    enum Tab: String, CaseIterable { case pending, runs, history }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if let s = status, !s.available {
                offline(s)
            } else {
                HSplitView {
                    list.frame(minWidth: 360, idealWidth: 420, maxWidth: 560)
                    detail.frame(minWidth: 560, maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .task(id: state.reloadToken) {
            while !Task.isCancelled {  // keep the queue fresh while the screen is open
                await load()
                try? await Task.sleep(for: .seconds(15))
            }
        }
    }

    // MARK: header

    private var header: some View {
        HStack(spacing: 12) {
            Label(status?.available == false ? "CargaMesh fuera de línea" : "CargaMesh en línea",
                  systemImage: status?.available == false ? "bolt.horizontal.circle" : "sparkles")
                .font(.headline)
                .foregroundStyle(status?.available == false ? .orange : .primary)
            if let m = status?.metrics {
                Divider().frame(height: 28)
                metric("Corridas", "\(m.total)")
                metric("Esperando", "\(m.byStatus["awaiting_approval"] ?? 0)", tone: (m.byStatus["awaiting_approval"] ?? 0) > 0 ? .orange : .secondary)
                metric("Completadas", "\(m.byStatus["completed"] ?? 0)")
                metric("Retenidas", "\(m.byStatus["held"] ?? 0)")
                metric("Fallidas", "\(m.byStatus["failed"] ?? 0)", tone: (m.byStatus["failed"] ?? 0) > 0 ? .red : .secondary)
                metric("Tiempo medio", m.avgDurationMs.map { String(format: "%.0f ms", $0) } ?? "—")
                metric("Costo IA", m.llmCostUsd.map { String(format: "US$ %.4f", $0) } ?? "—")
            }
            Spacer()
            if state.signedInLocally {
                Button {
                    Task { await sendDemoBatch() }
                } label: {
                    if sendingBatch { ProgressView().controlSize(.small) } else { Label("Procesar lote de prueba", systemImage: "tray.and.arrow.down") }
                }
                .help("Envía 25 escaneos ficticios de Miami a los agentes (solo modo local)")
                .disabled(sendingBatch)
            }
            Button("Actualizar", systemImage: "arrow.clockwise") { Task { await load() } }
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
    }

    private func metric(_ title: String, _ value: String, tone: Color = .secondary) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(value).font(.callout.weight(.semibold)).monospacedDigit().foregroundStyle(tone == .secondary ? .primary : tone)
            Text(title).font(.caption2).foregroundStyle(.secondary)
        }
    }

    private func offline(_ s: AIStatus) -> some View {
        ContentUnavailableView {
            Label("CargaMesh no está disponible", systemImage: "bolt.horizontal.circle")
        } description: {
            Text(s.detail?.text ?? "No se pudo contactar el orquestador.")
            Text("En modo local, el botón \"Iniciar CRM local\" lo arranca junto con el CRM. En la empresa, revise ORCHESTRATOR_URL.")
        } actions: {
            Button("Reintentar") { Task { await load() } }
        }
    }

    // MARK: list

    private var list: some View {
        VStack(spacing: 0) {
            Picker("", selection: $tab) {
                Text("Por aprobar (\(pending.count))").tag(Tab.pending)
                Text("Corridas").tag(Tab.runs)
                Text("Decididas").tag(Tab.history)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .padding(8)
            switch tab {
            case .pending:
                if pending.isEmpty {
                    ContentUnavailableView("Nada por aprobar", systemImage: "checkmark.seal",
                                           description: Text("Los paquetes que los agentes no pueden resolver solos aparecerán aquí."))
                } else {
                    List(pending, selection: $selectedApproval) { ApprovalRow(approval: $0).tag($0.id) }
                }
            case .history:
                List(decided, selection: $selectedApproval) { ApprovalRow(approval: $0).tag($0.id) }
            case .runs:
                Picker("Estado", selection: $runFilter) {
                    Text("Todas").tag(String?.none)
                    ForEach(["awaiting_approval", "completed", "held", "failed", "running", "queued"], id: \.self) {
                        Text(AIVocabulary.status($0)).tag(Optional($0))
                    }
                }
                .padding(.horizontal, 8)
                .onChange(of: runFilter) { _, _ in Task { await load() } }
                List(runs, selection: $selectedRun) { RunRow(run: $0).tag($0.id) }
            }
        }
    }

    @ViewBuilder private var detail: some View {
        switch tab {
        case .pending, .history:
            if let id = selectedApproval, let a = (pending + decided).first(where: { $0.id == id }) {
                ApprovalDetail(approval: a) { await afterDecision(a) }.id(a.id)
            } else {
                EmptyDetail(text: tab == .pending ? "Seleccione un paquete para revisarlo" : "Seleccione una decisión")
            }
        case .runs:
            if let id = selectedRun {
                RunDetailView(runId: id, approval: pending.first { $0.runId == id }) { await load() }.id(id)
            } else {
                EmptyDetail(text: "Seleccione una corrida")
            }
        }
    }

    // MARK: data

    private func load() async {
        status = await state.run { try await $0.aiStatus() }
        guard status?.available == true else { return }
        pending = await state.run { try await $0.aiApprovals(status: "pending").items } ?? pending
        if tab == .history || decided.isEmpty {
            async let approved = state.run { try await $0.aiApprovals(status: "approved").items }
            async let rejected = state.run { try await $0.aiApprovals(status: "rejected").items }
            decided = ((await approved ?? []) + (await rejected ?? [])).sorted { ($0.decidedAt ?? "") > ($1.decidedAt ?? "") }
        }
        if tab == .runs { runs = await state.run { [runFilter] in try await $0.aiRuns(status: runFilter).items } ?? runs }
        if tab == .pending, selectedApproval == nil || !pending.contains(where: { $0.id == selectedApproval }) {
            selectedApproval = pending.first?.id
        }
    }

    private func afterDecision(_ a: AIApproval) async {
        let index = pending.firstIndex { $0.id == a.id } ?? 0
        await load()
        decided = []  // reload history next time it's opened
        selectedApproval = pending.isEmpty ? nil : pending[min(index, pending.count - 1)].id  // straight to the next one
    }

    private func sendDemoBatch() async {
        sendingBatch = true
        defer { sendingBatch = false }
        if await state.run({ try await $0.aiDemoBatch(limit: 25) }) != nil {
            state.flash("25 escaneos enviados a CargaMesh. Los casos que necesiten revisión aparecerán en \"Por aprobar\".")
            try? await Task.sleep(for: .seconds(3))
            await load()
        }
    }
}

// MARK: - rows

struct ApprovalRow: View {
    let approval: AIApproval

    var body: some View {
        let p = approval.proposal
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(approval.tracking ?? "—").font(.callout.monospaced().weight(.medium)).lineLimit(1)
                Spacer()
                if approval.status != "pending" {
                    StatusBadge(approval.status == "approved" ? "Aprobado" : "Rechazado", tone: approval.status == "approved" ? .good : .critical)
                } else {
                    Text(Fmt.date(approval.createdAt)).font(.caption).foregroundStyle(.secondary)
                }
            }
            Text("\(p?.client?.casillero ?? "") · \(p?.client?.name ?? "Cliente sin identificar")").font(.callout).lineLimit(1)
            Text(p?.items?.map(\.description).joined(separator: ", ") ?? "").font(.caption).foregroundStyle(.secondary).lineLimit(1)
            HStack(spacing: 4) {
                ForEach(approval.reasons, id: \.self) { ReasonChip(reason: $0) }
            }
            if let d = p?.declaredValueUsd, let c = p?.customsValueUsd, abs(d - c) > 0.009 {
                Text("Declarado \(Fmt.usd(d)) → aduanal \(Fmt.usd(c))").font(.caption).monospacedDigit().foregroundStyle(.orange)
            }
        }
        .padding(.vertical, 4)
    }
}

struct ReasonChip: View {
    let reason: String
    var body: some View {
        Label(AIVocabulary.reason(reason), systemImage: "exclamationmark.triangle.fill")
            .font(.caption2.weight(.medium))
            .padding(.horizontal, 6).padding(.vertical, 2)
            .background(.orange.opacity(0.15), in: Capsule())
            .overlay(Capsule().strokeBorder(.orange.opacity(0.5)))
            .lineLimit(1)
    }
}

struct RunRow: View {
    let run: AIRun
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Text(run.tracking ?? run.id).font(.callout.monospaced()).lineLimit(1)
                Spacer()
                RunStatusBadge(status: run.status, outcome: run.outcome)
            }
            Text("\(run.casillero ?? "") \(run.clientName ?? "")").font(.caption).lineLimit(1)
            HStack {
                Text(run.categories?.joined(separator: ", ") ?? "").lineLimit(1)
                Spacer()
                Text(Fmt.usd(run.billingTotalUsd)).monospacedDigit()
                Text(Fmt.date(run.createdAt))
            }
            .font(.caption).foregroundStyle(.secondary)
        }
        .padding(.vertical, 2)
    }
}

struct RunStatusBadge: View {
    let status: String
    let outcome: String?
    var body: some View {
        let tone: StatusBadge.Tone = switch status {
        case "completed": .good
        case "awaiting_approval": .warning
        case "held", "failed": .critical
        default: .info
        }
        StatusBadge(AIVocabulary.status(status), tone: tone)
    }
}

// MARK: - approval detail

/// Everything known about a package waiting for a decision: why, the values, the store invoice, the classification,
/// duties, the proposed charge, the package in the CRM, the customer, and every step the agents took.
struct ApprovalDetail: View {
    let approval: AIApproval
    var decided: () async -> Void
    @Environment(AppState.self) private var state
    @State private var run: AIRunDetail?
    @State private var package: CRMKit.Package?
    @State private var comment = ""
    @State private var override = ""
    @State private var confirmReject = false
    @State private var working = false
    @State private var label: Data?

    private var p: AIProposal? { approval.proposal }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                title
                if approval.status == "pending", state.can("ai.approve") { decisionPanel } else { decisionRecord }
                whyCard
                valuesCard
                HStack(alignment: .top, spacing: 14) {
                    customerCard
                    packageCard
                }
                itemsCard
                invoiceCard
                HStack(alignment: .top, spacing: 14) {
                    dutiesCard
                    billingCard
                }
                if let run { StepsCard(steps: run.steps) }
                if let s = run?.state.scan { scanCard(s) }
            }
            .padding(18)
        }
        .task {
            async let r = state.run { [runId = approval.runId] in try await $0.aiRun(runId) }
            async let pkg: CRMKit.Package? = {
                guard let id = approval.proposal?.packageId else { return nil }
                return await state.run { try await $0.package(id) }
            }()
            run = await r
            package = await pkg
        }
        .sheet(item: Binding(get: { label.map { PDFItem(data: $0) } }, set: { if $0 == nil { label = nil } })) {
            PDFSheet(title: "Etiqueta", fileName: "\(package?.hawb ?? "etiqueta").pdf", data: $0.data)
        }
        .confirmationDialog("¿Rechazar este paquete?", isPresented: $confirmReject) {
            Button("Rechazar y retener", role: .destructive) { Task { await decide(false) } }
        } message: {
            Text("El paquete quedará retenido en Miami con el motivo \"Rechazado por revisión\" y su comentario.")
        }
    }

    // MARK: sections

    private var title: some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 4) {
                Text(approval.tracking ?? "—").font(.title2.weight(.semibold).monospaced()).textSelection(.enabled)
                Text("\(run?.state.carrier?.uppercased() ?? "") · recibido \(Fmt.date(run?.state.scan?.receivedAt ?? approval.createdAt)) · corrida \(approval.runId)")
                    .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                HStack(spacing: 4) { ForEach(approval.reasons, id: \.self) { ReasonChip(reason: $0) } }
            }
            Spacer()
            if let pkg = package { StatusBadge.package(pkg.status) }
        }
    }

    private var decisionPanel: some View {
        Card("Decisión", icon: "person.badge.shield.checkmark") {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    TextField("Valor aduanal a usar (US$), vacío = el propuesto \(Fmt.usd(p?.customsValueUsd))", text: $override)
                        .textFieldStyle(.roundedBorder)
                    if let d = p?.declaredValueUsd { Button("Declarado \(Fmt.usd(d))") { override = String(format: "%.2f", d) } }
                    if let i = p?.invoiceValueUsd { Button("Factura \(Fmt.usd(i))") { override = String(format: "%.2f", i) } }
                }
                TextField("Comentario (obligatorio para rechazar; queda en la auditoría)", text: $comment, axis: .vertical)
                    .textFieldStyle(.roundedBorder).lineLimit(1...3)
                HStack {
                    Button {
                        Task { await decide(true) }
                    } label: {
                        Label(override.isEmpty ? "Aprobar" : "Aprobar con valor \(override)", systemImage: "checkmark.circle.fill")
                    }
                    .buttonStyle(.borderedProminent).tint(.green)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(working || (!override.isEmpty && Double(override) == nil))
                    Button(role: .destructive) { confirmReject = true } label: { Label("Rechazar", systemImage: "xmark.octagon") }
                        .disabled(working || comment.trimmingCharacters(in: .whitespaces).count < 3)
                    if working { ProgressView().controlSize(.small) }
                    Spacer()
                    Text("⌘↩ aprueba").font(.caption).foregroundStyle(.secondary)
                }
                Text("Al aprobar, los agentes registran la valoración y el cobro en el CRM y el paquete pasa a \"Listo para enviar\". Si cambia el valor, se recalculan aranceles y cobro.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    @ViewBuilder private var decisionRecord: some View {
        if let d = approval.decision {
            Card("Decisión tomada", icon: d.decision == "approve" ? "checkmark.seal.fill" : "xmark.seal.fill") {
                KV("Resultado", d.decision == "approve" ? "Aprobado" : "Rechazado")
                KV("Por", d.approver ?? "")
                KV("Fecha", Fmt.date(approval.decidedAt))
                if let o = d.customsValueOverrideUsd { KV("Valor aduanal fijado", Fmt.usd(o)) }
                KV("Comentario", d.comment ?? "")
            }
        } else if approval.status == "pending" {
            Label("Su rol puede ver este caso pero no aprobarlo.", systemImage: "lock").foregroundStyle(.secondary)
        }
    }

    private var whyCard: some View {
        Card("Por qué necesita revisión", icon: "exclamationmark.bubble") {
            ForEach(p?.reviewNotes ?? [], id: \.self) { note in
                Label(note, systemImage: "arrow.right.circle").font(.callout)
            }
            if let s = approval.summary, !s.isEmpty {
                Text(s).font(.callout).foregroundStyle(.secondary).textSelection(.enabled).padding(.top, 4)
            }
        }
    }

    private var valuesCard: some View {
        Card("Valores", icon: "dollarsign.circle") {
            HStack(spacing: 12) {
                valueTile("Declarado por el cliente", p?.declaredValueUsd, note: "prealerta")
                valueTile("Según factura", p?.invoiceValueUsd, note: p?.invoice?.merchant ?? "")
                valueTile("Valor aduanal propuesto", p?.customsValueUsd,
                          note: AIVocabulary.valueSource[p?.valueSource ?? ""] ?? (p?.valueSource ?? ""), emphasized: true)
            }
            if let d = p?.declaredValueUsd, d > 0, let c = p?.customsValueUsd, abs(c - d) > 0.009 {
                Label(String(format: "Diferencia: %@ (%+.0f%% sobre lo declarado)", Fmt.usd(c - d), (c - d) / d * 100),
                      systemImage: "arrow.up.arrow.down").foregroundStyle(.orange).monospacedDigit()
            }
        }
    }

    private func valueTile(_ title: String, _ v: Double?, note: String, emphasized: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.caption).foregroundStyle(.secondary)
            Text(Fmt.usd(v)).font(emphasized ? .title3.weight(.semibold) : .title3).monospacedDigit()
            Text(note).font(.caption2).foregroundStyle(.secondary).lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(emphasized ? Color.accentColor.opacity(0.08) : Color.clear, in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(.quaternary))
    }

    private var customerCard: some View {
        Card("Cliente", icon: "person.crop.circle") {
            if let c = p?.client {
                KV("Casillero", c.casillero ?? "")
                KV("Nombre", c.name ?? "")
                KV("Teléfono", c.phone ?? "")
                KV("Correo", c.email ?? "")
                KV("Cédula", c.cedula ?? "")
                KV("Categoría", c.tier ?? "")
                if let id = c.id, state.can("customers.read") {
                    Button("Abrir ficha del cliente", systemImage: "arrow.up.right.square") {
                        state.focusCustomerId = id
                        state.nav = .customers
                    }
                    .buttonStyle(.link)
                }
            } else {
                Text("No se identificó el casillero en la etiqueta.").foregroundStyle(.secondary)
            }
        }
    }

    private var packageCard: some View {
        Card("Paquete en el CRM", icon: "shippingbox") {
            if let pkg = package {
                KV("Guía", pkg.hawb ?? "")
                KV("Estado", PackageStatus.label(pkg.status))
                KV("Peso real / facturable", "\(Fmt.lb(pkg.weightLb)) / \(Fmt.lb(pkg.billableLb ?? p?.billing?.billableLb))")
                KV("Dimensiones", [pkg.lengthIn, pkg.widthIn, pkg.heightIn].compactMap { $0 }.map { String(format: "%.0f", $0) }.joined(separator: " × ") + " in")
                KV("Ubicación", pkg.warehouseLocation ?? "")
                KV("Recibido", Fmt.date(pkg.receivedAt))
                HStack {
                    Button("Abrir paquete", systemImage: "arrow.up.right.square") {
                        state.focusPackageId = pkg.id
                        state.nav = .packages
                    }
                    Button("Etiqueta", systemImage: "printer") { Task { label = await state.run { try await $0.labelPDF(pkg.id) } } }
                }
                .buttonStyle(.link)
            } else if let s = run?.state.scan {
                KV("Peso", Fmt.lb(s.weightLb))
                KV("Dimensiones", [s.lengthIn, s.widthIn, s.heightIn].compactMap { $0 }.map { String(format: "%.0f", $0) }.joined(separator: " × ") + " in")
                Text("Aún no está registrado en el CRM.").font(.caption).foregroundStyle(.secondary)
            } else {
                ProgressView()
            }
        }
    }

    private var itemsCard: some View {
        Card("Contenido y clasificación arancelaria", icon: "list.bullet.rectangle") {
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 6) {
                GridRow {
                    ForEach(["Artículo", "Cant.", "Valor", "Categoría", "Partida", "Arancel", "Restricción", "Confianza"], id: \.self) {
                        Text($0).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    }
                }
                Divider().gridCellUnsizedAxes(.horizontal)
                ForEach(Array((p?.items ?? []).enumerated()), id: \.offset) { _, item in
                    GridRow(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.description)
                            if let ev = item.evidence, !ev.isEmpty {
                                Text("por: \(ev.joined(separator: ", "))").font(.caption2).foregroundStyle(.secondary)
                            }
                        }
                        Text(item.qty.map { String(format: "%g", $0) } ?? "—").monospacedDigit()
                        Text(Fmt.usd(item.valueUsd)).monospacedDigit()
                        Text(item.category ?? "—")
                        Text(item.hsCode ?? "—").monospaced()
                        Text(item.arancel.map { String(format: "%.0f%%", $0 * 100) } ?? "—").monospacedDigit()
                        VStack(alignment: .leading, spacing: 2) {
                            Text(AIVocabulary.restriction[item.restriction ?? "none"] ?? (item.restriction ?? ""))
                                .foregroundStyle((item.restriction ?? "none") == "none" ? Color.primary : Color.red)
                            if let note = item.restrictionNote, !note.isEmpty { Text(note).font(.caption2).foregroundStyle(.secondary) }
                        }
                        ConfidenceBar(value: item.confidence)
                    }
                    .font(.callout)
                }
            }
        }
    }

    private var invoiceCard: some View {
        Card("Factura del comercio", icon: "doc.text.magnifyingglass") {
            if let inv = p?.invoice {
                HStack(alignment: .top, spacing: 24) {
                    VStack(alignment: .leading, spacing: 4) {
                        KV("Comercio", inv.merchant ?? "")
                        KV("No. de orden", inv.invoiceNo ?? "")
                        KV("Moneda", "\(inv.currency ?? "USD")\(inv.fxToUsd.map { $0 != 1 ? String(format: " (×%.4f)", $0) : "" } ?? "")")
                        KV("Leída por", inv.parser == "rules" ? "Reglas" : (inv.parser ?? ""))
                        HStack { Text("Confianza de lectura").foregroundStyle(.secondary); Spacer(); ConfidenceBar(value: inv.confidence) }
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        KV("Subtotal", Fmt.usd(inv.subtotal))
                        KV("Descuento", Fmt.usd(inv.discount))
                        KV("Impuesto (EE.UU.)", Fmt.usd(inv.tax))
                        KV("Envío", Fmt.usd(inv.shipping))
                        KV("Total", Fmt.usd(inv.total))
                    }
                }
                ForEach(inv.warnings ?? [], id: \.self) { Label($0, systemImage: "exclamationmark.triangle").foregroundStyle(.orange).font(.callout) }
            } else {
                Text("No hay factura: se usa el valor declarado por el cliente.").foregroundStyle(.secondary)
            }
            if let text = p?.invoiceText, !text.isEmpty {
                DisclosureGroup("Texto original de la factura") {
                    Text(text).font(.caption.monospaced()).textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8).background(.background.secondary, in: RoundedRectangle(cornerRadius: 6))
                }
            }
        }
    }

    private var dutiesCard: some View {
        Card("Aranceles estimados (RD)", icon: "building.columns") {
            if let d = p?.duties {
                KV("Valor aduanal", Fmt.usd(d.customsValueUsd))
                KV("Flete considerado", Fmt.usd(d.freightUsd))
                KV("Mínimo exento aplicado", (d.deMinimisApplied ?? false) ? "Sí, exento" : "No")
                KV("Arancel", Fmt.usd(d.arancelUsd))
                KV("ISC", Fmt.usd(d.iscUsd))
                KV("ITBIS", Fmt.usd(d.itbisUsd))
                KV("Total aranceles", Fmt.usd(d.totalDutiesUsd)).bold()
                Text("Reglas: \(d.rulesVersion ?? "—")").font(.caption2).foregroundStyle(.secondary)
            } else { Text("Sin cálculo").foregroundStyle(.secondary) }
        }
    }

    private var billingCard: some View {
        Card("Cobro propuesto al cliente", icon: "banknote") {
            if let b = p?.billing {
                KV("Peso real / volumétrico / facturable", "\(Fmt.lb(b.actualLb)) / \(Fmt.lb(b.volumetricLb)) / \(Fmt.lb(b.billableLb))")
                KV("Flete", Fmt.usd(b.freightUsd))
                KV("Combustible", Fmt.usd(b.fuelUsd))
                KV("Manejo", Fmt.usd(b.handlingUsd))
                KV("Seguro", Fmt.usd(b.insuranceUsd))
                KV("ITBIS servicios", Fmt.usd(b.serviceItbisUsd))
                KV("Aranceles", Fmt.usd(b.dutiesUsd))
                KV("Total", "\(Fmt.usd(b.totalUsd)) · RD$ \(String(format: "%.2f", b.totalDop ?? 0))").bold()
                Text("Tasa \(String(format: "%.2f", b.fxDopPerUsd ?? 0)) RD$/US$").font(.caption2).foregroundStyle(.secondary)
            } else { Text("Sin cotización").foregroundStyle(.secondary) }
        }
    }

    private func scanCard(_ s: AIScan) -> some View {
        Card("Escaneo en Miami y prealerta", icon: "barcode.viewfinder") {
            KV("Etiqueta leída", s.consigneeLabel ?? "")
            KV("Comercio en la caja", s.merchant ?? "")
            KV("Descripción en la caja", s.description ?? "")
            if let pa = run?.state.prealert {
                Divider()
                KV("Prealerta", "\(pa.merchant ?? "") · declarado \(Fmt.usd(pa.declaredValueUsd)) · \(Fmt.date(pa.createdAt))")
                KV("Descripción del cliente", pa.description ?? "")
            } else {
                Text("El cliente no registró prealerta.").font(.callout).foregroundStyle(.secondary)
            }
        }
    }

    private func decide(_ approve: Bool) async {
        working = true
        defer { working = false }
        let o = Double(override), c = comment, id = approval.id
        if await state.run({ try await $0.aiDecide(id, approve: approve, comment: c, overrideUsd: o) }) != nil {
            state.flash(approve ? "Aprobado \(approval.tracking ?? ""): los agentes completan el registro." : "Rechazado \(approval.tracking ?? ""): queda retenido.")
            await decided()
        }
    }
}

// MARK: - run detail

struct RunDetailView: View {
    let runId: String
    let approval: AIApproval?
    var changed: () async -> Void
    @Environment(AppState.self) private var state
    @State private var run: AIRunDetail?

    var body: some View {
        ScrollView {
            if let run {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(run.tracking ?? run.id).font(.title2.weight(.semibold).monospaced())
                            Text("\(run.state.client?.casillero ?? "") \(run.state.client?.name ?? "") · \(Fmt.date(run.createdAt)) · \(String(format: "%.0f ms", run.durationMs ?? 0))")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        RunStatusBadge(status: run.status, outcome: run.outcome)
                    }
                    if let approval, approval.status == "pending" {
                        Label("Esta corrida espera una decisión: ábrala en \"Por aprobar\".", systemImage: "person.badge.clock").foregroundStyle(.orange)
                    }
                    if let h = run.state.hold, let reason = h.reason {
                        Card("Retenido", icon: "hand.raised.fill") {
                            KV("Motivo", PackageStatus.holdReasons[reason] ?? reason)
                            KV("Nota", h.note ?? "")
                        }
                    }
                    if let e = run.error, !e.isEmpty {
                        Card("Error", icon: "xmark.octagon") { Text(e).font(.callout.monospaced()).textSelection(.enabled) }
                    }
                    if let d = run.state.approval, let decision = d.decision {
                        Card("Decisión humana", icon: "person.badge.shield.checkmark") {
                            KV("Resultado", decision == "approve" ? "Aprobado" : "Rechazado")
                            KV("Por", d.approver ?? "")
                            if let o = d.customsValueOverrideUsd { KV("Valor aduanal fijado", Fmt.usd(o)) }
                            KV("Comentario", d.comment ?? "")
                        }
                    }
                    Card("Resultado", icon: "checklist") {
                        KV("Valor aduanal", "\(Fmt.usd(run.state.customsValueUsd)) (\(AIVocabulary.valueSource[run.state.valueSource ?? ""] ?? run.state.valueSource ?? "—"))")
                        KV("Aranceles", Fmt.usd(run.state.duties?.totalDutiesUsd))
                        KV("Cobro", Fmt.usd(run.state.billing?.totalUsd))
                        KV("Categorías", (run.state.items ?? []).compactMap(\.category).joined(separator: ", "))
                        if let reasons = run.state.reviewReasons, !reasons.isEmpty {
                            HStack(spacing: 4) { ForEach(reasons, id: \.self) { ReasonChip(reason: $0) } }
                        }
                        if let pid = run.state.packageId {
                            Button("Abrir paquete en el CRM", systemImage: "arrow.up.right.square") {
                                state.focusPackageId = pid
                                state.nav = .packages
                            }
                            .buttonStyle(.link)
                        }
                    }
                    StepsCard(steps: run.steps)
                }
                .padding(18)
            } else {
                ProgressView().padding(40)
            }
        }
        .task { run = await state.run { [runId] in try await $0.aiRun(runId) } }
    }
}

// MARK: - shared pieces

/// The agents' trail: one row per step, with the tools and models each one used.
struct StepsCard: View {
    let steps: [AIStep]

    var body: some View {
        Card("Recorrido de los agentes (\(steps.count) pasos)", icon: "point.topleft.down.to.point.bottomright.curvepath") {
            ForEach(steps) { s in
                DisclosureGroup {
                    VStack(alignment: .leading, spacing: 3) {
                        ForEach(Array((s.toolCalls ?? []).enumerated()), id: \.offset) { _, t in
                            Label("\(t.server ?? "").\(t.tool ?? "")  \(t.latencyMs.map { String(format: "%.0f ms", $0) } ?? "")\(t.ok == false ? "  ✗ \(t.code ?? t.error ?? "")" : "")",
                                  systemImage: t.ok == false ? "xmark.circle" : "wrench.and.screwdriver")
                        }
                        ForEach(Array((s.llmCalls ?? []).enumerated()), id: \.offset) { _, l in
                            Label("\(l.task ?? ""): \(l.provider ?? "")/\(l.model ?? "")\(l.fallback == true ? " (respaldo)" : "")  \(l.latencyMs.map { String(format: "%.0f ms", $0) } ?? "")",
                                  systemImage: "brain")
                        }
                        if (s.toolCalls ?? []).isEmpty && (s.llmCalls ?? []).isEmpty {
                            Text("Sin llamadas externas").foregroundStyle(.secondary)
                        }
                    }
                    .font(.caption.monospaced())
                    .padding(.leading, 26)
                } label: {
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: icon(s.status)).foregroundStyle(color(s.status)).frame(width: 18)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(s.label).font(.callout.weight(.medium))
                            Text(s.summary).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                        }
                        Spacer()
                        Text(s.durationMs.map { String(format: "%.0f ms", $0) } ?? "").font(.caption).monospacedDigit().foregroundStyle(.secondary)
                    }
                }
            }
        }
    }

    private func icon(_ status: String) -> String {
        switch status {
        case "ok": "checkmark.circle.fill"
        case "interrupt": "pause.circle.fill"
        case "hold": "hand.raised.fill"
        case "error": "xmark.octagon.fill"
        default: "circle"
        }
    }

    private func color(_ status: String) -> Color {
        switch status {
        case "ok": .green
        case "interrupt": .orange
        case "hold", "error": .red
        default: .secondary
        }
    }
}

struct Card<Content: View>: View {
    let title: String
    let icon: String
    @ViewBuilder var content: Content

    init(_ title: String, icon: String, @ViewBuilder content: () -> Content) {
        self.title = title
        self.icon = icon
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(title, systemImage: icon).font(.headline)
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 10))
    }
}

struct KV: View {
    let key: String
    let value: String
    init(_ key: String, _ value: String) { self.key = key; self.value = value }
    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(key).foregroundStyle(.secondary)
            Spacer(minLength: 12)
            Text(value.isEmpty ? "—" : value).multilineTextAlignment(.trailing).textSelection(.enabled)
        }
        .font(.callout)
    }
}

struct ConfidenceBar: View {
    let value: Double?
    var body: some View {
        if let v = value {
            HStack(spacing: 6) {
                Gauge(value: v) { EmptyView() }
                    .gaugeStyle(.accessoryLinearCapacity)
                    .tint(v >= 0.8 ? .green : v >= 0.6 ? .orange : .red)
                    .frame(width: 60)
                Text(String(format: "%.0f%%", v * 100)).font(.caption).monospacedDigit()
            }
        } else {
            Text("—")
        }
    }
}
