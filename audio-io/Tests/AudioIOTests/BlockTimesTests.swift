import XCTest

@testable import AudioIO

// Timing blocks through noirate-io, with made-up times. Host ticks here are nanoseconds, as in
// ClockBridgeTests (`ticks(_:)` turns seconds into them).

/// Milliseconds from a run-empty at 10 s, in ticks.
func fromEmpty(_ ms: Double) -> UInt64 { ticks(10 + ms / 1000) }

let emptyAt = fromEmpty(0)

/// A block captured `captured` ms from the run-empty that took the given stretches, in ms;
/// nil stretches are not reached yet.
func madeUpTrip(
    _ index: Int, captured: Double, toPython: Double? = 0.3, through: Double? = 1.8,
    into: Double? = 0.0
) -> BlockTrip {
    var trip = BlockTrip(index: index, captured: fromEmpty(captured))
    guard let toPython else { return trip }
    let written = captured + toPython
    trip.written = fromEmpty(written)
    guard let through else { return trip }
    trip.back = fromEmpty(written + through)
    guard let into else { return trip }
    trip.pushed = fromEmpty(written + through + into)
    return trip
}

/// Blocks every 10 ms from 495 ms before the run-empty to 25 ms after, Python stalled for
/// about 30 ms just before it: the blocks captured at -25, -15 and -5 ms all come back at
/// +6.3 ms. The one at +15 ms is not back yet and the one at +25 ms not written yet.
func stalledTrips() -> [BlockTrip] {
    (0..<53).map { k in
        let captured = -495.0 + 10 * Double(k)
        switch captured {
        case -25: return madeUpTrip(k, captured: captured, through: 31)
        case -15: return madeUpTrip(k, captured: captured, through: 21)
        case -5: return madeUpTrip(k, captured: captured, through: 11)
        case 15: return madeUpTrip(k, captured: captured, through: nil)
        case 25: return madeUpTrip(k, captured: captured, toPython: nil)
        default: return madeUpTrip(k, captured: captured)
        }
    }
}

/// The play callback that ran empty: 380 frames (7.9 ms) queued for a callback of 512, the one
/// before had 893 (18.6 ms), and the last block had arrived with the block captured at -35 ms.
let madeUpEmpty = EmptyMoment(
    at: emptyAt, queued: 380, frames: 512, previousAt: fromEmpty(-512.0 / 48),
    previousQueued: 893, lastArrival: fromEmpty(-35 + 0.3 + 1.8))

func madeUpReport() -> RoundTripReport {
    RoundTripReport(ticksPerSecond: 1e9) { String(format: "%.3f s", Double($0) / 1e9) }
}

/// Records made-up trips in `times` as the three threads would, in order.
func note(_ trips: [BlockTrip], in times: BlockTimes) {
    for trip in trips { times.recordCaptured(at: trip.captured) }
    for trip in trips { if let written = trip.written { times.recordWritten(at: written) } }
    for trip in trips {
        if let back = trip.back { times.recordReturned(back: back, pushed: trip.pushed ?? back) }
    }
}

func note(_ moment: EmptyMoment, in log: StampLog) {
    log.set(EmptyMoment.Field.at, moment.at)
    log.set(EmptyMoment.Field.queued, UInt64(moment.queued))
    log.set(EmptyMoment.Field.frames, UInt64(moment.frames))
    log.set(EmptyMoment.Field.previousAt, moment.previousAt)
    log.set(EmptyMoment.Field.previousQueued, UInt64(moment.previousQueued))
    log.set(EmptyMoment.Field.lastArrival, moment.lastArrival)
    log.publish()
}

final class StampLogTests: XCTestCase {
    func testReadsBackPublishedRecordsOnly() {
        let log = StampLog(capacity: 4, fields: 2)
        log.set(0, 11)
        log.set(1, 12)
        XCTAssertNil(log.value(0, 0), "not published yet")
        log.publish()
        XCTAssertEqual(log.count, 1)
        XCTAssertEqual(log.value(0, 0), 11)
        XCTAssertEqual(log.value(0, 1), 12)
        XCTAssertNil(log.value(0, 2), "no such field")
        XCTAssertNil(log.value(1, 0))
    }

    func testKeepsTheLastRecordsAndRefusesReusedSlots() {
        let log = StampLog(capacity: 4, fields: 1)
        for n in 0..<6 {
            log.set(0, UInt64(100 + n))
            log.publish()
        }
        XCTAssertEqual(log.count, 6)
        // The next record (6) goes where record 2 was, so 3 is the oldest still safe to read.
        XCTAssertEqual(log.oldest, 3)
        XCTAssertNil(log.value(2, 0))
        XCTAssertEqual((3..<6).map { log.value($0, 0) }, [103, 104, 105])
    }
}

final class BlockTimesTests: XCTestCase {
    func testPairsBlocksByOrderAndSkipsBlocksTheCaptureSideDropped() {
        // A capture ring with room for two blocks: the third is dropped and not recorded, so the
        // fourth is still the third block written to Python and the third cleaned block back.
        let ring = FloatRing(capacity: 2 * 6)
        let times = BlockTimes(capacity: 16)
        let capture = CaptureReblocker(ring: ring, blockFrames: 2, channels: 3, times: times)
        let block: [Float] = [1, 2, 3, 4, 5, 6]
        var out = [Float](repeating: 0, count: 6)

        capture.append(block, count: 6, now: 100)
        capture.append(block, count: 6, now: 200)
        capture.append(block, count: 6, now: 300)  // ring full: dropped
        XCTAssertEqual(capture.droppedBlocks.load(ordering: .relaxed), 1)
        XCTAssertTrue(ring.read(into: &out, count: 6))
        times.recordWritten(at: 110)
        times.recordReturned(back: 150, pushed: 151)
        XCTAssertTrue(ring.read(into: &out, count: 6))
        times.recordWritten(at: 210)
        capture.append(block, count: 6, now: 400)

        XCTAssertEqual(times.complete, 1)
        XCTAssertEqual(
            times.trips(0..<3),
            [
                BlockTrip(index: 0, captured: 100, written: 110, back: 150, pushed: 151),
                BlockTrip(index: 1, captured: 200, written: 210),
                BlockTrip(index: 2, captured: 400),
            ])
        let first = times.trips(0..<1)[0]
        XCTAssertEqual(first.toPython, 10)
        XCTAssertEqual(first.throughPython, 40)
        XCTAssertEqual(first.intoBridge, 1)
    }

    func testThePumpNotesWhenTheCallbackBegan() throws {
        let times = BlockTimes()
        let pump = try BlockPump(
            inputLayout: StreamLayout(entries: [
                StreamLayout.Entry(owner: .microphone, streamIndex: 0, channels: 1),
                StreamLayout.Entry(owner: .speakerTap, streamIndex: 1, channels: 2),
            ]),
            captureRing: FloatRing(capacity: 480 * 3 * 4), times: times)
        let buffers = FakeBuffers(channels: [1, 2], frames: 512) { _, _ in 0 }
        pump.process(input: buffers.list.unsafePointer, inputTime: nil, output: nil, now: 12_345)
        XCTAssertEqual(times.captured.count, 1, "512 frames: one whole block")
        XCTAssertEqual(times.captured.value(0, 0), 12_345)
    }

    func testTheBridgeNotesWhatItSawWhenItRanEmpty() {
        let bridge = makeBridge()
        let block = [Float](repeating: 0.25, count: 480)
        for _ in 0..<4 { bridge.push(block, at: 0.5) }  // 1920 frames
        var k = 0
        while bridge.underruns.load(ordering: .relaxed) == 0 && k < 10 {
            _ = bridge.render(512, at: 1 + Double(k) * 0.0107)
            k += 1
        }
        _ = bridge.render(512, at: 1 + Double(k) * 0.0107)  // waiting for the target: not a run-empty
        XCTAssertEqual(bridge.emptyLog.count, 1)
        guard let moment = EmptyMoment.read(bridge.emptyLog, 0) else { return XCTFail("not recorded") }
        XCTAssertEqual(moment.at, ticks(1 + Double(k - 1) * 0.0107))
        XCTAssertEqual(moment.previousAt, ticks(1 + Double(k - 2) * 0.0107))
        XCTAssertEqual(moment.frames, 512)
        XCTAssertEqual(moment.lastArrival, ticks(0.5))
        XCTAssertLessThan(moment.queued, 512 + 16, "too little for a callback and the look-ahead")
        XCTAssertEqual(
            Double(moment.previousQueued - moment.queued), 512, accuracy: 2, "one callback's worth less")
    }
}

final class RoundTripReportTests: XCTestCase {
    func testDescribesARunEmptySoTheStretchThatGrewStandsOut() {
        let lines = madeUpReport().describeEmpty(madeUpEmpty, trips: stalledTrips())
        XCTAssertEqual(
            Array(lines.prefix(3)),
            [
                "The clock bridge ran empty at 10.000 s: the play callback found 7.9 ms queued for "
                    + "a callback of 10.7 ms, and the one 10.7 ms before had found 18.6 ms. The last "
                    + "cleaned block had arrived 32.9 ms before; the next arrived 6.3 ms after.",
                "In the 0.5 s before it, 50 blocks were captured: capture to written took at most "
                    + "0.3 ms (median 0.3), the round trip through Python at most 31.0 ms (median 1.8), "
                    + "back to pushed at most 0.0 ms (median 0.0).",
                "Blocks captured from 100 ms before it to 30 ms after, by when they were captured "
                    + "(ms from the run-empty):",
            ])
        XCTAssertEqual(lines.count, 3 + 13, "-95 to +25 ms, one line each")
        XCTAssertEqual(
            lines[3], "  -95.0 ms: 0.3 ms to written, 1.8 ms through Python, 0.0 ms to pushed (pushed at -92.9 ms)")
        XCTAssertTrue(
            lines.contains(
                "  -25.0 ms: 0.3 ms to written, 31.0 ms through Python, 0.0 ms to pushed (pushed at +6.3 ms)"))
        XCTAssertEqual(lines[lines.count - 2], "  +15.0 ms: 0.3 ms to written, not back from Python yet")
        XCTAssertEqual(lines.last, "  +25.0 ms: not written yet")
    }

    func testSaysSoWhenNothingArrivedOrWasCaptured() {
        let lonely = EmptyMoment(
            at: emptyAt, queued: 0, frames: 512, previousAt: 0, previousQueued: 0, lastArrival: 0)
        XCTAssertEqual(
            madeUpReport().describeEmpty(lonely, trips: []),
            [
                "The clock bridge ran empty at 10.000 s: the play callback found 0.0 ms queued for a "
                    + "callback of 10.7 ms. No cleaned block had arrived before it; none had arrived "
                    + "after it yet.",
                "No blocks were captured in the 0.5 s before it.",
            ])
    }

    func testTheMinutesLineHasTheLongestOfEachStretch() {
        let report = madeUpReport()
        var maxima = TripMaxima()
        for trip in stalledTrips() { maxima.add(trip, slowTicks: report.ticks(seconds: 0.010)) }
        XCTAssertEqual(
            report.describe(maxima, seconds: 60, now: ticks(60)),
            "Blocks in the 60 s to 60.000 s: 51 came back from Python; the longest round trip "
                + "through Python was 31.0 ms (the block captured at 9.975 s), and 3 were over 10 ms; "
                + "the longest from capture to written was 0.3 ms, and from back to pushed into the "
                + "clock bridge 0.0 ms.")
        XCTAssertEqual(
            report.describe(TripMaxima(), seconds: 10, now: ticks(10)),
            "Blocks in the 10 s to 10.000 s: none came back from Python.")
    }
}

final class RoundTripWatchTests: XCTestCase {
    func makeWatch() -> (RoundTripWatch, BlockTimes, StampLog) {
        let times = BlockTimes()
        let empties = StampLog(capacity: 64, fields: EmptyMoment.Field.count)
        return (RoundTripWatch(times: times, empties: empties, report: madeUpReport()), times, empties)
    }

    func testWaitsForTheBlocksAroundARunEmptyThenDescribesItOnce() {
        let (watch, times, empties) = makeWatch()
        note(stalledTrips(), in: times)
        note(madeUpEmpty, in: empties)

        XCTAssertEqual(watch.tick(now: emptyAt + ticks(0.2)), [], "too soon")
        XCTAssertEqual(watch.minute.blocks, 51, "the blocks that came back are counted")
        XCTAssertEqual(watch.tick(now: emptyAt + ticks(0.6)), [], "two listed blocks are not back yet")

        // The blocks captured at +15 and +25 ms come back.
        times.recordWritten(at: fromEmpty(25.3))
        times.recordReturned(back: fromEmpty(17.1), pushed: fromEmpty(17.1))
        times.recordReturned(back: fromEmpty(27.1), pushed: fromEmpty(27.1))
        let lines = watch.tick(now: emptyAt + ticks(0.7))
        XCTAssertEqual(lines.count, 16)
        XCTAssertTrue(lines[0].hasPrefix("The clock bridge ran empty at 10.000 s"))
        XCTAssertEqual(lines.last, "  +25.0 ms: 0.3 ms to written, 1.8 ms through Python, 0.0 ms to pushed (pushed at +27.1 ms)")
        XCTAssertEqual(watch.tick(now: emptyAt + ticks(1.7)), [], "described once")
        XCTAssertEqual(watch.minute.blocks, 53)
        XCTAssertTrue(watch.minuteLine(seconds: 60, now: emptyAt).hasPrefix("Blocks in the 60 s to 10.000 s: 53 came back"))
        XCTAssertEqual(watch.minute, TripMaxima(), "a fresh start after the minute's line")
    }

    func testDescribesWithWhatThereIsAfterThreeSeconds() {
        let (watch, times, empties) = makeWatch()
        note(stalledTrips(), in: times)
        note(madeUpEmpty, in: empties)
        XCTAssertEqual(watch.tick(now: emptyAt + ticks(2.9)), [])
        let lines = watch.tick(now: emptyAt + ticks(3.0))
        XCTAssertEqual(lines.last, "  +25.0 ms: not written yet")
    }

    func testDescribesAFewAtOnceAndCountsTheRest() {
        let (watch, times, empties) = makeWatch()
        note(stalledTrips(), in: times)
        for _ in 0..<5 { note(madeUpEmpty, in: empties) }
        let lines = watch.tick(now: emptyAt + ticks(0.1), stopping: true)
        XCTAssertEqual(lines.filter { $0.hasPrefix("The clock bridge ran empty at") }.count, 3)
        XCTAssertEqual(lines.last, "The clock bridge ran empty 2 more times around then, not described here.")
    }
}
