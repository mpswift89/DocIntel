import AppKit
import CRMKit
import PDFKit
import SwiftUI
import UniformTypeIdentifiers

struct StatusBadge: View {
    let text: String
    let tone: Tone

    enum Tone { case neutral, info, good, warning, critical }

    init(_ text: String, tone: Tone = .neutral) { self.text = text; self.tone = tone }

    static func package(_ s: String) -> StatusBadge {
        let tone: Tone = switch s {
        case "delivered": .good
        case "on_hold", "returned": .critical
        case "awaiting_approval", "in_customs": .warning
        case "in_transit", "arrived_dr", "customs_released", "at_branch", "out_for_delivery", "manifested": .info
        default: .neutral
        }
        return StatusBadge(PackageStatus.label(s), tone: tone)
    }

    static func invoice(_ s: String) -> StatusBadge {
        let tone: Tone = switch s {
        case "accepted": .good
        case "accepted_conditional", "signed", "sent": .warning
        case "rejected": .critical
        case "draft", "voided": .neutral
        default: .info
        }
        return StatusBadge(InvoiceStatus.label(s), tone: tone)
    }

    var body: some View {
        // Icon + text, never color alone.
        Label(text, systemImage: icon)
            .font(.caption.weight(.medium))
            .padding(.horizontal, 7).padding(.vertical, 2)
            .background(color.opacity(0.14), in: Capsule())
            .foregroundStyle(.primary)
            .overlay(Capsule().strokeBorder(color.opacity(0.5), lineWidth: 1))
            .fixedSize()
    }

    private var color: Color {
        switch tone {
        case .neutral: .gray
        case .info: .blue
        case .good: .green
        case .warning: .orange
        case .critical: .red
        }
    }

    private var icon: String {
        switch tone {
        case .neutral: "circle"
        case .info: "arrow.right.circle"
        case .good: "checkmark.circle.fill"
        case .warning: "exclamationmark.triangle.fill"
        case .critical: "xmark.octagon.fill"
        }
    }
}

struct KPI: View {
    let title: String
    let value: String
    var detail: String = ""
    var icon: String = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Label(title, systemImage: icon).font(.subheadline).foregroundStyle(.secondary)
            Text(value).font(.title2.weight(.semibold)).monospacedDigit()
            if !detail.isEmpty { Text(detail).font(.caption).foregroundStyle(.secondary) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 10))
    }
}

/// Error / notice strip shown at the top of every screen.
struct Banner: View {
    @Environment(AppState.self) private var state

    var body: some View {
        if let error = state.error {
            HStack(alignment: .top) {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.red)
                Text(error).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                Button("Cerrar") { state.error = nil }.buttonStyle(.borderless)
            }
            .padding(10)
            .background(.red.opacity(0.1))
        } else if let notice = state.notice {
            HStack {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                Text(notice).frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(10)
            .background(.green.opacity(0.1))
        }
    }
}

struct Field: View {
    let label: String
    let value: String
    var body: some View {
        LabeledContent(label) { Text(value.isEmpty ? "—" : value).textSelection(.enabled) }
    }
}

struct EmptyDetail: View {
    let text: String
    var body: some View {
        ContentUnavailableView(text, systemImage: "sidebar.right").frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct PDFKitView: NSViewRepresentable {
    let data: Data
    func makeNSView(context: Context) -> PDFView {
        let v = PDFView()
        v.autoScales = true
        v.document = PDFDocument(data: data)
        return v
    }
    func updateNSView(_ v: PDFView, context: Context) {
        if v.document?.dataRepresentation() != data { v.document = PDFDocument(data: data) }
    }
}

/// Sheet showing a PDF from the server with Print and Save.
struct PDFSheet: View {
    let title: String
    let fileName: String
    let data: Data
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text(title).font(.headline)
                Spacer()
                Button("Imprimir…") { Files.print(data) }.keyboardShortcut("p")
                Button("Guardar…") { Files.save(data, name: fileName, type: .pdf) }
                Button("Cerrar") { dismiss() }.keyboardShortcut(.cancelAction)
            }
            .padding(10)
            PDFKitView(data: data)
        }
        .frame(minWidth: 700, minHeight: 800)
    }
}

enum Files {
    @MainActor
    static func save(_ data: Data, name: String, type: UTType) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = name
        panel.allowedContentTypes = [type]
        panel.canCreateDirectories = true
        if panel.runModal() == .OK, let url = panel.url {
            try? data.write(to: url, options: .atomic)
        }
    }

    @MainActor
    static func open(types: [UTType]) -> Data? {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = types
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return nil }
        return try? Data(contentsOf: url)
    }

    @MainActor
    static func print(_ pdf: Data) {
        guard let doc = PDFDocument(data: pdf),
              let op = doc.printOperation(for: NSPrintInfo.shared, scalingMode: .pageScaleToFit, autoRotate: true) else { return }
        op.showsPrintPanel = true
        op.run()
    }
}

extension UTType {
    static let p12 = UTType(filenameExtension: "p12") ?? .data
}

/// Money text field bound to a string the API accepts ("1234.50").
struct MoneyField: View {
    let title: String
    @Binding var text: String
    var body: some View {
        TextField(title, text: $text)
            .monospacedDigit()
            .onChange(of: text) { _, new in
                let cleaned = new.filter { $0.isNumber || $0 == "." }
                if cleaned != new { text = cleaned }
            }
    }
}
