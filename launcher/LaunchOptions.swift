import Foundation

/// Preferences belong to the individual launcher. Overrides apply to one launch only.
struct LaunchOptions {
    static let gameSpaceKey = "RequestGameSpace"
    static let lowLatencyKey = "ShorterMetalQueue"
    static let inputPacingKey = "DXMTInputPacing"
    static let smoothTimingKey = "DXMTAdaptivePresentation"
    static let stableDetailKey = "DXMTStableDetail"
    static let reuseStagesKey = "DXMTReuseStages"
    static let parallelStagesKey = "DXMTParallelStages"
    static let metal3Key = "UseMetal3"
    static let recordTimingsKey = "RecordFrameTimings"

    private static let options: Set<String> = [
        "--trace", "--compatibility", "--game-space", "--windowed",
        "--metal3", "--metal4", "--queue-2", "--standard-queue"
    ]

    static func accepts(_ flags: Set<String>) -> Bool {
        flags.isSubset(of: options) && !flags.isSuperset(of: ["--metal3", "--metal4"]) &&
            !flags.isSuperset(of: ["--queue-2", "--standard-queue"])
    }

    let trace, conservative, gameSpace, twoSlots, inputPacing, metal3: Bool
    private let reuseStages, parallelStages, stableDetail, smoothTiming: Bool

    init(_ flags: Set<String>, shift: Bool, defaults: UserDefaults = .standard) {
        conservative = shift || flags.contains("--compatibility")
        trace = flags.contains("--trace") || defaults.bool(forKey: Self.recordTimingsKey)
        gameSpace = !conservative && !flags.contains("--windowed") &&
            (flags.contains("--game-space") || defaults.bool(forKey: Self.gameSpaceKey))
        twoSlots = !conservative && !flags.contains("--standard-queue") &&
            (flags.contains("--queue-2") || defaults.bool(forKey: Self.lowLatencyKey))
        inputPacing = twoSlots && defaults.bool(forKey: Self.inputPacingKey)
        smoothTiming = inputPacing && defaults.bool(forKey: Self.smoothTimingKey)
        stableDetail = !conservative && defaults.bool(forKey: Self.stableDetailKey)
        reuseStages = !conservative && defaults.bool(forKey: Self.reuseStagesKey)
        parallelStages = !conservative && defaults.bool(forKey: Self.parallelStagesKey)
        metal3 = conservative || flags.contains("--metal3") ||
            (!flags.contains("--metal4") && defaults.bool(forKey: Self.metal3Key))
    }

    /// Apply only to the DX12 game. Never pass these switches to the prefix or helper apps.
    func dxmtExperiments(grid: Bool, supportsTuning: Bool) -> [String: String] {
        var result: [String: String] = [:]
        if grid && inputPacing { result["DXMT_LAB_INPUT_PACING"] = "1" }
        guard supportsTuning else { return result }
        if reuseStages { result["DXMT_LAB_STAGE_CACHE"] = "reuse" }
        if parallelStages { result["DXMT_LAB_PARALLEL_STAGES"] = "1" }
        if grid && stableDetail { result["DXMT_LAB_STABLE"] = "1" }
        if grid && smoothTiming { result["DXMT_LAB_DIRECT_PRESENT"] = "adaptive" }
        return result
    }

    func useMetal4(supported: Bool, systemVersion: Int = ProcessInfo.processInfo.operatingSystemVersion.majorVersion) -> Bool {
        supported && systemVersion >= 27 && !metal3
    }
}
