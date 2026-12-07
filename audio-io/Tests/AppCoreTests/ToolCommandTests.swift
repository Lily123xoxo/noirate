import XCTest

@testable import AppCore

/// The two ways the app runs: from a repository named in Info.plist, or standalone.
final class ToolCommandTests: XCTestCase {
    let app = URL(fileURLWithPath: "/Applications/Noirate.app", isDirectory: true)
    let home = "/Users/someone"

    func command(_ infoValue: Any?, exists: Bool = true) -> Result<ToolCommand, SetupProblem> {
        ToolCommand.from(infoValue: infoValue, app: app, home: home, directoryExists: { _ in exists })
    }

    func standalone() throws -> ToolCommand { try command(nil).get() }

    // MARK: - Which mode

    func testARepositoryInInfoPlistRunsFromThere() throws {
        let found = try command("/src/noirate").get()
        XCTAssertEqual(found.mode, .repository(URL(fileURLWithPath: "/src/noirate", isDirectory: true)))
        XCTAssertEqual(found.repo?.path, "/src/noirate")
    }

    func testNoRepositoryKeyMeansStandalone() throws {
        let found = try standalone()
        let data = URL(
            fileURLWithPath: "/Users/someone/Library/Application Support/Noirate", isDirectory: true)
        XCTAssertEqual(found.mode, .standalone(app: app, data: data))
        XCTAssertNil(found.repo)
    }

    func testAnUnusableRepositoryIsAProblemNotStandalone() {
        for value: Any in ["", "relative/path", 42] {
            guard case .failure(let problem) = command(value) else {
                return XCTFail("accepted \(value)")
            }
            XCTAssertTrue(problem.sentence.contains("scripts/build-app.sh"))
        }
        guard case .failure(let problem) = command("/gone", exists: false) else {
            return XCTFail("a missing repository must not fall back to standalone")
        }
        XCTAssertTrue(problem.sentence.contains("/gone is gone"))
    }

    // MARK: - From a repository: as before

    func testARepositoryCopyIsUnchanged() throws {
        let found = try command("/src/noirate").get()
        XCTAssertEqual(found.executable.path, "/src/noirate/.venv/bin/noirate")
        XCTAssertEqual(found.arguments(ToolCommand.liveArguments), ["live"])
        XCTAssertEqual(found.workingDirectory.path, "/src/noirate")
        XCTAssertEqual(found.logFile.path, "/src/noirate/data/app.log")
        XCTAssertEqual(found.settingsFile.path, "/src/noirate/data/settings.json")
        XCTAssertEqual(found.logShownAs(home: home), "data/app.log")
        XCTAssertEqual(
            found.environment(home: home, tmpdir: "/tmp/x"),
            [
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin", "HOME": home,
                "PYTHONUNBUFFERED": "1", "TMPDIR": "/tmp/x",
            ])
        XCTAssertTrue(found.missingExecutable.sentence.contains("uv sync"))
    }

    // MARK: - Standalone

    func testStandaloneRunsTheBundledPythonAsAModule() throws {
        let found = try standalone()
        XCTAssertEqual(
            found.executable.path, "/Applications/Noirate.app/Contents/Resources/python/bin/python3")
        XCTAssertEqual(found.arguments(ToolCommand.liveArguments), ["-m", "noirate", "live"])
        XCTAssertEqual(
            found.arguments(ToolCommand.markArguments),
            ["-m", "noirate", "mark", "Marked from the menu"])
    }

    func testStandaloneKeepsEverythingInApplicationSupport() throws {
        let found = try standalone()
        let data = "/Users/someone/Library/Application Support/Noirate"
        XCTAssertEqual(found.dataFolder.path, data)
        XCTAssertEqual(found.workingDirectory.path, data)
        XCTAssertEqual(found.logFile.path, data + "/app.log")
        XCTAssertEqual(found.settingsFile.path, data + "/settings.json")
        XCTAssertEqual(
            found.logShownAs(home: home), "~/Library/Application Support/Noirate/app.log")
    }

    func testStandaloneTellsTheToolWhereEverythingIs() throws {
        let environment = try standalone().environment(home: home, tmpdir: nil)
        let contents = "/Applications/Noirate.app/Contents"
        let data = "/Users/someone/Library/Application Support/Noirate"
        XCTAssertEqual(environment["NOIRATE_DATA"], data)
        XCTAssertEqual(environment["NOIRATE_IO"], contents + "/MacOS/noirate-io")
        XCTAssertEqual(environment["PYTHONPATH"], contents + "/Resources/python-packages")
        XCTAssertEqual(environment["PYTHONPYCACHEPREFIX"], data + "/python-cache")
        XCTAssertEqual(environment["PYTHONNOUSERSITE"], "1")
        XCTAssertEqual(environment["PYTHONSAFEPATH"], "1")
        XCTAssertEqual(environment["HOME"], home)
        XCTAssertNil(environment["TMPDIR"])
    }

    func testAnIncompleteStandaloneCopySaysToDownloadAgain() throws {
        let sentence = try standalone().missingExecutable.sentence
        XCTAssertTrue(sentence.contains("Download it again"))
        XCTAssertFalse(sentence.contains("uv sync"))
    }

    // MARK: - Either way

    func testTheEnvironmentIsSmallAndExplicit() throws {
        let environment = try command("/src/noirate").get()
            .environment(home: "/Users/x", tmpdir: "/var/folders/t/")
        XCTAssertEqual(environment["HOME"], "/Users/x")
        XCTAssertEqual(environment["TMPDIR"], "/var/folders/t/")
        let path = environment["PATH"]!.split(separator: ":")
        for needed in ["/usr/bin", "/bin", "/opt/homebrew/bin"] {
            XCTAssertTrue(path.contains(Substring(needed)), needed)
        }
        XCTAssertEqual(Set(environment.keys), ["PATH", "HOME", "PYTHONUNBUFFERED", "TMPDIR"])
    }

    func testDiscordAndItsOtherBuildsCountButNotItsHelpers() {
        for id in ["com.hnc.Discord", "com.hnc.DiscordPTB", "com.hnc.DiscordCanary"] {
            XCTAssertTrue(Discord.isDiscord(bundleIdentifier: id), id)
        }
        for id: String? in [
            nil, "com.hnc.Discord.helper", "com.hnc.Discord.helper.Renderer", "com.apple.Safari",
        ] {
            XCTAssertFalse(Discord.isDiscord(bundleIdentifier: id), String(describing: id))
        }
    }

    func testProfileWritesTheChoiceAndLeavesTheRestartToTheApp() throws {
        let arguments = ToolCommand.profileArguments("protect-voice-careful")
        XCTAssertEqual(arguments, ["profile", "protect-voice-careful", "--leave-running"])
        XCTAssertEqual(try command("/src/noirate").get().arguments(arguments), arguments)
        XCTAssertEqual(try standalone().arguments(arguments), ["-m", "noirate"] + arguments)
    }

    func testMarkRunsWithItsNote() {
        XCTAssertEqual(ToolCommand.markArguments, ["mark", "Marked from the menu"])
        XCTAssertEqual(ToolCommand.liveArguments, ["live"])
    }

    func testTheBlackHolePageIsTheMakersOwn() {
        XCTAssertEqual(BlackHole.downloadPage.absoluteString, "https://existential.audio/blackhole/")
    }
}
