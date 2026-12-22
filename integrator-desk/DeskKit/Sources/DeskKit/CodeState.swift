import Foundation

/// How a step of a case compares with the real project. Only reads.
public enum CodeState: String, Sendable {
    case ready, applied, changed, missingProject

    public var label: String {
        switch self {
        case .ready: "Ready"
        case .applied: "Already applied"
        case .changed: "Changed"
        case .missingProject: "Project not found"
        }
    }

    public var explanation: String {
        switch self {
        case .ready: "Your project has the original text. The change can be made."
        case .applied: "Your project already has this change."
        case .changed: "Someone edited this place. Read it before you follow the case."
        case .missingProject: "The project folder is not where the settings say."
        }
    }

    public static func of(_ step: Step, in project: URL) -> CodeState? {
        guard step.kind != .run else { return nil }
        guard FileManager.default.fileExists(atPath: project.path) else { return .missingProject }
        let text = try? String(contentsOf: project.appending(path: step.target), encoding: .utf8)
        guard step.kind == .edit else {
            guard let text else { return .ready }
            return text == step.content ? .applied : .changed
        }
        guard let text else { return .changed }
        let states = (step.edits ?? []).map { state(of: $0, in: text) }
        if states.allSatisfy({ $0 == .applied }) { return .applied }
        return states.allSatisfy { $0 == .ready } ? .ready : .changed
    }

    static func state(of edit: Edit, in text: String) -> CodeState {
        if !edit.replace.isEmpty, text.contains(edit.replace), !edit.find.contains(edit.replace) { return .applied }
        return text.components(separatedBy: edit.find).count == 2 ? .ready : .changed
    }
}

/// The text to give an AI coding assistant to work on a request in the real project.
public enum AssistantPrompt {
    public static func text(title: String, request: String, platform: Platform, project: String, solved: Case?) -> String {
        var out = """
        Project: \(project)
        \(platform.askAi)

        A customer asks:
        \"\(request.trimmingCharacters(in: .whitespacesAndNewlines))\"

        Task: \(title).
        """
        if let c = solved {
            out += "\n\nA proven solution for a similar request is in integrator-desk/content/cases/\(c.id).md. Use it as a guide, "
                + "and compare it with the current code before you change anything."
        }
        return out + """


        Before writing code, list the questions I should ask the customer. Then write a test that fails, make the smallest \
        change that makes it pass, run the project's complete test suite, and tell me what you did not verify. \
        Do not commit.
        """
    }
}
