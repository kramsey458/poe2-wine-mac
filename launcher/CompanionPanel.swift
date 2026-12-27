import AppKit
import SwiftUI
import UniformTypeIdentifiers

@MainActor
final class CompanionControls: NSObject, NSWindowDelegate, NSMenuDelegate, NSMenuItemValidation {
    let library: ScriptLibrary
    private let title: String
    private let required: String
    private var item: NSStatusItem?
    private var panel: NSWindow?
    private var response: CheckedContinuation<Bool, Never>?
    private var play = false
    private var model: CompanionView.Model?

    init(root: URL, title: String, required: String, reservedScripts: Set<String> = []) {
        self.library = ScriptLibrary(root: root, reservedScripts: reservedScripts)
        self.title = title
        self.required = required
    }

    enum Renderer { case apple, dxmt, dxmtGrid }

    func installMenu(renderer: Renderer = .apple, supportsTuning: Bool = false) {
        guard item == nil else { return }
        let icon = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        let button = NSImage(systemSymbolName: "gamecontroller", accessibilityDescription: title)
        button?.isTemplate = true
        icon.button?.image = button
        icon.button?.toolTip = title
        let menu = NSMenu()
        menu.addItem(withTitle: title, action: nil, keyEquivalent: "").isEnabled = false
        menu.addItem(withTitle: "Companions…", action: #selector(show), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Open logs", action: #selector(logs), keyEquivalent: "").target = self
        menu.addItem(.separator())
        menu.addItem(.sectionHeader(title: "Next game launch"))
        func option(_ name: String, key: String, tip: String, in destination: NSMenu? = nil) {
            let entry = (destination ?? menu).addItem(withTitle: name, action: #selector(toggleOption(_:)), keyEquivalent: "")
            entry.target = self
            entry.representedObject = key
            entry.state = UserDefaults.standard.bool(forKey: key) ? .on : .off
            entry.toolTip = tip
        }
        option("Request Full Screen & Game Mode", key: LaunchOptions.gameSpaceKey,
               tip: "Request a full-screen Space at each launch. macOS decides whether to enable Game Mode. Hold Shift at launch to skip once.")
        option("Shorter Metal Queue", key: LaunchOptions.lowLatencyKey,
               tip: "Request two Metal drawables. This can reduce the time frames spend in the queue, but may lower FPS.")
        if renderer == .dxmtGrid {
            option("Reduce Input Delay (Experimental)", key: LaunchOptions.inputPacingKey,
                   tip: "Requires Shorter Metal Queue. Wait briefly before the game starts another frame. Turn off if motion feels uneven.")
        }
        if renderer != .apple && supportsTuning {
            let experiments = NSMenu()
            let parent = menu.addItem(withTitle: "DXMT Experiments", action: nil, keyEquivalent: "")
            parent.submenu = experiments
            option("Reuse Compiled Shaders", key: LaunchOptions.reuseStagesKey,
                   tip: "Reuse matching vertex and pixel functions during this session. New combinations may cost more to compile.", in: experiments)
            option("Compile Shaders in Parallel", key: LaunchOptions.parallelStagesKey,
                   tip: "Use up to one extra CPU thread for new shader pairs. Turn this off if loading becomes uneven.", in: experiments)
            if renderer == .dxmtGrid {
                option("Steadier Fine Detail", key: LaunchOptions.stableDetailKey,
                       tip: "Reduce shimmer along fine edges. Some details can look softer.", in: experiments)
                option("Smooth Frame Timing", key: LaunchOptions.smoothTimingKey,
                       tip: "Requires Shorter Metal Queue and Reduce Input Delay. Align presentation to the display. Input may feel older.", in: experiments)
            }
        }
        if renderer == .apple && ProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 27 {
            option("Use Metal 3 for DX12", key: LaunchOptions.metal3Key,
                   tip: "Keep DirectX 12 and the installed toolkit. Clear this choice to request Metal 4 where supported.")
        }
        option("Record Frame Timings", key: LaunchOptions.recordTimingsKey,
               tip: "Save Metal display timings to Game.log. Reopen this menu to see the latest measurements.")
        menu.delegate = self
        icon.menu = menu
        item = icon
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        guard menu.propertiesToUpdate.contains(.propertyItemTitle), let heading = menu.items.first else { return }
        let summary = PresentationSummary.read(library.root.appendingPathComponent("Logs/Game.log"))
        heading.subtitle = summary.map { "Last measured · \($0.menuTitle)" }
        heading.toolTip = summary?.logLine
    }

    func validateMenuItem(_ entry: NSMenuItem) -> Bool {
        guard let key = entry.representedObject as? String,
              key == LaunchOptions.inputPacingKey || key == LaunchOptions.smoothTimingKey else { return true }
        let prefs = UserDefaults.standard
        let available = prefs.bool(forKey: LaunchOptions.lowLatencyKey) &&
            (key == LaunchOptions.inputPacingKey || prefs.bool(forKey: LaunchOptions.inputPacingKey))
        entry.state = available && prefs.bool(forKey: key) ? .on : .off
        return available
    }

    @objc private func toggleOption(_ sender: NSMenuItem) {
        guard let key = sender.representedObject as? String else { return }
        let enabled = !UserDefaults.standard.bool(forKey: key)
        UserDefaults.standard.set(enabled, forKey: key)
        sender.state = enabled ? .on : .off
    }

    @objc private func logs() {
        NSWorkspace.shared.open(library.root.appendingPathComponent("Logs"))
    }

    func beforeLaunch() async -> Bool {
        guard response == nil else { return false }
        panel?.close()
        return await withCheckedContinuation { answer in
            response = answer
            show()
        }
    }

    @objc func show() {
        if panel == nil {
            let state = CompanionView.Model()
            model = state
            let settings = CompanionView(library: library, required: required, idle: response != nil, model: state) { [weak self] play in
                self?.play = play
                self?.panel?.close()
            }
            let window = NSWindow(contentViewController: NSHostingController(rootView: settings))
            window.title = title
            window.styleMask = [.titled, .closable, .miniaturizable]
            window.isReleasedWhenClosed = false
            window.delegate = self
            window.center()
            panel = window
        }
        NSApp.activate()
        panel?.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        model?.download?.cancel()
        model = nil
        let answer = response
        response = nil
        panel = nil
        answer?.resume(returning: play)
        play = false
    }
}

private struct CompanionView: View {
    let library: ScriptLibrary
    let required: String
    let idle: Bool
    @MainActor final class Model: ObservableObject {
        var download: Task<Void, Never>?
        @Published var rows: [ScriptChoice] = []
        @Published var problems: [UUID: String] = [:]
        @Published var runtime = ScriptRuntime.current
        @Published var busy = false
        @Published var problem: String?
        @Published var locked = false
    }
    @ObservedObject var model: Model
    let done: (Bool) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Image(systemName: "square.stack.3d.up.fill").font(.title2).foregroundStyle(.tint)
                Text("Companions").font(.title.bold())
                Spacer()
                Text("AutoHotkey · 64-bit").font(.callout).foregroundStyle(.secondary)
            }
            Label(required, systemImage: "checkmark.circle.fill").font(.headline)
            Text(idle ? "Choose extra scripts to start when the game is ready." :
                 "Changes will apply the next time you start the game.")
                .foregroundStyle(.secondary)
            ScrollView {
                if model.rows.isEmpty {
                    VStack(spacing: 9) {
                        Image(systemName: "doc.badge.plus").font(.largeTitle)
                        Text("No extra scripts").font(.headline)
                        Text("You can play without adding anything.").foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, minHeight: 176)
                } else {
                    VStack(spacing: 0) {
                        ForEach(model.rows) { row in
                            entry(row).padding(.horizontal, 14).padding(.vertical, 10)
                            if row.id != model.rows.last?.id { Divider() }
                        }
                    }
                }
            }.frame(height: 186)
             .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 12))
            HStack {
                Picker("Version", selection: $model.runtime) {
                    ForEach(ScriptRuntime.allCases) { item in
                        Text(item.label).tag(item)
                    }
                }.pickerStyle(.segmented).fixedSize()
                Spacer()
                if model.busy { ProgressView().controlSize(.small) }
                Button("Add script…", systemImage: "plus") { add() }
            }.disabled(model.locked || model.busy)
            Text("Only add tools you trust. Scripts and their included files can access files on your Mac. Review the tool and the game's rules before using it.")
                .fixedSize(horizontal: false, vertical: true).font(.callout).foregroundStyle(.secondary)
            if let error = model.problem {
                HStack {
                    Text(error).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
                    if model.locked {
                        Button("Back up & reset") {
                            do {
                                try library.archiveUnreadableSettings()
                                model.rows = try library.load()
                                model.locked = false
                                model.problem = nil
                                refresh()
                            } catch { model.problem = error.localizedDescription }
                        }
                    }
                }
            }
            Divider()
            HStack {
                Text("Hold Option at launch to return here.").font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button(idle ? "Close" : "Done") { done(false) }.keyboardShortcut(.cancelAction)
                if idle { Button("Launch game") { done(true) }.keyboardShortcut(.defaultAction).buttonStyle(.borderedProminent) }
            }.disabled(model.busy)
        }
        .padding(22).frame(width: 556).tint(.teal)
        .onAppear {
            do { model.rows = try library.load(); refresh() }
            catch { model.problem = error.localizedDescription; model.locked = true }
        }
    }

    private func entry(_ row: ScriptChoice) -> some View {
        HStack(spacing: 10) {
            Image(systemName: model.problems[row.id] == nil ? "doc.text" : "exclamationmark.triangle")
            VStack(alignment: .leading, spacing: 3) {
                Text(row.name).fontWeight(.medium).lineLimit(1).truncationMode(.middle).help(row.path)
                Text("AutoHotkey \(row.runtime.label)  ·  " + (model.problems[row.id] ?? row.file.deletingLastPathComponent().lastPathComponent))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer()
            if model.problems[row.id] != nil {
                Button("Review") { review(row.file) }.controlSize(.small)
            }
            Toggle("Start \(row.name)", isOn: Binding(get: { row.enabled }, set: { enabled in
                var next = model.rows
                if let index = next.firstIndex(where: { $0.id == row.id }) {
                    next[index].enabled = enabled
                    persist(next)
                }
            })).labelsHidden().toggleStyle(.switch).controlSize(.small)
            Button("Remove", systemImage: "minus.circle") { persist(model.rows.filter { $0.id != row.id }) }
                .labelStyle(.iconOnly).buttonStyle(.plain).help("Remove from startup. Keep all files.")
        }.disabled(model.locked || model.busy)
    }

    private func refresh() {
        model.problems = Dictionary(uniqueKeysWithValues: model.rows.compactMap { row in
            library.issue(row).map { (row.id, $0) }
        })
    }

    private func persist(_ next: [ScriptChoice]) {
        do {
            guard try library.load() == model.rows else {
                model.rows = try library.load()
                refresh()
                throw CompanionError("Settings changed elsewhere. Check the list and retry.")
            }
            try library.save(next)
            model.rows = next
            model.problem = nil
            refresh()
        }
        catch { model.problem = error.localizedDescription }
    }

    private func add() {
        let panel = NSOpenPanel()
        panel.title = "Select an AutoHotkey \(model.runtime.label) entry script"
        panel.prompt = "Review"
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        if let type = UTType(filenameExtension: "ahk") { panel.allowedContentTypes = [type] }
        guard panel.runModal() == .OK, let file = panel.url else { return }
        review(file)
    }

    private func review(_ file: URL) {
        let previous = model.rows.first { $0.path == file.standardizedFileURL.resolvingSymlinksInPath().path }
        let choice: ScriptChoice
        do { choice = try library.choose(file, runtime: model.runtime, replacing: previous) }
        catch { model.problem = error.localizedDescription; return }

        let missing = choice.runtime.verified(in: library.drive) == nil
        let alert = NSAlert()
        alert.messageText = choice.enabled ? "Start \(choice.name) with the game?" : "Update \(choice.name) and leave it disabled?"
        alert.informativeText = "\(choice.path)\n\nAutoHotkey \(choice.runtime.rawValue) · 64-bit\n" +
            (missing ? "Download and verify the interpreter from its official GitHub release. " : "") +
            "Only approve scripts and dependencies you trust. Wine can access your Mac files."
        alert.addButton(withTitle: missing ? "Install & Save" : "Save Script")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        model.busy = true
        model.download = Task {
            defer { model.busy = false; model.download = nil }
            do {
                if missing { try await choice.runtime.fetch(in: library.drive) }
                try Task.checkCancellation()
                guard library.issue(choice) == nil else { throw CompanionError("The tool changed. Review it again.") }
                var rows = model.rows
                if let index = rows.firstIndex(where: { $0.id == choice.id }) { rows[index] = choice }
                else { rows.append(choice) }
                persist(rows)
            } catch { model.problem = error.localizedDescription }
        }
    }
}
