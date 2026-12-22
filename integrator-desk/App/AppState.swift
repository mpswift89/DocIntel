import AppKit
import DeskKit
import SwiftUI

enum Nav: Hashable {
    case dashboard, requests, customers, cases, guides
}

@Observable final class AppState {
    let content: Content
    private(set) var book = Book()
    private let file: BookFile
    private var index: SearchIndex

    var nav: Nav = .dashboard
    var query = ""
    var openRequest: String?
    var openCustomer: String?
    var openCase: String?
    var openGuide: String?
    var guideSection = ""
    var casePlatform = ""  // filter of the case list; empty = all
    var newRequest: Request?
    var newCustomer: Customer?
    var message: String?
    var runner = Runner()

    /// Folder with the cases and tools/desk.py. The projects are next to it.
    var deskRoot: URL {
        didSet { UserDefaults.standard.set(deskRoot.path, forKey: "deskRoot") }
    }
    var projects: URL { deskRoot.deletingLastPathComponent() }

    init() {
        let builtIn = Bundle.main.object(forInfoDictionaryKey: "DeskRoot") as? String ?? ""
        let saved = UserDefaults.standard.string(forKey: "deskRoot")
        let root = URL(filePath: saved ?? builtIn, directoryHint: .isDirectory)
        deskRoot = root
        var problem: String?
        // The file in the project is newer than the one inside the app after `make content`.
        let live = root.appending(path: "App/Resources/content.json")
        if let data = try? Data(contentsOf: live), let c = try? Content.load(data) {
            content = c
        } else {
            let url = Bundle.main.url(forResource: "content", withExtension: "json")!
            content = try! Content.load(Data(contentsOf: url))  // part of the build, and tested
        }
        // `-book <file>` opens another book: used to try the app without touching the user's.
        let other = UserDefaults.standard.string(forKey: "book")
        let file = BookFile(url: other.map { URL(filePath: $0) }
            ?? URL.applicationSupportDirectory.appending(path: "Integrator Desk/book.json"))
        self.file = file
        var loaded = Book()
        var isNew = false
        do {
            switch try file.load() {
            case .found(let b): loaded = b
            case .first: isNew = true
            case .damaged(let aside, let reason):
                isNew = true
                problem = "Your data file could not be read (\(reason)). It was kept as \(aside.lastPathComponent), and the app started with a new one."
            }
        } catch { problem = "Your data file could not be opened: \(error.localizedDescription)" }
        if isNew { loaded.addDemo(content) }
        index = SearchIndex(content: content, book: loaded)
        book = loaded
        message = problem
        if isNew, problem == nil { save() }
        // `-open case:CM-02` opens one page at the start.
        if let link = UserDefaults.standard.string(forKey: "open").flatMap(URL.init(string:)) { _ = open(link: link) }
    }

    // MARK: data

    func change(_ edit: (inout Book) -> Void) {
        edit(&book)
        save()
        index = SearchIndex(content: content, book: book)
    }

    private func save() {
        do { try file.save(book) } catch { message = "Your changes could not be saved: \(error.localizedDescription)" }
    }

    func update(_ id: String, _ edit: (inout Request) -> Void) {
        change { b in
            guard let i = b.requests.firstIndex(where: { $0.id == id }) else { return }
            edit(&b.requests[i])
        }
    }

    func save(_ request: Request) {
        change { b in
            if let i = b.requests.firstIndex(where: { $0.id == request.id }) { b.requests[i] = request } else { b.requests.append(request) }
        }
    }

    func save(_ customer: Customer) {
        change { b in
            if let i = b.customers.firstIndex(where: { $0.id == customer.id }) { b.customers[i] = customer } else { b.customers.append(customer) }
        }
    }

    func request(_ id: String?) -> Request? { book.requests.first { $0.id == id } }
    func customer(_ id: String?) -> Customer? { book.customers.first { $0.id == id } }
    var hasDemo: Bool { book.requests.contains(where: \.demo) || book.customers.contains { $0.demo == true } }

    // MARK: navigation

    var hits: [Hit] { index.search(query) }

    func open(_ target: Target) {
        query = ""
        switch target {
        case .solvedCase(let id): nav = .cases; openCase = id
        case .guide(let id, let section): nav = .guides; guideSection = section; openGuide = id
        case .customer(let id): nav = .customers; openCustomer = id
        case .request(let id): nav = .requests; openRequest = id
        }
    }

    /// Links inside the guides: `case:CM-02` and `guide:playbook`.
    func open(link: URL) -> OpenURLAction.Result {
        let id = link.absoluteString.split(separator: ":", maxSplits: 1).last.map(String.init) ?? ""
        switch link.scheme {
        case "case": open(.solvedCase(id)); return .handled
        case "guide": open(.guide(id, section: "")); return .handled
        case "request": open(.request(id)); return .handled
        case "customer": open(.customer(id)); return .handled
        case "search": query = id.removingPercentEncoding ?? id; return .handled
        default: return .systemAction
        }
    }

    // MARK: files

    /// In the DocIntel repository, DocIntel is the root and the other projects are folders inside it.
    func folder(_ platform: String) -> URL {
        let name = content.platform(platform)?.folder ?? platform
        let beside = projects.appending(path: name)
        let inside = FileManager.default.fileExists(atPath: projects.appending(path: "src/\(name)").path)
        return !FileManager.default.fileExists(atPath: beside.path) && inside ? projects : beside
    }
    func practiceFolder(_ caseId: String) -> URL { projects.appending(path: "practice/\(caseId)") }

    func exportBook() {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = "integrator-desk-\(Date.now.formatted(.iso8601.year().month().day())).json"
        panel.allowedContentTypes = [.json]
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do { try book.encoded().write(to: url, options: .atomic) } catch { message = error.localizedDescription }
    }

    func importBook() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.json]
        panel.message = "The file replaces all your customers and requests. A copy of the current data is saved first."
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do {
            let new = try Book.decoded(Data(contentsOf: url))
            let stamp = Int(Date.now.timeIntervalSince1970)
            let copy = file.url.deletingLastPathComponent().appending(path: "before-import-\(stamp).json")
            try book.encoded().write(to: copy, options: .atomic)
            change { $0 = new }
        } catch { message = "The file could not be imported: \(error.localizedDescription)" }
    }

    func chooseDeskRoot() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.message = "Choose the integrator-desk folder. The three projects must be next to it."
        guard panel.runModal() == .OK, let url = panel.url else { return }
        guard FileManager.default.fileExists(atPath: url.appending(path: "tools/desk.py").path) else {
            message = "That folder does not have tools/desk.py."
            return
        }
        deskRoot = url
    }
}

func copyText(_ text: String) {
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString(text, forType: .string)
}
