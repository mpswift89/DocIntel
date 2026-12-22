import DeskKit
import SwiftUI

struct DashboardView: View {
    @Environment(AppState.self) private var state

    var body: some View {
        let requests = state.book.requests
        let active = requests.filter { $0.stage != .new && $0.stage != .delivered }
        let late = requests.filter { $0.isLate() }
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(spacing: 12) {
                    tile("New", requests.count { $0.stage == .new }, "tray", .gray)
                    tile("In progress", active.count, "hammer", .blue)
                    tile("Late", late.count, "clock.badge.exclamationmark", late.isEmpty ? .gray : .red)
                    tile("Delivered", requests.count { $0.stage == .delivered }, "checkmark.circle", .green)
                }
                HStack(alignment: .top, spacing: 14) {
                    Panel("What to do next", icon: "arrow.right.circle") {
                        let next = nextUp(requests)
                        if next.isEmpty {
                            Text("Nothing is waiting. Add a request with ⌘N.").foregroundStyle(.secondary)
                        }
                        ForEach(next) { r in
                            Button { state.open(.request(r.id)) } label: { row(r) }.buttonStyle(.plain)
                        }
                    }
                    Panel("The platforms", icon: "square.stack.3d.up") {
                        ForEach(state.content.platforms) { p in platform(p) }
                    }
                    .frame(maxWidth: 440)
                }
                Panel("Learn by doing", icon: "graduationcap") {
                    Text("Each request comes with a solution that a program proved. Start with these three, in order.").foregroundStyle(.secondary)
                    HStack(spacing: 10) {
                        ForEach(["CM-02", "DI-05", "LB-01"].compactMap(state.content.solvedCase)) { c in
                            Button { state.open(.solvedCase(c.id)) } label: {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(c.id).font(.caption.weight(.semibold)).foregroundStyle(.tint)
                                    Text(c.title).font(.callout.weight(.medium)).multilineTextAlignment(.leading)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading).padding(6)
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    Button("Read “Start here”") { state.open(.guide("start-here", section: "")) }.buttonStyle(.link)
                }
            }
            .padding(20)
        }
        .navigationTitle("Dashboard")
    }

    /// Late first, then what is already started, then new requests by priority.
    private func nextUp(_ all: [Request]) -> [Request] {
        let open = all.filter { $0.stage != .delivered }
        return Array(open.sorted { a, b in
            func key(_ r: Request) -> (Int, Int, Date, Priority) { (r.isLate() ? 0 : 1, r.stage == .new ? 1 : 0, r.due ?? .distantFuture, r.priority) }
            return key(a) < key(b)
        }.prefix(8))
    }

    private func tile(_ title: String, _ n: Int, _ icon: String, _ color: Color) -> some View {
        Button { state.nav = .requests } label: {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("\(n)").font(.system(size: 30, weight: .semibold, design: .rounded)).monospacedDigit()
                    Text(title).foregroundStyle(.secondary)
                }
                Spacer()
                Image(systemName: icon).font(.title2).foregroundStyle(color)
            }
            .padding(14)
            .background(.background.secondary, in: RoundedRectangle(cornerRadius: 10))
            .overlay { RoundedRectangle(cornerRadius: 10).strokeBorder(.separator.opacity(0.6)) }
        }
        .buttonStyle(.plain)
    }

    private func row(_ r: Request) -> some View {
        HStack(spacing: 10) {
            Circle().fill(r.priority.color).frame(width: 8, height: 8).accessibilityLabel("\(r.priority.rawValue) priority")
            VStack(alignment: .leading, spacing: 1) {
                Text(r.title).lineLimit(1)
                Text(state.customer(r.customer)?.name ?? "").font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            if r.isLate() { Chip("Late", icon: "clock", color: .red) }
            Chip(r.stage.title, color: r.stage.color)
        }
        .padding(.vertical, 3).contentShape(Rectangle())
    }

    private func platform(_ p: Platform) -> some View {
        let cases = state.content.cases.filter { $0.platform == p.id }.count
        let found = FileManager.default.fileExists(atPath: state.folder(p.id).path)
        return HStack(alignment: .top, spacing: 10) {
            Image(systemName: p.icon).font(.title3).foregroundStyle(.tint).frame(width: 26)
            VStack(alignment: .leading, spacing: 3) {
                Text(p.name).fontWeight(.semibold)
                Text(p.tagline).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                HStack {
                    Button("\(cases) cases") { state.query = ""; state.casePlatform = p.id; state.openCase = nil; state.nav = .cases }
                    if let g = state.content.guides.first(where: { $0.platform == p.id }) {
                        Button("Guides") { state.open(.guide(g.id, section: "")) }
                    }
                    Button("Folder") { NSWorkspace.shared.open(state.folder(p.id)) }.disabled(!found)
                }
                .buttonStyle(.link).font(.callout)
                if !found { Text("Project folder not found. Check the settings (⌘,).").font(.caption).foregroundStyle(.orange) }
            }
        }
        .padding(.vertical, 3)
    }
}
