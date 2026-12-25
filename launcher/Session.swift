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

    private func waitForPrefix() async throws {
        // Wait for MSI children, a restarted patcher or a session successor.
        // This never kills a process or touches another Wine server.
        let server = try run(["-w"], log: "Wait", server: true)
        guard await untilExit(server) == 0 else { throw CompanionError("Wine has not finished closing.") }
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

    func install() async throws {
        guard profile.client() == nil,
              FileManager.default.fileExists(atPath: profile.installer.path) else {
            throw CompanionError("Select an official installer during setup for a new profile.")
        }
        note("Starting the standalone installer. Use its default destination.")
        let child = try run([profile.windows(profile.installer)], log: "Install",
                            in: profile.installer.deletingLastPathComponent())
        let status = await untilExit(child)
        try await waitForPrefix()
        guard profile.client() != nil else {
            throw CompanionError("Installer closed with status \(status). Reopen PoE 2 Wine to retry using the default installation folder.")
        }
        note("Found the installed client.")
    }

    func play(_ library: ScriptLibrary, trace: Bool, conservative: Bool) async throws {
        guard let exe = profile.client() else {
            try await install()
            return
        }
        companions.prepare(library, note: note)
        let root = exe.deletingLastPathComponent()
        var signal = GameSignal(at: root.appendingPathComponent("logs/LatestClient.txt"))
        let metal4 = !conservative && ProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 27
        let fast = conservative ? "0" : "1"
        note("Starting the standalone client. Metal 4 requested \(metal4). Trace \(trace).")
        let game = try run([profile.windows(exe)], log: "Game", in: root, env: [
            "POE_WINE_SURFACE": fast, "POE_WINE_WAITS": fast,
            "POE_WINE_TRACE": trace ? "1" : "0", "POE_WINE_TWO": "0",
            "D3DM_MTL4": metal4 ? "1" : "0", "D3DM_ENABLE_METALFX": fast,
        ])
        var logged = false
        while game.isRunning {
            signal.poll()
            if signal.dx12 && !logged {
                note("DirectX 12 swap chain ready.")
                logged = true
            }
            if signal.ready && (!companions.hasPendingTools || signal.enteredArea) { break }
            try await Task.sleep(for: .milliseconds(signal.ready ? 900 : 250))
        }
        if signal.ready && game.isRunning {
            note(signal.enteredArea ? "Game area ready." : "Client scene detected.")
            companions.start(library, game: game, note: note) { cmd in
                try run(cmd.arguments, log: "Tool-\(cmd.id)", in: cmd.directory)
            }
        }
        let status = await untilExit(game)
        note("Client exited with status \(status).")
        // Never send a shutdown message during install, patcher handoff or a
        // session without our tools. User scripts can veto normal Windows exit.
        if signal.ready && companions.activeCount > 0 && (try? Profile.hasClient()) == false {
            let end = try run(["wineboot.exe", "-e"], log: "CloseTools")
            _ = await untilExit(end)
        }
        try await waitForPrefix()
        if status != 0 && !signal.ready {
            throw CompanionError("The client stopped before the first scene. Check Game.log and try Shift-launch for compatibility settings.")
        }
    }
}
