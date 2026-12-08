import Foundation

// What noirate-io says about where blocks spend their time: a description of each moment the
// clock bridge ran empty, and a line a minute with the longest stretches. Main thread only;
// this side allocates freely. The numbers come from `BlockTimes` and `ClockBridge.emptyLog`.

/// The longest of each stretch over a stretch of time (a minute, in the log).
public struct TripMaxima: Equatable, Sendable {
    /// Blocks that came back from Python.
    public var blocks = 0
    /// Round trips through Python longer than `RoundTripReport.slowRoundTripMs`.
    public var slowRoundTrips = 0
    /// In host ticks; nil while nothing has been seen.
    public var longestToPython: Int64?
    public var longestThroughPython: Int64?
    public var longestIntoBridge: Int64?
    /// When the block with the longest round trip was captured.
    public var slowestCaptured: UInt64 = 0

    public init() {}

    public mutating func add(_ trip: BlockTrip, slowTicks: Int64) {
        if let ticks = trip.toPython { longestToPython = max(longestToPython ?? ticks, ticks) }
        if let ticks = trip.intoBridge { longestIntoBridge = max(longestIntoBridge ?? ticks, ticks) }
        guard let ticks = trip.throughPython else { return }
        blocks += 1
        if ticks > slowTicks { slowRoundTrips += 1 }
        if ticks > (longestThroughPython ?? Int64.min) {
            longestThroughPython = ticks
            slowestCaptured = trip.captured
        }
    }
}

/// Turns block times and run-empties into the sentences noirate-io prints.
public struct RoundTripReport {
    /// Blocks captured this long before a run-empty are summed up in its description.
    public static let summarySeconds = 0.5
    /// Blocks captured from this long before a run-empty ...
    public static let listBefore = 0.1
    /// ... to this long after are listed one by one.
    public static let listAfter = 0.03
    /// Round trips through Python longer than this are counted in the minute's line.
    public static let slowRoundTripMs = 10.0

    public let ticksPerSecond: Double
    public let framesPerSecond: Double
    /// The time of day of a host time, like "22:06:34.512", to line the log up with others.
    public let timeOfDay: (UInt64) -> String

    public init(
        ticksPerSecond: Double, framesPerSecond: Double = Double(BlockFormat.rate),
        timeOfDay: @escaping (UInt64) -> String
    ) {
        self.ticksPerSecond = ticksPerSecond
        self.framesPerSecond = framesPerSecond
        self.timeOfDay = timeOfDay
    }

    public func milliseconds(_ ticks: Int64) -> Double { Double(ticks) * 1000 / ticksPerSecond }
    public func ticks(seconds: Double) -> Int64 { Int64((seconds * ticksPerSecond).rounded()) }
    func text(_ ms: Double) -> String { String(format: "%.1f", ms) }
    func ms(_ ticks: Int64) -> String { text(milliseconds(ticks)) }
    func msOfFrames(_ frames: Int) -> String { text(Double(frames) * 1000 / framesPerSecond) }

    /// Whether `trip` is one of those listed one by one around `moment`.
    public func isListed(_ trip: BlockTrip, around moment: EmptyMoment) -> Bool {
        let from = ticksBetween(moment.at, trip.captured)
        return from >= -ticks(seconds: Self.listBefore) && from <= ticks(seconds: Self.listAfter)
    }

    /// A few lines on one run-empty: the queue as the play callback saw it, when cleaned blocks
    /// arrived either side of it, each stretch over the half second before, and the blocks
    /// around it one by one, so the stretch that grew stands out. `trips` are the blocks
    /// around it, in order; those not wanted are left out here.
    public func describeEmpty(_ moment: EmptyMoment, trips: [BlockTrip]) -> [String] {
        let at = moment.at
        func since(_ time: UInt64) -> Int64 { ticksBetween(at, time) }
        var lines: [String] = []

        var first =
            "The clock bridge ran empty at \(timeOfDay(at)): the play callback found "
            + "\(msOfFrames(moment.queued)) ms queued for a callback of \(msOfFrames(moment.frames)) ms"
        if moment.previousAt != 0 {
            first +=
                ", and the one \(ms(-since(moment.previousAt))) ms before had found "
                + "\(msOfFrames(moment.previousQueued)) ms"
        }
        first +=
            moment.lastArrival != 0
            ? ". The last cleaned block had arrived \(ms(-since(moment.lastArrival))) ms before"
            : ". No cleaned block had arrived before it"
        if let next = trips.compactMap(\.pushed).filter({ since($0) > 0 }).min() {
            first += "; the next arrived \(ms(since(next))) ms after."
        } else {
            first += "; none had arrived after it yet."
        }
        lines.append(first)

        let window = ticks(seconds: Self.summarySeconds)
        let before = trips.filter { since($0.captured) < 0 && since($0.captured) >= -window }
        if before.isEmpty {
            lines.append("No blocks were captured in the \(Self.summarySeconds) s before it.")
        } else {
            func stretch(_ name: String, _ values: [Int64]) -> String {
                guard let longest = values.max() else { return "\(name) not known yet" }
                let middle = values.sorted()[(values.count - 1) / 2]
                return "\(name) at most \(ms(longest)) ms (median \(ms(middle)))"
            }
            lines.append(
                "In the \(Self.summarySeconds) s before it, \(before.count) blocks were captured: "
                    + stretch("capture to written took", before.compactMap(\.toPython)) + ", "
                    + stretch("the round trip through Python", before.compactMap(\.throughPython))
                    + ", " + stretch("back to pushed", before.compactMap(\.intoBridge)) + ".")
        }

        let listed = trips.filter { isListed($0, around: moment) }
        if !listed.isEmpty {
            lines.append(
                "Blocks captured from \(Int(Self.listBefore * 1000)) ms before it to "
                    + "\(Int(Self.listAfter * 1000)) ms after, by when they were captured "
                    + "(ms from the run-empty):")
            for trip in listed {
                var row = "  \(String(format: "%+.1f", milliseconds(since(trip.captured)))) ms: "
                if let toPython = trip.toPython {
                    row += "\(ms(toPython)) ms to written"
                    if let through = trip.throughPython {
                        row += ", \(ms(through)) ms through Python"
                        if let into = trip.intoBridge, let pushed = trip.pushed {
                            row +=
                                ", \(ms(into)) ms to pushed (pushed at "
                                + "\(String(format: "%+.1f", milliseconds(since(pushed)))) ms)"
                        } else {
                            row += ", not pushed yet"
                        }
                    } else {
                        row += ", not back from Python yet"
                    }
                } else {
                    row += "not written yet"
                }
                lines.append(row)
            }
        }
        return lines
    }

    /// The line a minute: the longest of each stretch, and when the slowest round trip was.
    public func describe(_ maxima: TripMaxima, seconds: Int, now: UInt64) -> String {
        var text = "Blocks in the \(seconds) s to \(timeOfDay(now)): "
        guard let through = maxima.longestThroughPython else {
            return text + "none came back from Python."
        }
        let slow = maxima.slowRoundTrips
        text +=
            "\(maxima.blocks) came back from Python; the longest round trip through Python was "
            + "\(ms(through)) ms (the block captured at \(timeOfDay(maxima.slowestCaptured))), "
            + "and \(slow) \(slow == 1 ? "was" : "were") over \(Int(Self.slowRoundTripMs)) ms"
        if let toPython = maxima.longestToPython {
            text += "; the longest from capture to written was \(ms(toPython)) ms"
        }
        if let into = maxima.longestIntoBridge {
            text += ", and from back to pushed into the clock bridge \(ms(into)) ms"
        }
        return text + "."
    }
}

/// Reads the block times and the bridge's run-empties once a second, on the main thread, and
/// says what it found.
public final class RoundTripWatch {
    /// A run-empty is described once it is this old and the blocks listed for it are back ...
    public static let describeAfter = 0.5
    /// ... or once it is this old, with what there is.
    public static let describeBy = 3.0
    /// Run-empties described in one go; any more are counted in one sentence.
    public static let mostDescribed = 3

    public let times: BlockTimes
    public let empties: StampLog
    public let report: RoundTripReport
    /// The longest stretches since the last minute's line.
    public private(set) var minute = TripMaxima()
    private var scanned = 0
    private var emptiesSeen = 0
    private var waiting: [EmptyMoment] = []

    public init(times: BlockTimes, empties: StampLog, report: RoundTripReport) {
        self.times = times
        self.empties = empties
        self.report = report
    }

    /// Takes in the blocks that came back since the last call, for the minute's line, and
    /// returns the lines describing the run-empties that are ready. `stopping` describes every
    /// one waiting with what there is.
    public func tick(now: UInt64, stopping: Bool = false) -> [String] {
        let complete = times.complete
        let from = max(scanned, times.captured.oldest, times.written.oldest, times.returned.oldest)
        if from < complete {
            let slow = report.ticks(seconds: RoundTripReport.slowRoundTripMs / 1000)
            for trip in times.trips(from..<complete) { minute.add(trip, slowTicks: slow) }
        }
        scanned = max(scanned, complete)

        let count = empties.count
        var index = max(emptiesSeen, empties.oldest)
        while index < count {
            if let moment = EmptyMoment.read(empties, index) { waiting.append(moment) }
            index += 1
        }
        emptiesSeen = max(emptiesSeen, count)
        guard !waiting.isEmpty else { return [] }

        let trips = times.recentTrips()
        var lines: [String] = []
        var described = 0
        var skipped = 0
        var notYet: [EmptyMoment] = []
        for moment in waiting {
            let age = Double(ticksBetween(moment.at, now)) / report.ticksPerSecond
            let listedBack = trips.allSatisfy { !report.isListed($0, around: moment) || $0.pushed != nil }
            let ready =
                stopping || age >= Self.describeBy || (age >= Self.describeAfter && listedBack)
            if !ready {
                notYet.append(moment)
            } else if described < Self.mostDescribed {
                lines += report.describeEmpty(moment, trips: trips)
                described += 1
            } else {
                skipped += 1
            }
        }
        waiting = notYet
        if skipped > 0 {
            lines.append(
                "The clock bridge ran empty \(skipped) more \(skipped == 1 ? "time" : "times") "
                    + "around then, not described here.")
        }
        return lines
    }

    /// The minute's line, then a fresh start for the next.
    public func minuteLine(seconds: Int, now: UInt64) -> String {
        defer { minute = TripMaxima() }
        return report.describe(minute, seconds: seconds, now: now)
    }
}
