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
        let mixed = try read(first + none)!
        precondition(mixed.ageMs == 15 && mixed.requestAgeMs == 20 && mixed.intervals == 480)
        let missing = try read(none)!
        precondition(missing.ageMs == nil && missing.requestAgeMs == nil && !missing.menuTitle.contains("ms"))
        for (key, value) in [("3016x1702", "2560x1440"), ("layer=1", "layer=2"),
                             ("slots=3", "slots=2"), ("sync=0", "sync=1")] {
            let changed = try read(first + second.replacingOccurrences(of: key, with: value))!
            precondition(changed.intervals == 160 && changed.ageSamples == 100 && changed.fps == 20)
        }
        for (key, value) in [("span=4", "span=0"), ("15.000", "nan"), ("ageSamples=200", "ageSamples=241"),
                             ("over50=1", "over50=4"), ("fps=60.00", "fps=inf"), ("requestAgeMs=", "bad="),
                             ("intervals=240", "intervals=99999999999999999999"), ("end=100.000", "end=NaN")] {
            let bad = try read(first.replacingOccurrences(of: key, with: value))
            precondition(bad == nil)
        }
        let tail = try read(first + String(repeating: "x", count: 600_000) + "\n" + second)!
        precondition(tail.intervals == 160)
        let link = root.appendingPathComponent("link")
        try files.createSymbolicLink(at: link, withDestinationURL: file)
        precondition(PresentationSummary.read(link) == nil && PresentationSummary.read(root) == nil)
        print("Weighted presentation metrics, configuration changes, missing samples, invalid lines and bounded reads passed.")
    }
}
