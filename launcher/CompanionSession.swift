import Foundation

// A one-shot session. Reopening an app or returning from settings cannot
// accidentally launch the scripts again. No work runs on the frame path.
@MainActor
final class CompanionSession {
    private var started = false
    private var children: [Process] = []

    func start(_ library: ScriptLibrary, game: Process, note: (String) -> Void,
               run: (ScriptLibrary.Launch) throws -> Process) {
        guard !started, game.isRunning else { return }
        started = true
        for command in library.launches(note) {
            guard game.isRunning else { return }
            let key = command.id.uuidString.prefix(8)
            do {
                let child = try run(command)
                children.append(child)
                note("Started companion \(key).")
            } catch { note("Companion \(key) could not start. Check its runtime and script.") }
        }
    }

    var activeCount: Int { children.filter(\.isRunning).count }
}
