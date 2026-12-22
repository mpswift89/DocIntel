import Foundation
import SwiftUI

/// Runs tools/desk.py and shows its output while it works. One command at a time.
@Observable final class Runner {
    enum State: Equatable { case idle, running, finished(ok: Bool) }

    private(set) var state: State = .idle
    private(set) var title = ""
    private(set) var output = ""
    private(set) var caseId = ""
    private var process: Process?

    var isRunning: Bool { state == .running }

    func start(_ command: String, _ caseId: String, desk: URL, title: String) {
        guard !isRunning else { return }
        self.title = title
        self.caseId = caseId
        output = ""
        let p = Process(), pipe = Pipe()
        // A login shell gives the PATH of the Terminal (uv, brew). The arguments are passed, never pasted into the text.
        p.executableURL = URL(filePath: "/bin/zsh")
        p.arguments = ["-lc", "exec python3 \"$0\" \"$@\"", "tools/desk.py", command, caseId]
        p.currentDirectoryURL = desk
        p.environment = ProcessInfo.processInfo.environment.merging(["PYTHONUNBUFFERED": "1", "DESK_APP": "1"]) { $1 }
        p.standardOutput = pipe
        p.standardError = pipe
        p.standardInput = FileHandle.nullDevice
        do { try p.run() } catch {
            output = "Could not start: \(error.localizedDescription)"
            state = .finished(ok: false)
            return
        }
        state = .running
        process = p
        let handle = pipe.fileHandleForReading
        Task {
            for await text in Self.chunks(handle) { append(text) }
            await Task.detached { p.waitUntilExit() }.value
            state = .finished(ok: p.terminationStatus == 0)
            process = nil
        }
    }

    func clear() { if !isRunning { state = .idle } }
    func stop() { process?.terminate() }  // desk.py ends the programs it started

    private func append(_ text: String) {
        output += text
        if output.count > 200_000 { output = "…\n" + output.suffix(150_000) }
    }

    nonisolated private static func chunks(_ handle: FileHandle) -> AsyncStream<String> {
        AsyncStream { c in
            Thread.detachNewThread {
                while true {
                    let data = handle.availableData
                    if data.isEmpty { break }
                    c.yield(String(decoding: data, as: UTF8.self))
                }
                c.finish()
            }
        }
    }
}
