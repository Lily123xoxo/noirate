import Darwin
import Synchronization

// The clock bridge: cleaned blocks come back from Python on the microphone's clock and are
// played on the play device's own clock. See "Between the two clocks" in DESIGN.md.
//
// This is device work, not sound processing: it carries the samples from one clock to the
// other, as Core Audio's drift compensation did when the play device was part of the combined
// device. It reads its input very slightly faster or slower than one sample per output sample
// (a few parts per million, the clocks' difference), so nothing is dropped or repeated while it
// keeps up, and an interpolation kernel accurate to -75 dB keeps that inaudible.

/// The Mac's host clock (`mach_absolute_time`). BlackHole runs on it, and Core Audio's time
/// stamps carry it as `mHostTime`.
public enum HostClock {
    public static var now: UInt64 { mach_absolute_time() }

    public static let ticksPerSecond: Double = {
        var info = mach_timebase_info_data_t()
        mach_timebase_info(&info)
        return 1e9 * Double(info.denom) / Double(info.numer)
    }()

    public static func milliseconds(ticks: Int) -> Double { Double(ticks) * 1000 / ticksPerSecond }
}

/// Reads a stream of samples at a rate near one input sample per output sample: each output
/// is the input interpolated at a position that advances by `step` input samples.
///
/// The kernel is a windowed sinc (Kaiser window, beta 8, 32 taps), tabulated at 256 positions
/// between two samples, with linear interpolation between neighbouring positions. Against an
/// ideal delay it is accurate to -75 dB up to 20 kHz at every position (worked out on
/// 2026-12-08, see DESIGN.md). At a whole-sample position it is an exact copy.
///
/// Used on one thread only. Allocates only in `init`.
public final class Resampler: @unchecked Sendable {
    /// Taps on each side of the read position: the input must reach this far ahead before a
    /// sample can be played, which is the bridge's look-ahead (0.33 ms at 48 kHz).
    public let halfTaps: Int
    public let taps: Int
    public static let phases = 256
    public static let kaiserBeta = 8.0

    /// (phases + 1) rows of `taps` coefficients, each row summing to 1.
    private let kernel: UnsafeMutablePointer<Float>
    /// Input samples: `halfTaps - 1` already passed (the kernel's left side), then the rest.
    private let window: UnsafeMutablePointer<Float>
    public let capacity: Int
    private var count = 0
    /// Window index of the sample at or just before the read position.
    private var index = 0
    /// How far past `index` the read position is, in [0, 1).
    private var fraction = 0.0

    /// - Parameters:
    ///   - maxFrames: the most output frames asked for in one `render`.
    ///   - halfTaps: kept small only in tests that run for many simulated minutes.
    public init(maxFrames: Int, halfTaps: Int = 16) {
        precondition(maxFrames > 0 && halfTaps > 0)
        self.halfTaps = halfTaps
        taps = 2 * halfTaps
        capacity = 2 * maxFrames + 4 * halfTaps
        window = .allocate(capacity: capacity)
        window.initialize(repeating: 0, count: capacity)
        kernel = .allocate(capacity: (Self.phases + 1) * taps)
        Self.buildKernel(into: kernel, halfTaps: halfTaps)
        reset()
    }

    deinit {
        window.deallocate()
        kernel.deallocate()
    }

    static func buildKernel(into table: UnsafeMutablePointer<Float>, halfTaps: Int) {
        let taps = 2 * halfTaps
        let norm = besselI0(kaiserBeta)
        var row = [Double](repeating: 0, count: taps)
        for phase in 0...phases {
            let fraction = Double(phase) / Double(phases)
            for j in 0..<taps {
                let t = Double(j - (halfTaps - 1)) - fraction  // distance from the read position
                let x = t / Double(halfTaps)
                let window = abs(x) <= 1 ? besselI0(kaiserBeta * (1 - x * x).squareRoot()) / norm : 0
                row[j] = sinc(t) * window
            }
            let sum = row.reduce(0, +)
            for j in 0..<taps { table[phase * taps + j] = Float(row[j] / sum) }
        }
    }

    /// sin(pi t) / (pi t), exactly 0 at whole numbers other than 0, so a whole-sample position
    /// copies its input exactly.
    static func sinc(_ t: Double) -> Double {
        if t == 0 { return 1 }
        if t == t.rounded() { return 0 }
        return sin(Double.pi * t) / (Double.pi * t)
    }

    /// The modified Bessel function of the first kind, order 0, by its power series.
    static func besselI0(_ x: Double) -> Double {
        var sum = 1.0
        var term = 1.0
        let quarter = x * x / 4
        var k = 1.0
        while term > sum * 1e-17 {
            term *= quarter / (k * k)
            sum += term
            k += 1
        }
        return sum
    }

    /// Input samples the read position has not yet passed.
    public var unread: Double { Double(count - index) - fraction }

    /// Forgets all input. What was played before counts as silence, and the next sample
    /// appended is the next one played.
    public func reset() {
        window.update(repeating: 0, count: halfTaps - 1)
        count = halfTaps - 1
        index = halfTaps - 1
        fraction = 0
    }

    /// How many more input samples `render` needs to produce `frames` outputs at `step`.
    /// Negative when more than enough are already here.
    public func needed(frames: Int, step: Double) -> Int {
        let last = fraction + Double(max(frames, 1) - 1) * step
        return index + Int(last.rounded(.down)) + halfTaps + 1 - count
    }

    /// Moves what is still needed to the front of the window.
    private func compact() {
        let shift = index - (halfTaps - 1)
        guard shift > 0 else { return }
        window.update(from: window + shift, count: count - shift)
        count -= shift
        index -= shift
    }

    /// Takes `wanted` samples from the ring, or nothing if fewer are there. Samples are clamped
    /// as they come in, so a NaN or an infinity never reaches the kernel.
    @discardableResult
    public func append(from ring: FloatRing, count wanted: Int) -> Bool {
        compact()
        guard wanted > 0, wanted <= capacity - count else { return wanted == 0 }
        guard ring.read(into: window + count, count: wanted) else { return false }
        clampInPlace(window + count, wanted)
        count += wanted
        return true
    }

    /// Appends samples from memory (for tests and simulations). False if there is no room.
    @discardableResult
    public func append(_ samples: UnsafePointer<Float>, count wanted: Int) -> Bool {
        compact()
        guard wanted >= 0, wanted <= capacity - count else { return false }
        (window + count).update(from: samples, count: wanted)
        clampInPlace(window + count, wanted)
        count += wanted
        return true
    }

    private func clampInPlace(_ samples: UnsafeMutablePointer<Float>, _ n: Int) {
        for i in 0..<n { samples[i] = clampSample(samples[i]) }
    }

    /// Produces up to `frames` samples, each clamped, for as long as the input reaches
    /// `halfTaps` past the read position. Returns how many were produced.
    public func render(into out: UnsafeMutablePointer<Float>, frames: Int, step: Double) -> Int {
        var produced = 0
        let phases = Double(Self.phases)
        while produced < frames, index + halfTaps < count {
            let position = fraction * phases
            let phase = Int(position)
            let between = Float(position - Double(phase))
            let row0 = kernel + phase * taps
            let row1 = row0 + taps
            let input = window + (index - halfTaps + 1)
            var sum0: Float = 0
            var sum1: Float = 0
            for j in 0..<taps {
                sum0 += input[j] * row0[j]
                sum1 += input[j] * row1[j]
            }
            out[produced] = clampSample(sum0 + between * (sum1 - sum0))
            produced += 1
            fraction += step
            let whole = fraction.rounded(.down)
            index += Int(whole)
            fraction -= whole
        }
        return produced
    }
}

/// Steers the resampler's step so the queue between the two clocks stays at its target.
///
/// A proportional-integral loop on a smoothed measure of the queue. The integral learns the
/// clocks' difference, which is constant (some parts per million); the proportional part pulls
/// the queue back after a disturbance. Slow on purpose: it settles in tens of seconds, so the
/// queue's jumps as whole blocks come and go do not reach the step. The step's deviation from
/// 1 is clamped to 1000 ppm, a pitch change of 1.7 cents at most.
public struct FillController: Sendable {
    public static let smoothingSeconds = 1.0
    /// Radians a second. With damping 1 the loop settles in about a minute.
    public static let naturalFrequency = 1.0 / 15
    public static let maxDeviation = 1000e-6
    /// The largest clock difference it will learn. Audio clocks differ by tens of ppm.
    public static let maxIntegral = 500e-6

    public let target: Double
    public let rate: Double
    /// Errors larger than this (after a drop or a restart) do not feed the integral.
    public let integrateBand: Double
    private let kp: Double
    private let ki: Double
    public private(set) var smoothed = 0.0
    public private(set) var integral = 0.0
    public private(set) var deviation = 0.0

    public init(target: Double, rate: Double = Double(BlockFormat.rate), integrateBand: Double) {
        self.target = target
        self.rate = rate
        self.integrateBand = integrateBand
        let damping = 1.0
        kp = 2 * damping * Self.naturalFrequency / rate
        ki = Self.naturalFrequency * Self.naturalFrequency / rate
    }

    /// Starts the smoothed measure at `measure`. The learned clock difference is kept.
    public mutating func restart(at measure: Double) { smoothed = measure }

    /// Takes one measure of the queue, for a callback of `frames`, and returns the deviation
    /// of the step from 1: positive reads the input faster.
    public mutating func update(measure: Double, frames: Int) -> Double {
        let seconds = Double(frames) / rate
        smoothed += min(1, seconds / Self.smoothingSeconds) * (measure - smoothed)
        let error = smoothed - target
        if abs(error) < integrateBand {
            integral = min(max(integral + ki * error * seconds, -Self.maxIntegral), Self.maxIntegral)
        }
        deviation = min(max(kp * error + integral, -Self.maxDeviation), Self.maxDeviation)
        return deviation
    }
}

/// Carries whole cleaned blocks from the standard input reader (the microphone's clock) to the
/// play device's IO callback (the play device's clock).
///
/// - Silence whenever too little is queued: never a repeat, and only samples of blocks that
///   have fully arrived (the reader only pushes whole blocks). Every sample is clamped.
/// - Playing starts once the queue reaches its target, and after running empty it waits for
///   the target again. Callbacks of silence after the first start are counted.
/// - Whole blocks are dropped (and counted) only at a restart, where silence already broke
///   the sound, or when more than `maxQueuedFrames` are waiting.
///
/// The measure the controller holds is the queue plus the time since the last block arrived,
/// as frames (capped): it does not jump when a block arrives just before or just after a play
/// callback, so the slowly drifting phase between the two IO cycles does not steer the step.
public final class ClockBridge: @unchecked Sendable {
    public let ring: FloatRing
    public let blockFrames: Int
    public let targetFrames: Double
    public let maxQueuedFrames: Int
    public let arrivalCapFrames: Double
    public let framesPerTick: Double
    public let resampler: Resampler
    private var controller: FillController
    private var playing = false
    private var started = false

    /// Host time of the latest block pushed; written by the reader, read by the IO callback.
    public let lastArrival = Atomic<UInt64>(0)
    /// Callbacks that had to play silence, wholly or in part, after playing first started.
    public let underruns = Atomic<Int>(0)
    /// Whole blocks thrown away to keep the delay down.
    public let droppedBlocks = Atomic<Int>(0)
    /// For the regular report: the step's deviation in parts per billion, the smoothed
    /// measure in frames, and the least input to spare at the start of a playing callback
    /// (read and reset with `exchange(Int.max)`; negative means it ran empty).
    public let deviationPPB = Atomic<Int>(0)
    public let heldFrames = Atomic<Int>(0)
    public let leastSpare = Atomic<Int>(Int.max)
    /// Each time it ran empty while playing, what the play callback saw (`EmptyMoment`), for
    /// the log. Callbacks of silence while waiting for the target again are not in it.
    public let emptyLog = StampLog(capacity: 64, fields: EmptyMoment.Field.count)
    /// For `emptyLog`: when the previous play callback began and what was queued then.
    private var previousCallback: UInt64 = 0
    private var previousQueued = 0.0

    /// The target for the measure. A play callback must find its whole callback's input plus
    /// the kernel's look-ahead; the newest block can be up to one capture callback old; whole
    /// blocks cut from capture callbacks of another size make the queue swing by about half a
    /// block; and Python and the threads between need room for their jitter (about 8 ms).
    /// With 512-frame callbacks on both sides this is 1680 frames, 35 ms, and the queue then
    /// averages about 24 ms (simulated, see DESIGN.md).
    public static func targetFrames(playCallback: Int, captureCallback: Int) -> Int {
        max(playCallback, 1) + max(captureCallback, 1) + BlockFormat.frames / 2 + 400 + 16
    }

    public init(
        targetFrames: Int, framesPerTick: Double, captureCallback: Int,
        blockFrames: Int = BlockFormat.frames, ringBlocks: Int = 32, maxQueuedFrames: Int = 4800,
        maxRenderFrames: Int = PlayOutput.chunkFrames, halfTaps: Int = 16
    ) {
        self.blockFrames = blockFrames
        self.targetFrames = Double(targetFrames)
        // 100 ms, unless callbacks so large that the target comes near it.
        self.maxQueuedFrames = max(maxQueuedFrames, targetFrames + 2 * blockFrames)
        self.framesPerTick = framesPerTick
        arrivalCapFrames = Double(max(captureCallback, 1) + blockFrames)
        ring = FloatRing(capacity: blockFrames * ringBlocks)
        resampler = Resampler(maxFrames: maxRenderFrames, halfTaps: halfTaps)
        controller = FillController(
            target: Double(targetFrames), integrateBand: Double(2 * blockFrames))
    }

    // MARK: producer: the standard input reader

    /// Queues one whole cleaned block. False if there is no room; the caller counts it.
    @discardableResult
    public func push(_ block: UnsafePointer<Float>, now: UInt64) -> Bool {
        guard ring.write(block, count: blockFrames) else { return false }
        lastArrival.store(now, ordering: .releasing)
        return true
    }

    // MARK: consumer: the play device's IO callback

    /// The queue, plus the frames the next block has had time to cover since the last one
    /// arrived (at most `arrivalCapFrames`).
    private func currentMeasure(now: UInt64) -> Double {
        let arrival = lastArrival.load(ordering: .relaxed)
        var since = 0.0
        if arrival != 0, now > arrival {
            since = min(Double(now - arrival) * framesPerTick, arrivalCapFrames)
        }
        return Double(ring.availableToRead) + resampler.unread + since
    }

    private var queued: Double { Double(ring.availableToRead) + resampler.unread }

    /// Drops the oldest whole blocks from the ring while the measure is a block or more over
    /// the target. Returns the measure after.
    private func dropToTarget(_ measure: Double) -> Double {
        var measure = measure
        var dropped = 0
        while measure >= targetFrames + Double(blockFrames), ring.availableToRead >= blockFrames {
            ring.discard(count: blockFrames)
            measure -= Double(blockFrames)
            dropped += 1
        }
        if dropped > 0 { droppedBlocks.wrappingAdd(dropped, ordering: .relaxed) }
        return measure
    }

    /// Fills `frames` mono samples (at most `maxRenderFrames`). `now` is the host time.
    public func render(into out: UnsafeMutablePointer<Float>, frames: Int, now: UInt64) {
        guard frames > 0 else { return }
        // For the log only: what was queued as this callback began, kept for the next one.
        let queuedAtStart = queued
        defer {
            previousCallback = now
            previousQueued = queuedAtStart
        }
        var measure = currentMeasure(now: now)
        if !playing {
            if measure < targetFrames {
                out.update(repeating: 0, count: frames)
                if started { underruns.wrappingAdd(1, ordering: .relaxed) }
                return
            }
            // After running empty the sound is already broken by silence, so this is the
            // moment to drop a backlog that built up meanwhile (Python catching up).
            if started || queued > Double(maxQueuedFrames) { measure = dropToTarget(measure) }
            playing = true
            started = true
            controller.restart(at: measure)
        } else if queued > Double(maxQueuedFrames) {
            let before = measure
            measure = dropToTarget(measure)
            if measure != before { controller.restart(at: measure) }
        }

        let step = 1 + controller.update(measure: measure, frames: frames)
        let wanted = resampler.needed(frames: frames, step: step)
        let available = ring.availableToRead
        if wanted > 0 { resampler.append(from: ring, count: min(wanted, available)) }
        _ = leastSpare.min(available - wanted, ordering: .relaxed)

        let produced = resampler.render(into: out, frames: frames, step: step)
        if produced < frames {
            // Ran empty: silence for the rest, and wait for the target again. The few samples
            // left short of the kernel's look-ahead are let go.
            (out + produced).update(repeating: 0, count: frames - produced)
            underruns.wrappingAdd(1, ordering: .relaxed)
            playing = false
            resampler.reset()
            recordEmpty(now: now, queued: queuedAtStart, frames: frames)
        }
        deviationPPB.store(Int((controller.deviation * 1e9).rounded()), ordering: .relaxed)
        heldFrames.store(Int(controller.smoothed.rounded()), ordering: .relaxed)
    }

    /// Notes a run-empty in `emptyLog`: atomic stores only, safe in the IO callback.
    private func recordEmpty(now: UInt64, queued: Double, frames: Int) {
        emptyLog.set(EmptyMoment.Field.at, now)
        emptyLog.set(EmptyMoment.Field.queued, UInt64(max(0, queued.rounded())))
        emptyLog.set(EmptyMoment.Field.frames, UInt64(max(0, frames)))
        emptyLog.set(EmptyMoment.Field.previousAt, previousCallback)
        emptyLog.set(EmptyMoment.Field.previousQueued, UInt64(max(0, previousQueued.rounded())))
        emptyLog.set(EmptyMoment.Field.lastArrival, lastArrival.load(ordering: .relaxed))
        emptyLog.publish()
    }
}
