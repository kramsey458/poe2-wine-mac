import AppKit
import SwiftUI
import UniformTypeIdentifiers

@MainActor
final class CompanionControls: NSObject, NSWindowDelegate {
    let library: ScriptLibrary
    private let title: String
    private let required: String
    private var item: NSStatusItem?
    private var panel: NSWindow?
    private var response: CheckedContinuation<Bool, Never>?
    private var play = false

    init(root: URL, title: String, required: String, builtInGuide: Bool) {
        self.library = ScriptLibrary(root: root, builtInGuide: builtInGuide)
        self.title = title
        self.required = required
    }

    func installMenu() {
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
        icon.menu = menu
        item = icon
    }

    @objc private func logs() {
        NSWorkspace.shared.open(library.root.appendingPathComponent("Logs"))
    }

    func beforeLaunch() async -> Bool {
        await withCheckedContinuation { answer in
            response = answer
            show()
        }
    }

    @objc func show() {
        if panel == nil {
            let settings = CompanionView(library: library, required: required, idle: response != nil) { [weak self] play in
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
    let done: (Bool) -> Void

    private final class Model: ObservableObject {
        @Published var rows: [ScriptChoice] = []
        @Published var problems: [UUID: String] = [:]
        @Published var runtime = ScriptRuntime.current
        @Published var busy = false
        @Published var problem: String?
        @Published var locked = false
    }
    @StateObject private var model = Model()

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
                Text(error).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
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
                Text(model.problems[row.id] ?? "AutoHotkey \(row.runtime.label)  ·  \(row.file.deletingLastPathComponent().lastPathComponent)")
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer()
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
        do { try library.save(next); model.rows = next; model.problem = nil; refresh() }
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
        let choice: ScriptChoice
        do { choice = try library.choose(file, runtime: model.runtime) }
        catch { model.problem = error.localizedDescription; return }

        let missing = model.runtime.verified(in: library.drive) == nil
        let alert = NSAlert()
        alert.messageText = "Start \(choice.name) with the game?"
        alert.informativeText = "\(choice.path)\n\n" +
            (missing ? "Download and verify AutoHotkey \(model.runtime.rawValue) from its official GitHub release. " : "") +
            "Only approve scripts and dependencies you trust. Wine can access your Mac files."
        alert.addButton(withTitle: "Cancel")
        alert.addButton(withTitle: missing ? "Install & Add" : "Add Script")
        guard alert.runModal() == .alertSecondButtonReturn else { return }
        model.busy = true
        Task {
            defer { model.busy = false }
            do {
                if missing { try await choice.runtime.fetch(in: library.drive) }
                guard library.issue(choice) == nil else { throw CompanionError("The tool changed. Review it again.") }
                persist(model.rows.filter { $0.path != choice.path } + [choice])
            } catch { model.problem = error.localizedDescription }
        }
    }
}
