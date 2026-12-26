import Foundation

@main struct PresentationSummaryCheck {
    static func main() throws {
        let files = FileManager.default
        let root = files.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try files.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? files.removeItem(at: root) }
        let file = root.appendingPathComponent("Game.log")
        func read(_ text: String) throws -> PresentationSummary? {
            try Data(text.utf8).write(to: file)
            return PresentationSummary.read(file)
        }
        let first = "[POE2] display=3016x1702 layer=1 end=100.000 span=4.0000 intervals=240 fps=60.00 " +
            "p95Ms=25.00 maxMs=60.00 over25=3 over50=1 acquireMs=5.000 maxAcquireMs=9.000 zero=0 late=0 " +
            "slots=3 sync=0 ageMs=15.000 oldestMs=72.000 ageSamples=200 requestAgeMs=20.000\n"
        let second = "[POE2] display=3016x1702 layer=1 end=108.000 span=8.0000 intervals=160 fps=20.00 " +
            "p95Ms=50.00 maxMs=130.00 over25=80 over50=8 acquireMs=20.000 maxAcquireMs=42.000 zero=0 late=0 " +
            "slots=3 sync=0 ageMs=45.000 oldestMs=89.000 ageSamples=100 requestAgeMs=65.000\r\n"
        let none = first.replacingOccurrences(of: "end=100", with: "end=112")
            .replacingOccurrences(of: "ageMs=15.000 oldestMs=72.000 ageSamples=200 requestAgeMs=20",
                                  with: "ageMs=-1.000 oldestMs=0.000 ageSamples=0 requestAgeMs=-1")
        let stale = first.replacingOccurrences(of: "layer=1", with: "layer=2")
        let result = try read(first + "other output\n" + second + second + stale + none.dropLast())!
        precondition(result.intervals == 400 && result.span == 12 && result.fps == 400.0 / 12)
        precondition(result.ageSamples == 300 && result.ageMs == 25 && result.requestAgeMs == 35)
        precondition(result.over25 == 83 && result.over50 == 9 && result.layer == 1)
        precondition(result.menuTitle.contains("33.3 FPS") && result.logLine.contains("35.0 ms"))
        let overlap = try read(first + second.replacingOccurrences(of: "108.000", with: "106.000"))!
        let rounded = try read(first + second.replacingOccurrences(of: "108.000", with: "107.999"))!
        precondition(overlap.intervals == 240 && rounded.intervals == 400)
        precondition(result.latestP95Ms == 50 && result.maxMs == 130 && !result.incomplete)
        let mixed = try read(first + none.replacingOccurrences(of: "end=112", with: "end=104"))!
        precondition(mixed.ageMs == 15 && mixed.requestAgeMs == 20 && mixed.intervals == 480)
        precondition(mixed.menuTitle.contains("(sampled)") && mixed.logLine.contains("200/480 samples"))
        let missing = try read(none)!
        precondition(missing.ageMs == nil && missing.requestAgeMs == nil && !missing.menuTitle.contains("drawable to display"))
        // Gaps break continuity, including after a dropped or malformed report.
        let gap = try read(first + none)!
        precondition(gap.span == 4 && gap.intervals == 240 && gap.ageSamples == 0)
        let degraded = first.replacingOccurrences(of: "zero=0 late=0", with: "zero=2 late=3")
            .replacingOccurrences(of: "maxMs=60", with: "maxMs=190")
        let capped = second.replacingOccurrences(of: "p95Ms=50", with: "p95Ms=100")
            .replacingOccurrences(of: "over50=8", with: "over50=10")
            .replacingOccurrences(of: "zero=0", with: "zero=1")
        let partial = try read(degraded + degraded + capped)!
        precondition(partial.intervals == 400 && partial.zero == 3 && partial.late == 3 && partial.incomplete)
        precondition(partial.latestP95Ms == 100 && partial.maxMs == 190 && partial.menuTitle.contains("partial timestamps"))
        precondition(partial.logLine.contains(">99.75 ms (capped)") && partial.logLine.contains("300/400 samples"))
        precondition(partial.menuTitle.contains("11 over 50 ms") && partial.logLine.contains("longest 190.0 ms"))

        // A slow start and its timestamp loss leave the recent window together.
        func normal(_ end: Int) -> String { first.replacingOccurrences(of: "end=100", with: "end=\(end)") }
        let recent = try read(capped + (1...7).map { normal(108 + 4 * $0) }.joined())!
        precondition(recent.span == 28 && recent.fps == 60 && recent.intervals == 1680)
        precondition(recent.maxMs == 60 && recent.over50 == 7 && recent.latestP95Ms == 25 && !recent.incomplete)
        let pause = normal(144).replacingOccurrences(of: "span=4.", with: "span=44.")
            .replacingOccurrences(of: "maxMs=60.", with: "maxMs=40000.")
            .replacingOccurrences(of: "fps=60.", with: "fps=5.")
        let paused = try read(first + pause)!
        precondition(paused.span == 44 && paused.maxMs == 40000 && paused.fps == 240.0 / 44)
        let resumed = try read(first + pause + normal(148))!
        precondition(resumed.span == 4 && resumed.maxMs == 60 && resumed.fps == 60)
        let recentBoundary = try read(capped + (1...6).map { normal(108 + 4 * $0) }.joined())!
        precondition(recentBoundary.span == 24 && recentBoundary.fps == 60)
        let payload = "private-text"
        let noisy = try read(payload + "\n" + first + second.dropLast(2) + " " + payload + "\n")!
        precondition(noisy.intervals == 240 && !noisy.menuTitle.contains(payload) && !noisy.logLine.contains(payload))
        for (key, value) in [("3016x1702", "2560x1440"), ("layer=1", "layer=2"),
                             ("slots=3", "slots=2"), ("sync=0", "sync=1")] {
            let changed = try read(first + second.replacingOccurrences(of: key, with: value))!
            precondition(changed.intervals == 160 && changed.ageSamples == 100 && changed.fps == 20)
            let switchedBack = try read(first + second.replacingOccurrences(of: key, with: value) + normal(112))!
            precondition(switchedBack.span == 4 && switchedBack.intervals == 240)
        }
        for (key, value) in [("span=4", "span=0"), ("15.000", "nan"), ("ageSamples=200", "ageSamples=241"),
                             ("over50=1", "over50=4"), ("fps=60.00", "fps=inf"), ("requestAgeMs=", "bad="),
                             ("p95Ms=25", "p95Ms=101"), ("zero=0", "zero=-1"), ("late=0", "late=nan"),
                             ("intervals=240", "intervals=99999999999999999999"), ("end=100.000", "end=NaN")] {
            let bad = try read(first.replacingOccurrences(of: key, with: value))
            precondition(bad == nil)
        }
        let tail = try read(first + String(repeating: "x", count: 600_000) + "\n" + second)!
        precondition(tail.intervals == 160)
        let link = root.appendingPathComponent("link")
        try files.createSymbolicLink(at: link, withDestinationURL: file)
        precondition(PresentationSummary.read(link) == nil && PresentationSummary.read(root) == nil)
        print("Recent displayed FPS, stalls, coverage, configuration changes and bounded reads passed.")
    }
}
