import AppKit
import CryptoKit
import Darwin
import Synchronization

/// The launcher has its own Wine installation. A publisher update can exit
/// the original process and start the game under the same loader, with a new PID.
struct WineClient {
    private static let loaderDirectory = "lib/wine/x86_64-unix"
    private static let gameBundle = loaderDirectory + "/PoE2Wine.app"
    private static let gameLoader = gameBundle + "/Contents/MacOS/wine"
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

    // The signed launcher names one complete engine. A previous release can
    // keep its prefix, but the Windows and Unix halves must change together.
    static func verifyRuntime(in engine: URL, requiring extra: [String] = []) throws {
        guard let manifest = Bundle.main.url(forResource: "Runtime", withExtension: "json") else {
            throw CompanionError("Missing engine manifest. Rebuild the launcher.")
        }
        let entries = try JSONDecoder().decode([String: String].self, from: Data(contentsOf: manifest))
        var required = ["bin/wine", "bin/wineserver", gameLoader, gameBundle + "/Contents/Info.plist",
                        loaderDirectory + "/dnsapi.so", "lib/wine/x86_64-windows/dnsapi.dll"] + extra
        if FileManager.default.fileExists(atPath: engine.appendingPathComponent("lib/wine/i386-windows").path) {
            required.append("lib/wine/i386-windows/dnsapi.dll")
        }
        guard required.allSatisfy({ entries[$0] != nil }) else {
            throw CompanionError("Incomplete engine manifest.")
        }
        for (path, hash) in entries {
            let file = engine.appendingPathComponent(path)
            var info = stat()
            guard file.path.hasPrefix(engine.path + "/"), file.resolvingSymlinksInPath().path == file.path,
                  lstat(file.path, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
                  info.st_size > 0, info.st_size <= 256 << 20,
                  let data = try? Data(contentsOf: file, options: .mappedIfSafe),
                  SHA256.hash(data: data).map({ String(format: "%02x", $0) }).joined() == hash else {
                throw CompanionError("The engine changed at \(file.lastPathComponent). Check your local build.")
            }
        }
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
            // Launch Services clients and successors are not our children.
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
        let loaders = [engine.appendingPathComponent(loaderDirectory + "/wine").path,
                       engine.appendingPathComponent(gameLoader).path]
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
                  isClient(fields[1], includeInstaller: includeInstaller),
                  let loader = executable(pid), loaders.contains(loader) else { continue }
            return WineClient(pid: pid, loader: loader)
        }
        return nil
    }

    @MainActor
    static func openGame(engine: URL, executable: String, directory: URL,
                         environment: [String: String]) async throws -> WineClient {
        let app = engine.appendingPathComponent(gameBundle)
        let loader = engine.appendingPathComponent(gameLoader)
        guard isClient(executable[...], includeInstaller: false),
              let bundle = Bundle(url: app), bundle.bundleIdentifier == "org.poe2-wine-mac.game",
              bundle.executableURL?.path == loader.path, loader.resolvingSymlinksInPath().path == loader.path,
              FileManager.default.isExecutableFile(atPath: loader.path) else {
            throw CompanionError("Check the Game Space app in this Wine engine or launch with --windowed.")
        }
        guard try find(in: engine, includeInstaller: true) == nil else {
            throw CompanionError("Path of Exile is already open.")
        }
        let config = NSWorkspace.OpenConfiguration()
        config.arguments = [executable]
        config.createsNewApplicationInstance = true
        config.allowsRunningApplicationSubstitution = false
        config.promptsUserIfNeeded = false
        config.addsToRecentItems = false
        config.activates = true
        config.environment = environment
        config.environment["POE_WINE_GAME_DIR"] = directory.path
        config.environment["POE_WINE_GAME_SPACE"] = "1"

        // Launch Services can report completion long after Wine starts. Only
        // accept a named client under this engine, even after a patcher handoff.
        let failed = Mutex(false)
        NSWorkspace.shared.openApplication(at: app, configuration: config) { @Sendable running, error in
            if error != nil || running?.executableURL?.path != loader.path { failed.withLock { $0 = true } }
        }
        let deadline = ContinuousClock.now + .seconds(90)
        while ContinuousClock.now < deadline && !failed.withLock({ $0 }) {
            try await Task.sleep(for: .milliseconds(250))
            if let client = try await Task.detached(operation: { try find(in: engine) }).value { return client }
        }
        // An error can race a live client. Give it the normal handoff grace
        // period and never issue a second launch for an ambiguous result.
        if let client = try await successor(in: engine) { return client }
        throw CompanionError("Could not confirm the Game Space launch. Check Game.log and close any game windows before retrying.")
    }

    static func successor(in engine: URL) async throws -> WineClient? {
        for delay in [0, 250, 500, 1000, 1500] {
            if delay > 0 { try await Task.sleep(for: .milliseconds(delay)) }
            if let next = try find(in: engine) { return next }
        }
        return nil
    }
}
