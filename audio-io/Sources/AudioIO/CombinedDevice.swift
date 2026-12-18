import CoreAudio
import Foundation

/// One private aggregate device holding the microphone (whose clock leads) and a listen-only
/// tap on the speaker device. Core Audio keeps the tap on the microphone's clock, so both
/// arrive in one IO callback. The device cleaned sound is played to is not part of it: it has
/// its own IO procedure on its own clock (`PlayDevice`).
///
/// Nothing here changes a default device or mutes anything. The tap and the aggregate are
/// private: no other app sees them, and Core Audio removes them if this process dies.
///
/// The tap can leave some programs out (`leavingOut`, see `LeftOut`), so their sound is not
/// in the speaker feed. Which processes that means changes while the tap runs: a program is
/// only listed by Core Audio once it opens a sound device. `watchLeftOut` keeps the tap in
/// step.
public final class CombinedDevice {
    public let tapID: AudioObjectID
    public let aggregateID: AudioObjectID
    public let rate: Double
    public let tapChannels: Int
    public let tapRate: Double
    public let inputLayout: StreamLayout
    /// Frames per IO callback on the combined device, 512 if it does not say.
    public let bufferFrames: Int
    /// Bundle identifier prefixes of the programs kept out of the speaker feed. Empty: none.
    public let leavingOut: [String]
    private var destroyed = false

    // Everything below is only touched on `leftOutQueue` once `create` has returned.
    private let leftOutQueue = DispatchQueue(label: "noirate-io.left-out")
    private let tapDescription: CATapDescription
    private var leftOut: [AudioProcess]
    private var leftOutProblem: String?
    private var leftOutReport: ((String) -> Void)?
    private var processListListener: AudioObjectPropertyListenerBlock?

    private init(
        tapID: AudioObjectID, aggregateID: AudioObjectID, rate: Double, tapChannels: Int,
        tapRate: Double, inputLayout: StreamLayout, bufferFrames: Int, leavingOut: [String],
        tapDescription: CATapDescription, leftOut: [AudioProcess]
    ) {
        self.tapID = tapID
        self.aggregateID = aggregateID
        self.rate = rate
        self.tapChannels = tapChannels
        self.tapRate = tapRate
        self.inputLayout = inputLayout
        self.bufferFrames = bufferFrames
        self.leavingOut = leavingOut
        self.tapDescription = tapDescription
        self.leftOut = leftOut
    }

    public static func create(
        microphone: AudioDevice, speakers: AudioDevice, leavingOut: [String] = []
    ) throws -> CombinedDevice {
        // A tap on everything sent to the speaker device's first stream, except what the
        // programs to leave out send there. `.unmuted` means it only listens: the speakers
        // keep playing exactly as before, those programs included.
        let leftOut = LeftOut.covered(LeftOut.running(), by: leavingOut)
        let description = CATapDescription(
            excludingProcesses: leftOut.map(\.id), deviceUID: speakers.uid, stream: 0)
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
            // needs no drift compensation. The tap is resampled onto the microphone's clock.
            let subDevices: [[String: Any]] = [[kAudioSubDeviceUIDKey: microphone.uid]]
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

            // Work out which stream is which from the aggregate's own sub-device order, rather
            // than assuming [microphone, tap].
            let order = Property.strings(aggregateID, kAudioAggregateDevicePropertyFullSubDeviceList)
            let inputLayout = try StreamLayout.build(
                subDeviceOrder: order,
                subDevices: [microphone.uid: LayoutPart(owner: .microphone, streams: microphone.inputStreams)],
                taps: [LayoutPart(owner: .speakerTap, streams: [Int(tapFormat.mChannelsPerFrame)])],
                actual: Property.streamChannels(aggregateID, kAudioObjectPropertyScopeInput))

            // The IO callback reads raw Float32; make sure that is what it gets. Its outputs (a
            // headset microphone's own, if any) are only ever zeroed, whatever their format.
            for format in Property.virtualFormats(aggregateID, kAudioObjectPropertyScopeInput) {
                if !isFloat32(format) {
                    throw NoirateIOError(
                        "A stream of the combined device is not 32-bit float audio, which "
                            + "noirate-io expects. Start noirate-io again; if it keeps happening, "
                            + "this is a bug.")
                }
            }

            return CombinedDevice(
                tapID: tapID, aggregateID: aggregateID, rate: rate,
                tapChannels: Int(tapFormat.mChannelsPerFrame), tapRate: tapFormat.mSampleRate,
                inputLayout: inputLayout,
                bufferFrames: Int(Property.uint32(aggregateID, kAudioDevicePropertyBufferFrameSize) ?? 512),
                leavingOut: leavingOut, tapDescription: description, leftOut: leftOut)
        } catch {
            undo()
            throw error
        }
    }

    // MARK: - Programs left out of the speaker feed

    /// Keeps the tap leaving out the right processes for as long as it lives. Core Audio
    /// says when its list of programs changes; `checkLeftOut` is the same look, for a
    /// caller's own once-a-second round, in case a change is ever not announced. `report`
    /// gets a sentence now, and another each time what is left out changes or cannot be
    /// changed. Does nothing when there is nothing to leave out.
    public func watchLeftOut(report: @escaping (String) -> Void) {
        guard !leavingOut.isEmpty else { return }
        leftOutQueue.sync {
            leftOutReport = report
            report(LeftOut.sentence(leftOut, prefixes: leavingOut))
            let listener: AudioObjectPropertyListenerBlock = { [weak self] _, _ in self?.refreshLeftOut() }
            var addr = Property.address(kAudioHardwarePropertyProcessObjectList)
            let status = AudioObjectAddPropertyListenerBlock(Property.system, &addr, leftOutQueue, listener)
            if status == noErr {
                processListListener = listener
            } else {
                report(
                    "Core Audio would not say when its list of programs changes (error "
                        + "\(statusText(status))); looking once a second instead.")
            }
            // A program may have opened a device between the tap's creation and now.
            refreshLeftOut()
        }
    }

    /// Looks again now. Safe from any thread except inside `report`.
    public func checkLeftOut() {
        guard !leavingOut.isEmpty else { return }
        leftOutQueue.sync { refreshLeftOut() }
    }

    /// On `leftOutQueue`. Tells the tap the processes to leave out if they are not the ones
    /// it has, then reads the tap's own list back, so the log says what the tap does, not
    /// what was asked of it.
    private func refreshLeftOut() {
        if destroyed { return }
        let wanted = LeftOut.covered(LeftOut.running(), by: leavingOut)
        if wanted == leftOut && leftOutProblem == nil { return }

        var problem: String? = nil
        tapDescription.processes = wanted.map(\.id)
        var addr = Property.address(kAudioTapPropertyDescription)
        var reference = tapDescription
        var status = withUnsafePointer(to: &reference) {
            AudioObjectSetPropertyData(
                tapID, &addr, 0, nil, UInt32(MemoryLayout<CATapDescription>.size), $0)
        }
        if status != noErr {
            problem =
                "Could not change which programs the speaker tap leaves out (Core Audio error "
                + "\(statusText(status))). Until this works their sound may be in the speaker "
                + "feed; trying again every second."
        } else {
            var current: CATapDescription? = nil
            var size = UInt32(MemoryLayout<CATapDescription?>.size)
            status = withUnsafeMutablePointer(to: &current) {
                AudioObjectGetPropertyData(tapID, &addr, 0, nil, &size, $0)
            }
            let has = Set(current?.processes ?? [])
            if status != noErr || has != Set(wanted.map(\.id)) {
                problem =
                    "The speaker tap did not take the programs to leave out: it lists "
                    + "\(has.count) where \(wanted.count) were given (Core Audio error "
                    + "\(statusText(status))). Until this works their sound may be in the "
                    + "speaker feed; trying again every second."
            }
        }

        if let problem {
            // Said once per distinct problem, not once a second.
            if problem != leftOutProblem { leftOutReport?(problem) }
            leftOutProblem = problem
            return
        }
        leftOutProblem = nil
        leftOut = wanted
        leftOutReport?(LeftOut.sentence(wanted, prefixes: leavingOut))
    }

    /// Removes the aggregate, then the tap. Safe to call more than once.
    public func destroy() {
        // Stop looking first, so nothing sets a property on a tap that is gone.
        leftOutQueue.sync {
            if let listener = processListListener {
                var addr = Property.address(kAudioHardwarePropertyProcessObjectList)
                AudioObjectRemovePropertyListenerBlock(Property.system, &addr, leftOutQueue, listener)
                processListListener = nil
            }
            leftOutReport = nil
        }
        if destroyed { return }
        destroyed = true
        AudioHardwareDestroyAggregateDevice(aggregateID)
        AudioHardwareDestroyProcessTap(tapID)
    }
}
