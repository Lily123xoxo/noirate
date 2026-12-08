import Synchronization

// When each block passes each point on its way through noirate-io, to Python and back, so the
// next time the clock bridge runs empty the log shows which stretch took the time. See "Choppy
// on a call" in DESIGN.md. Logging only: nothing here changes what is captured, cleaned or
// played. The IO callbacks only store numbers into memory allocated up front.

/// The last `capacity` records of a few 64-bit numbers each, written by one thread and read by
/// any other.
///
/// The writer never waits, locks or allocates, so it can be an IO callback; once the log is
/// full each new record takes the place of the oldest. A reader gets a record back only if it
/// was not being overwritten while it was read. Every number is an atomic, so a reader racing
/// the writer can at worst get nothing back, never a torn value.
public final class StampLog: @unchecked Sendable {
    public let capacity: Int
    public let fields: Int
    private let slots: UnsafeMutablePointer<Atomic<UInt64>>
    /// Records published so far. Record n lives in slot n % capacity.
    private let published = Atomic<Int>(0)

    public init(capacity: Int, fields: Int) {
        precondition(capacity > 1 && fields > 0)
        self.capacity = capacity
        self.fields = fields
        slots = .allocate(capacity: capacity * fields)
        for i in 0..<(capacity * fields) { (slots + i).initialize(to: Atomic<UInt64>(0)) }
    }

    deinit {
        slots.deinitialize(count: capacity * fields)
        slots.deallocate()
    }

    /// Records published so far; the record being written is the next one.
    public var count: Int { published.load(ordering: .acquiring) }

    /// Writer only: sets one field of the record being written.
    public func set(_ field: Int, _ value: UInt64) {
        let n = published.load(ordering: .relaxed)
        slots[(n % capacity) * fields + field].store(value, ordering: .relaxed)
    }

    /// Writer only: publishes the record being written. Fields not set keep what the slot held.
    public func publish() {
        published.store(published.load(ordering: .relaxed) + 1, ordering: .releasing)
        // Keeps the new count ahead of the next record's fields: a reader that sees one of
        // those fields then also sees the count, and knows the slot it read was being reused.
        atomicMemoryFence(ordering: .releasing)
    }

    /// One field of record `index`, or nil if that record is not published yet or its slot
    /// has been reused for a newer one.
    public func value(_ index: Int, _ field: Int) -> UInt64? {
        guard index >= 0, index < count, field >= 0, field < fields else { return nil }
        let value = slots[(index % capacity) * fields + field].load(ordering: .relaxed)
        atomicMemoryFence(ordering: .acquiring)
        // The writer reuses this slot for record index + capacity while that many are published.
        guard published.load(ordering: .relaxed) < index + capacity else { return nil }
        return value
    }

    /// The oldest record that can still be read.
    public var oldest: Int { max(0, count - capacity + 1) }
}

/// One block's way through noirate-io, in host ticks (`HostClock`).
public struct BlockTrip: Equatable, Sendable {
    /// The n-th block written to Python, which is also the n-th cleaned block back.
    public var index: Int
    /// When the capture callback that completed it began.
    public var captured: UInt64
    /// When all of it had been written to standard output, nil if not yet.
    public var written: UInt64?
    /// When all of its cleaned block had been read back from standard input.
    public var back: UInt64?
    /// When the cleaned block had been pushed into the clock bridge.
    public var pushed: UInt64?

    public init(
        index: Int, captured: UInt64, written: UInt64? = nil, back: UInt64? = nil,
        pushed: UInt64? = nil
    ) {
        self.index = index
        self.captured = captured
        self.written = written
        self.back = back
        self.pushed = pushed
    }

    /// Capture to written: noirate-io's writer thread, and waiting for room in the pipe.
    public var toPython: Int64? { written.map { ticksBetween(captured, $0) } }
    /// Written to back: the round trip through Python, both pipes and both threads waking.
    public var throughPython: Int64? {
        guard let written, let back else { return nil }
        return ticksBetween(written, back)
    }
    /// Back to pushed: the reader thread handing the cleaned block to the clock bridge.
    public var intoBridge: Int64? {
        guard let back, let pushed else { return nil }
        return ticksBetween(back, pushed)
    }
}

/// `later - earlier` in host ticks, negative if `later` is earlier.
@inline(__always)
public func ticksBetween(_ earlier: UInt64, _ later: UInt64) -> Int64 {
    Int64(bitPattern: later &- earlier)
}

/// When each block reached each point of its way through noirate-io: captured, written to
/// Python, its cleaned block back, pushed into the clock bridge. Each point has one writer.
///
/// Blocks are paired by order. Python reads every block, in order, and writes exactly one
/// cleaned block back for each (silence if cleaning it failed), so the n-th cleaned block read
/// back belongs to the n-th block written. A block the capture side drops, because standard
/// output was not read in time, never reaches the writer and is not recorded either, so the
/// numbering stays in step.
public final class BlockTimes: @unchecked Sendable {
    /// About 10 s of blocks: a run-empty is described a second or two after it happened.
    public static let defaultCapacity = 1024

    /// The capture IO callback: when the callback that completed each block began.
    public let captured: StampLog
    /// The writer thread: when each block had all been written to standard output.
    public let written: StampLog
    /// The reader thread: when each cleaned block was back (field 0) and pushed (field 1).
    public let returned: StampLog

    public init(capacity: Int = defaultCapacity) {
        captured = StampLog(capacity: capacity, fields: 1)
        written = StampLog(capacity: capacity, fields: 1)
        returned = StampLog(capacity: capacity, fields: 2)
    }

    public var capacity: Int { captured.capacity }

    /// The capture IO callback, for each block it puts in the capture ring.
    @inline(__always)
    public func recordCaptured(at now: UInt64) {
        captured.set(0, now)
        captured.publish()
    }

    /// The writer thread, after each block is all on standard output.
    public func recordWritten(at now: UInt64) {
        written.set(0, now)
        written.publish()
    }

    /// The reader thread, for each cleaned block, whether or not the bridge had room for it.
    public func recordReturned(back: UInt64, pushed: UInt64) {
        returned.set(0, back)
        returned.set(1, pushed)
        returned.publish()
    }

    /// Blocks that have been through every point.
    public var complete: Int { min(captured.count, written.count, returned.count) }

    /// The blocks in `range` whose capture time can still be read, with the points they have
    /// reached so far.
    public func trips(_ range: Range<Int>) -> [BlockTrip] {
        var trips: [BlockTrip] = []
        for index in range {
            guard let captured = captured.value(index, 0) else { continue }
            trips.append(
                BlockTrip(
                    index: index, captured: captured, written: written.value(index, 0),
                    back: returned.value(index, 0), pushed: returned.value(index, 1)))
        }
        return trips
    }

    /// Every block that can still be read.
    public func recentTrips() -> [BlockTrip] {
        trips(captured.oldest..<captured.count)
    }
}

/// The moment the clock bridge ran empty while playing, as the play callback saw it.
public struct EmptyMoment: Equatable, Sendable {
    /// When the play callback that ran empty began, in host ticks.
    public var at: UInt64
    /// Frames queued (not yet played) as it began.
    public var queued: Int
    /// Frames it was asked for.
    public var frames: Int
    /// When the play callback before it began; 0 if there was none.
    public var previousAt: UInt64
    /// Frames queued as that one began.
    public var previousQueued: Int
    /// When the newest cleaned block had been pushed; 0 if none ever was.
    public var lastArrival: UInt64

    public init(
        at: UInt64, queued: Int, frames: Int, previousAt: UInt64, previousQueued: Int,
        lastArrival: UInt64
    ) {
        self.at = at
        self.queued = queued
        self.frames = frames
        self.previousAt = previousAt
        self.previousQueued = previousQueued
        self.lastArrival = lastArrival
    }

    /// Field numbers in `ClockBridge.emptyLog`.
    public enum Field {
        public static let at = 0
        public static let queued = 1
        public static let frames = 2
        public static let previousAt = 3
        public static let previousQueued = 4
        public static let lastArrival = 5
        public static let count = 6
    }

    /// Record `index` of `log`, nil if it cannot be read.
    public static func read(_ log: StampLog, _ index: Int) -> EmptyMoment? {
        guard let at = log.value(index, Field.at),
            let queued = log.value(index, Field.queued),
            let frames = log.value(index, Field.frames),
            let previousAt = log.value(index, Field.previousAt),
            let previousQueued = log.value(index, Field.previousQueued),
            let lastArrival = log.value(index, Field.lastArrival)
        else { return nil }
        return EmptyMoment(
            at: at, queued: Int(clamping: queued), frames: Int(clamping: frames),
            previousAt: previousAt, previousQueued: Int(clamping: previousQueued),
            lastArrival: lastArrival)
    }
}
