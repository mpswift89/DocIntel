import Charts
import CRMKit
import SwiftUI

struct DashboardView: View {
    @Environment(AppState.self) private var state
    @State private var data: Dashboard?
    @State private var hovered: String?

    var body: some View {
        ScrollView {
            if let d = data {
                VStack(alignment: .leading, spacing: 18) {
                    Text("Paquetes").font(.headline)
                    LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 12), count: 4), spacing: 12) {
                        KPI(title: "En Miami", value: "\(d.inMiami)", icon: "building.2")
                        KPI(title: "En vuelo", value: "\(d.inTransit)", icon: "airplane")
                        KPI(title: "En Aduanas", value: "\(d.inCustoms)", icon: "checkmark.shield")
                        KPI(title: "Listos para retirar", value: "\(d.readyForPickup)", icon: "storefront")
                        KPI(title: "Retenidos", value: "\(d.onHold)", detail: "requieren acción", icon: "hand.raised")
                        KPI(title: "Esperando aprobación IA", value: "\(d.awaitingApproval)", icon: "sparkles")
                        KPI(title: "Manifiestos abiertos", value: "\(d.openManifests)", icon: "list.clipboard")
                        KPI(title: "Clientes", value: "\(d.customers)", icon: "person.2")
                    }
                    if state.can("invoices.read") {
                        Text("Facturación del mes").font(.headline)
                        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 12), count: 4), spacing: 12) {
                            KPI(title: "Facturado", value: Fmt.dop(d.invoicedMonthDop), detail: "ITBIS \(Fmt.dop(d.itbisMonthDop))", icon: "doc.text")
                            KPI(title: "Cobrado", value: Fmt.dop(d.collectedMonthDop), icon: "banknote")
                            KPI(title: "Por cobrar", value: Fmt.dop(d.receivableDop), detail: "todas las fechas", icon: "clock")
                            KPI(title: "e-CF pendientes DGII", value: "\(d.invoicesPendingDgii)",
                                detail: d.invoicesRejected > 0 ? "\(d.invoicesRejected) rechazadas" : "", icon: "building.columns")
                        }
                    }
                    intakeChart(d.receivedLast14Days)
                }
                .padding(20)
            } else {
                ProgressView().padding(60)
            }
        }
        .task(id: state.reloadToken) { data = await state.run { try await $0.dashboard() } }
    }

    private func intakeChart(_ days: [DailyCount]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Text("Paquetes recibidos en Miami · últimos 14 días").font(.headline)
                Spacer()
                if let h = hovered, let p = days.first(where: { $0.day == h }) {
                    Text("\(Fmt.date(p.day, time: false)): \(p.count) paquetes").font(.callout).monospacedDigit()
                } else {
                    Text("Total \(days.reduce(0) { $0 + $1.count })").font(.callout).foregroundStyle(.secondary)
                }
            }
            Chart(days, id: \.day) { p in
                BarMark(x: .value("Día", p.day), y: .value("Paquetes", p.count), width: .ratio(0.6))
                    .clipShape(UnevenRoundedRectangle(topLeadingRadius: 4, topTrailingRadius: 4))
                    .foregroundStyle(hovered == nil || hovered == p.day ? Color.accentColor : Color.accentColor.opacity(0.35))
            }
            .chartXSelection(value: $hovered)
            .chartXAxis {
                AxisMarks { value in
                    AxisValueLabel { Text(String((value.as(String.self) ?? "").suffix(5))).font(.caption2) }
                }
            }
            .chartYAxis { AxisMarks { _ in AxisGridLine().foregroundStyle(.quaternary); AxisValueLabel() } }
            .frame(height: 220)
            .accessibilityLabel("Paquetes recibidos por día")
        }
        .padding(14)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 10))
    }
}
