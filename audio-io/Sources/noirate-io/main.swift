// noirate-io: device work for noirate. No sound processing happens here.
//
//   noirate-io devices
//       JSON on standard output: the microphone, the speaker device that would be tapped,
//       and the devices sound could be played to.
//   noirate-io stream [--play-to <uid>] [--mic <uid>] [--speakers <uid>]
//       One JSON line, then raw capture blocks on standard output. With --play-to, reads
//       cleaned blocks from standard input and plays them to that device.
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
    Run `noirate-io devices` to see device UIDs.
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
}

func parseStreamOptions(_ arguments: ArraySlice<String>) -> StreamOptions {
    var options = StreamOptions()
    var rest = arguments
    while let flag = rest.popFirst() {
        guard ["--play-to", "--mic", "--speakers"].contains(flag) else {
            fail("Unknown option \(flag).\n\(usage)", code: ExitCode.usage)
        }
        guard let value = rest.popFirst(), !value.hasPrefix("--") else {
            fail("\(flag) needs a device UID after it.\n\(usage)", code: ExitCode.usage)
        }
        switch flag {
        case "--play-to": options.playTo = value
        case "--mic": options.mic = value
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
    case stdinClosed = 1, stdoutClosed, signal, deviceStopped

    var text: String {
        switch self {
        case .stdinClosed: "standard input closed"
        case .stdoutClosed: "standard output closed"
        case .signal: "asked to stop"
        case .deviceStopped:
            "the combined device stopped delivering sound. The microphone or speakers may have "
                + "been unplugged or changed; start noirate-io again"
        }
    }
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

    // ---- the combined device
    let combined: CombinedDevice
    do {
        combined = try CombinedDevice.create(microphone: mic, speakers: speakers, playTo: playTo)
    } catch {
        let tryAgain = (error as? NoirateIOError)?.tryAgain ?? false
        fail("\(error)", code: tryAgain ? ExitCode.tryAgain : ExitCode.failure)
    }
    cleanups.append { combined.destroy() }

    say("Microphone: \(mic.name). Listening to: \(speakers.name) (\(combined.tapChannels) channels at \(Int(combined.tapRate)) Hz).")
    if let playTo { say("Playing to: \(playTo.name), all \(playTo.outputChannels) outputs.") }
    say("Input streams: \(combined.inputLayout).")
    say("Output streams: \(combined.outputLayout).")
    if !combined.inputLayout.streams(of: .playDevice).isEmpty {
        say("The play device's own input streams are ignored.")
    }

    // ---- rings and the IO callback
    let captureRing = FloatRing(capacity: BlockFormat.frames * BlockPump.channels * 50)  // 500 ms
    let playRing = playTo.map { _ in FloatRing(capacity: BlockFormat.frames * 32) }  // 320 ms
    let pump: BlockPump
    do {
        pump = try BlockPump(
            inputLayout: combined.inputLayout, outputLayout: combined.outputLayout,
            captureRing: captureRing, playRing: playRing,
            maxQueuedPlayBlocks: 10)  // 100 ms of added delay at most
    } catch {
        fail("\(error)")
    }

    // A nil queue: the block runs directly on Core Audio's real-time IO thread.
    var procID: AudioDeviceIOProcID?
    let status = AudioDeviceCreateIOProcIDWithBlock(&procID, combined.aggregateID, nil) {
        _, input, inputTime, output, _ in
        pump.process(input: input, inputTime: inputTime, output: output)
    }
    guard status == noErr, let procID else {
        fail(
            "Could not attach to the combined device (Core Audio error \(statusText(status))). Start noirate-io again.",
            code: ExitCode.tryAgain)
    }
    cleanups.append { AudioDeviceDestroyIOProcID(combined.aggregateID, procID) }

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
            } else {
                usleep(2000)
            }
        }
    }
    writer.qualityOfService = .userInteractive
    writer.start()

    // ---- standard input reader: whole cleaned blocks into the play ring
    let readerDrops = Atomic<Int>(0)
    if let playRing {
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
                // Only full when the device is not taking blocks at all; drop the newest.
                if !playRing.write(block, count: BlockFormat.frames) {
                    readerDrops.wrappingAdd(1, ordering: .relaxed)
                }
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
        var captureDrops = 0, underruns = 0, playDrops = 0, gaps = 0
    }
    func counts() -> Counts {
        Counts(
            captureDrops: pump.capture.droppedBlocks.load(ordering: .relaxed),
            underruns: pump.play?.underruns.load(ordering: .relaxed) ?? 0,
            playDrops: (pump.play?.droppedBlocks.load(ordering: .relaxed) ?? 0)
                + readerDrops.load(ordering: .relaxed),
            gaps: pump.inputGaps.load(ordering: .relaxed))
    }
    func describe(_ c: Counts) -> String {
        var parts: [String] = []
        if c.captureDrops > 0 { parts.append("\(c.captureDrops) capture blocks dropped because standard output was not read fast enough") }
        if c.underruns > 0 { parts.append("\(c.underruns) times silence was played because no cleaned block was waiting") }
        if c.playDrops > 0 { parts.append("\(c.playDrops) cleaned blocks dropped to keep the delay under 100 ms") }
        if c.gaps > 0 { parts.append("\(c.gaps) gaps in the input from Core Audio") }
        return parts.isEmpty ? "no problems" : parts.joined(separator: "; ")
    }

    var reported = Counts()
    var lastCallbacks = 0
    var stalledSeconds = 0
    while stopper.semaphore.wait(timeout: .now() + 1) == .timedOut {
        let now = counts()
        if now != reported {
            let delta = Counts(
                captureDrops: now.captureDrops - reported.captureDrops,
                underruns: now.underruns - reported.underruns,
                playDrops: now.playDrops - reported.playDrops, gaps: now.gaps - reported.gaps)
            say("In the last second: \(describe(delta)).")
            reported = now
        }
        let callbacks = pump.callbacks.load(ordering: .relaxed)
        stalledSeconds = callbacks == lastCallbacks ? stalledSeconds + 1 : 0
        lastCallbacks = callbacks
        if stalledSeconds >= 2 { stopper.stop(.deviceStopped) }
    }
    _ = signalSources

    let reason = StopReason(rawValue: stopper.reason.load(ordering: .acquiring)) ?? .signal
    runCleanups()  // stop the device, remove the callback, destroy the aggregate and the tap
    say("Stopped: \(reason.text). In total: \(describe(counts())).")
    exit(reason == .deviceStopped ? ExitCode.tryAgain : ExitCode.ok)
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
