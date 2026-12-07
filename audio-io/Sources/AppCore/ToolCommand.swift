// What the app runs, where, and with what environment; and which apps count as Discord.
// Plain values so they can be tested without starting anything.
//
// Two ways to run (see "Packaging as a standalone app" in DESIGN.md):
// - From a repository: `scripts/build-app.sh` writes the clone's path into Info.plist,
//   and the app runs `.venv/bin/noirate` there, with `data/` in the clone.
// - Standalone: `scripts/build-release.sh` leaves that key out, and the app runs the
//   Python inside its own bundle (`python3 -m noirate`), with its data in
//   ~/Library/Application Support/Noirate. The tool is told where things are through
//   its environment, so it has one code path either way.

import Foundation

/// A sentence saying what is wrong with the app's setup and what to do about it.
public struct SetupProblem: LocalizedError, Equatable {
    public let sentence: String
    public init(_ sentence: String) { self.sentence = sentence }
    public var errorDescription: String? { sentence }
}

/// Where the tool comes from, and the commands the app runs with it.
public struct ToolCommand: Equatable {
    /// The Info.plist key `scripts/build-app.sh` writes the repo's path into. Without
    /// it the app is standalone.
    public static let repoKey = "NoirateRepo"
    public static let liveArguments = ["live"]
    public static let markArguments = ["mark", "Marked from the menu"]

    /// Writes the chosen profile into the settings file. `--leave-running`: the tool is not
    /// asked to stop by the command; the app restarts it itself (`Supervisor.restart`), so
    /// the restart is one it expects rather than a crash.
    public static func profileArguments(_ name: String) -> [String] {
        ["profile", name, "--leave-running"]
    }

    /// Inside a standalone app: paths relative to `Contents/`.
    public static let bundledPython = "Resources/python/bin/python3"
    public static let bundledPackages = "Resources/python-packages"
    public static let bundledNoirateIO = "MacOS/noirate-io"
    /// A standalone app's data folder, relative to the home folder.
    public static let standaloneData = "Library/Application Support/Noirate"

    public enum Mode: Equatable {
        /// A clone of the repository, with `.venv` and `data/` in it.
        case repository(URL)
        /// Everything inside the app at `app`; what the tool keeps goes in `data`.
        case standalone(app: URL, data: URL)
    }

    public let mode: Mode

    public init(repo: URL) { mode = .repository(repo) }
    public init(app: URL, data: URL) { mode = .standalone(app: app, data: data) }

    /// The repository, if the app runs from one.
    public var repo: URL? {
        if case .repository(let repo) = mode { return repo }
        return nil
    }

    /// Decides how this copy runs. With no repository in Info.plist (`infoValue` nil) it
    /// is standalone: the app at `app`, data under `home`. A repository that is named
    /// but unusable is a problem to fix, not a reason to run something else.
    public static func from(
        infoValue: Any?, app: URL, home: String, directoryExists: (String) -> Bool
    ) -> Result<ToolCommand, SetupProblem> {
        guard let infoValue else {
            let data = URL(fileURLWithPath: home, isDirectory: true)
                .appendingPathComponent(standaloneData, isDirectory: true)
            return .success(ToolCommand(app: app, data: data))
        }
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

    private static func inside(_ app: URL, _ path: String) -> URL {
        app.appendingPathComponent("Contents", isDirectory: true)
            .appendingPathComponent(path, isDirectory: false)
    }

    /// What is run: `.venv/bin/noirate`, so nothing calls `uv` or the network; or the
    /// app's own Python.
    public var executable: URL {
        switch mode {
        case .repository(let repo):
            return repo.appendingPathComponent(".venv/bin/noirate", isDirectory: false)
        case .standalone(let app, _):
            return ToolCommand.inside(app, ToolCommand.bundledPython)
        }
    }

    /// The arguments for a tool command such as `liveArguments`.
    public func arguments(_ tool: [String]) -> [String] {
        switch mode {
        case .repository: return tool
        case .standalone: return ["-m", "noirate"] + tool
        }
    }

    /// What the tool keeps: `data/` in the repo, or the standalone data folder.
    public var dataFolder: URL {
        switch mode {
        case .repository(let repo): return repo.appendingPathComponent("data", isDirectory: true)
        case .standalone(_, let data): return data
        }
    }

    /// Where the tool runs. The data folder when standalone, which the app creates.
    public var workingDirectory: URL {
        repo ?? dataFolder
    }

    /// Where the child's output and the app's own lines go.
    public var logFile: URL {
        dataFolder.appendingPathComponent("app.log", isDirectory: false)
    }

    /// How the log is named in the menu: short in a repo, with ~ for home otherwise.
    public func logShownAs(home: String) -> String {
        switch mode {
        case .repository: return "data/app.log"
        case .standalone:
            let path = logFile.path
            return path.hasPrefix(home + "/") ? "~" + path.dropFirst(home.count) : path
        }
    }

    /// The local settings file, which alone can turn saving sound on, and which names the
    /// profile the tool runs (`LocalSettings`).
    public var settingsFile: URL {
        dataFolder.appendingPathComponent("settings.json", isDirectory: false)
    }

    /// Thrown by the app before starting, when the command is not there.
    public var missingExecutable: SetupProblem {
        switch mode {
        case .repository(let repo):
            return SetupProblem("\(executable.path) is missing. Run `uv sync` in \(repo.path).")
        case .standalone:
            return SetupProblem(
                "This copy of Noirate is incomplete: \(executable.path) is missing. "
                    + "Download it again and replace this copy.")
        }
    }

    /// A small, explicit environment for the child: a GUI app's own is not a shell's.
    /// /opt/homebrew/bin is there for tools installed with Homebrew; /usr/bin has `swift`,
    /// which `noirate` uses to rebuild `noirate-io` when its sources changed.
    ///
    /// Standalone, it also tells the tool where everything is (see `noirate.paths`):
    /// its data folder, the bundled noirate-io (so nothing is built), and the bundled
    /// packages. Python's compiled files go in the data folder, never into the app, whose
    /// signature covers every file in it; user site-packages and the working folder are
    /// kept off Python's path so only what was bundled is imported.
    public func environment(home: String, tmpdir: String?) -> [String: String] {
        var environment = [
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
            "HOME": home,
            "PYTHONUNBUFFERED": "1",  // output reaches the log as it happens, not in blocks
        ]
        if let tmpdir, !tmpdir.isEmpty { environment["TMPDIR"] = tmpdir }
        if case .standalone(let app, let data) = mode {
            environment["NOIRATE_DATA"] = data.path
            environment["NOIRATE_IO"] = ToolCommand.inside(app, ToolCommand.bundledNoirateIO).path
            environment["PYTHONPATH"] = ToolCommand.inside(app, ToolCommand.bundledPackages).path
            environment["PYTHONPYCACHEPREFIX"] =
                data.appendingPathComponent("python-cache", isDirectory: true).path
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONSAFEPATH"] = "1"
        }
        return environment
    }
}

/// BlackHole 2ch, the virtual microphone. A separate install: the app only points to it.
public enum BlackHole {
    public static let downloadPage = URL(string: "https://existential.audio/blackhole/")!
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
