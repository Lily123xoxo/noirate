/// What one stream of the combined device carries.
public enum StreamOwner: Equatable, Sendable, CustomStringConvertible {
    case microphone
    case speakerTap

    public var description: String {
        switch self {
        case .microphone: "microphone"
        case .speakerTap: "speaker tap"
        }
    }
}

/// One member of the combined device and the channel count of each of its streams, in order,
/// on one side (input or output).
public struct LayoutPart: Equatable, Sendable {
    public let owner: StreamOwner
    public let streams: [Int]

    public init(owner: StreamOwner, streams: [Int]) {
        self.owner = owner
        self.streams = streams
    }
}

/// Which stream of the combined device belongs to which member, on one side.
///
/// Core Audio lays out an aggregate's streams as each sub-device's streams in the order of
/// the aggregate's full sub-device list (the main device is not moved to the front), then
/// each tap's stream in tap-list order. Checked on this machine on 2026-12-07: sub-devices
/// [Background Music (2 in), microphone (1 in)] plus a stereo tap gave input streams
/// [2, 1, 2]. So a stream's position depends on what else is in the aggregate. Since
/// 2026-12-08 the aggregate holds only the microphone and the tap (the play device has its
/// own IO procedure), but the order is still read back rather than assumed.
public struct StreamLayout: Equatable, Sendable, CustomStringConvertible {
    public struct Entry: Equatable, Sendable {
        public let owner: StreamOwner
        public let streamIndex: Int
        public let channels: Int
    }

    public let entries: [Entry]

    /// - Parameters:
    ///   - subDeviceOrder: the aggregate's full sub-device list, as UIDs, in its order.
    ///   - subDevices: each sub-device's streams on this side, by UID.
    ///   - taps: each tap's streams on this side, in tap-list order.
    ///   - actual: the channel count of each stream the aggregate reports on this side.
    public static func build(
        subDeviceOrder: [String], subDevices: [String: LayoutPart], taps: [LayoutPart],
        actual: [Int]
    ) throws -> StreamLayout {
        var entries: [Entry] = []
        func add(_ part: LayoutPart) {
            for channels in part.streams {
                entries.append(Entry(owner: part.owner, streamIndex: entries.count, channels: channels))
            }
        }
        for uid in subDeviceOrder {
            guard let part = subDevices[uid] else {
                throw NoirateIOError(
                    "The combined device holds a device noirate-io did not add (\(uid)). "
                        + "Start noirate-io again; if it keeps happening, this is a bug.")
            }
            add(part)
        }
        let missing = Set(subDevices.keys).subtracting(subDeviceOrder)
        if !missing.isEmpty {
            throw NoirateIOError(
                "The combined device left out \(missing.sorted().joined(separator: ", ")). "
                    + "Check the device is connected, then start noirate-io again.")
        }
        taps.forEach(add)
        let expected = entries.map(\.channels)
        guard expected == actual else {
            throw NoirateIOError(
                "The combined device has streams of \(actual) channels where \(expected) "
                    + "were expected, so noirate-io cannot tell which stream is which. "
                    + "Start noirate-io again; if it keeps happening, this is a bug.")
        }
        return StreamLayout(entries: entries)
    }

    public init(entries: [Entry]) { self.entries = entries }

    public func streams(of owner: StreamOwner) -> [Entry] { entries.filter { $0.owner == owner } }

    public func first(of owner: StreamOwner) -> Entry? { entries.first { $0.owner == owner } }

    public var description: String {
        if entries.isEmpty { return "none" }
        return entries.map {
            "\($0.streamIndex): \($0.owner), \($0.channels) channel\($0.channels == 1 ? "" : "s")"
        }.joined(separator: "; ")
    }
}

/// An error whose message is a plain sentence for a person, saying what to do next.
/// `tryAgain` marks a failure that waiting can fix: the devices are asleep, unplugged or
/// changing. noirate-io exits with its own code for those, so the live tool can wait and
/// start it again instead of giving up.
public struct NoirateIOError: Error, CustomStringConvertible, Sendable {
    public let message: String
    public let tryAgain: Bool
    public init(_ message: String, tryAgain: Bool = false) {
        self.message = message
        self.tryAgain = tryAgain
    }
    public var description: String { message }
}
