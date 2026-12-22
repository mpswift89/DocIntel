import Foundation
import Observation
import os

let appLog = Logger(subsystem: "do.cargamesh.crm", category: "app")

/// Starts and stops the local CargaMesh stack (CRM server + MCP servers + orchestrator, via `scripts/dev.py
/// --no-web`) from the app, so a development Mac works with one click.
///
/// Only available when the build knows where the repository is (Info.plist `CRMLocalStackRoot`, set from
/// `CRM_LOCAL_STACK_ROOT` in project.yml). Distribution builds (`make macos-dist`) leave it empty: the app is then
/// sandboxed and only connects to a company server.
@Observable @MainActor
final class LocalStack {
    enum Phase: Equatable {
        case idle, installing, starting, running, failed(String)
    }

    let root: URL?
    private(set) var phase: Phase = .idle
    private var process: Process?

    /// True while the stack runs as this app's child (it is stopped when the app quits).
    var ownsProcess: Bool { process?.isRunning == true }
    var isAvailable: Bool { root != nil }
    var logURL: URL? { root?.appending(path: "data/runtime/mac-app-stack.log") }

    init() {
        let raw = (Bundle.main.object(forInfoDictionaryKey: "CRMLocalStackRoot") as? String ?? "")
            .trimmingCharacters(in: .whitespaces)
        let url = raw.isEmpty || raw.contains("$(") ? nil : URL(fileURLWithPath: raw).standardizedFileURL
        if let url, FileManager.default.fileExists(atPath: url.appending(path: "scripts/dev.py").path) {
            root = url
        } else {
            root = nil
        }
        appLog.notice("local stack root: \(self.root?.path ?? "none (raw: \(raw))", privacy: .public)")
    }

    /// Makes sure the stack answers on `crmURL`, starting it if needed. Returns true when the CRM is reachable.
    func ensureRunning(crmURL: URL) async -> Bool {
        let probe = CRMClientProbe(url: crmURL)
        appLog.notice("ensureRunning \(crmURL.absoluteString, privacy: .public)")
        if await probe.up() {
            phase = .running
            return true
        }
        guard let root else {
            phase = .failed("El servidor local no está corriendo. Inícielo con `make crm` en el proyecto.")
            return false
        }
        if process?.isRunning == true {  // already starting
            return await waitUntilUp(probe)
        }
        let python = root.appending(path: ".venv/bin/python")
        if !FileManager.default.isExecutableFile(atPath: python.path) {
            phase = .installing
            guard await installDependencies(root) else { return false }
        }
        phase = .starting
        do {
            try FileManager.default.createDirectory(at: root.appending(path: "data/runtime"), withIntermediateDirectories: true)
            FileManager.default.createFile(atPath: logURL!.path, contents: nil)
            let log = try FileHandle(forWritingTo: logURL!)
            let p = Process()
            p.executableURL = python
            p.arguments = [root.appending(path: "scripts/dev.py").path, "--no-web"]
            p.currentDirectoryURL = root
            var env = ProcessInfo.processInfo.environment
            env["PYTHONUNBUFFERED"] = "1"
            env["APP_ENV"] = "local"
            p.environment = env
            p.standardOutput = log
            p.standardError = log
            try p.run()
            process = p
            appLog.notice("started local stack pid \(p.processIdentifier)")
        } catch {
            phase = .failed("No se pudo iniciar el servidor local: \(error.localizedDescription)")
            return false
        }
        return await waitUntilUp(probe)
    }

    func stop() {
        guard let p = process, p.isRunning else { return }
        p.terminate()  // SIGTERM: dev.py stops every child it started
        let deadline = Date.now.addingTimeInterval(10)
        while p.isRunning, Date.now < deadline { usleep(100_000) }
        if p.isRunning { kill(p.processIdentifier, SIGKILL) }
        process = nil
        phase = .idle
    }

    private func waitUntilUp(_ probe: CRMClientProbe) async -> Bool {
        let deadline = Date.now.addingTimeInterval(150)
        while Date.now < deadline {
            if await probe.up() {
                phase = .running
                return true
            }
            if let p = process, !p.isRunning {
                appLog.error("local stack exited during start-up")
                phase = .failed("El servidor local se detuvo al iniciar.\n\(logTail())")
                return false
            }
            try? await Task.sleep(for: .milliseconds(700))
        }
        phase = .failed("El servidor local no respondió a tiempo.\n\(logTail())")
        return false
    }

    /// First run on a fresh checkout: `uv sync` (uv is looked up where installers put it; GUI apps have no PATH).
    private func installDependencies(_ root: URL) async -> Bool {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let candidates = ["\(home)/.local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv", "\(home)/.cargo/bin/uv"]
        guard let uv = candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            phase = .failed("Falta uv (https://docs.astral.sh/uv/). Instálelo y vuelva a intentarlo.")
            return false
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: uv)
        p.arguments = ["sync"]
        p.currentDirectoryURL = root
        let out = Pipe()
        p.standardOutput = out
        p.standardError = out
        do { try p.run() } catch {
            phase = .failed("No se pudo ejecutar uv: \(error.localizedDescription)")
            return false
        }
        while p.isRunning { try? await Task.sleep(for: .milliseconds(500)) }
        if p.terminationStatus != 0 {
            let text = String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
            phase = .failed("`uv sync` falló:\n\(text.suffix(800))")
            return false
        }
        return true
    }

    func logTail(lines: Int = 12) -> String {
        guard let url = logURL, let text = try? String(contentsOf: url, encoding: .utf8) else { return "" }
        return text.split(separator: "\n").suffix(lines).joined(separator: "\n")
    }
}

/// Tiny health check that doesn't need a session.
struct CRMClientProbe {
    let url: URL
    func up() async -> Bool {
        var req = URLRequest(url: url.appending(path: "/healthz"), timeoutInterval: 1.5)
        req.httpMethod = "GET"
        guard let (_, resp) = try? await URLSession.shared.data(for: req) else { return false }
        return (resp as? HTTPURLResponse)?.statusCode == 200
    }
}
