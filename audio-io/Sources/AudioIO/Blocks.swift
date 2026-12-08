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
    /// Where each block put in the ring is noted, with the time given to `append` (for the log).
    public let times: BlockTimes?

    public init(ring: FloatRing, blockFrames: Int, channels: Int, times: BlockTimes? = nil) {
        self.ring = ring
        blockSamples = blockFrames * channels
        staging = .allocate(capacity: blockSamples)
        staging.initialize(repeating: 0, count: blockSamples)
        self.times = times
    }

    deinit { staging.deallocate() }

    /// Adds interleaved samples; `count` must be a whole number of frames. `now` is the host time
    /// the callback began, noted in `times` for every block this completes.
    public func append(_ samples: UnsafePointer<Float>, count: Int, now: UInt64 = 0) {
        var offset = 0
        while offset < count {
            let take = min(blockSamples - filled, count - offset)
            (staging + filled).update(from: samples + offset, count: take)
            filled += take
            offset += take
            if filled == blockSamples {
                if ring.write(staging, count: blockSamples) {
                    times?.recordCaptured(at: now)
                } else {
                    droppedBlocks.wrappingAdd(1, ordering: .relaxed)
                }
                filled = 0
            }
        }
    }
}
