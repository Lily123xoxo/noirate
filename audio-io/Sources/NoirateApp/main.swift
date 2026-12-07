// Noirate.app: the menu bar shell around AppCore. See "Starting by itself" in DESIGN.md.
//
// No window and no Dock icon (LSUIElement, and the accessory policy). It watches
// Discord, runs `noirate live` while it should, and shows what is happening in one menu
// line. What it runs is `ToolCommand`'s choice: `.venv/bin/noirate` in the repository
// named in Info.plist, or, with no repository named, the Python inside this app. The rules for when are all in AppCore's Supervisor;
// this file only connects them to AppKit, processes and files. Everything runs on the
// main thread except the log, which has its own queue.
//
// Microphone and system audio permission: macOS gives a child process the permissions
// of the app that started it, so `noirate-io` (started by Python, started by this app)
// asks as Noirate, with the usage sentences in this app's Info.plist.

import AppCore
import AppKit
import ServiceManagement

/// The real clock: monotonic time, timers on the main queue.
final class MainQueueScheduler: Scheduler {
    private struct Work: Cancellable {
        let item: DispatchWorkItem
        func cancel() { item.cancel() }
    }

    var now: Double { ProcessInfo.processInfo.systemUptime }

    func schedule(after seconds: Double, _ action: @escaping () -> Void) -> Cancellable {
        let item = DispatchWorkItem(block: action)
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: item)
        return Work(item: item)
    }
}

/// Writes app.log from its own queue: the child's output arrives on other threads.
final class AppLog {
    private let queue = DispatchQueue(label: "local.noirate.app.log")
    private let file: LogFile?

    init(url: URL?) { file = url.map { LogFile(url: $0) } }

    func line(_ text: String) {
        let date = Date()
        queue.async { self.file?.appendLine(text, at: date) }
    }

    func output(_ data: Data) {
        queue.async { self.file?.append(data) }
    }

    /// Waits for everything queued to be written, before the app ends.
    func flush() { queue.sync {} }
}

/// Runs a tool command with the small environment, output to the log.
func makeProcess(_ command: ToolCommand, arguments: [String], log: AppLog) -> Process {
    let process = Process()
    process.executableURL = command.executable
    process.arguments = command.arguments(arguments)
    // Standalone, this is the data folder, which does not exist before the first run.
    try? FileManager.default.createDirectory(
        at: command.workingDirectory, withIntermediateDirectories: true)
    process.currentDirectoryURL = command.workingDirectory
    process.environment = command.environment(
        home: NSHomeDirectory(), tmpdir: ProcessInfo.processInfo.environment["TMPDIR"])
    process.standardInput = FileHandle.nullDevice
    let pipe = Pipe()
    process.standardOutput = pipe
    process.standardError = pipe
    pipe.fileHandleForReading.readabilityHandler = { handle in
        let data = handle.availableData
        if data.isEmpty {
            handle.readabilityHandler = nil  // the child and everything it started are done
        } else {
            log.output(data)
        }
    }
    return process
}

/// The exit code a shell would show: 128 + the signal when a signal ended it.
func exitCode(of process: Process) -> Int32 {
    process.terminationReason == .uncaughtSignal
        ? 128 + process.terminationStatus : process.terminationStatus
}

/// `noirate live` as a child process.
final class LiveProcess: Tool {
    static let grace: Double = 5  // seconds between asking it to stop and forcing it

    private let command: ToolCommand
    private let log: AppLog
    private var process: Process?
    var onExit: ((Int32) -> Void)?

    init(command: ToolCommand, log: AppLog) {
        self.command = command
        self.log = log
    }

    var isRunning: Bool { process?.isRunning ?? false }

    func start() throws {
        guard FileManager.default.isExecutableFile(atPath: command.executable.path) else {
            throw command.missingExecutable
        }
        let process = makeProcess(command, arguments: ToolCommand.liveArguments, log: log)
        process.terminationHandler = { [weak self] ended in
            let code = exitCode(of: ended)
            DispatchQueue.main.async {
                guard let self, self.process === ended else { return }
                self.process = nil
                self.onExit?(code)
            }
        }
        try process.run()
        self.process = process
    }

    /// SIGINT, which `live` treats like Ctrl-C: it finishes the session and saves what it
    /// was saving. SIGKILL only if it is still there after the grace period.
    func stop() {
        guard let process, process.isRunning else { return }
        process.interrupt()
        DispatchQueue.main.asyncAfter(deadline: .now() + LiveProcess.grace) { [weak self] in
            guard let self, self.process === process, process.isRunning else { return }
            self.log.line("noirate live did not stop within \(Int(LiveProcess.grace)) s; forcing it.")
            kill(process.processIdentifier, SIGKILL)
        }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    static let onlyWhileDiscordKey = "OnlyWhileDiscordIsOpen"

    private let defaults = UserDefaults.standard
    private var statusItem: NSStatusItem!
    private let statusLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    private let markItem = NSMenuItem(
        title: "Save the last minute as a problem", action: #selector(markProblem), keyEquivalent: "")
    private let discordItem = NSMenuItem(
        title: "Only while Discord is open", action: #selector(toggleDiscordSwitch), keyEquivalent: "")
    // "Voice over music": the profiles, with a tick on the one settings.json names.
    private let profileItem = NSMenuItem(title: Profiles.menuTitle, action: nil, keyEquivalent: "")
    private var profileItems: [NSMenuItem] = []
    // Shown only while the tool reports that BlackHole is not installed.
    private let blackHoleItem = NSMenuItem(
        title: "Get BlackHole\u{2026}", action: #selector(getBlackHole), keyEquivalent: "")

    private var command: ToolCommand?
    private var log = AppLog(url: nil)
    private var live: LiveProcess?
    private var supervisor: Supervisor?
    private var setupProblem: String?  // when there is nothing it can run
    private var loginNote: String?  // when it could not be set to open at login
    private var markNote: String?  // the result of the last "Save the last minute"
    private var profileNote: String?  // when switching profile did not work
    // The profile settings.json names, read with savesClips; nil for a file the tool
    // would refuse, which ticks none.
    private var currentProfile: String? = Profiles.standard
    private var switchingProfile = false  // `profile <name>` is running
    // Whether data/settings.json turns saving sound on. Read at launch and each time the
    // menu opens; nothing in the app changes it. Off: "Save the last minute" is hidden.
    private var savesClips = false
    private var quitWhenStopped = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        defaults.register(defaults: [AppDelegate.onlyWhileDiscordKey: true])
        buildMenu()

        switch ToolCommand.from(
            infoValue: Bundle.main.object(forInfoDictionaryKey: ToolCommand.repoKey),
            app: Bundle.main.bundleURL, home: NSHomeDirectory(),
            directoryExists: { path in
                var isFolder: ObjCBool = false
                return FileManager.default.fileExists(atPath: path, isDirectory: &isFolder)
                    && isFolder.boolValue
            })
        {
        case .failure(let problem):
            setupProblem = problem.sentence
            NSLog("Noirate: %@", problem.sentence)
            refresh()
            return
        case .success(let found):
            command = found
            log = AppLog(url: found.logFile)
        }
        if let repo = command!.repo {
            log.line("Noirate opened. Repo: \(repo.path).")
        } else {
            log.line("Noirate opened, standalone. Data: \(command!.dataFolder.path).")
        }
        readSettings()
        registerAtLogin()

        let live = LiveProcess(command: command!, log: log)
        let supervisor = Supervisor(
            tool: live, scheduler: MainQueueScheduler(),
            onlyWhileDiscordIsOpen: defaults.bool(forKey: AppDelegate.onlyWhileDiscordKey))
        live.onExit = { [weak self] code in
            self?.supervisor?.toolExited(code: code)
            self?.quitIfStopped()
        }
        supervisor.onLog = { [weak self] in self?.log.line($0) }
        supervisor.onStatus = { [weak self] _ in
            self?.markNote = nil
            self?.profileNote = nil
            self?.refresh()
        }
        self.live = live
        self.supervisor = supervisor

        let center = NSWorkspace.shared.notificationCenter
        center.addObserver(
            self, selector: #selector(appsChanged(_:)),
            name: NSWorkspace.didLaunchApplicationNotification, object: nil)
        center.addObserver(
            self, selector: #selector(appsChanged(_:)),
            name: NSWorkspace.didTerminateApplicationNotification, object: nil)
        supervisor.discordChanged(isOpen: discordIsOpen(ignoring: nil))
        refresh()
    }

    // MARK: - Discord

    @objc private func appsChanged(_ notification: Notification) {
        let app = notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
        guard Discord.isDiscord(bundleIdentifier: app?.bundleIdentifier) else { return }
        let ended = notification.name == NSWorkspace.didTerminateApplicationNotification ? app : nil
        supervisor?.discordChanged(isOpen: discordIsOpen(ignoring: ended))
    }

    /// Looks at everything running rather than trusting one notification, so two Discord
    /// builds open at once are handled. `ignoring` is one that just quit, which may still
    /// be listed while its notification is delivered.
    private func discordIsOpen(ignoring ended: NSRunningApplication?) -> Bool {
        NSWorkspace.shared.runningApplications.contains { app in
            Discord.isDiscord(bundleIdentifier: app.bundleIdentifier) && !app.isTerminated
                && app.processIdentifier != ended?.processIdentifier
        }
    }

    // MARK: - Login item

    /// Opens at login through SMAppService. Only registers when it never has been, so a
    /// switch-off in System Settings > General > Login Items is left alone.
    private func registerAtLogin() {
        let service = SMAppService.mainApp
        switch service.status {
        case .enabled:
            return
        case .requiresApproval:
            log.line("Opening at login is switched off in System Settings > General > Login Items.")
            return
        default:
            break
        }
        do {
            try service.register()
            log.line("Set to open at login.")
        } catch {
            loginNote = "It could not be set to open at login: \(error.localizedDescription)"
            log.line(loginNote!)
        }
        refresh()
    }

    // MARK: - Menu

    private func buildMenu() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.delegate = self
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        menu.addItem(.separator())
        blackHoleItem.target = self
        menu.addItem(blackHoleItem)
        markItem.target = self
        menu.addItem(markItem)
        let profiles = NSMenu(title: Profiles.menuTitle)
        profiles.autoenablesItems = false
        for profile in Profiles.all {
            let item = NSMenuItem(
                title: profile.title, action: #selector(chooseProfile(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = profile.name
            profiles.addItem(item)
            profileItems.append(item)
        }
        profileItem.submenu = profiles
        menu.addItem(profileItem)
        discordItem.target = self
        menu.addItem(discordItem)
        menu.addItem(.separator())
        let quit = NSMenuItem(title: "Quit", action: #selector(quit), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
        statusItem.menu = menu
    }

    func menuWillOpen(_ menu: NSMenu) {
        readSettings()
        refresh()
    }

    /// Only reads the file. A missing one means saving sound is off and the standard
    /// profile; an unreadable one, or one the tool would refuse, saving off and no tick.
    private func readSettings() {
        let contents = command.flatMap { LocalSettings.read(at: $0.settingsFile) }
        savesClips = contents?.savesClips ?? false
        currentProfile = command == nil ? nil : contents?.profile
    }

    private func refresh() {
        let status = supervisor?.status
        let logName = command?.logShownAs(home: NSHomeDirectory()) ?? "app.log"
        var text = setupProblem ?? (status ?? .idle).text(log: logName)
        if let markNote { text += " " + markNote }
        if let profileNote { text += " " + profileNote }
        if let loginNote { text += " " + loginNote }
        statusLine.title = text
        statusLine.toolTip = text

        let symbol: String
        switch (setupProblem, status) {
        case (.some, _), (_, .failed?), (_, .blackHoleMissing?): symbol = "exclamationmark.triangle"
        case (_, .running?): symbol = "waveform"
        case (_, .restarting?), (_, .stopping?), (_, .restartingNow?): symbol = "arrow.clockwise"
        case (_, .waitingForOtherCopy?): symbol = "pause.circle"
        default: symbol = "waveform.slash"
        }
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: "Noirate: \(text)")
        image?.isTemplate = true
        statusItem.button?.image = image
        statusItem.button?.toolTip = "Noirate: \(text)"

        if case .blackHoleMissing? = status {
            blackHoleItem.isHidden = false
        } else {
            blackHoleItem.isHidden = true
        }
        markItem.isHidden = !savesClips
        markItem.isEnabled = savesClips && status == .running
        profileItem.isEnabled = supervisor != nil
        for (item, entry) in zip(profileItems, Profiles.menuItems(current: currentProfile)) {
            item.state = entry.ticked ? .on : .off
            item.isEnabled = supervisor != nil && !switchingProfile
        }
        discordItem.isEnabled = supervisor != nil
        discordItem.state = defaults.bool(forKey: AppDelegate.onlyWhileDiscordKey) ? .on : .off
    }

    @objc private func toggleDiscordSwitch() {
        let on = !defaults.bool(forKey: AppDelegate.onlyWhileDiscordKey)
        defaults.set(on, forKey: AppDelegate.onlyWhileDiscordKey)
        supervisor?.setOnlyWhileDiscordIsOpen(on)
        refresh()
    }

    /// Runs `noirate mark`, which asks the running `live` to save its last minute.
    /// Only offered while the settings file turns saving sound on.
    @objc private func markProblem() {
        guard let command, savesClips else { return }
        let process = makeProcess(command, arguments: ToolCommand.markArguments, log: log)
        let logName = command.logShownAs(home: NSHomeDirectory())
        process.terminationHandler = { [weak self] ended in
            let code = exitCode(of: ended)
            DispatchQueue.main.async {
                guard let self else { return }
                self.markNote =
                    code == 0
                    ? "Saved the last minute as a problem take."
                    : "Saving the last minute did not work (see \(logName))."
                self.refresh()
            }
        }
        log.line("Saving the last minute as a problem.")
        do {
            try process.run()
        } catch {
            markNote = "Saving the last minute did not work: \(error.localizedDescription)"
            log.line(markNote!)
            refresh()
        }
    }

    /// Runs `profile <name> --leave-running`, which writes the choice into settings.json,
    /// then has the supervisor start the tool again at once so it runs the new profile.
    @objc private func chooseProfile(_ sender: NSMenuItem) {
        guard let command, let name = sender.representedObject as? String,
            let profile = Profiles.named(name), !switchingProfile,
            Profiles.needsSwitch(to: name, current: currentProfile)
        else { return }
        let process = makeProcess(command, arguments: ToolCommand.profileArguments(name), log: log)
        let logName = command.logShownAs(home: NSHomeDirectory())
        process.terminationHandler = { [weak self] ended in
            let code = exitCode(of: ended)
            DispatchQueue.main.async {
                guard let self else { return }
                self.switchingProfile = false
                self.readSettings()
                if code == 0 {
                    self.profileNote = nil
                    self.supervisor?.restart()
                } else {
                    self.profileNote = Profiles.failedNote(profile, log: logName)
                }
                self.refresh()
            }
        }
        log.line("Switching to the \(name) profile.")
        switchingProfile = true
        do {
            try process.run()
        } catch {
            switchingProfile = false
            profileNote = "\(Profiles.failedNote(profile, log: logName)) \(error.localizedDescription)"
            log.line(profileNote!)
        }
        refresh()
    }

    /// Opens BlackHole's download page in the browser. Installing it is the person's step.
    @objc private func getBlackHole() {
        NSWorkspace.shared.open(BlackHole.downloadPage)
    }

    @objc private func quit() { NSApp.terminate(nil) }

    // MARK: - Quitting

    /// Quit from the menu, logout or shutdown: stop `live` cleanly first, then quit.
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let supervisor else { return .terminateNow }
        supervisor.quit()
        if !supervisor.toolIsRunning {
            log.line("Noirate quit.")
            log.flush()
            return .terminateNow
        }
        quitWhenStopped = true
        return .terminateLater
    }

    private func quitIfStopped() {
        guard quitWhenStopped, supervisor?.toolIsRunning == false else { return }
        quitWhenStopped = false
        log.line("Noirate quit.")
        log.flush()
        NSApp.reply(toApplicationShouldTerminate: true)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
