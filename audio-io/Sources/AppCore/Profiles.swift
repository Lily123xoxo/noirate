// The profiles the menu's "Voice over music" submenu lists: named configs that ship with
// the tool (`noirate.profiles`). The app never reads or writes a config: it shows which
// profile `settings.json` names (`LocalSettings`), and switching runs the tool's own
// `profile <name>` command, then restarts the tool (`Supervisor.restart`).
//
// The names and titles must match the Python side's; a Python test reads this file and
// checks they do, so keep each one on a line of the form `Profile(name: ..., title: ...)`.

import Foundation

/// One profile: its name for the command line and the settings file, its title for menus.
public struct Profile: Equatable {
    public let name: String
    public let title: String

    public init(name: String, title: String) {
        self.name = name
        self.title = title
    }
}

public enum Profiles {
    /// What runs when the settings file names none: the default config.
    public static let standard = "standard"

    /// In menu order.
    public static let all: [Profile] = [
        Profile(name: "standard", title: "Standard"),
        Profile(name: "protect-voice-careful", title: "Protect voice (careful)"),
        Profile(name: "protect-voice-eager", title: "Protect voice (eager)"),
    ]

    /// The submenu's title.
    public static let menuTitle = "Voice over music"

    public static var names: [String] { all.map(\.name) }

    public static func named(_ name: String) -> Profile? {
        all.first { $0.name == name }
    }

    /// Each profile with whether it gets the tick. `current` is the profile the settings
    /// file names; nil (a file the tool would refuse) ticks none.
    public static func menuItems(current: String?) -> [(profile: Profile, ticked: Bool)] {
        all.map { ($0, $0.name == current) }
    }

    /// Whether choosing `name` changes anything: choosing the ticked one does nothing.
    public static func needsSwitch(to name: String, current: String?) -> Bool {
        named(name) != nil && name != current
    }

    /// The sentence for the menu when switching did not work. `log` names the log file.
    public static func failedNote(_ profile: Profile, log: String) -> String {
        "Switching to \(profile.title) did not work (see \(log))."
    }
}
