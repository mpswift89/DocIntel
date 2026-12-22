import DeskKit
import SwiftUI

struct CustomersView: View {
    @Environment(AppState.self) private var state

    var body: some View {
        @Bindable var state = state
        HSplitView {
            List(state.book.customers.sorted { $0.name.localizedCompare($1.name) == .orderedAscending }, selection: $state.openCustomer) { c in
                VStack(alignment: .leading, spacing: 2) {
                    Text(c.name).fontWeight(.medium)
                    Text("\(c.sector) · \(c.city)").font(.caption).foregroundStyle(.secondary)
                }
                .padding(.vertical, 3).tag(c.id)
            }
            .frame(minWidth: 230, idealWidth: 270, maxWidth: 360)
            Group {
                if let c = state.customer(state.openCustomer) {
                    CustomerDetail(customer: c).id(c.id)
                } else {
                    ContentUnavailableView("Choose a customer", systemImage: "person.2", description: Text("Or add one with ⇧⌘N."))
                }
            }
            .frame(minWidth: 420, maxWidth: .infinity, maxHeight: .infinity)
        }
        .toolbar { Button("New Customer", systemImage: "person.badge.plus") { state.newCustomer = Customer() } }
        .navigationTitle("Customers")
        .navigationSubtitle("\(state.book.customers.count)")
    }
}

private struct CustomerDetail: View {
    @Environment(AppState.self) private var state
    var customer: Customer
    @State private var confirmDelete = false

    var body: some View {
        let requests = state.book.requests.filter { $0.customer == customer.id }
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(customer.name).font(.title2.bold()).textSelection(.enabled)
                        Text("\(customer.sector) · \(customer.city)").foregroundStyle(.secondary)
                    }
                    Spacer()
                    if customer.demo == true { Chip("Fictional", color: .purple) }
                    Button("Edit…") { state.newCustomer = customer }
                    Button("New Request", systemImage: "plus") {
                        state.newRequest = Request(customer: customer.id, platform: requests.first?.platform ?? state.content.platforms[0].id)
                    }
                }
                Panel("Contact", icon: "person.crop.circle") {
                    Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 14, verticalSpacing: 6) {
                        line("Name", customer.contact)
                        line("Role", customer.role)
                        line("Email", customer.email)
                        line("Phone", customer.phone)
                        line("Plan", customer.plan)
                    }
                }
                if !customer.notes.isEmpty {
                    Panel("Notes", icon: "note.text") { Text(customer.notes).textSelection(.enabled) }
                }
                Panel("Requests", icon: "tray") {
                    if requests.isEmpty { Text("None yet.").foregroundStyle(.secondary) }
                    ForEach(requests) { r in
                        Button { state.open(.request(r.id)) } label: {
                            HStack {
                                Text(r.title)
                                Spacer()
                                Chip(r.stage.title, color: r.stage.color)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain).padding(.vertical, 2)
                    }
                }
                Button("Delete customer…", role: .destructive) { confirmDelete = true }
            }
            .padding(20)
        }
        .confirmationDialog("Delete \(customer.name)?", isPresented: $confirmDelete) {
            Button("Delete customer and \(requests.count) requests", role: .destructive) { state.change { $0.deleteCustomer(customer.id) } }
        } message: { Text("This cannot be undone.") }
    }

    @ViewBuilder private func line(_ label: String, _ value: String) -> some View {
        if !value.isEmpty {
            GridRow { Text(label).foregroundStyle(.secondary); Text(value).textSelection(.enabled) }
        }
    }
}

struct CustomerForm: View {
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State var customer: Customer

    var body: some View {
        VStack(spacing: 14) {
            Form {
                TextField("Company", text: $customer.name)
                TextField("Sector", text: $customer.sector, prompt: Text("Courier, bank, retail…"))
                TextField("City", text: $customer.city)
                TextField("Contact", text: $customer.contact)
                TextField("Role", text: $customer.role)
                TextField("Email", text: $customer.email)
                TextField("Phone", text: $customer.phone)
                TextField("Plan", text: $customer.plan, prompt: Text("What they pay for"))
                TextField("Notes", text: $customer.notes, axis: .vertical).lineLimit(3...8)
            }
            HStack {
                Text("Saved only on this Mac.").font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Save") {
                    state.save(customer)
                    state.open(.customer(customer.id))
                    dismiss()
                }
                .keyboardShortcut(.defaultAction)
                .disabled(customer.name.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .padding(20).frame(width: 480)
    }
}
