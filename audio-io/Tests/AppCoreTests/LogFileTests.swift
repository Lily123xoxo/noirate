import XCTest

@testable import AppCore

final class LogTrimTests: XCTestCase {
    func lines(_ text: String) -> Data { Data(text.utf8) }

    func testUnderTheLimitIsLeftAlone() {
        XCTAssertNil(LogTrim.trimmed(lines("a\nb\n"), limit: 4, keep: 2))
    }

    func testDropsTheOldestWholeLines() {
        let data = lines("first\nsecond\nthird\n")  // 19 bytes
        XCTAssertEqual(LogTrim.trimmed(data, limit: 10, keep: 12), lines("third\n"))
        XCTAssertEqual(LogTrim.trimmed(data, limit: 10, keep: 13), lines("second\nthird\n"))
    }

    func testOneLineLongerThanWhatIsKeptLeavesNothing() {
        XCTAssertEqual(LogTrim.trimmed(lines("abcdefghij"), limit: 5, keep: 3), Data())
    }
}

final class LogFileTests: XCTestCase {
    var folder: URL!

    override func setUpWithError() throws {
        folder = FileManager.default.temporaryDirectory
            .appendingPathComponent("AppCoreTests-\(UUID().uuidString)", isDirectory: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: folder)
    }

    func read(_ url: URL) throws -> String { try String(contentsOf: url, encoding: .utf8) }

    func testCreatesTheFolderAndAppends() throws {
        let url = folder.appendingPathComponent("data/app.log")
        let log = LogFile(url: url)
        log.append(Data("one\n".utf8))
        log.append(Data("two\n".utf8))
        XCTAssertEqual(try read(url), "one\ntwo\n")
    }

    func testStaysUnderTheLimitKeepingTheNewestLines() throws {
        let url = folder.appendingPathComponent("app.log")
        let log = LogFile(url: url, limit: 1000, keep: 600)
        for number in 0..<500 {
            log.append(Data("line \(number)\n".utf8))
            let size = try FileManager.default.attributesOfItem(atPath: url.path)[.size] as! Int
            XCTAssertLessThanOrEqual(size, 1000)
        }
        let text = try read(url)
        XCTAssertTrue(text.hasSuffix("line 499\n"))
        XCTAssertTrue(text.hasPrefix("line "), "starts on a whole line")
        XCTAssertFalse(text.contains("line 0\n"))
    }

    func testTheDefaultLimitIsUnderOneMegabyte() {
        XCTAssertLessThan(LogFile.defaultLimit, 1 << 20)
        XCTAssertLessThan(LogFile.defaultKeep, LogFile.defaultLimit)
    }

    func testABigFileLeftByAnEarlierRunIsTrimmedWhenOpened() throws {
        let url = folder.appendingPathComponent("app.log")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let old = (0..<200).map { "old \($0)\n" }.joined()
        try Data(old.utf8).write(to: url)
        let log = LogFile(url: url, limit: 500, keep: 300)
        log.append(Data("new\n".utf8))
        let text = try read(url)
        XCTAssertLessThanOrEqual(text.utf8.count, 500)
        XCTAssertTrue(text.hasSuffix("old 199\nnew\n"))
    }

    func testAppLinesHaveTheTime() throws {
        let url = folder.appendingPathComponent("app.log")
        LogFile(url: url).appendLine("Started noirate live.")
        let text = try read(url)
        XCTAssertTrue(text.hasSuffix(" Noirate: Started noirate live.\n"))
        XCTAssertTrue(text.first?.isNumber ?? false)
    }
}

final class ToolCommandTests: XCTestCase {
    func testTheRepoComesFromInfoPlist() throws {
        let command = try ToolCommand.from(infoValue: "/Users/x/noirate") { _ in true }.get()
        XCTAssertEqual(command.executable.path, "/Users/x/noirate/.venv/bin/noirate")
        XCTAssertEqual(command.logFile.path, "/Users/x/noirate/data/app.log")
        XCTAssertTrue(command.missingExecutable.sentence.contains("uv sync"))
    }

    func testAMissingOrRelativeRepoSaysToUseTheBuildScript() {
        for value: Any? in [nil, "", "relative/path", 42] {
            guard case .failure(let problem) = ToolCommand.from(infoValue: value, directoryExists: { _ in true })
            else { return XCTFail("accepted \(String(describing: value))") }
            XCTAssertTrue(problem.sentence.contains("scripts/build-app.sh"))
        }
    }

    func testAMovedRepoIsReported() {
        guard case .failure(let problem) = ToolCommand.from(infoValue: "/gone", directoryExists: { _ in false })
        else { return XCTFail("accepted a missing folder") }
        XCTAssertTrue(problem.sentence.contains("/gone is gone"))
    }

    func testTheEnvironmentIsSmallAndExplicit() {
        let environment = ToolCommand.environment(home: "/Users/x", tmpdir: "/var/folders/t/")
        XCTAssertEqual(environment["HOME"], "/Users/x")
        XCTAssertEqual(environment["TMPDIR"], "/var/folders/t/")
        let path = environment["PATH"]!.split(separator: ":")
        for needed in ["/usr/bin", "/bin", "/opt/homebrew/bin"] {
            XCTAssertTrue(path.contains(Substring(needed)), needed)
        }
        XCTAssertEqual(Set(environment.keys), ["PATH", "HOME", "PYTHONUNBUFFERED", "TMPDIR"])
        XCTAssertNil(ToolCommand.environment(home: "/Users/x", tmpdir: nil)["TMPDIR"])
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

    func testMarkRunsWithItsNote() {
        XCTAssertEqual(ToolCommand.markArguments, ["mark", "Marked from the menu"])
        XCTAssertEqual(ToolCommand.liveArguments, ["live"])
    }
}
