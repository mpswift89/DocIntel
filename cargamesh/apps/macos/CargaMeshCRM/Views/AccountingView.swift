import CRMKit
import SwiftUI

/// DGII reporting: 607 (sales), 606 (purchases), 608 (voided), IT-1 ITBIS worksheet and receivables aging.
struct AccountingView: View {
    @Environment(AppState.self) private var state
    @State private var period = Fmt.period(Calendar.current.date(byAdding: .month, value: 0, to: .now)!)
    @State private var tab = "607"
    @State private var report: TaxReport?
    @State private var itbis: JSONValue?
    @State private var aging: JSONValue?

    private static let headers: [String: [String]] = [
        "607": ["RNC/Cédula", "Tipo", "NCF", "NCF modif.", "Ingreso", "Fecha", "Fecha ret.", "Monto", "ITBIS"],
        "606": ["RNC/Cédula", "Tipo", "Bienes/serv.", "NCF", "NCF modif.", "Fecha", "Fecha pago", "Servicios", "Bienes"],
        "608": ["NCF", "Fecha", "Tipo anulación"],
    ]

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                TextField("Período (AAAAMM)", text: $period).frame(width: 120).onSubmit { Task { await load() } }
                Picker("", selection: $tab) {
                    Text("607 Ventas").tag("607"); Text("606 Compras").tag("606"); Text("608 Anulados").tag("608")
                    Text("ITBIS (IT-1)").tag("itbis"); Text("Cuentas por cobrar").tag("aging")
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: 620)
                Spacer()
                if ["606", "607", "608"].contains(tab) {
                    Button("Exportar TXT para la DGII", systemImage: "square.and.arrow.down") { Task { await export() } }
                }
            }
            .padding(8)
            Divider()
            content.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            Text("Los formatos siguen la Norma General 07-2018. Revise con su contador antes de enviar en la Oficina Virtual.")
                .font(.caption).foregroundStyle(.secondary).padding(6)
        }
        .task(id: "\(tab)|\(state.reloadToken)") { await load() }
    }

    @ViewBuilder private var content: some View {
        switch tab {
        case "itbis": keyValues(itbis)
        case "aging": agingView
        default:
            if let r = report {
                VStack(alignment: .leading, spacing: 6) {
                    Text("\(r.count) registros · RNC \(r.rnc) · archivo \(r.fileName)").font(.callout).padding(.horizontal, 10)
                    ForEach(r.warnings, id: \.self) { w in
                        Label(w, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange).padding(.horizontal, 10)
                    }
                    if case .object(let o) = r.summary, !o.isEmpty {
                        Text(o.keys.sorted().map { "\($0.replacingOccurrences(of: "_", with: " ")): \(o[$0]!.text)" }.joined(separator: " · "))
                            .font(.callout).foregroundStyle(.secondary).padding(.horizontal, 10)
                    }
                    rowsTable(r)
                }
            } else { ProgressView().padding(40) }
        }
    }

    private func rowsTable(_ r: TaxReport) -> some View {
        let headers = Self.headers[r.code] ?? []
        return ScrollView([.horizontal, .vertical]) {
            Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 4) {
                GridRow { ForEach(headers, id: \.self) { Text($0).font(.caption.weight(.semibold)) } }
                Divider()
                ForEach(Array(r.rows.enumerated()), id: \.offset) { _, row in
                    GridRow {
                        ForEach(Array(row.prefix(headers.count).enumerated()), id: \.offset) { _, cell in
                            Text(cell).font(.callout.monospaced())
                        }
                    }
                }
            }
            .padding(10)
        }
    }

    private func keyValues(_ v: JSONValue?) -> some View {
        Form {
            if case .object(let o) = v {
                ForEach(o.keys.sorted(), id: \.self) { k in
                    LabeledContent(k.replacingOccurrences(of: "_dop", with: " (RD$)").replacingOccurrences(of: "_", with: " ").capitalized) {
                        Text(o[k]!.text).monospacedDigit().textSelection(.enabled)
                    }
                }
            } else { ProgressView() }
        }
        .formStyle(.grouped)
    }

    @ViewBuilder private var agingView: some View {
        if let a = aging {
            Form {
                Section("Antigüedad al \(a["as_of"]?.text ?? "")") {
                    if case .object(let b) = a["buckets"] {
                        ForEach([("current", "Al día"), ("1_30", "1–30 días"), ("31_60", "31–60 días"), ("61_90", "61–90 días"), ("over_90", "Más de 90")], id: \.0) { k, label in
                            LabeledContent(label) { Text(Fmt.dop(b[k]?.text ?? "0")).monospacedDigit() }
                        }
                    }
                    LabeledContent("Total") { Text(Fmt.dop(a["total_dop"]?.text ?? "0")).bold().monospacedDigit() }
                }
                Section("Mayores balances") {
                    if case .array(let rows) = a["customers"] {
                        ForEach(Array(rows.enumerated()), id: \.offset) { _, c in
                            LabeledContent("\(c["casillero"]?.text ?? "") \(c["name"]?.text ?? "")") {
                                Text(Fmt.dop(c["balance_dop"]?.text ?? "0")).monospacedDigit()
                            }
                        }
                    }
                }
            }
            .formStyle(.grouped)
        } else { ProgressView().padding(40) }
    }

    private func load() async {
        let p = period
        switch tab {
        case "itbis": itbis = await state.run { try await $0.itbis(period: p) }
        case "aging": aging = await state.run { try await $0.aging() }
        default:
            let code = tab
            report = nil
            report = await state.run { try await $0.taxReport(code, period: p) }
        }
    }

    private func export() async {
        let p = period, code = tab
        guard let data = await state.run({ try await $0.taxReportFile(code, period: p) }) else { return }
        Files.save(data, name: report?.fileName ?? "DGII_F_\(code)_\(p).TXT", type: .plainText)
    }
}
