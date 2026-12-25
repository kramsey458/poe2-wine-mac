import AppKit

@MainActor
final class Application: NSObject, NSApplicationDelegate {
    private let profile = Profile()
    private var controls: CompanionControls?
    private let flags = Set(CommandLine.arguments.dropFirst())

    func applicationDidFinishLaunching(_ notification: Notification) {
        let modifiers = NSEvent.modifierFlags
        Task { await run(modifiers) }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if NSEvent.modifierFlags.contains(.option) { controls?.show() }
        return false
    }

    private func run(_ keys: NSEvent.ModifierFlags) async {
        var lock: Int32 = -1
        var status: Int32 = 0
        var session: Session?
        do {
            let launch = flags.isSubset(of: ["--trace", "--compatibility", "--companions"])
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
                guard try !Profile.hasClient() else { throw CompanionError("Path of Exile is already open.") }
                let active = try Session(profile)
                session = active
                if flags == ["--prepare"] { try await active.prepare() }
                else if flags == ["--install-game"] || profile.client() == nil { try await active.install() }
                else {
                    let tools = CompanionControls(root: profile.base, title: "PoE 2 Wine",
                                                  required: "Path of Exile 2 · DirectX 12")
                    controls = tools
                    let settings = flags.contains("--companions") || (flags.isEmpty && keys.contains(.option))
                    let play = settings ? await tools.beforeLaunch() : true
                    if play {
                        if settings, try Profile.hasClient() {
                            throw CompanionError("The game opened during setup. Close it before starting a new session.")
                        }
                        tools.installMenu()
                        try await active.play(tools.library, trace: flags.contains("--trace"),
                                              conservative: flags.contains("--compatibility") || keys.contains(.shift))
                    }
                }
            }
        } catch {
            status = 1
            session?.note(error.localizedDescription)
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
