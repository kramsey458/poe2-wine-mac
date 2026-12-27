import Foundation

@main struct LaunchOptionsCheck {
    static func main() {
        let name = "test.poe.wine.\(UUID().uuidString)"
        let prefs = UserDefaults(suiteName: name)!
        defer { prefs.removePersistentDomain(forName: name) }
        func resolve(_ flags: Set<String> = [], shift: Bool = false) -> LaunchOptions {
            precondition(LaunchOptions.accepts(flags))
            return LaunchOptions(flags, shift: shift, defaults: prefs)
        }

        let clean = resolve()
        precondition(clean.dxmtExperiments(grid: true, supportsTuning: true).isEmpty)
        prefs.set(true, forKey: LaunchOptions.parallelStagesKey)
        for scaled in [false, true] {
            precondition(resolve().dxmtExperiments(grid: scaled, supportsTuning: true) ==
                         ["DXMT_LAB_PARALLEL_STAGES": "1"])
            precondition(resolve().dxmtExperiments(grid: scaled, supportsTuning: false).isEmpty)
            precondition(resolve(shift: true).dxmtExperiments(grid: scaled, supportsTuning: true).isEmpty)
        }
        prefs.set(false, forKey: LaunchOptions.parallelStagesKey)
        for k in [LaunchOptions.reuseStagesKey, LaunchOptions.stableDetailKey, LaunchOptions.smoothTimingKey] {
            prefs.set(true, forKey: k)
        }
        let reuse = ["DXMT_LAB_STAGE_CACHE": "reuse"]
        let quality = ["DXMT_LAB_STAGE_CACHE": "reuse", "DXMT_LAB_STABLE": "1"]
        precondition(resolve().dxmtExperiments(grid: true, supportsTuning: true) == quality)
        prefs.set(true, forKey: LaunchOptions.parallelStagesKey)
        precondition(resolve().dxmtExperiments(grid: false, supportsTuning: true) ==
                     ["DXMT_LAB_PARALLEL_STAGES": "1", "DXMT_LAB_STAGE_CACHE": "reuse"])
        prefs.set(false, forKey: LaunchOptions.parallelStagesKey)
        precondition(resolve().dxmtExperiments(grid: true, supportsTuning: false).isEmpty)
        precondition(!clean.inputPacing && !resolve(["--queue-2"]).inputPacing)
        prefs.set(true, forKey: LaunchOptions.inputPacingKey)
        precondition(!resolve().inputPacing && resolve(["--queue-2"]).inputPacing)
        precondition(!clean.gameSpace && !clean.twoSlots && !clean.trace && !clean.conservative)
        precondition(clean.useMetal4(supported: true, systemVersion: 27))
        precondition(!clean.useMetal4(supported: true, systemVersion: 26))
        precondition(!clean.useMetal4(supported: false, systemVersion: 27))
        for k in [LaunchOptions.gameSpaceKey, LaunchOptions.lowLatencyKey, LaunchOptions.metal3Key] {
            prefs.set(true, forKey: k)
        }
        let saved = resolve()
        precondition(saved.dxmtExperiments(grid: true, supportsTuning: true) ==
                     ["DXMT_LAB_INPUT_PACING": "1", "DXMT_LAB_DIRECT_PRESENT": "adaptive",
                      "DXMT_LAB_STAGE_CACHE": "reuse", "DXMT_LAB_STABLE": "1"])
        precondition(saved.dxmtExperiments(grid: false, supportsTuning: true) == reuse)
        precondition(saved.dxmtExperiments(grid: true, supportsTuning: false) == ["DXMT_LAB_INPUT_PACING": "1"])
        precondition(saved.dxmtExperiments(grid: false, supportsTuning: false).isEmpty)
        precondition(resolve(["--standard-queue"]).dxmtExperiments(grid: true, supportsTuning: true) == quality)
        precondition(saved.inputPacing && saved.gameSpace && saved.twoSlots && !saved.useMetal4(supported: true, systemVersion: 27))
        let once = resolve(["--windowed", "--standard-queue", "--metal4", "--trace"])
        precondition(!once.inputPacing && !once.gameSpace && !once.twoSlots && once.trace && once.useMetal4(supported: true, systemVersion: 27))
        for safe in [resolve(["--game-space", "--queue-2", "--metal4"], shift: true),
                     resolve(["--compatibility", "--metal4", "--trace"])] {
            precondition(safe.dxmtExperiments(grid: true, supportsTuning: true).isEmpty)
            precondition(!safe.inputPacing && safe.conservative && !safe.gameSpace && !safe.twoSlots && !safe.useMetal4(supported: true, systemVersion: 27))
        }
        precondition(!resolve().trace && resolve().gameSpace && resolve().twoSlots && resolve().metal3)
        precondition(!LaunchOptions.accepts(["--metal3", "--metal4"]))
        precondition(!LaunchOptions.accepts(["--standard-queue", "--queue-2"]))
        precondition(!LaunchOptions.accepts(["--unknown"]))
        prefs.set(false, forKey: LaunchOptions.inputPacingKey)
        precondition(resolve().dxmtExperiments(grid: true, supportsTuning: true) == quality)
        precondition(!resolve().inputPacing && resolve().twoSlots)
        print("Backend, queue, input pacing, display, trace and one-launch overrides passed.")
    }
}
