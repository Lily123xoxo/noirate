import XCTest

@testable import AppCore

/// Time moved by hand. Timers fire, in order, when `advance` passes them.
final class FakeScheduler: Scheduler {
    private final class Timer: Cancellable {
        let at: Double
        let action: () -> Void
        var cancelled = false
        init(at: Double, action: @escaping () -> Void) {
            self.at = at
            self.action = action
        }
        func cancel() { cancelled = true }
    }

    private(set) var now: Double = 1000
    private var timers: [Timer] = []

    func schedule(after seconds: Double, _ action: @escaping () -> Void) -> Cancellable {
        let timer = Timer(at: now + seconds, action: action)
        timers.append(timer)
        return timer
    }

    /// Seconds until the next timer that has not been called off, if any.
    var nextIn: Double? {
        timers.filter { !$0.cancelled }.map { $0.at - now }.min()
    }

    func advance(by seconds: Double) {
        let end = now + seconds
        while let next = timers.filter({ !$0.cancelled && $0.at <= end }).min(by: { $0.at < $1.at }) {
            timers.removeAll { $0 === next }
            now = next.at
            next.action()
        }
        timers.removeAll { $0.cancelled }
        now = end
    }
}

/// `noirate live`, counted. Its exits are delivered by the test.
final class FakeTool: Tool {
    struct Refused: LocalizedError {
        var errorDescription: String? { "It is not there." }
    }

    var starts = 0
    var stops = 0
    var refuse = false

    func start() throws {
        if refuse { throw Refused() }
        starts += 1
    }

    func stop() { stops += 1 }
}

final class SupervisorTests: XCTestCase {
    var clock: FakeScheduler!
    var tool: FakeTool!
    var supervisor: Supervisor!
    var statuses: [Status] = []

    override func setUp() {
        clock = FakeScheduler()
        tool = FakeTool()
        supervisor = Supervisor(tool: tool, scheduler: clock)
        statuses = []
        supervisor.onStatus = { [unowned self] in self.statuses.append($0) }
    }

    /// Discord open and the tool running, as after a normal start.
    func running() {
        supervisor.discordChanged(isOpen: true)
        XCTAssertEqual(tool.starts, 1)
        XCTAssertEqual(supervisor.status, .running)
    }

    // MARK: - Discord

    func testIdleWhileDiscordIsClosed() {
        supervisor.discordChanged(isOpen: false)
        XCTAssertEqual(tool.starts, 0)
        XCTAssertEqual(supervisor.status, .idle)
    }

    func testStartsWhenDiscordOpensAndStopsWhenItQuits() {
        running()
        supervisor.discordChanged(isOpen: true)  // told twice: still one run
        XCTAssertEqual(tool.starts, 1)

        supervisor.discordChanged(isOpen: false)
        XCTAssertEqual(tool.stops, 1)
        XCTAssertEqual(supervisor.status, .stopping)
        XCTAssertTrue(supervisor.toolIsRunning)

        supervisor.toolExited(code: 0)
        XCTAssertEqual(supervisor.status, .idle)
        XCTAssertFalse(supervisor.toolIsRunning)
        clock.advance(by: 120)
        XCTAssertEqual(tool.starts, 1, "a stop it asked for is not a crash")
        XCTAssertNil(clock.nextIn)
    }

    func testAStopItAskedForIsNotACrashWhateverTheCode() {
        running()
        supervisor.discordChanged(isOpen: false)
        supervisor.toolExited(code: 130)  // ended by the signal
        XCTAssertEqual(supervisor.status, .idle)
        XCTAssertNil(clock.nextIn)
    }

    func testDiscordReopeningWhileStoppingStartsAgainOnceItHasExited() {
        running()
        supervisor.discordChanged(isOpen: false)
        supervisor.discordChanged(isOpen: true)
        XCTAssertEqual(tool.starts, 1, "never two at once")
        supervisor.toolExited(code: 0)
        XCTAssertEqual(tool.starts, 2)
        XCTAssertEqual(supervisor.status, .running)
    }

    // MARK: - Restarting

    func testRestartsAfter2_4_8_16_30_30Seconds() {
        running()
        for (run, wait) in [2.0, 4, 8, 16, 30, 30].enumerated() {
            supervisor.toolExited(code: 1)
            XCTAssertEqual(supervisor.status, .restarting(inSeconds: Int(wait)))
            XCTAssertEqual(clock.nextIn, wait)
            clock.advance(by: wait - 0.5)
            XCTAssertEqual(tool.starts, run + 1, "not before \(wait) s")
            clock.advance(by: 0.5)
            XCTAssertEqual(tool.starts, run + 2, "at \(wait) s")
            XCTAssertEqual(supervisor.status, .running)
        }
    }

    func testAMinuteLongRunResetsTheWait() {
        running()
        for wait in [2.0, 4, 8] {
            supervisor.toolExited(code: 1)
            clock.advance(by: wait)
        }
        clock.advance(by: 59)
        supervisor.toolExited(code: 1)
        XCTAssertEqual(clock.nextIn, 16, "59 s is not long enough")
        clock.advance(by: 16)
        clock.advance(by: 60)
        supervisor.toolExited(code: 1)
        XCTAssertEqual(supervisor.status, .restarting(inSeconds: 2))
        XCTAssertEqual(clock.nextIn, 2)
    }

    func testDiscordQuittingDuringTheWaitCallsOffTheRestart() {
        running()
        supervisor.toolExited(code: 1)
        supervisor.discordChanged(isOpen: false)
        XCTAssertEqual(supervisor.status, .idle)
        clock.advance(by: 60)
        XCTAssertEqual(tool.starts, 1)

        supervisor.discordChanged(isOpen: true)  // starts at once, the wait reset
        XCTAssertEqual(tool.starts, 2)
        supervisor.toolExited(code: 1)
        XCTAssertEqual(clock.nextIn, 2)
    }

    func testACommandThatCannotStartIsRetriedOnTheSameSchedule() {
        tool.refuse = true
        supervisor.discordChanged(isOpen: true)
        XCTAssertEqual(supervisor.status, .failed("It is not there. Trying again in 2 s."))
        clock.advance(by: 2)
        XCTAssertEqual(supervisor.status, .failed("It is not there. Trying again in 4 s."))
        tool.refuse = false
        clock.advance(by: 4)
        XCTAssertEqual(tool.starts, 1)
        XCTAssertEqual(supervisor.status, .running)
    }

    // MARK: - Another copy

    func testAnotherCopyRunningMeansWaitThenRetry() {
        running()
        supervisor.toolExited(code: Supervisor.otherCopyExitCode)
        XCTAssertEqual(supervisor.status, .waitingForOtherCopy(retryInSeconds: 2))
        clock.advance(by: 2)
        XCTAssertEqual(tool.starts, 2)
        supervisor.toolExited(code: 3)
        XCTAssertEqual(supervisor.status, .waitingForOtherCopy(retryInSeconds: 4))
        clock.advance(by: 4)
        XCTAssertEqual(tool.starts, 3)
        XCTAssertEqual(supervisor.status, .running, "the other copy went away")
    }

    // MARK: - BlackHole missing

    func testBlackHoleMissingIsCheckedEvery30SecondsWithoutTheWaitGrowing() {
        running()
        for run in 1...5 {
            supervisor.toolExited(code: Supervisor.blackHoleMissingExitCode)
            XCTAssertEqual(supervisor.status, .blackHoleMissing(retryInSeconds: 30))
            XCTAssertEqual(clock.nextIn, 30)
            clock.advance(by: 29.5)
            XCTAssertEqual(tool.starts, run, "not before 30 s")
            clock.advance(by: 0.5)
            XCTAssertEqual(tool.starts, run + 1, "at 30 s")
        }
        XCTAssertEqual(supervisor.status, .running, "BlackHole was installed")
    }

    func testBlackHoleMissingDoesNotLengthenTheNextRestart() {
        running()
        supervisor.toolExited(code: 4)
        clock.advance(by: 30)
        supervisor.toolExited(code: 1)
        XCTAssertEqual(supervisor.status, .restarting(inSeconds: 2))
    }

    func testBlackHoleMissingSaysWhatToDo() {
        let text = Status.blackHoleMissing(retryInSeconds: 30).text
        XCTAssertTrue(text.hasPrefix("BlackHole 2ch is not installed"))
        XCTAssertTrue(text.contains("restart the Mac"))
        XCTAssertTrue(text.contains("every 30 s"))
    }

    func testDiscordQuittingCallsOffTheBlackHoleCheck() {
        running()
        supervisor.toolExited(code: 4)
        supervisor.discordChanged(isOpen: false)
        XCTAssertEqual(supervisor.status, .idle)
        clock.advance(by: 120)
        XCTAssertEqual(tool.starts, 1)
    }

    // MARK: - The switch

    func testWithTheSwitchOffItRunsWhetherDiscordIsOpenOrNot() {
        supervisor.setOnlyWhileDiscordIsOpen(false)
        XCTAssertEqual(tool.starts, 1)
        XCTAssertEqual(supervisor.status, .running)
        supervisor.discordChanged(isOpen: true)
        supervisor.discordChanged(isOpen: false)
        XCTAssertEqual(tool.stops, 0)
        XCTAssertEqual(tool.starts, 1)

        supervisor.setOnlyWhileDiscordIsOpen(true)  // Discord is closed: stop
        XCTAssertEqual(tool.stops, 1)
        supervisor.toolExited(code: 0)
        XCTAssertEqual(supervisor.status, .idle)
    }

    func testStartingWithTheSwitchOff() {
        supervisor = Supervisor(tool: tool, scheduler: clock, onlyWhileDiscordIsOpen: false)
        supervisor.discordChanged(isOpen: false)  // the check at start
        XCTAssertEqual(tool.starts, 1)
    }

    // MARK: - Quitting

    func testQuitStopsAndNeverRestarts() {
        running()
        supervisor.quit()
        XCTAssertEqual(tool.stops, 1)
        XCTAssertEqual(supervisor.status, .stopping)
        supervisor.toolExited(code: 0)
        XCTAssertEqual(supervisor.status, .idle)
        XCTAssertFalse(supervisor.toolIsRunning)
        supervisor.discordChanged(isOpen: true)
        supervisor.setOnlyWhileDiscordIsOpen(false)
        clock.advance(by: 120)
        XCTAssertEqual(tool.starts, 1)
    }

    func testQuitDuringTheWaitCallsOffTheRestart() {
        running()
        supervisor.toolExited(code: 1)
        supervisor.quit()
        XCTAssertEqual(tool.stops, 0, "nothing is running to stop")
        clock.advance(by: 120)
        XCTAssertEqual(tool.starts, 1)
        XCTAssertEqual(supervisor.status, .idle)
    }

    // MARK: - What it reports

    func testStatusChangesAreReportedOnce() {
        running()
        supervisor.discordChanged(isOpen: true)
        supervisor.toolExited(code: 1)
        XCTAssertEqual(statuses, [.running, .restarting(inSeconds: 2)])
    }

    func testAnExitThatIsNotOursIsIgnored() {
        supervisor.toolExited(code: 1)
        XCTAssertEqual(supervisor.status, .idle)
        XCTAssertNil(clock.nextIn)
    }

    func testItLogsWhatHappens() {
        var lines: [String] = []
        supervisor.onLog = { lines.append($0) }
        running()
        supervisor.toolExited(code: 1)
        XCTAssertEqual(
            lines,
            [
                "Discord is open.", "Started noirate live.",
                "noirate live stopped by itself after 0 s (exit code 1). Starting it again in 2 s.",
            ])
    }

    func testStatusLinesAreSentences() {
        XCTAssertEqual(Status.idle.text, "Waiting for Discord to open.")
        XCTAssertTrue(Status.restarting(inSeconds: 4).text.contains("again in 4 s"))
        XCTAssertTrue(Status.waitingForOtherCopy(retryInSeconds: 8).text.contains("Another copy"))
        XCTAssertEqual(Status.failed("Run `uv sync`.").text, "Run `uv sync`.")
    }

    // MARK: - Restarting for a change (a new profile)

    func testRestartStopsAndStartsAgainAtOnce() {
        running()
        supervisor.restart()
        XCTAssertEqual(tool.stops, 1)
        XCTAssertEqual(supervisor.status, .restartingNow)
        supervisor.toolExited(code: 0)  // SIGINT, handled: a clean stop
        XCTAssertEqual(tool.starts, 2, "started again straight away")
        XCTAssertEqual(supervisor.status, .running)
        XCTAssertNil(clock.nextIn, "no wait was scheduled")
        XCTAssertFalse(statuses.contains { if case .restarting = $0 { return true }; return false })
    }

    func testARestartIsNotACrashAndDoesNotGrowTheWait() {
        running()
        for _ in 0..<3 {  // several switches in a row
            supervisor.restart()
            supervisor.toolExited(code: 130)
        }
        XCTAssertEqual(tool.starts, 4)
        supervisor.toolExited(code: 1)  // now a real crash, at once
        XCTAssertEqual(supervisor.status, .restarting(inSeconds: 2), "the first wait, not a longer one")
    }

    func testRestartWhileWaitingAfterACrashStartsNow() {
        running()
        supervisor.toolExited(code: 1)
        XCTAssertEqual(supervisor.status, .restarting(inSeconds: 2))
        supervisor.restart()
        XCTAssertEqual(tool.starts, 2)
        XCTAssertEqual(supervisor.status, .running)
        clock.advance(by: 60)
        XCTAssertEqual(tool.starts, 2, "the wait it replaced was called off")
    }

    func testRestartWhileBlackHoleIsMissingStartsNow() {
        running()
        supervisor.toolExited(code: Supervisor.blackHoleMissingExitCode)
        supervisor.restart()
        XCTAssertEqual(tool.starts, 2)
        XCTAssertEqual(supervisor.status, .running)
    }

    func testRestartDoesNothingWhileItShouldNotRun() {
        supervisor.discordChanged(isOpen: false)
        supervisor.restart()
        XCTAssertEqual(tool.starts, 0)
        XCTAssertEqual(tool.stops, 0)
        XCTAssertEqual(supervisor.status, .idle)
    }

    func testRestartWhileStoppingForDiscordDoesNothing() {
        running()
        supervisor.discordChanged(isOpen: false)
        supervisor.restart()
        XCTAssertEqual(tool.stops, 1)
        supervisor.toolExited(code: 0)
        XCTAssertEqual(tool.starts, 1)
        XCTAssertEqual(supervisor.status, .idle)
    }

    func testDiscordQuittingDuringARestartLeavesItStopped() {
        running()
        supervisor.restart()
        supervisor.discordChanged(isOpen: false)
        XCTAssertEqual(tool.stops, 1, "asked once")
        XCTAssertEqual(supervisor.status, .stopping)
        supervisor.toolExited(code: 0)
        XCTAssertEqual(tool.starts, 1)
        XCTAssertEqual(supervisor.status, .idle)
    }

    func testRestartAfterQuitDoesNothing() {
        running()
        supervisor.quit()
        supervisor.restart()
        supervisor.toolExited(code: 0)
        XCTAssertEqual(tool.starts, 1)
        XCTAssertEqual(tool.stops, 1)
    }

    func testRestartIsLogged() {
        var lines: [String] = []
        running()
        supervisor.onLog = { lines.append($0) }
        supervisor.restart()
        supervisor.toolExited(code: 0)
        XCTAssertEqual(
            lines,
            [
                "Starting noirate live again to pick up a change.",
                "noirate live stopped (exit code 0).", "Started noirate live.",
            ])
        XCTAssertEqual(Status.restartingNow.text, "Starting it again with the new setting.")
    }

    func testTheLogIsNamedWhereItIs() {
        XCTAssertTrue(Status.restarting(inSeconds: 2).text.hasSuffix("(details in data/app.log)."))
        let standalone = Status.restarting(inSeconds: 2).text(log: "~/Library/Noirate/app.log")
        XCTAssertTrue(standalone.hasSuffix("(details in ~/Library/Noirate/app.log)."))
    }
}
