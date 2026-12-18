// noirate-io: device work for noirate. No sound processing happens here.
//
//   noirate-io devices
//       JSON on standard output: the microphone, the speaker device that would be tapped,
//       and the devices sound could be played to.
//   noirate-io stream [--play-to <uid>] [--mic <uid>] [--speakers <uid>]
//                     [--leave-out <bundle identifier prefix>]...
//       One JSON line, then raw capture blocks on standard output. With --play-to, reads
//       cleaned blocks from standard input and plays them to that device. With --leave-out,
//       the sound of programs whose bundle identifier starts that way is kept out of the
//       speaker feed (see "Leaving Discord out of the speaker feed" in DESIGN.md).
//
// Exit codes: 0 a normal stop, 1 a failure a person has to fix, 2 the devices are not
// delivering sound right now (waiting and starting again may fix it), 64 bad usage.
//
// Block format and safety rules are in DESIGN.md.

import AudioIO
import CoreAudio
import Foundation
import Synchronization

// MARK: - Messages

func say(_ message: String) {
    FileHandle.standardError.write(("noirate-io: " + message + "\n").data(using: .utf8)!)
}

/// Undo steps for anything created in Core Audio, run in reverse before exiting.
nonisolated(unsafe) var cleanups: [() -> Void] = []

func runCleanups() {
    while let step = cleanups.popLast() { step() }
}

/// Exit codes. The live tool tells them apart: on `tryAgain` it waits and starts noirate-io
/// again; on `failure` it stops, because a person has to fix something first.
enum ExitCode {
    static let ok: Int32 = 0
    static let failure: Int32 = 1
    /// The devices are not delivering sound right now: asleep, unplugged or changing.
    static let tryAgain: Int32 = 2
    static let usage: Int32 = 64
}

func fail(_ message: String, code: Int32 = ExitCode.failure) -> Never {
    runCleanups()
    say(message)
    exit(code)
}

let usage = """
    Usage:
      noirate-io devices
      noirate-io stream [--play-to <device uid>] [--mic <device uid>] [--speakers <device uid>]
                        [--leave-out <bundle identifier prefix>]...
    Run `noirate-io devices` to see device UIDs. --leave-out keeps the sound of programs
    whose bundle identifier starts that way (com.hnc.Discord, say) out of the speaker feed.
    """

// MARK: - devices

func deviceRef(_ device: AudioDevice?) -> Any {
    guard let device else { return NSNull() }
    return ["name": device.name, "uid": device.uid]
}

func runDevices() -> Never {
    let speakers = Devices.speakers()
    let report: [String: Any] = [
        "microphone": deviceRef(Devices.defaultMicrophone()),
        "speakers": deviceRef(speakers),
        "play_to": Devices.playTargets(excluding: speakers).map {
            [
                "name": $0.name, "uid": $0.uid, "channels": $0.outputChannels,
                "virtual": $0.isVirtual,
            ] as [String: Any]
        },
    ]
    do {
        var data = try JSONSerialization.data(
            withJSONObject: report, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
        data.append(0x0A)
        FileHandle.standardOutput.write(data)
    } catch {
        fail("Could not write the device list as JSON: \(error).")
    }
    exit(0)
}

// MARK: - stream: options

struct StreamOptions {
    var playTo: String?
    var mic: String?
    var speakers: String?
    /// Bundle identifier prefixes of programs to keep out of the speaker feed.
    var leaveOut: [String] = []
}

func parseStreamOptions(_ arguments: ArraySlice<String>) -> StreamOptions {
    var options = StreamOptions()
    var rest = arguments
    while let flag = rest.popFirst() {
        guard ["--play-to", "--mic", "--speakers", "--leave-out"].contains(flag) else {
            fail("Unknown option \(flag).\n\(usage)", code: ExitCode.usage)
        }
        guard let value = rest.popFirst(), !value.isEmpty, !value.hasPrefix("--") else {
            let what = flag == "--leave-out" ? "the start of a bundle identifier" : "a device UID"
            fail("\(flag) needs \(what) after it.\n\(usage)", code: ExitCode.usage)
        }
        switch flag {
        case "--play-to": options.playTo = value
        case "--mic": options.mic = value
        case "--leave-out": options.leaveOut.append(value)
        default: options.speakers = value
        }
    }
    return options
}

func findDevice(_ uid: String, _ role: String) -> AudioDevice {
    guard let device = Devices.device(uid: uid) else {
        fail("No device has the UID \(uid) (given for \(role)). Run `noirate-io devices` to see them.")
    }
    return device
}

// MARK: - stream: stopping

enum StopReason: Int {
    case stdinClosed = 1, stdoutClosed, signal, deviceStopped, playDeviceStopped

    var text: String {
        switch self {
        case .stdinClosed: "standard input closed"
        case .stdoutClosed: "standard output closed"
        case .signal: "asked to stop"
        case .deviceStopped:
            "the combined device stopped delivering sound. The microphone or speakers may have "
                + "been unplugged or changed; start noirate-io again"
        case .playDeviceStopped:
            "the device being played to stopped taking sound. It may have been removed or "
                + "changed; start noirate-io again"
        }
    }

    /// Stops that waiting and starting again may fix.
    var tryAgain: Bool { self == .deviceStopped || self == .playDeviceStopped }
}

final class Stopper: @unchecked Sendable {
    let reason = Atomic<Int>(0)
    let semaphore = DispatchSemaphore(value: 0)

    /// The first reason wins.
    func stop(_ why: StopReason) {
        if reason.compareExchange(expected: 0, desired: why.rawValue, ordering: .acquiringAndReleasing)
            .exchanged
        {
            semaphore.signal()
        }
    }

    var isStopping: Bool { reason.load(ordering: .acquiring) != 0 }
}

/// Writes all of `count` bytes to a file descriptor. False if it closed or failed.
func writeAll(_ fd: Int32, _ bytes: UnsafeRawPointer, _ count: Int) -> Bool {
    var done = 0
    while done < count {
        let n = write(fd, bytes + done, count - done)
        if n > 0 {
            done += n
        } else if n < 0 && errno == EINTR {
            continue
        } else {
            return false
        }
    }
    return true
}

// MARK: - stream

func runStream(_ options: StreamOptions) -> Never {
    // A closed pipe should show up as a failed write, not kill the process before cleanup.
    signal(SIGPIPE, SIG_IGN)

    // ---- devices
    // No default device can be a moment in a device change or a wake, so these two say
    // "try again". A UID that was given and is not found is a mistake, and does not.
    guard let mic = options.mic.map({ findDevice($0, "--mic") }) ?? Devices.defaultMicrophone()
    else { fail("There is no default microphone. Connect one, or pass --mic <uid>.", code: ExitCode.tryAgain) }
    if mic.inputChannels == 0 {
        fail("\(mic.name) has no inputs, so it cannot be the microphone. Pass --mic <uid>.")
    }
    guard let speakers = options.speakers.map({ findDevice($0, "--speakers") }) ?? Devices.speakers()
    else { fail("No speaker device was found to listen to. Pass --speakers <uid>.", code: ExitCode.tryAgain) }
    if speakers.outputChannels == 0 {
        fail("\(speakers.name) has no outputs, so there is nothing to listen to. Pass --speakers <uid>.")
    }
    if mic.nominalRate != Double(BlockFormat.rate) {
        fail(
            "\(mic.name) runs at \(Int(mic.nominalRate)) Hz, but noirate-io needs \(BlockFormat.rate) Hz. "
                + "Set it to \(BlockFormat.rate) Hz in Audio MIDI Setup, then try again.")
    }

    var playTo: AudioDevice? = nil
    if let uid = options.playTo {
        let device = findDevice(uid, "--play-to")
        // Safety: cleaned sound must never go back out into the room.
        let roomDevices = [speakers.uid, Devices.defaultOutput()?.uid, Devices.defaultSystemOutput()?.uid]
        if roomDevices.contains(device.uid) {
            fail(
                "Refusing to play to \(device.name): it is the speaker device or a default output, "
                    + "so the sound would reach the room. Play to a virtual device such as "
                    + "BlackHole 2ch instead.")
        }
        if device.uid == mic.uid {
            fail("\(device.name) is also the microphone. Choose a different device to play to.")
        }
        if device.outputChannels == 0 {
            fail("\(device.name) has no outputs, so nothing can be played to it. Choose another device.")
        }
        if device.nominalRate != Double(BlockFormat.rate) {
            fail(
                "\(device.name) runs at \(Int(device.nominalRate)) Hz, but noirate-io needs "
                    + "\(BlockFormat.rate) Hz. Set it to \(BlockFormat.rate) Hz in Audio MIDI Setup, "
                    + "then try again.")
        }
        playTo = device
    }

    do {
        try MicrophonePermission.ensure()
    } catch {
        fail("\(error)")
    }

    // ---- the combined device: the microphone and the speaker tap
    let combined: CombinedDevice
    do {
        combined = try CombinedDevice.create(
            microphone: mic, speakers: speakers, leavingOut: options.leaveOut)
    } catch {
        let tryAgain = (error as? NoirateIOError)?.tryAgain ?? false
        fail("\(error)", code: tryAgain ? ExitCode.tryAgain : ExitCode.failure)
    }
    cleanups.append { combined.destroy() }

    say("Microphone: \(mic.name). Listening to: \(speakers.name) (\(combined.tapChannels) channels at \(Int(combined.tapRate)) Hz).")
    say("Input streams: \(combined.inputLayout).")
    combined.watchLeftOut { say($0) }

    // ---- capture ring and the combined device's IO callback
    let captureRing = FloatRing(capacity: BlockFormat.frames * BlockPump.channels * 50)  // 500 ms
    // When each block is captured, written to Python, back and pushed: for the log only.
    let blockTimes = BlockTimes()
    let pump: BlockPump
    do {
        pump = try BlockPump(
            inputLayout: combined.inputLayout, captureRing: captureRing, times: blockTimes)
    } catch {
        fail("\(error)")
    }

    // A nil queue: the block runs directly on Core Audio's real-time IO thread.
    var procID: AudioDeviceIOProcID?
    let status = AudioDeviceCreateIOProcIDWithBlock(&procID, combined.aggregateID, nil) {
        _, input, inputTime, output, _ in
        pump.process(input: input, inputTime: inputTime, output: output, now: HostClock.now)
    }
    guard status == noErr, let procID else {
        fail(
            "Could not attach to the combined device (Core Audio error \(statusText(status))). Start noirate-io again.",
            code: ExitCode.tryAgain)
    }
    cleanups.append { AudioDeviceDestroyIOProcID(combined.aggregateID, procID) }

    // ---- the play device: its own IO callback on its own clock, fed through the clock bridge
    func milliseconds(_ frames: Double) -> String {
        String(format: "%.1f", frames * 1000 / Double(BlockFormat.rate))
    }
    var player: PlayDevice? = nil
    var playOutput: PlayOutput? = nil
    if let playTo {
        let bridge = ClockBridge(
            targetFrames: ClockBridge.targetFrames(
                playCallback: PlayDevice.bufferFrames(of: playTo), captureCallback: combined.bufferFrames),
            framesPerTick: Double(BlockFormat.rate) / HostClock.ticksPerSecond,
            captureCallback: combined.bufferFrames)
        let output = PlayOutput(bridge: bridge)
        let device: PlayDevice
        do {
            device = try PlayDevice.attach(playTo, output: output)
        } catch {
            let tryAgain = (error as? NoirateIOError)?.tryAgain ?? false
            fail("\(error)", code: tryAgain ? ExitCode.tryAgain : ExitCode.failure)
        }
        cleanups.append { device.destroy() }
        player = device
        playOutput = output
        say(
            "Playing to: \(playTo.name), all \(playTo.outputChannels) outputs, from its own IO callback "
                + "of \(device.bufferFrames) frames on its own clock (the combined device's callbacks "
                + "are \(combined.bufferFrames) frames).")
        say(
            "Clock bridge: holds \(milliseconds(bridge.targetFrames)) ms between the microphone's clock "
                + "and \(playTo.name)'s, resampling to follow the difference.")
        if let error = device.inputsOffError {
            say(
                "Core Audio would not let noirate-io leave \(playTo.name)'s inputs unread (error "
                    + "\(statusText(error))), so they are read and ignored. If the call hears gaps, "
                    + "this may be why.")
        }
    }

    // ---- header line, before any block
    let header =
        "{\"rate\": \(BlockFormat.rate), \"block\": \(BlockFormat.frames), "
        + "\"mic_channels\": \(BlockFormat.micChannels), "
        + "\"reference_channels\": \(BlockFormat.referenceChannels)}\n"
    let headerWritten = header.utf8CString.withUnsafeBufferPointer {
        writeAll(1, $0.baseAddress!, $0.count - 1)  // without the trailing NUL
    }
    if !headerWritten {
        runCleanups()
        say("Stopped before starting: standard output closed.")
        exit(ExitCode.ok)
    }

    let stopper = Stopper()

    // The play device first: it plays silence until the clock bridge has its target queued.
    // The cleanups stop it (`destroy`) after the combined device.
    if let player {
        do {
            try player.start()
        } catch {
            fail("\(error)", code: ExitCode.tryAgain)
        }
    }
    let startStatus = AudioDeviceStart(combined.aggregateID, procID)
    if startStatus != noErr {
        fail(
            "Could not start the combined device (Core Audio error \(statusText(startStatus))). Start noirate-io again.",
            code: ExitCode.tryAgain)
    }
    cleanups.append { AudioDeviceStop(combined.aggregateID, procID) }

    // ---- standard output writer: whole blocks from the capture ring
    let writer = Thread {
        let samples = BlockFormat.frames * BlockPump.channels
        let block = UnsafeMutablePointer<Float>.allocate(capacity: samples)
        // The pipe carries native floats; this is little-endian on every Mac noirate-io builds for.
        while !stopper.isStopping {
            if captureRing.read(into: block, count: samples) {
                if !writeAll(1, block, BlockFormat.captureBytes) {
                    stopper.stop(.stdoutClosed)
                    return
                }
                blockTimes.recordWritten(at: HostClock.now)
            } else {
                usleep(2000)
            }
        }
    }
    writer.qualityOfService = .userInteractive
    writer.start()

    // ---- standard input reader: whole cleaned blocks into the clock bridge
    let readerDrops = Atomic<Int>(0)
    if let bridge = playOutput?.bridge {
        let reader = Thread {
            let block = UnsafeMutablePointer<Float>.allocate(capacity: BlockFormat.frames)
            let raw = UnsafeMutableRawPointer(block)
            while true {
                var got = 0
                while got < BlockFormat.playBytes {
                    let n = read(0, raw + got, BlockFormat.playBytes - got)
                    if n > 0 {
                        got += n
                    } else if n < 0 && errno == EINTR {
                        continue
                    } else {
                        // End of input, or an error: a partial last block is never played.
                        stopper.stop(.stdinClosed)
                        return
                    }
                }
                let back = HostClock.now
                // Only full when the play device is not taking blocks at all; drop the newest.
                if !bridge.push(block, now: HostClock.now) {
                    readerDrops.wrappingAdd(1, ordering: .relaxed)
                }
                blockTimes.recordReturned(back: back, pushed: HostClock.now)
            }
        }
        reader.qualityOfService = .userInteractive
        reader.start()
    }

    // ---- signals
    signal(SIGINT, SIG_IGN)
    signal(SIGTERM, SIG_IGN)
    let signalQueue = DispatchQueue(label: "noirate-io.signals")
    let signalSources = [SIGINT, SIGTERM].map { number -> DispatchSourceSignal in
        let source = DispatchSource.makeSignalSource(signal: number, queue: signalQueue)
        source.setEventHandler { stopper.stop(.signal) }
        source.resume()
        return source
    }

    say("Streaming. Stop with Ctrl-C\(playTo == nil ? "" : " or by closing standard input").")

    // ---- wait, reporting problems at most once a second
    struct Counts: Equatable {
        var captureDrops = 0, underruns = 0, playDrops = 0, gaps = 0, playGaps = 0

        func since(_ b: Counts) -> Counts {
            Counts(
                captureDrops: captureDrops - b.captureDrops, underruns: underruns - b.underruns,
                playDrops: playDrops - b.playDrops, gaps: gaps - b.gaps,
                playGaps: playGaps - b.playGaps)
        }
    }
    func counts() -> Counts {
        let bridge = playOutput?.bridge
        return Counts(
            captureDrops: pump.capture.droppedBlocks.load(ordering: .relaxed),
            underruns: bridge?.underruns.load(ordering: .relaxed) ?? 0,
            playDrops: (bridge?.droppedBlocks.load(ordering: .relaxed) ?? 0)
                + readerDrops.load(ordering: .relaxed),
            gaps: pump.inputGaps.load(ordering: .relaxed),
            playGaps: playOutput?.timingGaps.load(ordering: .relaxed) ?? 0)
    }
    // The live tool counts some of these phrases (`helper.py`); change both together.
    func describe(_ c: Counts) -> String {
        var parts: [String] = []
        if c.captureDrops > 0 { parts.append("\(c.captureDrops) capture blocks dropped because standard output was not read fast enough") }
        if c.underruns > 0 { parts.append("\(c.underruns) times silence was played because no cleaned block was waiting") }
        if c.playDrops > 0 { parts.append("\(c.playDrops) cleaned blocks dropped to keep the delay down") }
        if c.gaps > 0 { parts.append("\(c.gaps) gaps in the input from Core Audio") }
        if c.playGaps > 0 { parts.append("\(c.playGaps) gaps in the play device's timing from Core Audio") }
        return parts.isEmpty ? "no problems" : parts.joined(separator: "; ")
    }
    // How the clock bridge is doing, so a session's log shows whether it holds.
    func bridgeReport(_ output: PlayOutput, seconds: Int) -> String {
        let bridge = output.bridge
        let spare = bridge.leastSpare.exchange(Int.max, ordering: .relaxed)
        let lead = output.leastLeadTicks.exchange(Int.max, ordering: .relaxed)
        var text = "Clock bridge over the last \(seconds) s: "
        if spare == Int.max {
            text += "not playing, waiting for cleaned blocks"
        } else {
            let ppm = Double(bridge.deviationPPB.load(ordering: .relaxed)) / 1000
            let held = Double(bridge.heldFrames.load(ordering: .relaxed))
            text +=
                "resampling by \(String(format: "%+.1f", ppm)) ppm (positive when the microphone's "
                + "clock runs faster), queue held at \(milliseconds(held)) ms against a target of "
                + "\(milliseconds(bridge.targetFrames)) ms, "
                + (spare >= 0
                    ? "at least \(milliseconds(Double(spare))) ms to spare before running empty"
                    : "ran empty at least once")
        }
        if lead != Int.max {
            text +=
                "; writes landed at least "
                + "\(String(format: "%.1f", HostClock.milliseconds(ticks: lead))) ms ahead of the "
                + "play device's clock"
        }
        return text + "."
    }

    // Where blocks spend their time: each run-empty described, and a line a minute.
    let timeOfDayFormat = DateFormatter()
    timeOfDayFormat.locale = Locale(identifier: "en_US_POSIX")
    timeOfDayFormat.dateFormat = "HH:mm:ss.SSS"
    func timeOfDay(_ ticks: UInt64) -> String {
        // Host time stops while the Mac sleeps, but noirate-io stops for a sleep too, so the
        // time since `ticks` is all awake time and the wall clock can be counted back by it.
        let ago = Double(ticksBetween(ticks, HostClock.now)) / HostClock.ticksPerSecond
        return timeOfDayFormat.string(from: Date(timeIntervalSinceNow: -ago))
    }
    let roundTrips = playOutput.map {
        RoundTripWatch(
            times: blockTimes, empties: $0.bridge.emptyLog,
            report: RoundTripReport(ticksPerSecond: HostClock.ticksPerSecond, timeOfDay: timeOfDay))
    }

    var reported = Counts()
    var lastCallbacks = 0
    var stalledSeconds = 0
    var lastPlayCallbacks = 0
    var playStalledSeconds = 0
    var secondsSinceBridgeReport = 0
    var nextBridgeReport = 10  // then once a minute
    while stopper.semaphore.wait(timeout: .now() + 1) == .timedOut {
        combined.checkLeftOut()
        let now = counts()
        if now != reported {
            say("In the last second: \(describe(now.since(reported))).")
            reported = now
        }
        for line in roundTrips?.tick(now: HostClock.now) ?? [] { say(line) }
        let callbacks = pump.callbacks.load(ordering: .relaxed)
        stalledSeconds = callbacks == lastCallbacks ? stalledSeconds + 1 : 0
        lastCallbacks = callbacks
        if stalledSeconds >= 2 { stopper.stop(.deviceStopped) }

        if let playOutput {
            let playCallbacks = playOutput.callbacks.load(ordering: .relaxed)
            playStalledSeconds = playCallbacks == lastPlayCallbacks ? playStalledSeconds + 1 : 0
            lastPlayCallbacks = playCallbacks
            if playStalledSeconds >= 2 { stopper.stop(.playDeviceStopped) }

            secondsSinceBridgeReport += 1
            if secondsSinceBridgeReport >= nextBridgeReport {
                say(bridgeReport(playOutput, seconds: secondsSinceBridgeReport))
                if let roundTrips {
                    say(roundTrips.minuteLine(seconds: secondsSinceBridgeReport, now: HostClock.now))
                }
                secondsSinceBridgeReport = 0
                nextBridgeReport = 60
            }
        }
    }
    _ = signalSources

    let reason = StopReason(rawValue: stopper.reason.load(ordering: .acquiring)) ?? .signal
    // Stop the devices, remove the callbacks, destroy the aggregate and the tap.
    runCleanups()
    for line in roundTrips?.tick(now: HostClock.now, stopping: true) ?? [] { say(line) }
    if let playOutput, secondsSinceBridgeReport > 0 {
        say(bridgeReport(playOutput, seconds: secondsSinceBridgeReport))
        if let roundTrips {
            say(roundTrips.minuteLine(seconds: secondsSinceBridgeReport, now: HostClock.now))
        }
    }
    // The live tool reports a failure with noirate-io's last line, so this one comes last.
    say("Stopped: \(reason.text). In total: \(describe(counts())).")
    exit(reason.tryAgain ? ExitCode.tryAgain : ExitCode.ok)
}

// MARK: - main

let arguments = CommandLine.arguments.dropFirst()
switch arguments.first {
case "devices" where arguments.count == 1:
    runDevices()
case "stream":
    runStream(parseStreamOptions(arguments.dropFirst()))
case "-h", "--help", "help":
    print(usage)
    exit(0)
default:
    fail(usage, code: ExitCode.usage)
}
