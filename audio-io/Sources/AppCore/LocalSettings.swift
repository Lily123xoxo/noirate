// data/settings.json, the local settings file. Two keys, both read by the app:
// - `save_clips`: whether saving sound is on, which decides whether the menu offers
//   "Save the last minute as a problem". Nothing in the app writes it or turns saving
//   on. See decision 10 in DESIGN.md.
// - `profile`: which profile the tool runs, for the tick in "Voice over music". The app
//   changes it only by running the tool's `profile <name>` command, never by writing the
//   file itself.
// The Python side (`noirate.settings`) is what enforces both; this reads the file the
// way it does, so a file the tool would refuse turns saving off and ticks no profile.

import CoreFoundation
import Foundation

public enum LocalSettings {
    public static let saveClipsKey = "save_clips"
    public static let profileKey = "profile"
    /// The keys the file may hold; any other makes the tool refuse it.
    public static let knownKeys: Set<String> = [saveClipsKey, profileKey]

    /// What the file says, as the tool reads it.
    public struct Contents: Equatable {
        public let savesClips: Bool
        public let profile: String

        public init(savesClips: Bool = false, profile: String = Profiles.standard) {
            self.savesClips = savesClips
            self.profile = profile
        }
    }

    /// `fileContents` nil means there is no file: the defaults (saving off, the standard
    /// profile). Nil comes back for a file the tool would refuse: not a JSON object, an
    /// unknown key, a `save_clips` that is not true or false, or a `profile` that is not
    /// one of `Profiles.names`.
    public static func read(fileContents: Data?) -> Contents? {
        guard let data = fileContents else { return Contents() }
        guard let object = try? JSONSerialization.jsonObject(with: data),
            let settings = object as? [String: Any],
            Set(settings.keys).isSubset(of: knownKeys)
        else { return nil }
        var savesClips = false
        if let value = settings[saveClipsKey] {
            guard let number = value as? NSNumber,
                CFGetTypeID(number) == CFBooleanGetTypeID()  // JSON true or false, not 1
            else { return nil }
            savesClips = number.boolValue
        }
        var profile = Profiles.standard
        if let value = settings[profileKey] {
            guard let name = value as? String, Profiles.names.contains(name) else { return nil }
            profile = name
        }
        return Contents(savesClips: savesClips, profile: profile)
    }

    /// Reads `url`: no file means the defaults; one that cannot be read, nil.
    public static func read(at url: URL) -> Contents? {
        guard FileManager.default.fileExists(atPath: url.path) else { return Contents() }
        guard let data = try? Data(contentsOf: url) else { return nil }
        return read(fileContents: data)
    }

    /// True only when the file is one the tool accepts and its `save_clips` is the JSON
    /// value true. Anything else (no file, unreadable, refused) means off, as the Python
    /// side then saves nothing either.
    public static func savesClips(fileContents: Data?) -> Bool {
        read(fileContents: fileContents)?.savesClips ?? false
    }

    /// Reads `url` and says whether it turns saving sound on. A missing or unreadable
    /// file means off.
    public static func savesClips(at url: URL) -> Bool {
        read(at: url)?.savesClips ?? false
    }
}
