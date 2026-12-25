import Foundation

/// Complete Metal presentation reports from the last consistent display configuration.
struct PresentationSummary {
    private(set) var size = "", layer: UInt64 = 0, slots = 0, sync = 0
    private(set) var span = 0.0, intervals = 0, over25 = 0, over50 = 0, ageSamples = 0
    private var lastEnd = 0.0, ageSum = 0.0, requestSum = 0.0

    var fps: Double { Double(intervals) / span }
    var ageMs: Double? { ageSamples > 0 ? ageSum / Double(ageSamples) : nil }
    var requestAgeMs: Double? { ageSamples > 0 ? requestSum / Double(ageSamples) : nil }
    private func rounded(_ value: Double) -> String { String(format: "%.1f", value) }

    var menuTitle: String {
        "\(rounded(fps)) FPS · \(slots) drawables" +
        (ageMs.map { " · \(rounded($0)) ms drawable to display" } ?? "")
    }

    var logLine: String {
        let base = "Metal \(size) layer \(layer), \(slots) drawables, sync \(sync). " +
            "\(intervals) intervals in \(rounded(span)) s, \(rounded(fps)) FPS. " +
            "\(over25) over 25 ms, \(over50) over 50 ms."
        guard let ageMs, let requestAgeMs else { return base + " No drawable timing samples." }
        return base + " Mean request to display \(rounded(requestAgeMs)) ms, " +
            "acquisition to display \(rounded(ageMs)) ms (\(ageSamples) samples)."
    }

    static func read(_ file: URL) -> PresentationSummary? {
        guard file.isFileURL else { return nil }
        let fd = open(file.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_size > 0 else { return nil }
        let length = min(Int(info.st_size), 512 * 1024)
        let offset = info.st_size - off_t(length)
        var bytes = [UInt8](repeating: 0, count: length)
        guard pread(fd, &bytes, length, offset) == length else { return nil }

        // Ignore a partial line at either edge, including a report still being written.
        var summary = Self()
        let rows = bytes.split(separator: 10, omittingEmptySubsequences: false)
        for row in rows.dropFirst(offset > 0 ? 1 : 0).dropLast()
            where row.count <= 512 && row.starts(with: "[POE2] display=".utf8) {
            summary.add(String(decoding: row.dropLast(row.last == 13 ? 1 : 0), as: UTF8.self))
        }
        return summary.intervals > 0 ? summary : nil
    }

    private mutating func add(_ line: String) {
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
              let end = number("end"), end > lastEnd, let seconds = number("span"), seconds > 0,
              // Adjacent reports share one endpoint. Allow rounding of end (ms) and span (0.1 ms).
              end - seconds >= lastEnd - 0.002,
              let n = count("intervals"), n > 0, number("fps") != nil,
              number("p95Ms") != nil, number("maxMs") != nil,
              let slow = count("over25"), slow <= n, let long = count("over50"), long <= slow,
              number("acquireMs") != nil, number("maxAcquireMs") != nil,
              count("zero") != nil, count("late") != nil,
              let drawables = count("slots"), (2...3).contains(drawables),
              let vsync = count("sync"), vsync <= 1,
              let age = number("ageMs", missing: true), number("oldestMs") != nil,
              let samples = count("ageSamples"), samples <= n,
              let request = number("requestAgeMs", missing: true), fields.next() == nil,
              samples == 0 ? (age == -1 && request == -1) : (age >= 0 && request >= age) else { return }

        if display != size || id != layer || drawables != slots || vsync != sync {
            self = Self(size: String(display), layer: id, slots: drawables, sync: vsync)
        }
        lastEnd = end
        span += seconds
        intervals += n
        over25 += slow
        over50 += long
        // The driver only samples age when both timestamps precede presentation.
        ageSamples += samples
        ageSum += age * Double(samples)
        requestSum += request * Double(samples)
    }
}
