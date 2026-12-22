import DeskKit
import SwiftUI

extension Stage {
    var color: Color {
        switch self {
        case .new: .gray
        case .scoping: .purple
        case .building: .blue
        case .testing: .orange
        case .delivered: .green
        }
    }
}

extension Priority { var color: Color { self == .high ? .red : self == .medium ? .orange : .gray } }

extension CodeState {
    var color: Color { self == .ready ? .blue : self == .applied ? .green : .orange }
    var icon: String { self == .ready ? "circle.dashed" : self == .applied ? "checkmark.circle.fill" : "exclamationmark.triangle.fill" }
}

struct Chip: View {
    var text: String
    var icon: String?
    var color: Color = .secondary
    init(_ text: String, icon: String? = nil, color: Color = .secondary) { self.text = text; self.icon = icon; self.color = color }

    var body: some View {
        HStack(spacing: 4) {
            if let icon { Image(systemName: icon) }
            Text(text)
        }
        .font(.caption.weight(.medium)).lineLimit(1).fixedSize()
        .foregroundStyle(color == .secondary ? AnyShapeStyle(.secondary) : AnyShapeStyle(color))
        .padding(.horizontal, 7).padding(.vertical, 2.5)
        .background(color.opacity(0.13), in: Capsule())
    }
}

struct Panel<Content: View>: View {
    var title: String?
    var icon: String?
    @ViewBuilder var content: Content
    init(_ title: String? = nil, icon: String? = nil, @ViewBuilder content: () -> Content) {
        self.title = title; self.icon = icon; self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let title {
                if let icon { Label(title, systemImage: icon).font(.headline) } else { Text(title).font(.headline) }
            }
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 10))
        .overlay { RoundedRectangle(cornerRadius: 10).strokeBorder(.separator.opacity(0.6)) }
    }
}

struct CopyButton: View {
    var text: String
    var title = "Copy"
    @State private var done = false

    var body: some View {
        Button(done ? "Copied" : title, systemImage: done ? "checkmark" : "doc.on.doc") {
            copyText(text)
            done = true
            Task { try? await Task.sleep(for: .seconds(1.5)); done = false }
        }
    }
}

/// Code with a copy button. Long lines scroll instead of wrapping, so what you see is what you paste.
struct CodeBlock: View {
    var text: String
    var caption = ""
    var tint: Color?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(caption).font(.caption.weight(.semibold)).foregroundStyle(tint ?? .secondary)
                Spacer()
                CopyButton(text: text).labelStyle(.iconOnly).buttonStyle(.borderless).controlSize(.small).help("Copy")
            }
            .padding(.horizontal, 10).padding(.vertical, 5)
            Divider()
            ScrollView(.horizontal) {
                Text(text).font(.system(size: 12, design: .monospaced)).textSelection(.enabled)
                    .fixedSize(horizontal: true, vertical: true).padding(10)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background((tint ?? .gray).opacity(0.07), in: RoundedRectangle(cornerRadius: 8))
        .overlay { RoundedRectangle(cornerRadius: 8).strokeBorder((tint ?? .gray).opacity(0.25)) }
    }
}

/// A `git diff`, file by file.
struct DiffView: View {
    var diff: String

    private struct File: Identifiable { var id: Int; var name: String; var text: AttributedString; var raw: String; var added = 0; var removed = 0 }

    private var files: [File] {
        ("\n" + diff).components(separatedBy: "\ndiff --git ").dropFirst().enumerated().map { i, part in
            var file = File(id: i, name: "", text: "", raw: "diff --git " + part)
            for line in part.components(separatedBy: "\n").dropFirst() {
                if line.hasPrefix("+++ b/") { file.name = String(line.dropFirst(6)); continue }
                if ["index ", "--- ", "+++ ", "new file", "deleted file"].contains(where: line.hasPrefix) { continue }
                var a = AttributedString(line + "\n")
                if line.hasPrefix("+") { a.foregroundColor = .green; file.added += 1 }
                else if line.hasPrefix("-") { a.foregroundColor = .red; file.removed += 1 }
                else if line.hasPrefix("@@") { a.foregroundColor = .blue }
                file.text += a
            }
            return file
        }
    }

    var body: some View {
        ForEach(files) { f in
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 8) {
                    Text(f.name).font(.system(.callout, design: .monospaced).weight(.semibold)).textSelection(.enabled)
                    Text("+\(f.added)").foregroundStyle(.green).font(.caption.monospacedDigit())
                    Text("−\(f.removed)").foregroundStyle(.red).font(.caption.monospacedDigit())
                    Spacer()
                    CopyButton(text: f.raw).labelStyle(.iconOnly).buttonStyle(.borderless).controlSize(.small)
                }
                .padding(.horizontal, 10).padding(.vertical, 6)
                Divider()
                ScrollView(.horizontal) {
                    Text(f.text).font(.system(size: 12, design: .monospaced)).textSelection(.enabled)
                        .fixedSize(horizontal: true, vertical: true).padding(10)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.background.secondary, in: RoundedRectangle(cornerRadius: 8))
            .overlay { RoundedRectangle(cornerRadius: 8).strokeBorder(.separator.opacity(0.6)) }
        }
    }
}

struct MarkdownView: View {
    var blocks: [Block]
    init(_ source: String) { blocks = Markdown.parse(source) }

    static func inline(_ s: String) -> AttributedString {
        (try? AttributedString(markdown: s, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(s)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                view(block)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private func view(_ block: Block) -> some View {
        switch block {
        case .heading(let level, let text):
            Text(Self.inline(text)).font(level <= 1 ? .title.bold() : level == 2 ? .title2.bold() : .title3.weight(.semibold))
                .padding(.top, level <= 2 ? 14 : 6).accessibilityAddTraits(.isHeader).id(text)
        case .paragraph(let text):
            Text(Self.inline(text)).textSelection(.enabled).lineSpacing(3).fixedSize(horizontal: false, vertical: true)
        case .quote(let text):
            Text(Self.inline(text)).italic().textSelection(.enabled).padding(.leading, 12)
                .overlay(alignment: .leading) { Rectangle().fill(.tint).frame(width: 3) }
        case .list(let items):
            VStack(alignment: .leading, spacing: 5) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .firstTextBaseline, spacing: 7) {
                        Text(item.marker).foregroundStyle(.secondary).monospacedDigit().frame(minWidth: 16, alignment: .trailing)
                        Text(Self.inline(item.text)).textSelection(.enabled).lineSpacing(3).fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.leading, CGFloat(item.level) * 18)
                }
            }
        case .code(let language, let text):
            CodeBlock(text: text, caption: language)
        case .table(let header, let rows):
            Grid(alignment: .topLeading, horizontalSpacing: 18, verticalSpacing: 7) {
                GridRow { ForEach(Array(header.enumerated()), id: \.offset) { Text(Self.inline($1)).fontWeight(.semibold) } }
                Divider()
                ForEach(Array(rows.enumerated()), id: \.offset) { i, row in
                    GridRow {
                        ForEach(Array(row.enumerated()), id: \.offset) {
                            Text(Self.inline($1)).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    if i < rows.count - 1 { Divider().opacity(0.4) }
                }
            }
            .padding(12)
            .background(.background.secondary, in: RoundedRectangle(cornerRadius: 8))
        }
    }
}
