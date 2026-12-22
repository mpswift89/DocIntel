import DeskKit
import SwiftUI

enum Sidebar {
    struct Item { var nav: Nav, title: String, icon: String }
    static let items = [
        Item(nav: .dashboard, title: "Dashboard", icon: "square.grid.2x2"),
        Item(nav: .requests, title: "Requests", icon: "rectangle.split.3x1"),
        Item(nav: .customers, title: "Customers", icon: "person.2"),
        Item(nav: .cases, title: "Solved Cases", icon: "checkmark.seal"),
        Item(nav: .guides, title: "Guides", icon: "book"),
    ]
}

struct RootView: View {
    @Environment(AppState.self) private var state
    @FocusState private var searching: Bool

    var body: some View {
        @Bindable var state = state
        NavigationSplitView {
            List(selection: Binding(get: { state.nav }, set: { state.query = ""; state.nav = $0 })) {
                ForEach(Sidebar.items, id: \.title) { item in
                    Label(item.title, systemImage: item.icon).badge(badge(item.nav)).tag(item.nav)
                }
            }
            .navigationSplitViewColumnWidth(min: 170, ideal: 190, max: 240)
        } detail: {
            Group {
                if !state.query.trimmingCharacters(in: .whitespaces).isEmpty {
                    SearchResultsView()
                } else {
                    switch state.nav {
                    case .dashboard: DashboardView()
                    case .requests: RequestsView()
                    case .customers: CustomersView()
                    case .cases: CasesView()
                    case .guides: GuidesView()
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .searchable(text: $state.query, placement: .toolbar, prompt: "Search cases, code, guides, customers")
        .searchFocused($searching)
        .background { Button("Search") { searching = true }.keyboardShortcut("k").hidden() }
        .sheet(item: $state.newRequest) { RequestForm(request: $0) }
        .sheet(item: $state.newCustomer) { CustomerForm(customer: $0) }
        .alert("Integrator Desk", isPresented: Binding(get: { state.message != nil }, set: { if !$0 { state.message = nil } })) {
            Button("OK") {}
        } message: { Text(state.message ?? "") }
    }

    private func badge(_ nav: Nav) -> Int {
        nav == .requests ? state.book.requests.count { $0.stage != .new && $0.stage != .delivered } : 0
    }
}

struct SearchResultsView: View {
    @Environment(AppState.self) private var state

    var body: some View {
        let hits = state.hits
        if hits.isEmpty {
            ContentUnavailableView.search(text: state.query)
        } else {
            List(hits) { hit in
                Button { state.open(hit.target) } label: {
                    HStack(alignment: .top, spacing: 12) {
                        Image(systemName: icon(hit.target)).foregroundStyle(.tint).frame(width: 22)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(hit.title).font(.headline)
                            Text(hit.context).font(.caption).foregroundStyle(.secondary)
                            if !hit.snippet.isEmpty { Text(hit.snippet).font(.callout).foregroundStyle(.secondary).lineLimit(2) }
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 5)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
            .navigationTitle("Search")
            .navigationSubtitle("\(hits.count) results")
        }
    }

    private func icon(_ t: Target) -> String {
        switch t {
        case .solvedCase: "checkmark.seal"
        case .guide: "book"
        case .customer: "person.crop.circle"
        case .request: "tray"
        }
    }
}
