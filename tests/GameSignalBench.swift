import Foundation

/// Run against either version of GameSignal. Only generated lines go into the temporary file.
@main struct GameSignalBench {
    static func main() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: dir) }
        let url = dir.appendingPathComponent("LatestClient.txt")
        let normal = "2026/12/01 19:00:00 001000000 aa1b3284 [INFO Client 24] Finished downloading a game component.\r\n"
        let ready = """
        2026/12/01 19:00:01 [LMDB] Database 'Pipelines' Size = 4.0 KB MaxSize = 100.00 GB
        2026/12/01 19:00:03 [LMDB] Database 'Shaders' Size = 124.0 KB MaxSize = 100.00 GB
        2026/12/01 19:00:04 [D3D12] ResizeBuffers(3016,1702)
        2026/12/01 19:00:04 [SCENE] Set Source [(unknown)]
        2026/12/01 19:00:04 [STREAMLINE][DLSS] Enabled: true
        2026/12/01 19:00:05 [SCENE] Set Source [Clearfell]

        """

        func measure(_ name: String, rows: Int, line: String, polls: Int) throws {
            let payload = Data((String(repeating: line, count: rows) + ready).utf8)
            try payload.write(to: url, options: .atomic)
            var times = [Double]()
            for _ in 0...polls {
                autoreleasepool {
                    var signal = GameSignal(at: url, newInstallation: true)
                    let start = DispatchTime.now().uptimeNanoseconds
                    signal.poll()
                    let ns = DispatchTime.now().uptimeNanoseconds - start
                    precondition(signal.ready && signal.enteredArea && signal.reportsDLSS)
                    precondition(signal.cacheSummary.contains("124.0 KB") && signal.cacheSummary.contains("4.0 KB"))
                    times.append(Double(ns) / 1e6)
                }
            }
            let values = times.dropFirst().sorted()
            let p50 = values[values.count / 2]
            let p95 = values[Int(ceil(0.95 * Double(values.count))) - 1]
            print("\(name) bytes=\(payload.count) rows=\(rows) n=\(polls) p50ms=\(p50) p95ms=\(p95)")
        }

        try measure("tiny", rows: 2, line: normal, polls: 85)
        try measure("patch", rows: 240, line: normal, polls: 45)
        try measure("chunk", rows: 5400, line: normal, polls: 25)
        try measure("burst", rows: 42000, line: normal, polls: 21)
        try measure("short", rows: 190000, line: "[PATCH] finished\n", polls: 21)
        try measure("metrics", rows: 1400, line: "[CLIENT] [LMDB] Database 'Pipelines' Size = 226 MB x\r\n", polls: 9)
        var baseline = GameSignal(at: url)
        let start = DispatchTime.now().uptimeNanoseconds
        for _ in 0..<500 { baseline.poll() }
        let ns = DispatchTime.now().uptimeNanoseconds - start
        precondition(!baseline.ready)
        print("unchanged meanms=\(Double(ns) / 5e8)")
    }
}
