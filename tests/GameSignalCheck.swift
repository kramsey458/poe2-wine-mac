import Foundation

@main
struct GameSignalCheck {
    static func main() throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: url) }
        let dx = "[D3D12] ResizeBuffers(2560,1440)\r\n"
        let scene = "[SCENE] Set Source [test]\r\n"
        func append(_ message: String) throws {
            let file = try FileHandle(forWritingTo: url)
            defer { try? file.close() }
            try file.seekToEnd()
            try file.write(contentsOf: Data(message.utf8))
        }
        try Data((dx + scene).utf8).write(to: url)
        var signal = GameSignal(at: url)
        signal.poll()
        precondition(!signal.ready && !signal.scene && !signal.dx12)
        try append("[D3D12] Resize")
        signal.poll()
        precondition(!signal.dx12)
        try append("Buffers(2560,1440)\n")
        signal.poll()
        precondition(signal.dx12 && !signal.scene)
        // Same file truncated and rewritten past the old cursor.
        try Data((String(repeating: "a", count: 4096) + "\n" + scene).utf8).write(to: url)
        signal.poll()
        precondition(!signal.dx12 && signal.scene)
        try Data(dx.utf8).write(to: url, options: .atomic)
        signal.poll()
        precondition(signal.dx12 && !signal.scene)
        try append("[SCENE] Set Source [(unknown)]\n[SCENE] Set Source [(null)]\n")
        signal.poll()
        precondition(signal.ready && !signal.enteredArea)
        try append(scene)
        signal.poll()
        precondition(signal.ready && signal.enteredArea)
        try append("[D3D")
        signal.poll()
        signal.clearScene()
        signal.poll()
        precondition(!signal.ready && !signal.enteredArea && !signal.dx12 && !signal.scene)
        try append("12] ResizeBuffers(2560,1440)\n" + scene)
        signal.poll()
        precondition(signal.ready && signal.enteredArea)
        var installed = GameSignal(at: url, newInstallation: true)
        installed.poll()
        precondition(installed.ready && installed.enteredArea)
        let caches = "[LMDB] Database 'Pipelines' Size = 4.0 KB MaxSize = 100.00 GB\n"
            + "[LMDB] Database 'Shaders' Size = 124.0 KB MaxSize = 100.00 GB\n"
        let burst = String(repeating: "patch complete\n", count: 50000)
            + caches + "[STREAMLINE][DLSS] Enabled: true\n" + dx + scene
        try Data(burst.utf8).write(to: url, options: .atomic)
        signal.poll()
        precondition(signal.ready && signal.enteredArea)
        precondition(signal.reportsDLSS)
        precondition(signal.cacheSummary == "Game opened shader cache (124.0 KB) and pipeline cache (4.0 KB).")
        try Data("Failed to open LMDB environment at sensitive-folder.\n".utf8).write(to: url, options: .atomic)
        signal.poll()
        precondition(!signal.reportsDLSS && signal.cacheSummary.contains("failure"))
        precondition(!signal.cacheSummary.contains("sensitive") && !signal.cacheSummary.contains("124.0"))
        // Lines are searched as one block. A match must still stay inside its line.
        func fresh(_ message: String) throws -> GameSignal {
            try Data(message.utf8).write(to: url, options: .atomic)
            var signal = GameSignal(at: url, newInstallation: true)
            signal.poll()
            return signal
        }
        signal = try fresh("ordinary\n[SCENE] Set Source [(null)] [SCENE] Set Source [test]\n")
        precondition(signal.scene && !signal.enteredArea) // Only the first marker of a line counts.
        signal = try fresh("ordinary\n[SCENE] Set Source [\ntest]\n")
        precondition(!signal.scene && !signal.enteredArea)
        signal = try fresh("ordinary\n[LMDB] Database 'Shaders' Size = 1 KB\n[LMDB] Database 'Pipelines' Size = 2 KB\n")
        precondition(signal.cacheSummary.contains("unavailable")) // The newline is not part of the line.
        signal = try fresh("ordinary\nFailed to open LMDB\n environment\n" + caches + "[LMDB] Database 'Shaders' Size = 9 MB x\n")
        precondition(signal.cacheSummary == "Game opened shader cache (9 MB) and pipeline cache (4.0 KB).")
        // Split every marker across the 512 KiB read boundary, then across polls.
        for (marker, seen) in [(dx, \GameSignal.dx12), (scene, \.enteredArea), ("[STREAMLINE][DLSS] Enabled: true\n", \.reportsDLSS)] {
            for cut in 0...marker.utf8.count {
                let head = String(marker.prefix(cut)), tail = String(marker.dropFirst(cut))
                signal = try fresh(String(repeating: "\n", count: 512 * 1024 - cut) + marker)
                precondition(signal[keyPath: seen])
                signal = try fresh("ordinary\n" + head)
                try append(tail)
                signal.poll()
                precondition(signal[keyPath: seen])
            }
        }
        // A slow writer adds one byte per poll.
        signal = try fresh("")
        for byte in caches + "[STREAMLINE][DLSS] Enabled: true\n" + dx + scene {
            try append(String(byte))
            signal.poll()
        }
        precondition(signal.ready && signal.enteredArea && signal.reportsDLSS && signal.cacheSummary.contains("124.0 KB"))
        // A larger backlog must yield after eight chunks, even if the next line is decisive.
        signal = try fresh(String(repeating: "short\n", count: 710_000) + dx + scene)
        precondition(!signal.ready)
        signal.poll()
        precondition(signal.ready && signal.enteredArea)
        // Never retain metric text after a handoff or copy account paths into the summary.
        signal = try fresh(String(repeating: "[LMDB] Database 'Shaders' Size = 1 KB x\n", count: 200) + caches)
        precondition(signal.cacheSummary.contains("124.0 KB"))
        signal.clearScene()
        precondition(signal.cacheSummary.contains("unavailable"))
        print("Fresh DX12 scenes, handoff, cache metrics, incomplete lines, bursts and rotation passed.")
    }
}
