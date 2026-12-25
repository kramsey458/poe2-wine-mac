import AppKit

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
app.activate()

@MainActor
func pick(_ title: String, _ prompt: String, _ text: String, files: Bool) -> URL {
    let picker = NSOpenPanel()
    picker.title = title
    picker.message = text
    picker.prompt = prompt
    picker.allowsMultipleSelection = false
    picker.canChooseDirectories = true
    picker.canChooseFiles = files
    picker.directoryURL = files ? FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first :
                                URL(fileURLWithPath: "/Volumes")
    guard picker.runModal() == .OK, let url = picker.url else { exit(2) }
    return url
}

let dialog = NSAlert()
dialog.messageText = "Set up PoE 2 Wine"
dialog.informativeText = """
Evaluate the standalone Windows client on this Mac. Setup builds Wine locally, downloads its dependencies and creates a separate game profile. It can take several minutes.

Open Apple’s evaluation environment disk image and review its License.rtf first. Continue only if you accept the terms and have permission to use both downloads for this evaluation.
"""
dialog.addButton(withTitle: "Choose files…")
dialog.addButton(withTitle: "Cancel")
guard dialog.runModal() == .alertFirstButtonReturn else { exit(2) }

let apple = pick("Apple evaluation environment", "Use environment",
                 "Select the mounted Apple 4.0 beta 4 volume containing License.rtf and the redist folder.",
                 files: false)
let game = pick("Standalone Windows client", "Use client",
                "Choose the official PathOfExile2Installer.exe or an installed game folder containing Content.ggpk. Use only files you trust. Account settings stay separate.",
                files: true)

let visible = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1280, height: 800)
let size = [(2560, 1440), (2304, 1296), (1920, 1080), (1600, 900)].first { pair in
    CGFloat(pair.0) / 2 + 12 <= visible.width && CGFloat(pair.1) / 2 + 48 <= visible.height
} ?? (1280, 720)
let selection = ["apple": apple.path, "game": game.path, "size": "\(size.0)x\(size.1)"]
FileHandle.standardOutput.write(try JSONEncoder().encode(selection))
