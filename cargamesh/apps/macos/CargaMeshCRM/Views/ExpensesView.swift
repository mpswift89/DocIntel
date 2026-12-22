import CRMKit
import SwiftUI

/// Purchases and expenses with a supplier NCF/e-NCF: the source of the 606 and of deductible ITBIS.
struct ExpensesView: View {
    @Environment(AppState.self) private var state
    @State private var period = Fmt.period(.now)
    @State private var items: [Expense] = []
    @State private var suppliers: [Supplier] = []
    @State private var showNew = false
    @State private var showSupplier = false

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                TextField("Período (AAAAMM)", text: $period).frame(width: 120).onSubmit { Task { await load() } }
                Spacer()
                Text("ITBIS facturado: \(Fmt.dop(items.reduce(Decimal(0)) { $0 + $1.itbisDop.decimal }))").monospacedDigit()
                Button("Nuevo suplidor") { showSupplier = true }
                Button("Registrar gasto", systemImage: "plus") { showNew = true }
            }
            .padding(8)
            Table(items) {
                TableColumn("Fecha") { Text(Fmt.date($0.issuedOn, time: false)) }.width(90)
                TableColumn("Suplidor") { Text($0.supplierName) }
                TableColumn("NCF") { Text($0.ncf).monospaced() }
                TableColumn("Tipo") { e in Text(DGIICodes.expenseTypes.first { $0.0 == e.expenseType }?.1 ?? e.expenseType).lineLimit(1) }
                TableColumn("Servicios + bienes") { Text(Fmt.dop($0.servicesDop.decimal + $0.goodsDop.decimal)).monospacedDigit() }
                TableColumn("ITBIS") { Text(Fmt.dop($0.itbisDop)).monospacedDigit() }
                TableColumn("") { e in
                    Button("Eliminar", systemImage: "trash") { Task { await state.run { try await $0.deleteExpense(e.id) }; await load() } }
                        .labelStyle(.iconOnly).buttonStyle(.borderless)
                }.width(30)
            }
        }
        .task(id: state.reloadToken) { await load() }
        .sheet(isPresented: $showNew) { ExpenseEditor(suppliers: suppliers.filter { !$0.rnc.isEmpty }) { Task { await load() } } }
        .sheet(isPresented: $showSupplier) { SupplierEditor { Task { await load() } } }
    }

    private func load() async {
        items = await state.run { [period] in try await $0.expenses(period: period).items } ?? []
        suppliers = await state.run { try await $0.suppliers(kind: "vendor,airline,broker").items } ?? []
    }
}

struct ExpenseEditor: View {
    let suppliers: [Supplier]
    var saved: () -> Void
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var e = ExpenseInput()
    @State private var issued = Date.now
    @State private var paid = Date.now

    var body: some View {
        Form {
            Picker("Suplidor", selection: $e.supplierId) {
                Text("—").tag("")
                ForEach(suppliers) { Text("\($0.name) · \($0.rnc)").tag($0.id) }
            }
            .onChange(of: e.supplierId) { _, id in e.expenseType = suppliers.first { $0.id == id }?.defaultExpenseType ?? e.expenseType }
            TextField("NCF / e-NCF del suplidor", text: $e.ncf)
            DatePicker("Fecha del comprobante", selection: $issued, displayedComponents: .date)
            DatePicker("Fecha de pago", selection: $paid, displayedComponents: .date)
            Picker("Tipo de bienes y servicios", selection: $e.expenseType) { ForEach(DGIICodes.expenseTypes, id: \.0) { Text("\($0.0) · \($0.1)").tag($0.0) } }
            MoneyField(title: "Monto servicios (RD$)", text: $e.servicesDop)
            MoneyField(title: "Monto bienes (RD$)", text: $e.goodsDop)
            MoneyField(title: "ITBIS facturado", text: $e.itbisDop)
            MoneyField(title: "ITBIS retenido", text: $e.itbisWithheldDop)
            MoneyField(title: "ISR retenido", text: $e.isrWithheldDop)
            Picker("Forma de pago", selection: $e.paymentForm) { ForEach(DGIICodes.paymentForms, id: \.0) { Text("\($0.0) · \($0.1)").tag($0.0) } }
            TextField("Descripción", text: $e.description)
            HStack {
                Button("Cancelar") { dismiss() }.keyboardShortcut(.cancelAction)
                Spacer()
                Button("Guardar") {
                    var body = e
                    body.issuedOn = Fmt.apiDate(issued)
                    body.paidOn = Fmt.apiDate(paid)
                    body.ncf = body.ncf.uppercased()
                    Task { if await state.run({ try await $0.createExpense(body) }) != nil { saved(); dismiss() } }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(e.supplierId.isEmpty || e.ncf.count < 11)
            }
        }
        .formStyle(.grouped)
        .frame(width: 520)
        .padding()
    }
}

struct SupplierEditor: View {
    var saved: () -> Void
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var rnc = ""
    @State private var kind = "vendor"
    @State private var type = "02"

    var body: some View {
        Form {
            TextField("Nombre o razón social", text: $name)
            TextField("RNC o cédula", text: $rnc)
            Picker("Tipo", selection: $kind) {
                Text("Proveedor local").tag("vendor"); Text("Aerolínea").tag("airline"); Text("Agente aduanal").tag("broker"); Text("Tienda (EE.UU.)").tag("merchant")
            }
            Picker("Tipo de gasto por defecto", selection: $type) { ForEach(DGIICodes.expenseTypes, id: \.0) { Text("\($0.0) · \($0.1)").tag($0.0) } }
            HStack {
                Button("Cancelar") { dismiss() }
                Spacer()
                Button("Guardar") {
                    Task {
                        let body = ["name": name, "rnc": rnc, "kind": kind, "default_expense_type": type, "country": kind == "merchant" ? "US" : "DO"]
                        if await state.run({ try await $0.createSupplier(body) }) != nil { saved(); dismiss() }
                    }
                }
                .keyboardShortcut(.defaultAction).disabled(name.isEmpty)
            }
        }
        .formStyle(.grouped).frame(width: 440).padding()
    }
}
