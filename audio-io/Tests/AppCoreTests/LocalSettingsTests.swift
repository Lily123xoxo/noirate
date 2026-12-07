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

    // MARK: - A profile in the file

    /// The tool reads `profile` itself; it must not hide "Save the last minute".
    func testAProfileDoesNotHideSavingSound() {
        for name in LocalSettings.profileNames {
            XCTAssertTrue(saves(#"{"save_clips": true, "profile": "\#(name)"}"#), name)
            XCTAssertFalse(saves(#"{"save_clips": false, "profile": "\#(name)"}"#), name)
            XCTAssertFalse(saves(#"{"profile": "\#(name)"}"#), name)
        }
    }

    /// The tool refuses these files, so it saves nothing: off here too.
    func testAFileTheToolWouldRefuseMeansOff() {
        XCTAssertFalse(saves(#"{"save_clips": true, "profile": "loud"}"#))
        XCTAssertFalse(saves(#"{"save_clips": true, "profile": "Standard"}"#))
        XCTAssertFalse(saves(#"{"save_clips": true, "profile": 1}"#))
        XCTAssertFalse(saves(#"{"save_clips": true, "profile": null}"#))
        XCTAssertFalse(saves(#"{"save_clips": 1, "profile": "standard"}"#))
        XCTAssertFalse(saves(#"{"save_clips": true, "profile": "standard", "colour": "red"}"#))
    }

    func testReadsAFileThatNamesAProfile() throws {
        let data = FileManager.default.temporaryDirectory
            .appendingPathComponent("LocalSettingsTests-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: data) }
        let file = ToolCommand(app: URL(fileURLWithPath: "/Applications/Noirate.app"), data: data)
            .settingsFile
        XCTAssertFalse(LocalSettings.savesClips(at: file))  // missing
        try FileManager.default.createDirectory(at: data, withIntermediateDirectories: true)
        try Data(#"{"save_clips": true, "profile": "protect-voice-eager"}"#.utf8).write(to: file)
        XCTAssertTrue(LocalSettings.savesClips(at: file))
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
