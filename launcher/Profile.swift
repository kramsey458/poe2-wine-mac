import CryptoKit
import Darwin
import Foundation

struct Profile {
    let base = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/PoE Wine")
    var engine: URL { base.appendingPathComponent("Engine") }
    var prefix: URL { base.appendingPathComponent("Prefix") }
    var drive: URL { prefix.appendingPathComponent("drive_c") }
    var home: URL { base.appendingPathComponent("Home") }
    var logs: URL { base.appendingPathComponent("Logs") }
    var ready: URL { base.appendingPathComponent("prepared") }
    var installer: URL { drive.appendingPathComponent("Setup/PathOfExile2Installer.exe") }
    private let files = FileManager.default

    func lock() throws -> Int32 {
        var info = stat()
        guard base.resolvingSymlinksInPath().path == base.path, lstat(base.path, &info) == 0,
              info.st_mode & S_IFMT == S_IFDIR, info.st_uid == getuid(), info.st_mode & 0o022 == 0 else {
            throw CompanionError("Run Setup first. The PoE Wine folder must be a local folder owned by you.")
        }
        let fd = open(base.appendingPathComponent("launch.lock").path,
                      O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK, 0o600)
        guard fd >= 0, fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            if fd >= 0 { close(fd) }
            throw CompanionError("Another session or setup is using PoE Wine.")
        }
        return fd
    }

    static func hasClient() throws -> Bool {
        let pipe = Pipe()
        let ps = Process()
        ps.executableURL = URL(fileURLWithPath: "/bin/ps")
        ps.arguments = ["-x", "-o", "comm="]
        ps.standardOutput = pipe
        try ps.run()
        let names = pipe.fileHandleForReading.readDataToEndOfFile()
        ps.waitUntilExit()
        guard ps.terminationStatus == 0 else { throw CompanionError("Unable to check for an existing game.") }
        let clients: Set = ["pathofexile.exe", "pathofexile_x64.exe", "pathofexilesteam.exe", "pathofexile_x64steam.exe",
                            "pathofexile2.exe", "pathofexile2installer.exe"]
        for line in String(decoding: names, as: UTF8.self).split(whereSeparator: \.isNewline) {
            let name = line.split(whereSeparator: { $0 == "/" || $0 == "\\" }).last ?? ""
            if clients.contains(name.trimmingCharacters(in: .whitespaces).lowercased()) { return true }
        }
        return false
    }

    func validate(preparing: Bool) throws {
        for item in [engine, prefix, drive, home, logs, home.appendingPathComponent("Temp")] {
            var state = stat()
            guard lstat(item.path, &state) == 0, state.st_mode & S_IFMT == S_IFDIR,
                  state.st_uid == getuid(), item.resolvingSymlinksInPath().path == item.path else {
                throw CompanionError("Check the local PoE Wine folder. Missing \(item.lastPathComponent).")
            }
        }
        guard let manifest = Bundle.main.url(forResource: "Runtime", withExtension: "json") else {
            throw CompanionError("Missing engine manifest. Rebuild the launcher.")
        }
        let entries = try JSONDecoder().decode([String: String].self, from: Data(contentsOf: manifest))
        guard entries["bin/wine"] != nil, entries["lib/external/libd3dshared.dylib"] != nil else {
            throw CompanionError("Incomplete engine manifest.")
        }
        for (path, hash) in entries {
            let file = engine.appendingPathComponent(path)
            var info = stat()
            guard file.resolvingSymlinksInPath().path == file.path,
                  lstat(file.path, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
                  info.st_size > 0, info.st_size <= 256 << 20,
                  let data = try? Data(contentsOf: file, options: .mappedIfSafe),
                  SHA256.hash(data: data).map({ String(format: "%02x", $0) }).joined() == hash else {
                throw CompanionError("The engine changed at \(file.lastPathComponent). Check your local build.")
            }
        }
        let docs = drive.appendingPathComponent("users/\(NSUserName())/Documents")
        guard docs.resolvingSymlinksInPath().path == home.appendingPathComponent("Documents").path else {
            throw CompanionError("Wine's Documents folder must point to this profile.")
        }
        if !preparing && (!files.fileExists(atPath: ready.path) ||
                          !files.fileExists(atPath: prefix.appendingPathComponent("system.reg").path)) {
            throw CompanionError("Run Setup to finish initializing this profile.")
        }
    }

    /// Prefer the actual game. On an empty installation the publisher's
    /// bootstrapper is responsible for downloading the first client.
    func client() -> URL? {
        for folder in ["Games/Path of Exile 2", "Program Files (x86)/Grinding Gear Games/Path of Exile 2 - poe2_production",
                       "Program Files/Grinding Gear Games/Path of Exile 2 - poe2_production",
                       "Program Files (x86)/Grinding Gear Games/Path of Exile 2",
                       "Program Files/Grinding Gear Games/Path of Exile 2"] {
            for name in ["PathOfExile.exe", "PathOfExile_x64.exe", "Client.exe"] {
                let file = drive.appendingPathComponent(folder + "/" + name)
                if files.fileExists(atPath: file.path), file.resolvingSymlinksInPath().path == file.path {
                    return file
                }
            }
        }
        return nil
    }

    func windows(_ file: URL) throws -> String {
        guard file.path.hasPrefix(drive.path + "/"), file.resolvingSymlinksInPath().path == file.path else {
            throw CompanionError("Choose an application installed in the local Windows drive.")
        }
        return "C:" + file.path.dropFirst(drive.path.count).replacingOccurrences(of: "/", with: "\\")
    }

    // Construct the environment instead of inheriting a terminal or another prefix.
    var environment: [String: String] {
        let library = engine.appendingPathComponent("lib").path
        return [
            "USER": NSUserName(), "LOGNAME": NSUserName(), "LANG": "en_US.UTF-8",
            "HOME": home.path, "TMPDIR": home.path + "/Temp/",
            "XDG_CONFIG_HOME": home.path + "/.config", "XDG_CACHE_HOME": home.path + "/.cache",
            "PATH": engine.path + "/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "WINEPREFIX": prefix.path, "WINESERVER": engine.path + "/bin/wineserver",
            "WINELOADER": engine.path + "/bin/wine", "WINEDEBUG": "-all,err+all",
            "WINEDLLOVERRIDES": "winemenubuilder.exe=d", "WINEMSYNC": "1",
            "DYLD_FALLBACK_LIBRARY_PATH": "\(library):\(library)/external:/usr/lib",
            "CX_ACTIVE_GRAPHICS_BACKEND": "d3dmetal", "MVK_CONFIG_LOG_LEVEL": "1",
            "CX_APPLEGPTK_LIBD3DSHARED_PATH": library + "/external/libd3dshared.dylib",
        ]
    }
}
