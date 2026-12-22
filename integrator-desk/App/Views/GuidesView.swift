import DeskKit
import SwiftUI

struct GuidesView: View {
    @Environment(AppState.self) private var state

    var body: some View {
        @Bindable var state = state
        HSplitView {
            List(selection: $state.openGuide) {
                Section("Your business") { rows("") }
                ForEach(state.content.platforms) { p in Section(p.name) { rows(p.id) } }
            }
            .frame(minWidth: 230, idealWidth: 270, maxWidth: 360)
            Group {
                if let g = state.openGuide.flatMap(state.content.guide) { GuideDetail(guide: g).id(g.id) }
            }
            .frame(minWidth: 460, maxWidth: .infinity, maxHeight: .infinity)
        }
        .onAppear { if state.openGuide == nil { state.openGuide = state.content.guides.first?.id } }
        .navigationTitle("Guides")
    }

    private func rows(_ platform: String) -> some View {
        ForEach(state.content.guides.filter { $0.platform == platform }) { g in
            VStack(alignment: .leading, spacing: 2) {
                Text(g.title)
                Text("\(g.audience) · \(g.language)").font(.caption).foregroundStyle(.secondary)
            }
            .padding(.vertical, 2).tag(g.id)
        }
    }
}

private struct GuideDetail: View {
    @Environment(AppState.self) private var state
    var guide: Guide

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Text(guide.title).font(.largeTitle.bold())
                    HStack { Chip(guide.audience, icon: "person"); Chip(guide.language, icon: "globe") }
                    MarkdownView(guide.body)
                }
                .frame(maxWidth: 780, alignment: .leading)
                .padding(28)
                .frame(maxWidth: .infinity)
            }
            .toolbar {
                Menu("Contents", systemImage: "list.bullet.indent") {
                    ForEach(guide.sections.map(\.heading).filter { !$0.isEmpty }, id: \.self) { h in
                        Button(h) { withAnimation { proxy.scrollTo(h, anchor: .top) } }
                    }
                }
                .help("Jump to a section")
            }
            .onAppear { jump(proxy) }
            .onChange(of: state.guideSection) { jump(proxy) }
        }
    }

    private func jump(_ proxy: ScrollViewProxy) {
        let section = state.guideSection
        guard !section.isEmpty else { return }
        state.guideSection = ""
        Task { proxy.scrollTo(section, anchor: .top) }  // after the text has its size
    }
}
