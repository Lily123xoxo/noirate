import CoreAudio
import Synchronization

/// The work done in the combined device's IO callback: capture frames out to a ring as
/// whole blocks. Cleaned sound is played elsewhere, by the play device's own IO callback
/// (`PlayOutput`); any outputs the combined device has are kept silent.
///
/// Everything is allocated up front; `process` does no IO, no locking and no allocation.
public final class BlockPump: @unchecked Sendable {
    public static let channels = BlockFormat.micChannels + BlockFormat.referenceChannels
    /// Frames handled per pass; larger callbacks are processed in pieces.
    static let chunkFrames = 1024

    public let capture: CaptureReblocker
    /// Callbacks seen; the main thread watches this to notice a device that stopped.
    public let callbacks = Atomic<Int>(0)
    /// Callbacks whose input did not follow on from the one before (Core Audio skipped).
    public let inputGaps = Atomic<Int>(0)

    private let micStream: Int
    private let tapStream: Int
    private let captureScratch: UnsafeMutablePointer<Float>
    private var expectedSampleTime = -1.0

    /// - Parameter times: notes when each block goes into the capture ring, for the log.
    public init(inputLayout: StreamLayout, captureRing: FloatRing, times: BlockTimes? = nil) throws {
        guard let mic = inputLayout.first(of: .microphone) else {
            throw NoirateIOError("The microphone has no input streams. Choose another microphone.")
        }
        guard let tap = inputLayout.first(of: .speakerTap) else {
            throw NoirateIOError("The speaker tap has no stream. Start noirate-io again.")
        }
        micStream = mic.streamIndex
        tapStream = tap.streamIndex
        capture = CaptureReblocker(
            ring: captureRing, blockFrames: BlockFormat.frames, channels: Self.channels,
            times: times)
        captureScratch = .allocate(capacity: Self.chunkFrames * Self.channels)
    }

    deinit { captureScratch.deallocate() }

    /// Called on the audio IO thread. `now` is the host time the callback began (for the log).
    public func process(
        input: UnsafePointer<AudioBufferList>?, inputTime: UnsafePointer<AudioTimeStamp>?,
        output: UnsafeMutablePointer<AudioBufferList>?, now: UInt64 = 0
    ) {
        callbacks.wrappingAdd(1, ordering: .relaxed)
        if let input { processInput(input, inputTime, now) }
        if let output { silence(output) }
    }

    private func processInput(
        _ input: UnsafePointer<AudioBufferList>, _ time: UnsafePointer<AudioTimeStamp>?,
        _ now: UInt64
    ) {
        let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: input))
        guard micStream < buffers.count else { return }
        let micBuffer = buffers[micStream]
        let micStride = Int(micBuffer.mNumberChannels)
        guard micStride > 0, let micData = micBuffer.mData?.assumingMemoryBound(to: Float.self)
        else { return }
        let frames = Int(micBuffer.mDataByteSize) / (4 * micStride)

        var tapData: UnsafeMutablePointer<Float>? = nil
        var tapStride = 0
        var tapFrames = 0
        if tapStream < buffers.count {
            let tapBuffer = buffers[tapStream]
            tapStride = Int(tapBuffer.mNumberChannels)
            if tapStride > 0, let data = tapBuffer.mData?.assumingMemoryBound(to: Float.self) {
                tapData = data
                tapFrames = Int(tapBuffer.mDataByteSize) / (4 * tapStride)
            }
        }

        if let time, time.pointee.mFlags.contains(.sampleTimeValid) {
            let sampleTime = time.pointee.mSampleTime
            if expectedSampleTime >= 0, abs(sampleTime - expectedSampleTime) > 0.5 {
                inputGaps.wrappingAdd(1, ordering: .relaxed)
            }
            expectedSampleTime = sampleTime + Double(frames)
        }

        var start = 0
        while start < frames {
            let count = min(Self.chunkFrames, frames - start)
            // In an aggregate every stream has the same frame count; if the tap ever came up
            // short, the missing part is silence rather than memory past its end.
            let tapCount = max(0, min(count, tapFrames - start))
            interleaveCapture(
                mic: micData + start * micStride, micStride: micStride,
                tap: tapCount > 0 ? UnsafePointer(tapData! + start * tapStride) : nil,
                tapStride: tapStride, frames: tapCount, into: captureScratch)
            if tapCount < count {
                interleaveCapture(
                    mic: micData + (start + tapCount) * micStride, micStride: micStride,
                    tap: nil, tapStride: 0, frames: count - tapCount,
                    into: captureScratch + tapCount * Self.channels)
            }
            capture.append(captureScratch, count: count * Self.channels, now: now)
            start += count
        }
    }

    /// The combined device's outputs are the microphone device's own (a headset's, say), if
    /// it has any. Output buffers are not guaranteed to arrive zeroed, so they get silence.
    private func silence(_ output: UnsafeMutablePointer<AudioBufferList>) {
        for buffer in UnsafeMutableAudioBufferListPointer(output) {
            if let data = buffer.mData { memset(data, 0, Int(buffer.mDataByteSize)) }
        }
    }
}
