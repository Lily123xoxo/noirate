import CoreAudio
import Synchronization

/// The work done in the combined device's IO callback: capture frames out to a ring as
/// whole blocks, cleaned blocks in from a ring to the play device's outputs.
///
/// Everything is allocated up front; `process` does no IO, no locking and no allocation.
public final class BlockPump: @unchecked Sendable {
    public static let channels = BlockFormat.micChannels + BlockFormat.referenceChannels
    /// Frames handled per pass; larger callbacks are processed in pieces.
    static let chunkFrames = 1024

    public let capture: CaptureReblocker
    public let play: PlayDeblocker?
    /// Callbacks seen; the main thread watches this to notice a device that stopped.
    public let callbacks = Atomic<Int>(0)
    /// Callbacks whose input did not follow on from the one before (Core Audio skipped).
    public let inputGaps = Atomic<Int>(0)

    private let micStream: Int
    private let tapStream: Int
    private let playStreams: [Int]
    private let captureScratch: UnsafeMutablePointer<Float>
    private let playScratch: UnsafeMutablePointer<Float>
    private var expectedSampleTime = -1.0

    public init(
        inputLayout: StreamLayout, outputLayout: StreamLayout, captureRing: FloatRing,
        playRing: FloatRing?, maxQueuedPlayBlocks: Int
    ) throws {
        guard let mic = inputLayout.first(of: .microphone) else {
            throw NoirateIOError("The microphone has no input streams. Choose another microphone.")
        }
        guard let tap = inputLayout.first(of: .speakerTap) else {
            throw NoirateIOError("The speaker tap has no stream. Start noirate-io again.")
        }
        micStream = mic.streamIndex
        tapStream = tap.streamIndex
        playStreams = outputLayout.streams(of: .playDevice).map(\.streamIndex)
        if playRing != nil && playStreams.isEmpty {
            throw NoirateIOError("The play device has no output streams. Choose another device.")
        }
        capture = CaptureReblocker(
            ring: captureRing, blockFrames: BlockFormat.frames, channels: Self.channels)
        play = playRing.map {
            PlayDeblocker(ring: $0, blockFrames: BlockFormat.frames, maxQueuedBlocks: maxQueuedPlayBlocks)
        }
        captureScratch = .allocate(capacity: Self.chunkFrames * Self.channels)
        playScratch = .allocate(capacity: Self.chunkFrames)
    }

    deinit {
        captureScratch.deallocate()
        playScratch.deallocate()
    }

    /// Called on the audio IO thread.
    public func process(
        input: UnsafePointer<AudioBufferList>?, inputTime: UnsafePointer<AudioTimeStamp>?,
        output: UnsafeMutablePointer<AudioBufferList>?
    ) {
        callbacks.wrappingAdd(1, ordering: .relaxed)
        if let input { processInput(input, inputTime) }
        if let output { processOutput(output) }
    }

    private func processInput(
        _ input: UnsafePointer<AudioBufferList>, _ time: UnsafePointer<AudioTimeStamp>?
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
            capture.append(captureScratch, count: count * Self.channels)
            start += count
        }
    }

    private func processOutput(_ output: UnsafeMutablePointer<AudioBufferList>) {
        let buffers = UnsafeMutableAudioBufferListPointer(output)
        // Output buffers are not guaranteed to arrive zeroed. Anything not written below
        // (the microphone device's own outputs, if it has any) must play silence.
        for buffer in buffers {
            if let data = buffer.mData { memset(data, 0, Int(buffer.mDataByteSize)) }
        }
        guard let play, let firstPlay = playStreams.first, firstPlay < buffers.count else { return }
        let firstBuffer = buffers[firstPlay]
        let firstChannels = Int(firstBuffer.mNumberChannels)
        guard firstChannels > 0 else { return }
        let frames = Int(firstBuffer.mDataByteSize) / (4 * firstChannels)

        var start = 0
        while start < frames {
            let count = min(Self.chunkFrames, frames - start)
            play.render(into: playScratch, frames: count)  // clamped, or silence
            for index in playStreams where index < buffers.count {
                let buffer = buffers[index]
                let channels = Int(buffer.mNumberChannels)
                guard channels > 0, let data = buffer.mData?.assumingMemoryBound(to: Float.self)
                else { continue }
                let available = min(count, Int(buffer.mDataByteSize) / (4 * channels) - start)
                if available <= 0 { continue }
                for frame in 0..<available {
                    let value = playScratch[frame]
                    let target = data + (start + frame) * channels
                    for channel in 0..<channels { target[channel] = value }
                }
            }
            start += count
        }
    }
}
