// Build this file with launcher/WineClient.swift, Swift 6, -O -parse-as-library.
// Add -D FIXTURES for deterministic process-list races and syscall failures.
import Foundation
import Darwin

struct CompanionError: Error { init(_ message: String) {} }

#if FIXTURES
// Only the synchronous test entry point calls these stand-ins. The original
// role scan still uses ps. It sees the current executable as the bundle host.
private enum Scenario: CaseIterable {
    case empty, unlinked, denied, truncated, emptyList, noSelf, invalid, partial
    case starts, execs, staleError, unstable, longPath, hasHost
}
private let host = "/mock/lib/wine/x86_64-unix/PoE2Wine.app/Contents/MacOS/wine"
nonisolated(unsafe) private var scenario = Scenario.empty
nonisolated(unsafe) private var pass = 0
nonisolated(unsafe) private var remaining = 0

func proc_listpids(_ kind: UInt32, _ uid: UInt32, _ data: UnsafeMutableRawPointer, _ bytes: Int32) -> Int32 {
    precondition(kind == PROC_UID_ONLY && uid == getuid())
    pass += 1
    let ids = data.assumingMemoryBound(to: pid_t.self)
    ids[0] = getpid()
    let stride = Int32(MemoryLayout<pid_t>.stride)
    switch scenario {
    case .truncated: return bytes
    case .emptyList: return 0
    case .noSelf: ids[0] = getppid(); return stride
    case .invalid: ids[0] = -1; ids[1] = getpid(); return 2 * stride
    case .partial: return stride + 1
    case .starts where pass == 2:
        ids[1] = getppid()
        remaining = 2
        return 2 * stride
    default: remaining = 1; return stride
    }
}

func proc_pidpath(_ pid: pid_t, _ data: UnsafeMutableRawPointer, _ bytes: UInt32) -> Int32 {
    var file = host
    if remaining > 0 {
        remaining -= 1
        precondition(errno == 0)
        switch scenario {
        case .denied: errno = EPERM; return 0
        case .longPath: return Int32(bytes)
        case .unlinked: errno = ENOENT; return 0
        case .staleError:
            if pass == 1 { errno = ENOENT }
            return 0
        case .unstable where pass == 2: errno = ENOENT; return 0
        case .execs where pass == 2: break
        case .hasHost: break
        default: file = "/unrelated"
        }
    } else if pid != getpid() { return 0 }
    return file.withCString {
        precondition(strlen($0) < bytes)
        return Int32(strlcpy(data.assumingMemoryBound(to: CChar.self), $0, Int(bytes)))
    }
}

@main struct LookupCheck {
    static func main() throws {
        for test in Scenario.allCases {
            scenario = test
            pass = 0
            remaining = 0
            let hit = try WineClient.find(in: URL(fileURLWithPath: "/mock"), includeInstaller: true)
            if test == .empty || test == .unlinked { precondition(hit == nil && pass == 2) }
            else { precondition(hit?.processIdentifier == getpid(), "\(test)") }
        }
        print("Passed \(Scenario.allCases.count) lookup scenarios")
    }
}
#else
@main struct LookupCheck {
    static func main() {
        if CommandLine.arguments.dropFirst().first == "--wait" {
            _ = FileHandle.standardInput.readDataToEndOfFile()
            return
        }
        do { try run() } catch { print("Failed live check", error); exit(1) }
    }

    static func run() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        var samples = [Double]()
        for _ in 0..<31 {
            let start = ProcessInfo.processInfo.systemUptime
            let hit = try WineClient.find(in: root, includeInstaller: true)
            samples.append((ProcessInfo.processInfo.systemUptime - start) * 1000)
            precondition(hit == nil)
        }
        samples.sort()
        print(String(format: "Empty engine, n=31, p50 %.3f ms, p95 %.3f ms", samples[15], samples[29]))
        // A real bundle-host executable must reach the full launch guard.
        let path = root.appendingPathComponent("lib/wine/x86_64-unix/PoE2Wine.app/Contents/MacOS/wine")
        try FileManager.default.createDirectory(at: path.deletingLastPathComponent(), withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        try FileManager.default.copyItem(at: URL(fileURLWithPath: CommandLine.arguments[0]), to: path)
        let input = Pipe(), task = Process()
        task.executableURL = path
        task.arguments = ["--wait"]
        task.standardInput = input
        try task.run()
        defer {
            input.fileHandleForWriting.closeFile()
            task.waitUntilExit()
        }
        // proc_pidpath returns the physical path, including /private on macOS.
        guard let resolved = realpath(root.path, nil) else { throw CocoaError(.fileReadUnknown) }
        defer { free(resolved) }
        let engine = URL(fileURLWithPath: String(cString: resolved))
        let host = try WineClient.find(in: engine, includeInstaller: true)
        let game = try WineClient.find(in: engine)
        guard host?.processIdentifier == task.processIdentifier, game == nil else {
            throw CocoaError(.executableLoad)
        }
        print("Passed live host check")
    }
}
#endif
