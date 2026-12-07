import XCTest

@testable import AppCore

/// The "Voice over music" submenu: which profiles, which is ticked, and when choosing one
/// does anything. That the names and titles match the tool's is checked on the Python
/// side (tests/test_profiles.py), which reads Profiles.swift.
final class ProfilesTests: XCTestCase {
    func testThreeProfilesInMenuOrder() {
        XCTAssertEqual(
            Profiles.all.map(\.title),
            ["Standard", "Protect voice (careful)", "Protect voice (eager)"])
        XCTAssertEqual(
            Profiles.names, ["standard", "protect-voice-careful", "protect-voice-eager"])
        XCTAssertEqual(Profiles.standard, Profiles.all[0].name)
        XCTAssertEqual(Profiles.menuTitle, "Voice over music")
    }

    func testTheCurrentOneIsTicked() {
        let items = Profiles.menuItems(current: "protect-voice-careful")
        XCTAssertEqual(items.map(\.ticked), [false, true, false])
        XCTAssertEqual(items.map(\.profile), Profiles.all)
    }

    func testNoTickForAFileTheToolWouldRefuse() {
        XCTAssertEqual(Profiles.menuItems(current: nil).map(\.ticked), [false, false, false])
    }

    func testChoosingTheTickedOneDoesNothing() {
        XCTAssertFalse(Profiles.needsSwitch(to: "standard", current: "standard"))
        XCTAssertTrue(Profiles.needsSwitch(to: "protect-voice-eager", current: "standard"))
        XCTAssertTrue(Profiles.needsSwitch(to: "standard", current: nil))
        XCTAssertFalse(Profiles.needsSwitch(to: "loud", current: "standard"))
    }

    func testFindsOneByName() {
        XCTAssertEqual(Profiles.named("protect-voice-eager")?.title, "Protect voice (eager)")
        XCTAssertNil(Profiles.named("Protect voice (eager)"))
    }

    func testAFailedSwitchSaysWhereToLook() {
        let careful = Profiles.named("protect-voice-careful")!
        XCTAssertEqual(
            Profiles.failedNote(careful, log: "data/app.log"),
            "Switching to Protect voice (careful) did not work (see data/app.log).")
    }
}
