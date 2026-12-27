import Darwin
import Foundation

/// Watch only this launch. LatestClient.txt can be replaced, truncated and
/// rewritten past the old end between two reads. Keep a small anchor to detect it.
struct GameSignal {
    private let url: URL
    private var fileID: ino_t?
    private var offset: UInt64 = 0
    private var anchor = Data()
    private var partial = Data()
    private(set) var dx12 = false
    private(set) var scene = false
    private(set) var enteredArea = false
    private(set) var reportsDLSS = false
    private var shaders: String?
    private var pipelines: String?
    private var failed = false

    var cacheSummary: String {
        if failed { return "The client reported a database open failure. See the game log." }
        guard let shaders, let pipelines else { return "Cache sizes unavailable for this startup." }
        return "Game opened shader cache (\(shaders)) and pipeline cache (\(pipelines))."
    }

    var ready: Bool { dx12 && scene }

    init(at url: URL, newInstallation: Bool = false) {
        self.url = url
        if !newInstallation { try? read(baseline: true) }
    }

    // A confirmed previous scene must not start helpers in a replacement.
    // Keep the cursor, unread bytes and split lines across the handoff.
    mutating func clearScene() {
        dx12 = false
        scene = false
        enteredArea = false
        reportsDLSS = false
        shaders = nil
        pipelines = nil
        failed = false
    }

    mutating func poll() {
        try? read(baseline: false)
    }

    private mutating func read(baseline: Bool) throws {
        let fd = open(url.path, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { return }
        let log = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? log.close() }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_size >= 0 else { return }
        let end = UInt64(info.st_size)
        if baseline {
            offset = end
            fileID = info.st_ino
            try log.seek(toOffset: end - min(128, end))
            anchor = try log.read(upToCount: Int(min(128, end))) ?? Data()
            return
        }

        var changed = info.st_ino != fileID || end < offset
        if !changed && !anchor.isEmpty {
            try log.seek(toOffset: offset - UInt64(anchor.count))
            changed = try log.read(upToCount: anchor.count) != anchor
        }
        if changed {
            offset = 0
            anchor.removeAll()
            partial.removeAll()
            fileID = info.st_ino
            clearScene()
        }
        guard offset < end else { return }
        try log.seek(toOffset: offset)
        // Drain a bounded burst per poll. A patch can write several chunks
        // between a bootstrapper exiting and its successor being discovered.
        for _ in 0..<8 where offset < end {
            // read autoreleases its buffer. Without a pool all eight chunks stay until the poll returns.
            guard let data = try autoreleasepool(invoking: { try log.read(upToCount: Int(min(512 * 1024, end - offset))) }),
                  !data.isEmpty else { break }
            ingest(data)
            if ready && enteredArea { break }
        }
    }

    private mutating func ingest(_ data: Data) {
        offset += UInt64(data.count)
        // Copy only the tails. A slice would keep the whole chunk alive between polls.
        anchor = Data((anchor + data.suffix(128)).suffix(128))
        guard let last = data.lastIndex(of: 10), let first = data.firstIndex(of: 10) else {
            partial = Data((partial + data.suffix(512)).suffix(512))
            return
        }
        // Only the first line can continue the previous read.
        scan(partial + data[...first])
        if first < last { scan(data[data.index(after: first)...last]) }
        partial = Data(data[data.index(after: last)...].suffix(512))
    }

    /// Search complete lines as one block, so ordinary lines cost no slice or
    /// allocation. No marker contains a newline, so each match is inside one line.
    private mutating func scan(_ lines: Data) {
        if !reportsDLSS && lines.range(of: Data("[STREAMLINE][DLSS] Enabled: true".utf8)) != nil {
            reportsDLSS = true
        }
        if !dx12 && lines.range(of: Data("[D3D12] ResizeBuffers(".utf8)) != nil { dx12 = true }

        // Compile the expression at most once for a block, and only when it has a cache line.
        lazy var metric = /\[LMDB\] Database '(Shaders|Pipelines)' Size = ([0-9]{1,12}(?:\.[0-9]{1,3})? [KMGT]?B)\s/
        let lmdb = Data("LMDB".utf8)
        var next = lines.startIndex
        while let marker = lines.range(of: lmdb, in: next..<lines.endIndex) {
            let start = lines[next..<marker.lowerBound].lastIndex(of: 10).map { lines.index(after: $0) } ?? next
            let end = lines[marker.upperBound...].firstIndex(of: 10) ?? lines.endIndex
            next = end
            // Keep only the two numeric metrics. Error text can include a full account path.
            let text = String(decoding: lines[start..<end].suffix(1024), as: UTF8.self)
            if text.contains("Failed to open LMDB environment") { failed = true }
            if let match = text.firstMatch(of: metric) {
                if match.1 == "Shaders" { shaders = String(match.2) }
                else { pipelines = String(match.2) }
            }
        }

        next = lines.startIndex
        while !enteredArea, let marker = lines.range(of: Data("[SCENE] Set Source [".utf8), in: next..<lines.endIndex) {
            // Only the first marker of a line counts.
            next = lines[marker.upperBound...].firstIndex(of: 10) ?? lines.endIndex
            guard let end = lines[marker.upperBound..<next].firstIndex(of: 93) else { continue }
            // The client also emits [(unknown)] during the opening movie
            // and [(null)] while leaving character selection.
            scene = true
            let name = lines[marker.upperBound..<end]
            if !name.isEmpty && name.first != 40 { enteredArea = true }
        }
    }
}
