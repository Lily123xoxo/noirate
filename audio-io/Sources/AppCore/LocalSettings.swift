// data/settings.json, the local settings file: only whether saving sound is on, which
// decides whether the menu offers "Save the last minute as a problem". The app only
// reads it; nothing in the app writes it or turns saving on. See decision 10 in
// DESIGN.md. The Python side (`noirate.settings`) is what enforces the setting.

import CoreFoundation
import Foundation

public enum LocalSettings {
    /// The one key the file may hold.
    public static let saveClipsKey = "save_clips"

    /// True only for a JSON object whose keys are all known and whose `save_clips` is
    /// the JSON value true. Anything else (no file, unreadable, not JSON, an unknown
    /// key, a value that is not true or false) means off, as the Python side refuses
    /// such a file and then saves nothing either.
    public static func savesClips(fileContents: Data?) -> Bool {
        guard let data = fileContents,
            let object = try? JSONSerialization.jsonObject(with: data),
            let settings = object as? [String: Any],
            Set(settings.keys).isSubset(of: [saveClipsKey]),
            let value = settings[saveClipsKey] as? NSNumber,
            CFGetTypeID(value) == CFBooleanGetTypeID()  // JSON true, not the number 1
        else { return false }
        return value.boolValue
    }

    /// Reads `url` and says whether it turns saving sound on. A missing or unreadable
    /// file means off.
    public static func savesClips(at url: URL) -> Bool {
        savesClips(fileContents: try? Data(contentsOf: url))
    }
}
