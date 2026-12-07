import XCTest

@testable import AudioIO

final class FloatRingTests: XCTestCase {
    func testReadsBackWhatWasWrittenAcrossTheWrap() {
        let ring = FloatRing(capacity: 10)
        var out = [Float](repeating: 0, count: 10)
        for round in 0..<7 {
            let data = (0..<7).map { Float(round * 10 + $0) }
            XCTAssertTrue(ring.write(data, count: 7))
            XCTAssertEqual(ring.availableToRead, 7)
            XCTAssertTrue(ring.read(into: &out, count: 7))
            XCTAssertEqual(Array(out.prefix(7)), data)
        }
    }

    func testWritesAndReadsAreAllOrNothing() {
        let ring = FloatRing(capacity: 8)
        XCTAssertTrue(ring.write([1, 2, 3, 4, 5, 6], count: 6))
        XCTAssertFalse(ring.write([7, 8, 9], count: 3), "only 2 free: nothing written")
        XCTAssertEqual(ring.availableToRead, 6)
        var out = [Float](repeating: -1, count: 8)
        XCTAssertFalse(ring.read(into: &out, count: 7), "only 6 waiting: nothing read")
        XCTAssertEqual(out[0], -1)
        XCTAssertTrue(ring.discard(count: 2))
        XCTAssertTrue(ring.read(into: &out, count: 4))
        XCTAssertEqual(Array(out.prefix(4)), [3, 4, 5, 6])
    }

    func testOneWriterAndOneReaderOnDifferentThreadsKeepOrder() {
        let ring = FloatRing(capacity: 64)
        let total = 200_000
        let writer = Thread {
            var next = 0
            var chunk = [Float](repeating: 0, count: 5)
            while next < total {
                for i in 0..<5 { chunk[i] = Float(next + i) }
                if ring.write(chunk, count: 5) { next += 5 }
            }
        }
        writer.start()
        var expected = 0
        var out = [Float](repeating: 0, count: 5)
        let deadline = Date().addingTimeInterval(10)
        while expected < total && Date() < deadline {
            if ring.read(into: &out, count: 5) {
                for value in out {
                    if value != Float(expected) {
                        XCTFail("got \(value), expected \(expected)")
                        return
                    }
                    expected += 1
                }
            }
        }
        XCTAssertEqual(expected, total)
    }
}

final class ClampTests: XCTestCase {
    func testClampsToThePlayableRange() {
        XCTAssertEqual(clampSample(0.5), 0.5)
        XCTAssertEqual(clampSample(1.5), 1)
        XCTAssertEqual(clampSample(-3), -1)
        XCTAssertEqual(clampSample(.infinity), 1)
        XCTAssertEqual(clampSample(-.infinity), -1)
        XCTAssertEqual(clampSample(.nan), 0)
    }
}

final class CaptureTests: XCTestCase {
    func testInterleavesFirstMicChannelAndStereoTap() {
        let mic: [Float] = [1, 100, 2, 200]  // two mic channels: only the first is used
        let tap: [Float] = [10, 11, 20, 21]
        var out = [Float](repeating: 0, count: 6)
        interleaveCapture(mic: mic, micStride: 2, tap: tap, tapStride: 2, frames: 2, into: &out)
        XCTAssertEqual(out, [1, 10, 11, 2, 20, 21])
    }

    func testMonoTapIsCopiedToBothSides() {
        var out = [Float](repeating: 9, count: 6)
        interleaveCapture(mic: [1, 2], micStride: 1, tap: [5, 6], tapStride: 1, frames: 2, into: &out)
        XCTAssertEqual(out, [1, 5, 5, 2, 6, 6])
    }

    func testReblocksOddCallbackSizesIntoWholeBlocks() {
        let ring = FloatRing(capacity: 3 * 4 * 10)
        let reblocker = CaptureReblocker(ring: ring, blockFrames: 4, channels: 3)
        var next: Float = 0
        for frames in [1, 5, 3, 2, 7, 2] {  // 20 frames in all: 5 blocks
            let samples = (0..<(frames * 3)).map { _ -> Float in
                next += 1
                return next
            }
            reblocker.append(samples, count: samples.count)
        }
        XCTAssertEqual(ring.availableToRead, 5 * 12)
        var all = [Float](repeating: 0, count: 60)
        XCTAssertTrue(ring.read(into: &all, count: 60))
        XCTAssertEqual(all, (1...60).map(Float.init))
    }

    func testDropsWholeBlocksWhenTheRingIsFull() {
        let ring = FloatRing(capacity: 2 * 6)  // room for two blocks of 2 frames x 3 channels
        let reblocker = CaptureReblocker(ring: ring, blockFrames: 2, channels: 3)
        for block in 0..<4 {
            let samples = [Float](repeating: Float(block), count: 6)
            reblocker.append(samples, count: 6)
        }
        XCTAssertEqual(reblocker.droppedBlocks.load(ordering: .relaxed), 2)
        var out = [Float](repeating: 0, count: 12)
        XCTAssertTrue(ring.read(into: &out, count: 12))
        XCTAssertEqual(out, [0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1], "the first two kept, whole")
    }
}

final class PlayTests: XCTestCase {
    func testPlaysSilenceWhenNothingIsWaitingAndCountsUnderrunsOnlyAfterStart() {
        let ring = FloatRing(capacity: 40)
        let play = PlayDeblocker(ring: ring, blockFrames: 4, maxQueuedBlocks: 5, startBlocks: 1)
        var out = [Float](repeating: 7, count: 3)
        play.render(into: &out, frames: 3)
        XCTAssertEqual(out, [0, 0, 0])
        XCTAssertEqual(play.underruns.load(ordering: .relaxed), 0, "silence before the first block is expected")

        ring.write([0.1, 0.2, 0.3, 0.4], count: 4)
        var six = [Float](repeating: 7, count: 6)
        play.render(into: &six, frames: 6)
        XCTAssertEqual(six, [0.1, 0.2, 0.3, 0.4, 0, 0], "the block, then silence: no repeat")
        XCTAssertEqual(play.underruns.load(ordering: .relaxed), 1)
    }

    func testWaitsForTwoBlocksBeforeStarting() {
        let ring = FloatRing(capacity: 40)
        let play = PlayDeblocker(ring: ring, blockFrames: 4, maxQueuedBlocks: 5)
        XCTAssertEqual(play.startBlocks, 2)
        ring.write([0.1, 0.1, 0.1, 0.1], count: 4)
        var out = [Float](repeating: 7, count: 4)
        play.render(into: &out, frames: 4)
        XCTAssertEqual(out, [0, 0, 0, 0], "one block queued: still waiting for a spare")
        XCTAssertEqual(play.underruns.load(ordering: .relaxed), 0, "silence before the start is expected")

        ring.write([0.2, 0.2, 0.2, 0.2], count: 4)
        play.render(into: &out, frames: 4)
        XCTAssertEqual(out, [0.1, 0.1, 0.1, 0.1], "two queued: plays the first")
        XCTAssertEqual(ring.availableToRead, 4, "the second is the spare")
        XCTAssertEqual(play.underruns.load(ordering: .relaxed), 0)
    }

    func testAfterRunningEmptyWaitsForTwoAgain() {
        let ring = FloatRing(capacity: 40)
        let play = PlayDeblocker(ring: ring, blockFrames: 4, maxQueuedBlocks: 5)
        ring.write([0.1, 0.1, 0.1, 0.1], count: 4)
        ring.write([0.2, 0.2, 0.2, 0.2], count: 4)
        var out = [Float](repeating: 7, count: 8)
        play.render(into: &out, frames: 8)
        XCTAssertEqual(out, [0.1, 0.1, 0.1, 0.1, 0.2, 0.2, 0.2, 0.2])

        var four = [Float](repeating: 7, count: 4)
        play.render(into: &four, frames: 4)
        XCTAssertEqual(four, [0, 0, 0, 0], "ran empty")
        XCTAssertEqual(play.underruns.load(ordering: .relaxed), 1)

        ring.write([0.3, 0.3, 0.3, 0.3], count: 4)
        play.render(into: &four, frames: 4)
        XCTAssertEqual(four, [0, 0, 0, 0], "one block back: waits for a spare again")
        XCTAssertEqual(play.underruns.load(ordering: .relaxed), 2, "silence after the start counts")

        ring.write([0.4, 0.4, 0.4, 0.4], count: 4)
        play.render(into: &four, frames: 4)
        XCTAssertEqual(four, [0.3, 0.3, 0.3, 0.3])
        XCTAssertEqual(play.underruns.load(ordering: .relaxed), 2)
    }

    func testNeverPlaysPartOfABlockThatHasNotFullyArrived() {
        let ring = FloatRing(capacity: 40)
        let play = PlayDeblocker(ring: ring, blockFrames: 4, maxQueuedBlocks: 5)
        ring.write([0.5, 0.5], count: 2)  // half a block, as if the reader were mid-write
        var out = [Float](repeating: 7, count: 4)
        play.render(into: &out, frames: 4)
        XCTAssertEqual(out, [0, 0, 0, 0])
    }

    func testCarriesABlockAcrossCallbacksAndClamps() {
        let ring = FloatRing(capacity: 40)
        let play = PlayDeblocker(ring: ring, blockFrames: 4, maxQueuedBlocks: 5)
        ring.write([2, -2, .nan, 0.25], count: 4)
        ring.write([0.5, 0.5, 0.5, 0.5], count: 4)
        var a = [Float](repeating: 7, count: 3)
        var b = [Float](repeating: 7, count: 3)
        play.render(into: &a, frames: 3)
        play.render(into: &b, frames: 3)
        XCTAssertEqual(a, [1, -1, 0])
        XCTAssertEqual(b, [0.25, 0.5, 0.5])
    }

    func testDropsTheOldestBlocksWhenTooMuchIsQueued() {
        let ring = FloatRing(capacity: 4 * 20)
        let play = PlayDeblocker(ring: ring, blockFrames: 4, maxQueuedBlocks: 3)
        for block in 0..<8 {
            ring.write([Float](repeating: Float(block) / 10, count: 4), count: 4)
        }
        var out = [Float](repeating: 0, count: 4)
        play.render(into: &out, frames: 4)
        // 8 waiting, 3 allowed: blocks 0-4 dropped, block 5 played, 6 and 7 still waiting.
        XCTAssertEqual(play.droppedBlocks.load(ordering: .relaxed), 5)
        XCTAssertEqual(out, [Float](repeating: 0.5, count: 4))
        XCTAssertEqual(ring.availableToRead, 8)
    }
}
