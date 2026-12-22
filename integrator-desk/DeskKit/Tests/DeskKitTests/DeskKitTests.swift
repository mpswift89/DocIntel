import Foundation
import Testing
@testable import DeskKit

/// The real content file: these tests also prove that every guide link and every reference works.
let content: Content = {
    let root = URL(filePath: #filePath).deletingLastPathComponent().appending(path: "../../..")
    return try! Content.load(Data(contentsOf: root.appending(path: "App/Resources/content.json")))
}()

func demoBook() -> Book { var b = Book(); b.addDemo(content); return b }

@Suite struct ContentTests {
    @Test func thirtyOrMoreCasesForThreePlatforms() {
        #expect(content.cases.count >= 30)
        #expect(Set(content.cases.map(\.platform)) == Set(content.platforms.map(\.id)))
        #expect(Set(content.cases.map(\.id)).count == content.cases.count)
    }

    @Test func everyCaseBelongsToAKnownCustomerAndHasATest() {
        for c in content.cases {
            #expect(content.customers.contains { $0.id == c.customer }, "\(c.id)")
            #expect(c.steps.contains { $0.kind == .test }, "\(c.id)")
            #expect(Priority(rawValue: c.priority) != nil, "\(c.id)")
        }
    }

    @Test func everyPlatformHasGuidesForUsersAndDevelopers() {
        for p in content.platforms {
            let guides = content.guides.filter { $0.platform == p.id }
            #expect(Set(guides.map(\.audience)).isSuperset(of: ["User", "Developer"]), "\(p.id)")
            #expect(guides.contains { $0.audience == "User" && $0.language == "Español" }, "\(p.id)")
        }
    }

    @Test func linksInsideTheGuidesWork() {
        for g in content.guides {
            for m in g.body.matches(of: /\]\((case|guide):([\w-]+)\)/) {
                let id = String(m.2)
                #expect(m.1 == "case" ? content.solvedCase(id) != nil : content.guide(id) != nil, "\(g.id): \(id)")
            }
        }
    }
}

@Suite struct SearchTests {
    let index = SearchIndex(content: content, book: demoBook())

    @Test func accentsAndCapitalsDoNotMatter() {
        #expect(!index.search("facturación").isEmpty)
        #expect(index.search("FACTURACION").map(\.id) == index.search("facturación").map(\.id))
        #expect(index.search("peña").contains { $0.target == .customer("banco-flamboyan") })
    }

    @Test func aCaseNumberComesFirst() {
        #expect(index.search("cm-02").first?.target == .solvedCase("CM-02"))
    }

    @Test func filesAndCodeAreFound() {
        #expect(index.search("pricing.py").contains { if case .solvedCase = $0.target { true } else { false } })
        #expect(index.search("hmac").contains { $0.target == .solvedCase("DI-09") })
    }

    @Test func resultsDoNotShowMarkdownMarks() {
        let hits = ["facturacion", "practice", "fuel", "ncf"].flatMap { index.search($0) }.filter { if case .guide = $0.target { true } else { false } }
        #expect(hits.count > 5)
        for h in hits { #expect(!h.snippet.contains("**") && !h.snippet.hasPrefix("|") && !h.snippet.contains("](")) }
    }

    @Test func everyWordMustAppear() {
        #expect(index.search("combustible zzzz").isEmpty)
        #expect(index.search("   ").isEmpty)
    }

    @Test func notesOfTheUserAreFound() {
        var book = demoBook()
        book.requests[0].note("Llamar a don Ángel el martes")
        #expect(SearchIndex(content: content, book: book).search("angel martes").first?.target == .request(book.requests[0].id))
    }
}

@Suite struct BookTests {
    @Test func demoDataComesAndGoesWithoutTouchingRealWork() {
        var b = demoBook()
        #expect(b.requests.count == content.cases.count)
        b.addDemo(content)
        #expect(b.requests.count == content.cases.count)  // twice adds nothing
        let mine = Request(title: "Real", customer: "mango-box", platform: "cargamesh")
        b.requests.append(mine)
        b.removeDemo()
        #expect(b.requests.map(\.id) == [mine.id])
        #expect(b.customers.map(\.id) == ["mango-box"])  // still used by a real request
    }

    @Test func movesAreRecorded() {
        var r = Request(title: "x")
        r.move(to: .new)
        #expect(r.activity.isEmpty)
        r.move(to: .testing)
        r.note("  \n")
        #expect(r.stage == .testing && r.activity.map(\.text) == ["New → Testing"])
    }

    @Test func lateStartsTheDayAfter() {
        let cal = Calendar(identifier: .gregorian)
        let due = cal.date(from: DateComponents(year: 2026, month: 12, day: 22, hour: 9))!
        var r = Request(title: "x", due: due)
        #expect(!r.isLate(on: cal.date(from: DateComponents(year: 2026, month: 12, day: 22, hour: 23))!, calendar: cal))
        #expect(r.isLate(on: cal.date(from: DateComponents(year: 2026, month: 12, day: 23, hour: 0))!, calendar: cal))
        r.move(to: .delivered)
        #expect(!r.isLate(on: .distantFuture, calendar: cal))
    }

    @Test func savedAndReadBack() throws {
        let file = BookFile(url: FileManager.default.temporaryDirectory.appending(path: "desk-\(UUID())/book.json"))
        guard case .first = try file.load() else { Issue.record("expected no file"); return }
        var b = demoBook()
        b.requests[0].note("ñandú")
        b.requests[0].due = Date(timeIntervalSince1970: 1_800_000_000)
        try file.save(b)
        guard case .found(let again) = try file.load() else { Issue.record("expected the book"); return }
        #expect(again.requests[0].activity.first?.text == "ñandú" && again.requests[0].due == b.requests[0].due)
        #expect(again.requests.count == b.requests.count)
    }

    @Test(arguments: ["{ not json", #"{"version": 99, "customers": [], "requests": []}"#])
    func aFileThatCannotBeReadIsKept(text: String) throws {
        let url = FileManager.default.temporaryDirectory.appending(path: "desk-\(UUID())/book.json")
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: url)
        guard case .damaged(let aside, _) = try BookFile(url: url).load() else { Issue.record("expected damaged"); return }
        #expect(try String(contentsOf: aside, encoding: .utf8) == text)
        #expect(!FileManager.default.fileExists(atPath: url.path))
    }
}

@Suite struct MarkdownTests {
    @Test func blocks() {
        let blocks = Markdown.parse("""
        ## Title
        one
        two

        - a
          more
        - b
        1. first

        | A | B |
        |---|---|
        | `x|y` | 2 |
        | only |

        > quoted

        ```sh
        # not a heading
        ```
        """)
        #expect(blocks == [
            .heading(2, "Title"), .paragraph("one two"),
            .list([.init(marker: "•", level: 0, text: "a more"), .init(marker: "•", level: 0, text: "b"),
                   .init(marker: "1.", level: 0, text: "first")]),
            .table(header: ["A", "B"], rows: [["`x|y`", "2"], ["only", ""]]),
            .quote("quoted"), .code(language: "sh", text: "# not a heading"),
        ])
    }

    @Test func nothingInTheContentIsLost() {
        for g in content.guides {
            let words = Markdown.parse(g.body).count
            #expect(words > 5, "\(g.id)")
            #expect(!Markdown.parse(g.body).contains { if case .paragraph(let t) = $0 { t.hasPrefix("|") || t.hasPrefix("#") } else { false } }, "\(g.id)")
        }
    }
}

@Suite struct CodeStateTests {
    let project = FileManager.default.temporaryDirectory.appending(path: "desk-\(UUID())")

    func write(_ text: String) throws {
        try FileManager.default.createDirectory(at: project, withIntermediateDirectories: true)
        try Data(text.utf8).write(to: project.appending(path: "a.py"))
    }

    let edit = Step(kind: .edit, target: "a.py", note: "", edits: [Edit(find: "x = 1", replace: "x = 1\ny = 2")], content: nil)
    let new = Step(kind: .create, target: "b.py", note: "", edits: nil, content: "z")

    @Test func followsTheRealFile() throws {
        #expect(CodeState.of(edit, in: project) == .missingProject)
        try write("x = 1\n")
        #expect(CodeState.of(edit, in: project) == .ready)
        try write("x = 1\ny = 2\n")
        #expect(CodeState.of(edit, in: project) == .applied)
        try write("x = 7\n")
        #expect(CodeState.of(edit, in: project) == .changed)
        try write("x = 1\nx = 1\n")
        #expect(CodeState.of(edit, in: project) == .changed)  // twice: the place is not certain
        #expect(CodeState.of(new, in: project) == .ready)
        #expect(CodeState.of(Step(kind: .run, target: "ls", note: ""), in: project) == nil)
    }
}
