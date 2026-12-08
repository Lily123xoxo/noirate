import CoreAudio
import Foundation
import Synchronization

/// The work done in the play device's own IO callback: the clock bridge's output, the same
/// mono sample to every channel of every output stream. The device's inputs are not used.
///
/// Everything is allocated up front; `process` does no IO, no locking and no allocation.
public final class PlayOutput: @unchecked Sendable {
    /// Frames rendered per pass; larger callbacks are rendered in pieces.
    public static let chunkFrames = 4096

    public let bridge: ClockBridge
    /// Callbacks seen; the main thread watches this to notice a device that stopped.
    public let callbacks = Atomic<Int>(0)
    /// Callbacks whose output time did not follow on from the one before: Core Audio skipped
    /// or restarted the play device's IO cycle, so a stretch of the device got nothing from us.
    public let timingGaps = Atomic<Int>(0)
    /// The least time, in host ticks, between a callback starting and the moment its output is
    /// due on the play device's clock (read and reset with `exchange(Int.max)`). This is how far
    /// ahead of the device's own time our writes land; at or below 0 they would be late.
    public let leastLeadTicks = Atomic<Int>(Int.max)

    private let scratch: UnsafeMutablePointer<Float>
    private var expectedSampleTime = -1.0

    public init(bridge: ClockBridge) {
        self.bridge = bridge
        scratch = .allocate(capacity: Self.chunkFrames)
        scratch.initialize(repeating: 0, count: Self.chunkFrames)
    }

    deinit { scratch.deallocate() }

    /// Called on the play device's IO thread. `now` is the host time when the callback began.
    public func process(
        output: UnsafeMutablePointer<AudioBufferList>?, outputTime: UnsafePointer<AudioTimeStamp>?,
        now: UInt64
    ) {
        callbacks.wrappingAdd(1, ordering: .relaxed)
        guard let output else { return }
        let buffers = UnsafeMutableAudioBufferListPointer(output)
        // Output buffers are not guaranteed to arrive zeroed; anything not written below plays
        // silence.
        for buffer in buffers {
            if let data = buffer.mData { memset(data, 0, Int(buffer.mDataByteSize)) }
        }
        guard
            let first = buffers.first(where: { $0.mNumberChannels > 0 && $0.mData != nil })
        else { return }
        let frames = Int(first.mDataByteSize) / (4 * Int(first.mNumberChannels))

        if let outputTime {
            let time = outputTime.pointee
            if time.mFlags.contains(.sampleTimeValid) {
                if expectedSampleTime >= 0, abs(time.mSampleTime - expectedSampleTime) > 0.5 {
                    timingGaps.wrappingAdd(1, ordering: .relaxed)
                }
                expectedSampleTime = time.mSampleTime + Double(frames)
            }
            if time.mFlags.contains(.hostTimeValid) {
                let lead = Int(Int64(bitPattern: time.mHostTime &- now))
                _ = leastLeadTicks.min(lead, ordering: .relaxed)
            }
        }

        var start = 0
        while start < frames {
            let count = min(Self.chunkFrames, frames - start)
            bridge.render(into: scratch, frames: count, now: now)  // clamped, or silence
            for buffer in buffers {
                let channels = Int(buffer.mNumberChannels)
                guard channels > 0, let data = buffer.mData?.assumingMemoryBound(to: Float.self)
                else { continue }
                let available = min(count, Int(buffer.mDataByteSize) / (4 * channels) - start)
                if available <= 0 { continue }
                for frame in 0..<available {
                    let value = scratch[frame]
                    let target = data + (start + frame) * channels
                    for channel in 0..<channels { target[channel] = value }
                }
            }
            start += count
        }
    }
}

/// The device cleaned sound is played to, driven by an IO procedure of its own on the device's
/// own clock, as an ordinary app plays to it. It is not part of the combined device.
///
/// The IO procedure tells Core Audio it does not use the device's input streams, so this
/// process never reads them. For BlackHole that matters: a read that gets ahead of the writes
/// clears BlackHole's whole buffer for every reader (see DESIGN.md), and the combined device
/// used to read them.
public final class PlayDevice {
    public let device: AudioDevice
    public let procID: AudioDeviceIOProcID
    /// Frames per IO callback on this device in this process.
    public let bufferFrames: Int
    /// Nil if Core Audio accepted that the IO procedure does not read the device's inputs (or
    /// it has none); otherwise its error.
    public let inputsOffError: OSStatus?
    private var running = false
    private var destroyed = false

    private init(device: AudioDevice, procID: AudioDeviceIOProcID, bufferFrames: Int, inputsOffError: OSStatus?) {
        self.device = device
        self.procID = procID
        self.bufferFrames = bufferFrames
        self.inputsOffError = inputsOffError
    }

    /// Frames per IO callback the device would use in this process, 512 if it does not say.
    public static func bufferFrames(of device: AudioDevice) -> Int {
        Int(Property.uint32(device.id, kAudioDevicePropertyBufferFrameSize) ?? 512)
    }

    public static func attach(_ device: AudioDevice, output: PlayOutput) throws -> PlayDevice {
        // The IO callback writes raw interleaved Float32; make sure that is what it gets.
        for format in Property.virtualFormats(device.id, kAudioObjectPropertyScopeOutput) {
            if !isFloat32(format) {
                throw NoirateIOError(
                    "\(device.name) does not take 32-bit float audio, which noirate-io plays. "
                        + "Choose another device to play to.")
            }
        }

        // A nil queue: the block runs directly on Core Audio's real-time IO thread for this
        // device, on its own clock.
        var procID: AudioDeviceIOProcID?
        let status = AudioDeviceCreateIOProcIDWithBlock(&procID, device.id, nil) {
            _, _, _, outputData, outputTime in
            output.process(output: outputData, outputTime: outputTime, now: HostClock.now)
        }
        guard status == noErr, let procID else {
            throw NoirateIOError(
                "Could not attach to \(device.name) (Core Audio error \(statusText(status))). "
                    + "Start noirate-io again.", tryAgain: true)
        }

        let inputsOff = turnOffInputs(device: device.id, procID: procID, streams: device.inputStreams.count)
        return PlayDevice(
            device: device, procID: procID, bufferFrames: bufferFrames(of: device),
            inputsOffError: inputsOff == noErr ? nil : inputsOff)
    }

    /// Tells Core Audio that `procID` uses none of the device's input streams. It then hands
    /// the procedure no input and, with no other procedure in this process wanting it, does
    /// not read the device's input at all. The property's value is a variable-length
    /// structure: the procedure, a count, then one on/off word per stream in the direction
    /// set by the address's scope, which must cover every stream.
    static func turnOffInputs(device: AudioObjectID, procID: AudioDeviceIOProcID, streams: Int)
        -> OSStatus
    {
        guard streams > 0 else { return noErr }
        let layout = MemoryLayout<AudioHardwareIOProcStreamUsage>.self
        guard let procOffset = layout.offset(of: \.mIOProc),
            let countOffset = layout.offset(of: \.mNumberStreams),
            let flagsOffset = layout.offset(of: \.mStreamIsOn)
        else { return kAudioHardwareUnspecifiedError }
        let size = max(layout.size, flagsOffset + streams * MemoryLayout<UInt32>.stride)
        let raw = UnsafeMutableRawPointer.allocate(byteCount: size, alignment: layout.alignment)
        defer { raw.deallocate() }
        raw.initializeMemory(as: UInt8.self, repeating: 0, count: size)
        raw.storeBytes(
            of: unsafeBitCast(procID, to: UnsafeMutableRawPointer.self), toByteOffset: procOffset,
            as: UnsafeMutableRawPointer.self)
        raw.storeBytes(of: UInt32(streams), toByteOffset: countOffset, as: UInt32.self)
        for stream in 0..<streams {
            raw.storeBytes(of: 0, toByteOffset: flagsOffset + 4 * stream, as: UInt32.self)
        }
        var addr = Property.address(kAudioDevicePropertyIOProcStreamUsage, kAudioObjectPropertyScopeInput)
        return AudioObjectSetPropertyData(device, &addr, 0, nil, UInt32(size), raw)
    }

    public func start() throws {
        let status = AudioDeviceStart(device.id, procID)
        guard status == noErr else {
            throw NoirateIOError(
                "Could not start playing to \(device.name) (Core Audio error \(statusText(status))). "
                    + "Start noirate-io again.", tryAgain: true)
        }
        running = true
    }

    /// Stops the IO procedure. Safe to call more than once.
    public func stop() {
        if !running { return }
        running = false
        AudioDeviceStop(device.id, procID)
    }

    /// Stops and removes the IO procedure. Safe to call more than once.
    public func destroy() {
        stop()
        if destroyed { return }
        destroyed = true
        AudioDeviceDestroyIOProcID(device.id, procID)
    }
}

/// Whether a stream format is the raw interleaved 32-bit float the IO callbacks read and write.
func isFloat32(_ format: AudioStreamBasicDescription) -> Bool {
    format.mFormatID == kAudioFormatLinearPCM
        && format.mFormatFlags & kAudioFormatFlagIsFloat != 0
        && format.mFormatFlags & kAudioFormatFlagIsNonInterleaved == 0
        && format.mBitsPerChannel == 32
}
