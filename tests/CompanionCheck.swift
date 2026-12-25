// Compile with launcher/Companions.swift. Takes the two official archives
// in one directory. All settings and runtimes go in a fresh test folder.
import Foundation

@main struct CompanionCheck {
    static func main() throws {
        umask(0o077)
        guard CommandLine.arguments.count == 2 else { throw CompanionError("Specify the AutoHotkey downloads directory.") }
        let downloads = URL(fileURLWithPath: CommandLine.arguments[1])
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            .resolvingSymlinksInPath()
        let files = FileManager.default
        let library = ScriptLibrary(root: root, builtInGuide: true)
        try files.createDirectory(at: library.drive, withIntermediateDirectories: true)
        defer { try? files.removeItem(at: root) }
        var problems: [String] = []
        let row1 = library.drive.appendingPathComponent("First tool.ahk")
        let row2 = library.drive.appendingPathComponent("猫.ahk")
        for file in [row1, row2] { try Data("ExitApp".utf8).write(to: file) }
        for runtime in ScriptRuntime.allCases {
            try runtime.install(in: library.drive, zip: downloads.appendingPathComponent(runtime.archive))
            precondition(runtime.verified(in: library.drive) != nil)
        }
        do {
            _ = try library.choose(library.drive.appendingPathComponent("Exile UI.ahk"), runtime: .legacy)
            preconditionFailure("A duplicate guide should be refused")
        } catch is CompanionError {}
        let one = try library.choose(row1, runtime: .legacy)
        var two = try library.choose(row2, runtime: .current)
        let duplicate = try library.choose(row1, runtime: .current)
        try library.save([one, two, duplicate])
        let start = library.launches { problems.append($0) }
        precondition(start.count == 2 && problems.isEmpty)
        precondition(start[0].arguments.last == #"C:\First tool.ahk"# && start[1].arguments.last == #"C:\猫.ahk"#)
        two.enabled = false
        try library.save([one, two])
        precondition(library.launches { problems.append($0) }.count == 1)
        try Data("changed".utf8).write(to: row1)
        precondition(library.launches { problems.append($0) }.isEmpty && problems.count == 1)
        try Data("{}".utf8).write(to: root.appendingPathComponent("Companions.json"))
        precondition(library.launches { problems.append($0) }.isEmpty && problems.count == 2)
        print("Both pinned runtimes verified. Script selection, Unicode paths, deduplication, edits and damaged preferences passed.")
    }
}
