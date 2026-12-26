import AppKit
import Darwin

@MainActor
final class Session {
    let profile: Profile
    private let log: FileHandle
    private let origin = ProcessInfo.processInfo.systemUptime
    private let companions = CompanionSession()

    init(_ profile: Profile) throws {
        self.profile = profile
        log = try Self.output(profile.logs.appendingPathComponent("Session.log"))
    }

    private static func output(_ url: URL) throws -> FileHandle {
        let fd = open(url.path, O_WRONLY | O_CREAT | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC, 0o600)
        var state = stat()
        guard fd >= 0, fstat(fd, &state) == 0, state.st_mode & S_IFMT == S_IFREG,
              state.st_uid == getuid(), state.st_nlink == 1, ftruncate(fd, 0) == 0 else {
            if fd >= 0 { close(fd) }
            throw CompanionError("Could not open \(url.lastPathComponent) in the local Logs folder.")
        }
        return FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    }

    func note(_ line: String) {
        let time = ProcessInfo.processInfo.systemUptime - origin
        try? log.write(contentsOf: Data((String(format: "[%.2fs] ", time) + line + "\n").utf8))
    }

    private func run(_ args: [String], log name: String, in directory: URL? = nil,
                     env: [String: String] = [:], server: Bool = false) throws -> Process {
        let task = Process()
        task.executableURL = profile.engine.appendingPathComponent(server ? "bin/wineserver" : "bin/wine")
        task.arguments = args
        task.environment = profile.environment.merging(env) { _, value in value }
        task.currentDirectoryURL = directory ?? profile.home
        task.standardInput = FileHandle.nullDevice
        let output = try Self.output(profile.logs.appendingPathComponent(name + ".log"))
        defer { try? output.close() }
        task.standardOutput = output
        task.standardError = output
        try task.run()
        return task
    }

    private func untilExit(_ task: Process) async -> Int32 {
        await Task.detached {
            task.waitUntilExit()
            return task.terminationStatus
        }.value
    }

    private(set) var activity = "Starting Wine…"

    private func prefixIdle(within seconds: TimeInterval, log: String) async throws -> Bool {
        let waiter = try run(["-w"], log: log, server: true)
        defer { if waiter.isRunning { waiter.terminate() } } // Only our local -w command.
        let deadline = ProcessInfo.processInfo.systemUptime + seconds
        while waiter.isRunning && ProcessInfo.processInfo.systemUptime < deadline {
            try await Task.sleep(for: .milliseconds(250))
        }
        guard !waiter.isRunning else { return false }
        guard waiter.terminationStatus == 0 else { throw CompanionError("Wine has not finished closing.") }
        return true
    }

    private func waitForPrefix() async throws {
        activity = "Waiting for Wine to close. Finish any prompts in the game or your tools."
        // The game can spend 30 seconds exiting after its window closes.
        // Include the server's own idle timeout before reporting a live tool.
        guard try await prefixIdle(within: 45, log: "Wait") else {
            throw CompanionError("Wine is still running. Close any remaining installer, game or tool windows before reopening the app.")
        }
        note("Wine session closed.")
    }

    func prepare() async throws {
        if FileManager.default.fileExists(atPath: profile.ready.path) { return }
        note("Preparing a local Wine profile.")
        let first = try run(["wineboot.exe", "-i"], log: "FirstBoot")
        guard await untilExit(first) == 0 else { throw CompanionError("Wine initialization failed. See FirstBoot.log.") }
        let retina = try run(["reg.exe", "add", #"HKCU\Software\Wine\Mac Driver"#, "/v",
                              "RetinaMode", "/t", "REG_SZ", "/d", "y", "/f"], log: "Display")
        guard await untilExit(retina) == 0 else { throw CompanionError("Retina setup failed. See Display.log.") }
        try await waitForPrefix()
        try profile.validate(preparing: true)
        try Data("1\n".utf8).write(to: profile.ready, options: .withoutOverwriting)
        note("Profile ready.")
    }

    // The installer can launch the game itself. Pass through the same graphics
    // environment and take over its client instead of starting a second copy.
    private func install(env: [String: String], notBefore: UInt64) async throws -> WineClient? {
        guard FileManager.default.fileExists(atPath: profile.installer.path) else {
            throw CompanionError("This profile has no standalone installer. Check the installed game folder.")
        }
        activity = "Installing Path of Exile 2. Choose the default folder in the Windows installer."
        note(activity)
        let child = try run([profile.windows(profile.installer)], log: "Install",
                            in: profile.installer.deletingLastPathComponent(), env: env)
        while child.isRunning {
            if profile.client() != nil, let game = try await WineClient.findAsync(in: profile.engine, notBefore: notBefore), game.isRunning {
                note("Following the client opened by the installer.")
                return game
            }
            try await Task.sleep(for: .seconds(1))
        }
        let status = await untilExit(child)
        let waiter = try run(["-w"], log: "InstallerWait", server: true)
        defer { if waiter.isRunning { waiter.terminate() } }
        // Some installer builds delegate interactive steps to Windows Installer.
        // Detect a client even if installation is still finishing in the background.
        while waiter.isRunning {
            if profile.client() != nil, let game = try await WineClient.findAsync(in: profile.engine, notBefore: notBefore), game.isRunning {
                note("Following the client opened by the installer.")
                return game
            }
            try await Task.sleep(for: .seconds(1))
        }
        guard waiter.terminationStatus == 0 else { throw CompanionError("Could not confirm the installer finished.") }
        // An MSI handoff can span a short gap between Wine processes.
        if let game = try await WineClient.successor(in: profile.engine, notBefore: notBefore, starting: true),
           profile.client() != nil {
            note("Following the client opened by the installer.")
            return game
        }
        guard profile.client() != nil else {
            throw CompanionError("Installer closed with status \(status). Use the default game folder. If it offers only Repair or Remove after a custom install, choose Remove to reinstall in this profile.")
        }
        guard try await WineClient.findAsync(in: profile.engine, includeInstaller: true) == nil else {
            throw CompanionError("Wine is still updating the game. Let it finish before reopening the app.")
        }
        note("Found the installed client.")
        return nil
    }

    func play(_ library: ScriptLibrary, options: LaunchOptions, installOnly: Bool) async throws {
        let conservative = options.conservative, trace = options.trace, twoSlots = options.twoSlots
        let originalRoot = profile.client()?.deletingLastPathComponent()
        let newInstall = originalRoot == nil
        let metal4 = options.useMetal4(supported: true)
        let fast = conservative ? "0" : "1"
        let env = [
            "POE_WINE_SURFACE": fast, "POE_WINE_WAITS": fast, "POE_WINE_FILE_RESERVE": fast,
            "POE_WINE_TRACE": trace ? "1" : "0", "POE_WINE_TWO": twoSlots && !conservative ? "1" : "0",
            "D3DM_MTL4": metal4 ? "1" : "0", "D3DM_ENABLE_METALFX": fast,
        ]
        companions.prepare(library, note: note)
        if companions.hasPendingTools, (try? await prefixIdle(within: 2, log: "CheckTools")) != true {
            guard try await WineClient.findAsync(in: profile.engine, includeInstaller: true) == nil else { throw CompanionError("Path of Exile is already open.") }
            companions.skipPendingTools()
            note("Wine may still have tools open from a previous session. Skipping optional companions.")
        }
        // A repair installer may launch the game and write its first scene before returning.
        let baseline = originalRoot.map { GameSignal(at: $0.appendingPathComponent("logs/LatestClient.txt")) }
        let boundary = WineClient.launchBoundary
        var inherited: WineClient?
        if newInstall || installOnly {
            inherited = try await install(env: env, notBefore: boundary)
            if installOnly && inherited == nil { return }
        }
        guard let exe = profile.client() else {
            throw CompanionError("The game is outside its default folder. Run the installer again to use the default installation.")
        }
        let root = exe.deletingLastPathComponent()
        var signal = (root == originalRoot ? baseline : nil) ??
            GameSignal(at: root.appendingPathComponent("logs/LatestClient.txt"), newInstallation: newInstall && inherited != nil)
        activity = "Path of Exile 2 is starting or installing a game update."
        note("Starting the standalone client. Requesting Metal \(metal4 ? 4 : 3) for DX12. Trace \(trace).")
        if twoSlots && !conservative { note("Requesting two Metal drawables.") }
        let useGameSpace = options.gameSpace && !newInstall && !installOnly && exe.lastPathComponent.lowercased() != "client.exe"
        var game: WineClient
        if let inherited {
            game = inherited
        } else if useGameSpace {
            note("Requesting Game Space through Launch Services.")
            let executable = try profile.windows(exe)
            try Self.output(profile.logs.appendingPathComponent("Game.log")).close()
            game = try await WineClient.openGame(engine: profile.engine, executable: executable, directory: root,
                                                 environment: profile.environment.merging(env) { _, value in value })
        } else {
            game = try WineClient(run([profile.windows(exe)], log: "Game", in: root, env: env))
            if exe.lastPathComponent.lowercased() == "client.exe" {
                // A first download can outlast the bounded handoff timeout.
                while game.isRunning {
                    if let named = try await WineClient.findAsync(in: profile.engine, notBefore: boundary), named.isRunning {
                        game = named
                        break
                    }
                    try await Task.sleep(for: .seconds(1))
                }
            }
        }
        defer {
            let log = inherited == nil ? "Game.log" : "Install.log"
            if trace, let result = PresentationSummary.read(profile.logs.appendingPathComponent(log)) {
                note(result.logLine)
            }
        }
        var logged = false, sawScene = false
        while true {
            while game.isRunning {
                signal.poll()
                if signal.ready { sawScene = true }
                if signal.dx12 && !logged {
                    note("DirectX 12 swap chain ready.")
                    note(signal.cacheSummary)
                    logged = true
                }
                if signal.ready && (!companions.hasPendingTools || signal.enteredArea) { break }
                try await Task.sleep(for: .milliseconds(signal.ready ? 900 : 250))
            }
            if signal.ready && game.isRunning {
                activity = "Path of Exile 2 is running."
                note(signal.enteredArea ? "Game area ready." : "Client scene detected.")
                companions.start(library, game: game, note: note) { cmd in
                    try run(cmd.arguments, log: "Tool-\(cmd.id)", in: cmd.directory,
                            env: useGameSpace ? ["POE_WINE_AUXILIARY": "1"] : [:])
                }
            }
            await game.wait()
            if let status = game.exitStatus { note("Client exited with status \(status).") }
            else { note("Client closed.") }
            guard let next = try await WineClient.successor(in: profile.engine, notBefore: boundary, starting: !sawScene) else {
                signal.poll()
                break
            }
            if signal.ready { signal.clearScene() }
            note("Following the client after a game update.")
            game = next
        }

        // Ask only this profile to close normally. A script can veto exit.
        if companions.launchedTools, try await WineClient.findAsync(in: profile.engine, includeInstaller: true) == nil {
            let end = try run(["wineboot.exe", "-e", "-s"], log: "CloseTools")
            let deadline = ProcessInfo.processInfo.systemUptime + 12
            while end.isRunning && ProcessInfo.processInfo.systemUptime < deadline {
                try await Task.sleep(for: .milliseconds(250))
            }
        }
        try await waitForPrefix()
        if !sawScene && !signal.ready {
            if let status = game.exitStatus, status != 0 {
                throw CompanionError("The client stopped before the first scene. Check Game.log and try Shift-launch for compatibility settings.")
            }
            note("The client closed before its first scene. A patch may require reopening the game.")
        }
    }
}
