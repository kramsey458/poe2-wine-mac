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
    var ready: Bool { dx12 && scene }

    init(at url: URL, newInstallation: Bool = false) {
        self.url = url
        if !newInstallation { try? read(baseline: true) }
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
            dx12 = false
            scene = false
            enteredArea = false
        }
        guard offset < end else { return }
        try log.seek(toOffset: offset)
        // Drain a bounded burst per poll. A patch can write several chunks
        // between a bootstrapper exiting and its successor being discovered.
        for _ in 0..<8 where offset < end {
            guard let data = try log.read(upToCount: Int(min(512 * 1024, end - offset))),
                  !data.isEmpty else { break }
            ingest(data)
            if ready && enteredArea { break }
        }
    }

    private mutating func ingest(_ data: Data) {
        offset += UInt64(data.count)
        anchor = (anchor + data).suffix(128)
        let block = partial + data
        let complete = block.lastIndex(of: 10).map { block.index(after: $0) } ?? block.startIndex
        partial = block[complete...].suffix(512)
        for row in block[..<complete].split(separator: 10) {
            if !dx12 && row.range(of: Data("[D3D12] ResizeBuffers(".utf8)) != nil { dx12 = true }
            if let marker = row.range(of: Data("[SCENE] Set Source [".utf8)),
               let end = row[marker.upperBound...].firstIndex(of: 93) {
                // The client also emits [(unknown)] during the opening movie
                // and [(null)] while leaving character selection.
                scene = true
                let name = row[marker.upperBound..<end]
                if !name.isEmpty && name.first != 40 { enteredArea = true }
            }
        }
    }
}
