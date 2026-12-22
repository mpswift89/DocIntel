import DeskKit
import SwiftUI

struct RequestsView: View {
    @Environment(AppState.self) private var state
    @AppStorage("requestsAsBoard") private var board = true
    @State private var platform = ""
    @State private var customer = ""
    @State private var order = [KeyPathComparator(\Request.priority), KeyPathComparator(\Request.received, order: .reverse)]

    private var shown: [Request] {
        state.book.requests.filter { (platform.isEmpty || $0.platform == platform) && (customer.isEmpty || $0.customer == customer) }
    }

    var body: some View {
        @Bindable var state = state
        HStack(spacing: 0) {
            VStack(spacing: 0) {
                HStack {
                    Picker("Platform", selection: $platform) {
                        Text("All platforms").tag("")
                        ForEach(state.content.platforms) { Text($0.name).tag($0.id) }
                    }
                    .frame(width: 180)
                    Picker("Customer", selection: $customer) {
                        Text("All customers").tag("")
                        ForEach(state.book.customers) { Text($0.name).tag($0.id) }
                    }
                    .frame(width: 240)
                    Spacer()
                    Picker("View", selection: $board) {
                        Label("Board", systemImage: "rectangle.split.3x1").tag(true)
                        Label("List", systemImage: "list.bullet").tag(false)
                    }
                    .pickerStyle(.segmented).fixedSize()
                }
                .labelsHidden()
                .padding(.horizontal, 16).padding(.vertical, 10)
                Divider()
                if board { boardView } else { table }
            }
            .frame(minWidth: 0, maxWidth: .infinity)
            if let r = state.request(state.openRequest) {
                Divider()
                RequestDetail(request: r).id(r.id).frame(width: 370)
            }
        }
        .toolbar {
            Button("New Request", systemImage: "plus") {
                state.newRequest = Request(customer: customer, platform: platform.isEmpty ? state.content.platforms[0].id : platform)
            }
        }
        .navigationTitle("Requests")
        .navigationSubtitle("\(shown.count)")
    }

    private var boardView: some View {
        HStack(alignment: .top, spacing: 10) {
            ForEach(Stage.allCases) { stage in
                let cards = shown.filter { $0.stage == stage }.sorted { ($0.priority, $0.received) < ($1.priority, $1.received) }
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Circle().fill(stage.color).frame(width: 9, height: 9)
                        Text(stage.title).fontWeight(.semibold)
                        Spacer()
                        Text("\(cards.count)").foregroundStyle(.secondary).monospacedDigit()
                    }
                    ScrollView {
                        LazyVStack(spacing: 8) {
                            ForEach(cards) { r in
                                Card(request: r, selected: state.openRequest == r.id)
                                    .onTapGesture { state.openRequest = r.id }
                                    .draggable(r.id)
                                    .contextMenu { MoveMenu(request: r) }
                            }
                        }
                        .frame(maxWidth: .infinity)
                    }
                }
                .padding(10)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 10))
                .dropDestination(for: String.self) { ids, _ in
                    ids.forEach { state.update($0) { $0.move(to: stage) } }
                    return !ids.isEmpty
                }
            }
        }
        .padding(12)
    }

    private var table: some View {
        @Bindable var state = state
        return Table(shown.sorted(using: order), selection: $state.openRequest, sortOrder: $order) {
            TableColumn("Priority", value: \.priority) { Chip($0.priority.rawValue, color: $0.priority.color) }.width(80)
            TableColumn("Request", value: \.title)
            TableColumn("Customer", value: \.customer) { Text(state.customer($0.customer)?.name ?? "") }
            TableColumn("Platform", value: \.platform) { Text(state.content.platform($0.platform)?.name ?? "") }.width(120)
            TableColumn("Stage", value: \.stage.rawValue) { Chip($0.stage.title, color: $0.stage.color) }.width(90)
            TableColumn("Due") { r in
                Text(r.due?.formatted(date: .abbreviated, time: .omitted) ?? "—").foregroundStyle(r.isLate() ? .red : .secondary)
            }
            .width(110)
        }
    }
}

struct MoveMenu: View {
    @Environment(AppState.self) private var state
    var request: Request
    var body: some View {
        ForEach(Stage.allCases.filter { $0 != request.stage }) { s in
            Button("Move to \(s.title)") { state.update(request.id) { $0.move(to: s) } }
        }
    }
}

private struct Card: View {
    @Environment(AppState.self) private var state
    var request: Request
    var selected: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(request.title).font(.callout.weight(.medium)).lineLimit(3).fixedSize(horizontal: false, vertical: true)
            Text(state.customer(request.customer)?.name ?? "No customer").font(.caption).foregroundStyle(.secondary).lineLimit(1)
            HStack(spacing: 6) {
                Circle().fill(request.priority.color).frame(width: 7, height: 7).help("\(request.priority.rawValue) priority")
                if let id = request.caseId { Text(id).font(.caption2.weight(.semibold)).foregroundStyle(.tint) }
                Spacer()
                if let due = request.due {
                    Text(due, format: .dateTime.day().month()).font(.caption2).foregroundStyle(request.isLate() ? .red : .secondary)
                }
                if request.progress > 0 {
                    ProgressView(value: request.progress).progressViewStyle(.circular).controlSize(.mini)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(.background, in: RoundedRectangle(cornerRadius: 8))
        .overlay { RoundedRectangle(cornerRadius: 8).strokeBorder(selected ? AnyShapeStyle(.tint) : AnyShapeStyle(.separator.opacity(0.7)), lineWidth: selected ? 2 : 1) }
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isButton)
    }
}

struct RequestDetail: View {
    @Environment(AppState.self) private var state
    var request: Request
    @State private var note = ""
    @State private var newItem = ""
    @State private var confirmDelete = false

    private var solved: Case? { request.caseId.flatMap(state.content.solvedCase) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        Text("Request").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                        Spacer()
                        Button("Close", systemImage: "xmark") { state.openRequest = nil }.labelStyle(.iconOnly).buttonStyle(.borderless)
                            .keyboardShortcut(.cancelAction)
                    }
                    Text(request.title).font(.title3.weight(.semibold)).textSelection(.enabled)
                    HStack {
                        if let c = state.customer(request.customer) {
                            Button(c.name) { state.open(.customer(c.id)) }.buttonStyle(.link)
                        }
                        if let p = state.content.platform(request.platform) { Text(p.name).foregroundStyle(.secondary) }
                    }
                }
                Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 10, verticalSpacing: 8) {
                    GridRow {
                        Text("Stage").foregroundStyle(.secondary)
                        Picker("Stage", selection: bind(\.stage) { $0.move(to: $1) }) { ForEach(Stage.allCases) { Text($0.title).tag($0) } }
                    }
                    GridRow {
                        Text("Priority").foregroundStyle(.secondary)
                        Picker("Priority", selection: bind(\.priority) { $0.priority = $1 }) { ForEach(Priority.allCases) { Text($0.rawValue).tag($0) } }
                    }
                    GridRow {
                        Text("Due").foregroundStyle(.secondary)
                        HStack {
                            if let due = request.due {
                                DatePicker("Due", selection: Binding(get: { due }, set: { d in state.update(request.id) { $0.due = d } }), displayedComponents: .date)
                                Button("Clear", systemImage: "xmark.circle") { state.update(request.id) { $0.due = nil } }.labelStyle(.iconOnly).buttonStyle(.borderless)
                                if request.isLate() { Chip("Late", color: .red) }
                            } else {
                                Button("Set a date") {
                                    state.update(request.id) { $0.due = Calendar.current.date(byAdding: .day, value: 7, to: .now) }
                                }
                            }
                        }
                    }
                }
                .labelsHidden()

                if !request.body.isEmpty {
                    Text(MarkdownView.inline(request.body)).textSelection(.enabled).italic().padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 8))
                }

                HStack {
                    if let c = solved {
                        Button("Solved case \(c.id)", systemImage: "checkmark.seal") { state.open(.solvedCase(c.id)) }.buttonStyle(.borderedProminent)
                    }
                    if let p = state.content.platform(request.platform) {
                        CopyButton(text: AssistantPrompt.text(title: request.title, request: request.body, platform: p,
                                                              project: state.folder(p.id).path, solved: solved), title: "Copy AI prompt")
                            .help("Instructions for Claude Code, or another coding assistant, to work on this request in the project")
                    }
                }

                VStack(alignment: .leading, spacing: 7) {
                    Text("Checklist").font(.headline)
                    ForEach(request.checklist) { item in
                        HStack(alignment: .firstTextBaseline) {
                            Toggle(isOn: Binding(get: { item.done }, set: { v in edit(item) { $0.done = v } })) {
                                Text(item.text).strikethrough(item.done).foregroundStyle(item.done ? .secondary : .primary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            Spacer()
                        }
                        .contextMenu { Button("Remove") { state.update(request.id) { $0.checklist.removeAll { $0.id == item.id } } } }
                    }
                    TextField("Add an item", text: $newItem).textFieldStyle(.roundedBorder).onSubmit {
                        let text = newItem.trimmingCharacters(in: .whitespaces)
                        if !text.isEmpty { state.update(request.id) { $0.checklist.append(ChecklistItem(text)) } }
                        newItem = ""
                    }
                }

                VStack(alignment: .leading, spacing: 7) {
                    Text("Notes and activity").font(.headline)
                    TextField("Write a note and press Return", text: $note, axis: .vertical).textFieldStyle(.roundedBorder).onSubmit {
                        state.update(request.id) { $0.note(note) }
                        note = ""
                    }
                    ForEach(request.activity.reversed()) { a in
                        VStack(alignment: .leading, spacing: 1) {
                            Text(a.text).foregroundStyle(a.isNote ? .primary : .secondary).textSelection(.enabled)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(a.on, format: .dateTime.day().month().year().hour().minute()).font(.caption).foregroundStyle(.tertiary)
                        }
                    }
                    Text("Received \(request.received.formatted(date: .abbreviated, time: .omitted))").font(.caption).foregroundStyle(.tertiary)
                }
                Divider()
                HStack {
                    Button("Edit…") { state.newRequest = request }
                    Spacer()
                    Button("Delete…", role: .destructive) { confirmDelete = true }
                }
            }
            .padding(16)
        }
        .confirmationDialog("Delete “\(request.title)”?", isPresented: $confirmDelete) {
            Button("Delete", role: .destructive) { state.change { $0.requests.removeAll { $0.id == request.id } } }
        } message: { Text("Its notes and checklist are deleted too.") }
    }

    private func bind<V>(_ key: KeyPath<Request, V>, _ set: @escaping (inout Request, V) -> Void) -> Binding<V> {
        Binding(get: { request[keyPath: key] }, set: { v in state.update(request.id) { set(&$0, v) } })
    }

    private func edit(_ item: ChecklistItem, _ change: (inout ChecklistItem) -> Void) {
        state.update(request.id) { r in
            if let i = r.checklist.firstIndex(where: { $0.id == item.id }) { change(&r.checklist[i]) }
        }
    }
}

struct RequestForm: View {
    @Environment(AppState.self) private var state
    @Environment(\.dismiss) private var dismiss
    @State var request: Request

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Form {
                TextField("Title", text: $request.title, prompt: Text("What do they need?"))
                Picker("Customer", selection: $request.customer) {
                    Text("Choose…").tag("")
                    ForEach(state.book.customers) { Text($0.name).tag($0.id) }
                }
                Picker("Platform", selection: $request.platform) { ForEach(state.content.platforms) { Text($0.name).tag($0.id) } }
                Picker("Priority", selection: $request.priority) { ForEach(Priority.allCases) { Text($0.rawValue).tag($0) } }
                Picker("Similar solved case", selection: $request.caseId) {
                    Text("None").tag(String?.none)
                    ForEach(state.content.cases.filter { $0.platform == request.platform }) { Text("\($0.id) · \($0.title)").tag(String?.some($0.id)) }
                }
                LabeledContent("Their words") {
                    TextEditor(text: $request.body).font(.body).frame(height: 130)
                        .overlay { RoundedRectangle(cornerRadius: 5).strokeBorder(.separator) }
                }
            }
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Save") {
                    state.save(request)
                    state.open(.request(request.id))
                    dismiss()
                }
                .keyboardShortcut(.defaultAction)
                .disabled(request.title.trimmingCharacters(in: .whitespaces).isEmpty || request.customer.isEmpty)
            }
        }
        .padding(20).frame(width: 560)
        .onChange(of: request.platform) { request.caseId = nil }
    }
}
