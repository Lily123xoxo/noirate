import CoreAudio
import XCTest

@testable import AudioIO

/// Feeds a resampler from an array as it asks, and collects what it plays.
func resample(_ input: [Float], frames: Int, step: Double, chunk: Int = 512) -> [Float] {
    let resampler = Resampler(maxFrames: chunk)
    var out = [Float](repeating: 0, count: frames)
    var fed = 0
    var done = 0
    while done < frames {
        let count = min(chunk, frames - done)
        let wanted = min(max(0, resampler.needed(frames: count, step: step)), input.count - fed)
        _ = input.withUnsafeBufferPointer { resampler.append($0.baseAddress! + fed, count: wanted) }
        fed += wanted
        let produced = out.withUnsafeMutableBufferPointer {
            resampler.render(into: $0.baseAddress! + done, frames: count, step: step)
        }
        done += produced
        if produced < count { break }
    }
    return Array(out[0..<done])
}

final class ResamplerTests: XCTestCase {
    func testAStepOfOneCopiesTheInputExactly() {
        let input = (0..<3000).map { Float(sin(Double($0) * 0.37) * 0.8) }
        let out = resample(input, frames: 2000, step: 1)
        XCTAssertEqual(out, Array(input[0..<2000]))
    }

    func testWaitsForTheLookAhead() {
        let resampler = Resampler(maxFrames: 64)
        XCTAssertEqual(resampler.needed(frames: 1, step: 1), resampler.halfTaps + 1)
        let ones = [Float](repeating: 0.5, count: resampler.halfTaps)
        ones.withUnsafeBufferPointer { _ = resampler.append($0.baseAddress!, count: $0.count) }
        var out = [Float](repeating: 7, count: 4)
        XCTAssertEqual(resampler.render(into: &out, frames: 4, step: 1), 0, "16 ahead is one short")
        ones.withUnsafeBufferPointer { _ = resampler.append($0.baseAddress!, count: 1) }
        XCTAssertEqual(resampler.render(into: &out, frames: 4, step: 1), 1)
        XCTAssertEqual(out[0], 0.5)
    }

    func testFollowsMadeUpSinesAtFractionalRates() {
        // Against the exact sine at each read position: the kernel is good to -75 dB up to
        // 20 kHz, so 70 dB under the amplitude is a safe bound for 1 to 15 kHz.
        let amplitude = 0.5
        let bound = amplitude * pow(10, -70.0 / 20)
        for hertz in [1000.0, 8000.0, 15000.0] {
            let omega = 2 * Double.pi * hertz / 48000
            let input = (0..<12000).map { Float(amplitude * sin(omega * Double($0))) }
            for step in [1.0003, 0.9997, 1.000_012_3] {
                let out = resample(input, frames: 11000, step: step)
                XCTAssertEqual(out.count, 11000)
                var worst = 0.0
                for n in 64..<out.count {  // past the silence assumed before the first sample
                    let exact = amplitude * sin(omega * Double(n) * step)
                    worst = max(worst, abs(Double(out[n]) - exact))
                }
                XCTAssertLessThan(worst, bound, "\(hertz) Hz at step \(step)")
            }
        }
    }

    func testClampsWhatComesInAndWhatGoesOut() {
        var input = (0..<2000).map { $0 % 40 < 20 ? Float(1) : Float(-1) }  // full-scale square
        input[500] = .nan
        input[900] = .infinity
        input[1300] = 3
        for step in [1.0, 1.0007] {
            let out = resample(input, frames: 1900, step: step)
            XCTAssertTrue(out.allSatisfy { $0.isFinite && $0 >= -1 && $0 <= 1 }, "step \(step)")
        }
    }

    func testResetForgetsTheInput() {
        let resampler = Resampler(maxFrames: 64)
        let some = [Float](repeating: 0.5, count: 100)
        some.withUnsafeBufferPointer { _ = resampler.append($0.baseAddress!, count: 100) }
        XCTAssertEqual(resampler.unread, 100)
        resampler.reset()
        XCTAssertEqual(resampler.unread, 0)
        XCTAssertEqual(resampler.needed(frames: 1, step: 1), resampler.halfTaps + 1)
    }
}

/// Host ticks in these tests are nanoseconds.
let framesPerNanosecond = 48000.0 / 1e9

func ticks(_ seconds: Double) -> UInt64 { UInt64((seconds * 1e9).rounded()) }

func makeBridge(halfTaps: Int = 16) -> ClockBridge {
    ClockBridge(
        targetFrames: ClockBridge.targetFrames(playCallback: 512, captureCallback: 512),
        framesPerTick: framesPerNanosecond, captureCallback: 512, halfTaps: halfTaps)
}

extension ClockBridge {
    @discardableResult
    func push(_ block: [Float], at seconds: Double) -> Bool {
        block.withUnsafeBufferPointer { push($0.baseAddress!, now: ticks(seconds)) }
    }

    func render(_ frames: Int, at seconds: Double) -> [Float] {
        var out = [Float](repeating: 7, count: frames)
        out.withUnsafeMutableBufferPointer { render(into: $0.baseAddress!, frames: frames, now: ticks(seconds)) }
        return out
    }
}

/// Drives a bridge in simulated time on one thread. Blocks are released as a microphone's
/// 512-frame callbacks would release them (one block, sometimes two), reach the bridge after
/// `delay(block)` seconds (Python and the threads between; never out of order), and the play
/// device asks for 512 frames every 512/48000 s of its own clock. `micPPM` is how much faster
/// the microphone's clock runs. Returns everything played.
@discardableResult
func simulate(
    _ bridge: ClockBridge, seconds: Double, micPPM: Double, start: Double = 0,
    block: (Int) -> [Float], delay: (Int) -> Double, keepOutput: Bool = true,
    afterCallback: ((Double) -> Void)? = nil
) -> [Float] {
    let micPeriod = 512 / (48000 * (1 + micPPM * 1e-6))
    let playPeriod = 512.0 / 48000
    var micTime = start + 0.003  // the two IO cycles have some phase between them
    var staged = 0
    var released = 0
    var lastArrival = 0.0
    var pending: [(time: Double, index: Int)] = []
    var next = 0
    var played: [Float] = []
    var c = start
    while c < start + seconds {
        while micTime <= c {
            staged += 512
            while staged >= 480 {
                staged -= 480
                lastArrival = max(lastArrival, micTime + delay(released)) + 0.07e-3
                pending.append((lastArrival, released))
                released += 1
            }
            micTime += micPeriod
        }
        while next < pending.count, pending[next].time <= c {
            bridge.push(block(pending[next].index), at: pending[next].time)
            next += 1
        }
        let out = bridge.render(512, at: c)
        if keepOutput { played += out }
        afterCallback?(c)
        c += playPeriod
    }
    return played
}

/// A repeatable stand-in for random numbers in [0, 1).
struct Jitter {
    var state: UInt64
    mutating func next() -> Double {
        state = state &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
        return Double(state >> 11) / Double(1 << 53)
    }
}

final class ClockBridgeTests: XCTestCase {
    let target = ClockBridge.targetFrames(playCallback: 512, captureCallback: 512)

    func testTargetIs35MillisecondsForCallbacksOf512() {
        XCTAssertEqual(target, 1680)
    }

    func testSilentUntilTheTargetIsQueuedAndThatIsNotCounted() {
        let bridge = makeBridge()
        let block = [Float](repeating: 0.25, count: 480)
        for _ in 0..<3 { bridge.push(block, at: 0) }  // 1440 frames
        XCTAssertEqual(bridge.render(512, at: 0), [Float](repeating: 0, count: 512))
        XCTAssertEqual(bridge.underruns.load(ordering: .relaxed), 0, "silence before the start is expected")
        bridge.push(block, at: 0)  // 1920
        let out = bridge.render(512, at: 0)
        XCTAssertEqual(out[0], 0.25, "starts at a whole sample: an exact copy")
        XCTAssertTrue(out.allSatisfy { abs($0 - 0.25) < 1e-4 })
    }

    func testTimeSinceTheLastBlockCountsTowardsTheMeasure() {
        // 1440 frames queued and 5 ms (240 frames) since the last block arrived: the next
        // block is on its way, so the measure is 1680 and playing starts.
        let waiting = makeBridge()
        let starting = makeBridge()
        let block = [Float](repeating: 0.25, count: 480)
        for _ in 0..<3 {
            waiting.push(block, at: 1)
            starting.push(block, at: 1)
        }
        XCTAssertEqual(waiting.render(512, at: 1.004)[0], 0)
        XCTAssertEqual(starting.render(512, at: 1.005)[0], 0.25)
    }

    func testCarriesEverySampleInOrderWithoutDropsRepeatsOrSilence() {
        // A ramp through two seconds on equal clocks: after the start every sample is a little
        // more than the one before, by one ramp step give or take the resampling.
        let bridge = makeBridge()
        let rise: Float = 1e-5
        let out = simulate(
            bridge, seconds: 2, micPPM: 0,
            block: { index in (0..<480).map { Float(index * 480 + $0) * rise } },
            delay: { _ in 0.001 })
        guard let first = out.firstIndex(where: { $0 != 0 }) else { return XCTFail("never played") }
        XCTAssertLessThan(first, 512 * 5, "playing starts within the first few callbacks")
        var worst: Float = 0
        for n in (first + 1)..<out.count {
            worst = max(worst, abs((out[n] - out[n - 1]) - rise))
        }
        // A dropped or repeated sample would be off by a whole step; Float sums of values
        // near 1 are good to a few parts in 10^7.
        XCTAssertLessThan(worst, rise * 0.1, "no jumps, repeats or gaps")
        XCTAssertEqual(bridge.underruns.load(ordering: .relaxed), 0)
        XCTAssertEqual(bridge.droppedBlocks.load(ordering: .relaxed), 0)
    }

    func testRunsEmptyToSilenceAndNeverPlaysOldSoundAgain() {
        let bridge = makeBridge()
        let old = [Float](repeating: 0.5, count: 480)
        let new = [Float](repeating: 0.25, count: 480)
        for _ in 0..<4 { bridge.push(old, at: 0) }
        var played: [Float] = []
        for k in 0..<6 { played += bridge.render(512, at: Double(k) * 0.0107) }
        XCTAssertTrue(played.contains(0.5))
        XCTAssertEqual(Array(played.suffix(512)), [Float](repeating: 0, count: 512), "ran empty")
        let afterEmpty = bridge.underruns.load(ordering: .relaxed)
        XCTAssertGreaterThanOrEqual(afterEmpty, 1)

        // New blocks arrive one at a time: silence (counted) until the target is back.
        var resumed: [Float] = []
        for k in 0..<6 {
            bridge.push(new, at: 1 + Double(k) * 0.01)
            resumed += bridge.render(512, at: 1 + Double(k) * 0.01)
        }
        XCTAssertGreaterThan(bridge.underruns.load(ordering: .relaxed), afterEmpty, "waiting counts")
        XCTAssertEqual(Array(resumed.prefix(512)), [Float](repeating: 0, count: 512))
        XCTAssertTrue(resumed.contains { abs($0 - 0.25) < 1e-4 }, "plays the new blocks")
        XCTAssertFalse(resumed.contains { $0 > 0.26 }, "nothing of the old blocks")
        XCTAssertEqual(bridge.droppedBlocks.load(ordering: .relaxed), 0)
    }

    func testRestartDropsABacklogDownToTheTarget() {
        let bridge = makeBridge()
        let block = [Float](repeating: 0.25, count: 480)
        for _ in 0..<4 { bridge.push(block, at: 0) }
        for k in 0..<6 { _ = bridge.render(512, at: Double(k) * 0.0107) }  // played out, ran empty
        for _ in 0..<10 { bridge.push(block, at: 1) }  // Python catching up: 4800 frames at once
        _ = bridge.render(512, at: 1)
        // Dropped while a block or more over the target (2160): 4800 -> 1920 is 6 blocks.
        XCTAssertEqual(bridge.droppedBlocks.load(ordering: .relaxed), 6)
    }

    func testDropsWholeBlocksWhenMoreThan100MillisecondsWait() {
        let bridge = makeBridge()
        let block = [Float](repeating: 0.25, count: 480)
        for _ in 0..<4 { bridge.push(block, at: 0) }
        _ = bridge.render(512, at: 0)  // playing
        XCTAssertEqual(bridge.droppedBlocks.load(ordering: .relaxed), 0)
        for _ in 0..<10 { bridge.push(block, at: 0.005) }  // 6400 waiting: over the 4800 cap
        _ = bridge.render(512, at: 0.005)
        XCTAssertGreaterThan(bridge.droppedBlocks.load(ordering: .relaxed), 0)
        XCTAssertLessThan(bridge.resampler.unread + Double(bridge.ring.availableToRead), 2160)
    }

    func testFirstStartKeepsWhatIsQueuedUnderTheCap() {
        let bridge = makeBridge()
        let block = [Float](repeating: 0.25, count: 480)
        for _ in 0..<8 { bridge.push(block, at: 0) }  // 3840: over the target, under the cap
        _ = bridge.render(512, at: 0)
        XCTAssertEqual(bridge.droppedBlocks.load(ordering: .relaxed), 0)
    }

    func testClampsEverySample() {
        let bridge = makeBridge()
        let wild: [Float] = (0..<480).map { i in [2, -3, .nan, .infinity, -.infinity, 0.5][i % 6] }
        for _ in 0..<5 { bridge.push(wild, at: 0) }
        var out: [Float] = []
        for k in 0..<4 { out += bridge.render(512, at: Double(k) * 0.0107) }
        XCTAssertTrue(out.contains { $0 != 0 })
        XCTAssertTrue(out.allSatisfy { $0.isFinite && $0 >= -1 && $0 <= 1 })
    }

    func testAFullRingRefusesTheBlock() {
        let bridge = makeBridge()
        let block = [Float](repeating: 0.25, count: 480)
        for _ in 0..<32 { XCTAssertTrue(bridge.push(block, at: 0)) }
        XCTAssertFalse(bridge.push(block, at: 0), "the caller counts it as dropped")
    }

    func testHoldsTheQueueAcrossClockDifferencesWithJitterAndSlowBlocks() {
        // Two and a half simulated minutes per clock difference; the loop settles in about
        // one. At 20 ppm the phase between the two IO cycles drifts 3 ms over the run, at 300
        // ppm through it four times. Blocks reach the bridge 0.2 to 2.6 ms after their
        // callback, with one 6 ms slow block every 15 s. A 2-tap kernel keeps the test quick;
        // the control loop does not depend on it.
        let seconds = 150.0
        for ppm in [-300.0, -20, 20, 300] {
            let bridge = makeBridge(halfTaps: 1)
            var jitter = Jitter(state: 12345)
            var leastSpareLastMinute = Int.max
            simulate(
                bridge, seconds: seconds, micPPM: ppm,
                block: { _ in [Float](repeating: 0.1, count: 480) },
                delay: { index in
                    let slow = index % 1500 == 1499 ? 0.006 : 0
                    return 0.0002 + 0.0024 * jitter.next() + slow
                }, keepOutput: false,
                afterCallback: { time in
                    if time >= seconds - 60, time < seconds - 60 + 0.011 {
                        _ = bridge.leastSpare.exchange(Int.max, ordering: .relaxed)
                    }
                    if time >= seconds - 0.02 {
                        leastSpareLastMinute = bridge.leastSpare.load(ordering: .relaxed)
                    }
                })
            let learned = Double(bridge.deviationPPB.load(ordering: .relaxed)) / 1000
            let held = bridge.heldFrames.load(ordering: .relaxed)
            XCTAssertEqual(bridge.underruns.load(ordering: .relaxed), 0, "\(ppm) ppm")
            XCTAssertEqual(bridge.droppedBlocks.load(ordering: .relaxed), 0, "\(ppm) ppm")
            XCTAssertEqual(learned, ppm, accuracy: 30, "\(ppm) ppm")
            XCTAssertEqual(Double(held), Double(target), accuracy: 100, "\(ppm) ppm")
            XCTAssertGreaterThan(leastSpareLastMinute, 0, "\(ppm) ppm")
            XCTAssertLessThan(leastSpareLastMinute, Int.max, "\(ppm) ppm")
        }
    }
}

final class PlayOutputTests: XCTestCase {
    func testSameSampleToEveryChannelOfEveryStream() {
        let bridge = makeBridge()
        for _ in 0..<5 { bridge.push([Float](repeating: 0.25, count: 480), at: 0) }
        let output = PlayOutput(bridge: bridge)
        let out = FakeBuffers(channels: [2, 1], frames: 512) { _, _ in 0.7 }  // stale garbage
        output.process(output: out.list.unsafeMutablePointer, outputTime: nil, now: 0)
        let stereo = out.samples(0)
        let mono = out.samples(1)
        for frame in 0..<512 {
            XCTAssertEqual(stereo[2 * frame], mono[frame])
            XCTAssertEqual(stereo[2 * frame + 1], mono[frame])
        }
        XCTAssertTrue(mono.allSatisfy { abs($0 - 0.25) < 1e-4 }, "the queued sound, not garbage")
    }

    func testSilenceWhenNothingIsQueued() {
        let output = PlayOutput(bridge: makeBridge())
        let out = FakeBuffers(channels: [2], frames: 256) { _, _ in 0.7 }
        output.process(output: out.list.unsafeMutablePointer, outputTime: nil, now: 0)
        XCTAssertEqual(out.samples(0), [Float](repeating: 0, count: 512))
        XCTAssertEqual(output.callbacks.load(ordering: .relaxed), 1)
    }

    func testCountsTimingGapsAndKeepsTheLeastLead() {
        let output = PlayOutput(bridge: makeBridge())
        let out = FakeBuffers(channels: [2], frames: 512) { _, _ in 0 }
        func call(sampleTime: Double, lead: UInt64) {
            var time = AudioTimeStamp()
            time.mSampleTime = sampleTime
            time.mHostTime = 1_000_000 + lead
            time.mFlags = [.sampleTimeValid, .hostTimeValid]
            output.process(output: out.list.unsafeMutablePointer, outputTime: &time, now: 1_000_000)
        }
        call(sampleTime: 0, lead: 9000)
        call(sampleTime: 512, lead: 7000)
        call(sampleTime: 1024, lead: 8000)
        XCTAssertEqual(output.timingGaps.load(ordering: .relaxed), 0)
        XCTAssertEqual(output.leastLeadTicks.load(ordering: .relaxed), 7000)
        call(sampleTime: 4096, lead: 8000)  // Core Audio skipped ahead
        XCTAssertEqual(output.timingGaps.load(ordering: .relaxed), 1)
        XCTAssertEqual(output.leastLeadTicks.exchange(Int.max, ordering: .relaxed), 7000)
        XCTAssertEqual(output.leastLeadTicks.load(ordering: .relaxed), Int.max, "reset by the reader")
    }
}
