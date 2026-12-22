import Foundation

public enum Stage: String, Codable, Sendable, CaseIterable, Identifiable {
    case new, scoping, building, testing, delivered
    public var id: String { rawValue }
    public var title: String { rawValue.capitalized }
}

public enum Priority: String, Codable, Sendable, CaseIterable, Identifiable, Comparable {
    case high = "High", medium = "Medium", low = "Low"
    public var id: String { rawValue }
    var rank: Int { self == .high ? 0 : self == .medium ? 1 : 2 }
    public static func < (a: Priority, b: Priority) -> Bool { a.rank < b.rank }
}

public struct ChecklistItem: Codable, Sendable, Identifiable, Hashable {
    public var id = UUID()
    public var text: String
    public var done = false
    public init(_ text: String) { self.text = text }

    /// The routine of the playbook. Each request starts with its own copy, which can be edited.
    public static var routine: [ChecklistItem] {
        ["Asked the open questions", "Agreed in writing: what changes, what does not, when, how much",
         "Wrote a test that fails", "Made the change, the test passes", "The complete test suite passes",
         "Tried it by hand with the customer's example", "Made a backup and know how to go back",
         "Released and checked one real operation", "Told the customer"].map(ChecklistItem.init)
    }
}

public struct Activity: Codable, Sendable, Identifiable, Hashable {
    public var id = UUID()
    public var on: Date
    public var text: String
    public var isNote: Bool
}

public struct Request: Codable, Sendable, Identifiable, Hashable {
    public var id: String
    public var title: String
    public var body: String
    public var customer: String
    public var platform: String
    public var caseId: String?
    public var stage: Stage
    public var priority: Priority
    public var received: Date
    public var due: Date?
    public var checklist: [ChecklistItem]
    public var activity: [Activity]
    public var demo: Bool

    public init(id: String = "r-" + UUID().uuidString.lowercased(), title: String = "", body: String = "", customer: String = "",
                platform: String = "", caseId: String? = nil, stage: Stage = .new, priority: Priority = .medium,
                received: Date = .now, due: Date? = nil, demo: Bool = false) {
        self.id = id; self.title = title; self.body = body; self.customer = customer; self.platform = platform
        self.caseId = caseId; self.stage = stage; self.priority = priority; self.received = received; self.due = due
        self.demo = demo; checklist = ChecklistItem.routine; activity = []
    }

    public var progress: Double {
        checklist.isEmpty ? 0 : Double(checklist.filter(\.done).count) / Double(checklist.count)
    }

    /// Late from the day after the due date, not during it.
    public func isLate(on day: Date = .now, calendar: Calendar = .current) -> Bool {
        guard let due, stage != .delivered else { return false }
        return calendar.startOfDay(for: due) < calendar.startOfDay(for: day)
    }

    public mutating func move(to next: Stage, on date: Date = .now) {
        guard next != stage else { return }
        activity.append(Activity(on: date, text: "\(stage.title) → \(next.title)", isNote: false))
        stage = next
    }

    public mutating func note(_ text: String, on date: Date = .now) {
        let clean = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if !clean.isEmpty { activity.append(Activity(on: date, text: clean, isNote: true)) }
    }
}

/// Everything the user writes. One JSON file, so a backup is a copy of one file.
public struct Book: Codable, Sendable, Equatable {
    public static let currentVersion = 1
    public var version = Book.currentVersion
    public var customers: [Customer] = []
    public var requests: [Request] = []

    public init() {}

    /// The demo customers, with one request for each solved case.
    public mutating func addDemo(_ content: Content, on date: Date = .now) {
        let haveCustomers = Set(customers.map(\.id)), haveRequests = Set(requests.map(\.id))
        customers += content.customers.filter { !haveCustomers.contains($0.id) }.map { var c = $0; c.demo = true; return c }
        requests += content.cases.filter { !haveRequests.contains("demo-" + $0.id) }.map {
            Request(id: "demo-" + $0.id, title: $0.title, body: $0.request, customer: $0.customer, platform: $0.platform,
                    caseId: $0.id, priority: Priority(rawValue: $0.priority) ?? .medium, received: date, demo: true)
        }
    }

    /// Removes the demo requests, and the demo customers that no real request uses.
    public mutating func removeDemo() {
        requests.removeAll(where: \.demo)
        let used = Set(requests.map(\.customer))
        customers.removeAll { $0.demo == true && !used.contains($0.id) }
    }

    public mutating func deleteCustomer(_ id: String) {
        customers.removeAll { $0.id == id }
        requests.removeAll { $0.customer == id }
    }

    public func encoded() throws -> Data {
        let e = JSONEncoder()
        e.outputFormatting = [.prettyPrinted, .sortedKeys]
        e.dateEncodingStrategy = .iso8601
        return try e.encode(self)
    }

    public static func decoded(_ data: Data) throws -> Book {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .iso8601
        let book = try d.decode(Book.self, from: data)
        guard book.version <= currentVersion else { throw BookError.newer(book.version) }
        return book
    }
}

public enum BookError: LocalizedError {
    case newer(Int)
    public var errorDescription: String? {
        switch self {
        case .newer(let v): "This file was written by a newer version of the app (format \(v))."
        }
    }
}

/// Where the book lives. A file that cannot be read is moved aside, never overwritten.
public struct BookFile: Sendable {
    public let url: URL
    public init(url: URL) { self.url = url }

    public enum Loaded { case found(Book), first, damaged(movedTo: URL, reason: String) }

    public func load() throws -> Loaded {
        guard FileManager.default.fileExists(atPath: url.path) else { return .first }
        do {
            return .found(try Book.decoded(Data(contentsOf: url)))
        } catch {
            let stamp = ISO8601DateFormatter().string(from: .now).replacingOccurrences(of: ":", with: "-")
            let aside = url.deletingPathExtension().appendingPathExtension("damaged-\(stamp).json")
            try FileManager.default.moveItem(at: url, to: aside)
            return .damaged(movedTo: aside, reason: error.localizedDescription)
        }
    }

    public func save(_ book: Book) throws {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try book.encoded().write(to: url, options: .atomic)
    }
}
