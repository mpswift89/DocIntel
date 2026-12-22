import Foundation

public enum Target: Hashable, Sendable {
    case solvedCase(String), guide(String, section: String), customer(String), request(String)
}

public struct Hit: Identifiable, Sendable, Hashable {
    public var target: Target
    public var title: String
    public var context: String
    public var snippet: String
    public var score: Int
    public var id: Target { target }
}

/// Search over everything, without caring about accents or capital letters. Every word must appear somewhere.
public struct SearchIndex: Sendable {
    struct Entry: Sendable {
        var target: Target
        var title: String
        var context: String
        var body: String
        var foldedTitle, foldedKeys, foldedBody: String

        init(_ target: Target, title: String, context: String, keys: [String], body: String) {
            self.target = target; self.title = title; self.context = context; self.body = body
            foldedTitle = SearchIndex.fold(title)
            foldedKeys = SearchIndex.fold(keys.joined(separator: " "))
            foldedBody = SearchIndex.fold(body)
        }
    }

    var entries: [Entry]

    public init(content: Content, book: Book) {
        let customers = Dictionary(book.customers.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        entries = content.cases.map { c in
            let code = c.steps.flatMap { ($0.edits ?? []).map { $0.find + "\n" + $0.replace } + [$0.content ?? "", $0.note] }
            return Entry(.solvedCase(c.id), title: c.title, context: "\(c.id) · \(content.platform(c.platform)?.name ?? "")",
                         keys: [c.id, c.area, c.level] + c.tags + c.files,
                         body: ([c.summary, c.request, c.ask, c.approach, c.reply, c.release, c.risks, c.further] + code).joined(separator: "\n"))
        }
        entries += content.guides.flatMap { g in
            g.sections.map { s in
                Entry(.guide(g.id, section: s.heading), title: s.heading.isEmpty ? g.title : s.heading,
                      context: "Guide · \(g.title)", keys: [g.title, g.audience, g.language], body: s.text)
            }
        }
        entries += book.customers.map {
            Entry(.customer($0.id), title: $0.name, context: "Customer · \($0.city)", keys: [$0.contact, $0.email, $0.phone, $0.sector],
                  body: $0.notes + "\n" + $0.plan)
        }
        entries += book.requests.map { r in
            Entry(.request(r.id), title: r.title, context: "Request · \(customers[r.customer]?.name ?? "") · \(r.stage.title)",
                  keys: [r.caseId ?? "", r.priority.rawValue],
                  body: ([r.body] + r.activity.filter(\.isNote).map(\.text)).joined(separator: "\n"))
        }
    }

    public static func fold(_ s: String) -> String {
        s.folding(options: [.diacriticInsensitive, .caseInsensitive, .widthInsensitive], locale: Locale(identifier: "en_US"))
    }

    public func search(_ query: String, limit: Int = 60) -> [Hit] {
        let words = Self.fold(query).split(whereSeparator: \.isWhitespace).map(String.init)
        guard !words.isEmpty else { return [] }
        let phrase = words.joined(separator: " ")
        var hits: [Hit] = []
        for e in entries {
            var score = 0
            for w in words {
                if e.foldedTitle.hasPrefix(w) || e.foldedTitle.contains(" " + w) { score += 12 }
                else if e.foldedTitle.contains(w) { score += 8 }
                else if e.foldedKeys.contains(w) { score += 6 }
                else if e.foldedBody.contains(w) { score += 1 }
                else { score = -1; break }
            }
            guard score > 0 else { continue }
            if words.count > 1, e.foldedTitle.contains(phrase) { score += 10 }
            if words.count > 1, e.foldedBody.contains(phrase) { score += 4 }
            if case .request = e.target { score -= 1 }  // the solved case first, then the request made from it
            hits.append(Hit(target: e.target, title: e.title, context: e.context, snippet: snippet(e.body, words), score: score))
        }
        return Array(hits.sorted { ($1.score, $0.title) < ($0.score, $1.title) }.prefix(limit))
    }

    private func snippet(_ body: String, _ words: [String]) -> String {
        let lines = body.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty && !$0.hasPrefix("```") }
        let line = (lines.first { l in let f = Self.fold(l); return words.contains { f.contains($0) } } ?? lines.first ?? "")
            .replacing(/\]\([^)]*\)/, with: "")  // links keep their text
            .replacing(/\*\*|`|^#+ |^[-*] |^> |\[(?=\w)|^\| | \|$/, with: "").replacing(" | ", with: " · ")
        return line.count > 180 ? String(line.prefix(180)) + "…" : line
    }
}
