// What the app runs, where, and with what environment; and which apps count as Discord.
// Plain values so they can be tested without starting anything.

import Foundation

/// A sentence saying what is wrong with the app's setup and what to do about it.
public struct SetupProblem: LocalizedError, Equatable {
    public let sentence: String
    public init(_ sentence: String) { self.sentence = sentence }
    public var errorDescription: String? { sentence }
}

/// The Noirate repo the app was built from, and the commands it runs there.
public struct ToolCommand: Equatable {
    /// The Info.plist key `scripts/build-app.sh` writes the repo's path into.
    public static let repoKey = "NoirateRepo"
    public static let liveArguments = ["live"]
    public static let markArguments = ["mark", "Marked from the menu"]

    public let repo: URL

    public init(repo: URL) { self.repo = repo }

    /// The repo from the app's Info.plist value, or what to do if it is unusable.
    public static func from(
        infoValue: Any?, directoryExists: (String) -> Bool
    ) -> Result<ToolCommand, SetupProblem> {
        guard let path = infoValue as? String, path.hasPrefix("/") else {
            return .failure(
                SetupProblem(
                    "This copy of Noirate does not know where the Noirate folder is. "
                        + "Build it with scripts/build-app.sh."))
        }
        guard directoryExists(path) else {
            return .failure(
                SetupProblem(
                    "The Noirate folder \(path) is gone. Run scripts/build-app.sh from "
                        + "where it is now."))
        }
        return .success(ToolCommand(repo: URL(fileURLWithPath: path, isDirectory: true)))
    }

    /// `.venv/bin/noirate`: the installed command, so nothing calls `uv` or the network.
    public var executable: URL {
        repo.appendingPathComponent(".venv/bin/noirate", isDirectory: false)
    }

    /// Where the child's output and the app's own lines go.
    public var logFile: URL {
        repo.appendingPathComponent("data/app.log", isDirectory: false)
    }

    /// The local settings file, which alone can turn saving sound on (`LocalSettings`).
    public var settingsFile: URL {
        repo.appendingPathComponent("data/settings.json", isDirectory: false)
    }

    /// Thrown by the app before starting, when the command is not there.
    public var missingExecutable: SetupProblem {
        SetupProblem("\(executable.path) is missing. Run `uv sync` in \(repo.path).")
    }

    /// A small, explicit environment for the child: a GUI app's own is not a shell's.
    /// /opt/homebrew/bin is there for tools installed with Homebrew; /usr/bin has `swift`,
    /// which `noirate` uses to rebuild `noirate-io` when its sources changed.
    public static func environment(home: String, tmpdir: String?) -> [String: String] {
        var environment = [
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
            "HOME": home,
            "PYTHONUNBUFFERED": "1",  // output reaches the log as it happens, not in blocks
        ]
        if let tmpdir, !tmpdir.isEmpty { environment["TMPDIR"] = tmpdir }
        return environment
    }
}

/// Which running apps count as Discord.
public enum Discord {
    /// Discord's bundle identifier; PTB and Canary builds start with it too.
    public static let bundlePrefix = "com.hnc.Discord"

    /// True for Discord itself (any build), false for its helper processes, which come
    /// and go with it and share the prefix.
    public static func isDiscord(bundleIdentifier: String?) -> Bool {
        guard let id = bundleIdentifier, id.hasPrefix(bundlePrefix) else { return false }
        return !id.lowercased().contains(".helper")
    }
}
