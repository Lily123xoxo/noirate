import Synchronization

/// A single-producer, single-consumer ring of Float32 samples.
///
/// One thread writes and one other thread reads, with no locks, so the audio callback can
/// use it without ever waiting. Reads and writes are all-or-nothing: a caller never gets
/// part of what it asked for, which is how whole blocks stay whole.
public final class FloatRing: @unchecked Sendable {
    public let capacity: Int
    private let storage: UnsafeMutablePointer<Float>
    // Running totals of samples written and read. They only grow; a 64-bit Int will not
    // wrap in any realistic run. The writer owns writeTotal, the reader owns readTotal.
    private let writeTotal = Atomic<Int>(0)
    private let readTotal = Atomic<Int>(0)

    public init(capacity: Int) {
        precondition(capacity > 0)
        self.capacity = capacity
        storage = .allocate(capacity: capacity)
        storage.initialize(repeating: 0, count: capacity)
    }

    deinit { storage.deallocate() }

    /// Samples waiting to be read. Exact on the reader's thread; a lower bound elsewhere.
    public var availableToRead: Int {
        writeTotal.load(ordering: .acquiring) - readTotal.load(ordering: .relaxed)
    }

    /// Room left for writing. Exact on the writer's thread; a lower bound elsewhere.
    public var availableToWrite: Int {
        capacity - (writeTotal.load(ordering: .relaxed) - readTotal.load(ordering: .acquiring))
    }

    /// Writer only. Writes all `count` samples, or nothing if there is not room for all.
    @discardableResult
    public func write(_ source: UnsafePointer<Float>, count: Int) -> Bool {
        let written = writeTotal.load(ordering: .relaxed)
        let read = readTotal.load(ordering: .acquiring)
        guard count >= 0, count <= capacity - (written - read) else { return false }
        let start = written % capacity
        let first = min(count, capacity - start)
        (storage + start).update(from: source, count: first)
        if count > first { storage.update(from: source + first, count: count - first) }
        // Releasing: the samples above are visible to the reader before the new total is.
        writeTotal.store(written + count, ordering: .releasing)
        return true
    }

    /// Reader only. Reads exactly `count` samples, or nothing if fewer are waiting.
    @discardableResult
    public func read(into target: UnsafeMutablePointer<Float>, count: Int) -> Bool {
        let read = readTotal.load(ordering: .relaxed)
        let written = writeTotal.load(ordering: .acquiring)
        guard count >= 0, written - read >= count else { return false }
        let start = read % capacity
        let first = min(count, capacity - start)
        target.update(from: storage + start, count: first)
        if count > first { (target + first).update(from: storage, count: count - first) }
        readTotal.store(read + count, ordering: .releasing)
        return true
    }

    /// Reader only. Throws away the oldest `count` samples, or nothing if fewer are waiting.
    @discardableResult
    public func discard(count: Int) -> Bool {
        let read = readTotal.load(ordering: .relaxed)
        let written = writeTotal.load(ordering: .acquiring)
        guard count >= 0, written - read >= count else { return false }
        readTotal.store(read + count, ordering: .releasing)
        return true
    }
}
