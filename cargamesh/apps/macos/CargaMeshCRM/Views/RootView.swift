import CRMKit
import SwiftUI

struct RootView: View {
    @Environment(AppState.self) private var state

    var body: some View {
        @Bindable var state = state
        NavigationSplitView {
            List(selection: Binding(get: { state.nav }, set: { if let v = $0 { state.nav = v } })) {
                ForEach(groups, id: \.0) { group, items in
                    Section(group) {
                        ForEach(items) { item in
                            Label(item.title, systemImage: item.icon).tag(item)
                        }
                    }
                }
            }
            .navigationSplitViewColumnWidth(min: 200, ideal: 220)
            .safeAreaInset(edge: .bottom) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(state.userName).font(.callout.weight(.medium))
                    Text("\(state.me?.tenant.name ?? "") · \(state.me?.role ?? "")").font(.caption).foregroundStyle(.secondary)
                    if state.signedInLocally {
                        Label("Modo local (demo)", systemImage: "laptopcomputer").font(.caption).foregroundStyle(.orange)
                        if state.localTenants.count > 1 {
                            Menu("Cambiar courier") {
                                ForEach(state.localTenants) { t in
                                    Button(t.name) { Task { await state.switchLocalTenant(t.id) } }
                                }
                            }
                            .menuStyle(.borderlessButton).font(.caption).fixedSize()
                        }
                    }
                    Button("Cerrar sesión") { Task { await state.logout() } }.buttonStyle(.link).font(.caption)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
            }
        } detail: {
            VStack(spacing: 0) {
                Banner()
                screen.frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            .navigationTitle(state.nav.title)
        }
    }

    private var groups: [(String, [NavItem])] {
        var out: [(String, [NavItem])] = []
        for item in state.visibleItems {
            if let i = out.firstIndex(where: { $0.0 == item.group }) { out[i].1.append(item) } else { out.append((item.group, [item])) }
        }
        return out
    }

    @ViewBuilder private var screen: some View {
        switch state.nav {
        case .dashboard: DashboardView()
        case .receive: ReceiveView()
        case .packages: PackagesView()
        case .manifests: ManifestsView()
        case .customers: CustomersView()
        case .invoices: InvoicesView()
        case .received: ReceivedEcfView()
        case .expenses: ExpensesView()
        case .accounting: AccountingView()
        case .cargamesh: CargaMeshView()
        case .settings: SettingsView()
        }
    }
}
