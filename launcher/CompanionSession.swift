import Foundation

// A one-shot session. Reopening an app or returning from settings cannot
// accidentally launch the scripts again. No work runs on the frame path.
@MainActor
final class CompanionSession {
    private var started = false
    private var approved: [ScriptChoice] = []
    var hasPendingTools: Bool { !approved.isEmpty }
    func skipPendingTools() { approved.removeAll() }

    func prepare(_ library: ScriptLibrary, note: (String) -> Void) {
        do { approved = try library.load().filter(\.enabled) }
        catch { note("Companion choices unavailable. Optional tools will stay off.") }
    }
    private var children: [Process] = []

    func start(_ library: ScriptLibrary, game: WineClient, note: (String) -> Void,
               run: (ScriptLibrary.Launch) throws -> Process) {
        guard !started, game.isRunning else { return }
        started = true
        guard hasPendingTools else { return }
        for command in library.launches(approved: approved, note) {
            guard game.isRunning else { return }
            let key = command.id.uuidString.prefix(8)
            do {
                let child = try run(command)
                children.append(child)
                note("Started companion \(key).")
            } catch { note("Companion \(key) could not start. Check its runtime and script.") }
        }
    }

    // A script can reload under a new PID after the original interpreter exits.
    var launchedTools: Bool { !children.isEmpty }
}
