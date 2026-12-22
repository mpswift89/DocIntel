import Foundation

/// The part of Markdown that the guides and cases use.
public enum Block: Equatable, Sendable {
    case heading(Int, String)
    case paragraph(String)
    case list([ListItem])
    case table(header: [String], rows: [[String]])
    case code(language: String, text: String)
    case quote(String)

    public struct ListItem: Equatable, Sendable {
        public var marker: String  // "•" or "1."
        public var level: Int
        public var text: String
    }
}

public enum Markdown {
    public static func parse(_ source: String) -> [Block] {
        var blocks: [Block] = []
        var paragraph: [String] = []
        let lines = source.components(separatedBy: "\n")
        var i = 0

        func flush() {
            if !paragraph.isEmpty { blocks.append(.paragraph(paragraph.joined(separator: " "))) }
            paragraph = []
        }

        while i < lines.count {
            let line = lines[i], trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("```") {
                flush()
                var code: [String] = []
                i += 1
                while i < lines.count, !lines[i].trimmingCharacters(in: .whitespaces).hasPrefix("```") { code.append(lines[i]); i += 1 }
                blocks.append(.code(language: String(trimmed.dropFirst(3)), text: code.joined(separator: "\n")))
            } else if trimmed.isEmpty {
                flush()
            } else if let h = heading(trimmed) {
                flush()
                blocks.append(h)
            } else if trimmed.hasPrefix("|"), i + 1 < lines.count, isRule(lines[i + 1]) {
                flush()
                let header = cells(trimmed)
                var rows: [[String]] = []
                i += 2
                while i < lines.count, lines[i].trimmingCharacters(in: .whitespaces).hasPrefix("|") {
                    let row = cells(lines[i])
                    rows.append(Array((row + Array(repeating: "", count: header.count)).prefix(header.count)))
                    i += 1
                }
                blocks.append(.table(header: header, rows: rows))
                continue
            } else if trimmed.hasPrefix(">") {
                flush()
                var quote: [String] = []
                while i < lines.count, lines[i].trimmingCharacters(in: .whitespaces).hasPrefix(">") {
                    quote.append(lines[i].trimmingCharacters(in: .whitespaces).dropFirst().trimmingCharacters(in: .whitespaces))
                    i += 1
                }
                blocks.append(.quote(quote.joined(separator: " ")))
                continue
            } else if let first = item(line) {
                flush()
                var items = [first]
                i += 1
                while i < lines.count {
                    if let next = item(lines[i]) {
                        items.append(next)
                    } else if lines[i].hasPrefix("  "), !lines[i].trimmingCharacters(in: .whitespaces).isEmpty,
                              !lines[i].trimmingCharacters(in: .whitespaces).hasPrefix("```") {
                        items[items.count - 1].text += " " + lines[i].trimmingCharacters(in: .whitespaces)
                    } else { break }
                    i += 1
                }
                blocks.append(.list(items))
                continue
            } else {
                paragraph.append(trimmed)
            }
            i += 1
        }
        flush()
        return blocks
    }

    private static func heading(_ s: String) -> Block? {
        let level = s.prefix { $0 == "#" }.count
        guard (1...4).contains(level), s.dropFirst(level).hasPrefix(" ") else { return nil }
        return .heading(level, s.dropFirst(level).trimmingCharacters(in: .whitespaces))
    }

    private static func isRule(_ line: String) -> Bool {
        let s = line.trimmingCharacters(in: .whitespaces)
        return s.hasPrefix("|") && s.contains("-") && s.allSatisfy { "|-: ".contains($0) }
    }

    /// Splits a table row. A `|` inside `code` belongs to the cell.
    static func cells(_ line: String) -> [String] {
        var out: [String] = [], cell = "", inCode = false
        for ch in line.trimmingCharacters(in: .whitespaces).dropFirst() {
            if ch == "`" { inCode.toggle() }
            if ch == "|", !inCode { out.append(cell.trimmingCharacters(in: .whitespaces)); cell = "" } else { cell.append(ch) }
        }
        if !cell.trimmingCharacters(in: .whitespaces).isEmpty { out.append(cell.trimmingCharacters(in: .whitespaces)) }
        return out
    }

    private static func item(_ line: String) -> Block.ListItem? {
        let indent = line.prefix { $0 == " " }.count
        let s = line.dropFirst(indent)
        if s.hasPrefix("- ") || s.hasPrefix("* ") { return .init(marker: "•", level: indent / 2, text: String(s.dropFirst(2))) }
        let digits = s.prefix(while: \.isNumber)
        guard !digits.isEmpty, digits.count < 4, s.dropFirst(digits.count).hasPrefix(". ") else { return nil }
        return .init(marker: digits + ".", level: indent / 2, text: String(s.dropFirst(digits.count + 2)))
    }
}
