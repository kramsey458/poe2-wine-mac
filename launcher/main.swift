import AppKit

@MainActor
final class Application: NSObject, NSApplicationDelegate {
    private let profile = Profile()
    private var controls: CompanionControls?
    private var session: Session?
    private let flags = Set(CommandLine.arguments.dropFirst())

    func applicationDidFinishLaunching(_ notification: Notification) {
        let modifiers = NSEvent.modifierFlags
        Task { await run(modifiers) }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if NSEvent.modifierFlags.contains(.option), let controls { controls.show() }
        else if let session, !flag, NSApp.modalWindow == nil {
            let box = NSAlert()
            box.messageText = "PoE 2 Wine"
            box.informativeText = session.activity
            box.addButton(withTitle: "OK")
            box.addButton(withTitle: "Open logs")
            NSApp.activate()
            if box.runModal() == .alertSecondButtonReturn { NSWorkspace.shared.open(profile.logs) }
        }
        return false
    }

    private func run(_ keys: NSEvent.ModifierFlags) async {
        var lock: Int32 = -1
        var status: Int32 = 0
        do {
            let launch = flags.isSubset(of: ["--trace", "--compatibility", "--companions", "--game-space", "--windowed", "--queue-2"])
            guard launch || flags == ["--check"] || flags == ["--prepare"] || flags == ["--install-game"] else {
                throw CompanionError("Expected --check, --prepare, --install-game or launch options.")
            }
            lock = try profile.lock()
            try profile.validate(preparing: flags == ["--prepare"])
            if flags == ["--check"] {
                if profile.client() != nil { print("PoE 2 Wine • Engine verified • Local profile ready • Client present") }
                else if FileManager.default.fileExists(atPath: profile.installer.path) {
                    print("PoE 2 Wine • Engine verified • Installer staged • Client pending")
                } else { throw CompanionError("Game installation missing.") }
            } else {
                guard try !profile.hasClient() else { throw CompanionError("Path of Exile is already open.") }
                let active = try Session(profile)
                session = active
                if flags == ["--prepare"] { try await active.prepare() }
                else {
                    let tools = CompanionControls(root: profile.base, title: "PoE 2 Wine",
                                                  required: "Path of Exile 2 · DirectX 12")
                    controls = tools
                    tools.installMenu()
                    let settings = flags.contains("--companions") || (flags.isEmpty && keys.contains(.option))
                    let play = settings ? await tools.beforeLaunch() : true
                    if play {
                        if settings, try profile.hasClient() {
                            throw CompanionError("The game opened during setup. Close it before starting a new session.")
                        }
                        let conservative = flags.contains("--compatibility") || keys.contains(.shift)
                        let gameSpace = (tools.gameSpace || flags.contains("--game-space")) &&
                                        !flags.contains("--windowed") && !conservative
                        let twoSlots = !conservative && (tools.lowLatency || flags.contains("--queue-2"))
                        try await active.play(tools.library, trace: flags.contains("--trace") || tools.recordTimings,
                                              conservative: conservative, installOnly: flags == ["--install-game"],
                                              gameSpace: gameSpace, twoSlots: twoSlots)
                    }
                }
            }
        } catch {
            status = 1
            session?.note(error.localizedDescription)
            if lock >= 0 { close(lock); lock = -1 }
            if flags.isEmpty {
                let box = NSAlert()
                box.messageText = "PoE 2 Wine"
                box.informativeText = error.localizedDescription
                box.addButton(withTitle: "OK")
                box.addButton(withTitle: "Open logs")
                NSApp.activate()
                if box.runModal() == .alertSecondButtonReturn { NSWorkspace.shared.open(profile.logs) }
            } else { FileHandle.standardError.write(Data((error.localizedDescription + "\n").utf8)) }
        }
        if lock >= 0 { close(lock) }
        exit(status)
    }
}

umask(0o077)
let app = NSApplication.shared
let delegate = Application()
app.setActivationPolicy(.accessory)
app.delegate = delegate
app.run()
