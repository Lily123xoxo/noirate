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

    // MARK: - The profile

    func read(_ text: String) -> LocalSettings.Contents? {
        LocalSettings.read(fileContents: Data(text.utf8))
    }

    func testNoFileMeansTheStandardProfile() {
        XCTAssertEqual(LocalSettings.read(fileContents: nil), LocalSettings.Contents())
        XCTAssertEqual(LocalSettings.read(fileContents: nil)?.profile, "standard")
        XCTAssertEqual(read("{}")?.profile, "standard")
        XCTAssertEqual(read(#"{"save_clips": true}"#)?.profile, "standard")
    }

    func testTheFileNamesAProfile() {
        XCTAssertEqual(
            read(#"{"profile": "protect-voice-eager"}"#),
            LocalSettings.Contents(savesClips: false, profile: "protect-voice-eager"))
    }

    func testAProfileDoesNotHideSavingSound() {
        let both = #"{"save_clips": true, "profile": "protect-voice-careful"}"#
        XCTAssertTrue(saves(both))
        XCTAssertEqual(read(both)?.profile, "protect-voice-careful")
    }

    /// The tool refuses these files, so the menu ticks no profile and saving is off.
    func testAFileTheToolWouldRefuseTicksNothing() {
        XCTAssertNil(read(#"{"profile": "loud"}"#))
        XCTAssertNil(read(#"{"profile": "Standard"}"#))
        XCTAssertNil(read(#"{"profile": 1}"#))
        XCTAssertNil(read(#"{"profile": null}"#))
        XCTAssertFalse(saves(#"{"save_clips": true, "profile": "loud"}"#))
        XCTAssertNil(read(#"{"save_clips": 1, "profile": "standard"}"#))
        XCTAssertNil(read(#"{"profile": "standard", "colour": "red"}"#))
        XCTAssertNil(read("{"))
    }

    func testReadsTheProfileFromTheFile() throws {
        let data = FileManager.default.temporaryDirectory
            .appendingPathComponent("LocalSettingsTests-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: data) }
        let file = ToolCommand(app: URL(fileURLWithPath: "/Applications/Noirate.app"), data: data)
            .settingsFile
        XCTAssertEqual(LocalSettings.read(at: file), LocalSettings.Contents())  // missing
        try FileManager.default.createDirectory(at: data, withIntermediateDirectories: true)
        try Data(#"{"save_clips": true, "profile": "protect-voice-eager"}"#.utf8).write(to: file)
        XCTAssertEqual(
            LocalSettings.read(at: file),
            LocalSettings.Contents(savesClips: true, profile: "protect-voice-eager"))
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
