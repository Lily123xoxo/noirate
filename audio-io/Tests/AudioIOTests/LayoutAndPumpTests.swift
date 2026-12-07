import CoreAudio
import XCTest

@testable import AudioIO

final class StreamLayoutTests: XCTestCase {
    let mic = LayoutPart(owner: .microphone, streams: [1])
    let tap = LayoutPart(owner: .speakerTap, streams: [2])

    func testMicrophoneThenTap() throws {
        let layout = try StreamLayout.build(
            subDeviceOrder: ["mic"], subDevices: ["mic": mic], taps: [tap], actual: [1, 2])
        XCTAssertEqual(layout.first(of: .microphone)?.streamIndex, 0)
        XCTAssertEqual(layout.first(of: .speakerTap)?.streamIndex, 1)
    }

    func testPlayDeviceInputsSitBetweenMicrophoneAndTap() throws {
        // BlackHole 2ch has a 2-channel input stream of its own; taps come after all devices.
        let blackHole = LayoutPart(owner: .playDevice, streams: [2])
        let layout = try StreamLayout.build(
            subDeviceOrder: ["mic", "bh"], subDevices: ["mic": mic, "bh": blackHole], taps: [tap],
            actual: [1, 2, 2])
        XCTAssertEqual(layout.first(of: .microphone)?.streamIndex, 0)
        XCTAssertEqual(layout.first(of: .playDevice)?.streamIndex, 1)
        XCTAssertEqual(layout.first(of: .speakerTap)?.streamIndex, 2)
    }

    func testFollowsTheAggregatesOrderNotTheMainDevice() throws {
        // What the 2026-12-07 probe showed: [other device, microphone] + tap -> [2, 1, 2].
        let other = LayoutPart(owner: .playDevice, streams: [2])
        let layout = try StreamLayout.build(
            subDeviceOrder: ["other", "mic"], subDevices: ["mic": mic, "other": other],
            taps: [tap], actual: [2, 1, 2])
        XCTAssertEqual(layout.first(of: .microphone)?.streamIndex, 1)
        XCTAssertEqual(layout.first(of: .speakerTap)?.streamIndex, 2)
    }

    func testMultiStreamDevicesAndEmptySides() throws {
        let headset = LayoutPart(owner: .microphone, streams: [])  // output side: none
        let play = LayoutPart(owner: .playDevice, streams: [2, 2])
        let layout = try StreamLayout.build(
            subDeviceOrder: ["mic", "play"], subDevices: ["mic": headset, "play": play], taps: [],
            actual: [2, 2])
        XCTAssertEqual(layout.streams(of: .playDevice).map(\.streamIndex), [0, 1])
        XCTAssertNil(layout.first(of: .microphone))
    }

    func testRefusesAMismatch() {
        XCTAssertThrowsError(
            try StreamLayout.build(
                subDeviceOrder: ["mic"], subDevices: ["mic": mic], taps: [tap], actual: [2, 1]))
        XCTAssertThrowsError(
            try StreamLayout.build(
                subDeviceOrder: ["mic", "stranger"], subDevices: ["mic": mic], taps: [tap],
                actual: [1, 2]))
        XCTAssertThrowsError(
            try StreamLayout.build(
                subDeviceOrder: [], subDevices: ["mic": mic], taps: [tap], actual: [2]))
    }
}

/// A buffer list owning its sample memory, for feeding BlockPump without hardware.
final class FakeBuffers {
    let list: UnsafeMutableAudioBufferListPointer
    var storage: [UnsafeMutablePointer<Float>] = []

    init(channels: [Int], frames: Int, fill: (_ stream: Int, _ index: Int) -> Float) {
        list = AudioBufferList.allocate(maximumBuffers: channels.count)
        for (stream, count) in channels.enumerated() {
            let data = UnsafeMutablePointer<Float>.allocate(capacity: frames * count)
            for i in 0..<(frames * count) { data[i] = fill(stream, i) }
            storage.append(data)
            list[stream] = AudioBuffer(
                mNumberChannels: UInt32(count), mDataByteSize: UInt32(frames * count * 4),
                mData: data)
        }
    }

    func samples(_ stream: Int) -> [Float] {
        Array(UnsafeBufferPointer(start: storage[stream], count: Int(list[stream].mDataByteSize) / 4))
    }

    deinit {
        storage.forEach { $0.deallocate() }
        free(list.unsafeMutablePointer)
    }
}

final class BlockPumpTests: XCTestCase {
    func entries(_ items: [(StreamOwner, Int)]) -> StreamLayout {
        StreamLayout(entries: items.enumerated().map {
            StreamLayout.Entry(owner: $0.element.0, streamIndex: $0.offset, channels: $0.element.1)
        })
    }

    func testCapturesMicAndTapAroundThePlayDevicesInputs() {
        // Input streams: mic (1), BlackHole's own input (2, ignored), tap (2).
        let input = entries([(.microphone, 1), (.playDevice, 2), (.speakerTap, 2)])
        let output = entries([(.playDevice, 2)])
        let captureRing = FloatRing(capacity: 480 * 3 * 4)
        let pump = try! BlockPump(
            inputLayout: input, outputLayout: output, captureRing: captureRing, playRing: nil,
            maxQueuedPlayBlocks: 10)
        let frames = 512
        let buffers = FakeBuffers(channels: [1, 2, 2], frames: frames) { stream, i in
            switch stream {
            case 0: Float(i)  // mic: frame number
            case 1: -99  // BlackHole input: must not appear
            default: i % 2 == 0 ? 1000 + Float(i / 2) : 2000 + Float(i / 2)  // tap L, R
            }
        }
        pump.process(input: buffers.list.unsafePointer, inputTime: nil, output: nil)
        XCTAssertEqual(captureRing.availableToRead, 480 * 3, "512 frames: one whole block so far")
        var block = [Float](repeating: 0, count: 480 * 3)
        XCTAssertTrue(captureRing.read(into: &block, count: block.count))
        XCTAssertEqual(Array(block.prefix(6)), [0, 1000, 2000, 1, 1001, 2001])
        XCTAssertEqual(Array(block.suffix(3)), [479, 1479, 2479])
        XCTAssertFalse(block.contains(-99))
    }

    func testPlaysToEveryChannelOfThePlayDeviceOnlyAndSilencesTheRest() {
        // Output streams: a headset microphone's own output (2), then the play device (2).
        let input = entries([(.microphone, 1), (.speakerTap, 2)])
        let output = entries([(.microphone, 2), (.playDevice, 2)])
        let playRing = FloatRing(capacity: 480 * 32)
        let pump = try! BlockPump(
            inputLayout: input, outputLayout: output, captureRing: FloatRing(capacity: 4096),
            playRing: playRing, maxQueuedPlayBlocks: 10)
        let block = (0..<480).map { Float($0) / 100 - 2 }  // runs from -2 to 2.79: needs clamping
        playRing.write(block, count: 480)
        playRing.write([Float](repeating: 0.25, count: 480), count: 480)  // playing waits for two

        let out = FakeBuffers(channels: [2, 2], frames: 512) { _, _ in 0.7 }  // stale garbage
        pump.process(input: nil, inputTime: nil, output: out.list.unsafeMutablePointer)
        XCTAssertEqual(out.samples(0), [Float](repeating: 0, count: 1024), "not the play device")
        let played = out.samples(1)
        for frame in 0..<480 {
            let expected = clampSample(block[frame])
            XCTAssertEqual(played[2 * frame], expected)
            XCTAssertEqual(played[2 * frame + 1], expected)
        }
        XCTAssertEqual(
            Array(played[960...]), [Float](repeating: 0.25, count: 64), "then the next block")
        XCTAssertTrue(played.allSatisfy { $0 >= -1 && $0 <= 1 })
    }

    func testCaptureOnlySilencesAnyOutputs() {
        let pump = try! BlockPump(
            inputLayout: entries([(.microphone, 1), (.speakerTap, 2)]),
            outputLayout: entries([(.microphone, 2)]), captureRing: FloatRing(capacity: 4096),
            playRing: nil, maxQueuedPlayBlocks: 10)
        let out = FakeBuffers(channels: [2], frames: 64) { _, _ in 0.7 }
        pump.process(input: nil, inputTime: nil, output: out.list.unsafeMutablePointer)
        XCTAssertEqual(out.samples(0), [Float](repeating: 0, count: 128))
    }

    func testRefusesToPlayWithoutPlayStreams() {
        XCTAssertThrowsError(
            try BlockPump(
                inputLayout: entries([(.microphone, 1), (.speakerTap, 2)]),
                outputLayout: entries([]), captureRing: FloatRing(capacity: 4096),
                playRing: FloatRing(capacity: 4096), maxQueuedPlayBlocks: 10))
    }
}
