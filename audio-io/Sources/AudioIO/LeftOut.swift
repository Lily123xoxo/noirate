import CoreAudio
import Foundation

/// One program as Core Audio lists it. A program is listed once it has opened an audio
/// device, which can be well after it started, and each helper process of an app is
/// listed by itself under its own bundle identifier.
public struct AudioProcess: Equatable, Sendable {
    public let id: AudioObjectID
    public let bundleID: String
    public let pid: pid_t

    public init(id: AudioObjectID, bundleID: String, pid: pid_t) {
        self.id = id
        self.bundleID = bundleID
        self.pid = pid
    }
}

/// Which programs the speaker tap leaves out, chosen by the start of their bundle
/// identifier ("com.hnc.Discord" covers Discord, its other builds and its helpers).
public enum LeftOut {
    /// Every program Core Audio lists that has a bundle identifier.
    public static func running() -> [AudioProcess] {
        Property.objectIDs(Property.system, kAudioHardwarePropertyProcessObjectList).compactMap { id in
            guard let bundleID = Property.string(id, kAudioProcessPropertyBundleID), !bundleID.isEmpty
            else { return nil }
            let pid = Property.uint32(id, kAudioProcessPropertyPID).map { pid_t(bitPattern: $0) } ?? 0
            return AudioProcess(id: id, bundleID: bundleID, pid: pid)
        }
    }

    /// The programs in `processes` whose bundle identifier starts with one of `prefixes`,
    /// in a fixed order so two looks at the same programs compare equal.
    public static func covered(_ processes: [AudioProcess], by prefixes: [String]) -> [AudioProcess] {
        processes
            .filter { process in prefixes.contains { !$0.isEmpty && process.bundleID.hasPrefix($0) } }
            .sorted { $0.id < $1.id }
    }

    /// A sentence for the log saying what the tap leaves out now.
    public static func sentence(_ processes: [AudioProcess], prefixes: [String]) -> String {
        let wanted = prefixes.joined(separator: ", ")
        if processes.isEmpty {
            return "The speaker feed leaves out programs whose bundle identifier starts with "
                + "\(wanted). None of them has opened a sound device yet, so nothing is left out now."
        }
        let names = processes.map { "\($0.bundleID) (pid \($0.pid))" }.joined(separator: ", ")
        return "The speaker feed leaves out programs whose bundle identifier starts with "
            + "\(wanted). Left out now: \(names)."
    }
}
