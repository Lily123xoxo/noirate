import Synchronization

/// Clamps a sample to the range a device can play. NaN becomes silence, not a full-scale
/// click, and infinities become the nearest limit.
@inline(__always)
public func clampSample(_ value: Float) -> Float {
    if value.isNaN { return 0 }
    return min(max(value, -1), 1)
}

/// Builds capture frames (mic, left, right) from one microphone stream and one speaker tap
/// stream, both interleaved as Core Audio delivers them.
///
/// Only the microphone's first channel is used. A mono tap is copied to both left and right.
/// A missing tap (nil) gives silent left and right.
public func interleaveCapture(
    mic: UnsafePointer<Float>, micStride: Int,
    tap: UnsafePointer<Float>?, tapStride: Int,
    frames: Int, into out: UnsafeMutablePointer<Float>
) {
    let channels = BlockFormat.micChannels + BlockFormat.referenceChannels
    for frame in 0..<frames {
        let target = out + frame * channels
        target[0] = mic[frame * micStride]
        if let tap, tapStride > 0 {
            let left = tap[frame * tapStride]
            target[1] = left
            target[2] = tapStride >= 2 ? tap[frame * tapStride + 1] : left
        } else {
            target[1] = 0
            target[2] = 0
        }
    }
}

/// Turns capture callbacks of any size into whole blocks in a ring.
///
/// Runs on the audio callback. If the ring has no room for a finished block (standard
/// output is not being read fast enough), the whole block is dropped and counted; the
/// callback never waits.
public final class CaptureReblocker: @unchecked Sendable {
    public let ring: FloatRing
    public let blockSamples: Int
    private let staging: UnsafeMutablePointer<Float>
    private var filled = 0
    /// Whole blocks dropped because the ring was full.
    public let droppedBlocks = Atomic<Int>(0)

    public init(ring: FloatRing, blockFrames: Int, channels: Int) {
        self.ring = ring
        blockSamples = blockFrames * channels
        staging = .allocate(capacity: blockSamples)
        staging.initialize(repeating: 0, count: blockSamples)
    }

    deinit { staging.deallocate() }

    /// Adds interleaved samples; `count` must be a whole number of frames.
    public func append(_ samples: UnsafePointer<Float>, count: Int) {
        var offset = 0
        while offset < count {
            let take = min(blockSamples - filled, count - offset)
            (staging + filled).update(from: samples + offset, count: take)
            filled += take
            offset += take
            if filled == blockSamples {
                if !ring.write(staging, count: blockSamples) {
                    droppedBlocks.wrappingAdd(1, ordering: .relaxed)
                }
                filled = 0
            }
        }
    }
}

/// Turns whole mono blocks from a ring into device callbacks of any size.
///
/// Runs on the audio callback. When no whole block is waiting it plays silence for the rest
/// of the callback: never a repeat, never part of a block. Every sample is clamped. If more
/// than `maxQueuedBlocks` are waiting, the oldest are dropped so the added delay stays bounded.
///
/// Playing starts only once `startBlocks` are queued, and after running empty it waits for
/// that many again. Blocks arrive one per 10 ms with some jitter, and callbacks need not
/// line up with them; starting with one spare block keeps a late one from becoming a
/// silence. The cost is one block (10 ms) of added delay.
public final class PlayDeblocker: @unchecked Sendable {
    public let ring: FloatRing
    public let blockFrames: Int
    public let maxQueuedBlocks: Int
    public let startBlocks: Int
    private let current: UnsafeMutablePointer<Float>
    private var position: Int
    private var started = false
    private var filling = true  // waiting for `startBlocks` before playing
    /// Callbacks that had to fill with silence because no block was ready: the queue ran
    /// empty, or was filling up again after that. Not counted before playing first
    /// starts, when silence is expected.
    public let underruns = Atomic<Int>(0)
    /// Oldest blocks thrown away to keep the delay bounded.
    public let droppedBlocks = Atomic<Int>(0)

    public init(ring: FloatRing, blockFrames: Int, maxQueuedBlocks: Int, startBlocks: Int = 2) {
        self.ring = ring
        self.blockFrames = blockFrames
        self.maxQueuedBlocks = maxQueuedBlocks
        self.startBlocks = max(1, min(startBlocks, maxQueuedBlocks))
        current = .allocate(capacity: blockFrames)
        current.initialize(repeating: 0, count: blockFrames)
        position = blockFrames  // nothing left of the current block
    }

    deinit { current.deallocate() }

    /// Fills `frames` mono samples.
    public func render(into out: UnsafeMutablePointer<Float>, frames: Int) {
        var done = 0
        while done < frames {
            if position == blockFrames {
                let queued = ring.availableToRead / blockFrames
                if queued > maxQueuedBlocks {
                    let excess = queued - maxQueuedBlocks
                    ring.discard(count: excess * blockFrames)
                    droppedBlocks.wrappingAdd(excess, ordering: .relaxed)
                }
                if filling && min(queued, maxQueuedBlocks) < startBlocks {
                    (out + done).update(repeating: 0, count: frames - done)
                    if started { underruns.wrappingAdd(1, ordering: .relaxed) }
                    return
                }
                filling = false
                guard ring.read(into: current, count: blockFrames) else {
                    (out + done).update(repeating: 0, count: frames - done)
                    if started { underruns.wrappingAdd(1, ordering: .relaxed) }
                    filling = true
                    return
                }
                started = true
                position = 0
            }
            let take = min(frames - done, blockFrames - position)
            for i in 0..<take { out[done + i] = clampSample(current[position + i]) }
            position += take
            done += take
        }
    }
}
