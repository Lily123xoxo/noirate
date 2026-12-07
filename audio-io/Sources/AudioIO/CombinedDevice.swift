import CoreAudio
import Foundation

/// One private aggregate device holding the microphone (whose clock leads), a listen-only tap
/// on the speaker device and, optionally, the device cleaned sound is played to. Core Audio
/// keeps them all on the microphone's clock, so everything arrives in one IO callback.
///
/// Nothing here changes a default device or mutes anything. The tap and the aggregate are
/// private: no other app sees them, and Core Audio removes them if this process dies.
public final class CombinedDevice {
    public let tapID: AudioObjectID
    public let aggregateID: AudioObjectID
    public let rate: Double
    public let tapChannels: Int
    public let tapRate: Double
    public let inputLayout: StreamLayout
    public let outputLayout: StreamLayout
    private var destroyed = false

    private init(
        tapID: AudioObjectID, aggregateID: AudioObjectID, rate: Double, tapChannels: Int,
        tapRate: Double, inputLayout: StreamLayout, outputLayout: StreamLayout
    ) {
        self.tapID = tapID
        self.aggregateID = aggregateID
        self.rate = rate
        self.tapChannels = tapChannels
        self.tapRate = tapRate
        self.inputLayout = inputLayout
        self.outputLayout = outputLayout
    }

    public static func create(
        microphone: AudioDevice, speakers: AudioDevice, playTo: AudioDevice?
    ) throws -> CombinedDevice {
        // A tap on everything sent to the speaker device's first stream. `.unmuted` means it
        // only listens: the speakers keep playing exactly as before.
        let description = CATapDescription(
            excludingProcesses: [], deviceUID: speakers.uid, stream: 0)
        description.name = "noirate-io speaker tap"
        description.uuid = UUID()
        description.muteBehavior = .unmuted
        description.isPrivate = true

        var tapID = AudioObjectID(kAudioObjectUnknown)
        var status = AudioHardwareCreateProcessTap(description, &tapID)
        guard status == noErr, tapID != kAudioObjectUnknown else {
            throw NoirateIOError(
                "Could not listen to \(speakers.name) (Core Audio error \(statusText(status))). "
                    + "Check that the app running noirate-io is allowed in System Settings > "
                    + "Privacy & Security > Screen & System Audio Recording, then try again.")
        }

        var aggregateID = AudioObjectID(kAudioObjectUnknown)
        func undo() {
            if aggregateID != kAudioObjectUnknown { AudioHardwareDestroyAggregateDevice(aggregateID) }
            AudioHardwareDestroyProcessTap(tapID)
        }

        do {
            var tapFormat = AudioStreamBasicDescription()
            var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
            var addr = Property.address(kAudioTapPropertyFormat)
            status = AudioObjectGetPropertyData(tapID, &addr, 0, nil, &size, &tapFormat)
            guard status == noErr, tapFormat.mChannelsPerFrame > 0 else {
                throw NoirateIOError(
                    "Could not read the format of the speaker tap (Core Audio error "
                        + "\(statusText(status))). Start noirate-io again.")
            }

            // The microphone is the main sub-device: its clock drives the aggregate, so it
            // needs no drift compensation. The play device runs on its own clock and gets
            // resampled onto the microphone's; so does the tap.
            var subDevices: [[String: Any]] = [[kAudioSubDeviceUIDKey: microphone.uid]]
            if let playTo {
                subDevices.append([
                    kAudioSubDeviceUIDKey: playTo.uid,
                    kAudioSubDeviceDriftCompensationKey: true,
                ])
            }
            let composition: [String: Any] = [
                kAudioAggregateDeviceNameKey: "noirate-io",
                kAudioAggregateDeviceUIDKey: "noirate-io-" + UUID().uuidString,
                kAudioAggregateDeviceMainSubDeviceKey: microphone.uid,
                kAudioAggregateDeviceIsPrivateKey: true,
                kAudioAggregateDeviceIsStackedKey: false,
                kAudioAggregateDeviceTapAutoStartKey: true,
                kAudioAggregateDeviceSubDeviceListKey: subDevices,
                kAudioAggregateDeviceTapListKey: [
                    [
                        kAudioSubTapUIDKey: description.uuid.uuidString,
                        kAudioSubTapDriftCompensationKey: true,
                    ]
                ],
            ]
            status = AudioHardwareCreateAggregateDevice(composition as CFDictionary, &aggregateID)
            guard status == noErr, aggregateID != kAudioObjectUnknown else {
                aggregateID = AudioObjectID(kAudioObjectUnknown)
                // Can happen while devices come and go (sleep, wake, a device changing).
                throw NoirateIOError(
                    "Could not combine the microphone and the speaker tap into one device "
                        + "(Core Audio error \(statusText(status))). Check the devices are "
                        + "connected, then start noirate-io again.", tryAgain: true)
            }

            let rate = Property.float64(aggregateID, kAudioDevicePropertyNominalSampleRate) ?? 0
            if rate != Double(BlockFormat.rate) {
                throw NoirateIOError(
                    "The combined device runs at \(Int(rate)) Hz, but noirate-io needs "
                        + "\(BlockFormat.rate) Hz. Set \(microphone.name) to \(BlockFormat.rate) Hz "
                        + "in Audio MIDI Setup, then try again.")
            }

            // Work out which stream is which from the aggregate's own sub-device order,
            // rather than assuming [microphone, tap]: a play device's inputs sit between them.
            let order = Property.strings(aggregateID, kAudioAggregateDevicePropertyFullSubDeviceList)
            var inputs = [microphone.uid: LayoutPart(owner: .microphone, streams: microphone.inputStreams)]
            var outputs = [microphone.uid: LayoutPart(owner: .microphone, streams: microphone.outputStreams)]
            if let playTo {
                inputs[playTo.uid] = LayoutPart(owner: .playDevice, streams: playTo.inputStreams)
                outputs[playTo.uid] = LayoutPart(owner: .playDevice, streams: playTo.outputStreams)
            }
            let inputLayout = try StreamLayout.build(
                subDeviceOrder: order, subDevices: inputs,
                taps: [LayoutPart(owner: .speakerTap, streams: [Int(tapFormat.mChannelsPerFrame)])],
                actual: Property.streamChannels(aggregateID, kAudioObjectPropertyScopeInput))
            let outputLayout = try StreamLayout.build(
                subDeviceOrder: order, subDevices: outputs, taps: [],
                actual: Property.streamChannels(aggregateID, kAudioObjectPropertyScopeOutput))

            // The IO callback reads and writes raw Float32; make sure that is what it gets.
            for scope in [kAudioObjectPropertyScopeInput, kAudioObjectPropertyScopeOutput] {
                for format in Property.virtualFormats(aggregateID, scope) {
                    let isFloat32 =
                        format.mFormatID == kAudioFormatLinearPCM
                        && format.mFormatFlags & kAudioFormatFlagIsFloat != 0
                        && format.mFormatFlags & kAudioFormatFlagIsNonInterleaved == 0
                        && format.mBitsPerChannel == 32
                    if !isFloat32 {
                        throw NoirateIOError(
                            "A stream of the combined device is not 32-bit float audio, which "
                                + "noirate-io expects. Start noirate-io again; if it keeps happening, "
                                + "this is a bug.")
                    }
                }
            }

            return CombinedDevice(
                tapID: tapID, aggregateID: aggregateID, rate: rate,
                tapChannels: Int(tapFormat.mChannelsPerFrame), tapRate: tapFormat.mSampleRate,
                inputLayout: inputLayout, outputLayout: outputLayout)
        } catch {
            undo()
            throw error
        }
    }

    /// Removes the aggregate, then the tap. Safe to call more than once.
    public func destroy() {
        if destroyed { return }
        destroyed = true
        AudioHardwareDestroyAggregateDevice(aggregateID)
        AudioHardwareDestroyProcessTap(tapID)
    }
}
