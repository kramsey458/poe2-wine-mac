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
        precondition(!clean.gameSpace && !clean.twoSlots && !clean.trace && !clean.conservative)
        precondition(clean.useMetal4(supported: true, systemVersion: 27))
        precondition(!clean.useMetal4(supported: true, systemVersion: 26))
        precondition(!clean.useMetal4(supported: false, systemVersion: 27))
        for k in [LaunchOptions.gameSpaceKey, LaunchOptions.lowLatencyKey, LaunchOptions.metal3Key] {
            prefs.set(true, forKey: k)
        }
        let saved = resolve()
        precondition(saved.gameSpace && saved.twoSlots && !saved.useMetal4(supported: true, systemVersion: 27))
        let once = resolve(["--windowed", "--standard-queue", "--metal4", "--trace"])
        precondition(!once.gameSpace && !once.twoSlots && once.trace && once.useMetal4(supported: true, systemVersion: 27))
        for safe in [resolve(["--game-space", "--queue-2", "--metal4"], shift: true),
                     resolve(["--compatibility", "--metal4", "--trace"])] {
            precondition(safe.conservative && !safe.gameSpace && !safe.twoSlots && !safe.useMetal4(supported: true, systemVersion: 27))
        }
        precondition(!resolve().trace && resolve().gameSpace && resolve().twoSlots && resolve().metal3)
        precondition(!LaunchOptions.accepts(["--metal3", "--metal4"]))
        precondition(!LaunchOptions.accepts(["--standard-queue", "--queue-2"]))
        precondition(!LaunchOptions.accepts(["--unknown"]))
        print("Backend, queue, display, trace and one-launch overrides passed.")
    }
}
