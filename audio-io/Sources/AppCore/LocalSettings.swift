// data/settings.json, the local settings file. The app reads one key from it:
// - `save_clips`: whether saving sound is on, which decides whether the menu offers
//   "Save the last minute as a problem". Nothing in the app writes it or turns saving
//   on. See decision 10 in DESIGN.md.
// The file may also hold `profile`, which the tool reads when it starts (decision 17);
// the app only checks it the way the tool does, and never writes the file.
// The Python side (`noirate.settings`) is what enforces both; this reads the file the
// way it does, so a file the tool would refuse turns saving off.

import CoreFoundation
import Foundation

public enum LocalSettings {
    public static let saveClipsKey = "save_clips"
    public static let profileKey = "profile"
    /// The keys the file may hold; any other makes the tool refuse it.
    public static let knownKeys: Set<String> = [saveClipsKey, profileKey]
    /// The profile names the tool accepts (`noirate.profiles`). A Python test reads this
    /// line and checks it matches, so keep the names on it.
    public static let profileNames = ["standard", "protect-voice-careful", "protect-voice-eager"]

    /// True only when the file is one the tool accepts and its `save_clips` is the JSON
    /// value true. `fileContents` nil means there is no file: off. Anything the tool would
    /// refuse means off too, as the Python side then saves nothing either: not a JSON
    /// object, an unknown key, a `save_clips` that is not true or false, or a `profile`
    /// that is not one of `profileNames`.
    public static func savesClips(fileContents: Data?) -> Bool {
        guard let data = fileContents,
            let object = try? JSONSerialization.jsonObject(with: data),
            let settings = object as? [String: Any],
            Set(settings.keys).isSubset(of: knownKeys)
        else { return false }
        if let value = settings[profileKey] {
            guard let name = value as? String, profileNames.contains(name) else { return false }
        }
        guard let value = settings[saveClipsKey] else { return false }
        guard let number = value as? NSNumber,
            CFGetTypeID(number) == CFBooleanGetTypeID()  // JSON true or false, not 1
        else { return false }
        return number.boolValue
    }

    /// Reads `url` and says whether it turns saving sound on. A missing or unreadable
    /// file means off.
    public static func savesClips(at url: URL) -> Bool {
        savesClips(fileContents: try? Data(contentsOf: url))
    }
}
