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
        var installed = GameSignal(at: url, newInstallation: true)
        installed.poll()
        precondition(installed.ready && installed.enteredArea)
        let burst = String(repeating: "patch complete\n", count: 50000) + dx + scene
        try Data(burst.utf8).write(to: url, options: .atomic)
        signal.poll()
        precondition(signal.ready && signal.enteredArea)
        print("Fresh DX12 scenes, install handoff, incomplete lines, bursts and rotation passed.")
    }
}
