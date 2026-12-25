import CryptoKit
import Darwin
import Foundation

struct CompanionError: LocalizedError {
    let errorDescription: String?
    init(_ text: String) { errorDescription = text }
}

private func fingerprint(_ file: URL, maximum: Int = 16 << 20) throws -> String {
    let fd = open(file.path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK)
    guard fd >= 0 else { throw CompanionError("Can't open \(file.lastPathComponent).") }
    let stream = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    defer { try? stream.close() }
    var info = stat()
    guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
          info.st_size > 0, info.st_size <= maximum,
          let data = try stream.read(upToCount: maximum + 1), data.count == info.st_size else {
        throw CompanionError("Choose a regular file smaller than \(maximum >> 20) MB.")
    }
    return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
}

enum ScriptRuntime: String, CaseIterable, Codable, Identifiable, Sendable {
    case legacy = "1.1.37.02"
    case current = "2.0.35"

    var id: Self { self }
    var label: String { self == .legacy ? "v1.1" : "v2" }
    var program: String { self == .legacy ? "AutoHotkeyU64.exe" : "AutoHotkey64.exe" }
    var archive: String { "AutoHotkey_\(rawValue).zip" }
    var download: URL {
        URL(string: "https://github.com/AutoHotkey/AutoHotkey/releases/download/v\(rawValue)/\(archive)")!
    }
    private var archiveHash: String {
        switch self {
        case .legacy: "6f3663f7cdd25063c8c8728f5d9b07813ced8780522fd1f124ba539e2854215f"
        case .current: "d7f5b40cfadcdab20cf3f1534d0a27bc7cc1a269731e4c4dad8525ca018f1e45"
        }
    }
    private var programHash: String {
        switch self {
        case .legacy: "effdea83c6b7a1dc2ce9e9d40e91dfd59bed9fcbd580903423648b7ca97d9696"
        case .current: "e4177faaf1e41bf75e1bb6ad16ad89707e8c540d980ea5b2e1c4f0121958bc06"
        }
    }
    private func folder(in drive: URL) -> URL {
        drive.appendingPathComponent("Program Files/PoE Wine Tools/AutoHotkey-\(rawValue)")
    }
    func verified(in drive: URL) -> URL? {
        let tool = folder(in: drive).appendingPathComponent(program)
        guard tool.resolvingSymlinksInPath().path == tool.path,
              (try? fingerprint(tool)) == programHash else { return nil }
        return tool
    }

    // Called only on explicit request. The complete release zip and the selected
    // x64 executable are independently pinned. Never run an installer script.
    func install(in drive: URL, zip: URL) throws {
        if verified(in: drive) != nil { return }
        let dest = folder(in: drive), parent = dest.deletingLastPathComponent()
        let files = FileManager.default
        guard drive.resolvingSymlinksInPath().path == drive.path,
              parent.resolvingSymlinksInPath().path == parent.path,
              !files.fileExists(atPath: dest.path) else {
            throw CompanionError("The AutoHotkey folder already exists or is linked. Nothing was replaced.")
        }
        try files.createDirectory(at: parent, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        guard parent.resolvingSymlinksInPath().path == parent.path else {
            throw CompanionError("Use a local Wine tools directory.")
        }
        let temporary = parent.appendingPathComponent(".install-" + UUID().uuidString)
        try files.createDirectory(at: temporary, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? files.removeItem(at: temporary) }
        let copy = temporary.appendingPathComponent(archive)
        try files.copyItem(at: zip, to: copy)
        guard try fingerprint(copy) == archiveHash else { throw CompanionError("Unexpected AutoHotkey archive. Check the version and source.") }
        for part in [program, "license.txt"] {
            let unpack = Process()
            unpack.executableURL = URL(fileURLWithPath: "/usr/bin/unzip")
            unpack.arguments = ["-qq", copy.path, part]
            unpack.environment = ["PATH": "/usr/bin:/bin"]
            unpack.currentDirectoryURL = temporary
            unpack.standardInput = FileHandle.nullDevice
            try unpack.run()
            unpack.waitUntilExit()
            guard unpack.terminationStatus == 0 else { throw CompanionError("Cannot extract \(part).") }
        }
        guard try fingerprint(temporary.appendingPathComponent(program)) == programHash else {
            throw CompanionError("Unexpected AutoHotkey executable.")
        }
        try files.removeItem(at: copy)
        try files.moveItem(at: temporary, to: dest)
    }

    func fetch(in drive: URL) async throws {
        let (zip, response) = try await URLSession.shared.download(from: download)
        defer { try? FileManager.default.removeItem(at: zip) }
        guard response.url?.scheme == "https", (response as? HTTPURLResponse)?.statusCode == 200 else {
            throw CompanionError("AutoHotkey could not be downloaded. Try again later.")
        }
        try install(in: drive, zip: zip)
    }
}

struct ScriptChoice: Identifiable, Codable, Equatable, Sendable {
    let id: UUID
    let path: String
    let sha256: String
    let runtime: ScriptRuntime
    var enabled: Bool
    var file: URL { URL(fileURLWithPath: path) }
    var name: String { file.lastPathComponent }
}

struct ScriptLibrary: Sendable {
    let root: URL
    let builtInGuide: Bool
    var drive: URL { root.appendingPathComponent("Prefix/drive_c") }
    private var storage: URL { root.appendingPathComponent("Companions.json") }
    private var limit: Int { 24 }

    func load() throws -> [ScriptChoice] {
        var state = stat()
        if lstat(storage.path, &state) != 0 {
            if errno == ENOENT { return [] }
            throw CompanionError("Can't read companion settings.")
        }
        guard state.st_mode & S_IFMT == S_IFREG, state.st_mode & 0o022 == 0,
              state.st_uid == getuid(), state.st_size <= 256 * 1024,
              let rows = try? JSONDecoder().decode([ScriptChoice].self, from: Data(contentsOf: storage)),
              rows.count <= limit, Set(rows.map(\.id)).count == rows.count else {
            throw CompanionError("Check Companions.json. No optional scripts were started.")
        }
        return rows
    }

    func save(_ rows: [ScriptChoice]) throws {
        guard rows.count <= limit, Set(rows.map(\.id)).count == rows.count else {
            throw CompanionError("Use at most \(limit) different scripts.")
        }
        try JSONEncoder().encode(rows).write(to: storage, options: .atomic)
    }

    func choose(_ file: URL, runtime: ScriptRuntime) throws -> ScriptChoice {
        let file = file.standardizedFileURL.resolvingSymlinksInPath()
        guard file.isFileURL, file.pathExtension.lowercased() == "ahk",
              !file.path.contains(where: { ":\\?*\"<>|".contains($0) || $0.isNewline || $0.isASCII && $0.asciiValue! < 32 }) else {
            throw CompanionError("Choose a local .ahk script with a Windows-compatible name.")
        }
        if builtInGuide && file.lastPathComponent.caseInsensitiveCompare("Exile UI.ahk") == .orderedSame {
            throw CompanionError("The built-in guide already starts with the game.")
        }
        return ScriptChoice(id: UUID(), path: file.path, sha256: try fingerprint(file), runtime: runtime, enabled: true)
    }

    func issue(_ row: ScriptChoice) -> String? {
        guard let current = try? choose(row.file, runtime: row.runtime) else { return "File unavailable" }
        guard current.path == row.path && current.sha256 == row.sha256 else { return "Changed · review again" }
        if row.runtime.verified(in: drive) == nil { return "Runtime missing" }
        return nil
    }

    private func windowsPath(_ file: URL) throws -> String {
        let base = drive.path + "/"
        let path: String
        if file.path.hasPrefix(base) {
            path = "C:\\" + file.path.dropFirst(base.count)
        } else {
            let z = root.appendingPathComponent("Prefix/dosdevices/z:")
            guard z.resolvingSymlinksInPath().path == "/" else {
                throw CompanionError("The Wine profile cannot open this Mac folder.")
            }
            path = "Z:" + file.path
        }
        return path.replacingOccurrences(of: "/", with: "\\")
    }

    struct Launch {
        let id: UUID
        let arguments: [String]
        let directory: URL
    }

    // Only selected entry scripts are checked. Their includes and other files
    // are trusted as part of the tool. A Wine prefix is not a security sandbox.
    func launches(_ report: (String) -> Void) -> [Launch] {
        var launches: [Launch] = []
        var seen = Set<String>()
        do {
            let choices = try load()
            for row in choices where row.enabled {
                do {
                    var state = stat()
                    let current = try choose(row.file, runtime: row.runtime)
                    guard current.path == row.path, current.sha256 == row.sha256,
                          stat(row.path, &state) == 0 else {
                        throw CompanionError("Script changed. Add it again after review.")
                    }
                    guard let exe = row.runtime.verified(in: drive) else {
                        throw CompanionError("Missing AutoHotkey \(row.runtime.label).")
                    }
                    guard seen.insert("\(state.st_dev)/\(state.st_ino)").inserted else { continue }
                    let args = [try windowsPath(exe), "/ErrorStdOut", try windowsPath(row.file)]
                    launches.append(Launch(id: row.id, arguments: args, directory: row.file.deletingLastPathComponent()))
                } catch {
                    // Deliberately omit paths and game or tool output from shared logs.
                    let text = (error as? CompanionError)?.errorDescription ?? "Script unavailable."
                    report("Skipped \(row.id.uuidString.prefix(8)). \(text)")
                }
            }
        } catch { report("Companion settings unavailable. No optional scripts started.") }
        return launches
    }
}
