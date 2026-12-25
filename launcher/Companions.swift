import CryptoKit
import Darwin
import Foundation

struct CompanionError: LocalizedError {
    let errorDescription: String?
    init(_ text: String) { errorDescription = text }
}

private func readFile(_ file: URL, maximum: Int = 16 << 20) throws -> Data {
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
    return data
}

private func fingerprint(_ file: URL) throws -> String {
    SHA256.hash(data: try readFile(file)).map { String(format: "%02x", $0) }.joined()
}

enum ScriptRuntime: String, CaseIterable, Codable, Identifiable, Sendable {
    case legacy = "1.1.37.02"
    case current = "2.0.35"

    // Save the interpreter family, so a patch update does not orphan a choice.
    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        switch try container.decode(String.self) {
        case "v1.1", "1.1.37.02": self = .legacy
        case "v2", "2.0.35": self = .current
        default: throw DecodingError.dataCorruptedError(in: container, debugDescription: "Unknown interpreter")
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(label)
    }

    // This is a selection hint only. Do not try to implement AutoHotkey's
    // expression grammar. Leave compound version ranges to the interpreter.
    static func declared(in data: Data) -> Self? {
        let head = data.prefix(32 << 10)
        let utf16 = head.starts(with: [0xff, 0xfe]) || head.starts(with: [0xfe, 0xff])
        guard let header = String(data: head, encoding: utf16 ? .utf16 : .utf8) else { return nil }
        for line in header.trimmingCharacters(in: CharacterSet(charactersIn: "\u{feff}")).split(whereSeparator: \.isNewline) {
            let words = line.split(whereSeparator: \.isWhitespace)
            guard words.count >= 3, words[0].lowercased() == "#requires",
                  words[1].lowercased() == "autohotkey" else { continue }
            let version = words[2].lowercased().drop(while: { $0 == "v" })
            if version == "1" || version.hasPrefix("1.") { return .legacy }
            if version == "2" || version.hasPrefix("2.") { return .current }
        }
        return nil
    }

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
        try Task.checkCancellation()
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
    let reservedScripts: Set<String>

    init(root: URL, reservedScripts: Set<String> = []) {
        self.root = root
        self.reservedScripts = reservedScripts
    }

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
        let bytes = try JSONEncoder().encode(rows)
        guard bytes.count <= 256 * 1024 else { throw CompanionError("Companion settings are too large.") }
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let temporary = root.appendingPathComponent(".choices-" + UUID().uuidString)
        let fd = open(temporary.path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw CompanionError("Cannot create companion settings.") }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? file.close(); unlink(temporary.path) }
        try file.write(contentsOf: bytes)
        try file.close()
        guard rename(temporary.path, storage.path) == 0 else {
            throw CompanionError("Cannot save companion settings.")
        }
    }

    func archiveUnreadableSettings() throws {
        guard (try? load()) == nil else { return }
        let backup = root.appendingPathComponent("Companions-\(UUID().uuidString).json")
        var info = stat()
        guard lstat(storage.path, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              info.st_uid == getuid() else { throw CompanionError("Check the local settings file.") }
        try FileManager.default.moveItem(at: storage, to: backup)
    }

    func choose(_ file: URL, runtime: ScriptRuntime, replacing previous: ScriptChoice? = nil) throws -> ScriptChoice {
        let file = file.standardizedFileURL.resolvingSymlinksInPath()
        guard file.isFileURL, file.pathExtension.lowercased() == "ahk",
              !file.path.contains(where: { ":\\?*\"<>|".contains($0) || $0.isNewline || $0.isASCII && $0.asciiValue! < 32 }) else {
            throw CompanionError("Choose a local .ahk script with a Windows-compatible name.")
        }
        if reservedScripts.contains(where: { file.lastPathComponent.caseInsensitiveCompare($0) == .orderedSame }) {
            throw CompanionError("This built-in tool already starts with the game.")
        }
        let data = try readFile(file)
        let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        let prior = previous?.path == file.path ? previous : nil
        let track = ScriptRuntime.declared(in: data) ?? prior?.runtime ?? runtime
        return ScriptChoice(id: prior?.id ?? UUID(), path: file.path, sha256: digest,
                            runtime: track, enabled: prior?.enabled ?? true)
    }

    func issue(_ row: ScriptChoice) -> String? {
        let current: ScriptChoice
        do { current = try choose(row.file, runtime: row.runtime) }
        catch { return error.localizedDescription }
        guard current.path == row.path && current.sha256 == row.sha256 && current.runtime == row.runtime else {
            return "Changed · review again"
        }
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
    func launches(approved: [ScriptChoice]? = nil, _ report: (String) -> Void) -> [Launch] {
        var launches: [Launch] = []
        var seen = Set<String>()
        do {
            let choices = try load()
            for row in choices where row.enabled {
                if let approved, !approved.contains(row) { continue }
                do {
                    var state = stat()
                    let current = try choose(row.file, runtime: row.runtime)
                    guard current.path == row.path, current.sha256 == row.sha256, current.runtime == row.runtime,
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
