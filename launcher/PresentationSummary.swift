import Foundation

/// Adjacent, complete Metal display reports within 30 s. Always keep the newest report intact,
/// even when a single stall makes it longer than the window.
struct PresentationSummary {
    private(set) var size = "", layer: UInt64 = 0, slots = 0, sync = 0
    private(set) var span = 0.0, intervals = 0, over25 = 0, over50 = 0, ageSamples = 0
    private(set) var latestP95Ms = 0.0, maxMs = 0.0, zero = 0, late = 0
    private var end = 0.0, ageSum = 0.0, requestSum = 0.0
    var incomplete: Bool { zero > 0 || late > 0 }

    var fps: Double { Double(intervals) / span }
    var ageMs: Double? { ageSamples > 0 ? ageSum / Double(ageSamples) : nil }
    var requestAgeMs: Double? { ageSamples > 0 ? requestSum / Double(ageSamples) : nil }
    private func rounded(_ value: Double) -> String { String(format: "%.1f", value) }

    var menuTitle: String {
        "Latest \(rounded(span)) s · \(rounded(fps)) FPS · \(over50) over 50 ms · \(slots) drawables" +
        (ageMs.map { " · \(rounded($0)) ms drawable to display" } ?? "") +
        (ageSamples > 0 && ageSamples < intervals ? " (sampled)" : "") +
        (incomplete ? " · partial timestamps" : "")
    }

    var logLine: String {
        // Driver buckets round up to 0.25 ms. The final one includes every value above 99.75.
        let bucket = latestP95Ms == 100 ? ">99.75 ms (capped)" : String(format: "%.2f ms", latestP95Ms)
        let base = "Metal \(size) layer \(layer), \(slots) drawables, sync \(sync). " +
            "\(intervals) intervals in \(rounded(span)) s, \(rounded(fps)) FPS. " +
            "\(over25) over 25 ms, \(over50) over 50 ms, longest \(rounded(maxMs)) ms. " +
            "Latest report p95 bucket \(bucket). Invalid timestamps \(zero), late callbacks \(late)."
        guard let ageMs, let requestAgeMs else { return base + " No drawable timing samples." }
        return base + " Mean request to display \(rounded(requestAgeMs)) ms, " +
            "acquisition to display \(rounded(ageMs)) ms (\(ageSamples)/\(intervals) samples)."
    }

    static func read(_ file: URL) -> PresentationSummary? {
        guard file.isFileURL else { return nil }
        let fd = open(file.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_size > 0 else { return nil }
        let length = min(Int(info.st_size), 64 * 1024)
        let offset = info.st_size - off_t(length)
        var bytes = [UInt8](repeating: 0, count: length)
        guard pread(fd, &bytes, length, offset) == length else { return nil }

        // Ignore a partial line at either edge, including a report still being written.
        var recent: [Self] = []
        let rows = bytes.split(separator: 10, omittingEmptySubsequences: false)
        // Even a report with single-digit values needs more than 180 bytes for all driver fields.
        for row in rows.dropFirst(offset > 0 ? 1 : 0).dropLast()
            where (180...512).contains(row.count) && row.starts(with: "[POE2] display=".utf8) {
            let line = String(decoding: row.dropLast(row.last == 13 ? 1 : 0), as: UTF8.self)
            guard let next = Self(line, after: recent.last?.end ?? 0) else { continue }
            recent.append(next)
            if recent.count > 7 { recent.removeFirst() } // Driver reports span at least four seconds.
        }
        guard var summary = recent.popLast() else { return nil }
        var start = summary.end - summary.span
        for older in recent.reversed() {
            guard older.size == summary.size, older.layer == summary.layer,
                  older.slots == summary.slots, older.sync == summary.sync,
                  abs(start - older.end) <= 0.002, summary.span + older.span <= 30 else { break }
            start = older.end - older.span
            summary.span += older.span
            summary.intervals += older.intervals
            summary.over25 += older.over25
            summary.over50 += older.over50
            summary.maxMs = max(summary.maxMs, older.maxMs)
            summary.zero += older.zero
            summary.late += older.late
            summary.ageSamples += older.ageSamples
            summary.ageSum += older.ageSum
            summary.requestSum += older.requestSum
        }
        return summary
    }

    private init?(_ line: String, after lastEnd: Double) {
        var fields = line.split(separator: " ").dropFirst().makeIterator()
        func field(_ key: String) -> Substring {
            guard let token = fields.next(), token.hasPrefix(key + "=") else { return "" }
            return token.dropFirst(key.count + 1)
        }
        func count(_ key: String) -> Int? { UInt32(field(key)).map(Int.init) }
        func number(_ key: String, missing: Bool = false) -> Double? {
            let raw = field(key)
            guard raw.utf8.count <= 20, raw.last != ".", let value = Double(raw),
                  raw.utf8.allSatisfy({ "0123456789.-".utf8.contains($0) }),
                  value >= 0 || (missing && value == -1) else { return nil }
            return value
        }
        let display = field("display")
        let dimensions = display.split(separator: "x", omittingEmptySubsequences: false)
        guard dimensions.count == 2, dimensions.allSatisfy({ $0.utf8.count <= 5 && (UInt32($0) ?? 0) > 0 }),
              let id = UInt64(field("layer")), id > 0,
              let end = number("end"), end > lastEnd, let seconds = number("span"), seconds >= 4,
              // Adjacent reports share one endpoint. Allow rounding of end (ms) and span (0.1 ms).
              end - seconds >= lastEnd - 0.002,
              let n = count("intervals"), n > 0, number("fps") != nil,
              let p95 = number("p95Ms"), p95 > 0, p95 <= 100, let longest = number("maxMs"),
              let slow = count("over25"), slow <= n, let long = count("over50"), long <= slow,
              number("acquireMs") != nil, number("maxAcquireMs") != nil,
              let invalid = count("zero"), let delayed = count("late"),
              let drawables = count("slots"), (2...3).contains(drawables),
              let vsync = count("sync"), vsync <= 1,
              let age = number("ageMs", missing: true), number("oldestMs") != nil,
              let samples = count("ageSamples"), samples <= n,
              let request = number("requestAgeMs", missing: true), fields.next() == nil,
              samples == 0 ? (age == -1 && request == -1) : (age >= 0 && request >= age) else { return nil }

        size = String(display)
        layer = id
        slots = drawables
        sync = vsync
        self.end = end
        span = seconds
        intervals = n
        over25 = slow
        over50 = long
        latestP95Ms = p95
        maxMs = longest
        zero = invalid
        late = delayed
        // The driver only samples age when both timestamps precede presentation.
        ageSamples = samples
        ageSum = age * Double(samples)
        requestSum = request * Double(samples)
    }
}
