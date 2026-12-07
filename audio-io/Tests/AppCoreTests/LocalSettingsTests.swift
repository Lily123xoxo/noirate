import XCTest

@testable import AppCore

final class LocalSettingsTests: XCTestCase {
    func saves(_ text: String) -> Bool { LocalSettings.savesClips(fileContents: Data(text.utf8)) }

    func testNoFileMeansOff() {
        XCTAssertFalse(LocalSettings.savesClips(fileContents: nil))
    }

    func testTrueTurnsItOn() {
        XCTAssertTrue(saves(#"{"save_clips": true}"#))
    }

    func testFalseAndAnEmptyObjectMeanOff() {
        XCTAssertFalse(saves(#"{"save_clips": false}"#))
        XCTAssertFalse(saves("{}"))
    }

    func testAnythingButJSONTrueMeansOff() {
        XCTAssertFalse(saves(#"{"save_clips": 1}"#))
        XCTAssertFalse(saves(#"{"save_clips": "true"}"#))
        XCTAssertFalse(saves(#"{"save_clips": null}"#))
        XCTAssertFalse(saves(#"[true]"#))
        XCTAssertFalse(saves("true"))
    }

    /// The Python side refuses a file with an unknown key, so nothing is saved: off here too.
    func testAnUnknownKeyMeansOff() {
        XCTAssertFalse(saves(#"{"save_clips": true, "save_clip": true}"#))
    }

    func testBrokenJSONMeansOff() {
        XCTAssertFalse(saves(#"{"save_clips": tru"#))
        XCTAssertFalse(saves(""))
    }

    func testReadsTheFileInTheRepoDataFolder() throws {
        let repo = FileManager.default.temporaryDirectory
            .appendingPathComponent("LocalSettingsTests-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: repo) }
        let file = ToolCommand(repo: repo).settingsFile
        XCTAssertEqual(file.path, repo.appendingPathComponent("data/settings.json").path)

        XCTAssertFalse(LocalSettings.savesClips(at: file))  // missing
        try FileManager.default.createDirectory(
            at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(#"{"save_clips": true}"#.utf8).write(to: file)
        XCTAssertTrue(LocalSettings.savesClips(at: file))
        try Data(#"{"save_clips": false}"#.utf8).write(to: file)
        XCTAssertFalse(LocalSettings.savesClips(at: file))
    }
}
