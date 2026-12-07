// When to start, stop, wait and retry `noirate live`.
//
// Rules are in DESIGN.md under "Starting by itself". Everything that touches the
// outside world comes in through protocols so the rules can be tested with fakes:
// starting and stopping the tool, and the clock. Whether Discord is running, the
// menu switch, the tool exiting and quitting come in as calls. Everything here is
// called on one thread (the app's main thread); nothing is locked.

import Foundation

/// What the menu shows on its first line.
public enum Status: Equatable {
    case idle  // the switch is on and Discord is closed, or the app is quitting
    case running
    case stopping  // asked the tool to stop, waiting for it to exit
    case restartingNow  // asked the tool to stop so it starts again at once, with a change
    case restarting(inSeconds: Int)  // it stopped by itself
    case waitingForOtherCopy(retryInSeconds: Int)  // `live` said another copy holds the lock
    case blackHoleMissing(retryInSeconds: Int)  // `live` found no BlackHole to play to
    case failed(String)  // it could not be started at all; the sentence says why

    /// The status line, as a plain sentence, for a repository copy.
    public var text: String { text(log: "data/app.log") }

    /// The status line, as a plain sentence; `log` is how the log file is named.
    public func text(log: String) -> String {
        switch self {
        case .idle:
            return "Waiting for Discord to open."
        case .running:
            return "Running: cleaning the microphone for Discord."
        case .stopping:
            return "Stopping."
        case .restartingNow:
            return "Starting it again with the new setting."
        case .restarting(let seconds):
            return "It stopped by itself. Starting it again in \(seconds) s (details in \(log))."
        case .waitingForOtherCopy(let seconds):
            return "Another copy is already running, probably in Terminal. Trying again in \(seconds) s."
        case .blackHoleMissing(let seconds):
            return "BlackHole 2ch is not installed, and it is the microphone the call app "
                + "listens to. Install it and restart the Mac. Checking again every \(seconds) s."
        case .failed(let sentence):
            return sentence
        }
    }
}

/// `noirate live` as a child process.
public protocol Tool: AnyObject {
    /// Starts it. Throws, with a sentence as its `localizedDescription`, if it could not
    /// be started at all. Its exit is reported later through `Supervisor.toolExited`,
    /// never from inside this call.
    func start() throws
    /// Asks it to stop cleanly (and forces it if it does not). Its exit is reported
    /// through `Supervisor.toolExited` like any other.
    func stop()
}

/// Something scheduled that can be called off.
public protocol Cancellable {
    func cancel()
}

/// The clock and the timers, injected so tests can move time by hand.
public protocol Scheduler: AnyObject {
    /// Seconds on a clock that only goes forward.
    var now: Double { get }
    /// Runs `action` once, `seconds` from now, on the supervisor's thread.
    func schedule(after seconds: Double, _ action: @escaping () -> Void) -> Cancellable
}

/// Decides when the tool runs. Feed it what happens; it calls `Tool` and reports `Status`.
public final class Supervisor {
    public static let firstWait: Double = 2
    public static let longestWait: Double = 30
    /// A run this long counts as healthy: the next wait goes back to `firstWait`.
    public static let steadyRun: Double = 60
    /// What `noirate live` exits with when another copy holds its pid lock.
    public static let otherCopyExitCode: Int32 = 3
    /// What `noirate live` exits with when it finds no BlackHole device to play to.
    public static let blackHoleMissingExitCode: Int32 = 4
    /// How often to look again while BlackHole is missing. Fixed: installing it takes a
    /// person, and the wait must not have grown long by the time they have.
    public static let blackHoleWait: Double = 30

    /// Called whenever `status` changes.
    public var onStatus: ((Status) -> Void)?
    /// Sentences worth keeping in the app's log.
    public var onLog: ((String) -> Void)?

    public private(set) var status: Status = .idle {
        didSet {
            if status != oldValue { onStatus?(status) }
        }
    }
    public private(set) var onlyWhileDiscordIsOpen: Bool
    public private(set) var discordIsOpen = false

    private enum ToolState: Equatable {
        case stopped
        case running(since: Double)
        case stopping  // we asked it to stop; its exit is not a crash
    }

    private let tool: Tool
    private let scheduler: Scheduler
    private var toolState = ToolState.stopped
    private var quitting = false
    private var pendingStart: Cancellable?
    private var nextWait = Supervisor.firstWait

    public init(tool: Tool, scheduler: Scheduler, onlyWhileDiscordIsOpen: Bool = true) {
        self.tool = tool
        self.scheduler = scheduler
        self.onlyWhileDiscordIsOpen = onlyWhileDiscordIsOpen
    }

    /// True while the child process exists, including while it is being stopped.
    public var toolIsRunning: Bool { toolState != .stopped }

    /// Whether the tool ought to be running now.
    public var shouldRun: Bool { !quitting && (!onlyWhileDiscordIsOpen || discordIsOpen) }

    /// Discord opened or quit. Also call it once at start with what is running then.
    public func discordChanged(isOpen: Bool) {
        if isOpen != discordIsOpen {
            discordIsOpen = isOpen
            log(isOpen ? "Discord is open." : "Discord quit.")
        }
        reconcile()
    }

    /// The menu switch "Only while Discord is open".
    public func setOnlyWhileDiscordIsOpen(_ on: Bool) {
        if on != onlyWhileDiscordIsOpen {
            onlyWhileDiscordIsOpen = on
            log(on ? "Runs only while Discord is open." : "Runs whether Discord is open or not.")
        }
        reconcile()
    }

    /// The tool's process ended with `code` (128 + the signal, if a signal ended it).
    public func toolExited(code: Int32) {
        switch toolState {
        case .stopped:
            return  // not a run of ours
        case .stopping:
            toolState = .stopped
            log("noirate live stopped (exit code \(code)).")
            reconcile()  // starts it again at once if it is wanted again meanwhile
        case .running(let since):
            toolState = .stopped
            let lasted = scheduler.now - since
            if lasted >= Supervisor.steadyRun { nextWait = Supervisor.firstWait }
            guard shouldRun else {
                reconcile()
                return
            }
            if code == Supervisor.blackHoleMissingExitCode {
                let wait = Supervisor.blackHoleWait
                log("BlackHole is not installed. Checking again in \(Int(wait)) s.")
                status = .blackHoleMissing(retryInSeconds: Int(wait))
                scheduleStart(after: wait, growing: false)
                return
            }
            let wait = nextWait
            if code == Supervisor.otherCopyExitCode {
                log("Another copy of noirate live is running. Trying again in \(Int(wait)) s.")
                status = .waitingForOtherCopy(retryInSeconds: Int(wait))
            } else {
                log(
                    "noirate live stopped by itself after \(Int(lasted)) s "
                        + "(exit code \(code)). Starting it again in \(Int(wait)) s.")
                status = .restarting(inSeconds: Int(wait))
            }
            scheduleStart(after: wait)
        }
    }

    /// Starts the tool again at once, so it picks up a change it reads only when it starts
    /// (a new profile). A running tool is asked to stop and started again as soon as it
    /// exits: a stop that was asked for, so not a crash, with no wait and no growing of
    /// the wait after a crash. One waiting to start again (after a crash, another copy,
    /// BlackHole missing) starts now. When it should not be running, or is already
    /// stopping, nothing is done: its next start picks up the change.
    public func restart() {
        guard shouldRun else { return }
        switch toolState {
        case .running:
            toolState = .stopping
            log("Starting noirate live again to pick up a change.")
            status = .restartingNow
            tool.stop()
        case .stopping:
            return  // its exit starts it again
        case .stopped:
            guard let pending = pendingStart else { return }
            pending.cancel()
            pendingStart = nil
            log("Starting noirate live now to pick up a change.")
            launch()
        }
    }

    /// The app is quitting: stop the tool and never start it again.
    public func quit() {
        quitting = true
        log("Quitting.")
        reconcile()
    }

    // MARK: - The rules

    private func reconcile() {
        if shouldRun {
            // While stopping, the exit calls back here and starts it; while a restart is
            // waiting, its timer does.
            if toolState == .stopped && pendingStart == nil { launch() }
            return
        }
        pendingStart?.cancel()
        pendingStart = nil
        nextWait = Supervisor.firstWait
        switch toolState {
        case .running:
            toolState = .stopping
            log("Stopping noirate live.")
            status = .stopping
            tool.stop()
        case .stopping:
            status = .stopping
        case .stopped:
            status = .idle
        }
    }

    private func launch() {
        do {
            try tool.start()
        } catch {
            let wait = nextWait
            let sentence = error.localizedDescription
            log("Could not start noirate live: \(sentence) Trying again in \(Int(wait)) s.")
            status = .failed("\(sentence) Trying again in \(Int(wait)) s.")
            scheduleStart(after: wait)
            return
        }
        toolState = .running(since: scheduler.now)
        log("Started noirate live.")
        status = .running
    }

    private func scheduleStart(after wait: Double, growing: Bool = true) {
        if growing { nextWait = min(nextWait * 2, Supervisor.longestWait) }
        pendingStart = scheduler.schedule(after: wait) { [weak self] in
            guard let self else { return }
            self.pendingStart = nil
            self.reconcile()
        }
    }

    private func log(_ sentence: String) {
        onLog?(sentence)
    }
}
