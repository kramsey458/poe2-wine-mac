import Darwin
import Foundation

/// The launcher has its own Wine installation. A publisher update can exit
/// the original process and start the game under the same loader, with a new PID.
struct WineClient {
    let processIdentifier: pid_t
    private let task: Process?
    private let loader: String

    init(_ process: Process) {
        processIdentifier = process.processIdentifier
        task = process
        loader = ""
    }

    private init(pid: pid_t, loader: String) {
        processIdentifier = pid
        task = nil
        self.loader = loader
    }

    private static func executable(_ pid: pid_t) -> String? {
        var path = [UInt8](repeating: 0, count: Int(MAXPATHLEN) * 4)
        guard proc_pidpath(pid, &path, UInt32(path.count)) > 0 else { return nil }
        return String(decoding: path.prefix { $0 != 0 }, as: UTF8.self)
    }

    var isRunning: Bool {
        task?.isRunning ?? (Self.executable(processIdentifier) == loader)
    }

    var exitStatus: Int32? {
        guard let task, !task.isRunning else { return nil }
        return task.terminationStatus
    }

    func wait() async {
        if let task {
            await Task.detached { task.waitUntilExit() }.value
        } else {
            // The successor is not our child. Check its loader directly.
            while isRunning { try? await Task.sleep(for: .seconds(1)) }
        }
    }

    static func isClient(_ path: Substring, includeInstaller: Bool) -> Bool {
        let leaf = path.split(whereSeparator: { $0 == "/" || $0 == "\\" }).last ?? ""
        switch leaf.trimmingCharacters(in: .whitespaces.union(.init(charactersIn: "\""))).lowercased() {
        case "pathofexile.exe", "pathofexile_x64.exe", "pathofexile2.exe",
             "pathofexile.tmp", "pathofexile_x64.tmp", "client.exe": return true
        case "pathofexile2installer.exe": return includeInstaller
        default: return false
        }
    }

    // Only enumerate executable names during startup or handoff. Never read
    // command arguments, account data or another process's environment.
    static func find(in engine: URL, includeInstaller: Bool = false) throws -> WineClient? {
        let loader = engine.appendingPathComponent("lib/wine/x86_64-unix/wine").path
        let ps = Process(), pipe = Pipe()
        ps.executableURL = URL(fileURLWithPath: "/bin/ps")
        ps.arguments = ["-xww", "-o", "pid=,comm="]
        ps.standardOutput = pipe
        try ps.run()
        let names = pipe.fileHandleForReading.readDataToEndOfFile()
        ps.waitUntilExit()
        guard ps.terminationStatus == 0 else { throw CompanionError("Could not check for a running game.") }
        for line in String(decoding: names, as: UTF8.self).split(whereSeparator: \.isNewline) {
            let fields = line.split(maxSplits: 1, whereSeparator: \.isWhitespace)
            guard fields.count == 2, let pid = pid_t(fields[0]),
                  isClient(fields[1], includeInstaller: includeInstaller), executable(pid) == loader else { continue }
            return WineClient(pid: pid, loader: loader)
        }
        return nil
    }

    static func successor(in engine: URL) async throws -> WineClient? {
        for delay in [0, 250, 500, 1000, 1500] {
            if delay > 0 { try await Task.sleep(for: .milliseconds(delay)) }
            if let next = try find(in: engine) { return next }
        }
        return nil
    }
}
