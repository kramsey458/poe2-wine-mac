// Compile with launcher/Companions.swift. Takes the two official archives
// in one directory. All settings and runtimes go in a fresh test folder.
import Foundation

@main struct CompanionCheck {
    static func main() throws {
        umask(0o002)  // Preferences must remain private even with a shared default mask.
        guard CommandLine.arguments.count == 2 else { throw CompanionError("Specify the AutoHotkey downloads directory.") }
        let downloads = URL(fileURLWithPath: CommandLine.arguments[1])
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            .resolvingSymlinksInPath()
        let files = FileManager.default
        let library = ScriptLibrary(root: root, reservedScripts: ["My guide.ahk"])
        defer { try? files.removeItem(at: root) }
        try library.save([])
        let settings = root.appendingPathComponent("Companions.json")
        let mode = try files.attributesOfItem(atPath: settings.path)[.posixPermissions] as? NSNumber
        precondition(mode?.intValue == 0o600)
        try files.createDirectory(at: library.drive, withIntermediateDirectories: true)
        let decoder = JSONDecoder()
        for runtime in ScriptRuntime.allCases {
            let legacyKey = try JSONEncoder().encode(runtime.rawValue)
            let prior = try decoder.decode(ScriptRuntime.self, from: legacyKey)
            let track = try decoder.decode(String.self, from: JSONEncoder().encode(runtime))
            precondition(prior == runtime && track == runtime.label)
        }
        var problems: [String] = []
        let row1 = library.drive.appendingPathComponent("First tool.ahk")
        let row2 = library.drive.appendingPathComponent("猫.ahk")
        for file in [row1, row2] { try Data("ExitApp".utf8).write(to: file) }
        for runtime in ScriptRuntime.allCases {
            try runtime.install(in: library.drive, zip: downloads.appendingPathComponent(runtime.archive))
            precondition(runtime.verified(in: library.drive) != nil)
        }
        let guide = library.drive.appendingPathComponent("My GUIDE.ahk")
        try Data("ExitApp".utf8).write(to: guide)
        let standalone = ScriptLibrary(root: root)
        let entry = try standalone.choose(guide, runtime: .legacy)
        precondition(library.issue(entry)?.contains("built-in") == true)
        do {
            _ = try library.choose(guide, runtime: .legacy)
            preconditionFailure("A duplicate guide should be refused")
        } catch is CompanionError {}
        let one = try library.choose(row1, runtime: .legacy)
        var two = try library.choose(row2, runtime: .current)
        let duplicate = try library.choose(row1, runtime: .current)
        try library.save([one, two, duplicate])
        let approved = library.launches(approved: [two]) { problems.append($0) }
        precondition(approved.count == 1 && approved[0].id == two.id)
        let start = library.launches { problems.append($0) }
        precondition(start.count == 2 && problems.isEmpty)
        precondition(start[0].arguments.last == #"C:\First tool.ahk"# && start[1].arguments.last == #"C:\猫.ahk"#)
        two.enabled = false
        try library.save([one, two])
        precondition(library.launches { problems.append($0) }.count == 1)
        try Data("changed".utf8).write(to: row1)
        precondition(library.launches { problems.append($0) }.isEmpty && problems.count == 1)
        try Data("\u{feff}#Requires AutoHotkey v1.1.37+\r\nExitApp".utf8).write(to: row2)
        let review = try library.choose(row2, runtime: .current, replacing: two)
        precondition(review.runtime == .legacy && review.id == two.id && !review.enabled)
        try Data("ExitApp".utf8).write(to: row2)
        let next = try library.choose(row2, runtime: .current, replacing: review)
        precondition(next.runtime == .legacy && !next.enabled)
        try "#Requires AutoHotkey v2.0\nExitApp".data(using: .utf16)!.write(to: row2)
        let detected = try library.choose(row2, runtime: .legacy)
        precondition(detected.runtime == .current)
        try Data("{}".utf8).write(to: settings)
        precondition(library.launches { problems.append($0) }.isEmpty && problems.count == 2)
        try library.archiveUnreadableSettings()
        let reset = try library.load()
        let backups = try files.contentsOfDirectory(atPath: root.path).filter { $0.hasPrefix("Companions-") }
        precondition(reset.isEmpty && backups.count == 1)
        print("Pinned runtimes, version selection, private storage, reapproval, edits and preference recovery passed.")
    }
}
