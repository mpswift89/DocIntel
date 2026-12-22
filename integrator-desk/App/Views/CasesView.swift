import DeskKit
import SwiftUI

struct CasesView: View {
    @Environment(AppState.self) private var state
    @State private var level = ""

    private var shown: [Case] {
        state.content.cases.filter { (state.casePlatform.isEmpty || $0.platform == state.casePlatform) && (level.isEmpty || $0.level == level) }
    }

    var body: some View {
        @Bindable var state = state
        HSplitView {
            VStack(spacing: 0) {
                HStack {
                    Picker("Platform", selection: $state.casePlatform) {
                        Text("All platforms").tag("")
                        ForEach(state.content.platforms) { Text($0.name).tag($0.id) }
                    }
                    Picker("Level", selection: $level) {
                        Text("Any level").tag("")
                        ForEach(["Beginner", "Intermediate", "Advanced"], id: \.self) { Text($0).tag($0) }
                    }
                }
                .labelsHidden().padding(8)
                List(shown, selection: $state.openCase) { c in
                    VStack(alignment: .leading, spacing: 3) {
                        HStack {
                            Text(c.id).font(.caption.weight(.semibold)).foregroundStyle(.tint)
                            Text(c.area).font(.caption).foregroundStyle(.secondary)
                            Spacer()
                            Text(c.level).font(.caption).foregroundStyle(.secondary)
                        }
                        Text(c.title).lineLimit(2)
                    }
                    .padding(.vertical, 3).tag(c.id)
                }
            }
            .frame(minWidth: 270, idealWidth: 310, maxWidth: 420)
            Group {
                if let c = state.openCase.flatMap(state.content.solvedCase) { CaseDetail(solved: c).id(c.id) }
            }
            .frame(minWidth: 520, maxWidth: .infinity, maxHeight: .infinity)
        }
        .onAppear { if state.openCase == nil { state.openCase = shown.first?.id } }
        .onChange(of: state.casePlatform) { if !shown.contains(where: { $0.id == state.openCase }) { state.openCase = shown.first?.id } }
        .navigationTitle("Solved Cases")
        .navigationSubtitle("\(shown.count)")
    }
}

private struct CaseDetail: View {
    enum Tab: String, CaseIterable { case request = "Request", change = "Change", diff = "Full Diff", deliver = "Deliver" }
    @Environment(AppState.self) private var state
    var solved: Case
    @AppStorage("caseTab") private var tab: Tab = .request  // stays when you go to another case
    @State private var states: [Int: CodeState] = [:]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header.padding(.horizontal, 22).padding(.top, 16).padding(.bottom, 12)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    switch tab {
                    case .request: request
                    case .change: change
                    case .diff: diff
                    case .deliver: deliver
                    }
                }
                .frame(maxWidth: 900, alignment: .leading)
                .padding(22)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .id(tab)
            if state.runner.caseId == solved.id, state.runner.state != .idle { RunnerPanel() }
        }
        .task(id: "\(state.deskRoot.path) \(state.runner.isRunning)") { await compare() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in Task { await compare() } }
    }

    private func compare() async {
        let steps = solved.steps, folder = state.folder(solved.platform)
        states = await Task.detached {
            Dictionary(uniqueKeysWithValues: steps.enumerated().compactMap { i, s in CodeState.of(s, in: folder).map { (i, $0) } })
        }.value
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(alignment: .firstTextBaseline) {
                Text(solved.title).font(.title2.bold()).textSelection(.enabled)
                Spacer()
                if let day = solved.verifiedOn {
                    Chip("Proven \(day)", icon: "checkmark.seal.fill", color: .green)
                        .help("The test failed before the change and passed after it, and the project's complete test suite passed.")
                } else {
                    Chip("Not proven", icon: "questionmark.circle", color: .orange).help("The case changed after its last proof: make verify")
                }
            }
            HStack(spacing: 6) {
                Text(solved.id).font(.callout.weight(.semibold)).foregroundStyle(.tint)
                Chip(state.content.platform(solved.platform)?.name ?? "")
                Chip(solved.area)
                Chip(solved.level)
                Chip("Size \(solved.size)").help("S: one or two files. M: several. L: a design to think about first.")
                if let c = state.content.customers.first(where: { $0.id == solved.customer }) { Text(c.name).font(.callout).foregroundStyle(.secondary).lineLimit(1) }
            }
            HStack {
                Picker("Part", selection: $tab) { ForEach(Tab.allCases, id: \.self) { Text($0.rawValue).tag($0) } }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
                Spacer()
                practice
            }
        }
    }

    @ViewBuilder private var practice: some View {
        let folder = state.practiceFolder(solved.id)
        let exists = FileManager.default.fileExists(atPath: folder.path)
        if exists {
            Button("Run Checks", systemImage: "play.fill") { run("check", "Checks of \(solved.id)") }
                .buttonStyle(.borderedProminent).disabled(state.runner.isRunning)
                .help("Runs the case's tests in your practice copy")
            Menu("Practice Copy", systemImage: "folder") {
                Button("Show in Finder") { NSWorkspace.shared.open(folder) }
                Button("Open in Terminal") {
                    NSWorkspace.shared.open([folder], withApplicationAt: URL(filePath: "/System/Applications/Utilities/Terminal.app"),
                                            configuration: NSWorkspace.OpenConfiguration())
                }
                Divider()
                Button("Write the Solution in My Copy") { run("solve", "Solution of \(solved.id)") }.disabled(state.runner.isRunning)
            }
            .fixedSize()
        } else {
            Button("Create Practice Copy", systemImage: "plus.square.on.square") { run("practice", "Practice copy of \(solved.id)") }
                .buttonStyle(.borderedProminent).disabled(state.runner.isRunning)
                .help("Copies the project to \(folder.path) with the test already in place. Your project is not touched.")
        }
    }

    private func run(_ command: String, _ title: String) {
        state.runner.start(command, solved.id, desk: state.deskRoot, title: title)
    }

    // MARK: parts

    @ViewBuilder private var request: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("The customer wrote", systemImage: "quote.opening").font(.headline)
            Text(MarkdownView.inline(solved.request)).font(.title3).italic().textSelection(.enabled).lineSpacing(4)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading).padding(16)
        .background(Color.accentColor.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
        Text(MarkdownView.inline(solved.summary)).font(.title3).fixedSize(horizontal: false, vertical: true)
        Panel("Ask before you say yes", icon: "questionmark.bubble") { MarkdownView(solved.ask) }
        VStack(alignment: .leading, spacing: 10) {
            Text("How to think about it").font(.title3.bold())
            MarkdownView(solved.approach)
        }
    }

    @ViewBuilder private var change: some View {
        HStack(alignment: .firstTextBaseline) {
            Text("The marks compare each step with your real project. This app never writes to it.").foregroundStyle(.secondary)
            Spacer()
            Button("Compare Again", systemImage: "arrow.clockwise") { Task { await compare() } }.controlSize(.small)
        }
        ForEach(Array(solved.steps.enumerated()), id: \.offset) { i, step in
            VStack(alignment: .leading, spacing: 9) {
                HStack(spacing: 8) {
                    Text("\(i + 1)").font(.caption.bold()).frame(width: 20, height: 20).background(.tint.opacity(0.18), in: Circle())
                    Text(verb(step)).fontWeight(.semibold)
                    Text(step.target).font(.system(.callout, design: .monospaced)).textSelection(.enabled).lineLimit(1).truncationMode(.middle)
                    Spacer()
                    if let s = states[i] { Chip(s.label, icon: s.icon, color: s.color).help(s.explanation) }
                    if step.kind == .edit, states[i] != .missingProject {
                        Button("Open File") { NSWorkspace.shared.open(state.folder(solved.platform).appending(path: step.target)) }.controlSize(.small)
                    }
                }
                if !step.note.isEmpty { MarkdownView(step.note) }
                ForEach(Array((step.edits ?? []).enumerated()), id: \.offset) { _, e in
                    CodeBlock(text: e.find, caption: "Find", tint: .red)
                    CodeBlock(text: e.replace, caption: "Replace with", tint: .green)
                }
                if let content = step.content { CodeBlock(text: content, caption: step.kind == .test ? "Test" : "New file", tint: step.kind == .test ? .purple : .green) }
                if step.kind == .run { CodeBlock(text: step.target, caption: "Terminal") }
            }
            if i < solved.steps.count - 1 { Divider() }
        }
        Panel("Check it", icon: "terminal") { MarkdownView(solved.check) }
    }

    private func verb(_ s: Step) -> String {
        switch s.kind { case .edit: "Edit"; case .create: "Create"; case .test: "Test"; case .run: "Run" }
    }

    @ViewBuilder private var diff: some View {
        if solved.diff.isEmpty {
            ContentUnavailableView("No diff yet", systemImage: "plus.forwardslash.minus",
                                   description: Text("It is saved when the case is proven: python3 tools/desk.py verify \(solved.id)"))
        } else {
            HStack {
                Text("The complete change, as git shows it.").foregroundStyle(.secondary)
                Spacer()
                CopyButton(text: solved.diff, title: "Copy All")
            }
            DiffView(diff: solved.diff)
        }
    }

    @ViewBuilder private var deliver: some View {
        Panel("Message to the customer", icon: "paperplane") {
            Text(MarkdownView.inline(solved.reply)).textSelection(.enabled).lineSpacing(3).fixedSize(horizontal: false, vertical: true)
            CopyButton(text: solved.reply, title: "Copy Message")
        }
        Panel("Release", icon: "shippingbox") { MarkdownView(solved.release) }
        Panel("Watch out", icon: "exclamationmark.triangle") { MarkdownView(solved.risks) }
        Panel("Go further", icon: "sparkles") { MarkdownView(solved.further) }
        if let p = state.content.platform(solved.platform) {
            Panel("Work on it with an AI assistant", icon: "text.bubble") {
                Text("Copies instructions for Claude Code: the project, the request, and the order to write the test first.").foregroundStyle(.secondary)
                CopyButton(text: AssistantPrompt.text(title: solved.title, request: solved.request, platform: p,
                                                      project: state.folder(p.id).path, solved: solved), title: "Copy AI Prompt")
            }
        }
    }
}

private struct RunnerPanel: View {
    @Environment(AppState.self) private var state

    var body: some View {
        let r = state.runner
        VStack(spacing: 0) {
            Divider()
            HStack {
                switch r.state {
                case .running: ProgressView().controlSize(.small)
                case .finished(true): Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                default: Image(systemName: "xmark.circle.fill").foregroundStyle(.red)
                }
                Text(r.title).fontWeight(.medium)
                Spacer()
                CopyButton(text: r.output).controlSize(.small)
                if r.isRunning { Button("Stop") { r.stop() }.controlSize(.small) }
                else { Button("Close", systemImage: "xmark") { r.clear() }.labelStyle(.iconOnly).buttonStyle(.borderless) }
            }
            .padding(.horizontal, 14).padding(.vertical, 7)
            Divider()
            ScrollView {
                Text(r.output.isEmpty ? "Starting…" : r.output).font(.system(size: 11.5, design: .monospaced)).textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(12)
            }
            .defaultScrollAnchor(.bottom)
            .frame(height: 210)
        }
        .background(.background.secondary)
    }
}
