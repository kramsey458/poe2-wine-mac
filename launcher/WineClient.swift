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
    private let started: UInt64

    init(_ process: Process) {
        processIdentifier = process.processIdentifier
        task = process
        loader = ""
        started = 0
    }

    private init(pid: pid_t, loader: String, started: UInt64) {
        processIdentifier = pid
        task = nil
        self.loader = loader
        self.started = started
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

    // A new Wine process can reuse both the PID and the same loader.
    private static func startTime(_ pid: pid_t) -> UInt64? {
        var info = proc_bsdinfo()
        let size = Int32(MemoryLayout.size(ofValue: info))
        guard pid > 0, proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size,
              info.pbi_uid == getuid(), info.pbi_status != SZOMB else { return nil }
        return info.pbi_start_tvsec * 1_000_000 + info.pbi_start_tvusec
    }

    var isRunning: Bool {
        task?.isRunning ?? (Self.executable(processIdentifier) == loader &&
                            Self.startTime(processIdentifier) == started)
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

    private enum Role { case game, bootstrap, patcher, installer, host }

    private static func role(_ path: Substring) -> Role? {
        let leaf = path.split(whereSeparator: { $0 == "/" || $0 == "\\" }).last ?? ""
        switch leaf.trimmingCharacters(in: .whitespaces.union(.init(charactersIn: "\""))).lowercased() {
        case "pathofexile.exe", "pathofexile_x64.exe", "pathofexile2.exe": return .game
        case "client.exe": return .bootstrap
        case "pathofexile.tmp", "pathofexile_x64.tmp", "pathofexile2.tmp": return .patcher
        case "pathofexile2installer.exe": return .installer
        default: return nil
        }
    }

    // Use the same time base as proc_bsdinfo.pbi_start_tvsec.
    static var launchBoundary: UInt64 {
        var now = timeval()
        gettimeofday(&now, nil)
        return UInt64(now.tv_sec) * 1_000_000 + UInt64(now.tv_usec)
    }

    private struct Match {
        var client: WineClient?
        var pending: WineClient?
        private var ambiguous = false

        mutating func add(_ candidate: WineClient, role: Role, notBefore: UInt64) {
            guard candidate.started >= notBefore else { return }
            guard role == .game, !ambiguous else { pending = candidate; return }
            // Never choose a helper target by process-list ordering.
            if client != nil {
                client = nil
                ambiguous = true
                pending = candidate
            } else {
                client = candidate
            }
        }
    }

    // Launch/cleanup guards include every role regardless of age.
    static func find(in engine: URL, includeInstaller: Bool = false, notBefore: UInt64 = 0) throws -> WineClient? {
        let match = try scan(in: engine, notBefore: includeInstaller ? 0 : notBefore)
        return match.client ?? (includeInstaller ? match.pending : nil)
    }

    static func findAsync(in engine: URL, includeInstaller: Bool = false, notBefore: UInt64 = 0) async throws -> WineClient? {
        try await Task.detached {
            try find(in: engine, includeInstaller: includeInstaller, notBefore: notBefore)
        }.value
    }

    // Only skip ps after two complete snapshots of our user's executable paths.
    // A launcher can exec into a different image without changing PID. Re-read
    // every path and let the full role scan decide on truncation or uncertainty.
    private static func noneRunning(_ loaders: [String]) -> Bool {
        var pids = [pid_t](repeating: 0, count: 4096)
        var path = [UInt8](repeating: 0, count: Int(MAXPATHLEN) * 4)
        let stride = MemoryLayout<pid_t>.stride, size = Int32(pids.count * stride)
        var previous = Set<pid_t>()
        var missing = [pid_t: UInt64]()
        for pass in 0..<2 {
            let used = proc_listpids(UInt32(PROC_UID_ONLY), getuid(), &pids, size)
            guard used > 0, used < size, Int(used) % stride == 0 else { return false }
            let listed = pids.prefix(Int(used) / stride)
            guard listed.contains(getpid()) else { return false }
            for pid in listed {
                guard pid > 0 else { return false }
                errno = 0
                let length = proc_pidpath(pid, &path, UInt32(path.count)), failure = errno
                // Updates can unlink an unrelated executable that is still running.
                // The full scanner also requires a path. Allow two identical misses
                // only for the same live process. A new miss needs the full scan.
                if length <= 0 {
                    guard failure == ENOENT, let born = startTime(pid) else { return false }
                    if pass == 0 { missing[pid] = born }
                    else if missing[pid] != born { return false }
                    continue
                }
                guard length < path.count else { return false }
                let file = String(decoding: path.prefix(Int(length)), as: UTF8.self)
                if loaders.contains(file) { return false }
            }
            if pass == 0 { previous = Set(listed) }
            else if !previous.isSuperset(of: listed) { return false }
        }
        return true
    }

    // Only enumerate executable names during startup or handoff. Never read
    // command arguments, account data or another process's environment.
    private static func scan(in engine: URL, notBefore: UInt64) throws -> Match {
        let wine = engine.appendingPathComponent(loaderDirectory + "/wine").path
        let host = engine.appendingPathComponent(gameLoader).path
        if noneRunning([host, wine]) { return Match() }
        let ps = Process(), pipe = Pipe()
        ps.executableURL = URL(fileURLWithPath: "/bin/ps")
        ps.arguments = ["-xww", "-o", "pid=,comm="]
        ps.standardOutput = pipe
        try ps.run()
        let names = pipe.fileHandleForReading.readDataToEndOfFile()
        ps.waitUntilExit()
        guard ps.terminationStatus == 0 else { throw CompanionError("Could not check for a running game.") }
        var match = Match()
        for line in String(decoding: names, as: UTF8.self).split(whereSeparator: \.isNewline) {
            let fields = line.split(maxSplits: 1, whereSeparator: \.isWhitespace)
            guard fields.count == 2, let pid = pid_t(fields[0]), pid > 0,
                  let loader = executable(pid), loader == host || loader == wine else { continue }
            // The dedicated app may still be named "wine". Its executable
            // is pinned by verifyRuntime. Never infer a game from plain Wine.
            guard let kind = role(fields[1]) ?? (loader == host ? .host : nil),
                  let started = startTime(pid) else { continue }
            let candidate = WineClient(pid: pid, loader: loader, started: started)
            match.add(candidate, role: kind, notBefore: notBefore)
        }
        return match
    }

    private typealias LaunchReply = (received: Bool, host: WineClient?)

    @MainActor
    static func openGame(engine: URL, executable: String, directory: URL,
                         environment: [String: String]) async throws -> WineClient {
        let app = engine.appendingPathComponent(gameBundle)
        let loader = engine.appendingPathComponent(gameLoader)
        guard let requested = role(executable[...]), requested == .game || requested == .bootstrap,
              let bundle = Bundle(url: app), bundle.bundleIdentifier == "org.poe2-wine-mac.game",
              bundle.executableURL?.path == loader.path, loader.resolvingSymlinksInPath().path == loader.path,
              FileManager.default.isExecutableFile(atPath: loader.path) else {
            throw CompanionError("Check the Game Space app in this Wine engine or launch with --windowed.")
        }
        guard try await findAsync(in: engine, includeInstaller: true) == nil else {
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

        // Even an error can arrive while the host is still initializing.
        // Completion alone never proves the identity or liveness of a client.
        let boundary = launchBoundary
        let reply = Mutex<LaunchReply>((false, nil))
        NSWorkspace.shared.openApplication(at: app, configuration: config) { @Sendable running, _ in
            var host: WineClient?
            if let running, running.executableURL?.path == loader.path,
               let started = startTime(running.processIdentifier), started >= boundary,
               Self.executable(running.processIdentifier) == loader.path {
                host = WineClient(pid: running.processIdentifier, loader: loader.path, started: started)
            }
            reply.withLock { $0 = (true, host) }
        }
        if let client = try await waitForClient(in: engine, notBefore: boundary, starting: true,
                                                reply: { reply.withLock { $0 } }) { return client }
        throw CompanionError("Could not confirm the Game Space launch. Check Game.log and close any game windows before retrying.")
    }

    static func successor(in engine: URL, notBefore: UInt64, starting: Bool = false) async throws -> WineClient? {
        try await waitForClient(in: engine, notBefore: notBefore, starting: starting, reply: { (true, nil) })
    }

    // A normal post-scene exit stays fast. Allow a longer gap for an
    // installer, patcher, or startup that has not reached its first scene.
    private static func quietInterval(starting: Bool, observed: Bool) -> Duration {
        starting || observed ? .seconds(10) : .milliseconds(3250)
    }

    private static func waitForClient(in engine: URL, notBefore: UInt64, starting: Bool,
                                      reply: @Sendable () -> LaunchReply) async throws -> WineClient? {
        let deadline = ContinuousClock.now + .seconds(90)
        var observed = false
        var grace: ContinuousClock.Instant?
        while true {
            let match = try await Task.detached { try scan(in: engine, notBefore: notBefore) }.value
            if let client = match.client {
                observed = true
                if client.isRunning { return client }
                grace = nil
            }
            let now = ContinuousClock.now
            if now >= deadline { return nil }
            let launch = reply()
            if match.pending != nil || launch.host?.isRunning == true {
                observed = true
                grace = nil
            } else if observed || launch.received {
                // Allow a replacement after an early exit, even if Launch
                // Services has yet to deliver its completion callback.
                if let grace {
                    if now >= grace { return nil }
                } else { grace = now + quietInterval(starting: starting, observed: observed) }
            }
            try await Task.sleep(for: .milliseconds(250))
        }
    }
}
