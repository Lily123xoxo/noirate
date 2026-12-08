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

    func testTapComesAfterEveryMicrophoneStream() throws {
        // A microphone device with two input streams: the tap follows both, and the first
        // microphone stream is the one used.
        let twoStreams = LayoutPart(owner: .microphone, streams: [2, 1])
        let layout = try StreamLayout.build(
            subDeviceOrder: ["mic"], subDevices: ["mic": twoStreams], taps: [tap], actual: [2, 1, 2])
        XCTAssertEqual(layout.streams(of: .microphone).map(\.streamIndex), [0, 1])
        XCTAssertEqual(layout.first(of: .microphone)?.channels, 2)
        XCTAssertEqual(layout.first(of: .speakerTap)?.streamIndex, 2)
    }

    func testMicrophoneWithNoStreamsOnThisSide() throws {
        let noInputs = LayoutPart(owner: .microphone, streams: [])
        let layout = try StreamLayout.build(
            subDeviceOrder: ["mic"], subDevices: ["mic": noInputs], taps: [tap], actual: [2])
        XCTAssertNil(layout.first(of: .microphone))
        XCTAssertEqual(layout.first(of: .speakerTap)?.streamIndex, 0)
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

    func testCapturesMicAndTapAsWholeBlocks() {
        // Input streams: a two-stream microphone device (1, then 2, ignored), then the tap (2).
        let input = entries([(.microphone, 1), (.microphone, 2), (.speakerTap, 2)])
        let captureRing = FloatRing(capacity: 480 * 3 * 4)
        let pump = try! BlockPump(inputLayout: input, captureRing: captureRing)
        let frames = 512
        let buffers = FakeBuffers(channels: [1, 2, 2], frames: frames) { stream, i in
            switch stream {
            case 0: Float(i)  // mic: frame number
            case 1: -99  // the microphone device's second stream: must not appear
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

    func testSilencesAnyOutputsTheCombinedDeviceHas() {
        // A headset microphone's own outputs are part of the combined device: keep them silent.
        let pump = try! BlockPump(
            inputLayout: entries([(.microphone, 1), (.speakerTap, 2)]),
            captureRing: FloatRing(capacity: 4096))
        let out = FakeBuffers(channels: [2], frames: 64) { _, _ in 0.7 }  // stale garbage
        pump.process(input: nil, inputTime: nil, output: out.list.unsafeMutablePointer)
        XCTAssertEqual(out.samples(0), [Float](repeating: 0, count: 128))
    }

    func testRefusesALayoutWithoutTheTap() {
        XCTAssertThrowsError(
            try BlockPump(
                inputLayout: entries([(.microphone, 1)]), captureRing: FloatRing(capacity: 4096)))
    }
}
