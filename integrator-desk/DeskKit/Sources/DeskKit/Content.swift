import Foundation

/// What `tools/desk.py build` writes: the platforms, the demo customers, the solved cases and the guides.
public struct Content: Codable, Sendable {
    public var builtOn: String
    public var platforms: [Platform]
    public var customers: [Customer]
    public var cases: [Case]
    public var guides: [Guide]

    public static func load(_ data: Data) throws -> Content {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return try d.decode(Content.self, from: data)
    }

    public func platform(_ id: String) -> Platform? { platforms.first { $0.id == id } }
    public func solvedCase(_ id: String) -> Case? { cases.first { $0.id == id } }
    public func guide(_ id: String) -> Guide? { guides.first { $0.id == id } }
}

public struct Platform: Codable, Sendable, Identifiable, Hashable {
    public var id, name, folder, icon, tagline, stack, askAi: String
}

public struct Customer: Codable, Sendable, Identifiable, Hashable {
    public var id: String
    public var name, sector, city, contact, role, email, phone, plan, notes: String
    public var demo: Bool?

    public init(id: String = "c-" + UUID().uuidString.lowercased(), name: String = "", sector: String = "", city: String = "",
                contact: String = "", role: String = "", email: String = "", phone: String = "", plan: String = "",
                notes: String = "", demo: Bool? = nil) {
        self.id = id; self.name = name; self.sector = sector; self.city = city; self.contact = contact; self.role = role
        self.email = email; self.phone = phone; self.plan = plan; self.notes = notes; self.demo = demo
    }
}

public struct Edit: Codable, Sendable, Hashable { public var find, replace: String }

public struct Step: Codable, Sendable, Hashable {
    public enum Kind: String, Codable, Sendable { case edit, create, test, run }
    public var kind: Kind
    public var target: String  // a path inside the project; for .run, a command
    public var note: String
    public var edits: [Edit]?
    public var content: String?
}

public struct Case: Codable, Sendable, Identifiable, Hashable {
    public var id, platform, customer, title, area, size, level, priority: String
    public var tags: [String]
    public var request, summary, ask, approach, check, reply, release, risks, further: String
    public var steps: [Step]
    public var checkCommands: [String]
    public var verifiedOn: String?
    public var diff: String

    public var files: [String] {
        var seen = Set<String>()
        return steps.filter { $0.kind != .run && seen.insert($0.target).inserted }.map(\.target)
    }
}

public struct Guide: Codable, Sendable, Identifiable, Hashable {
    public var id, title, platform, audience, language, body: String
    public var order: Int

    /// Heading and text of each `##` part, for search results that open in the right place.
    public var sections: [(heading: String, text: String)] {
        var out: [(String, String)] = [("", "")]
        var inCode = false
        for line in body.components(separatedBy: "\n") {
            if line.hasPrefix("```") { inCode.toggle() }
            if !inCode, line.hasPrefix("## ") {
                out.append((String(line.dropFirst(3)), ""))
            } else {
                out[out.count - 1].1 += line + "\n"
            }
        }
        return out.filter { !$0.0.isEmpty || !$0.1.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }
}
